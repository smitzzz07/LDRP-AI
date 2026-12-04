"""Administrator controls using existing bearer authentication and a server-side ID allowlist."""

import json
import os

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from rag.auth import get_current_user
from rag.knowledge_evidence import COURSES, DEPARTMENTS, TOPICS, Gap
from rag.knowledge_sources import normalize_url


def require_admin(user=Depends(get_current_user)):
    ids = {value.strip() for value in os.getenv("LDRP_KB_ADMIN_IDS", "").split(",") if value.strip().isdigit()}
    if str(user.id) not in ids:
        raise HTTPException(403, "Knowledge administration is restricted.")


router = APIRouter(prefix="/api/admin/knowledge", tags=["Knowledge administration"], dependencies=[Depends(require_admin)])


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

    return {"default": SEEDS, "added": runtime(request).store.read("SELECT url,created FROM sources ORDER BY created DESC LIMIT 100")}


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


@router.get("/documents")
def documents(request: Request, status: str = "", limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    return runtime(request).store.read("SELECT id,scope,url,status,reason,title,kind,fetched,verified,published FROM documents WHERE (?='' OR status=?) ORDER BY fetched DESC LIMIT ? OFFSET ?", (status, status, limit, offset))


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
    try:
        service.store.backup(daily=True)
        if action in {"reject", "remove"}:
            service.store.withdraw(document_id, rejected=action == "reject")
        else:
            if action == "reindex" and not service.store.read("SELECT id FROM documents WHERE id=? AND status='active'", (document_id,)):
                raise ValueError("reindex_requires_active_document")
            service.publish(document_id, approved=True, reindex=action == "reindex")
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    return {"document_id": document_id, "action": action}


@router.get("/history")
def history(request: Request, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    return runtime(request).store.read("SELECT * FROM history ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))
