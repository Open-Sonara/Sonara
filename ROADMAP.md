# Sonara Roadmap

Sonara is delivered in phases. Each phase ends with working functionality, automated tests, updated documentation and verified acceptance criteria before the next begins. Per-feature status lives in [docs/PROGRESS.md](docs/PROGRESS.md).

| Phase | Theme | Status |
|-------|-------|--------|
| 1 | Project foundation | **Done** — container builds and CI pending the first CI run |
| 2 | Core music library | **Done** |
| 3 | Playlists | **Done** |
| 4 | Import & acquisition engine | **Done** |
| 5 | Automatic synchronization | **Done** |
| 6 | Automatic categorization | **Done** |
| 7 | Advanced discovery | **Done** |
| 8 | Advanced playback (incl. LRCLIB lyrics) | **Done** |
| 9 | Multi-user & statistics | **Done** |
| 10 | Release preparation | **In progress** |
| 11 | Audio recognition and duplicate tiers | Planned (extended spec §39) |
| 12 | Sonara Inbox: watched folder and automatic sorting | Planned (§41) |
| 13 | Sonara Rewind (replaces Wrapped) | Planned (§40) |
| 14 | Public Now Playing API, events, API keys and widgets | Planned (§36) |
| 15 | Multi-provider integrations | Planned (§38) |
| 16 | Music videos | Planned (§37) |

---

## Phase 1 — Project foundation

**Deliverables:** repository structure; Docker images (server, web, gateway) and Compose deployment; PostgreSQL schema with Alembic migrations; FastAPI foundation (errors, logging, config, health); authentication (Argon2id, hashed sessions, CSRF, rate limiting, revocation); roles and permissions; invitations and registration; first-run setup wizard (API + UI); user/admin settings UI; library-root management with a restricted directory browser; durable scheduler and Celery worker skeleton; CI; documentation set.

**Acceptance criteria**
- [x] `alembic upgrade head` / `downgrade base` work; models and migrations agree (`alembic check`).
- [x] First administrator can be created exactly once (concurrency-safe), optionally gated by a setup token.
- [x] Login, logout, refresh rotation, session listing/revocation, password change (revokes other sessions), disabled accounts.
- [x] CSRF enforced for cookie auth; bearer tokens supported for API clients.
- [x] Login rate limiting per user and per IP with `Retry-After`.
- [x] Backend permission checks on every admin endpoint (tested as a standard user).
- [x] Library roots restricted to allowed bases; traversal, symlink escape and overlapping roots rejected.
- [x] Settings groups validated server-side; validation errors map to fields.
- [x] Scheduler claims due tasks with `SKIP LOCKED` and survives restarts (state in PostgreSQL).
- [x] Health/readiness endpoints; system status reports DB, Redis, worker and scheduler.
- [ ] Web UI: setup wizard, login/register, app shell, settings and admin pages (typecheck, lint, unit tests, build green).
- [ ] Container images build for amd64 and arm64 in CI; `docker compose up` brings the stack to healthy.
- [ ] End-to-end tests (setup → login → admin) pass against the composed stack in CI.

## Phase 2 — Core music library
Library scanner (full/incremental/scheduled/manual, multiple roots, exclusions, missing-file and modification detection, unchanged files skipped), Mutagen tag extraction, FFprobe technical metadata, artists/albums/tracks/audio files, embedded and folder artwork with thumbnails and palettes, PostgreSQL FTS + trigram search, HTTP range streaming of original files, persistent web player wired to real tracks, library browsing pages (albums, artists, tracks).

**Exit criteria:** mount and scan an existing library; browse artists/albums/tracks; play music with seeking through the persistent player; search the library; rescans skip unchanged files.

## Phase 3 — Playlists
Custom playlists (CRUD, duplicate, merge, cover upload/generated mosaic, add tracks/albums/artists/playlists, multi-remove, drag-and-drop reorder with fractional positions, sort, search/filter within), Liked Songs, playlist folders (nested, depth limit), M3U/M3U8 and metadata export, server-side playback queue, listening events with play-counting rules, recently played.

## Phase 4 — Import & acquisition engine
Import providers (Spotify Web API where available, Spotify data export, CSV, JSON, M3U/M3U8, plain text), YouTube playlist enumeration via the yt-dlp provider, the reusable matching engine with labeled fixtures and calibrated thresholds, Chromaprint fingerprints, duplicate detection, authorized-source policy, durable download jobs (state machine, dedupe keys, heartbeats, retries with backoff, reconciler, disk-space guard, atomic moves), download manager UI, import dashboard and reports, SSE progress.

