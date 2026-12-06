# Sonara Architecture

> Your music. Your server. Your rules.

This document describes how Sonara is built: its service boundaries, data flow, key design decisions and the assumptions behind them. It is a living document — update it in the same change that alters the architecture.

Related documents:

- [docs/DATABASE.md](docs/DATABASE.md) — the full relational schema.
- [docs/API.md](docs/API.md) — the REST/streaming API contract.
- [ROADMAP.md](ROADMAP.md) — phased delivery plan and acceptance criteria.
- [docs/PROGRESS.md](docs/PROGRESS.md) — per-feature progress tracker.
- [docs/DEPENDENCIES.md](docs/DEPENDENCIES.md) — third-party dependencies and licenses.
- [CONTRIBUTING.md](CONTRIBUTING.md) — coding standards and workflow.
- [SECURITY.md](SECURITY.md) — threat model and security controls.

---

## 1. Goals and non-goals

**Goals**

- A self-hosted music platform whose defining feature is an organized, continuously updated, intelligent personal library.
- Locally stored audio is the source of truth. External services enrich and import; they never become a dependency for listening.
- One `docker compose up` deployment with no mandatory cloud services, subscriptions or paid APIs.
- Works on modest hardware (a 4-core NAS) and scales to libraries of hundreds of thousands of tracks through indexing, pagination and background processing — verified by benchmarks, not asserted.

**Non-goals**

- Downloading, decrypting or otherwise circumventing DRM or access controls of any service (Spotify, Apple Music, Tidal, YouTube Premium content, etc.).
- Scraping undocumented private APIs.
- Public internet streaming by default.
- Microservices for their own sake.

---

## 2. System overview

Sonara is a **modular monolith** with separate background processes. One Python codebase (`server/`) provides the API, the worker and the scheduler; one TypeScript codebase (`web/`) provides the user interface.

```
                       ┌──────────────────────────────────────────────┐
  Browser / PWA  ────▶ │ gateway (Caddy)          :8080  ← only port  │
  Reverse proxy        └───────┬──────────────────────────┬───────────┘
                               │ /api/*, /ws/*, /rest/*   │ everything else
                               ▼                          ▼
                     ┌───────────────────┐      ┌───────────────────┐
                     │ api (FastAPI)     │      │ web (Next.js)     │
                     │ REST, streaming,  │      │ UI only, no DB    │
                     │ SSE, WebSocket    │      │ access            │
                     └───┬──────────┬────┘      └───────────────────┘
                         │          │
            ┌────────────┘          └──────────────┐
            ▼                                       ▼
   ┌─────────────────┐   jobs (ids only)   ┌─────────────────┐
   │ PostgreSQL      │◀────────────────────│ Valkey / Redis  │
   │ source of truth │                     │ broker, pub/sub,│
   └─────────────────┘                     │ rate limits     │
            ▲      ▲                       └───────┬─────────┘
            │      │                               │
   ┌────────┴──┐ ┌─┴──────────────┐                │
   │ scheduler │ │ worker (Celery)│◀───────────────┘
   │ due tasks,│ │ scan, acquire, │
   │ reconciler│ │ enrich, analyze│
   └───────────┘ └────────────────┘
            │            │
            ▼            ▼
      /music (library roots, optionally read-only)
      /downloads (isolated staging)
      /data (config, artwork, cache, backups)
```

### 2.1 Containers

| Service     | Image                  | Process                         | Exposed |
|-------------|------------------------|---------------------------------|---------|
| `gateway`   | `sonara-gateway`       | Caddy reverse proxy             | **8080** (configurable) |
| `web`       | `sonara-web`           | Next.js standalone server       | internal 3000 |
| `api`       | `sonara-server`        | `sonara api` (uvicorn)          | internal 8000 |
| `worker`    | `sonara-server`        | `sonara worker` (Celery)        | none |
| `scheduler` | `sonara-server`        | `sonara scheduler`              | none |
| `postgres`  | `postgres:17-alpine`   | PostgreSQL                      | none |
| `redis`     | `valkey/valkey:8-alpine` | Valkey (Redis-compatible)     | none |

