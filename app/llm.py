"""A small client for OpenAI-compatible APIs (OpenAI, Groq, Together, Ollama, vLLM …).

Only three endpoints are used: `GET /models` (reachability), `POST /embeddings` and
`POST /chat/completions` with `stream: true`. The API key is sent as a Bearer token and never
logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from app.prompts import ChatMessage
from app.settings import Settings
from app.sse import delta_text, iter_sse_data

log = logging.getLogger("app.llm")

LlmStatus = Literal["ok", "not_configured", "error"]
STATUS_TTL_SECONDS = 60.0
EMBED_BATCH = 64


class LlmNotConfiguredError(RuntimeError):
    def __init__(self) -> None:
        super().__init__(
            "No LLM is configured: set LLM_API_KEY (and LLM_BASE_URL for a provider other "
            "than OpenAI) and restart the app."
        )


class LlmError(RuntimeError):
    """The provider failed or answered something unusable. The message is safe to show."""


@dataclass(frozen=True, slots=True)
class LlmHealth:
    status: LlmStatus
    detail: str
    checked_at: float


def _provider_error(response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            detail = str(err.get("message") or "")
        elif isinstance(err, str):
            detail = err
    except (ValueError, json.JSONDecodeError):
        detail = ""
    detail = " ".join(detail.split())[:200]
    if response.status_code in (401, 403):
        prefix = "The LLM provider rejected the API key (check LLM_API_KEY)"
    elif response.status_code == 404:
        prefix = "The LLM provider does not know this model or endpoint (check the model names)"
    elif response.status_code == 429:
        prefix = "The LLM provider is rate limiting or out of quota"
    else:
        prefix = f"The LLM provider answered HTTP {response.status_code}"
    return f"{prefix}: {detail}" if detail else prefix


def wants_dimensions_param(model: str) -> bool:
    """OpenAI's v3 embedding models can shorten vectors; most other providers reject the field."""
    return model.startswith("text-embedding-3")


class LlmClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._s = settings
        self._clock = clock
        self._health: LlmHealth | None = None
        self._health_lock = asyncio.Lock()
        self._http = self._client(settings.llm_base_url, settings.llm_api_key, transport)
        separate = (settings.embed_url, settings.embed_key) != (
            settings.llm_base_url,
            settings.llm_api_key,
        )
        self._embed_http = (
            self._client(settings.embed_url, settings.embed_key, transport)
            if separate
            else self._http
        )

    def _client(
        self, base_url: str, api_key: str, transport: httpx.AsyncBaseTransport | None
    ) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=(base_url or "http://invalid.localhost") + "/",
            timeout=httpx.Timeout(self._s.llm_timeout_seconds, connect=5.0),
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )

    @property
    def configured(self) -> bool:
        return self._s.llm_configured

    async def aclose(self) -> None:
        await self._http.aclose()
        if self._embed_http is not self._http:
            await self._embed_http.aclose()

    # ---- reachability ------------------------------------------------------------------
    async def health(self, *, force: bool = False) -> LlmHealth:
        if not self.configured:
            return LlmHealth("not_configured", "LLM_API_KEY is not set", self._clock())
        cached = self._health
        if not force and cached and self._clock() - cached.checked_at < STATUS_TTL_SECONDS:
            return cached
        async with self._health_lock:
            cached = self._health
            if not force and cached and self._clock() - cached.checked_at < STATUS_TTL_SECONDS:
                return cached
            self._health = await self._probe()
            return self._health

    async def _probe(self) -> LlmHealth:
        clients = [("chat", self._http)]
        if self._embed_http is not self._http:
            clients.append(("embeddings", self._embed_http))
        for name, client in clients:
            try:
                response = await client.get("models", timeout=5.0)
            except httpx.HTTPError as exc:
                log.warning("llm unreachable", extra={"api": name, "error": type(exc).__name__})
                return LlmHealth("error", f"The {name} API is unreachable", self._clock())
            if response.status_code != 200:
                log.warning(
                    "llm health failed", extra={"api": name, "status": response.status_code}
                )
                return LlmHealth("error", _provider_error(response), self._clock())
        return LlmHealth("ok", "", self._clock())

    def _mark_error(self, detail: str) -> None:
        self._health = LlmHealth("error", detail, self._clock())

    def _mark_ok(self) -> None:
        self._health = LlmHealth("ok", "", self._clock())

    # ---- embeddings --------------------------------------------------------------------
    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not self.configured:
            raise LlmNotConfiguredError()
        out: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            out.extend(await self._embed_batch(texts[start : start + EMBED_BATCH]))
        return out

    async def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        body: dict[str, Any] = {"model": self._s.llm_embed_model, "input": texts}
        if wants_dimensions_param(self._s.llm_embed_model):
            body["dimensions"] = self._s.embed_dimensions
        try:
            response = await self._embed_http.post("embeddings", json=body)
        except httpx.HTTPError as exc:
            log.warning("embedding request failed", extra={"error": type(exc).__name__})
            raise LlmError("The LLM API is unreachable") from None
        if response.status_code != 200:
            detail = _provider_error(response)
            if response.status_code in (401, 403):
                self._mark_error(detail)
            raise LlmError(detail)
        try:
            items = response.json()["data"]
            ordered = sorted(items, key=lambda item: int(item.get("index", 0)))
            vectors = [[float(x) for x in item["embedding"]] for item in ordered]
        except (ValueError, KeyError, TypeError) as exc:
            raise LlmError("The embedding response was not in OpenAI format") from exc
        if len(vectors) != len(texts):
            raise LlmError("The embedding response has the wrong number of vectors")
        for vector in vectors:
            if len(vector) != self._s.embed_dimensions:
                raise LlmError(
                    f"The embedding model returned {len(vector)}-dimensional vectors but "
                    f"EMBED_DIMENSIONS is {self._s.embed_dimensions}; set EMBED_DIMENSIONS="
                    f"{len(vector)}"
                )
        self._mark_ok()
        return vectors

    # ---- chat --------------------------------------------------------------------------
    async def stream_chat(self, messages: list[ChatMessage]) -> AsyncIterator[str]:
        """Yield the answer text as the provider streams it."""
        if not self.configured:
            raise LlmNotConfiguredError()
        body = {
            "model": self._s.llm_chat_model,
            "messages": messages,
            "stream": True,
            "temperature": self._s.llm_temperature,
        }
        try:
            async with self._http.stream("POST", "chat/completions", json=body) as response:
                if response.status_code != 200:
                    await response.aread()
                    detail = _provider_error(response)
                    if response.status_code in (401, 403):
                        self._mark_error(detail)
                    raise LlmError(detail)
                async for data in iter_sse_data(response.aiter_lines()):
                    if data.strip() == "[DONE]":
                        break
                    try:
                        payload = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                        message = str(payload["error"].get("message") or "stream error")[:200]
                        raise LlmError(f"The LLM provider reported an error: {message}")
                    text = delta_text(payload) if isinstance(payload, dict) else ""
                    if text:
                        yield text
        except httpx.HTTPError as exc:
            log.warning("chat stream failed", extra={"error": type(exc).__name__})
            raise LlmError("The connection to the LLM API failed") from None
        self._mark_ok()