## Phase 5 — Automatic synchronization
Source subscriptions with schedules (hourly → weekly, custom cron), change detection (added/removed/reordered), approval and automatic acquisition modes, source-managed playlist ordering, removal policies, sync history, restart-safe recovery.

## Phase 6 — Automatic categorization
MusicBrainz + Cover Art Archive enrichment, metadata precedence with field locks and history/undo, metadata editor (single/bulk, merge artists/albums), genre taxonomy with aliases and normalization, moods/activities/eras/languages with confidence and provenance, optional local audio analysis (BPM, key, loudness, energy…), classification review dashboard.

## Phase 7 — Advanced discovery
Smart playlists with a visual rule builder (nested AND/OR), refresh triggers, recommendations (daily mixes, discover, on repeat, repeat rewind, new in library), artist/track radio, audio-similarity embeddings, cold-start strategy.

## Phase 8 — Advanced playback
Gapless playback, crossfade, ReplayGain/loudness normalization, equalizer, playback speed, sleep timer, on-demand transcoding with cache and quality presets, **lyrics** (embedded, `.lrc`, user edits, and LRCLIB download-and-store for offline use with synced highlighting, click-to-seek and timing offsets), device sessions and Sonara Connect over authenticated WebSockets.

## Phase 9 — Multi-user & statistics
Collaborative playlists with conflict-safe edits and activity history, playlist sharing, listening statistics dashboard, Sonara Wrapped (shareable cards without server details), notification center with webhooks (Discord), optional TOTP 2FA and OpenID Connect, administration improvements.

## Phase 10 — Release preparation
Benchmarks (10k / 100k / 300k-track libraries), security review, accessibility audit (WCAG 2.2 AA), mobile/PWA hardening (service worker, offline caching), backup/restore testing, ARM64 verification, Unraid template, TrueNAS/Synology/Portainer guides, documentation completion, stable images.

## Extended specification (1.x)

Phases 11–16 come from the extended specification (Part 1, §36–41). They ship as 1.x releases after 1.0.

## Phase 11 — Audio recognition and duplicate tiers
A modular recognition interface (local Chromaprint, AcoustID with the operator's key and its rate limits, MusicBrainz resolution; optional providers as modules, none paid or required), a permanent local fingerprint store with algorithm and version, recognition jobs for untagged or misnamed files with confidence and review, duplicate tiers (exact file, identical recording, probable, related) with automatic linking only for the first two, configurable duplicate handling (keep both, best, original, smallest, lossless, ask, quarantine), and an unidentified-music dashboard with bulk recognition and approval.

## Phase 12 — Sonara Inbox
A watched inbox folder (continuous, interval, manual, stable-directory or completion-marker modes) that waits for complete files, identifies, de-duplicates, categorizes and organizes music into destination libraries by prioritized routing rules and conditional folder templates (copy, move, hardlink, reflink; copy-and-verify across filesystems), a quarantine with review, retry and restore, an organization preview and a durable operation journal with rollback.

## Phase 13 — Sonara Rewind
Rewind replaces Wrapped: weekly to lifetime and custom periods, story cards, an explained entertainment "listening personality", personalized quizzes with verified answers, difficulty and scoring (opt-in leaderboards), generated Rewind playlists, share cards, and a finalized historical archive.

## Phase 14 — Public Now Playing API, events, API keys and widgets
Now-playing and recently-played endpoints for yourself and (opt-in) public profiles, a versioned event WebSocket and server-sent events with snapshots, sequence numbers and missed-event recovery, scoped API keys, widget tokens and an embeddable widget builder (iframe, script, SVG, PNG, OBS, Markdown), privacy controls, and a developer portal.

## Phase 15 — Multi-provider integrations
A standard provider interface with declared capabilities and structured capability errors, a universal URL import with previews, a unified recording identity across provider identifiers, an integrations page with status and quotas, and providers added where documented APIs and terms allow.

## Phase 16 — Music videos
Music videos linked to recordings (official, lyric, live, visualizer, user-provided), embedded provider players and local video files with thumbnails, metadata, transcoding and quality selection, automatic matching with confidence and review, an audio/video switch that keeps the position with configurable offsets, a video player, and video acquisition rules under the existing authorization policy.

## After 1.0
OpenSubsonic API compatibility, ListenBrainz/Last.fm scrobbling, Discord Rich Presence, Home Assistant, Chromecast/AirPlay, native apps.