`api`, `worker` and `scheduler` share one image and one codebase, started with different commands. This keeps service code shared (a scan triggered from the API and a scheduled scan run identical code) while letting each process scale and fail independently.

**Why a gateway container?** The spec requires a single exposed port. Routing in Next.js rewrites cannot reliably proxy WebSocket upgrades (needed for Sonara Connect) and can buffer server-sent events. Caddy handles HTTP range requests, SSE, WebSockets and compression correctly, adds security headers centrally, and its image is ~40 MB. It does not terminate TLS by default; users put their existing reverse proxy (Nginx Proxy Manager, Traefik, SWAG, Caddy) in front, or enable Caddy TLS themselves.

### 2.2 Development topology

Without Docker, developers run the API (`uv run sonara api --reload`) on port 8000 and the web app (`pnpm dev`) on port 3000. In development only, Next.js rewrites `/api/*` to `SONARA_API_URL` so the browser still talks to a single origin and cookies behave as in production.

---

## 3. Backend architecture (`server/`)

### 3.1 Layers

```
sonara/
  api/v1/<context>.py      HTTP: routing, request/response schemas, auth dependencies
  services/<context>/      Business logic, transactions, authorization decisions
  models/<context>.py      SQLAlchemy ORM models (tables)
  schemas/<context>.py     Pydantic request/response models
  providers/<kind>/        Pluggable external integrations behind Protocols
  worker/                  Celery app and task entry points (thin wrappers over services)
  scheduler/               Due-task loop and job reconciler
  core/                    Config, security, crypto, safe paths, logging, errors
  db/                      Engine, session, base model, migrations helpers
```

Rules:

