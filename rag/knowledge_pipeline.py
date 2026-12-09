"""Public institutional enrichment and read-only FAISS snapshot publication."""

import hashlib
import json
import logging
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import replace
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

from rag.embedding_model import MODEL_NAME, encode_texts, get_embedding_model
from rag.knowledge_evidence import (TOPICS, Gap, digest, facts, freshness, labelled_date,
                                     match_any, structure_chunks, sufficient, text_year)
from rag.knowledge_sources import Crawler, INJECTION, SEEDS, SOURCES, SourceError, clean, normalize_url, parse_html, parse_pdf
from rag.knowledge_store import KnowledgeStore, scope_key
from rag.performance import measure
from rag.retrieval_index import CorpusCatalog


logger = logging.getLogger("uvicorn.error")
AUTHORITY = {
    "fees": {"LDRP", "KSV", "FRC", "ACPC"},
    "admissions": {"LDRP", "KSV", "ACPC"}, "eligibility": {"LDRP", "KSV", "ACPC"},
    "courses": {"LDRP", "KSV", "AICTE", "ACPC"}, "regulations": {"LDRP", "KSV", "AICTE", "ACPC"},
}


def setting(name, default, lower, upper):
    try:
        return min(upper, max(lower, int(os.getenv(name, default))))
    except ValueError:
        return default


def gap_from_scope(value):
    institution, category, course, department, year = value.split("|")
    return Gap(category, institution, course or None, department or None, int(year) if year else None)


def embed_windows(texts):
    import numpy as np

    model = get_embedding_model()
    window = model.max_seq_length - model.tokenizer.num_special_tokens_to_add(pair=False) - 8
    spans = []
    owners = []
    for slot, text in enumerate(texts):
        tokens = model.tokenizer.encode(text, add_special_tokens=False, verbose=False)
        if len(tokens) <= window:
            spans.append(text)
            owners.append(slot)
            continue
        for start in range(0, len(tokens), window - 24):
            spans.append(model.tokenizer.decode(tokens[start:start + window], skip_special_tokens=True))
            owners.append(slot)
            if start + window >= len(tokens):
                break
    encoded = encode_texts(spans)
    vectors = np.zeros((len(texts), encoded.shape[1]), dtype="float32")
    for slot, vector in zip(owners, encoded):
        vectors[slot] += vector
    lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.maximum(lengths, 1e-10)


class LayeredIndex:
    def __init__(self, base, extra):
        self.base, self.extra = base, extra
        self.d = base.d
        self.ntotal = base.ntotal + extra.ntotal

    def search(self, query, k):
        import numpy as np

        left, li = self.base.search(query, k)
        right, ri = self.extra.search(query, k)
        ri = np.where(ri >= 0, ri + self.base.ntotal, -1)
        distances = np.concatenate((left, right), axis=1)
        positions = np.concatenate((li, ri), axis=1)
        take = np.argsort(distances, axis=1, kind="stable")[:, :k]
        return np.take_along_axis(distances, take, axis=1), np.take_along_axis(positions, take, axis=1)

    def reconstruct(self, row):
        if row < self.base.ntotal:
            return self.base.reconstruct(row)
        return self.extra.reconstruct(row - self.base.ntotal)


