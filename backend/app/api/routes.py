"""FastAPI API Routes for Ask, Sessions, Documents, and Stats."""
import json
import logging
import os
import re
from pathlib import Path
from typing import List, Optional, Any
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.db_service import (
    create_session,
    get_all_sessions,
    get_session_messages,
    save_message,
    delete_session,
    delete_all_sessions,
    clear_session_messages
)
from app.core.corpus_service import get_corpus_meter_stats, invalidate_corpus_cache
from app.rag.hybrid_retriever import LegalHybridRetriever, reset_retrieval_caches
from app.rag.rag_pipeline import run_legal_rag_chain, contextualize_query
from app.rag.chroma_manager import get_vectorstore
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".docx", ".md", ".txt", ".json", ".jsonl", ".html", ".htm"}
ALLOWED_DOC_TYPES = {"act", "rule", "regulation", "notification", "circular", "order", "ordinance", "judgment",
                     "constitution", "amendment_act", "repeal_act", "statute", "schedule", "form", "document"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_API_RECORDS = 500

# Lazy-loaded vectorstore & retriever singletons
_vectorstore = None
_retriever = None

def get_active_vectorstore():
    global _vectorstore
    if _vectorstore is None:
        _vectorstore = get_vectorstore()
    return _vectorstore


def get_active_retriever():
    global _retriever
    if _retriever is None:
        vs = get_active_vectorstore()
        _retriever = LegalHybridRetriever(vectorstore=vs, k=10)
    return _retriever



class AskRequest(BaseModel):
    query: Optional[str] = None
    question: Optional[str] = None
    session_id: Optional[str] = None
    provider: Optional[str] = None
    model_name: Optional[str] = None
    model: Optional[str] = None
    history: Optional[List[Any]] = None
    style: Optional[str] = "detailed"      # short | detailed | long | simple


class SessionCreateRequest(BaseModel):
    id: Optional[str] = None
    title: Optional[str] = "New Legal Query"
    model: Optional[str] = "groq"


@router.post("/ask")
def ask_legal_question(req: AskRequest, db: Session = Depends(get_db)):
    """Processes user legal question, runs Hybrid RAG chain, persists history, returns answer + citations."""
    user_query = (req.query or req.question or "").strip()
    if not user_query:
        raise HTTPException(status_code=400, detail="Query string cannot be empty.")

    selected_provider = (req.provider or req.model or settings.DEFAULT_LLM_PROVIDER or "ollama").lower()
    raw_model = req.model_name or req.model
    selected_model_name = raw_model if (raw_model and raw_model.lower() not in ["groq", "gemini", "ollama"]) else None

    # Retrieve history from request or session
    chat_history = req.history or []
    if not chat_history and req.session_id:
        try:
            db_msgs = get_session_messages(db, req.session_id)
            chat_history = [{"role": m.role, "content": m.content} for m in db_msgs]
        except Exception:
            chat_history = []

    try:
        # Contextualize query for retrieval if it's a conversational follow-up
        retrieval_query = user_query
        if chat_history:
            try:
                retrieval_query = contextualize_query(user_query, chat_history=chat_history, provider=selected_provider)
            except Exception:
                retrieval_query = user_query

        retrieved_docs = []
        try:
            retriever = get_active_retriever()
            retrieved_docs = retriever.retrieve(retrieval_query, top_k=4)
        except Exception:
            logger.exception("Retrieval failed; answering with no provisions")
            retrieved_docs = []

        # Execute RAG Chain with context & chat history
        result = run_legal_rag_chain(
            query=user_query,
            retrieved_documents=retrieved_docs,
            provider=selected_provider,
            model_name=selected_model_name,
            chat_history=chat_history,
            style=_style(req.style),
        )

        # Session persistence. A failure is logged and the answer is still returned;
        # the session_id is left as the client sent it (no fake placeholder id).
        session_id = req.session_id
        try:
            if not session_id:
                sess = create_session(db, title=user_query[:40], model=selected_provider)
                session_id = sess.id
            else:
                create_session(db, title=user_query[:40], model=selected_provider, session_id=session_id)

            save_message(db, session_id=session_id, role="user", content=user_query)
            save_message(db, session_id=session_id, role="assistant", content=result["answer"], citations=result["citations"])
        except Exception:
            db.rollback()
            logger.exception("Failed to persist chat messages (session=%s)", session_id)

        result["session_id"] = session_id
        # Standardize return format for sources/citations
        result["sources"] = result.get("citations") or []
        return result

    except Exception:
        logger.exception("Ask pipeline failed")
        raise HTTPException(status_code=500, detail="The question could not be processed. See server logs.")



# ---- streaming ask: the answer appears as it is written -------------------------------------------------------

import queue
import threading
import time
from collections import OrderedDict
from fastapi.responses import StreamingResponse
from app.core.database import SessionLocal
from app.rag.rag_pipeline import ANSWER_STYLES

_answer_cache: "OrderedDict[tuple, tuple]" = OrderedDict()      # (query, provider, style) -> (time, payload)
_CACHE_SECONDS, _CACHE_MAX = 600, 200


def _style(value: Optional[str]) -> str:
    value = (value or "detailed").lower()
    return value if value in ANSWER_STYLES else "detailed"


def _sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False, default=str) + "\n\n"


