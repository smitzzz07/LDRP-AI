"""Read-only metadata and keyword lookups tied to a single FAISS snapshot."""

import re
from collections import Counter, defaultdict

from rag.knowledge_evidence import COURSES, DEPARTMENTS, TOPICS
from rag.research_pdf import RESEARCH_COLLECTION


def normalize(text):
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", str(text or "").lower()).split())


def patterns(options):
    return {key: re.compile(r"\b(?:" + value + r")\b", re.I) for key, value in options.items()}


_SCOPES = {"category": patterns(TOPICS), "course": patterns(COURSES), "department": patterns(DEPARTMENTS)}


class CorpusCatalog:
    def __init__(self, chunks, base=None):
        self.normalized_text = list(base.normalized_text) if base else []
        self.normalized_source = list(base.normalized_source) if base else []
        self.directory_rows = list(base.directory_rows) if base else []
        self.research_rows = list(base.research_rows) if base else []
        self.verified = set(base.verified) if base else set()
        self.unknown_year = set(base.unknown_year) if base else set()
        self.by_year = defaultdict(set, {year: set(rows) for year, rows in base.by_year.items()} if base else {})
        self.fields = {name: defaultdict(set, {key: set(rows) for key, rows in base.fields[name].items()} if base else {})
                       for name in _SCOPES}
        self.terms = defaultdict(list, {term: list(rows) for term, rows in base.terms.items()} if base else {})
        for row, item in enumerate(chunks, start=len(self.normalized_text)):
            metadata = item["metadata"]
            text = item["text"]
            material = f"{metadata.get('title') or ''} {text}"
            normalized = normalize(text)
            source_title = f"{normalize(metadata.get('source'))} {normalize(metadata.get('title'))}"
            self.normalized_text.append(normalized)
            if metadata.get("collection") == RESEARCH_COLLECTION:
                self.research_rows.append(row)
            self.normalized_source.append(f"{source_title} {normalize(metadata.get('url'))}")
            if metadata.get("source_type") == "pdf" or any(term in source_title for term in ("intercom", "directory")) or any(
                term in normalized for term in ("mca", "name of faculty", "phone no", "department")
            ):
                self.directory_rows.append(row)
            if metadata.get("verification_status") == "verified":
                self.verified.add(row)
            year = metadata.get("academic_year")
            if isinstance(year, int):
                self.by_year[year].add(row)
            else:
                self.unknown_year.add(row)
            for name, options in _SCOPES.items():
                for key, pattern in options.items():
                    if pattern.search(material):
                        self.fields[name][key].add(row)
            for term in set(normalized.split()):
                if len(term) > 2 and term not in {"ldrp", "ksv"}:
                    self.terms[term].append(row)

    def scoped(self, gap, *, verified_only):
        candidates = self.fields["category"].get(gap.category, set())
        if verified_only:
            candidates = candidates & self.verified
        if gap.course:
            candidates = candidates & self.fields["course"].get(gap.course, set())
        if gap.department:
            candidates = candidates & self.fields["department"].get(gap.department, set())
        if gap.year and gap.category != "fees":
            # Legacy sources can hold dates in prose; leave those for the evidence validator.
            candidates = candidates & (self.unknown_year | self.by_year.get(gap.year, set()))
        return sorted(candidates)

    def keyword_rows(self, keywords, existing, limit=5):
        counts = Counter()
        relevance = Counter()
        for word in set(keywords):
            rows = self.terms.get(word, ())
            if len(rows) > len(self.normalized_text) // 2:
                continue
            for row in rows:
                if row not in existing:
                    counts[row] += 1
                    relevance[row] += 1 / len(rows)
        matches = (row for row in counts if counts[row] >= 2)
        return sorted(matches, key=lambda row: (-counts[row], -relevance[row], row))[:limit]
