"""End-to-end API behaviour against real Postgres + pgvector and the OpenAI-compatible stub."""

from __future__ import annotations

import asyncio

import asyncpg
import httpx
from sqlalchemy import func, select

from app.models import Chunk
from tests.integration.conftest import PASSWORD, db_url, make_settings, running
from tests.pdf_util import make_pdf

ROCKET_MD = b"""# Zephyr rocket manual

## Fuel

The Zephyr rocket burns liquid methane and liquid oxygen. Refuel the tanks every forty flights.

## Landing

Landing legs deploy at three hundred meters above the pad.
"""

BAKERY_PDF = make_pdf(
    [
        ["Sourdough bakery handbook", "Feed the starter with rye flour every morning."],
        ["Bake the loaves at two hundred thirty degrees for forty minutes."],
    ]
)


async def wait_ready(user, doc_id: str) -> dict:
    async with asyncio.timeout(20):
        while True:
            res = await user.client.get(f"/api/documents/{doc_id}")
            body = res.json()
            if body["status"] in ("ready", "failed"):
                return body
            await asyncio.sleep(0.1)


async def test_health_and_config(hub):
    _, client = hub
    res = await client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "checks": {"db": "ok", "vector": "ok", "llm": "ok"}}
    assert res.headers["cache-control"] == "no-store"
    cfg = (await client.get("/api/config")).json()
    assert cfg["llm"] == "ok"
    assert cfg["chatModel"] == "stub-chat"
    assert ".pdf" in cfg["acceptedTypes"]


async def test_security_headers_and_ui(hub):
    _, client = hub
    res = await client.get("/")
    assert res.status_code == 200
    assert "frame-ancestors 'none'" in res.headers["content-security-policy"]
    assert res.headers["x-content-type-options"] == "nosniff"


async def test_auth_flow(hub, new_user):
    _, client = hub
    user = await new_user("Ada")
    me = await user.client.get("/api/auth/me")
    assert me.json()["display_name"] == "Ada"
    # duplicate, wrong password, validation
    dup = await client.post("/api/auth/register", json={"email": user.email, "password": PASSWORD})
    assert dup.status_code == 409
    bad = await client.post("/api/auth/login", json={"email": user.email, "password": "nope"})
    assert bad.status_code == 401
    invalid = await client.post("/api/auth/register", json={"email": "x", "password": "short"})
    assert invalid.status_code == 422
    fields = {e["loc"][-1] for e in invalid.json()["detail"]}
    assert fields == {"email", "password"}
    # login gives a bearer token that works without cookies or CSRF
    login = await client.post("/api/auth/login", json={"email": user.email, "password": PASSWORD})
    token = login.json()["access_token"]
    async with httpx.AsyncClient(transport=client._transport, base_url="http://hub.test") as api:
        bearer = {"Authorization": f"Bearer {token}"}
        assert (await api.get("/api/auth/me", headers=bearer)).status_code == 200
        created = await api.post("/api/chat/sessions", json={}, headers=bearer)
        assert created.status_code == 201
        # logout revokes every token of the user
        assert (await api.post("/api/auth/logout", headers=bearer)).status_code == 204
        assert (await api.get("/api/auth/me", headers=bearer)).status_code == 401
    assert (await user.client.get("/api/auth/me")).status_code == 401


async def test_csrf_required_for_cookie_writes(new_user):
    user = await new_user()
    res = await user.client.post("/api/chat/sessions", json={})
    assert res.status_code == 403
    res = await user.client.post("/api/chat/sessions", json={}, headers={"X-CSRF-Token": "forged"})
    assert res.status_code == 403
    assert (await user.client.get("/api/chat/sessions")).status_code == 200


async def test_upload_validation(new_user):
    user = await new_user()
    assert (await user.upload("evil.exe", b"MZ")).status_code == 422
    empty = await user.upload("a.txt", b"")
    assert empty.status_code == 422
    assert empty.json()["detail"] == "The file is empty"
    fake = await user.upload("a.pdf", b"hello")
    assert fake.json()["detail"] == "The file is not a PDF"
    big = await user.upload("big.txt", b"a" * (5 * 1024 * 1024 + 10))
    assert big.status_code == 413
    async with httpx.AsyncClient(transport=user.client._transport, base_url="http://t") as anon:
        unauth = await anon.post("/api/documents", files={"file": ("a.txt", b"x")})
    assert unauth.status_code == 401


