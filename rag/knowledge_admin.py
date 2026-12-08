"""Administrator controls using existing bearer authentication and a server-side ID allowlist."""

import json
from asyncio import sleep
from time import monotonic

from anyio import to_thread
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from rag.auth import admin_ids, get_current_user
from rag.admin_documents import build_status
from rag.knowledge_evidence import COURSES, DEPARTMENTS, TOPICS, Gap
from rag.knowledge_sources import normalize_url
from rag.knowledge_store import VERIFICATION_FAILURES
from rag.ksv_reference import ksv_sources
from rag.performance import logger


def require_admin(user=Depends(get_current_user)):
    if user.id not in admin_ids():
        raise HTTPException(403, "Knowledge administration is restricted.")
    return user


router = APIRouter(prefix="/api/admin/knowledge", tags=["Knowledge administration"], dependencies=[Depends(require_admin)])
DOCUMENT_FIELDS = "id,scope,url,status,reason,title,kind,fetched,verified,published,json_array_length(drafts) AS passage_count"
DOCUMENT_ACTIONS = {
    "review": ("approve", "reject"),
    "active": ("reindex", "remove"),
    "removed": ("restore",),
    "superseded": ("restore",),
}


def publication_blocker(row):
    return VERIFICATION_FAILURES.get(row["reason"]) or (
        "This document has no extracted passages to publish." if not row["passage_count"] else None
    )


def document_actions(row):
    return [action for action in DOCUMENT_ACTIONS.get(row["status"], ())
            if action in {"reject", "remove"} or not publication_blocker(row)]


class CrawlRequest(BaseModel):
    topic: str = "general"
    institution: str = "LDRP"
    course: str | None = None
    department: str | None = None
    academic_year: int | None = Field(default=None, ge=2000, le=2100)
    url: str = Field(default="", max_length=1600)


class OfficialSource(BaseModel):
    url: str = Field(max_length=1600)


def runtime(request):
    service = getattr(request.app.state, "knowledge", None)
    if service is None:
        raise HTTPException(503, "Knowledge enrichment is unavailable.")
    return service


@router.post("/crawl", status_code=202)
def crawl(body: CrawlRequest, request: Request):
    if (body.topic not in TOPICS or body.institution not in {"LDRP", "KSV"}
        or body.course is not None and body.course not in COURSES
        or body.department is not None and body.department not in DEPARTMENTS):
        raise HTTPException(422, "Choose a supported institution, topic, course and department.")
    gap = Gap(body.topic, body.institution, body.course, body.department, body.academic_year)
    try:
        job = runtime(request).enqueue(gap, body.url, force=True)
    except ValueError:
        raise HTTPException(422, "Use an approved public HTTPS source.") from None
    if job is None:
        raise HTTPException(429, "The knowledge queue is full. Try again later.")
    return {"job_id": job}


@router.get("/sources")
def list_sources(request: Request):
    from rag.knowledge_sources import SEEDS

    return {
        "default": SEEDS,
        "added": runtime(request).store.read("SELECT url,created FROM sources ORDER BY created DESC LIMIT 100"),
        "featured": ksv_sources(),
    }


@router.post("/sources", status_code=201)
def add_source(body: OfficialSource, request: Request):
    import time

    try:
        url = normalize_url(body.url)
    except ValueError:
        raise HTTPException(422, "Use an approved public HTTPS source.") from None
    with runtime(request).store.write() as conn:
        conn.execute("INSERT OR IGNORE INTO sources VALUES (?,?)", (url, time.time()))
    return {"url": url}


