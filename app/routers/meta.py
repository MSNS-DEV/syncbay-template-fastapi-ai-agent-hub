"""Health check, UI configuration and the web UI."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text

from app.deps import State
from app.extract import KINDS
from app.schemas import ConfigOut, HealthOut

log = logging.getLogger("app.health")
router = APIRouter(tags=["meta"])
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
CHECK_TIMEOUT_SECONDS = 2.0


async def _check_db(state: State) -> tuple[str, str]:
    """`SELECT 1` and the vector extension, on one connection."""
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS), state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            vector = await conn.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
    except Exception as exc:
        log.warning("health check failed", extra={"check": "db", "error": repr(exc)})
        return "error", "error"
    return "ok", "ok" if vector == 1 else "missing"


@router.get(
    "/health",
    response_model=HealthOut,
    responses={503: {"model": HealthOut, "description": "The database or pgvector is down"}},
)
async def health(state: State) -> JSONResponse:
    """DB and pgvector are checked on every call. LLM reachability is cached for 60 s and
    never makes the app unhealthy: a missing key is a configuration state, not an outage."""
    (db, vector), llm = await asyncio.gather(_check_db(state), state.llm.health())
    ok = db == "ok" and vector == "ok"
    body = HealthOut(
        status="ok" if ok else "error", checks={"db": db, "vector": vector, "llm": llm.status}
    )
    return JSONResponse(
        body.model_dump(), status_code=200 if ok else 503, headers={"Cache-Control": "no-store"}
    )


@router.get("/api/config", response_model=ConfigOut)
async def config(state: State) -> JSONResponse:
    s = state.settings
    llm = await state.llm.health()
    body = ConfigOut(
        brandName=s.brand_name,
        brandLogoUrl=s.brand_logo_url,
        brandPrimary=s.brand_primary,
        llm=llm.status,
        llmDetail=llm.detail,
        chatModel=s.llm_chat_model,
        embedModel=s.llm_embed_model,
        maxUploadMB=s.max_upload_mb,
        acceptedTypes=sorted(KINDS),
    )
    return JSONResponse(body.model_dump(), headers={"Cache-Control": "no-store"})


@router.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})
