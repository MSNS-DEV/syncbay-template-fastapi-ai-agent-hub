# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.0.0] - 2026-11-28

### Added

- Retrieval-augmented chat over your own documents with FastAPI, PostgreSQL 16 + pgvector
  (HNSW cosine index) and any OpenAI-compatible LLM (OpenAI, Groq, Together, Ollama …).
- Uploads of `.md`, `.txt` and `.pdf` (pypdf) up to 5 MB, chunked by headings, paragraphs and
  sentences with overlap, embedded by an in-process background worker with
  queued / processing / ready / failed status; unfinished work resumes after a restart.
- Answers streamed token by token over server-sent events, followed by the cited sources
  (title, section, snippet, score); chat sessions with stored history.
- Prompt-injection-aware prompting: document text is escaped into `<source>` blocks and
  treated as untrusted data.
- Optional separate embeddings provider (`EMBED_BASE_URL` / `EMBED_API_KEY`); changing the
  embedding model or `EMBED_DIMENSIONS` re-indexes documents automatically.
- Argon2id accounts, httpOnly session cookie + double-submit CSRF (or Bearer tokens), logout
  revokes every session; per-user isolation of documents, chunks and chats.
- In-memory rate limits for auth, uploads and chat; request body size limits; security headers.
- `/health` with database, pgvector and LLM reachability (cached 60 s); a missing key never
  fakes answers and is explained in the UI.
- Vanilla JS web UI with dark mode and `BRAND_*` branding; JSON logs without document text or
  prompts; graceful shutdown; Alembic migrations at start-up.
- Unit, integration (real Postgres + OpenAI-compatible stub) and Playwright end-to-end tests,
  Docker image on `python:3.12-alpine`, compose stack and CI.
- Community health files (contributing guide, Contributor Covenant 2.1, security policy, issue
  forms, pull request template) and a `release-announce` workflow that posts release notes to the
  Announcements discussion category.

### Security

- PDF text extraction runs in a worker thread (two at once), stops after 30 s and refuses PDFs whose
  text is larger than the upload byte cap, so a crafted PDF can no longer stall the event loop.
- New `ALLOW_REGISTRATION` setting (default `true`): set `false` to close sign-up so strangers
  cannot spend your LLM budget; existing accounts keep working.