@router.post("/ask/stream")
def ask_stream(req: AskRequest):
    """Same grounded answer as /ask, sent as server-sent events: {type: status|token|reset|final|error}.
    Tokens are shown as they arrive; `final` carries the verified answer (which may differ from the streamed
    draft when the checker repaired it), the citations and the session id. Identical questions asked within
    ten minutes are answered from a cache."""
    user_query = (req.query or req.question or "").strip()
    if not user_query:
        raise HTTPException(status_code=400, detail="Query string cannot be empty.")
    provider = (req.provider or req.model or settings.DEFAULT_LLM_PROVIDER or "ollama").lower()
    raw_model = req.model_name or req.model
    model_name = raw_model if (raw_model and raw_model.lower() not in ["groq", "gemini", "ollama"]) else None
    style = _style(req.style)
    q: "queue.Queue" = queue.Queue()

    def work():
        db = SessionLocal()
        try:
            history = req.history or []
            if not history and req.session_id:
                try:
                    history = [{"role": m.role, "content": m.content} for m in get_session_messages(db, req.session_id)]
                except Exception:
                    history = []
            if os.environ.get("CHAT_USE_AGENTS", "1") != "0":
                if _chat_via_agents(q, db, req, user_query, history, provider, style):
                    return
            key = (user_query.lower(), provider, style)
            hit = None if history else _answer_cache.get(key)         # follow-ups depend on the conversation: never cached
            if hit and time.time() - hit[0] < _CACHE_SECONDS:
                payload = dict(hit[1])
                payload["cached"] = True
                payload["session_id"] = _persist(db, req.session_id, user_query, payload, provider)
                q.put({"type": "final", **payload})
                return
            q.put({"type": "status", "text": "Searching the law…"})
            retrieval_query = user_query
            if history:
                try:
                    retrieval_query = contextualize_query(user_query, chat_history=history, provider=provider)
                except Exception:
                    retrieval_query = user_query
            try:
                docs = get_active_retriever().retrieve(retrieval_query, top_k=4)
            except Exception:
                logger.exception("Retrieval failed; answering with no provisions")
                docs = []
            q.put({"type": "status", "text": f"Found {len(docs)} source{'s' if len(docs) != 1 else ''}. Writing the answer…"})

            def on_token(piece):
                q.put({"type": "reset"} if piece is None else {"type": "token", "text": piece})

            result = run_legal_rag_chain(query=user_query, retrieved_documents=docs, provider=provider, model_name=model_name,
                                         chat_history=history, style=style, on_token=on_token)
            payload = {"answer": result["answer"], "citations": result.get("citations") or [], "provider": result.get("provider"),
                       "verification": result.get("verification")}
            if docs and not history and "unavailable" not in result["answer"][:120]:
                _answer_cache[key] = (time.time(), payload)
                while len(_answer_cache) > _CACHE_MAX:
                    _answer_cache.popitem(last=False)
            payload["session_id"] = _persist(db, req.session_id, user_query, payload, provider)
            q.put({"type": "final", **payload})
        except Exception:
            logger.exception("Streaming ask failed")
            q.put({"type": "error", "text": "The question could not be processed. See server logs."})
        finally:
            db.close()
            q.put(None)

    threading.Thread(target=work, name="ask-stream", daemon=True).start()

    def gen():
        yield ": open\n\n"
        while True:
            try:
                item = q.get(timeout=15)
            except queue.Empty:
                yield ": keep-alive\n\n"
                continue
            if item is None:
                return
            yield _sse(item)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


