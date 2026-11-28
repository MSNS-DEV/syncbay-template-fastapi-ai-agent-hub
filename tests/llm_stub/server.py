"""A deterministic OpenAI-compatible API for tests only (never shipped in the image).

- `GET /v1/models`
- `POST /v1/embeddings`: hashed bag-of-words vectors (stop words removed, L2-normalised), so
  texts that share words are close in cosine space.
- `POST /v1/chat/completions` (`stream` true or false): answers by echoing the ids and titles
  of the `<source id=".." title="..">` blocks it receives, citing them as [n], plus the first
  sentence of source 1. With no sources it says the documents do not cover the question.

Run: `python -m tests.llm_stub` (STUB_PORT 15650, STUB_API_KEY "stub-key", STUB_DELAY_MS 15).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

API_KEY = os.environ.get("STUB_API_KEY", "stub-key")
DEFAULT_DIMENSIONS = int(os.environ.get("STUB_DIMENSIONS", "1536"))
DELAY = int(os.environ.get("STUB_DELAY_MS", "15")) / 1000
STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
    ]
)
_WORD = re.compile(r"[a-z0-9]+")
_SOURCE = re.compile(r'<source id="(\d+)" title="([^"]*)"[^>]*>\n(.*?)\n</source>', re.S)

app = FastAPI(title="OpenAI-compatible test stub")
calls: dict[str, int] = {"embeddings": 0, "chat": 0, "models": 0}


def words(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in STOP_WORDS and len(w) > 1]


def embed(text: str, dimensions: int) -> list[float]:
    vector = [0.0] * dimensions
    for word in words(text):
        digest = hashlib.sha256(word.encode()).digest()
        index = int.from_bytes(digest[:4], "big") % dimensions
        vector[index] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0:
        vector[0] = 1.0
        return vector
    return [x / norm for x in vector]


def answer_for(messages: list[dict[str, Any]]) -> str:
    system = next((m["content"] for m in messages if m.get("role") == "system"), "")
    sources = _SOURCE.findall(system)
    if not sources:
        return "Your documents do not cover this question."
    first_id, first_title, first_body = sources[0]
    sentence = re.split(r"(?<=[.!?])\s", " ".join(first_body.split()), maxsplit=1)[0]
    cited = " ".join(f"[{sid}]" for sid, _, _ in sources)
    titles = "; ".join(f"{sid}={title}" for sid, title, _ in sources)
    return f"According to {first_title} [{first_id}]: {sentence} Sources used: {cited} ({titles})."


def _unauthorized(request: Request) -> JSONResponse | None:
    if request.headers.get("authorization") != f"Bearer {API_KEY}":
        return JSONResponse(
            {"error": {"message": "Incorrect API key provided", "type": "invalid_request_error"}},
            status_code=401,
        )
    return None


@app.get("/v1/models")
async def models(request: Request) -> JSONResponse:
    if (denied := _unauthorized(request)) is not None:
        return denied
    calls["models"] += 1
    return JSONResponse(
        {"object": "list", "data": [{"id": "stub-chat", "object": "model"}, {"id": "stub-embed"}]}
    )


@app.post("/v1/embeddings")
async def embeddings(request: Request) -> JSONResponse:
    if (denied := _unauthorized(request)) is not None:
        return denied
    calls["embeddings"] += 1
    body = await request.json()
    inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
    dims = int(body.get("dimensions") or DEFAULT_DIMENSIONS)
    return JSONResponse(
        {
            "object": "list",
            "model": body.get("model", "stub-embed"),
            "data": [
                {"object": "embedding", "index": i, "embedding": embed(text, dims)}
                for i, text in enumerate(inputs)
            ],
        }
    )


@app.post("/v1/chat/completions", response_model=None)
async def chat(request: Request) -> JSONResponse | StreamingResponse:
    if (denied := _unauthorized(request)) is not None:
        return denied
    calls["chat"] += 1
    body = await request.json()
    text = answer_for(body["messages"])
    model = body.get("model", "stub-chat")
    if not body.get("stream"):
        return JSONResponse(
            {
                "id": "chatcmpl-stub",
                "object": "chat.completion",
                "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text}}],
            }
        )

    async def events() -> AsyncIterator[bytes]:
        created = int(time.time())
        pieces = re.findall(r"\S+\s*", text)
        for i, piece in enumerate(pieces):
            delta: dict[str, Any] = {"content": piece}
            if i == 0:
                delta["role"] = "assistant"
            chunk = {
                "id": "chatcmpl-stub",
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
            yield f"data: {json.dumps(chunk)}\n\n".encode()
            await asyncio.sleep(DELAY)
        final = {
            "id": "chatcmpl-stub",
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield f"data: {json.dumps(final)}\n\n".encode()
        yield b"data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
