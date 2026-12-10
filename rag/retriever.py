import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock

import faiss
import numpy as np

from rag.prompt import build_rag_prompt
from rag.embedding_model import embeddings_ready, encode_query
from rag.performance import measure
from rag.research_pdf import RESEARCH_COLLECTION
from rag.retrieval_cache import RetrievalCache, public_query_key, setting
from rag.retrieval_index import CorpusCatalog, normalize


# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent

INDEX_PATH = BASE_DIR / "data" / "processed" / "faiss.index"
CHUNKS_PATH = BASE_DIR / "data" / "processed" / "all_chunks.json"

# Initial semantic search
CANDIDATE_K = 30

# Number of chunks finally sent to the LLM
TOP_K = 5
DIRECTORY_OVERVIEW_K = 20

def score_setting(name, default):
    try:
        value = float(os.getenv(name, default))
        return value if 0 < value < float("inf") else default
    except ValueError:
        return default


RELEVANCE_THRESHOLD = score_setting("LDRP_RETRIEVAL_MAX_DISTANCE", 1.5)
MIN_FINAL_SCORE = score_setting("LDRP_RETRIEVAL_MIN_SCORE", 1.5)

# Normal questions may not be much weaker than the best result
MAX_SCORE_GAP = 5.0

# Structured PDFs may need several chunks from the same document.
STRUCTURED_INTENTS = {
    "holiday",
    "contact",
    "faculty",
}


# ============================================================
# CONSTANTS
# ============================================================

MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]


@dataclass(frozen=True)
class KnowledgeBase:
    version: tuple
    index: object
    chunks: list
    by_source: dict
    catalog: CorpusCatalog | None = field(default=None, repr=False, compare=False)
    cache_identity: object = field(default_factory=object, repr=False, compare=False)

    def __post_init__(self):
        if self.catalog is None:
            object.__setattr__(self, "catalog", CorpusCatalog(self.chunks))


_knowledge_base = None
_knowledge_lock = Lock()
_plans = RetrievalCache("retrieval_cache", setting("LDRP_RETRIEVAL_CACHE_SIZE", 256, 1024),
                        setting("LDRP_RETRIEVAL_CACHE_TTL", 180, 86400))


