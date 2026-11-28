import pytest
from pydantic import ValidationError

from app.chat_helpers import cited_numbers, source_payload
from app.prompts import RetrievedChunk
from app.schemas import AskIn, RegisterIn, SessionCreateIn
from app.settings import Settings, format_settings_error, to_asyncpg_url

BASE = {"database_url": "postgresql://u:p@h:5432/d", "jwt_secret": "x" * 32}


def make(**kw):
    return Settings(**{**BASE, **kw})


def test_defaults():
    s = make()
    assert s.llm_base_url == "https://api.openai.com/v1"
    assert s.llm_chat_model == "gpt-4o-mini"
    assert s.llm_embed_model == "text-embedding-3-small"
    assert s.embed_dimensions == 1536
    assert not s.llm_configured
    assert s.max_upload_bytes == 5 * 1024 * 1024


def test_llm_configured_and_embed_fallbacks():
    s = make(llm_api_key=" sk-1 ", llm_base_url="http://ollama:11434/v1/")
    assert s.llm_configured
    assert s.llm_api_key == "sk-1"
    assert s.llm_base_url == "http://ollama:11434/v1"
    assert s.embed_url == s.llm_base_url
    assert s.embed_key == "sk-1"
    s2 = make(llm_api_key="g", embed_base_url="https://api.openai.com/v1", embed_api_key="o")
    assert (s2.embed_url, s2.embed_key) == ("https://api.openai.com/v1", "o")


@pytest.mark.parametrize(
    "kw",
    [
        {"jwt_secret": "short"},
        {"database_url": "mysql://x"},
        {"llm_base_url": "ftp://x"},
        {"embed_dimensions": 0},
        {"embed_dimensions": 3072},
        {"brand_primary": "red"},
        {"brand_logo_url": "javascript:alert(1)"},
        {"chunk_tokens": 200, "chunk_overlap_tokens": 200},
        {"rag_top_k": 0},
    ],
)
def test_invalid_settings(kw):
    with pytest.raises(ValidationError):
        make(**kw)


def test_settings_error_message_names_missing_vars(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError) as exc:
        Settings()
    message = format_settings_error(exc.value)
    assert "DATABASE_URL is required" in message
    assert "JWT_SECRET is required" in message


def test_asyncpg_url_and_sslmode():
    url, args = to_asyncpg_url("postgres://u:p@h/db?sslmode=require")
    assert url.drivername == "postgresql+asyncpg"
    assert args == {"ssl": "require"}
    assert "sslmode" not in str(url)
    with pytest.raises(ValueError, match="sslmode"):
        to_asyncpg_url("postgresql://u@h/db?sslmode=bogus")


def test_register_validation():
    ok = RegisterIn(email="A@Example.com", password="0123456789", display_name="  Ada   L ")
    assert ok.email == "a@example.com"
    assert ok.display_name == "Ada L"
    with pytest.raises(ValidationError):
        RegisterIn(email="not-an-email", password="0123456789")
    with pytest.raises(ValidationError):
        RegisterIn(email="a@example.com", password="short")
    with pytest.raises(ValidationError):
        RegisterIn(email="a@example.com", password="0123456789", admin=True)


def test_ask_validation():
    assert AskIn(content="  hi  ").content == "hi"
    with pytest.raises(ValidationError):
        AskIn(content="   ")
    with pytest.raises(ValidationError):
        AskIn(content="x" * 4001)
    assert SessionCreateIn(title="  ").title == "New chat"


def test_citations_mark_sources():
    chunks = [
        RetrievedChunk(1, "d1", "A", "", "alpha " * 100, 0.8),
        RetrievedChunk(2, "d2", "B", "H", "beta", 0.5),
    ]
    assert cited_numbers("x [2] y [10] [a]") == {2, 10}
    payload = source_payload(chunks, "See [2].")
    assert [p["cited"] for p in payload] == [False, True]
    assert payload[1] == {
        "n": 2,
        "document_id": "d2",
        "title": "B",
        "heading": "H",
        "snippet": "beta",
        "score": 0.5,
        "cited": True,
    }
    assert payload[0]["snippet"].endswith("…")
