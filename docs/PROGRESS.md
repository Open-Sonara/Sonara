# Development Progress Tracker

Legend: ✅ done (tested) · 🚧 in progress · ⬜ not started · ⏸️ deferred

_Last updated: 2026-11-27_

## Phase 1 — Project foundation

| Area | Item | Status | Notes |
|------|------|--------|-------|
| Planning | Architecture, schema, roadmap, standards, dependency/license review | ✅ | ARCHITECTURE.md, docs/DATABASE.md, ROADMAP.md, CONTRIBUTING.md, docs/DEPENDENCIES.md |
| Repo | Monorepo layout (`server/`, `web/`, `deploy/`, `docs/`) | ✅ | |
| Database | Alembic setup, initial migration, role/permission seed | ✅ | Upgrade/downgrade/check verified on PostgreSQL 17 |
| API | App factory, error envelope, request IDs, structured logging with redaction | ✅ | |
| API | Config via environment, persistent auto-generated secret key | ✅ | |
| Auth | Argon2id, hashed session tokens, cookies + bearer, CSRF, refresh rotation | ✅ | |
| Auth | Login rate limiting (user + IP), session list/revoke, password change | ✅ | |
| Accounts | Roles & permissions, user admin CRUD, last-admin protection | ✅ | |
| Accounts | Invitations, public registration toggle | ✅ | |
| Setup | Wizard API (status, first admin, summary, step tracking, complete) | ✅ | Optional `SONARA_SETUP_TOKEN` |
| Library | Library roots CRUD, path safety, overlap detection, directory browser | ✅ | |
| Settings | Validated settings groups (audio, library, background, accounts) | ✅ | |
| Jobs | Celery worker skeleton with heartbeats; DB-backed scheduler (SKIP LOCKED) | ✅ | First scheduled task: session purge |
| Health | `/health`, `/health/ready`, `/system/status`, `/system/info` | ✅ | |
| Audit | Audit log for admin/auth actions, secrets redacted | ✅ | |
| Web | Next.js app: setup wizard, login/register, shell, settings, admin | 🚧 | |
| Web | Persistent player store (queue logic, Media Session) | 🚧 | Wired to real tracks in Phase 2 |
| Deploy | Server, web, gateway Dockerfiles; docker-compose.yml; .env.example | 🚧 | Caddyfile validated locally; images build in CI |
| CI/CD | Lint/type/test workflows; multi-arch GHCR publishing | 🚧 | |
| Tests | Backend unit + integration (75 tests, 87% coverage) | ✅ | |
| Tests | Playwright e2e against composed stack | 🚧 | |
| Docs | README, INSTALLATION, CONFIGURATION, TROUBLESHOOTING, API, SECURITY, CONTRIBUTING, AGENTS, CHANGELOG | ✅ | Kept current with each change |

## Phase 2 — Core music library
| Item | Status |
|------|--------|
| Scanner (full/incremental/scheduled/manual, exclusions, missing files) | ⬜ |
| Tag extraction (Mutagen) and technical metadata (FFprobe) | ⬜ |
| Artists / albums / tracks / audio files schema + API | ⬜ |
| Artwork extraction, thumbnails, palettes | ⬜ |
| Search (FTS + trigram) | ⬜ |
| Range streaming | ⬜ |
| Library browsing UI + player wiring | ⬜ |

## Phases 3–10
Not started. See [ROADMAP.md](../ROADMAP.md).

## Known gaps / decisions pending
- Docker is not available on the primary development machine; container builds and the composed e2e run are verified in GitHub Actions.
- Symlink-escape unit test is skipped on Windows (symlinks need elevated rights); it runs in CI on Linux.
