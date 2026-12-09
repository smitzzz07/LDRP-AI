"""Authenticated administration for accounts, corpus files and operations."""

from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from rag import admin_documents as library
from rag.auth import admin_ids, hash_password, login, verify_password
from rag.database import get_db
from rag.knowledge_admin import require_admin
from rag.knowledge_evidence import COURSES, DEPARTMENTS, TOPICS
from rag.models import AdminEvent, Conversation, Message, SuspendedUser, User
from rag.pdf_chat import forget_upload, upload_sessions
from rag.llm import provider_health
from rag.performance import chat_operations, chat_quality
from rag.schemas import AuthResponse, LoginRequest, UserResponse

router = APIRouter(prefix="/api/admin", tags=["Administration"])
protected = APIRouter(dependencies=[Depends(require_admin)])
REPORTS = {
    "full_system_audit.json": "Full system audit",
    "index_database_measurements.json": "Index and database measurements",
    "npm_audit_raw.json": "Frontend dependency audit",
}


class UserStatus(BaseModel):
    suspended: bool


class AdminPassword(BaseModel):
    current_password: str = Field(max_length=72)
    new_password: str = Field(min_length=12, max_length=72)


def audit(db, actor, action, target):
    db.add(AdminEvent(actor_id=actor.id, action=action, target=str(target)))


def knowledge_snapshot():
    from rag.retriever import get_knowledge_base

    try:
        return get_knowledge_base()
    except (OSError, RuntimeError, ValueError):
        return None


def report_files():
    root = library.ROOT / "reports"
    return [
        {"name": name, "title": title, "updated": path.stat().st_mtime}
        for name, title in REPORTS.items()
        if (path := root / name).is_file() and not path.is_symlink()
    ]


@router.post("/login", response_model=AuthResponse)
def admin_login(body: LoginRequest, db: Session = Depends(get_db)):
    result = login(body, db)
    if result.user_id not in admin_ids():
        raise HTTPException(403, "This account does not have administrator access.")
    audit(db, db.get(User, result.user_id), "admin.sign_in", result.user_id)
    db.commit()
    return result


@protected.get("/me", response_model=UserResponse)
def admin_me(user=Depends(require_admin)):
    return user


@protected.post("/password")
def change_password(body: AdminPassword, actor=Depends(require_admin), db: Session = Depends(get_db)):
    user = db.get(User, actor.id)
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "The current password is incorrect.")
    if len(body.new_password.encode("utf-8")) > 72 or body.new_password == body.current_password:
        raise HTTPException(422, "Choose a different password of no more than 72 bytes.")
    user.password_hash = hash_password(body.new_password)
    audit(db, actor, "admin.change_password", actor.id)
    db.commit()
    return {"message": "Password updated."}


@protected.get("/users")
def users(
    q: str = Query("", max_length=160), limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0), db: Session = Depends(get_db),
):
    query = select(User, SuspendedUser.user_id).outerjoin(SuspendedUser, SuspendedUser.user_id == User.id)
    if q := q.strip().lower():
        query = query.where(or_(func.lower(User.name).contains(q, autoescape=True),
                                func.lower(User.email).contains(q, autoescape=True)))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    admins = admin_ids()
    return {
        "total": total,
        "items": [{
            "id": user.id, "name": user.name, "email": user.email,
            "created_at": user.created_at, "admin": user.id in admins, "suspended": suspended is not None,
        } for user, suspended in db.execute(query.order_by(User.id.desc()).offset(offset).limit(limit))],
    }


@protected.patch("/users/{user_id}")
def update_user(user_id: int, body: UserStatus, actor=Depends(require_admin), db: Session = Depends(get_db)):
    if not db.get(User, user_id):
        raise HTTPException(404, "User not found.")
    if user_id in admin_ids():
        raise HTTPException(409, "Administrator accounts cannot be suspended from the panel.")
    if body.suspended:
        change = db.execute(insert(SuspendedUser).values(user_id=user_id).on_conflict_do_nothing())
    else:
        change = db.execute(delete(SuspendedUser).where(SuspendedUser.user_id == user_id))
    if change.rowcount:
        audit(db, actor, "user.suspend" if body.suspended else "user.reactivate", user_id)
    db.commit()
    return {"id": user_id, "suspended": body.suspended}


