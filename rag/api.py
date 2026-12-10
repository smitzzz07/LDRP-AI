import json
import os
from contextlib import aclosing, asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from anyio import CancelScope, create_task_group, to_thread
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from rag import models
from rag.admin import router as admin_router
from rag.answering import AnswerService
from rag.auth import get_current_user, router as auth_router
from rag.conversation import is_follow_up, select_history
from rag.database import Base, SessionLocal, engine, get_db
from rag.llm import GenerationUnavailable, configured_providers, create_client, provider_health
from rag.knowledge_admin import require_admin, router as knowledge_router
from rag.knowledge_pipeline import Enrichment
from rag.performance import RequestClock, current_provider, current_route, logger, measure, record, request_metrics
from rag.request_limits import request_limits
from rag.schemas import ChatMessageResponse, ChatRequest, ConversationDetail, ConversationSummary, PDFChatRequest


Base.metadata.create_all(bind=engine)
with engine.begin() as connection:
    for model in (models.Conversation, models.Message):
        for index in model.__table__.indexes:
            if index.name in {"ix_conversations_user_updated", "ix_messages_conversation_created"}:
                connection.execute(CreateIndex(index, if_not_exists=True))


@asynccontextmanager
async def lifespan(application):
    providers = configured_providers()
    if providers:
        logger.info("generation_providers_configured providers=%s", ",".join(provider.name for provider in providers))
    else:
        logger.warning("generation_not_configured")
    async with create_client() as client:
        knowledge = Enrichment() if os.getenv("LDRP_KB_ENABLED", "1") != "0" else None
        application.state.knowledge = knowledge
        application.state.answers = AnswerService(client, knowledge, generation_available=bool(providers))
        logger.info("public_search_configuration %s", application.state.answers.web_providers.health())
        application.state.answers.prewarm()
        if knowledge:
            knowledge.start()
        try:
            yield
        finally:
            if knowledge:
                knowledge.close()
            application.state.answers.close()
            await application.state.answers.web_providers.close()


app = FastAPI(title="LDRP RAG API", description="LDRP-ITR chatbot API", version="1.0.0", lifespan=lifespan)
app.add_middleware(RequestClock)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth_router)
app.include_router(knowledge_router)
app.include_router(admin_router)


@app.get("/")
def root():
    return {"message": "LDRP RAG API is running"}


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.get("/api/admin/providers", dependencies=[Depends(require_admin)])
async def search_provider_status(request: Request):
    from rag.search_providers import enabled
    from rag.retriever import INDEX_PATH

    service = request.app.state.answers
    return {"public_search_enabled": service.web_enabled, "providers": service.web_providers.health(),
            "extraction_enabled": enabled("ENABLE_WEB_EXTRACTION"), "legacy": {
                "brave_configured": bool(os.getenv("BRAVE_SEARCH_API_KEY", "").strip()),
                "wikimedia_enabled": os.getenv("LDRP_WIKIMEDIA_SEARCH", "1") == "1",
                "ddgs_enabled": os.getenv("LDRP_WEB_SEARCH_DDGS", "0") == "1"},
            "retrieval": {"faiss_index_present": os.path.isfile(INDEX_PATH), "warming": service.warming},
            "generation": provider_health()}


def make_conversation_title(question):
    title = " ".join(question.split())
    return title if len(title) <= 52 else title[:52].rstrip() + "..."


def get_user_conversation(conversation_id, user_id, db):
    conversation = db.query(models.Conversation).filter_by(id=conversation_id, user_id=user_id).first()
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return conversation


def recent_context(conversation_id, user_id, follow_up, question=""):
    if conversation_id is None:
        return []
    with SessionLocal() as db:
        exists = db.query(models.Conversation.id).filter_by(id=conversation_id, user_id=user_id).first()
        if exists is None:
            raise HTTPException(status_code=404, detail="Conversation not found.")
        if not follow_up:
            return []
        messages = (
            db.query(models.Message.role, models.Message.content)
            .filter_by(conversation_id=conversation_id)
            .order_by(models.Message.created_at.desc(), models.Message.id.desc())
            .limit(20)
            .all()
        )
        return select_history([(role, content[:900]) for role, content in messages], question)


