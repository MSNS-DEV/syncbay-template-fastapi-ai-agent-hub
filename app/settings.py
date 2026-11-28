"""Configuration, read only from environment variables."""

from __future__ import annotations

import re
import sys
from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_SSLMODE_TO_ASYNCPG = {
    "disable": False,
    "allow": "allow",
    "prefer": "prefer",
    "require": "require",
    "verify-ca": "verify-ca",
    "verify-full": "verify-full",
}
# pgvector's HNSW index supports at most 2000 dimensions for the `vector` type.
MAX_EMBED_DIMENSIONS = 2000


def to_asyncpg_url(raw: str) -> tuple[URL, dict[str, Any]]:
    """Convert a `postgresql://` / `postgres://` URL into a SQLAlchemy asyncpg URL.

    libpq's `sslmode` query parameter is not understood by asyncpg, so it is removed from the
    URL and returned as the `ssl` connect argument instead.
    """
    value = raw.strip()
    for prefix in ("postgres://", "postgresql://", "postgresql+asyncpg://"):
        if value.startswith(prefix):
            value = "postgresql+asyncpg://" + value[len(prefix) :]
            break
    else:
        raise ValueError("DATABASE_URL must start with postgresql:// or postgres://")
    url = make_url(value)
    connect_args: dict[str, Any] = {}
    query = dict(url.query)
    sslmode = query.pop("sslmode", None)
    if isinstance(sslmode, str):
        if sslmode not in _SSLMODE_TO_ASYNCPG:
            raise ValueError(f"unsupported sslmode {sslmode!r} in DATABASE_URL")
        connect_args["ssl"] = _SSLMODE_TO_ASYNCPG[sslmode]
    return url.set(query=query), connect_args


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    database_url: str = Field(min_length=1)
    jwt_secret: str = Field(min_length=32)

    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    # Optional separate provider for embeddings (e.g. Groq for chat, OpenAI or Ollama for
    # embeddings). Empty = use LLM_BASE_URL / LLM_API_KEY.
    embed_base_url: str = ""
    embed_api_key: str = ""
    llm_chat_model: str = Field(default="gpt-4o-mini", min_length=1, max_length=200)
    llm_embed_model: str = Field(default="text-embedding-3-small", min_length=1, max_length=200)
    embed_dimensions: int = Field(default=1536, ge=1, le=MAX_EMBED_DIMENSIONS)
    llm_timeout_seconds: float = Field(default=60, gt=0, le=600)
    llm_temperature: float = Field(default=0.2, ge=0, le=2)

    rag_top_k: int = Field(default=5, ge=1, le=20)
    rag_min_score: float = Field(default=0.2, ge=-1, le=1)
    chunk_tokens: int = Field(default=800, ge=100, le=8000)
    chunk_overlap_tokens: int = Field(default=100, ge=0, le=2000)
    max_upload_mb: float = Field(default=5, gt=0, le=50)
    history_turns: int = Field(default=6, ge=0, le=40)

    rate_limit_auth_per_minute: int = Field(default=10, ge=1)
    rate_limit_chat_per_minute: int = Field(default=20, ge=1)
    rate_limit_upload_per_minute: int = Field(default=10, ge=1)

    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    session_ttl_hours: int = Field(default=24, ge=1, le=24 * 90)
    cookie_secure: bool = True
    trusted_proxy_hops: int = Field(default=0, ge=0, le=5)
    db_pool_size: int = Field(default=5, ge=1, le=50)
    seed_demo_data: bool = True
    # False closes sign-up (existing accounts keep working), so strangers who find the URL
    # cannot create accounts and spend the LLM_API_KEY budget.
    allow_registration: bool = True

    brand_name: str = Field(default="Syncbay", min_length=1, max_length=60)
    brand_logo_url: str = ""
    brand_primary: str = "#06b6d4"

    @field_validator("log_level", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        return v.lower() if isinstance(v, str) else v

    @field_validator("database_url")
    @classmethod
    def _db_url(cls, v: str) -> str:
        to_asyncpg_url(v)
        return v

    @field_validator("llm_base_url", "embed_base_url")
    @classmethod
    def _llm_url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if v and not v.startswith(("https://", "http://")):
            raise ValueError("must be an http(s) URL such as https://api.openai.com/v1")
        return v

    @field_validator("llm_api_key", "embed_api_key")
    @classmethod
    def _key(cls, v: str) -> str:
        return v.strip()

    @field_validator("brand_primary")
    @classmethod
    def _hex(cls, v: str) -> str:
        if not _HEX_COLOR.match(v):
            raise ValueError("BRAND_PRIMARY must be a hex colour such as #06b6d4")
        return v

    @field_validator("brand_logo_url")
    @classmethod
    def _logo(cls, v: str) -> str:
        if v and not v.startswith(("https://", "http://", "/")):
            raise ValueError("BRAND_LOGO_URL must be an http(s) URL or an absolute path")
        return v

    @model_validator(mode="after")
    def _overlap(self) -> Settings:
        if self.chunk_overlap_tokens >= self.chunk_tokens:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be smaller than CHUNK_TOKENS")
        return self

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key) and bool(self.llm_base_url)

    @property
    def embed_url(self) -> str:
        return self.embed_base_url or self.llm_base_url

    @property
    def embed_key(self) -> str:
        return self.embed_api_key or self.llm_api_key

    @property
    def max_upload_bytes(self) -> int:
        return int(self.max_upload_mb * 1024 * 1024)

    @property
    def sqlalchemy_url(self) -> URL:
        return to_asyncpg_url(self.database_url)[0]

    @property
    def sqlalchemy_connect_args(self) -> dict[str, Any]:
        return to_asyncpg_url(self.database_url)[1]


def format_settings_error(exc: ValidationError) -> str:
    lines = ["Invalid configuration:"]
    for err in exc.errors():
        key = str(err["loc"][0]).upper() if err["loc"] else "?"
        if err["type"] == "missing":
            lines.append(f"  - {key} is required but not set")
        else:
            lines.append(f"  - {key}: {err['msg']}")
    return "\n".join(lines)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        print(format_settings_error(exc), file=sys.stderr)
        raise SystemExit(1) from None