async def test_rag_flow_with_citations_and_delete(state, new_user):
    user = await new_user()
    md = await user.upload("rocket.md", ROCKET_MD)
    assert md.status_code == 202, md.text
    assert md.json()["status"] == "queued"
    assert md.json()["title"] == "Zephyr rocket manual"
    pdf = await user.upload("bakery.pdf", BAKERY_PDF)
    assert pdf.status_code == 202
    rocket = await wait_ready(user, md.json()["id"])
    bakery = await wait_ready(user, pdf.json()["id"])
    assert rocket["status"] == "ready", rocket
    assert rocket["chunk_count"] == 2
    assert bakery["status"] == "ready", bakery
    assert bakery["chunk_count"] == 2
    listed = (await user.client.get("/api/documents")).json()
    assert {d["id"] for d in listed} == {rocket["id"], bakery["id"]}
    assert "text" not in listed[0]

    chat = await user.new_chat()
    res, events = await user.ask(chat, "What fuel does the Zephyr rocket burn?")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    names = [n for n, _ in events]
    assert names.count("token") > 3
    assert names[-2:] == ["sources", "done"]
    answer = "".join(d["t"] for n, d in events if n == "token")
    assert "liquid methane" in answer
    sources = dict(events)["sources"]
    assert sources[0]["document_id"] == rocket["id"]
    assert sources[0]["heading"] == "Zephyr rocket manual > Fuel"
    assert sources[0]["cited"] is True
    assert all(s["document_id"] != bakery["id"] for s in sources)

    res, events = await user.ask(chat, "How long do I bake the sourdough loaves?")
    sources = dict(events)["sources"]
    assert sources[0]["document_id"] == bakery["id"]
    assert sources[0]["heading"] == "Page 2"

    detail = (await user.client.get(f"/api/chat/sessions/{chat}")).json()
    assert detail["title"] == "What fuel does the Zephyr rocket burn?"
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"] * 2
    assert detail["messages"][1]["sources"][0]["document_id"] == rocket["id"]

    # delete the rocket manual: its chunks go and it is never retrieved again
    deleted = await user.client.delete(f"/api/documents/{rocket['id']}", headers=user.headers)
    assert deleted.status_code == 204
    async with state.sessions() as db:
        left = await db.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.document_id == rocket["id"])
        )
    assert left == 0
    res, events = await user.ask(chat, "What fuel does the Zephyr rocket burn?")
    sources = dict(events)["sources"]
    assert all(s["document_id"] != rocket["id"] for s in sources)
    answer = "".join(d["t"] for n, d in events if n == "token")
    assert "methane" not in answer
    again = await user.client.delete(f"/api/documents/{rocket['id']}", headers=user.headers)
    assert again.status_code == 404


async def test_users_are_isolated(new_user):
    alice = await new_user("Alice")
    bob = await new_user("Bob")
    doc = (await alice.upload("rocket.md", ROCKET_MD)).json()
    await wait_ready(alice, doc["id"])
    alice_chat = await alice.new_chat()

    assert (await bob.client.get(f"/api/documents/{doc['id']}")).status_code == 404
    res = await bob.client.delete(f"/api/documents/{doc['id']}", headers=bob.headers)
    assert res.status_code == 404
    assert (await bob.client.get("/api/documents")).json() == []
    assert (await bob.client.get(f"/api/chat/sessions/{alice_chat}")).status_code == 404
    res, _ = await bob.ask(alice_chat, "hello")
    assert res.status_code == 404

    bob_chat = await bob.new_chat()
    _, events = await bob.ask(bob_chat, "What fuel does the Zephyr rocket burn?")
    assert dict(events)["sources"] == []
    answer = "".join(d["t"] for n, d in events if n == "token")
    assert answer == "Your documents do not cover this question."


async def test_rate_limits(state, new_user):
    user = await new_user()
    chat = await user.new_chat()
    state.settings.rate_limit_chat_per_minute = 1
    state.settings.rate_limit_upload_per_minute = 1
    try:
        first, _ = await user.ask(chat, "one")
        assert first.status_code == 200
        second, _ = await user.ask(chat, "two")
        assert second.status_code == 429
        assert int(second.headers["retry-after"]) >= 1
        assert (await user.upload("a.txt", b"hello there")).status_code == 202
        assert (await user.upload("b.txt", b"hello again")).status_code == 429
    finally:
        state.settings.rate_limit_chat_per_minute = 1000
        state.settings.rate_limit_upload_per_minute = 1000