def save_turn(conversation_id, user_id, question, result):
    with SessionLocal.begin() as db:
        if conversation_id is None:
            conversation = models.Conversation(user_id=user_id, title=make_conversation_title(question))
            db.add(conversation)
            db.flush()
        else:
            conversation = get_user_conversation(conversation_id, user_id, db)
        conversation.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        record_id = conversation.id
        if result.get("answer_mode") == "gemini_grounding":
            # Provider terms restrict storage and reuse. Keep grounded content in the open chat only.
            result = {"answer": "A Google Search Grounded Answer was displayed for this question.", "sources": []}
        db.add_all([
            models.Message(conversation_id=record_id, role="user", content=question, sources=[]),
            models.Message(conversation_id=record_id, role="assistant", content=result["answer"], sources=result["sources"]),
        ])
        return {
            "id": record_id,
            "title": conversation.title,
            "created_at": conversation.created_at.isoformat(),
            "updated_at": conversation.updated_at.isoformat(),
        }


class ChatStream(StreamingResponse):
    async def __call__(self, scope, receive, send):
        async with create_task_group() as group:
            async def stop_on_disconnect():
                await self.listen_for_disconnect(receive)
                group.cancel_scope.cancel()

            group.start_soon(stop_on_disconnect)
            try:
                await self.stream_response(send)
            except OSError:
                pass
            finally:
                group.cancel_scope.cancel()
                with CancelScope(shield=True):
                    await self.body_iterator.aclose()


async def chat_events(service, user_id, question, conversation_id, document_id, streaming, started):
    with request_metrics(started):
        request_id = uuid4().hex
        record("request_id", request_id)
        first_token = True
        stages = set()
        try:
            if streaming:
                yield {"type": "progress", "stage": "understand"}
            follow_up = document_id is None and is_follow_up(question)
            history = []
            if document_id is None and conversation_id is not None:
                with measure("db_ms"):
                    history = await to_thread.run_sync(recent_context, conversation_id, user_id, follow_up, question)
            async with aclosing(service.events(user_id, question, history=history, follow_up=follow_up, document_id=document_id)) as events:
                async for kind, value in events:
                    if kind == "progress":
                        stages.add(value)
                        if streaming:
                            yield {"type": "progress", "stage": value}
                        continue
                    if kind == "delta":
                        if first_token:
                            record("first_token_ms", round((perf_counter() - started) * 1000, 2))
                            first_token = False
                        if streaming:
                            yield {"type": "delta", "text": value}
                        continue
                    value = dict(value)
                    value["sources"] = [
                        {**source, "id": index} for index, source in enumerate(value.get("sources", ()), start=1)
                    ]
                    if document_id is None:
                        with measure("db_ms"):
                            summary = await to_thread.run_sync(save_turn, conversation_id, user_id, question, value)
                        value = {**value, "conversation_id": summary["id"], "conversation": summary}
                    if first_token:
                        record("first_token_ms", round((perf_counter() - started) * 1000, 2))
                    record("status", "ok")
                    value.setdefault("answer_mode", "general_llm")
                    value.setdefault("grounded", bool(value.get("sources")))
                    status = value.get("status", "resolved")
                    if status == "resolved" and value["answer"].lstrip().casefold().startswith(
                        ("i couldn't verify", "i couldn’t verify", "i could not find", "i couldn't find")
                    ):
                        status = "partially_resolved" if value["grounded"] else "unresolved"
                    value.update(status=status, request_id=request_id, route=current_route())
                    mode = value["answer_mode"]
                    source_type = {"general_llm": "direct_llm", "web_grounded": "web_search",
                                   "evidence_fallback": "internal_rag"}.get(mode, mode)
                    value.update(source_type=source_type if status != "unresolved" else None,
                                 confidence=None, provider=(value.get("provider") or current_provider()) if status != "unresolved" else None, metadata={
                                     "web_search_used": "web" in stages or bool(value.get("needs_web_search")),
                                     "internal_rag_used": "institutional" in stages or mode == "internal_rag",
                                     "fallback_used": mode in {"extractive_fallback", "gemini_grounding", "web_extraction", "web_grounded"},
                                     "response_time_ms": round((perf_counter() - started) * 1000, 2),
                                 })
                    record("resolution", "answered" if status == "resolved" else status)
                    record("citation_count", len(value.get("sources", [])))
                    yield {"type": "done", **value}
        except Exception as exc:
            record("status", "error")
            if isinstance(exc, HTTPException):
                error = exc
            elif isinstance(exc, LookupError):
                error = HTTPException(404, str(exc))
            elif isinstance(exc, GenerationUnavailable):
                error = HTTPException(503, str(exc))
            else:
                logger.warning("chat_request_failed kind=%s", type(exc).__name__)
                error = HTTPException(500, "The chat request could not be completed. Please try again.")
            if not streaming:
                raise error from None
            yield {"type": "error", "detail": error.detail, "request_id": request_id}


