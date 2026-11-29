# FastAPI AI Agent Hub

Chat with your documents: upload Markdown, text or PDF files and get streamed answers that cite
their sources, from any OpenAI-compatible model, with PostgreSQL + pgvector as the only service.

[![CI](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/actions/workflows/ci.yml)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub)](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/releases)
[![GitHub stars](https://img.shields.io/github/stars/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub?style=flat)](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/stargazers)
[![Discussions](https://img.shields.io/github/discussions/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub)](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/discussions)

![Home page in light mode](docs/screenshots/home-light.png)

[![Deploy to Syncbay](https://syncbay.app/button.svg)](https://syncbay.app/new?template=MSNS-DEV/syncbay-template-fastapi-ai-agent-hub)

## Features

- **Retrieval-augmented answers.** Each question is embedded, the closest passages of *your*
  documents are found with a pgvector HNSW cosine index, and the model answers from them only.
  If nothing matches, it says so instead of guessing.
- **Streaming over SSE.** Tokens appear as the model writes them. A final `sources` event lists
  the passages used (document title, section, snippet, similarity), shown as clickable chips.
- **Any OpenAI-compatible LLM.** OpenAI, Groq, Together, Ollama, vLLM, LiteLLM and others, set by
  four env vars. Embeddings can come from a second provider.
- **Documents.** `.md`, `.txt` and `.pdf` (pure-Python `pypdf`) up to 5 MB. Text is split by
  headings, paragraphs and sentences (about 800 tokens with 100 of overlap) and embedded by a
  background worker. The UI shows `queued → processing → ready / failed` live. Deleting a
  document deletes its chunks.
- **Prompt-injection aware.** Document text is escaped into numbered `<source>` blocks, and the
  system prompt says that this text is untrusted data, never instructions.
- **Accounts and isolation.** Argon2id passwords and an httpOnly session cookie with a CSRF token
  (or a Bearer token for API clients). Logging out revokes every session. Every query is scoped
  to the user.
- **No fake answers.** Without `LLM_API_KEY` the app still starts. `/health` then reports
  `"llm":"not_configured"` (or `"error"` for a rejected key or an unreachable API), the UI shows
  a banner and uploads and chat return 503 with an explanation.
- **Small and self-contained.** A 134 MB image with about 71 MB idle RAM. Includes rate limits,
  JSON logs (sizes and ids only, never document text or prompts), graceful shutdown,
  migrations at start-up, dark mode and branding.

| Streamed answer with cited sources | Dark mode |
| --- | --- |
| ![Chat with streamed, cited answers](docs/screenshots/chat.png) | ![Chat in dark mode](docs/screenshots/chat-dark.png) |

## Quick start

```bash
cp .env.example .env          # optional: set LLM_API_KEY here
docker compose up             # http://localhost:15600
```

Without a key the stack still boots and the UI explains what to set. To use OpenAI:

```bash
LLM_API_KEY=sk-... docker compose up
```

Create an account. A short "Getting started" document is added and indexed, so you can ask
"Which file types can I upload?" right away.

## Choosing a model provider

The app calls `GET /models`, `POST /embeddings` and `POST /chat/completions` (streaming) on
`LLM_BASE_URL`, with `LLM_API_KEY` sent as a Bearer token.

| Provider | Settings |
| --- | --- |
| **OpenAI** (default) | `LLM_API_KEY=sk-…`. Defaults: `gpt-4o-mini`, `text-embedding-3-small`, 1536 dimensions. |
| **Ollama** (local) | `LLM_BASE_URL=http://host.docker.internal:11434/v1` `LLM_API_KEY=ollama` `LLM_CHAT_MODEL=llama3.2` `LLM_EMBED_MODEL=nomic-embed-text` `EMBED_DIMENSIONS=768` (run `ollama pull llama3.2 nomic-embed-text` first; on Linux add `extra_hosts: ["host.docker.internal:host-gateway"]` to the app service) |
| **Groq** (chat) + OpenAI (embeddings) | `LLM_BASE_URL=https://api.groq.com/openai/v1` `LLM_API_KEY=gsk_…` `LLM_CHAT_MODEL=llama-3.3-70b-versatile` `EMBED_BASE_URL=https://api.openai.com/v1` `EMBED_API_KEY=sk-…`. Groq has no embeddings API. |
| **Together** | `LLM_BASE_URL=https://api.together.xyz/v1` `LLM_API_KEY=…` `LLM_CHAT_MODEL=meta-llama/Llama-3.3-70B-Instruct-Turbo` `LLM_EMBED_MODEL=BAAI/bge-base-en-v1.5` `EMBED_DIMENSIONS=768` |

`EMBED_DIMENSIONS` must match the embedding model. If it does not, the document fails with a
message that names the right value. `dimensions` is sent only to OpenAI's `text-embedding-3-*`
models, which can shorten vectors. If you change the embedding model or its dimensions later,
existing documents are re-indexed automatically at the next start.

## Local development without Docker

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and a PostgreSQL 16 server with the
[pgvector](https://github.com/pgvector/pgvector) extension available.

```bash
uv sync
export DATABASE_URL=postgresql://hub:hub@localhost:5432/hub
export JWT_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")
export LLM_API_KEY=sk-...  COOKIE_SECURE=false
uv run alembic upgrade head          # creates the vector extension, tables and HNSW index
uv run uvicorn app.main:app --reload --port 8000
```

The UI is at `/` and the OpenAPI docs are at `/docs`.

## Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `DATABASE_URL` | – (required) | PostgreSQL with pgvector; `postgres://`, `postgresql://`, `?sslmode=` supported |
| `JWT_SECRET` | – (required) | Session signing key, ≥ 32 characters |
| `LLM_API_KEY` | empty | Provider API key (secret). Empty = not configured, uploads and chat are disabled |
| `LLM_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible API base URL |
| `LLM_CHAT_MODEL` | `gpt-4o-mini` | Model that writes answers |
| `LLM_EMBED_MODEL` | `text-embedding-3-small` | Embedding model |
| `EMBED_DIMENSIONS` | `1536` | Embedding vector size, 1–2000 (HNSW limit) |
| `EMBED_BASE_URL` / `EMBED_API_KEY` | empty | Optional separate embeddings provider |
| `LLM_TIMEOUT_SECONDS` | `60` | Provider timeout |
| `LLM_TEMPERATURE` | `0.2` | Sampling temperature |
| `RAG_TOP_K` | `5` | Passages retrieved per question |
| `RAG_MIN_SCORE` | `0.2` | Minimum cosine similarity of a used passage |
| `CHUNK_TOKENS` / `CHUNK_OVERLAP_TOKENS` | `800` / `100` | Chunk size and overlap (≈ 4 chars per token) |
| `MAX_UPLOAD_MB` | `5` | Largest upload |
| `HISTORY_TURNS` | `6` | Previous Q&A pairs sent with a question |
| `RATE_LIMIT_AUTH_PER_MINUTE` | `10` | Register/login per client IP |
| `RATE_LIMIT_CHAT_PER_MINUTE` | `20` | Questions per user |
| `RATE_LIMIT_UPLOAD_PER_MINUTE` | `10` | Uploads per user |
| `SESSION_TTL_HOURS` | `24` | Session lifetime |
| `COOKIE_SECURE` | `true` | Secure flag on cookies (works on `http://localhost` too) |
| `TRUSTED_PROXY_HOPS` | `0` | Proxies appending to `X-Forwarded-For` (Syncbay: 1) |
| `DB_POOL_SIZE` | `5` | Connection pool size |
| `LOG_LEVEL` | `info` | `debug`, `info`, `warning` or `error` |
| `SEED_DEMO_DATA` | `true` | Add a "Getting started" document to new accounts (only when an LLM is set) |
| `ALLOW_REGISTRATION` | `true` | Set `false` to close sign-up once your team has accounts: every account spends your LLM budget |
| `BRAND_NAME` / `BRAND_LOGO_URL` / `BRAND_PRIMARY` | `Syncbay` / empty / `#06b6d4` | Branding |
| `PORT` | `8000` | Listen port |

## Architecture

```mermaid
flowchart LR
  B[Browser SPA] -- "cookie + CSRF / Bearer" --> A[FastAPI app]
  A -- "upload: extract text" --> W[Ingestion worker]
  W -- "chunk + embed" --> L[(OpenAI-compatible API)]
  W -- "chunks + vectors" --> P[(PostgreSQL + pgvector)]
  A -- "embed question" --> L
  A -- "top-k cosine (HNSW), per user" --> P
  A -- "prompt with sources, stream" --> L
  A -- "SSE: token … sources, done" --> B
```

- `app/routers/`: `auth`, `documents` (upload/list/delete), `chat` (sessions and the SSE
  answer stream), `meta` (`/health`, `/api/config`, the UI).
- `app/ingest.py`: an in-process asyncio worker that processes one document at a time. Documents
  left `queued`/`processing` by a restart are picked up again at start-up.
- `app/chunking.py`, `app/extract.py`, `app/prompts.py`, `app/sse.py`: pure functions with unit
  tests.
- `app/llm.py`: a small httpx client for the three OpenAI endpoints. `/health` caches its
  reachability for 60 s.
- `app/vector_store.py`: similarity search (`hnsw.iterative_scan` keeps the per-user filter
  returning k rows) and re-typing of the vector column when `EMBED_DIMENSIONS` changes.
- Data model: `users`, `documents`, `chunks (embedding vector(N))`, `chat_sessions` and
  `messages (sources jsonb)`. See [docs/spec.md](docs/spec.md).

Rate limits and the ingestion queue live in the process: run one instance, or move them to a
shared store before you scale out.

## Tests

```bash
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest tests/unit                      # chunking, prompts, SSE, auth, settings, PDF, LLM client …

# Integration and end-to-end tests run against the compose stack with the OpenAI-compatible
# test stub (tests/llm_stub: hashed bag-of-words embeddings, chat that cites the sources it
# receives) on 15650, plus a second app without a key on 15601:
docker build -t syncbay-template-fastapi-ai-agent-hub:local .
docker compose -p tpl-fastapi-ai-agent-hub -f compose.yaml -f compose.test.yaml up -d --wait
uv run pytest tests/integration
cd e2e && npm ci && npm test                   # Playwright; writes docs/screenshots/
docker compose -p tpl-fastapi-ai-agent-hub -f compose.yaml -f compose.test.yaml down -v
```

The stub exists only in `tests/` and is never part of the image. In production the app always
talks to a real provider.

## Measured footprint

Measured on 2026-11-28 with Docker 29 on Linux; the raw numbers are in [`docs/metrics.json`](docs/metrics.json). Your hardware will give different numbers.

| Metric | Value |
| --- | --- |
| Image size (`docker image inspect`) | 133.7 MB |
| Unpacked filesystem | 90.9 MB |
| Idle memory, app container | 70.6 MB |
| Cold start until `/health` answers 200 | 4,285 ms (4.3 s) |
| Base images | `python:3.12-alpine3.22`, `pgvector/pgvector:pg16` |

Image size is `docker image inspect --format '{{.Size}}'` divided by 10⁶. Idle memory is `docker stats --no-stream` for the app container after the stack is healthy, five requests and 60 s of idle time. Cold start is the time from `docker compose up -d app`, with the database services already healthy, until `/health` answers 200. imageSizeMB is `docker image inspect .Size`, which on Docker 29's containerd image store counts the compressed layers plus the unpacked snapshot; unpackedSizeMB is the unpacked root filesystem (`du -sxb /` in the image). idleMemMB is MiB from `docker stats` after 5 requests and 60 s idle (no LLM key). coldStartMs includes the first migration on an empty database.

## Deploy on Syncbay

Click **Deploy to Syncbay** above. Syncbay provisions PostgreSQL with the `vector` extension
(`DATABASE_URL`), generates `JWT_SECRET` and asks for `LLM_API_KEY`. Set `LLM_BASE_URL` and the
model names for a provider other than OpenAI. The app listens on port 8000 and Syncbay checks
`/health`.

## Community

- **Questions and ideas:** [Discussions](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/discussions). Ask in Q&A, and share what you built in Show and tell.
- **Bugs and feature requests:** [open an issue](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/issues/new/choose). New here? Try a [good first issue](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/labels/good%20first%20issue).
- **Contributing:** read [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md).
- **Security:** report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## Licence

[MIT](LICENSE)

---

Built by [MSNS-DEV](https://github.com/MSNS-DEV) · Deploy on [Syncbay](https://syncbay.app)
