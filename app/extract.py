"""Validate uploaded files and extract their text (.txt, .md, .pdf)."""

from __future__ import annotations

import io
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePath

from pypdf import PdfReader
from pypdf.errors import PdfReadError

log = logging.getLogger("app.extract")

KINDS = {".txt": "text", ".md": "markdown", ".markdown": "markdown", ".pdf": "pdf"}
CONTENT_TYPES = {"text": "text/plain", "markdown": "text/markdown", "pdf": "application/pdf"}
MAX_PDF_PAGES = 500
# A small PDF can expand to far more text than its size (compressed content streams, pages
# sharing one stream). Extraction stops past these, so one upload cannot pin the CPU for
# minutes or store and embed tens of MB of text.
PDF_TIME_BUDGET_SECONDS = 30.0


class ExtractionError(ValueError):
    """The file cannot be used; the message is safe to show to the user."""


@dataclass(frozen=True, slots=True)
class Extracted:
    kind: str  # "text" | "markdown" | "pdf"
    content_type: str
    text: str  # PDF pages are separated by form feeds


def kind_for(filename: str) -> str:
    suffix = PurePath(filename).suffix.lower()
    kind = KINDS.get(suffix)
    if kind is None:
        raise ExtractionError("Unsupported file type: upload a .txt, .md or .pdf file")
    return kind


def clean_filename(filename: str) -> str:
    name = PurePath(filename.replace("\\", "/")).name.strip()
    name = "".join(ch for ch in name if ch.isprintable())
    return name[:255] or "document"


def title_from(filename: str, text: str = "", kind: str = "text") -> str:
    """The first Markdown `# heading`, else the file name without extension."""
    if kind == "markdown":
        for line in text.splitlines()[:50]:
            stripped = line.strip()
            if stripped.startswith("# ") and stripped[2:].strip():
                return " ".join(stripped[2:].split()).strip("# ")[:200]
    stem = PurePath(filename).stem.replace("_", " ").replace("-", " ").strip()
    return (" ".join(stem.split()) or "Untitled")[:200]


def _decode_text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            raise ExtractionError("The file is not valid UTF-16 text") from None
    if b"\x00" in data[:8192]:
        raise ExtractionError("The file looks binary, not text")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Legacy 8-bit text: latin-1 never fails and keeps the content readable.
        return data.decode("latin-1")


def _pdf_text(
    data: bytes,
    *,
    max_chars: int,
    time_budget: float = PDF_TIME_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    deadline = clock() + time_budget
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractionError("Encrypted PDFs are not supported")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ExtractionError(f"PDFs are limited to {MAX_PDF_PAGES} pages")
        pages: list[str] = []
        total = 0
        for page in reader.pages:
            if clock() > deadline:
                raise ExtractionError("The PDF takes too long to read")
            text = page.extract_text() or ""
            total += len(text) + 1
            if total > max_chars:
                raise ExtractionError(
                    f"The PDF contains more than {max_chars:,} characters of text"
                )
            pages.append(text)
    except ExtractionError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        log.info("pdf parse failed", extra={"error": type(exc).__name__})
        raise ExtractionError("The PDF could not be read") from None
    return "\f".join(pages)


def extract(filename: str, data: bytes, *, max_bytes: int) -> Extracted:
    """Blocking (PDF parsing is CPU-bound): call it through `asyncio.to_thread`.

    Extracted text is capped at `max_bytes` characters, the most a text upload can hold.
    """
    kind = kind_for(filename)
    if not data:
        raise ExtractionError("The file is empty")
    if len(data) > max_bytes:
        raise ExtractionError(f"The file is larger than {max_bytes // (1024 * 1024)} MB")
    if kind == "pdf":
        if not data.startswith(b"%PDF-"):
            raise ExtractionError("The file is not a PDF")
        text = _pdf_text(data, max_chars=max_bytes)
    else:
        text = _decode_text(data)
    text = text.replace("\x00", "")
    if not text.replace("\f", "").strip():
        hint = " (scanned PDFs without a text layer are not supported)" if kind == "pdf" else ""
        raise ExtractionError("No text found in the file" + hint)
    return Extracted(kind=kind, content_type=CONTENT_TYPES[kind], text=text)
