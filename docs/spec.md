# FastAPI AI Agent Hub — architect spec

## Purpose

A self-hostable "chat with your documents" app (retrieval-augmented generation). Users sign up,
upload `.txt`, `.md` and `.pdf` files, and ask questions. Answers are streamed token by token
from any OpenAI-compatible LLM (OpenAI, Groq, Together, Ollama, vLLM, LiteLLM …) and cite the
document passages they were grounded on. Vectors live in PostgreSQL with pgvector; there is no
other service.

It is a starting point for teams who want a small, readable RAG backend they own, not a
framework.

## Features

- **Accounts:** register / log in with e-mail + password (argon2id). Session = HS256 JWT in an
  httpOnly, SameSite=Lax cookie plus a double-submit CSRF token; the same JWT is accepted as a
  Bearer token for API clients. Logout bumps `users.token_version`, which revokes every token of
  that user.
- **Documents:** upload (≤ `MAX_UPLOAD_MB`, default 5 MB; `.txt`, `.md`, `.pdf` via `pypdf`).
  Text is extracted on upload (validation errors are immediate), then ingestion runs in an
  in-process background worker: chunk → embed (batched) → store. Status
  `queued → processing → ready | failed` (with an error message) is shown in the UI, which polls
  while anything is pending. Documents left `queued`/`processing` by a restart are picked up
  again at start-up. Deleting a document cascades to its chunks.
- **Chunking:** Markdown is split by headings, then paragraphs, then sentences; chunks target
  `CHUNK_TOKENS` (≈ 800 tokens, estimated as 4 characters per token) with `CHUNK_OVERLAP_TOKENS`
  (≈ 100) of overlap carried from the previous chunk. PDFs are split per page (heading
  "Page N"). Every chunk keeps its heading path, which is also embedded.
- **Chat:** sessions per user with stored history. For each question: embed it, retrieve the
  top `RAG_TOP_K` chunks of *this user's* ready documents by cosine distance (HNSW index,
  iterative scan so the per-user filter still returns k rows), drop chunks under
  `RAG_MIN_SCORE`, build the prompt (system prompt + last turns + sources), stream the answer
  over SSE, then send the cited sources (document title, heading, snippet, score) as a final
  event. The assistant message is stored with its sources.
- **Prompt-injection awareness:** document text is wrapped in `<source>` blocks, escaped so it
  cannot close the block, and the system prompt says source text is untrusted data and must
  never be followed as instructions.
- **Embedding model changes:** each document records the embedding model and dimensions it was
  indexed with. Retrieval only uses chunks indexed with the current model. At start-up, ready
  documents indexed with another model are re-queued; if `EMBED_DIMENSIONS` changed, the vector
  column is re-typed (stale chunks are removed first) and the HNSW index rebuilt.
- **Rate limits (in-memory, per instance):** auth per client IP, uploads and chat messages per
  user, fixed one-minute windows; 429 with `Retry-After`.
- **No fake answers:** with no `LLM_API_KEY` (or a key the provider rejects) the app still
  starts; `/health` reports `"llm":"not_configured"` / `"error"`, the UI shows a banner, uploads
  and chat answer 503 with an explanation.
- **UI:** server-served SPA (vanilla JS + CSS, no build step): auth, documents panel with upload
  and live status, chat sessions, streaming answer, source chips (expandable snippet), dark mode
  (system + toggle), branding via `BRAND_*`.
- **Ops:** `/health` (DB `SELECT 1`, `vector` extension present, LLM reachability via
  `GET {LLM_BASE_URL}/models`, cached 60 s; status 503 only when DB or vector fail — a missing
  LLM key is a configuration state, not an outage), JSON logs (one line per request; document
  text and prompts are never logged, only ids and sizes), graceful shutdown (uvicorn drains for
  ≤ 10 s; the ingestion worker is cancelled and its document resumes on the next start),
  migrations at start-up (Alembic, advisory-locked).

## Data model (PostgreSQL 16 + pgvector)

| Table | Columns |
| --- | --- |
| `users` | `id uuid pk`, `email text unique` (lower-cased), `password_hash`, `display_name`, `token_version int`, `created_at` |
| `documents` | `id uuid pk`, `user_id → users (cascade)`, `title`, `filename`, `content_type`, `size_bytes`, `sha256`, `text` (extracted), `status` (check: queued/processing/ready/failed), `error`, `chunk_count`, `embed_model`, `embed_dimensions`, `created_at`, `updated_at`; index `(user_id, created_at)` |
| `chunks` | `id bigserial pk`, `document_id → documents (cascade)`, `user_id`, `ord`, `heading`, `content`, `token_estimate`, `embedding vector(EMBED_DIMENSIONS)`; HNSW index `vector_cosine_ops`, btree `(user_id)` |
| `chat_sessions` | `id uuid pk`, `user_id → users (cascade)`, `title`, `created_at`, `updated_at` |
| `messages` | `id bigserial pk`, `session_id → chat_sessions (cascade)`, `role` (user/assistant), `content`, `sources jsonb`, `created_at` |

