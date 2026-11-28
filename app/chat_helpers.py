"""Turn retrieved chunks into the `sources` event, marking the ones the answer cites."""

from __future__ import annotations

import re
from typing import Any

from app.prompts import RetrievedChunk, snippet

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