async def test_chat_session_crud(new_user):
    user = await new_user()
    chat = await user.new_chat()
    assert [c["id"] for c in (await user.client.get("/api/chat/sessions")).json()] == [chat]
    empty, _ = await user.ask(chat, "   ")
    assert empty.status_code == 422
    assert (
        await user.client.delete(f"/api/chat/sessions/{chat}", headers=user.headers)
    ).status_code == 204
    assert (await user.client.get(f"/api/chat/sessions/{chat}")).status_code == 404


async def test_not_configured_mode(database):
    async with running(make_settings(database, llm_api_key="")) as (_, client):
        health = (await client.get("/health")).json()
        assert health["status"] == "ok"
        assert health["checks"]["llm"] == "not_configured"
        cfg = (await client.get("/api/config")).json()
        assert cfg["llm"] == "not_configured"
        reg = await client.post(
            "/api/auth/register", json={"email": "nokey@example.com", "password": PASSWORD}
        )
        csrf = {"X-CSRF-Token": client.cookies.get("csrf_token") or ""}
        assert reg.status_code == 201
        up = await client.post("/api/documents", files={"file": ("a.txt", b"x")}, headers=csrf)
        assert up.status_code == 503
        assert "LLM_API_KEY" in up.json()["detail"]
        chat = (await client.post("/api/chat/sessions", json={}, headers=csrf)).json()["id"]
        ask = await client.post(
            f"/api/chat/sessions/{chat}/messages", json={"content": "hi"}, headers=csrf
        )
        assert ask.status_code == 503


async def test_rejected_key_is_reported(database):
    async with running(make_settings(database, llm_api_key="wrong-key")) as (app, client):
        health = (await client.get("/health")).json()
        assert health["status"] == "ok"
        assert health["checks"]["llm"] == "error"
        assert "rejected the API key" in (await client.get("/api/config")).json()["llmDetail"]
        await client.post(
            "/api/auth/register", json={"email": "badkey@example.com", "password": PASSWORD}
        )
        csrf = {"X-CSRF-Token": client.cookies.get("csrf_token") or ""}
        doc = (
            await client.post("/api/documents", files={"file": ("a.txt", b"hello")}, headers=csrf)
        ).json()
        async with asyncio.timeout(10):
            await app.state.services.worker.wait_idle()
        failed = (await client.get(f"/api/documents/{doc['id']}")).json()
        assert failed["status"] == "failed"
        assert "rejected the API key" in failed["error"]


async def test_seed_document_and_dimension_change_reindexes():
    """A new account gets the Getting started doc; changing EMBED_DIMENSIONS re-types the column
    and re-indexes documents at the next start-up."""
    from tests.integration.conftest import migrate, recreate_database

    name = "hub_it_dims"
    await recreate_database(name)
    await asyncio.to_thread(migrate, name, 256)
    base = {"llm_embed_model": "text-embedding-3-small", "seed_demo_data": True}
    async with running(make_settings(name, embed_dimensions=256, **base)) as (app, client):
        await client.post(
            "/api/auth/register", json={"email": "dims@example.com", "password": PASSWORD}
        )
        async with asyncio.timeout(15):
            await app.state.services.worker.wait_idle()
        [doc] = (await client.get("/api/documents")).json()
        assert doc["title"] == "Getting started"
        assert doc["status"] == "ready"

    async with running(make_settings(name, embed_dimensions=128, **base)) as (app, client):
        async with asyncio.timeout(15):
            await app.state.services.worker.wait_idle()
        await client.post(
            "/api/auth/login", json={"email": "dims@example.com", "password": PASSWORD}
        )
        [doc] = (await client.get("/api/documents")).json()
        assert doc["status"] == "ready"
        conn = await asyncpg.connect(db_url(name))
        try:
            dims = await conn.fetchval(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
            )
            stored = await conn.fetchval("SELECT embed_dimensions FROM documents")
            index = await conn.fetchval(
                "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_chunks_embedding_hnsw'"
            )
        finally:
            await conn.close()
        assert dims == 128
        assert stored == 128
        assert "hnsw" in index


async def test_registration_can_be_closed(database):
    async with running(make_settings(database, allow_registration=False)) as (_, client):
        reg = await client.post(
            "/api/auth/register", json={"email": "closed@example.com", "password": PASSWORD}
        )
        assert reg.status_code == 403
        assert "closed" in reg.json()["detail"]
        assert "session" not in client.cookies

