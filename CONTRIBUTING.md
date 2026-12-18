# Contributing to Sonara

Thanks for helping. This document covers the development setup, workflow and coding standards.

## Repository layout

```
server/     Python: FastAPI API, Celery worker, scheduler, Alembic migrations, tests
web/        Next.js (TypeScript) user interface
deploy/     Gateway (Caddy) image, deployment templates, and the optional cloud gateway (deploy/cloud-gateway, a Cloudflare Worker)
docs/       API, installation, configuration, database, troubleshooting, progress
```

## Development setup

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 24+ with pnpm 12 (`npm install -g pnpm@12`; the version is pinned in `web/package.json`), PostgreSQL 15+ and Redis/Valkey (or Docker to run them).

```bash
# Services (Docker)
docker run -d --name sonara-pg -e POSTGRES_USER=sonara -e POSTGRES_PASSWORD=sonara -e POSTGRES_DB=sonara -p 5432:5432 postgres:17-alpine
docker run -d --name sonara-redis -p 6379:6379 valkey/valkey:8-alpine

# API
cd server
uv sync
export SONARA_ENVIRONMENT=development SONARA_LOG_FORMAT=console \
       SONARA_DATABASE_URL=postgresql+psycopg://sonara:sonara@localhost:5432/sonara \
       SONARA_REDIS_URL=redis://localhost:6379/0 \
       SONARA_DATA_DIR=./.dev/data SONARA_DOWNLOADS_DIR=./.dev/downloads \
       SONARA_LIBRARY_BASES=$HOME/Music
uv run sonara api --reload          # http://localhost:8000/api/docs
uv run sonara worker                # optional
uv run sonara scheduler             # optional

# Web
cd web
pnpm install
pnpm dev                            # http://localhost:3000 (proxies /api to :8000)
```

Sonara Connect (the `/ws/connect` WebSocket) doesn't work through the `pnpm dev` proxy: the proxy changes the `Host` header, so the socket fails the same-origin check, and Next's rewrites don't reliably carry WebSocket upgrades. To work on Connect, run the gateway (`deploy/gateway/Caddyfile` with `SONARA_API_UPSTREAM` and `SONARA_WEB_UPSTREAM` pointing at your API and web servers) and open Sonara through it, or add the dev origin to `SONARA_CORS_ORIGINS`.

## Checks (run before every push)

```bash
cd server
uv run ruff check . && uv run ruff format --check . && uv run mypy sonara
SONARA_TEST_DATABASE_URL=postgresql+psycopg://sonara:sonara@localhost:5432/sonara_test uv run pytest

cd web
pnpm lint && pnpm typecheck && pnpm test && pnpm build

cd deploy/cloud-gateway   # only when you change the cloud gateway (no dependencies, no Cloudflare account)
npm test
```

The test database is **dropped and recreated** by the test suite — never point `SONARA_TEST_DATABASE_URL` at real data.

CI runs the server tests in three parts at once; `SONARA_TEST_PART=1/3` (or `2/3`, `3/3`) runs one of them, every third test file in path order.

### A library to test with

`server/scripts/demo_library.py` writes a library of made-up music to a folder you then add as a library root: synthesized tracks, generated covers, fictional artists and two synchronized lyrics, all free to share. Tracks are FLAC or MP3 when FFmpeg is available, WAV otherwise. The README screenshots use it, and the e2e Spectrum check plays its album "Saltwater" when the server has it:

```bash
cd server
uv run python scripts/demo_library.py ~/Music/Demo                           # 8 albums, about 35 tracks
uv run python scripts/demo_library.py ~/Music/Demo --only Saltwater --seconds 30
```

## Workflow

- Branch from `main`; keep changes focused; one logical change per commit.
- Commit messages: imperative mood, short summary line (≤ 72 chars), optional body explaining *why*.
- Every change that alters behavior updates the relevant docs in this repository (`docs/API.md`, `docs/DATABASE.md`, `ARCHITECTURE.md`, `CHANGELOG.md`, `docs/PROGRESS.md`, `.env.example`). Guides (installation, configuration, troubleshooting, backups, developers, modules, SDKs) live in [Open-Sonara/Sonara-Docs](https://github.com/Open-Sonara/Sonara-Docs); open a pull request there too, linking this change.
- Database changes require a new Alembic migration (`uv run alembic revision --autogenerate -m "…"`), reviewed by hand. Never edit a released migration. Seed data in migrations uses frozen literals, not imports from application code.
- Features are complete or explicitly marked unavailable in the UI — no placeholder buttons or fake data.

## Releasing

1. Move the entries under `[Unreleased]` in `CHANGELOG.md` into a new `## [X.Y.Z] - YYYY-MM-DD` section. Set the version in `server/pyproject.toml`, `server/sonara/__init__.py` and `web/package.json`, then run `uv lock` in `server/`.
2. Commit, then `git tag vX.Y.Z && git push origin main vX.Y.Z`.

The Publish images workflow builds the multi-arch images (`:X.Y.Z`, `:X.Y`), then creates the GitHub release with that CHANGELOG section as its notes. The highest version also gets `:latest` and is marked as the latest release; a suffix (`v1.1.0-rc.1`) makes a pre-release. Every push to main publishes `:edge`.

Patch releases of a line that main has moved past are cut from `release/X.Y` (for example `release/1.0`): apply the fixes there, give them their own CHANGELOG section and version, tag that commit, and bring the same section and version to main. CI and image builds can also run on our own machines: see [.github/runner/README.md](.github/runner/README.md).

## Coding standards

### General
- Correctness, security and clarity over cleverness. Small functions, explicit names, no dead code.
- Never trust input: validate at the boundary (Pydantic / Zod-style types), enforce authorization in the backend.
- No shell execution. External programs are invoked with argument lists, timeouts and fixed options.
- All filesystem access to user-controlled paths goes through `sonara.core.paths`.
- Time is always timezone-aware UTC (`sonara.core.timeutil.utcnow()`).
- Secrets never appear in logs, errors, audit details or API responses.

### Python (`server/`)
- Python 3.12, type hints everywhere; `mypy --strict` must pass; `ruff` lint and format (line length 110).
- Layering: `api` (HTTP only) → `services` (business logic, transactions) → `models`. Workers and the scheduler call services; they never contain business logic.
- Services raise typed errors from `sonara.core.errors`; routers never build error responses by hand.
- SQLAlchemy 2.0 style (`select()`), no raw SQL string interpolation. Keyset (cursor) pagination for collections.
- External integrations implement a provider protocol and are registered, not imported directly by services.
- Tests: unit tests for pure logic; integration tests against real PostgreSQL for anything touching the database or HTTP. Mock only external network services. Every bug fix gets a regression test.

### TypeScript (`web/`)
- Strict TypeScript; no `any` without a comment explaining why.
- Server state through TanStack Query; global client state (playback, UI) through Zustand stores.
- All API calls go through the typed client in `src/lib/api`.
- Accessible components: labels, roles, keyboard support, visible focus, `prefers-reduced-motion`.
- No hardcoded demo data; empty and error states are designed, not afterthoughts.

## Licensing

Sonara is licensed under AGPL-3.0-or-later. By contributing you agree that your contributions are licensed under the same terms. New dependencies must be license-compatible (see [docs/DEPENDENCIES.md](docs/DEPENDENCIES.md)) and recorded there.