1. Routers never contain business logic; they validate input, resolve the current user, call a service and shape the response.
2. Services own transactions. A service function receives a `Session` and commits (or the caller's unit of work commits) — never both.
3. Authorization is enforced in the backend (dependencies + service checks). Hiding UI controls is a convenience, not a control.
4. Workers are thin: a task loads a job by id and calls a service.
5. External integrations are reached only through provider interfaces registered in a registry. Swapping yt-dlp for another acquisition tool, or MusicBrainz for another metadata source, does not touch services.

### 3.2 Synchronous SQLAlchemy

Sonara uses **synchronous SQLAlchemy 2.x with psycopg 3**. FastAPI runs `def` endpoints in a thread pool. Rationale:

- Celery workers are synchronous; a single sync data layer is shared verbatim by API, worker and scheduler.
- The workload (a household or small community) does not need async DB I/O; the thread pool comfortably serves dozens of concurrent requests.
- Long-lived streaming responses (audio, SSE) are async endpoints that do not hold DB sessions.

If benchmarks ever show thread-pool saturation, hot read paths can move to async without changing the schema.

### 3.3 Identifiers, time and pagination

- Primary keys are **UUIDv7**, generated in the application (time-ordered, index-friendly, safe to expose).
- All timestamps are `timestamptz` stored in UTC. The API emits ISO-8601 with `Z`.
- Collections use **cursor pagination** (`?cursor=…&limit=…`). Cursors are opaque base64url-encoded keyset positions (sort key + id). Offset pagination is not offered for large collections.

### 3.4 Configuration

Configuration has two layers:

1. **Environment** (`SONARA_*`, see [CONFIGURATION.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/CONFIGURATION.md)) — deployment facts: database URL, directories, allowed library bases, secret key, ports, concurrency ceilings. Read once at startup via `pydantic-settings`.
2. **System settings** (`system_settings` table) — operator preferences edited in the UI: audio formats, schedules, enrichment, organization templates. Each settings group has a Pydantic schema with defaults; unknown keys are rejected.

The **secret key** (`SONARA_SECRET_KEY`) derives keys for credential encryption and token signing. If unset, the first process to start generates a 256-bit key and writes it atomically to `/data/config/secret.key` (mode 0600); other processes read the same file. Losing it makes stored third-party credentials unreadable (they can be re-entered); sessions are invalidated.

### 3.5 Authentication and sessions

- Passwords: **Argon2id** (`argon2-cffi`, RFC 9106 low-memory profile), with transparent rehash when parameters change.
- Sessions: opaque 256-bit random tokens. Only the **SHA-256 hash** is stored in `sessions`. Browsers receive the token in an `HttpOnly`, `SameSite=Lax` cookie (`Secure` when served over HTTPS). API clients may send the same token as `Authorization: Bearer`.
- Session lifetime: sliding idle timeout (default 30 days) and absolute lifetime (default 90 days). `POST /auth/refresh` rotates the token.
- **CSRF**: every session has a CSRF secret. It is delivered in a readable `sonara_csrf` cookie and must be echoed in the `X-CSRF-Token` header on unsafe methods when authenticating by cookie. Bearer-token requests are exempt (no ambient credentials).
- **Rate limiting**: login and registration attempts are limited per IP and per username using Redis counters; lockouts are temporary and audited.
- Revocation: users can list and revoke their sessions; administrators can revoke any user's sessions; password changes revoke all other sessions.
- **Two-factor sign-in** (optional, per user): TOTP secrets are encrypted like provider credentials; a correct password then yields a short-lived, single-use challenge in Redis instead of a session, and `POST /auth/login/2fa` exchanges it plus a code (or a hashed single-use recovery code) for a normal session. Used codes can't be replayed.
- **Single sign-on** (optional): OpenID Connect authorization code flow with PKCE and a nonce, state bound to the browser by a cookie, ID tokens verified against the provider's JWKS. A successful callback creates an ordinary Sonara session, so everything downstream (CSRF, revocation, Connect) is unchanged. Identities are stored in `user_identities` by issuer and subject.

### 3.6 Authorization

Role-based with fine-grained permissions:

| Role              | Summary |
|-------------------|---------|
| `admin`           | Everything, including users, integrations, storage, acquisition policy, jobs and system settings. |
| `library_manager` | Library, metadata, categories and permitted acquisition tasks. |
| `user`            | Stream, personal playlists, favorites, history, own settings. |
| `restricted`      | Stream only approved content, subject to configured restrictions. |

Permissions are string codes (e.g. `library.scan`, `users.manage`, `acquisition.approve`). Roles map to permission sets (seeded by migrations, stored in `role_permissions`). Endpoints declare required permissions with a dependency: `Depends(require("library.scan"))`. Ownership rules (e.g. "only the owner or a collaborator may edit this playlist") live in services.

### 3.7 Background processing

**Transport vs. truth.** Celery (over Valkey) is only a transport. Every durable job — downloads, scans, analysis, sync runs — has a database row that is the source of truth. A Celery message carries just the job id.

- **Claiming**: a worker claims a job with a compare-and-set update (`UPDATE … SET state='downloading', worker_id=…, heartbeat_at=now() WHERE id=… AND state='queued'`). If zero rows change, someone else has it; the task exits.
- **Deduplication**: each job has a `job_key` (e.g. `acquire:youtube:<video id>`). A partial unique index on `job_key` where the state is non-terminal makes duplicate active jobs impossible.
- **Heartbeats**: long jobs update `heartbeat_at` periodically.
- **Reconciler** (in the scheduler, every minute): jobs in an active state with a stale heartbeat are returned to `queued` with an incremented attempt counter; queued jobs whose message may have been lost (e.g. Redis restarted) are re-enqueued. Celery runs with `acks_late` and `task_reject_on_worker_lost`.
- **Retries**: transient failures back off exponentially with jitter (`next_attempt_at`); permanent failures (unavailable media, invalid input) fail immediately with a typed reason, so "unavailable" is never confused with "processing failed".
- **Queues**: `interactive` (user-triggered, short), `default`, `acquisition` (concurrency = configured download concurrency), `analysis` (lowest priority, CPU-heavy, can be disabled), `flow` (Sonara Flow automation steps and event matching, kept apart so playback and everything else never wait for automations), `migrate` (Sonara Migration jobs, Phase 38: long imports run in bounded batches and hand themselves on to a new task every 15 minutes, so they never hold a worker for hours or delay other work).

**Scheduler.** Instead of Celery beat (static schedules), Sonara runs its own small scheduler process. It reads `scheduled_tasks` (task name, interval or cron expression, `next_run_at`, enabled), claims due rows with `SELECT … FOR UPDATE SKIP LOCKED`, enqueues them and advances `next_run_at`. Because all state lives in PostgreSQL, schedules survive restarts and missed runs are detected. Per-subscription sync schedules (Phase 5) use the same mechanism. Watched inbox folders have their own schedules too, and the scheduler process also runs the inbox watcher (a thread using watchfiles) that queues a pass as soon as files in a `continuous` folder stop changing; folders on network filesystems, where filesystem events don't arrive, fall back to the schedule's minute check.

**Health.** Worker and scheduler write heartbeats to Redis keys with a TTL. `/api/v1/system/status` reports database, Redis, worker and scheduler health.

### 3.8 Real-time updates

Services publish events (job progress, import updates, notifications, playback state) to Redis pub/sub channels scoped per user (`sonara:user:<id>`) and per admin topic. The API exposes:

- `GET /api/v1/events` — **Server-Sent Events** stream for job progress and notifications (simple, proxy-friendly, auto-reconnect).
- `/ws/connect` is an authenticated **WebSocket** for Sonara Connect remote playback control (Phase 8c).
  - Each API process holds its own sockets. Events go to local sockets directly and to other processes over the per-user channel `connect:<user id>`.
  - Presence, the active device and the last playback state are kept in Redis with expiry. The queue stays in the database.
  - A device may only join as one of its own user's devices and can only control that user's devices. Browsers must connect from Sonara's own origin.

### 3.9 Storage layout

| Path (container) | Purpose | Notes |
|------------------|---------|-------|
| `/data/music` (and any other allowed base) | Library roots | May be mounted read-only. Sonara never writes to a root marked read-only, and never changes ownership of music. |
| `/data/downloads` | Acquisition staging | Each job works in `/data/downloads/.sonara-tmp/<job id>/`; finished files are validated and moved atomically into a managed root. |
| `/data/inbox` | Sonara Inbox | Music dropped here to be identified and sorted into the library (Phase 12). |
| `/data/quarantine` | Files waiting for review | |
| `/data/config` | Secret key, generated config | |
| `/data/artwork` | Content-addressed artwork and thumbnails | `ab/cd/<sha256>.<ext>`, thumbnails `…@<size>.webp`. |
| `/data/cache` | Transcode cache and other disposable data | Safe to delete. `cache/storage` holds local copies of remote media and `cache/staging` temporary downloads of remote files (Phase 31). |
| `/data/backups` | Database and settings backups | |

Library roots must live under one of the **allowed library bases** (`SONARA_LIBRARY_BASES`, default `/data/music`). The UI's directory browser cannot leave these bases. All path handling goes through `core.paths`, which resolves real paths, rejects traversal and symlink escapes, and refuses writes to read-only roots.

### 3.10 Provider interfaces

```python
class AcquisitionProvider(Protocol):        # yt-dlp is one implementation
    id: str
    def supports(self, url: ParsedUrl) -> bool: ...
    def enumerate(self, source: SourceRef) -> Iterator[SourceEntry]: ...
    def resolve(self, entry: SourceEntry) -> ResolvedMedia: ...
    def acquire(self, media: ResolvedMedia, workdir: SafeDir, progress: ProgressSink) -> AcquiredFile: ...

class PlaylistImportProvider(Protocol):     # Spotify API, Spotify export, CSV, JSON, M3U, text
    def parse(self, payload: ImportPayload) -> ImportedPlaylist: ...

class MetadataProvider(Protocol):           # embedded tags, MusicBrainz, Last.fm, CAA
    def lookup(self, query: MetadataQuery) -> list[MetadataCandidate]: ...
```

Providers declare capabilities, rate limits and health checks. Providers are disabled unless configured; Sonara functions with none of them.

**Acquisition authorization.** Acquisition is allowed only from sources an administrator has explicitly marked as authorized (`acquisition_permissions`: provider + scope such as a channel, playlist or domain). The yt-dlp provider receives a fixed, internally constructed option set — never user-supplied arguments — runs in a subprocess with a timeout, resource limits and an isolated working directory, and never handles DRM-protected content. Spotify integration is **metadata only**.

### 3.11 Matching engine (Phase 4)

A reusable component used by playlist imports, subscriptions and duplicate detection.

1. **Hard identifiers**: ISRC, MusicBrainz recording id, provider ids → near-certain matches.
2. **Version classification**: titles and metadata are parsed into a canonical title plus version tags (`live`, `remix`, `cover`, `instrumental`, `karaoke`, `sped up`, `slowed`, `acoustic`, `remaster`, `clean`/`explicit`, `demo`). Mismatched version tags apply heavy penalties or veto the match.
3. **Fuzzy features**: normalized title similarity, primary/featured artist overlap, album similarity, duration delta (with tolerance bands).
4. **Fingerprint**: when both sides have audio, Chromaprint similarity confirms or vetoes.
5. A weighted, explainable score (0–100) with per-factor breakdown stored in `track_matches`. Thresholds (default auto ≥ 95, review 80–94, manual < 80) are configurable and calibrated against a labeled fixture set kept in the test suite.

### 3.12 Metadata precedence

Every enrichable field carries provenance. Each source's values are stored per track (`track_sources`: embedded tags, filename, providers) and the effective values are resolved by a configurable order: (1) user-locked values, (2) verified identifier-backed authoritative sources, (3) embedded tags, (4) external enrichment, (5) inferred values. Artists and the album identity each resolve from a single source so a release is never assembled from two. Locked fields are never overwritten by scans, enrichment or precedence changes; editing a field locks it and unlocking re-resolves it. Edits are grouped in change sets (`metadata_change_sets` + `metadata_history`) that can be undone, with conflicts reported for fields changed since. Renames and merges leave aliases (`artist_aliases`, `album_aliases`) so rescans keep files linked to the edited entities.

Moods, activities and languages are classified with a source and confidence per assignment (tags, MusicBrainz, local audio analysis, rules over genres/moods/features). Automatic assignments ≥ 0.5 count and 0.35–0.5 become review suggestions; people accept or dismiss single suggestions or lock the list. Local audio analysis decodes with FFmpeg (low priority, fixed arguments) and measures loudness (BS.1770), loudness range, peak, tempo, key and silence with numpy; energy/danceability are labelled estimates, and ML-only features are left empty rather than guessed.

Discovery (Phase 7) is computed on demand from the database: smart playlists compile their rule trees to SQL and materialize entries when marked dirty; recommendations build a per-listener taste profile from listening events, likes and ratings over an in-memory library index (cached per process) and cache each day's mixes in Redis. Track similarity is a weighted, explainable combination of genres, moods, artists, sound features and era; no external service is involved.

Genres are derived, not copied: normalized genre keys from every source are mapped through the taxonomy (names + `genre_aliases`) into `track_genres` with source and confidence, so renaming, merging or aliasing a genre re-classifies tracks without rescanning. Unknown genres from a file's own tags become review-flagged genres; unknown provider genres are not created.

### 3.13 Streaming

- `GET /api/v1/tracks/{id}/stream` serves the original file with HTTP range support when the client can play it and the user's quality preference allows; otherwise it transcodes on demand with FFmpeg to Opus/AAC/MP3 at the requested bitrate, caching results in `/data/cache/transcode` (trimmed to a configurable size, least recently used first). Quality comes from the request, then the device's override, then the user's preference. `stream-info` reports the decision for player badges.
- Tracks carry loudness data for normalization: ReplayGain tags when present, otherwise a gain derived from the analyzed integrated loudness (−18 LUFS target).
- Every stream request is authenticated and authorized. Browser `<audio>` elements authenticate via the session cookie (GET is CSRF-safe); external players use signed, short-lived stream URLs.
- Transcoded output is never labeled lossless.

### 3.14 Search

PostgreSQL full-text search (`tsvector` with `simple` + `unaccent` configuration) combined with `pg_trgm` trigram indexes for typo tolerance and partial matches. Structured filters (genre, decade, duration, format, play state) are parsed from query chips and from a small natural-language grammar ("electronic from the 2010s", "under 4 minutes", "unplayed", "flac"). A separate search engine is added only if benchmarks show the need.

### 3.15 Lyrics (Phase 8)

Lyrics are **downloaded once and stored locally** so they work offline.

- **Sources, in precedence order:** user-edited (locked) → embedded tags (`USLT`/`SYLT`, Vorbis `LYRICS`) → sidecar `.lrc` next to the audio → **LRCLIB** (`lrclib.net`, free, open, no API key).
- **LRCLIB matching:** first the exact-signature lookup (`/api/get` with title, primary artist, album, duration; LRCLIB itself enforces ±2 s), then `/api/search` candidates scored by the matching engine (§3.11), including version tags, so live, remix or sped-up tracks never get studio lyrics. Instrumental results are recorded as "no lyrics" rather than retried.
- **Storage:** a `track_lyrics` table (`synced_lrc`, `plain_text`, `source`, `provider_id`, `fetched_at`, `next_retry_at`, `offset_ms`, `locked`) is the offline store and is part of database backups. Sonara never writes into read-only library roots. Writing a sidecar `.lrc` beside the audio is an opt-in for managed roots only, and never overwrites a file.
- **Fetching:** prefetched in the background (a scheduled runner, one request at a time) for tracks without synced lyrics, and on demand when lyrics are opened. "Not found" is retried after 30 days and errors after a day. Requests carry a descriptive `User-Agent`, are spaced out across workers and honor `Retry-After`.
- **Control:** a single operator toggle (enabled by default because it is free and keyless), per-track refresh/remove, and manual editing with timing offsets.

### 3.16 Sonara Flow (Phase 29)

Visual automation runs inside the existing worker architecture, not a separate service (`services/flow/`, developer guide in its `__init__.py`).

- **Workflows** are versioned graphs (draft + immutable published versions); an execution always runs the version it started on. Publishing rebuilds a **trigger index** (`flow_triggers`): event types, schedules (`next_run_at`), webhook token hashes, manual entities.
- **Events**: `hooks.emit` writes a `flow_events` row in the emitting transaction only when an enabled workflow listens (a cached set of event types otherwise, so emitting stays cheap), and `flow.match` matches it after commit. Ownership mirrors event webhooks; events caused by a workflow carry its origin (a context variable set while a step runs) so chains are bounded by depth and ancestry, and ignored unless a workflow opts into chaining.
- **Engine**: every node run is a `flow_steps` row; `flow.step` claims one with compare-and-set and a lease, runs the node and records its result in one transaction, then creates the successors whose inputs have all settled (skips propagate). Waits, approvals and sub-workflows park their step with no worker held; `flow.tick` (a system schedule, every minute) wakes due steps, fires schedules (`FOR UPDATE SKIP LOCKED`, missed periods run once), takes up steps whose lease expired and re-sends lost tasks. Limits (actions, minutes, loop items, depth, runs per hour, concurrency) and auto-suspension protect the server.
- **Expressions** use a small parser of Sonara's own (no `eval`); runs act as the workflow's owner, whose permissions every node checks when it runs.


### 3.17 Sonara Storage (Phase 31)

Media can live on more than the server's disks (`services/storage/`, developer guide in its `__init__.py`).

- **Providers and locations**: a provider is an account or endpoint with its credentials (`local`, any S3-compatible service through one boto3 adapter with per-flavor quirks, or a module's adapter); a location is a bucket and prefix or a folder inside it. Every library root has a location; local roots keep using their folder exactly as before, so a server without remote storage behaves as it always did.
- **One interface**: adapters implement `StorageAdapter` (list, head, ranged reads, uploads with multipart, copy, delete, temporary links, restore, usage, a connection test) and declare their capabilities; code checks a capability before using it. `registry.adapter_for` wraps every adapter in an instrumentation layer: a circuit breaker per location in Redis (fails fast while a provider is down, so it never slows anything else), request and byte counters, and rate and concurrency limits for background work.
- **Identity never moves**: a track and its audio file keep their ids wherever the bytes go. An audio file's primary copy is its root's location plus its relative path; extra copies (`media_asset_locations`) and the local cache (`cache_entries`) never become songs. The audio access layer (`storage/media.py`) gives code a local path (staged download), a seekable reader (ranged reads, so tags of a remote file cost a few requests) or the best copy to stream.
- **Security**: credentials are encrypted (or read from environment variables and secret files when used), never returned, logged or audited; endpoints are validated against private and reserved networks when saved and whenever a client is made (clients live at most five minutes); buckets are never made public; a private CA is trusted instead of turning TLS checks off.
- **Remote playback**: the stream endpoint tries a file's copies in order (preferred copy, local cache, primary, other copies) and skips any whose location is down, so cached and replicated songs play during an outage. Remote copies stream **proxied** (the request's `Range` passed to the provider; a reader thread with no database session fills a bounded queue the async response drains) or **direct** (a `307` to a short-lived temporary link, signed only after the permission checks). Direct links need the bucket's origin in the page CSP (`SONARA_CSP_MEDIA_ORIGINS` on the gateway: the web server never calls the API, so the policy can't be built per request) and, for Web Audio, the bucket's CORS; the player falls back to `proxy=1` when either is missing. FFmpeg only reads local files: remote files are transcoded from the cache or a staged download. Bucket notifications (`/storage/locations/{id}/events`, a secret token in the address) queue single-object scans.
- **Background transfers** (Phase 34, `storage/background.py`): work that moves data to or from remote storage in the background (replication, migration, scans, tag reads, fingerprinting, analysis, backups, cache warming) runs inside `background.transfer(kind)`. While the manager is on, adapters built for such work take their bytes from a per-kind token bucket in Redis shared by all workers, jobs of a kind are capped when a worker claims one, and a kind waits outside its transfer window, while remote streams are active or while paused; jobs pause after the file in progress and the `storage.jobs` tick resumes them. Off by default, and a no-op for a server without remote storage. Replication covers music videos and stored streaming variants too, and files found by scans follow on-import rules.

