import json

import httpx
import pytest

from app.llm import (
    STATUS_TTL_SECONDS,
    LlmClient,
    LlmError,
    LlmNotConfiguredError,
    wants_dimensions_param,
)
from app.settings import Settings

BASE = {"database_url": "postgresql://u:p@h/d", "jwt_secret": "x" * 32}


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def settings(**kw) -> Settings:
    defaults = {"llm_api_key": "k", "llm_base_url": "http://llm/v1", "embed_dimensions": 3}
    return Settings(**{**BASE, **defaults, **kw})


def sse(*chunks: str) -> bytes:
    return "".join(f"data: {c}\n\n" for c in chunks).encode()


def delta(text: str) -> str:
    return json.dumps({"choices": [{"index": 0, "delta": {"content": text}}]})


async def test_not_configured():
    client = LlmClient(settings(llm_api_key=""))
    assert (await client.health()).status == "not_configured"
    with pytest.raises(LlmNotConfiguredError):
        await client.embed(["x"])
    with pytest.raises(LlmNotConfiguredError):
        async for _ in client.stream_chat([]):
            pass
    await client.aclose()


async def test_health_is_cached_and_sends_bearer():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.headers.get("authorization")))
        return httpx.Response(200, json={"data": []})

    clock = Clock()
    client = LlmClient(settings(), transport=httpx.MockTransport(handler), clock=clock)
    assert (await client.health()).status == "ok"
    assert (await client.health()).status == "ok"
    assert seen == [("/v1/models", "Bearer k")]
    clock.now += STATUS_TTL_SECONDS + 1
    await client.health()
    assert len(seen) == 2
    await client.aclose()


async def test_health_reports_rejected_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "Incorrect API key provided"}})

    client = LlmClient(settings(), transport=httpx.MockTransport(handler))
    health = await client.health()
    assert health.status == "error"
    assert "rejected the API key" in health.detail
    assert "Incorrect API key" in health.detail
    await client.aclose()


async def test_health_unreachable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = LlmClient(settings(), transport=httpx.MockTransport(handler))
    assert (await client.health()).detail == "The chat API is unreachable"
    await client.aclose()


async def test_separate_embedding_provider_is_probed_and_used():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.url.path, request.headers.get("authorization")))
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0, 0]}]})
        return httpx.Response(200, json={"data": []})

    s = settings(embed_base_url="http://emb/v1", embed_api_key="e")
    client = LlmClient(s, transport=httpx.MockTransport(handler))
    await client.health()
    await client.embed(["x"])
    assert seen == [
        ("llm", "/v1/models", "Bearer k"),
        ("emb", "/v1/models", "Bearer e"),
        ("emb", "/v1/embeddings", "Bearer e"),
    ]
    await client.aclose()


async def test_embed_batches_orders_and_checks_dimensions():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        data = [{"index": i, "embedding": [float(i), 1.0, 2.0]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": list(reversed(data))})

    client = LlmClient(settings(), transport=httpx.MockTransport(handler))
    vectors = await client.embed([f"t{i}" for i in range(70)])
    assert len(vectors) == 70
    assert [len(b["input"]) for b in bodies] == [64, 6]
    assert vectors[1] == [1.0, 1.0, 2.0]
    assert bodies[0]["dimensions"] == 3  # OpenAI v3 model: vectors shortened server-side
    await client.aclose()

    wrong = LlmClient(settings(embed_dimensions=4), transport=httpx.MockTransport(handler))
    with pytest.raises(LlmError, match="EMBED_DIMENSIONS=3"):
        await wrong.embed(["x"])
    await wrong.aclose()


def test_dimensions_param_only_for_openai_v3():
    assert wants_dimensions_param("text-embedding-3-small")
    assert not wants_dimensions_param("nomic-embed-text")
    assert not wants_dimensions_param("text-embedding-ada-002")


async def test_embed_error_mapping():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "quota"}})

    client = LlmClient(settings(), transport=httpx.MockTransport(handler))
    with pytest.raises(LlmError, match="rate limiting or out of quota: quota"):
        await client.embed(["x"])
    await client.aclose()


async def test_stream_chat_yields_deltas_until_done():
    sent = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        body = sse(
            json.dumps({"choices": [{"delta": {"role": "assistant"}}]}),
            delta("Hel"),
            "not json",
            delta("lo"),
            "[DONE]",
            delta("ignored"),
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    client = LlmClient(settings(llm_chat_model="m"), transport=httpx.MockTransport(handler))
    out = [t async for t in client.stream_chat([{"role": "user", "content": "q"}])]
    assert out == ["Hel", "lo"]
    assert sent["stream"] is True
    assert sent["model"] == "m"
    await client.aclose()


async def test_stream_chat_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"message": "model not found"}})

    client = LlmClient(settings(), transport=httpx.MockTransport(handler))
    with pytest.raises(LlmError, match="does not know this model"):
        async for _ in client.stream_chat([]):
            pass
    await client.aclose()

    def midstream(request: httpx.Request) -> httpx.Response:
        body = sse(delta("a"), json.dumps({"error": {"message": "overloaded"}}))
        return httpx.Response(200, content=body)

    client = LlmClient(settings(), transport=httpx.MockTransport(midstream))
    got: list[str] = []

    async def consume() -> None:
        async for t in client.stream_chat([]):
            got.append(t)

    with pytest.raises(LlmError, match="overloaded"):
        await consume()
    assert got == ["a"]
    await client.aclose()
