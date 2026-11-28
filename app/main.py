"""Application factory and lifespan (pools and the ingestion worker live for the app's life)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.db import create_engine, create_sessionmaker
from app.deps import AppState
from app.ingest import IngestionWorker
from app.llm import LlmClient
from app.logging_config import configure_logging
from app.middleware import BodySizeLimitMiddleware, RequestLogMiddleware, SecurityHeadersMiddleware
from app.ratelimit import RateLimiter
from app.routers import auth, chat, documents, meta
from app.settings import Settings, get_settings
from app.vector_store import reconcile_dimensions

log = logging.getLogger("app")
DEFAULT_BODY_LIMIT = 256 * 1024
MULTIPART_OVERHEAD = 64 * 1024


def build_state(
    settings: Settings, *, llm_transport: httpx.AsyncBaseTransport | None = None
) -> AppState:
    engine = create_engine(settings)
    sessions = create_sessionmaker(engine)
    llm = LlmClient(settings, transport=llm_transport)
    return AppState(
        settings=settings,
        engine=engine,
        sessions=sessions,
        limiter=RateLimiter(),
        llm=llm,
        worker=IngestionWorker(settings, sessions, llm),
    )


def create_app(
    settings: Settings | None = None, *, llm_transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        state = build_state(settings, llm_transport=llm_transport)
        app.state.services = state
        await reconcile_dimensions(state.engine, settings.embed_dimensions)
        state.worker.start()
        resumed = await state.worker.resume()
        log.info(
            "starting",
            extra={
                "port": settings.port,
                "llm": "configured" if settings.llm_configured else "not_configured",
                "chat_model": settings.llm_chat_model,
                "embed_model": settings.llm_embed_model,
                "embed_dimensions": settings.embed_dimensions,
                "resumed_documents": resumed,
            },
        )
        if not settings.llm_configured:
            log.warning("LLM_API_KEY is not set: uploads and chat are disabled until it is")
        try:
            yield
        finally:
            await state.worker.stop()
            await state.llm.aclose()
            await state.engine.dispose()
            log.info("stopped, pools closed")

    app = FastAPI(
        title="FastAPI AI Agent Hub",
        version="1.0.0",
        description="Chat with your documents: RAG over PostgreSQL + pgvector with any "
        "OpenAI-compatible LLM, answers streamed over SSE with cited sources.",
        lifespan=lifespan,
    )
    app.include_router(meta.router)
    app.include_router(auth.router)
    app.include_router(documents.router)
    app.include_router(chat.router)
    app.mount("/static", StaticFiles(directory=meta.STATIC_DIR), name="static")
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        BodySizeLimitMiddleware,
        default=DEFAULT_BODY_LIMIT,
        limits={"/api/documents": settings.max_upload_bytes + MULTIPART_OVERHEAD},
    )
    app.add_middleware(RequestLogMiddleware, trusted_proxy_hops=settings.trusted_proxy_hops)
    return app


def __getattr__(name: str) -> FastAPI:
    # `uvicorn app.main:app` builds the app lazily, so importing this module needs no env vars.
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(name)