---

## 4. Frontend architecture (`web/`)

- **Next.js (App Router) + TypeScript + React**, Tailwind CSS, shadcn/ui-style accessible components (Radix primitives), lucide icons.
- **TanStack Query** for all server state; **Zustand** for playback/queue/UI state.
- The app is a client-rendered shell: the root layout mounts the providers and a single persistent `<audio>` engine, so playback never stops during navigation. Pages fetch data client-side through a typed API client.
- The web container never talks to the database and holds no secrets.
- Auth state comes from `GET /api/v1/auth/me`; the setup state from `GET /api/v1/setup/status`. A gate component routes to `/setup`, `/login` or the app accordingly.
- **Design**: dark by default with optional light mode and system mode; customizable accent color; artwork-derived palettes for now-playing surfaces; restrained motion honoring `prefers-reduced-motion`; skeleton loading states; keyboard navigation and visible focus everywhere; WCAG 2.2 AA contrast.
- **Layout**: left sidebar (navigation + playlists), main content, optional right panel (now playing / queue / lyrics / info), persistent bottom player. On narrow screens: bottom tab bar, compact mini-player and an expandable full-screen player.
- Features not yet implemented are **shown as unavailable** (labeled, non-interactive, with the phase that delivers them) — never as working-looking placeholders.
- **PWA** (Phase 10 hardening; manifest early): installable, Media Session integration, optional offline caching of eligible tracks.

