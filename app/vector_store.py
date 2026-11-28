"""pgvector schema reconciliation and similarity search."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.models import Chunk, Document
from app.prompts import RetrievedChunk

log = logging.getLogger("app.vector")
RECONCILE_LOCK_ID = 7_310_455_157


async def column_dimensions(engine: AsyncEngine) -> int | None:
    async with engine.connect() as conn:
        value = await conn.scalar(
            text(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
            )
        )
    return int(value) if value is not None and int(value) > 0 else None


async def reconcile_dimensions(engine: AsyncEngine, dimensions: int) -> bool:
    """Re-type `chunks.embedding` when EMBED_DIMENSIONS changed since the migration.

    Vectors of another size cannot be compared, so the old chunks are removed and their
    documents re-queued (the ingestion worker re-embeds them with the current model).
    Returns True when the column was changed.
    """
    if await column_dimensions(engine) == dimensions:
        return False
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": RECONCILE_LOCK_ID})
        current = await conn.scalar(
            text(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
            )
        )
        if current == dimensions:
            return False
        await conn.execute(text("DROP INDEX IF EXISTS ix_chunks_embedding_hnsw"))
        await conn.execute(text("DELETE FROM chunks"))
        await conn.execute(
            text(
                "UPDATE documents SET status = 'queued', chunk_count = 0, error = NULL "
                "WHERE status IN ('ready', 'processing')"
            )
        )
        # `dimensions` is a validated int (1..2000); DDL cannot take bind parameters.
        await conn.execute(
            text(f"ALTER TABLE chunks ALTER COLUMN embedding TYPE vector({int(dimensions)})")
        )
        await conn.execute(
            text(
                "CREATE INDEX ix_chunks_embedding_hnsw ON chunks "
                "USING hnsw (embedding vector_cosine_ops)"
            )
        )
    log.warning(
        "embedding column re-typed; documents will be re-indexed",
        extra={"from": current, "to": dimensions},
    )
    return True


async def search(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    embedding: list[float],
    embed_model: str,
    dimensions: int,
    top_k: int,
    min_score: float,
) -> list[RetrievedChunk]:
    """Top-k chunks of this user's ready documents by cosine similarity."""
    # HNSW applies the WHERE clause after the index scan; iterative scans (pgvector >= 0.8)
    # keep scanning until k rows pass the per-user filter. Older versions ignore the setting.
    await db.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
    await db.execute(text("SET LOCAL hnsw.ef_search = 100"))
    distance = Chunk.embedding.cosine_distance(embedding).label("distance")
    rows = (
        await db.execute(
            select(
                Chunk.id,
                Chunk.document_id,
                Document.title,
                Chunk.heading,
                Chunk.content,
                distance,
            )
            .join(Document, Document.id == Chunk.document_id)
            .where(
                Chunk.user_id == user_id,
                Document.user_id == user_id,
                Document.status == "ready",
                Document.embed_model == embed_model,
                Document.embed_dimensions == dimensions,
            )
            .order_by(distance)
            .limit(top_k)
        )
    ).all()
    await db.rollback()  # end the read transaction (and the SET LOCALs)
    results = [
        RetrievedChunk(
            chunk_id=int(r.id),
            document_id=str(r.document_id),
            title=r.title,
            heading=r.heading,
            content=r.content,
            score=round(1.0 - float(r.distance), 4),
        )
        for r in rows
    ]
    return [r for r in results if r.score >= min_score]
