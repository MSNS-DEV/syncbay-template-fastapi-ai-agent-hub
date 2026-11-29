# Contributing to FastAPI AI Agent Hub

Thanks for helping improve `syncbay-template-fastapi-ai-agent-hub`. This guide covers the local setup, the test
suites, the commit style and what a pull request needs.

- **Questions:** ask in [Discussions Q&A](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/discussions/categories/q-a).
- **Bugs and ideas:** [open an issue](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/issues/new/choose). Issues labelled
  [good first issue](https://github.com/MSNS-DEV/syncbay-template-fastapi-ai-agent-hub/labels/good%20first%20issue) are small and well described.
- **Security problems:** never in public. See [SECURITY.md](SECURITY.md).
- Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

Before you start on a larger change, open an issue or a discussion first, so that we can agree on the
approach. Templates stay small on purpose.

## Development setup

### With Docker

```bash
docker compose up
```

Open <http://localhost:15600>. Migrations run when the app starts. The README's
[Quick start](README.md#quick-start) lists the demo data, logins and host ports.

### Without Docker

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

## Running the tests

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

CI (`.github/workflows/ci.yml`, job `ci`) runs these suites on every push and pull request, and `main`
only accepts changes that pass it.

## Conventions

- **Configuration comes only from environment variables.** Add every new variable to `.env.example`
  (with a comment), to the README's variable table and, if people set it when deploying, to
  `syncbay.json`. A missing required variable must stop the app at start-up with a clear message.
- **Migrations** run at start-up and must be idempotent.
- **Security:** validate every input, use parameterised queries, never log secrets, tokens or
  personal data, and keep the container non-root.
- **Footprint:** keep dependencies few, pinned to exact versions, with the lockfile committed. If you
  change the `Dockerfile` or dependencies, measure again as described in the README's "Measured
  footprint" section and update `docs/metrics.json`.
- **UI:** semantic HTML with labels and visible focus, AA contrast, usable from 360 px wide, and dark
  mode. The end-to-end suite refreshes `docs/screenshots/`; commit them when the UI changes.
- **Docs:** `docs/spec.md` describes the behaviour; update it together with the code. Add user-visible
  changes to `CHANGELOG.md` under `## [Unreleased]`.

## Commit style

Commits follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):
`type(optional scope): summary`, in the imperative mood and at most 72 characters, for example

```text
fix(security): bound PDF extraction, extract off the event loop, ALLOW_REGISTRATION
```

Types used in this repository: `feat`, `fix`, `docs`, `test`, `build`, `ci`, `chore`, `refactor` and
`perf`. Security fixes use `fix(security):`. Explain the reason for the change in the body. Mark a
breaking change with `!` after the type and a `BREAKING CHANGE:` footer.

## Pull request checklist

- [ ] `uv run ruff check . && uv run ruff format --check . && uv run mypy` pass.
- [ ] `uv run pytest tests/unit` passes (and the integration/API suite if you touched data access).
- [ ] Integration tests use the stub in `tests/llm_stub`, never a real provider key.
- [ ] New or changed env vars are in `.env.example`, the README table and `syncbay.json` (if people set them).
- [ ] `docs/spec.md`, the README and `CHANGELOG.md` (`## [Unreleased]`) are up to date.
- [ ] No secrets, tokens or personal data in code, logs, fixtures or screenshots.
- [ ] One topic per pull request, with commits in the style above.

Draft pull requests are welcome if you want early feedback.

## Licence

By contributing, you agree that your contributions are licensed under the [MIT licence](LICENSE)
of this repository.