---

## 5. Cross-cutting concerns

### 5.1 Error model

All API errors return:

```json
{ "error": { "code": "validation_error", "message": "Human-readable summary", "details": {...}, "request_id": "..." } }
```

Codes are stable strings documented in [docs/API.md](docs/API.md). Every response carries an `X-Request-ID` header that also appears in logs.

### 5.2 Logging and observability

Structured JSON logs (or human-readable in development) via the standard `logging` module with a JSON formatter. Secrets, tokens, cookies and credential fields are redacted by a logging filter. Job events are also persisted to `job_events` for the UI.

### 5.3 Security

See [SECURITY.md](SECURITY.md). Highlights: Argon2id, hashed session tokens, CSRF tokens, login rate limits, strict CSP from the gateway, parameterized queries only (SQLAlchemy), server-side authorization, SSRF defenses for every outbound URL (scheme allow-list, provider-specific URL validation, DNS resolution checks against private/loopback/link-local ranges, redirect re-validation), no shell execution, safe subprocess argument lists, isolated temp dirs, encrypted third-party credentials (Fernet/AES with a key derived from the secret key via HKDF), audit logs for administrative actions.

### 5.4 Backups

Logical PostgreSQL dumps plus settings export to `/data/backups`, scheduled and on demand; restore is documented and tested (Phase 10). Audio files are the user's responsibility to back up; Sonara never deletes audio by default.