class Enrichment:
    def __init__(self, store=None, *, crawler_factory=Crawler, encoder=embed_windows, count=None):
        self.store = store or KnowledgeStore()
        self.crawler_factory, self.encoder = crawler_factory, encoder
        self.count = count or self.token_count
        self.snapshot_lock = Lock()
        self.cached = None
        self.stop = Event()
        self.wake = Event()
        self.worker = None
        self.page_limit = setting("LDRP_KB_CRAWL_PAGES", 8, 1, 20)
        self.target = setting("LDRP_KB_CHUNK_TOKENS", 384, 300, 500)
        self.overlap = setting("LDRP_KB_OVERLAP_TOKENS", 64, 50, 80)
        self.refresh_hours = setting("LDRP_KB_REFRESH_HOURS", 0, 0, 720)
        self.require_review = os.getenv("LDRP_KB_REQUIRE_REVIEW", "0") == "1"

    @staticmethod
    def token_count(text):
        return len(get_embedding_model().tokenizer.encode(text, add_special_tokens=False, verbose=False))

    def snapshot(self, base):
        import faiss
        import numpy as np

        previous = self.cached
        if not self.snapshot_lock.acquire(blocking=previous is None or previous.version[0] != base.version):
            return previous
        try:
            version = (base.version, self.store.revision())
            if self.cached is not None and self.cached.version == version:
                return self.cached
            revision, rows = self.store.snapshot()
            seen = set()
            extra = []
            vectors = []
            for row in rows:
                if row["hash"] in seen:
                    continue
                vector = np.frombuffer(row["vector"], dtype="float32")
                if vector.size != base.index.d or not np.isfinite(vector).all():
                    logger.warning("knowledge_snapshot_skipped reason=invalid_vector")
                    continue
                seen.add(row["hash"])
                meta = json.loads(row["metadata"])
                meta.update(last_verified_at=row["verified"], verification_status="verified")
                extra.append({"chunk_id": row["id"], "text": row["text"], "metadata": meta})
                vectors.append(vector)
            version = (base.version, revision)
            if not extra:
                self.cached = replace(base, version=version)
                return self.cached
            index = faiss.IndexFlatL2(base.index.d)
            index.add(np.stack(vectors))
            combined = list(base.chunks) + extra
            by_source = defaultdict(list, {source: list(rows) for source, rows in base.by_source.items()})
            for row, chunk in enumerate(extra, start=len(base.chunks)):
                by_source[chunk["metadata"].get("source")].append(row)
            catalog = CorpusCatalog(extra, base=base.catalog)
            self.cached = replace(base, version=version, index=LayeredIndex(base.index, index), chunks=combined,
                                  by_source=dict(by_source), catalog=catalog, cache_identity=object())
            return self.cached
        finally:
            self.snapshot_lock.release()

    def covered_rows(self, gap, knowledge, initial=()):
        # Verified rows store their scope. Resolve exact facts ahead of generic ranking results.
        with measure("metadata_filter_ms"):
            eligible = knowledge.catalog.scoped(gap, verified_only=True)
            selected = [row for row in (*[knowledge.chunks[index] for index in eligible], *initial)
                        if facts(gap, row["text"], row["metadata"])]
            # Include exact, independently verifiable legacy fees even when outside semantic top-k.
            if gap.category in {"fees", "hostel_fees"} and not selected:
                selected = [knowledge.chunks[index] for index in knowledge.catalog.scoped(gap, verified_only=False)
                            if facts(gap, knowledge.chunks[index]["text"], knowledge.chunks[index]["metadata"])]
        return selected[:20] if sufficient(gap, selected) else []

    def has_pending_conflict(self, gap):
        return bool(self.store.read("SELECT 1 FROM documents WHERE scope=? AND status='review' AND reason='conflicting_evidence' LIMIT 1", (scope_key(gap),)))

    def enqueue(self, gap, seed="", *, force=False):
        job = self.store.enqueue(gap, normalize_url(seed) if seed else "", force=force)
        self.wake.set()
        return job

    def discover(self, gap, results):
        if os.getenv("LDRP_KB_DISCOVER_WEB", "1") != "1":
            return
        for item in results[:2]:
            try:
                url = normalize_url(item["url"])
            except SourceError:
                continue
            self.enqueue(gap, url)

    def start(self):
        if self.worker is None:
            self.worker = Thread(target=self.run, name="ldrp-knowledge", daemon=True)
            self.worker.start()

    def close(self):
        self.stop.set()
        self.wake.set()

    def run(self):
        scheduled = 0.0
        while not self.stop.is_set():
            worked = False
            try:
                if self.refresh_hours and time.monotonic() >= scheduled:
                    self.schedule_refresh()
                    scheduled = time.monotonic() + self.refresh_hours * 3600
                worked = self.run_one() is not None
            except Exception as error:
                logger.error("knowledge_worker_failed kind=%s", type(error).__name__)
            if not worked:
                self.wake.wait(2)
                self.wake.clear()

    def schedule_refresh(self):
        for record in self.store.read("SELECT scope,url,verified FROM documents WHERE status='active' ORDER BY verified LIMIT 16"):
            gap = gap_from_scope(record["scope"])
            if time.time() - record["verified"] >= freshness(gap.category) * 86400:
                self.enqueue(gap, record["url"])

    def run_one(self):
        job = self.store.claim()
        if not job:
            return None
        try:
            stats = self.ingest(Gap(**json.loads(job["spec"])), job["seed"])
        except Exception as error:
            logger.error("knowledge_job_failed id=%s kind=%s", job["id"], type(error).__name__)
            self.store.finish(job["id"], {"error": type(error).__name__}, "failed")
            return {"error": type(error).__name__}
        if stats.get("published"):
            # Warm the new FAISS view on the ingestion worker. A concurrent reader
            # can still finish against its previous, internally consistent view.
            try:
                from rag.retriever import get_knowledge_base

                self.snapshot(get_knowledge_base())
            except (OSError, RuntimeError, ValueError) as error:
                logger.warning("knowledge_snapshot_warm_failed kind=%s", type(error).__name__)
        self.store.finish(job["id"], stats, "done" if stats.get("fetched") or stats.get("unchanged") else "failed")
        return stats

    def priority(self, gap, url, label=""):
        host = SOURCES[urlsplit(url).hostname]
        value = url.replace("-", " ").replace("_", " ") + " " + label
        authority_bonus = {"FRC": 3, "ACPC": 2}.get(host, 0) if gap.category == "fees" else 0
        date_bonus = 2 * bool(gap.year and str(gap.year) in value)
        return (4 * match_any(TOPICS[gap.category], value) + 4 * bool(gap.course and gap.course.lower() in value.lower())
                + 3 * bool(gap.department and gap.department.lower() in value.lower()) + authority_bonus + date_bonus
                + 2 * (host == gap.institution) + url.endswith(".pdf"))

    def ingest(self, gap, seed=""):
        stats = Counter()
        failures = []
        crawler = self.crawler_factory()
        tried = set()
        scope = scope_key(gap)
        stored = [row["url"] for row in self.store.read("SELECT url FROM sources ORDER BY created LIMIT 20")]
        previous_urls = [row["url"] for row in self.store.read("SELECT DISTINCT url FROM documents WHERE scope=? LIMIT 12", (scope,))]
        queue = [(99 if seed else 0, seed)] if seed else [(self.priority(gap, url), url) for url in {*SEEDS, *stored, *previous_urls}]
        try:
            while queue and len(tried) < self.page_limit and not self.stop.is_set():
                queue.sort(key=lambda item: (-item[0], item[1]))
                _, url = queue.pop(0)
                if url in tried:
                    continue
                tried.add(url)
                former = self.store.previous(url, scope)
                try:
                    landed, body, kind, headers = crawler.fetch(url, former)
                except SourceError as error:
                    failures.append({"url": url, "reason": str(error)})
                    continue
                former = former if landed == url else self.store.previous(landed, scope)
                if body is None or (former and hashlib.sha256(body).hexdigest() == former["hash"]):
                    if former and former["status"] == "active":
                        self.store.refresh(former["id"])
                    stats["unchanged"] += 1
                    if body is None:
                        continue
                else:
                    stats["fetched"] += 1
                try:
                    parsed = parse_pdf(body, landed) if kind == "application/pdf" else parse_html(body, landed)
                except (RuntimeError, ValueError, TypeError) as error:
                    failures.append({"url": landed, "reason": str(error) if isinstance(error, SourceError) else "malformed_document"})
                    self.save(gap, landed, body, kind, headers, None, stats, "malformed_document")
                    continue
                for href, label in parsed.links:
                    try:
                        target = normalize_url(href)
                    except SourceError:
                        continue
                    rank = self.priority(gap, target, label)
                    if target not in tried and rank >= 4 and len(queue) < self.page_limit * 20:
                        queue.append((rank, target))
                if former and hashlib.sha256(body).hexdigest() == former["hash"]:
                    continue
                self.save(gap, landed, body, kind, headers, parsed, stats)
        finally:
            crawler.close()
        return {**stats, "attempted": len(tried), "failures": failures}

    def save(self, gap, url, body, kind, headers, parsed, stats, reason=None):
        drafts, signatures = [], set()
        authority = SOURCES[urlsplit(url).hostname]
        title = parsed.title if parsed else url.rsplit("/", 1)[-1]
        published = parsed.published if parsed else None
        if parsed:
            if INJECTION.search(title) or any(INJECTION.search(f"{heading} {text}") for heading, text, _, _ in parsed.sections):
                reason = "prompt_injection"
            else:
                drafts, signatures = self.drafts(gap, url, authority, kind, parsed, stats)
                if not drafts:
                    reason = "no_verifiable_evidence"
                elif authority not in AUTHORITY.get(gap.category, {"LDRP", "KSV"}):
                    reason = "authority_requires_review"
                elif gap.category == "faculty" and gap.current:
                    reason = "current_role_requires_review"
                elif self.require_review:
                    reason = "administrator_review_required"
        doc_id, inserted = self.store.stage(scope=scope_key(gap), url=url, body_hash=hashlib.sha256(body).hexdigest(),
            title=title, kind=kind, original=body, published=published, headers=headers, signatures=signatures, drafts=drafts, reason=reason)
        if not inserted:
            stats["duplicate_documents"] += 1
        elif reason:
            stats["review"] += 1
        else:
            try:
                self.store.backup(daily=True)
                before = self.store.find_vectors({item["metadata"]["content_hash"] for item in drafts})
                if self.publish(doc_id):
                    stats["published"] += 1
                    stats["chunks"] += len(drafts)
                    stats["embeddings_reused"] += len(before)
                    stats["new_embeddings"] += len(drafts) - len(before)
                else:
                    stats["review"] += 1
            except (RuntimeError, ValueError, OSError) as error:
                stats["publication_failures"] += 1
                logger.warning("knowledge_publication_failed kind=%s", type(error).__name__)

    def drafts(self, gap, url, authority, kind, document, stats):
        institution = (r"l\.?\s*d\.?\s*r\.?\s*p\.?|leelaben dasharathbhai ramdas patel|54521"
                       if gap.institution == "LDRP" else r"ksv|kadi sarva vishwavidyalaya")
        if authority != gap.institution and not any(match_any(institution, f"{heading} {text}") for heading, text, _, _ in document.sections):
            return [], set()
        years = {year for heading, text, _, _ in document.sections if (year := text_year(f"{heading} {text}"))}
        common_year = next(iter(years)) if len(years) == 1 else None
        selected = []
        section_hashes = set()
        signatures = set()
        for heading, text, page, row in document.sections:
            year = text_year(f"{heading} {text}") or common_year
            meta = {"title": f"{document.title} {heading}", "url": url, "institution": gap.institution, "academic_year": year}
            if authority != gap.institution and not match_any(institution, f"{heading} {text}"):
                continue
            detected = facts(gap, text, meta, ingest=True)
            if detected:
                key = digest(clean(f"{heading}\n{text}"))
                if key in section_hashes:
                    stats["duplicate_sections"] += 1
                    continue
                section_hashes.add(key)
                selected.append((heading, text, page, row))
                signatures.update(detected)
        # Monetary and role statements are only published if the extracted facts agree.
        if not selected:
            return [], signatures
        chunks = []
        seen = set()
        for content, page in structure_chunks(selected, self.count, self.target, self.overlap):
            key = digest(MODEL_NAME + "\n" + clean(content))
            if key in seen:
                stats["duplicate_chunks"] += 1
                continue
            seen.add(key)
            academic = text_year(content) or common_year
            if gap.category == "fees" and not academic and gap.course == "MCA":
                # The exact official FAQ labels its admission cycle by a single year.
                academic = gap.year
            meta = {
                "title": document.title, "institution": gap.institution, "course": gap.course,
                "department": gap.department, "category": gap.category, "source": url, "url": url,
                "source_url": url, "source_type": "pdf" if kind == "application/pdf" else "website",
                "page": page, "page_number": page, "academic_year": academic,
                "publication_date": document.published, "effective_date": labelled_date(content, r"effective (?:from|on)|with effect from"),
                "fetched_at": time.time(), "last_verified_at": None,
                "content_hash": key, "verification_status": "review", "authority": authority,
            }
            if facts(gap, content, meta, ingest=True):
                chunks.append({"text": content, "metadata": meta})
            if len(chunks) >= 32:
                break
        return chunks, signatures

    def publish(self, doc_id, *, approved=False, reindex=False, expected_status=None):
        import numpy as np
        from rag.retriever import get_knowledge_base

        records = self.store.read("SELECT drafts FROM documents WHERE id=?", (doc_id,))
        if not records:
            raise ValueError("document_unavailable")
        chunks = json.loads(records[0]["drafts"])
        by_hash = {item["metadata"]["content_hash"]: item["text"] for item in chunks}
        existing = {} if reindex else self.store.find_vectors(by_hash)
        missing = [key for key in by_hash if key not in existing]
        if missing:
            vectors = self.encoder([by_hash[key] for key in missing])
            dim = get_knowledge_base().index.d
            if vectors.shape != (len(missing), dim) or not np.isfinite(vectors).all():
                raise ValueError("embedding_dimension_or_value_mismatch")
            existing.update({key: value.astype("float32").tobytes() for key, value in zip(missing, vectors)})
        return self.store.publish(doc_id, existing, approved=approved, reindex=reindex, expected_status=expected_status)
