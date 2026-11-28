"""Upload, list and delete documents. Ingestion runs in the background worker."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid

from fastapi import APIRouter, HTTPException, Response, UploadFile, status
from sqlalchemy import delete, select

from app.deps import CurrentUser, Session, State, enforce, require_llm
from app.extract import ExtractionError, clean_filename, extract, title_from
from app.models import Document
from app.schemas import DocumentOut

log = logging.getLogger("app.documents")
router = APIRouter(prefix="/api/documents", tags=["documents"])
READ_CHUNK = 64 * 1024
MAX_DOCUMENTS_LISTED = 500
# Text extraction runs in worker threads (off the event loop); at most two at once bounds
# the memory a burst of uploads can take.
_EXTRACT_SLOTS = asyncio.Semaphore(2)


async def _read_capped(file: UploadFile, max_bytes: int) -> bytes:
    """Read the upload, refusing it as soon as it is larger than the cap."""
    buf = bytearray()
    while chunk := await file.read(READ_CHUNK):
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"The file is larger than {max_bytes / (1024 * 1024):g} MB",
            )
    return bytes(buf)


@router.get("", response_model=list[DocumentOut])
async def list_documents(user: CurrentUser, db: Session) -> list[Document]:
    rows = await db.scalars(
        select(Document)
        .where(Document.user_id == user.id)
        .order_by(Document.created_at.desc())
        .limit(MAX_DOCUMENTS_LISTED)
    )
    return list(rows)


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=DocumentOut)
async def upload_document(
    file: UploadFile, response: Response, user: CurrentUser, state: State, db: Session
) -> Document:
    """Multipart upload (`file` field). Answers 202; poll the document until `ready`."""
    require_llm(state)
    s = state.settings
    enforce(state.limiter.hit("upload", str(user.id), s.rate_limit_upload_per_minute), response)
    filename = clean_filename(file.filename or "")
    data = await _read_capped(file, s.max_upload_bytes)
    try:
        async with _EXTRACT_SLOTS:
            extracted = await asyncio.to_thread(
                extract, filename, data, max_bytes=s.max_upload_bytes
            )
    except ExtractionError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    document = Document(
        id=uuid.uuid4(),
        user_id=user.id,
        title=title_from(filename, extracted.text, extracted.kind),
        filename=filename,
        content_type=extracted.content_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        text=extracted.text,
        status="queued",
        chunk_count=0,
    )
    db.add(document)
    await db.commit()
    await db.refresh(document)
    state.worker.enqueue(document.id)
    log.info(
        "document uploaded",
        extra={
            "document_id": str(document.id),
            "user_id": str(user.id),
            "bytes": len(data),
            "chars": len(extracted.text),
            "kind": extracted.kind,
        },
    )
    return document


async def _owned(db: Session, user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.user_id == user_id)
    )
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return document


@router.get("/{document_id}", response_model=DocumentOut)
async def get_document(document_id: uuid.UUID, user: CurrentUser, db: Session) -> Document:
    return await _owned(db, user.id, document_id)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: uuid.UUID, user: CurrentUser, db: Session) -> Response:
    result = await db.execute(
        delete(Document)
        .where(Document.id == document_id, Document.user_id == user.id)
        .returning(Document.id)
    )
    if result.first() is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    await db.commit()  # chunks go with it (ON DELETE CASCADE)
    log.info("document deleted", extra={"document_id": str(document_id), "user_id": str(user.id)})
    return Response(status_code=status.HTTP_204_NO_CONTENT)