def _chat_via_agents(q, db, req, user_query, history, provider, style) -> bool:
    """The chat answer IS the multi-agent run: one run_id, one execution. The run is started in the background
    (app.agents.runner) and every event it really emits is forwarded to the chat as a status line, while the 3D room
    subscribes to the very same run_id. Returns False only if the run could not be started (caller falls back)."""
    from app.agents import events as agent_events, runner
    from app.rag.rag_pipeline import ensure_structure
    question = user_query
    if history:
        try:
            question = contextualize_query(user_query, chat_history=history, provider=provider) or user_query
        except Exception:
            question = user_query
    try:
        run_id = runner.submit(question)
    except Exception:
        logger.exception("could not start the agent run; using the plain pipeline")
        return False
    q.put({"type": "run", "run_id": run_id, "url": f"/agents?run={run_id}"})
    seq, last_beat = 0, time.time()
    while True:
        for ev in agent_events.events_after(run_id, seq):
            seq = ev["seq"]
            q.put({"type": "agent", "run_id": run_id, "seq": seq, "agent_id": ev["agent_id"], "agent_name": ev["agent_name"],
                   "event_type": ev["event_type"], "status": ev["status"], "text": ev.get("message") or "",
                   "source_count": ev.get("source_count"), "duration": ev.get("duration")})
            if ev["event_type"] not in ("model_token", "handoff") and ev.get("message"):
                q.put({"type": "status", "text": f"{ev['agent_name']}: {ev['message']}"})
        result = runner.peek_result(run_id)
        if result is not None:
            for ev in agent_events.events_after(run_id, seq):          # events emitted just before the result
                seq = ev["seq"]
                q.put({"type": "agent", "run_id": run_id, "seq": seq, "agent_id": ev["agent_id"], "agent_name": ev["agent_name"],
                       "event_type": ev["event_type"], "status": ev["status"], "text": ev.get("message") or ""})
            break
        if runner.run_error(run_id):
            q.put({"type": "error", "text": "The agent run failed. See server logs.", "run_id": run_id})
            return True
        time.sleep(0.15)
    lang = "hindi" if re.search(r"[ऀ-ॿ]", user_query) else "english"
    answer = result.get("answer") or ""
    if result.get("status") == "answered":
        try:
            answer = ensure_structure(answer, lang, style)
        except Exception:
            pass
    payload = {"answer": answer, "citations": result.get("citations") or [], "provider": provider, "run_id": run_id,
               "run_status": result.get("status"), "verification": None}
    payload["session_id"] = _persist(db, req.session_id, user_query, payload, provider)
    q.put({"type": "final", **payload})
    return True


def _persist(db, session_id, question, payload, provider):
    """Chat persistence as in /ask: a failure is logged and the answer is still returned."""
    try:
        if not session_id:
            session_id = create_session(db, title=question[:40], model=provider).id
        else:
            create_session(db, title=question[:40], model=provider, session_id=session_id)
        save_message(db, session_id=session_id, role="user", content=question)
        save_message(db, session_id=session_id, role="assistant", content=payload["answer"], citations=payload.get("citations"))
    except Exception:
        db.rollback()
        logger.exception("Failed to persist chat messages (session=%s)", session_id)
    return session_id


