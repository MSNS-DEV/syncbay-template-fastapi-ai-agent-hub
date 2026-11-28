"""Chat sessions and streamed, source-cited answers (server-sent events)."""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select, update

from app.deps import AppState, CurrentUser, Session, State, enforce, require_llm
from app.llm import LlmError, LlmNotConfiguredError
from app.models import ChatSession, Message
from app.prompts import ChatMessage, RetrievedChunk, build_messages, session_title, snippet
from app.schemas import AskIn, MessageOut, SessionCreateIn, SessionDetailOut, SessionOut
from app.sse import comment, format_event
from app.vector_store import search

log = logging.getLogger("app.chat")
router = APIRouter(prefix="/api/chat", tags=["chat"])
MAX_SESSIONS_LISTED = 200
_CITATION = re.compile(r"\[(\d{1,2})\]")


def cited_numbers(answer: str) -> set[int]:
    return {int(n) for n in _CITATION.findall(answer)}


def source_payload(chunks: list[RetrievedChunk], answer: str) -> list[dict[str, Any]]:
    cited = cited_numbers(answer)
    return [
        {
            "n": i,
            "document_id": c.document_id,
            "title": c.title,
            "heading": c.heading,
            "snippet": snippet(c.content),
            "score": c.score,
            "cited": i in cited,
        }
        for i, c in enumerate(chunks, start=1)
    ]


async def _owned(db: Session, user_id: uuid.UUID, session_id: uuid.UUID) -> ChatSession:
    chat = await db.scalar(
        select(ChatSession).where(ChatSession.id == session_id, ChatSession.user_id == user_id)
    )
    if chat is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found")
    return chat


@router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(user: CurrentUser, db: Session) -> list[ChatSession]:
    rows = await db.scalars(
        select(ChatSession)
        .where(ChatSession.user_id == user.id)
        .order_by(ChatSession.updated_at.desc())
        .limit(MAX_SESSIONS_LISTED)
    )
    return list(rows)


@router.post("/sessions", status_code=status.HTTP_201_CREATED, response_model=SessionOut)
async def create_session(data: SessionCreateIn, user: CurrentUser, db: Session) -> ChatSession:
    chat = ChatSession(id=uuid.uuid4(), user_id=user.id, title=data.title)
    db.add(chat)
    await db.commit()
    await db.refresh(chat)
    return chat


@router.get("/sessions/{session_id}", response_model=SessionDetailOut)
async def get_session(session_id: uuid.UUID, user: CurrentUser, db: Session) -> SessionDetailOut:
    chat = await _owned(db, user.id, session_id)
    messages = await db.scalars(
        select(Message).where(Message.session_id == chat.id).order_by(Message.id)
    )
    return SessionDetailOut(
        id=chat.id,
        title=chat.title,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
        messages=[MessageOut.model_validate(m) for m in messages],
    )


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(session_id: uuid.UUID, user: CurrentUser, db: Session) -> Response:
    result = await db.execute(
        delete(ChatSession)
        .where(ChatSession.id == session_id, ChatSession.user_id == user.id)
        .returning(ChatSession.id)
    )
    if result.first() is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found")
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _history(db: Session, session_id: uuid.UUID, turns: int) -> list[ChatMessage]:
    if turns <= 0:
        return []
    rows = (
        await db.scalars(
            select(Message)
            .where(Message.session_id == session_id)
            .order_by(Message.id.desc())
            .limit(turns * 2)
        )
    ).all()
    return [{"role": m.role, "content": m.content} for m in reversed(rows)]


@router.post(
    "/sessions/{session_id}/messages",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": "Events: `token` {t}, `sources` [..], `done` {message_id}, "
            "`error` {message}",
        }
    },
)
async def ask(
    session_id: uuid.UUID,
    data: AskIn,
    response: Response,
    user: CurrentUser,
    state: State,
    db: Session,
) -> StreamingResponse:
    require_llm(state)
    s = state.settings
    chat = await _owned(db, user.id, session_id)
    enforce(state.limiter.hit("chat", str(user.id), s.rate_limit_chat_per_minute), response)
    history = await _history(db, chat.id, s.history_turns)
    db.add(Message(session_id=chat.id, role="user", content=data.content, sources=None))
    values: dict[str, Any] = {"updated_at": func.now()}
    if not history and chat.title == "New chat":
        values["title"] = session_title(data.content)
    await db.execute(update(ChatSession).where(ChatSession.id == chat.id).values(**values))
    await db.commit()
    return StreamingResponse(
        answer_stream(state, user.id, chat.id, data.content, history),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
            "X-RateLimit-Limit": response.headers.get("X-RateLimit-Limit", ""),
            "X-RateLimit-Remaining": response.headers.get("X-RateLimit-Remaining", ""),
        },
    )


async def answer_stream(
    state: AppState,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    question: str,
    history: list[ChatMessage],
) -> AsyncIterator[bytes]:
    s = state.settings
    started = time.perf_counter()
    parts: list[str] = []
    chunks: list[RetrievedChunk] = []
    finished = False
    yield comment("stream open")
    try:
        try:
            [vector] = await state.llm.embed([question])
            async with state.sessions() as db:
                chunks = await search(
                    db,
                    user_id=user_id,
                    embedding=vector,
                    embed_model=s.llm_embed_model,
                    dimensions=s.embed_dimensions,
                    top_k=s.rag_top_k,
                    min_score=s.rag_min_score,
                )
            async for text in state.llm.stream_chat(build_messages(question, chunks, history)):
                parts.append(text)
                yield format_event("token", {"t": text})
        except (LlmError, LlmNotConfiguredError) as exc:
            log.warning("answer failed", extra={"session_id": str(session_id), "error": str(exc)})
            yield format_event("error", {"message": str(exc)})
            return
        answer = "".join(parts)
        sources = source_payload(chunks, answer)
        yield format_event("sources", sources)
        message_id = await _save_answer(state, session_id, answer, sources)
        finished = True
        yield format_event("done", {"message_id": message_id})
        log.info(
            "answer streamed",
            extra={
                "session_id": str(session_id),
                "question_chars": len(question),
                "answer_chars": len(answer),
                "sources": len(chunks),
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
    finally:
        if not finished and parts:
            # The client went away mid-answer: keep what was generated.
            with anyio.CancelScope(shield=True):
                answer = "".join(parts)
                await _save_answer(state, session_id, answer, source_payload(chunks, answer))


async def _save_answer(
    state: AppState, session_id: uuid.UUID, answer: str, sources: list[dict[str, Any]]
) -> int | None:
    async with state.sessions() as db:
        exists = await db.scalar(select(ChatSession.id).where(ChatSession.id == session_id))
        if exists is None:
            return None  # the chat was deleted while answering
        message = Message(session_id=session_id, role="assistant", content=answer, sources=sources)
        db.add(message)
        await db.execute(
            update(ChatSession).where(ChatSession.id == session_id).values(updated_at=func.now())
        )
        await db.commit()
        return message.id