def _file_version(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def get_knowledge_base():
    """Publish a complete pair; requests keep the snapshot they started with."""
    global _knowledge_base
    current = _knowledge_base
    if not _knowledge_lock.acquire(blocking=current is None):
        return current
    try:
        previous = _knowledge_base
        try:
            version = _file_version(INDEX_PATH), _file_version(CHUNKS_PATH)
            if previous and version == previous.version:
                return previous

            same_index = previous is not None and version[0] == previous.version[0]
            same_chunks = previous is not None and version[1] == previous.version[1]
            with measure("faiss_load_ms"):
                loaded = previous.index if same_index else faiss.read_index(str(INDEX_PATH))
            if same_chunks:
                chunks = previous.chunks
            else:
                with measure("chunk_load_ms"), CHUNKS_PATH.open(encoding="utf-8") as file:
                    chunks = json.load(file)

            if (loaded.ntotal != len(chunks) or not chunks
                or version != (_file_version(INDEX_PATH), _file_version(CHUNKS_PATH))):
                raise ValueError("The knowledge base files were updated during the load.")

            # Keep the last valid pair during a rebuild. Metadata-only updates are safe.
            if same_index and any(a["text"] != b["text"] for a, b in zip(chunks, previous.chunks)):
                return previous
            if same_chunks and not np.array_equal(
                loaded.reconstruct_n(0, loaded.ntotal), previous.index.reconstruct_n(0, loaded.ntotal)
            ):
                return previous
        except (OSError, RuntimeError, ValueError):
            if previous is not None:
                return previous
            raise
        by_source = defaultdict(list)
        for row, chunk in enumerate(chunks):
            by_source[chunk["metadata"].get("source")].append(row)
        with measure("catalog_build_ms"):
            _knowledge_base = KnowledgeBase(version, loaded, chunks, dict(by_source))
        return _knowledge_base
    finally:
        _knowledge_lock.release()


def get_keywords(query):
    """Extract useful query keywords."""
    words = normalize(query).split()

    stop_words = {
        "what",
        "is",
        "the",
        "a",
        "an",
        "of",
        "in",
        "on",
        "for",
        "to",
        "and",
        "or",
        "how",
        "when",
        "where",
        "who",
        "which",
        "does",
        "do",
        "was",
        "were",
        "are",
        "can",
        "could",
        "give",
        "tell",
        "me",
        "please",
        "about",
        "from",
        "with",
        "current",
        "information",
        "there",
        "many",
        "much",
    }

    return [
        word
        for word in words
        if word not in stop_words and len(word) >= 3
    ]


def get_requested_month(query):
    """Return the month explicitly mentioned in the question."""
    query_text = normalize(query)

    for month in MONTHS:
        if month in query_text:
            return month

    return None


def get_requested_department(query):
    """
    Return a known department explicitly mentioned in the query.

    This currently focuses on MCA because the LDRP intercom
    directory contains a structured MCA section.
    """
    query_text = normalize(query)

    if "mca" in query_text:
        return "mca"

    if "computer science" in query_text or "cs department" in query_text:
        return "computer science"

    if "electrical" in query_text:
        return "electrical"

    if "mechanical" in query_text:
        return "mechanical"

    if "civil" in query_text:
        return "civil"

    if "ec department" in query_text or "electronics" in query_text:
        return "ec"

    return None


# ============================================================
# KEYWORD SCORE
# ============================================================

def keyword_score(query, text, *, query_text=None, normalized_text=None, keywords=None):
    query_text = normalize(query) if query_text is None else query_text
    document_text = normalize(text) if normalized_text is None else normalized_text
    keywords = get_keywords(query) if keywords is None else keywords

    score = 0

    # Exact complete query
    if query_text and query_text in document_text:
        score += 10

    # Individual keywords
    for keyword in keywords:
        if keyword in document_text:
            score += 2

    # Important phrases
    important_phrases = [
        "software testing",
        "quality assurance",
        "machine learning",
        "artificial intelligence",
        "cloud infrastructure",
        "internet of things",
        "advanced database",
        "database management",
        "data warehousing",
        "advanced networking",
        "digital marketing",
        "cyber security",
        "web development",
        "object oriented",
        "object oriented programming",
        "blockchain",
        "mca faculty",
        "faculty",
        "professor",
        "teaching staff",
        "department",
        "name of faculty",
        "names of faculty",
        "names listed under",
    ]

    for phrase in important_phrases:
        if phrase in query_text and phrase in document_text:
            score += 8

    return score


# ============================================================
# QUERY INTENT
# ============================================================

def detect_query_intent(query):
    query_text = normalize(query)

    if (re.search(r"\b(?:names? listed under|names? of faculty|hod|head of department)\b", query_text)
        and not re.search(r"\b(?:phone|telephone|extension|number)\b", query_text)):
        return "faculty"

    # --------------------------------------------------------
    # FACULTY
    # --------------------------------------------------------

    # --------------------------------------------------------
    # CONTACT / INTERCOM / DIRECTORY
    # Check this BEFORE faculty because queries such as
    # "all department contact list" contain the word
    # "department" but are actually directory requests.
    # --------------------------------------------------------

    contact_terms = [
        "intercom",
        "extension",
        "telephone",
        "phone",
        "contact number",
        "directory",
        "contact list",
        "department contact",
        "department contacts",
        "contact",
        "exam room",
    ]

    if any(term in query_text for term in contact_terms):
        return "contact"

    # --------------------------------------------------------
    # FACULTY
    # --------------------------------------------------------

    faculty_terms = [
        "faculty",
        "professor",
        "teacher",
        "teaching staff",
        "staff",
        "hod",
        "head of department",
        "lecturer",
        "assistant professor",
        "associate professor",
        "mca faculty",
        "names of faculty",
        "name of faculty",
    ]

    if any(term in query_text for term in faculty_terms):
        return "faculty"

    # --------------------------------------------------------
    # HOLIDAY
    # --------------------------------------------------------

    holiday_terms = [
        "holiday",
        "holidays",
        "public holiday",
        "public holidays",
        "holiday list",
        "academic calendar",
        "calendar",
    ]

    if any(term in query_text for term in holiday_terms):
        return "holiday"

    # --------------------------------------------------------
    # MCA ACADEMIC
    # --------------------------------------------------------

    academic_terms = [
        "mca",
        "syllabus",
        "subject",
        "semester",
        "credit",
        "course",
        "software testing",
        "quality assurance",
        "machine learning",
        "artificial intelligence",
        "database",
        "data warehousing",
        "advanced networking",
        "cloud",
        "internet of things",
        "digital marketing",
        "cyber security",
        "blockchain",
        "web development",
    ]

    if any(term in query_text for term in academic_terms):
        return "academic"

    # --------------------------------------------------------
    # GENERAL LDRP
    # --------------------------------------------------------

    ldrp_terms = [
        "ldrp",
        "ldrp itr",
        "institute",
        "college",
        "campus",
        "admission",
        "fees",
        "fee",
        "principal",
        "director",
        "student",
        "placement",
        "examination",
        "exam",
        "academic",
        "program",
        "programme",
        "established",
        "establishment",
        "ksv",
        "kadi sarva vishwavidyalaya",
        "sarva vishwavidyalaya",
    ]

    if any(term in query_text for term in ldrp_terms):
        return "ldrp"

    return "unknown"


def is_likely_ldrp_question(query):
    return detect_query_intent(query) != "unknown"


def select_best_source(query, candidates, intent, knowledge):
    """
    Select the best source for structured questions.

    Important for directory/faculty questions:
    a semantic search can incorrectly prefer the MCA website
    even when the user explicitly asks about the intercom
    directory. In that case, search all chunks for a matching
    directory PDF and choose that source before source-wide
    expansion.
    """

    if not candidates:
        return "", ""

    # Default: the best reranked candidate.
    best = candidates[0]
    best_source = best["metadata"].get("source", "")
    best_source_type = best["metadata"].get("source_type", "")

    query_text = normalize(query)

    # --------------------------------------------------------
    # Explicit directory/intercom request
    # --------------------------------------------------------
    # If the user explicitly asks for an Intercom List or
    # directory, prefer the matching PDF source even if the
    # MCA website has a stronger semantic score.
    # --------------------------------------------------------

    if intent in {"faculty", "contact"} and any(
        term in query_text
        for term in [
            "intercom",
            "directory",
            "intercom list",
            "name of faculty",
            "names listed under",
        ]
    ):

        source_scores = {}

        for idx in knowledge.catalog.directory_rows:
            chunk = knowledge.chunks[idx]
            metadata = chunk.get("metadata", {})
            source = metadata.get("source", "") or ""
            source_type = metadata.get("source_type", "") or ""
            title = metadata.get("title", "") or ""

            if not source:
                continue

            source_text = normalize(f"{source} {title}")
            chunk_text = knowledge.catalog.normalized_text[idx]

            score = 0

            # Strongly prefer an intercom/directory PDF.
            if source_type == "pdf":
                score += 20

            if "intercom" in source_text:
                score += 60

            if "directory" in source_text:
                score += 50

            if "mca" in query_text and "mca" in chunk_text:
                score += 35

            if "name of faculty" in chunk_text:
                score += 30

            if "phone no" in chunk_text or "phone number" in chunk_text:
                score += 15

            if "department" in chunk_text:
                score += 10

            # Use the strongest matching chunk to represent the source.
            previous = source_scores.get(source)
            if previous is None or score > previous["score"]:
                source_scores[source] = {
                    "score": score,
                    "source_type": source_type,
                    "title": title,
                }

        if source_scores:
            preferred_source, info = max(
                source_scores.items(),
                key=lambda item: item[1]["score"],
            )

            if info["score"] > 0:
                return preferred_source, info["source_type"]

    return best_source, best_source_type


# ============================================================
# SOURCE RELEVANCE BOOST
# ============================================================

def source_relevance_boost(query, metadata, text, intent, *, query_text=None, normalized_text=None, combined_source=None):
    query_text = normalize(query) if query_text is None else query_text
    document_text = normalize(text) if normalized_text is None else normalized_text
    if combined_source is None:
        combined_source = " ".join(normalize(metadata.get(key)) for key in ("source", "title", "url"))

    boost = 0

    # --------------------------------------------------------
    # FACULTY
    # --------------------------------------------------------

    if intent == "faculty":

        source_terms = [
            "faculty",
            "staff",
            "department",
            "teacher",
            "professor",
            "academic",
            "mca",
        ]

        if any(term in combined_source for term in source_terms):
            boost += 12

        faculty_text_terms = [
            "professor",
            "assistant professor",
            "associate professor",
            "faculty",
            "hod",
            "head of department",
            "teaching staff",
        ]

        if any(term in document_text for term in faculty_text_terms):
            boost += 8

        # Strong department-specific boost.
        requested_department = get_requested_department(query)

        if requested_department == "mca":
            if "mca" in document_text:
                boost += 30

            # The directory uses a table header such as
            # "Department / Name of faculty / Phone No."
            if "name of faculty" in document_text:
                boost += 15

        if "names listed under" in query_text:
            if "department" in document_text:
                boost += 8

    # --------------------------------------------------------
    # HOLIDAY
    # --------------------------------------------------------

    elif intent == "holiday":

        source_terms = [
            "holiday",
            "calendar",
        ]

        if any(term in combined_source for term in source_terms):
            boost += 12

        if any(
            term in document_text
            for term in [
                "holiday",
                "public holiday",
                "calendar",
            ]
        ):
            boost += 5

    # --------------------------------------------------------
    # CONTACT / INTERCOM
    # --------------------------------------------------------

    elif intent == "contact":

        source_terms = [
            "intercom",
            "directory",
            "telephone",
            "contact",
            "department",
        ]

        if any(term in combined_source for term in source_terms):
            boost += 12

        if any(
            term in document_text
            for term in [
                "extension",
                "intercom",
                "telephone",
                "phone",
            ]
        ):
            boost += 5

    # --------------------------------------------------------
    # ACADEMIC / MCA
    # --------------------------------------------------------

    elif intent == "academic":

        source_terms = [
            "mca",
            "syllabus",
            "academic",
        ]

        if any(term in combined_source for term in source_terms):
            boost += 10

        if any(
            term in document_text
            for term in [
                "semester",
                "credit",
                "subject",
                "course",
                "mca",
            ]
        ):
            boost += 4

    # --------------------------------------------------------
    # GENERAL LDRP
    # --------------------------------------------------------

    elif intent == "ldrp":

        if "ldrp" in combined_source:
            boost += 6

        if "ksv" in combined_source:
            boost += 4

    return boost


# ============================================================
# INTENT BOOST
# ============================================================

def calculate_intent_boost(query, text, intent, *, query_text=None, normalized_text=None):
    """
    Extra score for information that directly answers a
    structured question.
    """

    normalized_query = normalize(query) if query_text is None else query_text
    normalized_text = normalize(text) if normalized_text is None else normalized_text

    boost = 0

    # --------------------------------------------------------
    # HOLIDAY
    # --------------------------------------------------------

    if intent == "holiday":

        requested_month = get_requested_month(query)

        if requested_month and requested_month in normalized_text:
            boost += 25

        if "holiday" in normalized_text:
            boost += 4

        if "public holiday" in normalized_text:
            boost += 4

        if "date" in normalized_text:
            boost += 2

    # --------------------------------------------------------
    # CONTACT
    # --------------------------------------------------------

    elif intent == "contact":

        contact_terms = [
            "extension",
            "intercom",
            "telephone",
            "phone",
            "exam room",
            "directory",
        ]

        for term in contact_terms:
            if term in normalized_query and term in normalized_text:
                boost += 15

        if (
            "all department" in normalized_query
            or "all departments" in normalized_query
            or "department contact" in normalized_query
            or "department contacts" in normalized_query
            or "contact list" in normalized_query
        ):
            if "ldrp institute intercomm list" in normalized_text:
                boost += 40
            if "name of faculty" in normalized_text:
                boost += 25
            if "phone no" in normalized_text:
                boost += 20

    # --------------------------------------------------------
    # FACULTY
    # --------------------------------------------------------

    elif intent == "faculty":

        faculty_terms = [
            "faculty",
            "professor",
            "assistant professor",
            "associate professor",
            "hod",
            "head of department",
            "teacher",
            "teaching staff",
        ]

        for term in faculty_terms:
            if term in normalized_text:
                boost += 10

        # Critical fix:
        # MCA faculty questions must prefer chunks that
        # actually contain the MCA department marker.
        requested_department = get_requested_department(query)

        if requested_department == "mca":
            if "mca" in normalized_text:
                boost += 30

            if "name of faculty" in normalized_text:
                boost += 15

            if "department" in normalized_text:
                boost += 8

    # --------------------------------------------------------
    # ACADEMIC
    # --------------------------------------------------------

    elif intent == "academic":

        academic_terms = [
            "mca",
            "semester",
            "subject",
            "credit",
            "course",
            "syllabus",
        ]

        for term in academic_terms:
            if term in normalized_query and term in normalized_text:
                boost += 5

    return boost


# ============================================================
# CREATE RESULT
# ============================================================

def make_candidate(knowledge, idx, query, query_vector, intent, distance=None, *, query_text=None, keywords=None):
    """Build one reranked candidate from all_chunks.json."""

    chunks = knowledge.chunks
    if idx < 0 or idx >= len(chunks):
        return None

    chunk = chunks[idx]

    metadata = chunk.get("metadata", {})
    text = chunk.get("text", "")
    normalized_text = knowledge.catalog.normalized_text[idx]

    if distance is None:
        difference = query_vector - knowledge.index.reconstruct(int(idx))
        distance = float((difference * difference).sum())

    with measure("keyword_scoring_ms"):
        lexical = keyword_score(query, text, query_text=query_text, normalized_text=normalized_text, keywords=keywords)

    with measure("metadata_ranking_ms"):
        source_boost = source_relevance_boost(
            query, metadata, text, intent, query_text=query_text, normalized_text=normalized_text,
            combined_source=knowledge.catalog.normalized_source[idx],
        )
        intent_boost = calculate_intent_boost(query, text, intent, query_text=query_text, normalized_text=normalized_text)

    final_score = (
        -distance
        + lexical
        + source_boost
        + intent_boost
    )

    return {
        "index": int(idx),
        "chunk_id": chunk.get("chunk_id"),
        "text": text,
        "distance": distance,
        "metadata": metadata,
        "lexical_score": lexical,
        "source_boost": source_boost,
        "intent_boost": intent_boost,
        "final_score": final_score,
    }


# ============================================================
# RETRIEVE
# ============================================================

def retrieve(query, knowledge, query_embedding, intent):
    chunks = knowledge.chunks
    query_text = normalize(query)
    keywords = get_keywords(query)
    limit = TOP_K
    if TOP_K == 5 and re.search(r"\b(?:compare|all|entire|list|overview)\b", query_text):
        limit = 10


    # ========================================================
    # STEP 1: QUERY EMBEDDING
    # ========================================================

    query_vector = query_embedding[0]

    # ========================================================
    # STEP 2: INITIAL FAISS SEARCH
    # ========================================================

    with measure("faiss_ms"):
        distances, indices = knowledge.index.search(query_embedding, min(CANDIDATE_K, len(chunks)))

    candidates = []

    for distance, idx in zip(
        distances[0],
        indices[0],
    ):

        if idx < 0 or idx >= len(chunks):
            continue

        candidate = make_candidate(

            knowledge,
            int(idx),
            query,
            query_vector,
            intent,
            distance=float(distance),
            query_text=query_text,
            keywords=keywords,
        )

        if candidate is not None:
            candidates.append(candidate)

    if not candidates:
        return []

    # ========================================================
    # STEP 3: SORT INITIAL RESULTS
    # ========================================================

    candidates.sort(
        key=lambda item: item["final_score"],
        reverse=True,
    )

    # The posting list supplements weak lexical coverage without another scan.
    if candidates[0]["lexical_score"] < 4:
        with measure("keyword_lookup_ms"):
            rows = knowledge.catalog.keyword_rows(keywords, {item["index"] for item in candidates})
        for row in rows:
            candidates.append(make_candidate(knowledge, row, query, query_vector, intent,
                                              query_text=query_text, keywords=keywords))
        if rows:
            candidates.sort(key=lambda item: item["final_score"], reverse=True)

    # ========================================================
    # STEP 4: BEST SOURCE
    # ========================================================

    best_source, best_source_type = select_best_source(
        query,
        candidates,
        intent,
        knowledge,
    )


    # ========================================================
    # STEP 5: SOURCE-WIDE EXPANSION
    # ========================================================
    #
    # For holiday lists, directories and faculty documents,
    # searching only the top 30 FAISS candidates is not enough.
    #
    # We scan ALL chunks belonging to the best document.
    # ========================================================

    if (
        intent in STRUCTURED_INTENTS
        and best_source
        and best_source_type == "pdf"
    ):


        existing_indexes = {
            item["index"]
            for item in candidates
        }

        source_indexes = knowledge.by_source.get(best_source, ())

        for idx in source_indexes:

            if idx in existing_indexes:
                continue

            candidate = make_candidate(

                knowledge,
                idx,
                query,
                query_vector,
                intent,
                query_text=query_text,
                keywords=keywords,
            )

            if candidate is None:
                continue

            candidates.append(candidate)


    # ========================================================
    # STEP 6: SORT ALL CANDIDATES
    # ========================================================

    candidates.sort(
        key=lambda item: item["final_score"],
        reverse=True,
    )

    # ========================================================
    # STEP 7: FINAL SELECTION
    # ========================================================

    results = []

    # --------------------------------------------------------
    # STRUCTURED DOCUMENT MODE
    # --------------------------------------------------------

    if (
        intent in STRUCTURED_INTENTS
        and best_source
    ):

        same_source_candidates = [
            candidate
            for candidate in candidates
            if candidate["metadata"].get("source", "")
            == best_source
        ]

        # Remove duplicate indexes
        unique_candidates = {}

        for candidate in same_source_candidates:

            idx = candidate["index"]

            if idx not in unique_candidates:
                unique_candidates[idx] = candidate

        same_source_candidates = list(
            unique_candidates.values()
        )

        # ----------------------------------------------------
        # HOLIDAY: prioritize requested month
        # ----------------------------------------------------

        if intent == "holiday":

            requested_month = get_requested_month(query)


            month_matches = []
            neighboring_chunks = []
            other_chunks = []

            matching_indexes = set()

            if requested_month:

                for candidate in same_source_candidates:

                    text = normalize(
                        candidate["text"]
                    )

                    if requested_month in text:

                        candidate["intent_boost"] += 25
                        candidate["final_score"] += 25

                        month_matches.append(candidate)

                        matching_indexes.add(
                            candidate["index"]
                        )

                # Add adjacent chunks around matching month.
                for candidate in same_source_candidates:

                    idx = candidate["index"]

                    if idx in matching_indexes:
                        continue

                    if any(
                        abs(idx - match_idx) <= 1
                        for match_idx in matching_indexes
                    ):

                        candidate["intent_boost"] += 8
                        candidate["final_score"] += 8

                        neighboring_chunks.append(
                            candidate
                        )

                for candidate in same_source_candidates:

                    idx = candidate["index"]

                    if (
                        idx in matching_indexes
                        or candidate in neighboring_chunks
                    ):
                        continue

                    other_chunks.append(candidate)

                month_matches.sort(
                    key=lambda item: item["final_score"],
                    reverse=True,
                )

                neighboring_chunks.sort(
                    key=lambda item: item["index"]
                )

                other_chunks.sort(
                    key=lambda item: item["final_score"],
                    reverse=True,
                )

                same_source_candidates = (
                    month_matches
                    + neighboring_chunks
                    + other_chunks
                )


            else:

                same_source_candidates.sort(
                    key=lambda item: item["final_score"],
                    reverse=True,
                )

        # ----------------------------------------------------
        # FACULTY: prioritize requested department
        # ----------------------------------------------------

        elif intent == "faculty":

            requested_department = get_requested_department(query)


            if requested_department == "mca":

                mca_candidates = []
                neighboring_chunks = []
                same_page_chunks = []
                other_chunks = []

                mca_indexes = set()
                mca_pages = set()

                # ------------------------------------------------
                # IMPORTANT:
                # A directory can contain many unrelated entries
                # containing the word "MCA" (for example MCA colleges,
                # MCA labs, or MCA buildings). For an LDRP Intercom
                # faculty query, first locate the actual LDRP
                # Institute Intercomm List table.
                # ------------------------------------------------

                directory_table_pages = set()

                for candidate in same_source_candidates:

                    text = normalize(candidate["text"])
                    page = candidate["metadata"].get("page")

                    if page is None:
                        continue

                    # The actual LDRP faculty directory table.
                    if (
                        "ldrp institute intercomm list" in text
                        or "name of faculty" in text
                    ):
                        directory_table_pages.add(str(page))

                # If the table header was split into another chunk,
                # search the complete selected PDF as a fallback.
                if not directory_table_pages:

                    for idx in knowledge.by_source.get(best_source, ()):
                        chunk = chunks[idx]

                        metadata = chunk.get("metadata", {})

                        if metadata.get("source", "") != best_source:
                            continue

                        text = knowledge.catalog.normalized_text[idx]
                        page = metadata.get("page")

                        if page is None:
                            continue

                        if (
                            "ldrp institute intercomm list" in text
                            or "name of faculty" in text
                        ):
                            directory_table_pages.add(str(page))


                # First find MCA chunks belonging to the actual
                # LDRP Intercomm faculty table.
                for candidate in same_source_candidates:

                    text = normalize(candidate["text"])
                    page = candidate["metadata"].get("page")

                    if "mca" not in text:
                        continue

                    page_is_directory = (
                        page is not None
                        and str(page) in directory_table_pages
                    )

                    if page_is_directory:

                        # Very strong boost: MCA + actual LDRP
                        # Intercomm faculty table.
                        candidate["intent_boost"] += 80
                        candidate["final_score"] += 80

                        mca_candidates.append(candidate)
                        mca_indexes.add(candidate["index"])

                        if page is not None:
                            mca_pages.add(str(page))

                # If the table header could not be associated with a
                # page, fall back to MCA chunks, but keep the old logic.
                if not mca_candidates:

                    for candidate in same_source_candidates:

                        text = normalize(candidate["text"])
                        page = candidate["metadata"].get("page")

                        if "mca" in text:

                            candidate["intent_boost"] += 40
                            candidate["final_score"] += 40

                            mca_candidates.append(candidate)
                            mca_indexes.add(candidate["index"])

                            if page is not None:
                                mca_pages.add(str(page))

                # The MCA directory is a table. Its department name
                # and the faculty rows can be split across several
                # chunks. Therefore include ALL chunks from the same
                # PDF page(s), not just +/- 1 chunk.
                for candidate in same_source_candidates:

                    idx = candidate["index"]
                    page = candidate["metadata"].get("page")

                    if idx in mca_indexes:
                        continue

                    if page is not None and str(page) in mca_pages:
                        candidate["intent_boost"] += 25
                        candidate["final_score"] += 25
                        same_page_chunks.append(candidate)
                        continue

                    # Also include a wider local window in case the
                    # PDF parser assigns nearby rows to different pages
                    # or page metadata is missing.
                    if any(
                        abs(idx - mca_idx) <= 3
                        for mca_idx in mca_indexes
                    ):
                        candidate["intent_boost"] += 18
                        candidate["final_score"] += 18
                        neighboring_chunks.append(candidate)

                for candidate in same_source_candidates:

                    idx = candidate["index"]

                    if (
                        idx in mca_indexes
                        or candidate in same_page_chunks
                        or candidate in neighboring_chunks
                    ):
                        continue

                    other_chunks.append(candidate)

                mca_candidates.sort(
                    key=lambda item: item["final_score"],
                    reverse=True,
                )

                same_page_chunks.sort(
                    key=lambda item: item["index"]
                )

                neighboring_chunks.sort(
                    key=lambda item: item["index"]
                )

                other_chunks.sort(
                    key=lambda item: item["final_score"],
                    reverse=True,
                )

                # IMPORTANT:
                # For MCA faculty queries, the actual LDRP Intercomm
                # table is authoritative for this question. Put its
                # MCA chunks first, then the remaining chunks from the
                # same table page, then nearby chunks.
                same_source_candidates = (
                    mca_candidates
                    + same_page_chunks
                    + neighboring_chunks
                    + other_chunks
                )


            else:

                same_source_candidates.sort(
                    key=lambda item: item["final_score"],
                    reverse=True,
                )

        # ----------------------------------------------------
        # CONTACT / DIRECTORY
        # ----------------------------------------------------

        else:

            # For an "all department contact list" request,
            # semantic TOP_K retrieval is not enough because the
            # answer is a multi-row directory/table. Locate the
            # actual LDRP Intercomm table page(s) and include all
            # chunks from those pages.
            query_text = normalize(query)
            is_directory_overview = (
                intent == "contact"
                and (
                    "all department" in query_text
                    or "all departments" in query_text
                    or "department contact" in query_text
                    or "department contacts" in query_text
                    or "contact list" in query_text
                    or "all contact" in query_text
                )
            )

            if is_directory_overview:

                directory_pages = set()

                # Search the complete selected PDF for the table header.
                for idx in knowledge.by_source.get(best_source, ()):
                    chunk = chunks[idx]

                    metadata = chunk.get("metadata", {})

                    if metadata.get("source", "") != best_source:
                        continue

                    page = metadata.get("page")
                    text = knowledge.catalog.normalized_text[idx]

                    if page is None:
                        continue

                    if (
                        "ldrp institute intercomm list" in text
                        or "name of faculty" in text
                        or "phone no" in text
                        and "department" in text
                    ):
                        directory_pages.add(int(page))

                # Include adjacent page(s) because PDF table headers
                # and rows can be split across page boundaries.
                expanded_pages = set(directory_pages)
                for page in list(directory_pages):
                    expanded_pages.add(page - 1)
                    expanded_pages.add(page + 1)

                directory_candidates = [
                    candidate
                    for candidate in same_source_candidates
                    if candidate["metadata"].get("page") is not None
                    and int(candidate["metadata"].get("page")) in expanded_pages
                ]

                # If header detection failed, fall back to all directory
                # PDF candidates sorted by relevance.
                if directory_candidates:

                    for candidate in directory_candidates:
                        candidate["intent_boost"] += 35
                        candidate["final_score"] += 35

                    directory_candidates.sort(
                        key=lambda item: (
                            int(item["metadata"].get("page", 9999)),
                            item["index"],
                        )
                    )

                    same_source_candidates = directory_candidates


            else:

                same_source_candidates.sort(
                    key=lambda item: item["final_score"],
                    reverse=True,
                )

        # ----------------------------------------------------
        # Select results. Directory overview gets a larger limit.
        # ----------------------------------------------------

        query_text = normalize(query)
        is_directory_overview = (
            intent == "contact"
            and (
                "all department" in query_text
                or "all departments" in query_text
                or "department contact" in query_text
                or "department contacts" in query_text
                or "contact list" in query_text
                or "all contact" in query_text
            )
        )

        selection_limit = (
            DIRECTORY_OVERVIEW_K
            if is_directory_overview
            else limit
        )

        for candidate in same_source_candidates:

            results.append(candidate)

            if len(results) >= selection_limit:
                break

    # --------------------------------------------------------
    # NORMAL RETRIEVAL MODE
    # --------------------------------------------------------

    else:

        best_score = candidates[0]["final_score"]

        for candidate in candidates:

            score = candidate["final_score"]
            distance = candidate["distance"]

            # Don't include extremely weak results.
            if best_score - score > MAX_SCORE_GAP:
                continue

            if (
                score < MIN_FINAL_SCORE
                and distance > RELEVANCE_THRESHOLD
            ):
                continue

            results.append(candidate)

            if len(results) >= limit:
                break

    # ========================================================
    # STEP 8: DEBUG
    # ========================================================


    return results


# ============================================================
# BUILD RAG CONTEXT
# ============================================================

def build_context(results):
    parts = []
    for number, result in enumerate(results, start=1):
        metadata = result["metadata"]
        title = metadata.get("title") or metadata.get("source") or "LDRP"
        page = metadata.get("page")
        label = f"[{number}] {title}" + (f", page {page}" if page else "")
        parts.append(f"{label}\n{result['text']}")
    return "\n\n".join(parts)


_SEMESTER = re.compile(r"\bsem(?:ester)?\s*(iv|iii|ii|i|[1-4])\b", re.I)
_SEMESTER_NUMBERS = {"i": "1", "ii": "2", "iii": "3", "iv": "4"}


def syllabus_evidence(question, knowledge):
    text = normalize(question)
    course = re.search(r"\bmca[\s-]*(\d{2})(?:\s*\(([a-d])\))?", question, re.I)
    semesters = _SEMESTER.findall(text)
    if course:
        code, option = course.groups()
        suffix = rf"\s*\({option}\)" if option else ""
        anchor = re.compile(rf"\bmca[\s-]*{code}\b{suffix}", re.I)
    elif len(semesters) == 1 and not re.search(r"\b(?:compare|versus|vs)\b", text):
        number = _SEMESTER_NUMBERS.get(semesters[0], semesters[0])
        roman = {"1": "i", "2": "ii", "3": "iii", "4": "iv"}[number]
        anchor = re.compile(rf"\b(?:mca[\s-]*{number}\d|semester[\W]+{roman}\b)", re.I)
    else:
        return []
    return [
        {**knowledge.chunks[row], "distance": None, "final_score": None}
        for row in knowledge.by_source.get("mca_syllabus.pdf", ())
        if anchor.search(knowledge.chunks[row]["text"])
    ]


def syllabus_subjects(question, knowledge):
    text = normalize(question)
    semesters = _SEMESTER.findall(text)
    if not re.search(r"\bmca\b", text) or len(semesters) != 1:
        return None
    # Limit the direct answer to semester lists. Keep detailed syllabus
    # questions on the regular retrieval path.
    remaining = set(_SEMESTER.sub(" ", text).split())
    list_words = {
        "mca", "ldrp", "itr", "ksv", "what", "are", "the", "subjects", "subject",
        "courses", "course", "list", "of", "for", "in", "show", "me", "please",
        "give", "tell", "can", "you", "which", "has", "does", "have", "and",
        "at", "all", "syllabus",
    }
    if remaining - list_words:
        return None

    semester = _SEMESTER_NUMBERS.get(semesters[0], semesters[0])
    # Require the credit line after each title to reject rows cut off at a
    # chunk boundary. Overlapping chunks carry the complete rows.
    course_row = re.compile(rf"^MCA-({semester}\d)(?:\(([A-D])\))?\n([^\n]+)\n\d+\n", re.M)
    subjects = {}
    sources = {}
    for row in syllabus_evidence(question, knowledge):
        source = row["metadata"]
        for code, group, title in course_row.findall(row["text"]):
            if (code, group) in subjects:
                continue
            page = (source["source"], source["page"])
            number, _ = sources.setdefault(page, (len(sources) + 1, source))
            subjects[code, group] = f"- **MCA-{code}{group}** — {title} [{number}]"
    if not subjects:
        return None

    parts = [f"## MCA Semester {semester} subjects"]
    parts.extend(subjects[key] for key in sorted(subjects) if not key[1])
    groups = sorted({group for _, group in subjects if group})
    if groups:
        parts.append("\n### Electives (one group)" if semester == "2" else "\n### Electives (choose one)")
        for group in groups:
            if semester == "2":
                parts.append(f"\n**Group {group}**")
            parts.extend(subjects[key] for key in sorted(subjects) if key[1] == group)
    return "\n".join(parts), [source for _, source in sources.values()]


def deduplicate_context(results):
    seen = set()
    selected = []
    remaining = 11000
    for result in results:
        text = result["text"]
        key = " ".join(text.casefold().split())
        if not key or key in seen or (selected and len(text) > remaining):
            continue
        seen.add(key)
        selected.append(result)
        remaining -= len(text)
    return selected


def has_good_local_match(results):

    if not results:
        return False

    best = results[0]

    best_distance = best["distance"]
    best_score = best["final_score"]
    best_keyword = best["lexical_score"]
    best_source_boost = best["source_boost"]


    # Strong semantic match
    if best_distance <= RELEVANCE_THRESHOLD:
        return True

    # Strong lexical match
    if (
        best_keyword >= 4
        and best_score >= MIN_FINAL_SCORE
    ):
        return True

    # Strong source match
    if (
        best_source_boost >= 10
        and best_score >= MIN_FINAL_SCORE
    ):
        return True

    return False


# ============================================================
# ASK QUESTION
# ============================================================

def _find_institutional_rows(question, knowledge):
    intent = detect_query_intent(question)
    with measure("retrieval_ms"):
        results = syllabus_evidence(question, knowledge)
        if not results:
            query_embedding = encode_query(question)
            results = retrieve(question, knowledge, query_embedding, intent)
            if intent == "holiday" and (year := re.search(r"\b20\d{2}\b", question)):
                results = [
                    item for item in results
                    if year.group() in item["text"] or year.group() in (item["metadata"].get("source") or "")
                ]
            if not has_good_local_match(results):
                return ()
            results = expand_context(question, results, knowledge, query_embedding[0], intent)
        return tuple(
            row for row in deduplicate_context(results)
            if row["metadata"].get("collection") != RESEARCH_COLLECTION
        )


def keyword_evidence(question, knowledge):
    """Find a small set of lexical matches without loading the embedding model."""
    keywords = set(get_keywords(question)) - {"ldrp", "ksv", "itr"}
    if len(keywords) == 1:
        term = next(iter(keywords))
        rows = knowledge.catalog.terms.get(term, ())
        if len(rows) > len(knowledge.chunks) // 2:
            return []
        matching_titles = [
            knowledge.chunks[index] for index in rows
            if term in normalize(knowledge.chunks[index]["metadata"].get("title")).split()
            and knowledge.chunks[index]["metadata"].get("collection") != RESEARCH_COLLECTION
        ]
        matching_titles.sort(key=lambda row: (
            set(normalize(row["metadata"].get("title")).split()) - {"ldrp", "ksv", "itr"} != {term},
            not row["metadata"].get("url"),
        ))
        return matching_titles[:8]
    candidate_rows = knowledge.catalog.keyword_rows(keywords, (), limit=8)
    return [
        knowledge.chunks[index] for index in candidate_rows
        if knowledge.chunks[index]["metadata"].get("collection") != RESEARCH_COLLECTION
    ]


_RESEARCH_QUERY_FILLER = {
    "ldrp", "itr", "ksv", "college", "institute", "year", "latest",
    "explain", "details", "list", "show", "students",
}
_TABLE_HEADER = re.compile(
    r"^(?:branch|field|cost item|activity|semester|category|course code|code|training / activity|"
    r"historical season \d+ milestone|office / role|item|programme)\s*\|",
    re.I,
)


def _research_terms(words):
    return {
        word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word
        for word in words
    }


def _research_query_terms(question):
    years = set(re.findall(r"\b20\d{2}\b", question))
    return _research_terms(set(get_keywords(question)) - _RESEARCH_QUERY_FILLER - years), years


def research_evidence(question, knowledge):
    catalog = getattr(knowledge, "catalog", None)
    if not catalog or not catalog.research_rows:
        return []
    terms, years = _research_query_terms(question)
    if not terms:
        return []

    candidates = []
    for index in catalog.research_rows:
        row = knowledge.chunks[index]
        heading = _research_terms(normalize(row["metadata"].get("section")).split())
        body = row["text"].partition("\n")[2]
        words = _research_terms(normalize(body).split())
        overlap = terms & (heading | words)
        if len(overlap) < min(2, len(terms)) or len(overlap) * 2 < len(terms):
            continue
        if years and not all(re.search(rf"\b{year}\b", body) for year in years):
            continue
        score = len(overlap) + 0.8 * len(terms & heading)
        candidates.append((score, index))
    if not candidates:
        return []

    if embeddings_ready():
        vector = encode_query(question)[0]
        candidates = [
            (score - 0.35 * float(np.square(knowledge.index.reconstruct(index) - vector).sum()), index)
            for score, index in candidates
        ]
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return [knowledge.chunks[index] for _, index in candidates[:5]]


def research_answer(question, rows):
    terms, years = _research_query_terms(question)
    query_words = normalize(question).split()
    phrases = {
        (left, right) for left, right in zip(query_words, query_words[1:])
        if _research_terms((left, right)) <= terms
    }
    numeric = bool(re.search(r"\b(?:how many|how much|count|number|intake|fees?|duration|credits?|marks|codes?)\b", question, re.I))
    passages = []
    for rank, row in enumerate(rows):
        source = row["metadata"]
        heading = source.get("section") or ""
        section = _research_terms(normalize(heading).split())
        if years and "undated" in section:
            continue
        lines = row["text"].splitlines()[1:]
        header = []
        scope = ""
        for line in lines:
            if _TABLE_HEADER.match(line):
                header = line.split(" | ")
                continue
            if line.startswith("Record scope:"):
                scope = line.removeprefix("Record scope:").strip()
                continue
            cells = line.split(" | ")
            table_row = bool(header) and len(cells) == len(header)
            line_words = normalize(line).split()
            words = _research_terms(line_words)
            if table_row:
                words.update(_research_terms(normalize(" ".join(header)).split()))
            overlap = terms & words
            if not overlap:
                continue
            score = 3 * len(overlap) + len(terms & section) - 0.2 * rank
            score += 2 * len(phrases & set(zip(line_words, line_words[1:])))
            if numeric and re.search(r"\d", line):
                score += 1.5
            if years and all(re.search(rf"\b{year}\b", f"{line} {scope}") for year in years):
                score += 1.5
            if table_row:
                fields = ", ".join(f"{label.lower()}: {value}" for label, value in zip(header[1:], cells[1:]))
                text = f"**{cells[0]}** — {fields.rstrip('.')}."
                if scope:
                    text += f" {scope}"
            else:
                text = line if len(cells) == 1 else " — ".join(cells)
            passages.append((score, text, source))

    if not passages:
        return "I found related research pages, but couldn't identify a passage that answers this question.", [
            row["metadata"] for row in rows[:2]
        ]

    passages.sort(key=lambda item: item[0], reverse=True)
    best_score = passages[0][0]
    score_margin = 2 if not numeric or re.search(r"\b(?:all|both|compare|each|list)\b", question, re.I) else 1.5
    seen = set()
    sources = []
    excerpts = []
    for score, text, source in passages:
        if score < best_score - score_margin or len(excerpts) >= 3:
            break
        key = normalize(text)
        if key in seen:
            continue
        seen.add(key)
        if source not in sources:
            sources.append(source)
        excerpts.append(f"{text} [{sources.index(source) + 1}]")
    answer = excerpts[0] if len(excerpts) == 1 else "\n\n".join(f"- {item}" for item in excerpts)
    return answer, sources


def prepare_institutional(question, knowledge):
    fingerprint = public_query_key(question)
    key = (knowledge.version, knowledge.cache_identity, TOP_K, fingerprint) if fingerprint else None
    results = _plans.compute(key, lambda: _find_institutional_rows(question, knowledge))
    if not results:
        return None
    # Build prompts and source payloads per request; the cache holds only public evidence rows.
    with measure("context_build_ms"):
        prompt = build_rag_prompt(question, build_context(results))
    return {
        "prompt": prompt,
        "evidence": [{"text": item["text"], "metadata": dict(item["metadata"])} for item in results],
        "sources": [
            {
                "chunk_id": result["chunk_id"],
                **{key: result["metadata"].get(key) for key in ("source", "source_type", "title", "url", "page")},
                "distance": result["distance"],
                "relevance_score": result["final_score"],
            }
            for result in results
        ],
        "needs_web_search": False,
    }


def ask_question(question):
    """Maintain the synchronous retriever entry point for existing callers."""
    import asyncio
    from contextlib import aclosing

    from rag.answering import AnswerService, result_data
    from rag.llm import configured_providers, create_client

    if not question or not question.strip():
        return result_data("Please enter a question.")

    async def answer():
        async with create_client() as client:
            service = AnswerService(client, generation_available=bool(configured_providers()))
            try:
                async with aclosing(service.events(None, question)) as events:
                    async for kind, value in events:
                        if kind == "result":
                            return value
            finally:
                service.close()

    return asyncio.run(answer())


def expand_context(question, results, knowledge, query_vector, intent):
    chunks = knowledge.chunks
    normalized_question = normalize(question)
    fee_terms = [
        "fee", "fees", "tuition", "cost", "price", "b e",
        "b tech", "engineering", "admission fee",
    ]
    is_fee_question = any(
        term in normalized_question for term in fee_terms
    )

    if is_fee_question:
        existing_indexes = {
            result.get("index") for result in results
            if result.get("index") is not None
        }
        expanded_results = list(results)

        # Reuse one query embedding to score any adjacent chunks
        # with the same scoring logic as normal retrieval.

        guide_name = "ldrp itr gandhinagar comprehensive guide 2026 pdf"

        for result in list(results):
            metadata = result.get("metadata", {})
            source = str(metadata.get("source", ""))
            source_normalized = normalize(source)
            result_text = normalize(result.get("text", ""))

            # Only expand the institute guide when a selected result
            # is actually fee-related; do not expand unrelated PDFs.
            if guide_name not in source_normalized:
                continue
            if not any(
                term in result_text
                for term in ("fee", "fees", "tuition", "b e", "b tech", "engineering")
            ):
                continue

            current_index = result.get("index")
            if not isinstance(current_index, int):
                continue

            for adjacent_index in (current_index - 1, current_index + 1):
                if adjacent_index < 0 or adjacent_index >= len(chunks):
                    continue
                if adjacent_index in existing_indexes:
                    continue

                adjacent_chunk = chunks[adjacent_index]
                adjacent_metadata = adjacent_chunk.get("metadata", {})
                adjacent_source = str(adjacent_metadata.get("source", ""))

                # Chunk indexes are only considered adjacent when they
                # belong to exactly the same source document.
                if adjacent_source != source:
                    continue

                adjacent_text = str(adjacent_chunk.get("text", ""))
                if not adjacent_text.strip():
                    continue

                adjacent_result = make_candidate(

                    knowledge,
                    adjacent_index,
                    question,
                    query_vector,
                    intent,
                )
                if adjacent_result is None:
                    continue

                expanded_results.append(adjacent_result)
                existing_indexes.add(adjacent_index)

        if len(expanded_results) > len(results):
            # Keep the strongest matching chunks near the top while
            # retaining the adjacent table continuation in the context.
            expanded_results.sort(
                key=lambda item: item.get("final_score", 0),
                reverse=True,
            )
            results = expanded_results

    # ========================================================
    # SCHOLARSHIP CONTEXT EXPANSION
    # ========================================================
    # Scholarship guidance is often several paragraphs/table rows in
    # one guide section. Semantic top-K retrieval can select the guide
    # cover/general overview instead of the actual scholarship section.
    # Search the loaded chunks directly for scholarship-specific evidence
    # and include matching chunks plus nearby chunks from the same PDF.

    scholarship_terms = (
        "scholarship",
        "sebc",
        "ddcw",
        "mysy",
        "mukhyamantri yuva swavalamban",
        "cmss",
        "chief minister scholarship",
        "national scholarship portal",
        "income certificate",
        "financial assistance",
        "post matric",
        "post ssc",
        "educational schemes",
        "merit means",
    )
    is_scholarship_question = any(
        term in normalized_question for term in scholarship_terms
    )

    if is_scholarship_question:

        existing_indexes = {
            result.get("index") for result in results
            if result.get("index") is not None
        }
        original_results = list(results)
        scholarship_matches = []
        guide_name = "ldrp itr gandhinagar comprehensive guide 2026 pdf"

        # First identify scholarship-related chunks in the comprehensive
        # guide. Keep the matching source grounded in the actual metadata.
        guide_rows = (row for source, rows in knowledge.by_source.items() if guide_name in normalize(source) for row in rows)
        for chunk_index in guide_rows:
            normalized_chunk_text = knowledge.catalog.normalized_text[chunk_index]
            if not any(term in normalized_chunk_text for term in scholarship_terms):
                continue

            candidate = make_candidate(

                knowledge,
                chunk_index,
                question,
                query_vector,
                intent,
            )
            if candidate is None:
                continue

            # Prioritize explicit scholarship evidence over generic guide
            # chunks. This changes ranking only, not the source text.
            candidate["final_score"] += 25
            candidate["intent_boost"] = candidate.get("intent_boost", 0) + 25
            scholarship_matches.append(candidate)

        # Include one adjacent chunk on either side of each match, but
        # only when it belongs to the same source document. This protects
        # section headings, table continuations, and explanatory notes.
        additions = {}
        for candidate in scholarship_matches:
            source = str(candidate.get("metadata", {}).get("source", ""))
            match_index = candidate.get("index")
            for nearby_index in (match_index - 1, match_index + 1):
                if nearby_index < 0 or nearby_index >= len(chunks):
                    continue
                if nearby_index in existing_indexes or nearby_index in additions:
                    continue

                nearby_chunk = chunks[nearby_index]
                nearby_metadata = nearby_chunk.get("metadata", {})
                if str(nearby_metadata.get("source", "")) != source:
                    continue
                if not str(nearby_chunk.get("text", "")).strip():
                    continue

                nearby_candidate = make_candidate(

                    knowledge,
                    nearby_index,
                    question,
                    query_vector,
                    intent,
                )
                if nearby_candidate is not None:
                    additions[nearby_index] = nearby_candidate

        # Keep existing top results and add up to 12 section-specific
        # chunks. This avoids sending an entire PDF to the language model.
        scholarship_matches.sort(
            key=lambda item: item.get("final_score", 0),
            reverse=True,
        )
        selected_topic_results = []
        for candidate in scholarship_matches:
            if candidate["index"] not in existing_indexes:
                selected_topic_results.append(candidate)
                existing_indexes.add(candidate["index"])
            if len(selected_topic_results) >= 8:
                break

        for candidate in sorted(additions.values(), key=lambda item: item["index"]):
            if candidate["index"] not in existing_indexes and len(selected_topic_results) < 12:
                selected_topic_results.append(candidate)
                existing_indexes.add(candidate["index"])

        if selected_topic_results:
            results = original_results + selected_topic_results
    return results
