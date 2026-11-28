"""Background ingestion: chunk → embed → store, one document at a time, in-process."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.chunking import chunk_document
from app.extract import KINDS
from app.llm import LlmClient, LlmError, LlmNotConfiguredError
from app.models import Chunk, Document
from app.settings import Settings

log = logging.getLogger("app.ingest")


def kind_of(filename: str) -> str:
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return KINDS.get(suffix, "text")


class IngestionWorker:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        llm: LlmClient,
    ) -> None:
        self._s = settings
        self._sessions = sessions
        self._llm = llm
        self._queue: asyncio.Queue[uuid.UUID] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._idle = asyncio.Event()
        self._idle.set()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="ingestion-worker")

    async def stop(self) -> None:
        """Cancel the worker. A document it was processing stays `processing` and is resumed
        at the next start-up."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def enqueue(self, document_id: uuid.UUID) -> None:
        self._idle.clear()
        self._queue.put_nowait(document_id)

    async def wait_idle(self) -> None:
        """Wait until the queue is drained (tests wrap this in `asyncio.timeout`)."""
        await self._idle.wait()

    async def resume(self) -> int:
        """Queue unfinished documents and re-index ones embedded with another model."""
        if not self._llm.configured:
            return 0
        s = self._s
        async with self._sessions() as db:
            await db.execute(
                update(Document)
                .where(
                    Document.status == "ready",
                    or_(
                        Document.embed_model.is_distinct_from(s.llm_embed_model),
                        Document.embed_dimensions.is_distinct_from(s.embed_dimensions),
                    ),
                )
                .values(status="queued", error=None)
            )
            await db.commit()
            ids = list(
                await db.scalars(
                    select(Document.id)
                    .where(Document.status.in_(("queued", "processing")))
                    .order_by(Document.created_at)
                )
            )
        for document_id in ids:
            self.enqueue(document_id)
        if ids:
            log.info("ingestion resumed", extra={"documents": len(ids)})
        return len(ids)

    async def _run(self) -> None:
        while True:
            document_id = await self._queue.get()
            try:
                await self.process(document_id)
            except Exception:
                log.exception("ingestion crashed", extra={"document_id": str(document_id)})
            finally:
                self._queue.task_done()
                if self._queue.empty():
                    self._idle.set()

    async def process(self, document_id: uuid.UUID) -> None:
        started = time.perf_counter()
        async with self._sessions() as db:
            claimed = await db.execute(
                update(Document)
                .where(Document.id == document_id, Document.status.in_(("queued", "processing")))
                .values(status="processing", error=None)
                .returning(Document.user_id)
            )
            row = claimed.first()
            await db.commit()
            if row is None:
                return  # deleted, or already handled
            user_id = row[0]
            loaded = (
                await db.execute(
                    select(Document.filename, Document.text).where(Document.id == document_id)
                )
            ).first()
            if loaded is None:
                return
            kind, text = kind_of(loaded[0]), loaded[1]

        try:
            chunks = chunk_document(
                text or "",
                kind=kind,
                chunk_tokens=self._s.chunk_tokens,
                overlap_tokens=self._s.chunk_overlap_tokens,
            )
            if not chunks:
                raise LlmError("No text to index")
            vectors = await self._llm.embed([c.embedding_input for c in chunks])
        except (LlmError, LlmNotConfiguredError) as exc:
            await self._fail(document_id, str(exc))
            return

        async with self._sessions() as db:
            try:
                await db.execute(delete(Chunk).where(Chunk.document_id == document_id))
                db.add_all(
                    Chunk(
                        document_id=document_id,
                        user_id=user_id,
                        ord=c.ord,
                        heading=c.heading,
                        content=c.content,
                        token_estimate=c.token_estimate,
                        embedding=v,
                    )
                    for c, v in zip(chunks, vectors, strict=True)
                )
                result = await db.execute(
                    update(Document)
                    .where(Document.id == document_id, Document.status == "processing")
                    .values(
                        status="ready",
                        error=None,
                        chunk_count=len(chunks),
                        embed_model=self._s.llm_embed_model,
                        embed_dimensions=self._s.embed_dimensions,
                    )
                    .returning(Document.id)
                )
                if result.first() is None:
                    await db.rollback()
                    return
                await db.commit()
            except IntegrityError:
                await db.rollback()  # the document was deleted while it was being embedded
                return
        log.info(
            "document indexed",
            extra={
                "document_id": str(document_id),
                "chunks": len(chunks),
                "chars": len(text or ""),
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )

    async def _fail(self, document_id: uuid.UUID, message: str) -> None:
        log.warning("document failed", extra={"document_id": str(document_id), "error": message})
        async with self._sessions() as db:
            await db.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(status="failed", error=message[:500], chunk_count=0)
            )
            await db.commit()