@router.post("/agent/ask")
def ask_agentic(req: AskRequest, db: Session = Depends(get_db)):
    """Agentic RAG: an LLM planner chooses retrieval tools (exact lookup, filtered statute search, judgment
    search, delegated legislation, overviews, IPC<->BNS mapping) before the same grounded answer chain as
    /ask. The response adds `agent.trace` (tool calls), `agent.mode` and the parsed filters."""
    from app.rag.agent import run_agent

    user_query = (req.query or req.question or "").strip()
    if not user_query:
        raise HTTPException(status_code=400, detail="Query string cannot be empty.")
    selected_provider = (req.provider or req.model or settings.DEFAULT_LLM_PROVIDER or "ollama").lower()
    raw_model = req.model_name or req.model
    selected_model_name = raw_model if (raw_model and raw_model.lower() not in ["groq", "gemini", "ollama"]) else None

    chat_history = req.history or []
    if not chat_history and req.session_id:
        try:
            chat_history = [{"role": m.role, "content": m.content} for m in get_session_messages(db, req.session_id)]
        except Exception:
            chat_history = []

    try:
        retrieval_query = user_query
        if chat_history:
            try:
                retrieval_query = contextualize_query(user_query, chat_history=chat_history, provider=selected_provider)
            except Exception:
                retrieval_query = user_query

        try:
            agent = run_agent(retrieval_query, get_active_retriever(), provider=selected_provider,
                              model_name=selected_model_name)
        except Exception:
            logger.exception("Agent retrieval failed; answering with no provisions")
            agent = {"documents": [], "trace": [], "filters": [], "mode": "error"}

        result = run_legal_rag_chain(query=user_query, retrieved_documents=agent["documents"],
                                     provider=selected_provider, model_name=selected_model_name,
                                     chat_history=chat_history)

        session_id = req.session_id
        try:
            if not session_id:
                session_id = create_session(db, title=user_query[:40], model=selected_provider).id
            else:
                create_session(db, title=user_query[:40], model=selected_provider, session_id=session_id)
            save_message(db, session_id=session_id, role="user", content=user_query)
            save_message(db, session_id=session_id, role="assistant", content=result["answer"],
                         citations=result["citations"])
        except Exception:
            db.rollback()
            logger.exception("Failed to persist chat messages (session=%s)", session_id)

        result["session_id"] = session_id
        result["sources"] = result.get("citations") or []
        result["agent"] = {"mode": agent["mode"], "filters": agent["filters"], "trace": agent["trace"]}
        # result["verification"] comes from run_legal_rag_chain (citation check + one repair pass).
        return result
    except Exception:
        logger.exception("Agentic ask pipeline failed")
        raise HTTPException(status_code=500, detail="The question could not be processed. See server logs.")


@router.get("/sessions")
def list_sessions(db: Session = Depends(get_db)):
    """Returns list of chat sessions with message counts."""
    try:
        sessions = get_all_sessions(db)
        return [
            {
                "id": s.id,
                "title": s.title,
                "model": s.model,
                "created_at": s.created_at.isoformat(),
                "message_count": len(s.messages) if s.messages else 0
            }
            for s in sessions
        ]
    except Exception:
        logger.exception("Failed to list sessions")
        raise HTTPException(status_code=503, detail="Chat history database is unavailable.")


@router.post("/sessions")
def create_new_session(req: SessionCreateRequest, db: Session = Depends(get_db)):
    """Creates a new session with an optional user-defined ID."""
    try:
        sess = create_session(
            db,
            title=req.title or "New Legal Query",
            model=req.model or "groq",
            session_id=req.id
        )
        return {
            "id": sess.id,
            "title": sess.title,
            "model": sess.model,
            "created_at": sess.created_at.isoformat(),
            "message_count": len(sess.messages) if sess.messages else 0
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to create session: {e}")


@router.delete("/sessions/{session_id}")
def delete_chat_session(session_id: str, db: Session = Depends(get_db)):
    """Deletes a single chat session and all its messages."""
    success = delete_session(db, session_id)
    if not success:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"status": "deleted", "id": session_id}


@router.delete("/sessions/{session_id}/messages")
def clear_chat_session_messages(session_id: str, db: Session = Depends(get_db)):
    """Clears all messages inside a specific session."""
    clear_session_messages(db, session_id)
    return {"status": "cleared", "id": session_id}


@router.delete("/sessions")
def delete_all_chat_sessions(db: Session = Depends(get_db)):
    """Deletes all sessions and messages across the application."""
    count = delete_all_sessions(db)
    return {"status": "all_deleted", "count": count}


@router.get("/sessions/{session_id}/messages")
def get_messages(session_id: str, db: Session = Depends(get_db)):
    """Returns chat history for a given session."""
    try:
        messages = get_session_messages(db, session_id)
        return [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "citations": json.loads(m.sources_json) if m.sources_json else [],
                "created_at": m.created_at.isoformat()
            }
            for m in messages
        ]
    except Exception:
        logger.exception("Failed to load messages (session=%s)", session_id)
        raise HTTPException(status_code=503, detail="Chat history database is unavailable.")


def _validate_hints(document_type: Optional[str], jurisdiction: Optional[str]):
    from app.corpus_build.metadata import canonical_state
    dtype = (document_type or "").strip().lower() or None
    if dtype and dtype not in ALLOWED_DOC_TYPES:
        raise HTTPException(status_code=400, detail=f"document_type must be one of {sorted(ALLOWED_DOC_TYPES)}.")
    juris = None
    if jurisdiction:
        juris = canonical_state(jurisdiction)
        if not juris:
            raise HTTPException(status_code=400, detail="jurisdiction must be 'Central' or an Indian state/UT name.")
    return dtype, juris