---

## 6. Key decisions (ADR log)

| # | Decision | Status | Rationale |
|---|----------|--------|-----------|
| 1 | Modular monolith + workers | Accepted | Spec preference; simplest operationally. |
| 2 | Sync SQLAlchemy + psycopg 3 | Accepted | Shared code between API and Celery workers (§3.2). |
| 3 | Caddy gateway as the single exposed port | Accepted | WebSockets/SSE/range requests through one port (§2.1). |
| 4 | DB as job source of truth; Celery as transport | Accepted | Restart-safe, no duplicate jobs (§3.7). |
| 5 | Custom DB-backed scheduler instead of Celery beat | Accepted | Dynamic, per-entity schedules that survive restarts. |
| 6 | Valkey instead of Redis | Accepted | BSD-licensed, protocol-compatible; any Redis ≥ 6.2 works. |
| 7 | UUIDv7 primary keys | Accepted | Sortable, index-friendly, opaque. |
| 8 | Opaque hashed session tokens over JWT | Accepted | Instant revocation; no token-in-localStorage. |
| 9 | AGPL-3.0-or-later license | Accepted | Compatible with GPL dependencies (Mutagen); keeps network-hosted forks open. |
| 10 | PostgreSQL FTS + pg_trgm for search | Accepted | No extra service until benchmarks justify one. |