@router.get("/jobs")
def jobs(request: Request, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    data = runtime(request).store.read("SELECT id,spec,seed,status,created,started,finished,result FROM jobs ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))
    for row in data:
        row["spec"] = json.loads(row["spec"])
        row["result"] = json.loads(row["result"]) if row["result"] else None
    return data


def update_cursors(store):
    return store.read("""SELECT
        (SELECT COALESCE(MAX(id),0) FROM history) AS documents,
        (SELECT COALESCE(MAX(created),0) FROM sources) AS sources,
        (SELECT MAX(id) || ':' || COALESCE(MAX(started),0) || ':' || COALESCE(MAX(finished),0) FROM jobs) AS jobs
    """)[0]


@router.get("/updates")
async def updates(request: Request):
    service = getattr(request.app.state, "knowledge", None)

    async def events():
        previous = None
        last_sent = 0
        # Reconnect periodically so a long-lived tab revalidates its admin token.
        deadline = monotonic() + 55
        while monotonic() < deadline and not await request.is_disconnected():
            state = await to_thread.run_sync(update_cursors, service.store) if service else {}
            state["index"] = build_status()
            now = monotonic()
            if state != previous or now - last_sent >= 15:
                yield json.dumps(state) + "\n"
                previous, last_sent = state, now
            await sleep(1)

    return StreamingResponse(events(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/documents")
def documents(request: Request, status: str = "", limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    rows = runtime(request).store.read(
        f"SELECT {DOCUMENT_FIELDS} FROM documents WHERE (?='' OR status=?) ORDER BY fetched DESC, id DESC LIMIT ? OFFSET ?",
        (status, status, limit, offset),
    )
    return [{**row, "publication_blocker": publication_blocker(row), "actions": document_actions(row)} for row in rows]


@router.get("/documents/{document_id}/chunks")
def chunks(document_id: str, request: Request):
    rows = runtime(request).store.read("SELECT drafts FROM documents WHERE id=?", (document_id,))
    if not rows:
        raise HTTPException(404, "Document not found.")
    return json.loads(rows[0]["drafts"])


@router.get("/documents/{document_id}/original")
def original(document_id: str, request: Request):
    rows = runtime(request).store.read("""SELECT d.id,COALESCE(o.body,d.original) AS original
        FROM documents d LEFT JOIN originals o ON o.hash=d.hash WHERE d.id=?""", (document_id,))
    if not rows:
        raise HTTPException(404, "Document not found.")
    return Response(rows[0]["original"], media_type="application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="{rows[0]["id"]}.original"', "X-Content-Type-Options": "nosniff",
    })


@router.post("/documents/{document_id}/{action}")
def decide(document_id: str, action: str, request: Request):
    service = runtime(request)
    if action not in {"approve", "reject", "remove", "reindex", "restore"}:
        raise HTTPException(404, "Unknown knowledge action.")
    rows = service.store.read(f"SELECT {DOCUMENT_FIELDS} FROM documents WHERE id=?", (document_id,))
    if not rows:
        raise HTTPException(404, "Document not found.")
    row = rows[0]
    if action not in DOCUMENT_ACTIONS.get(row["status"], ()):
        raise HTTPException(409, f"The document is {row['status']}. This action is no longer available.")
    if action in {"approve", "restore", "reindex"} and (blocker := publication_blocker(row)):
        raise HTTPException(409, blocker)
    try:
        service.store.backup(daily=True)
        if action in {"reject", "remove"}:
            service.store.withdraw(document_id, rejected=action == "reject", expected_status=row["status"])
        else:
            service.publish(document_id, approved=True, reindex=action == "reindex", expected_status=row["status"])
    except ValueError as error:
        if str(error) in {"document_unavailable", "document_status_changed", "reindex_requires_active_document"}:
            raise HTTPException(409, "The document’s status changed. Refresh and review it again.") from None
        logger.warning("knowledge_admin_action_failed action=%s kind=%s", action, type(error).__name__)
        raise HTTPException(503, "The knowledge index could not apply this change. Try again after the index is available.") from None
    except (OSError, RuntimeError) as error:
        logger.warning("knowledge_admin_action_failed action=%s kind=%s", action, type(error).__name__)
        raise HTTPException(503, "The knowledge index could not apply this change. Try again after the index is available.") from None
    return {"document_id": document_id, "action": action}


@router.get("/history")
def history(request: Request, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    return runtime(request).store.read("SELECT * FROM history ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))