def _ingest_and_refresh(raw_docs, ocr_text: bool, dtype: Optional[str]) -> dict:
    """Shared tail of the upload and records endpoints: index, refresh caches, report."""
    from app.corpus_build.live_ingest import ingest_raw_docs
    report = ingest_raw_docs(raw_docs, ocr_text=ocr_text, type_hint=dtype)
    if report["chunks_added"]:
        invalidate_corpus_cache()      # corpus meter
        reset_retrieval_caches()       # corpus store + BM25 are rebuilt on the next query
    if not report["documents"]:
        raise HTTPException(status_code=422, detail={"message": "Nothing was indexed.", "skipped": report["skipped"]})
    for d in report["documents"]:
        d.pop("chunk_ids", None)       # internal (used by the acquisition hub for versioning)
    return {"status": "success", **report}


@router.post("/documents/upload")
async def upload_document(file: UploadFile = File(...), document_type: Optional[str] = Form(None),
                          jurisdiction: Optional[str] = Form(None), ocr_text: bool = Form(False)):
    """Uploads a legal document (PDF incl. scanned, DOCX, MD, TXT, HTML, JSON, JSONL) and indexes it with the
    same cleaning, metadata extraction and chunking as the offline corpus build.

    Optional form fields: document_type (act, rule, notification, judgment, ...), jurisdiction (state or
    'Central') when the text does not say, ocr_text=true when the text is OCR output.
    """
    from app.corpus_build.loaders import load_any
    # Strip any directory parts from the client-supplied name (blocks path traversal)
    safe_name = Path(file.filename or "").name
    if not safe_name or Path(safe_name).suffix.lower() not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported file type. Allowed: "
                                                    + ", ".join(sorted(ALLOWED_UPLOAD_EXTENSIONS)))
    dtype, juris = _validate_hints(document_type, jurisdiction)

    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is larger than 50 MB.")

    upload_dir = Path(__file__).resolve().parents[3] / "data" / "raw"
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_path = upload_dir / safe_name
    file_path.write_bytes(content)

    try:
        raw_docs = list(load_any(file_path, type_hint=dtype))
        for d in raw_docs:
            if juris:
                d.given["jurisdiction"] = juris
        return {"filename": safe_name, **_ingest_and_refresh(raw_docs, ocr_text, dtype)}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Document ingestion failed (file=%s)", safe_name)
        raise HTTPException(status_code=500, detail="Document ingestion failed. See server logs.")


class IngestRecordsRequest(BaseModel):
    records: List[dict]
    document_type: Optional[str] = None
    jurisdiction: Optional[str] = None
    text_field: Optional[str] = None
    source: Optional[str] = "api"
    ocr_text: bool = False


@router.post("/documents/ingest")
def ingest_records(req: IngestRecordsRequest):
    """Direct API ingestion: JSON objects from a scraper, court API or another system. Each record needs a text
    field (text/content/body/judgment/... or `text_field`); other fields map automatically (title/case_name,
    court, judgment_date, bench, petitioner, respondent, citation, url, jurisdiction, type, ...)."""
    from app.corpus_build.loaders import records_to_docs
    if not req.records:
        raise HTTPException(status_code=400, detail="records is empty.")
    if len(req.records) > MAX_API_RECORDS:
        raise HTTPException(status_code=413, detail=f"At most {MAX_API_RECORDS} records per request.")
    dtype, juris = _validate_hints(req.document_type, req.jurisdiction)
    try:
        raw_docs = records_to_docs(req.records, source=Path(req.source or "api").name, text_field=req.text_field,
                                   type_hint=dtype)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    for d in raw_docs:
        if juris and not d.given.get("jurisdiction"):
            d.given["jurisdiction"] = juris
    try:
        return _ingest_and_refresh(raw_docs, req.ocr_text, dtype)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Record ingestion failed")
        raise HTTPException(status_code=500, detail="Record ingestion failed. See server logs.")


@router.get("/documents/stats")
def get_corpus_stats(refresh: bool = False):
    """Returns comprehensive corpus meter statistics (documents, chunks, parent/child split, top docs)."""
    try:
        return get_corpus_meter_stats(force_refresh=refresh)
    except Exception as e:
        return {
            "status": "error",
            "error": str(e),
            "total_documents": 0,
            "total_chunks": 0,
            "child_chunks": 0,
            "parent_chunks": 0,
            "child_percentage": 0.0,
            "parent_percentage": 0.0,
            "avg_chunks_per_doc": 0,
            "vector_store": "ChromaDB"
        }

