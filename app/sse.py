"""Server-sent events: framing our own events and parsing the LLM provider's stream."""

from __future__ import annotations

import json
from collections.abc import AsyncIterable, AsyncIterator
from typing import Any


def format_event(event: str, data: Any) -> bytes:
    """One SSE frame. `data` is JSON-encoded, so it never contains a raw newline."""
    if "\n" in event or "\r" in event or not event:
        raise ValueError("invalid event name")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n".encode()


def comment(text: str = "") -> bytes:
    """A comment frame; proxies see bytes flowing and keep the connection open."""
    return f": {text}\n\n".encode()


async def iter_sse_data(lines: AsyncIterable[str]) -> AsyncIterator[str]:
    """Yield the `data` of each event in an SSE line stream (multi-line data joined by "\\n")."""
    data: list[str] = []
    async for raw in lines:
        line = raw.rstrip("\r")
        if line == "":
            if data:
                yield "\n".join(data)
                data = []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "data":
            data.append(value)
    if data:
        yield "\n".join(data)


def delta_text(payload: dict[str, Any]) -> str:
    """The content delta of an OpenAI-style `chat.completion.chunk`."""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    delta = first.get("delta")
    if isinstance(delta, dict):
        content = delta.get("content")
        return content if isinstance(content, str) else ""
    return ""