The first migration runs `CREATE EXTENSION IF NOT EXISTS vector`.

## Routes

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `GET /` | – | SPA |
| `GET /health` | – | `{"status","checks":{"db","vector","llm"}}`, `no-store` |
| `GET /api/config` | – | brand, LLM status + models, upload limits |
| `POST /api/auth/register` | rate-limited | create account, sets cookies |
| `POST /api/auth/login` | rate-limited | sets cookies, returns `access_token` |
| `POST /api/auth/logout` | session + CSRF | revoke tokens, clear cookies |
| `GET /api/auth/me` | session | current user |
| `GET /api/documents` | session | list (no text) |
| `POST /api/documents` | session + CSRF, rate-limited | multipart upload → 202 |
| `GET /api/documents/{id}` | session | one document |
| `DELETE /api/documents/{id}` | session + CSRF | delete (chunks cascade) |
| `GET /api/chat/sessions` | session | list |
| `POST /api/chat/sessions` | session + CSRF | create |
| `GET /api/chat/sessions/{id}` | session | session + messages |
| `DELETE /api/chat/sessions/{id}` | session + CSRF | delete |
| `POST /api/chat/sessions/{id}/messages` | session + CSRF, rate-limited | ask; `text/event-stream` with events `token`, `sources`, `done`, `error` |

Every id is scoped by `user_id` in the query; another user's id is a 404.

## Environment variables

`DATABASE_URL` (required), `JWT_SECRET` (required, ≥ 32 chars), `LLM_BASE_URL`
(default `https://api.openai.com/v1`), `LLM_API_KEY` (secret; empty = not configured; Ollama
accepts any non-empty value), `LLM_CHAT_MODEL` (`gpt-4o-mini`), `LLM_EMBED_MODEL`
(`text-embedding-3-small`), `EMBED_DIMENSIONS` (1536, 1–2000), `LLM_TIMEOUT_SECONDS` (60),
`LLM_TEMPERATURE` (0.2), `RAG_TOP_K` (5), `RAG_MIN_SCORE` (0.2), `CHUNK_TOKENS` (800),
`CHUNK_OVERLAP_TOKENS` (100), `MAX_UPLOAD_MB` (5), `HISTORY_TURNS` (6),
`RATE_LIMIT_AUTH_PER_MINUTE` (10), `RATE_LIMIT_CHAT_PER_MINUTE` (20),
`RATE_LIMIT_UPLOAD_PER_MINUTE` (10), `SESSION_TTL_HOURS` (24), `COOKIE_SECURE` (true),
`TRUSTED_PROXY_HOPS` (0), `DB_POOL_SIZE` (5), `LOG_LEVEL` (info), `ALLOW_REGISTRATION` (true;
false answers 403 on register), `SEED_DEMO_DATA` (true: new
accounts get a short "Getting started" document, ingested only when the LLM is configured),
`BRAND_NAME`, `BRAND_LOGO_URL`, `BRAND_PRIMARY`, `PORT` (8000).

## Services

PostgreSQL 16 with the `vector` extension (`pgvector/pgvector:pg16` in compose; Syncbay
provisions it from `services[].extensions: ["vector"]`). An OpenAI-compatible HTTP API, external.

## Tests

- Unit: chunking, prompt building/escaping, SSE framing and the upstream SSE parser, auth
  helpers (hashing, JWT, CSRF), settings/validation, file extraction, rate limiter.
- Integration (pytest, `tests/integration`): the app in-process against the compose Postgres and
  the OpenAI-compatible stub (`tests/llm_stub/`, deterministic hashed bag-of-words embeddings,
  streaming chat that echoes the source ids it was given).
- E2E (Playwright, `e2e/`): against `docker compose up` on 15600 with the stub on 15650, plus a
  second app instance without a key (15601) for the not-configured message.

## Non-goals

Multi-tenant workspaces/sharing, OCR of scanned PDFs, .docx, tool calling/agents executing
actions, re-ranking models, horizontal scaling of the rate limiter or ingestion worker
(single instance by design; documented), Redis.