@protected.get("/documents")
def document_library():
    snapshot = knowledge_snapshot()
    indexed = {name: len(rows) for name, rows in snapshot.by_source.items()} if snapshot else {}
    return {"files": library.documents(indexed), "uploads": upload_sessions()}


@protected.post("/documents", status_code=201)
def add_document(file: UploadFile = File(...), actor=Depends(require_admin), db: Session = Depends(get_db)):
    name = file.filename or ""
    library.upload(file.file, name)
    audit(db, actor, "document.upload", name)
    db.commit()
    return {"name": name}


@protected.get("/documents/file/{name}")
def download_document(name: str, archived: bool = False):
    return FileResponse(library.corpus_file(name, archived), filename=name, media_type="application/octet-stream",
                        headers={"X-Content-Type-Options": "nosniff"})


@protected.post("/documents/file/{name}/{action}")
def change_document(name: str, action: str, actor=Depends(require_admin), db: Session = Depends(get_db)):
    if action not in {"archive", "restore"}:
        raise HTTPException(404, "Unknown document action.")
    library.set_archived(name, archived=action == "archive")
    audit(db, actor, f"document.{action}", name)
    db.commit()
    return {"name": name, "action": action}


@protected.delete("/documents/uploads/{document_id}")
def revoke_upload(document_id: str, actor=Depends(require_admin), db: Session = Depends(get_db)):
    if not forget_upload(document_id):
        raise HTTPException(404, "Upload session has already expired.")
    audit(db, actor, "upload.revoke", document_id)
    db.commit()
    return {"document_id": document_id}


@protected.get("/index")
def index_status(request: Request):
    snapshot = knowledge_snapshot()
    return {
        "build": library.build_status(),
        "indexed_chunks": len(snapshot.chunks) if snapshot else 0,
        "indexed_sources": len(snapshot.by_source) if snapshot else 0,
        "enrichment_enabled": getattr(request.app.state, "knowledge", None) is not None,
        "options": {"topics": list(TOPICS), "courses": list(COURSES), "departments": list(DEPARTMENTS)},
    }


@protected.post("/index/rebuild", status_code=202)
def rebuild(actor=Depends(require_admin), db: Session = Depends(get_db)):
    result = library.start_rebuild()
    audit(db, actor, "index.rebuild", "institutional")
    db.commit()
    return result


@protected.get("/reports")
def reports(db: Session = Depends(get_db)):
    counts, _ = chat_operations()
    snapshot = knowledge_snapshot()
    return {
        "counts": {
            "users": db.scalar(select(func.count(User.id))),
            "suspended": db.scalar(select(func.count(SuspendedUser.user_id))),
            "conversations": db.scalar(select(func.count(Conversation.id))),
            "messages": db.scalar(select(func.count(Message.id))),
            "indexed_chunks": len(snapshot.chunks) if snapshot else 0,
            "uploads": len(upload_sessions()),
        },
        "chat": counts,
        "quality": chat_quality(),
        "providers": provider_health(),
        "files": report_files(),
    }


@protected.get("/reports/{name}")
def download_report(name: str):
    if name not in {report["name"] for report in report_files()}:
        raise HTTPException(404, "Report not found.")
    return FileResponse(Path(library.ROOT, "reports", name), filename=name, media_type="application/json")


@protected.get("/logs")
def logs(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0), db: Session = Depends(get_db)):
    _, operations = chat_operations()
    rows = db.scalars(select(AdminEvent).order_by(AdminEvent.id.desc()).offset(offset).limit(limit))
    return {
        "total": db.scalar(select(func.count(AdminEvent.id))),
        "audit": [{
            "id": row.id, "actor_id": row.actor_id, "action": row.action,
            "target": row.target, "time": row.created_at.isoformat() + "Z",
        } for row in rows],
        "chat": operations[:limit],
    }


router.include_router(protected)