async def chat_response(request, user_id, question, conversation_id=None, document_id=None):
    question = question.strip()
    if not question:
        raise HTTPException(400, "Please enter a question.")
    request_limits.check(user_id, "chat")
    streaming = request.url.path.endswith("/stream")
    events = chat_events(
        request.app.state.answers, user_id, question, conversation_id, document_id, streaming,
        request.scope["ldrp_started"],
    )
    if streaming:
        async def lines():
            async with aclosing(events):
                async for event in events:
                    yield json.dumps(event, ensure_ascii=False) + "\n"

        return ChatStream(
            lines(), media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    async with aclosing(events):
        async for event in events:
            return {key: value for key, value in event.items() if key != "type"}


@app.post("/api/chat")
@app.post("/api/chat/stream")
async def chat(
    request: Request,
    body: ChatRequest,
    current_user: models.User = Depends(get_current_user, scope="function"),
):
    return await chat_response(request, current_user.id, body.question, conversation_id=body.conversation_id)


@app.get("/api/chat/history", response_model=list[ConversationSummary])
def chat_history(
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return (
        db.query(models.Conversation)
        .filter_by(user_id=current_user.id)
        .order_by(models.Conversation.updated_at.desc(), models.Conversation.id.desc())
        .all()
    )


@app.get("/api/chat/{conversation_id}", response_model=ConversationDetail)
def get_chat(
    conversation_id: int,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conversation = get_user_conversation(conversation_id, current_user.id, db)
    return ConversationDetail(
        id=conversation.id,
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        messages=[
            ChatMessageResponse(
                id=message.id, role=message.role, content=message.content,
                sources=message.sources or [], created_at=message.created_at,
            )
            for message in conversation.messages
        ],
    )


@app.delete("/api/chat/{conversation_id}")
def delete_chat(
    conversation_id: int,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conversation = get_user_conversation(conversation_id, current_user.id, db)
    db.delete(conversation)
    db.commit()
    return {"message": "Conversation deleted successfully.", "conversation_id": conversation_id}


@app.post("/api/upload-pdf")
async def upload_pdf(
    request: Request,
    file: UploadFile = File(...),
    current_user: models.User = Depends(get_current_user, scope="function"),
):
    request_limits.check(current_user.id, "upload")
    if not file.filename:
        raise HTTPException(400, "Please select a PDF.")
    filename = Path(file.filename).name
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF files are supported.")

    def index_upload(user_id):
        from rag.pdf_chat import PDFTooLarge, process_upload

        try:
            return process_upload(file.file, filename, user_id)
        except PDFTooLarge as exc:
            raise HTTPException(413, str(exc)) from None
        except ValueError:
            raise HTTPException(400, "This PDF is empty, unreadable, or protected.") from None

    with request_metrics(request.scope["ldrp_started"]):
        record("route", "pdf_upload")
        try:
            result = await to_thread.run_sync(index_upload, current_user.id, limiter=request.app.state.answers.uploads)
        except HTTPException:
            record("status", "error")
            raise
        except Exception as exc:
            record("status", "error")
            logger.warning("pdf_processing_failed kind=%s", type(exc).__name__)
            raise HTTPException(422, "Unable to read this PDF. For scanned files, check that OCR is available.") from None
        record("status", "ok")
        return {"success": True, **result}


@app.post("/api/pdf-chat")
@app.post("/api/pdf-chat/stream")
async def pdf_chat(
    request: Request,
    body: PDFChatRequest,
    current_user: models.User = Depends(get_current_user, scope="function"),
):
    if not body.document_id:
        raise HTTPException(400, "No uploaded PDF selected.")
    return await chat_response(request, current_user.id, body.question, document_id=body.document_id)
