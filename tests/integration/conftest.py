"""Integration fixtures: the app in-process against the compose Postgres (+pgvector) and the
OpenAI-compatible stub served by compose.test.yaml on 15650.

    docker compose -p tpl-fastapi-ai-agent-hub -f compose.yaml -f compose.test.yaml up -d --wait
    uv run pytest tests/integration
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import asyncpg
import httpx
import pytest
from fastapi import FastAPI

from app.deps import AppState
from app.main import create_app
from app.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
ADMIN_URL = os.environ.get("TEST_ADMIN_DATABASE_URL", "postgresql://hub:hub@127.0.0.1:15602/hub")
STUB_URL = os.environ.get("TEST_LLM_BASE_URL", "http://127.0.0.1:15650/v1")
STUB_KEY = "stub-key"
DIMS = 256
PASSWORD = "integration-pass-1"


def _reachable(url: str) -> bool:
    parsed = urlparse(url)
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 80), timeout=1):
            return True
    except OSError:
        return False


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _reachable(ADMIN_URL) and _reachable(STUB_URL):
        return
    skip = pytest.mark.skip(reason="compose test stack (Postgres 15602, LLM stub 15650) not up")
    for item in items:
        if "integration" in str(item.fspath):
            item.add_marker(skip)


def db_url(name: str) -> str:
    return ADMIN_URL.rsplit("/", 1)[0] + "/" + name


async def recreate_database(name: str) -> None:
    conn = await asyncpg.connect(ADMIN_URL)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


def migrate(name: str, dims: int) -> None:
    env = {**os.environ, "DATABASE_URL": db_url(name), "JWT_SECRET": "x" * 40}
    env["EMBED_DIMENSIONS"] = str(dims)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True
    )


def make_settings(database: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": db_url(database),
        "jwt_secret": "integration-secret-0123456789abcdef",
        "llm_base_url": STUB_URL,
        "llm_api_key": STUB_KEY,
        "llm_chat_model": "stub-chat",
        "llm_embed_model": "stub-embed",
        "embed_dimensions": DIMS,
        "cookie_secure": False,
        "seed_demo_data": False,
        "rate_limit_auth_per_minute": 1000,
        "rate_limit_chat_per_minute": 1000,
        "rate_limit_upload_per_minute": 1000,
        "log_level": "warning",
    }
    values.update(overrides)
    return Settings(**values)


@asynccontextmanager
async def running(settings: Settings) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://hub.test") as client:
            yield app, client


@pytest.fixture(scope="session")
async def database() -> str:
    name = "hub_it"
    await recreate_database(name)
    await asyncio.to_thread(migrate, name, DIMS)
    return name


@pytest.fixture(scope="session")
async def hub(database: str) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    async with running(make_settings(database)) as pair:
        yield pair


@pytest.fixture
def app(hub: tuple[FastAPI, httpx.AsyncClient]) -> FastAPI:
    return hub[0]


@pytest.fixture
def state(app: FastAPI) -> AppState:
    services: AppState = app.state.services
    return services


class User:
    """A logged-in browser-like client (cookie session + CSRF header)."""

    def __init__(self, client: httpx.AsyncClient, email: str) -> None:
        self.email = email
        self.client = client
        self.token = ""

    @property
    def headers(self) -> dict[str, str]:
        return {"X-CSRF-Token": self.client.cookies.get("csrf_token") or ""}

    async def upload(self, name: str, data: bytes) -> httpx.Response:
        return await self.client.post(
            "/api/documents", files={"file": (name, data)}, headers=self.headers
        )

    async def new_chat(self) -> str:
        res = await self.client.post("/api/chat/sessions", json={}, headers=self.headers)
        assert res.status_code == 201, res.text
        return str(res.json()["id"])

    async def ask(
        self, chat_id: str, question: str
    ) -> tuple[httpx.Response, list[tuple[str, Any]]]:
        res = await self.client.post(
            f"/api/chat/sessions/{chat_id}/messages",
            json={"content": question},
            headers=self.headers,
        )
        return res, parse_sse(res.text) if res.status_code == 200 else []


def parse_sse(body: str) -> list[tuple[str, Any]]:
    events = []
    for frame in body.split("\n\n"):
        name, data = "message", None
        for line in frame.split("\n"):
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if data is not None:
            events.append((name, data))
    return events


@pytest.fixture
async def new_user(app: FastAPI) -> AsyncIterator[Callable[..., Any]]:
    clients: list[httpx.AsyncClient] = []

    async def factory(name: str = "Tester") -> User:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://hub.test"
        )
        clients.append(client)
        email = f"it-{uuid.uuid4().hex[:10]}@example.com"
        res = await client.post(
            "/api/auth/register",
            json={"email": email, "password": PASSWORD, "display_name": name},
        )
        assert res.status_code == 201, res.text
        user = User(client, email)
        user.token = res.json()["access_token"]
        return user

    yield factory
    for client in clients:
        await client.aclose()
