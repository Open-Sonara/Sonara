# AGENTS.md

Guidance for automated coding agents (and humans) working in this repository. Read this first, then [ARCHITECTURE.md](ARCHITECTURE.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## What Sonara is
A self-hosted music platform: FastAPI + Celery + PostgreSQL backend (`server/`), Next.js frontend (`web/`), Caddy gateway (`deploy/gateway/`), delivered in phases ([ROADMAP.md](ROADMAP.md)). Local audio is the source of truth; integrations are optional and modular.

## Where to start
1. Check [docs/PROGRESS.md](docs/PROGRESS.md) for the current phase and open items.
2. Read the relevant sections of [docs/API.md](docs/API.md) and [docs/DATABASE.md](docs/DATABASE.md) before changing endpoints or tables.

## Commands
| Task | Command (from `server/`) |
|------|--------------------------|
| Install | `uv sync` |
| Lint / format | `uv run ruff check . && uv run ruff format .` |
| Types | `uv run mypy sonara` |
| Tests | `SONARA_TEST_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_test uv run pytest` |
| New migration | `uv run alembic revision --autogenerate -m "describe change"` then edit by hand |
| Run API | `uv run sonara api --reload` |

| Task | Command (from `web/`) |
|------|-----------------------|
| Install | `pnpm install` |
| Dev server | `pnpm dev` |
| Checks | `pnpm lint && pnpm typecheck && pnpm test && pnpm build` |
| E2E | `E2E_BASE_URL=http://localhost:8080 pnpm e2e` |

The SDKs live in [Open-Sonara/Sonara-SDK](https://github.com/Open-Sonara/Sonara-SDK), official modules in [Open-Sonara/Sonara-Modules](https://github.com/Open-Sonara/Sonara-Modules), official themes in [Open-Sonara/Sonara-Themes](https://github.com/Open-Sonara/Sonara-Themes), the registry of modules, themes and templates in [Open-Sonara/Sonara-Registry](https://github.com/Open-Sonara/Sonara-Registry), NAS deployment files in [Open-Sonara/Sonara-NAS](https://github.com/Open-Sonara/Sonara-NAS), and the desktop app in [Open-Sonara/Sonara-Desktop](https://github.com/Open-Sonara/Sonara-Desktop). The desktop player copies the web modules listed in its `scripts/web-files.json` (API client and types, player store, audio engine, queue sync, Connect, lyrics timing): keep those free of Next.js imports (`next/*`), and mention changes to them so the desktop app can sync (`pnpm sync:web` there). Registry entries and releases count as official only when signed with the official key; never commit that private key. When you change the module protocol (permissions, events, capabilities, `frontend` keys, block types, signatures), regenerate the contract, which is checked by `tests/unit/test_module_protocol.py`: `cd server && uv run python -m sonara.services.modules.protocol > ../docs/module-protocol-v1.json`.

## Rules
- **Never** add placeholder UI, fake data or features that look functional but are not. Unavailable features are labeled with the phase that delivers them.
- **Never** circumvent DRM or access controls, scrape private APIs, or pass user input to a shell. Spotify integration is metadata-only.
- Enforce permissions in the backend (`Depends(require("perm"))`) — not only in the UI.
- Route filesystem paths through `sonara.core.paths`; never write to read-only library roots; never delete audio by default.
- Database changes = new migration + update `docs/DATABASE.md`. API changes = update `docs/API.md`. Config changes = update `.env.example` here and `CONFIGURATION.md` in [Open-Sonara/Sonara-Docs](https://github.com/Open-Sonara/Sonara-Docs). Module protocol changes = regenerate `docs/module-protocol-v1.json` and update `MODULES.md` in Sonara-Docs. The guides live in Sonara-Docs; API.md, DATABASE.md and PROGRESS.md stay here.
- Keep `CHANGELOG.md` and `docs/PROGRESS.md` current in the same change.
- Run the checks above before committing; do not commit `.env`, `secret.key`, `.claude/` or other local tooling files.
- Commits are authored as the project maintainer; do not add AI attribution trailers.

## Architecture cheat sheet
- `server/sonara/api/v1/*` — routers (thin). `services/*` — logic + transactions. `models/*` — ORM. `schemas/*` — Pydantic I/O.
- `api/deps.py` — DB session (commits before response), auth (cookie/bearer), CSRF, `require()`.
- `services/settings.py` — validated settings groups stored in `system_settings`.
- `services/scheduling.py` + `scheduler/loop.py` — durable schedules; `worker/` — Celery tasks (ids only, DB is the source of truth).
- Errors: raise `sonara.core.errors.*`; the envelope is produced centrally.
