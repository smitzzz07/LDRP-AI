"""Transactional storage for public source versions, review decisions and vectors."""

import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from threading import Lock

from rag.knowledge_evidence import Gap, conflicting_claims, digest


DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "processed" / "knowledge.db"
VERIFICATION_FAILURES = {
    "no_verifiable_evidence": "No passages matched this crawl’s institution, topic, or academic year. Try a more specific source or adjust the crawl scope.",
    "malformed_document": "The source could not be parsed. Try a working HTML page or PDF.",
    "prompt_injection": "The source contains instructions directed at the assistant and cannot be published.",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL);
INSERT OR IGNORE INTO meta VALUES (1,0);
CREATE TABLE IF NOT EXISTS sources (url TEXT PRIMARY KEY, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS originals (hash TEXT PRIMARY KEY, body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, spec TEXT NOT NULL, seed TEXT NOT NULL,
    status TEXT NOT NULL, created REAL NOT NULL, started REAL, finished REAL, result TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_active_knowledge_jobs ON jobs(scope,seed) WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, url TEXT NOT NULL, hash TEXT NOT NULL, status TEXT NOT NULL,
    reason TEXT, title TEXT, kind TEXT, original BLOB NOT NULL, fetched REAL NOT NULL, verified REAL,
    published TEXT, etag TEXT, modified TEXT, signatures TEXT NOT NULL, drafts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_knowledge_documents ON documents(scope,url,fetched);
CREATE TABLE IF NOT EXISTS vectors (hash TEXT PRIMARY KEY, vector BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id), hash TEXT NOT NULL REFERENCES vectors(hash),
    text TEXT NOT NULL, metadata TEXT NOT NULL, ordinal INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_knowledge_chunks ON chunks(document_id,ordinal);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY, time REAL NOT NULL, action TEXT NOT NULL, document_id TEXT, detail TEXT
);
"""


def scope_key(gap):
    return "|".join(str(value or "") for value in (gap.institution, gap.category, gap.course, gap.department, gap.year))


class KnowledgeStore:
    def __init__(self, path=None):
        self.path = Path(path or os.getenv("LDRP_KB_DB", str(DEFAULT_PATH))).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_lock = Lock()
        with closing(self.connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def write(self):
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def read(self, sql, arguments=()):
        with closing(self.connect()) as conn:
            return [dict(row) for row in conn.execute(sql, arguments)]

    def enqueue(self, gap: Gap, seed="", *, force=False):
        spec = json.dumps(asdict(gap), sort_keys=True)
        scope = scope_key(gap)
        now = time.time()
        with self.write() as conn:
            active = conn.execute("SELECT id FROM jobs WHERE scope=? AND seed=? AND status IN ('queued','running')", (scope, seed)).fetchone()
            if active:
                return active[0]
            if not force:
                last = conn.execute("SELECT id FROM jobs WHERE scope=? AND seed=? AND created>? ORDER BY id DESC LIMIT 1", (scope, seed, now - 1800)).fetchone()
                if last:
                    return last[0]
            if conn.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] >= 32:
                return None
            return conn.execute("INSERT INTO jobs(scope,spec,seed,status,created) VALUES(?,?,?,?,?)", (scope, spec, seed, "queued", now)).lastrowid

    def claim(self):
        if not self.read("SELECT 1 FROM jobs WHERE status='queued' OR (status='running' AND started<?) LIMIT 1", (time.time() - 1800,)):
            return None
        with self.write() as conn:
            conn.execute("UPDATE jobs SET status='failed',finished=?,result=? WHERE status='running' AND started<?",
                         (time.time(), json.dumps({"error": "worker_lease_expired"}), time.time() - 1800))
            # One crawl at a time across processes sharing this SQLite knowledge store.
            if conn.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone():
                return None
            row = conn.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
            if row:
                conn.execute("UPDATE jobs SET status='running',started=? WHERE id=?", (time.time(), row["id"]))
                return dict(row)
            return None

    def finish(self, job_id, result, status="done"):
        with self.write() as conn:
            conn.execute("UPDATE jobs SET status=?,finished=?,result=? WHERE id=?", (status, time.time(), json.dumps(result), job_id))

    def previous(self, url, scope):
        rows = self.read("SELECT id,etag,modified,hash,status FROM documents WHERE url=? AND scope=? ORDER BY fetched DESC LIMIT 1", (url, scope))
        return rows[0] if rows else None

    def stage(self, *, scope, url, body_hash, title, kind, original, published, headers, signatures, drafts, reason):
        document_id = digest(f"{scope}\n{url}\n{body_hash}")
        drafts = [{**item, "chunk_id": digest(f"{document_id}:{ordinal}:{item['metadata']['content_hash']}"),
                   "metadata": {**item["metadata"], "document_id": document_id}}
                  for ordinal, item in enumerate(drafts)]
        with self.write() as conn:
            conn.execute("INSERT OR IGNORE INTO originals(hash,body) VALUES (?,?)", (body_hash, original))
            result = conn.execute("""INSERT OR IGNORE INTO documents
                (id,scope,url,hash,status,reason,title,kind,original,fetched,verified,published,etag,modified,signatures,drafts)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (document_id, scope, url, body_hash, "review", reason, title, kind, b"", time.time(), None,
                 published, headers.get("etag"), headers.get("last-modified"), json.dumps(sorted(signatures)), json.dumps(drafts)))
            if result.rowcount:
                self.event(conn, "staged", document_id, reason)
            return document_id, bool(result.rowcount)

    def event(self, conn, action, document_id, detail=None):
        conn.execute("INSERT INTO history(time,action,document_id,detail) VALUES(?,?,?,?)", (time.time(), action, document_id, detail))

    def refresh(self, document_id):
        with self.write() as conn:
            if conn.execute("UPDATE documents SET verified=? WHERE id=? AND status='active'", (time.time(), document_id)).rowcount:
                self.event(conn, "reverified", document_id)
                conn.execute("UPDATE meta SET revision=revision+1")

    def find_vectors(self, hashes):
        if not hashes:
            return {}
        placeholders = ",".join("?" for _ in hashes)
        return {row["hash"]: row["vector"] for row in self.read(f"SELECT hash,vector FROM vectors WHERE hash IN ({placeholders})", tuple(hashes))}

    def publish(self, document_id, vectors, *, approved=False, reindex=False, expected_status=None):
        with self.write() as conn:
            doc = conn.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
            if not doc or doc["status"] not in {"review", "active", "superseded", "removed"}:
                raise ValueError("document_unavailable")
            if expected_status is not None and doc["status"] != expected_status:
                raise ValueError("document_status_changed")
            if reindex and doc["status"] != "active":
                raise ValueError("reindex_requires_active_document")
            if doc["reason"] in VERIFICATION_FAILURES:
                raise ValueError("document_failed_verification")
            drafts = json.loads(doc["drafts"])
            if not drafts:
                raise ValueError("no_chunks")
            signatures = json.loads(doc["signatures"])
            active = list(conn.execute("SELECT id,url,signatures FROM documents WHERE scope=? AND status='active' AND id<>?", (doc["scope"], document_id)))
            conflicts = [other["id"] for other in active if conflicting_claims(signatures, json.loads(other["signatures"]))]
            if not approved and (conflicts or conflicting_claims(signatures)):
                conn.execute("UPDATE documents SET reason='conflicting_evidence' WHERE id=?", (document_id,))
                self.event(conn, "conflict", document_id)
                return False
            for key, value in vectors.items():
                if reindex:
                    conn.execute("INSERT INTO vectors VALUES (?,?) ON CONFLICT(hash) DO UPDATE SET vector=excluded.vector", (key, value))
                else:
                    conn.execute("INSERT OR IGNORE INTO vectors VALUES (?,?)", (key, value))
            for ordinal, chunk in enumerate(drafts):
                key = chunk["metadata"]["content_hash"]
                conn.execute("INSERT OR IGNORE INTO chunks VALUES(?,?,?,?,?,?)", (digest(f"{document_id}:{ordinal}:{key}"), document_id, key, chunk["text"], json.dumps(chunk["metadata"]), ordinal))
            for other in active:
                if other["url"] == doc["url"] or other["id"] in conflicts:
                    conn.execute("UPDATE documents SET status='superseded' WHERE id=?", (other["id"],))
                    self.event(conn, "superseded", other["id"], document_id)
            conn.execute("UPDATE documents SET status='active',reason=NULL,verified=? WHERE id=?", (time.time(), document_id))
            conn.execute("UPDATE meta SET revision=revision+1")
            self.event(conn, "reindexed" if reindex else "approved" if approved else "published", document_id)
            return True

    def withdraw(self, document_id, *, rejected=False, expected_status=None):
        with self.write() as conn:
            row = conn.execute("SELECT status FROM documents WHERE id=?", (document_id,)).fetchone()
            if not row:
                raise ValueError("document_unavailable")
            if expected_status is not None and row["status"] != expected_status:
                raise ValueError("document_status_changed")
            status = "rejected" if rejected else "removed"
            conn.execute("UPDATE documents SET status=? WHERE id=?", (status, document_id))
            if row["status"] == "active":
                conn.execute("UPDATE meta SET revision=revision+1")
            self.event(conn, status, document_id)

    def revision(self):
        return self.read("SELECT revision FROM meta WHERE id=1")[0]["revision"]

    def snapshot(self):
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN")
            version = conn.execute("SELECT revision FROM meta WHERE id=1").fetchone()[0]
            rows = conn.execute("""SELECT c.*,v.vector,d.verified FROM chunks c JOIN documents d ON d.id=c.document_id
                JOIN vectors v ON v.hash=c.hash WHERE d.status='active' ORDER BY d.verified DESC,c.document_id,c.ordinal""").fetchall()
        return version, rows

    def backup(self, *, daily=False):
        destination = self.path.with_suffix(".backup.db")
        with self.backup_lock:
            if daily and destination.exists() and time.time() - destination.stat().st_mtime < 86400:
                return
            with tempfile.NamedTemporaryFile(dir=self.path.parent, suffix=".db", delete=False) as handle:
                temporary = Path(handle.name)
            try:
                with closing(self.connect()) as source, closing(sqlite3.connect(temporary)) as target:
                    source.backup(target)
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)
