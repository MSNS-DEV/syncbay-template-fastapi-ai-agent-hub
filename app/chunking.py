"""Split document text into overlapping chunks for embedding.

Markdown is split by headings first, then by paragraphs, then by sentences, and finally by a
hard character cut for text without any boundaries. Token counts are estimated as
`CHARS_PER_TOKEN` characters per token, which is close enough for English text with OpenAI-style
tokenisers and needs no tokenizer download.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CHARS_PER_TOKEN = 4
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$")
_FENCE = re.compile(r"^(```|~~~)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_BLANK_LINES = re.compile(r"\n[ \t]*\n+")


@dataclass(frozen=True, slots=True)
class Section:
    heading: str  # "Guide > Install" (heading path), or "" before the first heading
    text: str


@dataclass(frozen=True, slots=True)
class TextChunk:
    ord: int
    heading: str
    content: str
    token_estimate: int

    @property
    def embedding_input(self) -> str:
        """What gets embedded: the heading path gives short chunks their context."""
        return f"{self.heading}\n\n{self.content}" if self.heading else self.content


def estimate_tokens(text: str) -> int:
    return max(1, (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN) if text else 0


def normalise(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def split_markdown_sections(text: str) -> list[Section]:
    """Split on ATX headings (`#` … `######`), ignoring `#` lines inside code fences."""
    sections: list[Section] = []
    path: list[tuple[int, str]] = []
    buf: list[str] = []
    in_fence = False

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            sections.append(Section(" > ".join(title for _, title in path), body))
        buf.clear()

    for line in normalise(text).split("\n"):
        if _FENCE.match(line.strip()):
            in_fence = not in_fence
            buf.append(line)
            continue
        match = None if in_fence else _HEADING.match(line)
        if match:
            flush()
            level = len(match.group(1))
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, match.group(2).strip()))
            continue
        buf.append(line)
    flush()
    return sections


def _split_long(piece: str, max_chars: int) -> list[str]:
    """Split one paragraph that is longer than a chunk: sentences, then a hard cut."""
    if len(piece) <= max_chars:
        return [piece]
    out: list[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(piece):
        while len(sentence) > max_chars:
            cut = sentence.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            if current:
                out.append(current)
                current = ""
            out.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if not sentence:
            continue
        if current and len(current) + 1 + len(sentence) > max_chars:
            out.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}" if current else sentence
    if current:
        out.append(current)
    return out


def _tail(text: str, max_chars: int) -> str:
    """The last `max_chars` of `text`, starting at a word boundary."""
    if max_chars <= 0 or not text:
        return ""
    if len(text) <= max_chars:
        return text
    tail = text[-max_chars:]
    space = tail.find(" ")
    return tail[space + 1 :] if 0 <= space < len(tail) // 2 else tail


def chunk_sections(
    sections: list[Section], *, chunk_tokens: int = 800, overlap_tokens: int = 100
) -> list[TextChunk]:
    if overlap_tokens >= chunk_tokens:
        raise ValueError("overlap must be smaller than the chunk size")
    max_chars = chunk_tokens * CHARS_PER_TOKEN
    overlap_chars = overlap_tokens * CHARS_PER_TOKEN
    chunks: list[TextChunk] = []

    for section in sections:
        paragraphs = [p.strip() for p in _BLANK_LINES.split(section.text) if p.strip()]
        pieces = [
            part for p in paragraphs for part in _split_long(p, max_chars - overlap_chars - 2)
        ]
        current: list[str] = []
        size = 0
        for piece in pieces:
            added = len(piece) + (2 if current else 0)
            if current and size + added > max_chars:
                body = "\n\n".join(current)
                chunks.append(_make(len(chunks), section.heading, body))
                carried = _tail(body, overlap_chars)  # overlap that starts the next chunk
                current = [carried] if carried else []
                size = len(carried)
                added = len(piece) + (2 if current else 0)
            current.append(piece)
            size += added
        if current:
            chunks.append(_make(len(chunks), section.heading, "\n\n".join(current)))
    return chunks


def _make(index: int, heading: str, content: str) -> TextChunk:
    return TextChunk(
        ord=index, heading=heading, content=content, token_estimate=estimate_tokens(content)
    )


def chunk_document(
    text: str, *, kind: str, chunk_tokens: int = 800, overlap_tokens: int = 100
) -> list[TextChunk]:
    """`kind` is "markdown", "text" or "pdf" (text with form feeds between pages)."""
    if kind == "markdown":
        sections = split_markdown_sections(text)
    elif kind == "pdf":
        sections = [
            Section(f"Page {i}", normalise(page))
            for i, page in enumerate(text.split("\f"), start=1)
            if normalise(page)
        ]
    else:
        body = normalise(text)
        sections = [Section("", body)] if body else []
    return chunk_sections(sections, chunk_tokens=chunk_tokens, overlap_tokens=overlap_tokens)