---

## 7. Assumptions

1. Typical deployment: a single host (NAS, home server, VPS) serving one household or a small group (≤ 50 users).
2. Users have legal rights to the audio they place in their library or acquire from sources they authorize; Sonara provides controls (authorized-source policy, approval mode) but cannot judge rights.
3. The Spotify Web API's availability to self-hosted apps is limited and changes over time (e.g. restrictions on new apps). Spotify **export files**, CSV/JSON and M3U imports are first-class alternatives so migration never depends on API access.
4. yt-dlp changes frequently; it is installed as an updatable dependency and isolated behind the provider interface. Its availability for a given site is not guaranteed.
5. Lyrics: no lyrics database is bundled. Lyrics come from embedded tags, local `.lrc` files, user edits and the optional **LRCLIB** provider (§3.15), which fetches per-track lyrics on demand and caches them locally for offline use. The operator can disable it; responsibility for lyrics usage rights stays with the operator.
6. Browsers differ in codec support (e.g. FLAC/ALAC/Opus in Safari). The stream endpoint negotiates and transcodes as needed; limitations are documented.
7. Background playback and lock-screen controls on iOS depend on Safari/PWA behavior Sonara cannot fully control.
8. The default deployment is CPU-only; GPU acceleration for analysis models is opt-in.
9. Sonara sits behind the user's own TLS-terminating reverse proxy when exposed beyond the LAN.
