# Development Progress Tracker

Legend: ✅ done (tested) · 🚧 in progress · ⬜ not started · ⏸️ deferred

_Last updated: 2026-11-30_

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
| Web | Next.js app: setup wizard, login/register, shell, settings, admin | ✅ | 93 unit tests; e2e green against the real stack |
| Web | Persistent player store (queue logic, Media Session) | ✅ | Wired to real tracks with the Phase 2 UI |
| Deploy | Server, web, gateway Dockerfiles; docker-compose.yml; .env.example | 🚧 | Caddyfile validated locally; images build in CI |
| CI/CD | Lint/type/test workflows; multi-arch GHCR publishing | 🚧 | |
| Tests | Backend unit + integration (497 tests through Phase 22) | ✅ | Spotify and MusicBrainz against mock web services; audio analysis against synthesized signals |
| Tests | Playwright e2e (setup, auth, admin, library, playlists, imports, downloads, subscriptions, integrations, metadata, review, smart playlists, discovery, lyrics, Connect, sharing, statistics, security, administration, layout, mobile — 43 tests) | ✅ | Passed locally against API + worker + scheduler behind the real Caddy config; CI blocked by GitHub billing lock |
| Docs | README, INSTALLATION, CONFIGURATION, TROUBLESHOOTING, API, SECURITY, CONTRIBUTING, AGENTS, CHANGELOG | ✅ | Kept current with each change |

## Phase 2 — Core music library
| Item | Status | Notes |
|------|--------|-------|
| Schema: artists, albums, tracks, track_artists, audio_files, artwork, library_scans | ✅ | Migration 0002; pg_trgm |
| Scanner: full / incremental / scheduled / manual, multiple roots, exclusions | ✅ | Unchanged files skipped by size+mtime |
| Missing / reappearing / unreadable file handling; unmounted-root safety | ✅ | Never marks a whole root missing |
| Durable scan jobs, one active scan per scope, cancel, reconciler | ✅ | |
| Tag extraction (ID3, Vorbis, MP4, WAV/AIFF ID3) via Mutagen; FFprobe fallback | ✅ | Multi-value artists, featured artists from titles |
| Artwork: embedded + folder images, dedupe, WebP thumbnails, palettes | ✅ | Decompression-bomb guard |
| Browse API: tracks, albums, artists (cursor pagination) | ✅ | |
| Search: prefix FTS + trigram typo tolerance, accent-insensitive | ✅ | Structured filters later (need genres/plays) |
| Range streaming of original files with auth | ✅ | Transcoding added in Phase 8a |
| Library browsing UI (albums, artists, library, search) + player wiring | ✅ | Artwork-tinted album pages, quality badges, scan controls |

## Phase 3 — Playlists
| Item | Status | Notes |
|------|--------|-------|
| Schema: playlists, entries (fractional keys, `COLLATE "C"`), folders, favorites, ratings, queue, listening events, per-user track stats | ✅ | Migration 0003 |
| Playlist CRUD, visibility (private / shared / all users), optimistic concurrency | ✅ | Selected-user sharing delivered in Phase 9a |
| Add tracks/albums/artists/playlists, insert at position, duplicates policy, multi-remove, drag-reorder | ✅ | |
| Entry sorting, in-playlist search, pagination, unavailable-track snapshots | ✅ | |
| Duplicate playlist; export M3U8 / JSON / CSV | ✅ | |
| Folders (nested ≤ 4), delete keeps playlists | ✅ | |
| Liked Songs and favorites for albums/artists/playlists; `liked` flag on tracks | ✅ | |
| Remembered queue (replace / patch, versioned) | ✅ | |
| Listening events with play-counting rules; history; clear history | ✅ | |
| Custom cover upload, merge | ✅ | Backend delivered alongside Phase 9 |
| Playlist / Liked / Recently played UI, drag-and-drop, queue sync, listening reports | ✅ | Virtualized 10k-entry lists, keyboard reorder |

## Phase 4 — Import & acquisition engine
| Item | Status | Notes |
|------|--------|-------|
| Import parsers: Spotify export (playlists, liked), CSV (Exportify/generic), JSON, M3U/M3U8, text | ✅ | Metadata only |
| Matching engine with version awareness, explainable factors, configurable thresholds | ✅ | 28-case calibration set |
| Import batches: background matching, review (accept/select/reject/skip/approve all), apply as ordered playlist, retry, cancel, reconciler | ✅ | |
| Find on YouTube for imported tracks (version-aware scoring, optional auto-download) | ✅ | Works with Spotify exports and CSVs |
| Spotify connection (PKCE), import by link, monitored Spotify playlists with YouTube matching | ✅ | 2026 API rules: own/collaborative playlists, Premium app owner. Settings → Integrations UI, import by link, Spotify subscriptions, choose a YouTube match |
| YouTube playlist enumeration (yt-dlp provider) | ✅ | Strict URL allow-list, canonical URLs |
| Authorized-source policy, durable download jobs, download manager API | ✅ | Retries, reconciler, disk/concurrency guards, approval, pause |
| Chromaprint fingerprints, duplicate detection | ✅ | Delivered in Phase 6d |
| Import / review / downloads / acquisition settings UI | ✅ | Factor explanations, live progress, authorized sources |

## Phase 5 — Automatic synchronization
| Item | Status | Notes |
|------|--------|-------|
| Subscriptions for YouTube playlists/channels with sync, snapshot and metadata-only modes | ✅ | |
| Schedules: hourly → weekly, manual, custom cron; durable via `scheduled_tasks` | ✅ | croniter |
| Change detection: added, removed, reordered, re-added; unavailable and filtered items | ✅ | |
| Source-managed playlist mirroring source order; removal policy keep/unlink | ✅ | Audio never deleted |
| Acquisition modes none / manual approval / automatic; never re-downloads; probable duplicates skipped | ✅ | |
| Sync history, failure recording, reconciler | ✅ | |
| Subscriptions UI (list, subscribe with schedule and acquisition mode, detail with entries and history, edit, sync now, unsubscribe) | ✅ | |

## Phase 6 — Automatic categorization
| Item | Status | Notes |
|------|--------|-------|
| 6a: Schema (genres + seed, aliases, track genres, per-source metadata, locks, change history, artist/album aliases) | ✅ | Migration 0009 |
| 6a: Precedence resolution with provenance; configurable order; locked fields never overwritten | ✅ | `metadata` settings group; background re-resolve |
| 6a: Genre normalization, aliases, ignore list, review-flagged genres from tags, taxonomy admin (create/rename/re-parent/merge/delete) | ✅ | |
| 6a: Editor API: single and bulk track edits, album/artist edits, locks, history, undo with conflicts | ✅ | |
| 6a: Artist/album merges and renames that survive rescans; artwork replacement | ✅ | Merges are not undoable |
| 6a: Genre/era/uncategorized browsing filters; eras endpoint | ✅ | |
| 6a: Web UI (editor, bulk edit, genre management, genre/era browsing, change history) | ✅ | |
| 6b: MusicBrainz + Cover Art Archive enrichment (identifier-verified and search matches, artwork, refresh schedule) | ✅ | Tested against a mock web service and live on the dev stack |
| 6c: Moods, activities, languages with confidence/provenance; optional local audio analysis; classification review dashboard | ✅ | Backend. FFmpeg decoding is verified in CI/Docker (not on the Windows dev machine). ML features, embeddings and GPU are not in this build. |
| 6b: Last.fm tags (optional, operator's API key) for genre gaps and mood suggestions | ✅ | Tested against a mock API |
| 6b–6d: Web UI (MusicBrainz tab, moods/activities/languages, audio analysis, review dashboard, duplicates, analysis settings) | ✅ | |
| 6d: Chromaprint fingerprints and duplicate detection (keep both / keep best / merge / ignore) | ✅ | `fpcalc` verified in CI/Docker, not on the Windows dev machine |

## Phase 7 — Advanced discovery
| Item | Status | Notes |
|------|--------|-------|
| 7a: Smart playlists: rule engine (29 fields, nested all/any groups), preview, ordering incl. stable random, limits, materialized entries | ✅ | Migration 0013 |
| 7a: Refresh on imports, metadata/genre/mood/tag changes, analysis/enrichment, owner's listening/likes/ratings; scheduled refresh | ✅ | |
| 7a: Custom tags; track ratings | ✅ | |
| 7a: Web UI (rule builder, templates, tags, ratings) | ✅ | |
| 7b: Recommendations (daily mixes, discover, on repeat, repeat rewind, new in library, time of day, mood mixes), artist/track radio, related artists, hiding, diversity, cold start | ✅ | Migration 0014 |
| 7c: Phrase search ("electronic from the 2010s", "unplayed rock"), playlists/genres/moods/tags in results, suggestions, recent searches | ✅ | |
| 7b–7c: Web UI (home shelves, Discover, mix pages, radio, Fans also like, Don't recommend, recommendation settings, search chips, suggestions, recent searches) | ✅ | |

## Phase 8 — Advanced playback
| Item | Status | Notes |
|------|--------|-------|
| 8a: On-demand transcoding (Opus/AAC/MP3) with cache and size limit; quality from request, device or user; `stream-info`; loudness data for normalization | ✅ | Backend. FFmpeg transcodes are verified in CI/Docker; tests mock FFmpeg locally |
| 8b: Lyrics from tags, sidecar `.lrc` and LRCLIB (background and on-demand, stored for offline use), edits, instrumental, reset, timing offset | ✅ | Backend; migration 0015 |
| 8c: Devices and Sonara Connect over authenticated WebSockets (presence, state, remote control), playback transfer, per-device quality | ✅ | Backend. Cross-process delivery uses Redis pub/sub |
| 8: Web player: gapless, crossfade, normalization, equalizer, speed, sleep timer, autoplay, quality badge and settings, lyrics panel and settings, Connect device picker, remote control, device settings | ✅ | |

## Phase 9 — Multi-user & statistics
| Item | Status | Notes |
|------|--------|-------|
| 9a: Playlist sharing with selected users, collaborators (add / remove own / remove any / reorder), conflict-safe entry edits, contributor info, activity history | ✅ | Backend; migration 0016 |
| 9a: Notification center (categories, merging, read/unread, muting, live delivery over Connect, retention) | ✅ | Backend |
| 9b: Listening statistics (overview, top lists, skips, trends, hours, streaks, discoveries, diversity), Sonara Wrapped (years and months), data export, deleting recent history | ✅ | Backend |
| 9c: Webhooks (Discord and generic, signed, retried, SSRF-checked) and notifications from imports, syncs, downloads, scans, failing tasks and sign-ins | ✅ | Backend; migration 0017 |
| 9d: Optional TOTP two-factor sign-in (recovery codes, admin reset) and OpenID Connect single sign-on (auto-registration, e-mail linking, groups, account linking) | ✅ | Backend; migration 0018 |
| 9e: Administration overview, configuration export, content restrictions per user (explicit tracks, library folders) | ✅ | Backend; migration 0019 |
| 9: Web UI (share dialog, collaboration and activity, notification bell and settings, webhooks, statistics and Wrapped with share cards, privacy, two-factor and single sign-on, admin overview, content restrictions, playlist covers, merging and genre filter) | ✅ | |

## Phase 10 — Release preparation
| Item | Status | Notes |
|------|--------|-------|
| 10a: Backups (scheduled, manual, CLI) and tested restores; maintenance mode; low-disk notifications; optional update check | ✅ | Backend; migration 0020; Sonara-Docs BACKUPS.md |
| 10b: Performance benchmarks (10k / 100k / 300k tracks) and fixes | ✅ | docs/BENCHMARKS.md; migration 0021 |
| 10c: Security review (independent) and fixes | ✅ | No critical/high findings; 2 medium and 7 low fixed, 2 documented (SECURITY.md) |
| 10d: Web: accessibility (WCAG 2.2 AA), PWA (manifest, service worker, offline tracks), backups and maintenance UI | ✅ | axe checks (no serious/critical findings) with known gaps in web/docs/ACCESSIBILITY.md; offline limits in web/docs/OFFLINE.md |
| 10e: Deployment guides (Portainer, Unraid, Synology, TrueNAS, Raspberry Pi), ARM64 CI smoke test, CI e2e library, documentation pass | ✅ | Guides and CI jobs done; no single-container Unraid template (multi-container app, documented); images publish when CI runs |
| 10f: Version 1.0.0 (server, web, changelog) | ✅ | Released from main with Phases 1–26 and demo mode (tag `v1.0.0`, 2026-11-28); 1.0.1 fixes the Compose deployment with a blank `SONARA_SECRET_KEY`; 1.0.2: workers open their own database connections, service failures answer 424 (not 502, hidden by Cloudflare), a clear PUID/PGID message for library folders; 1.0.3: the Internet Archive license rule is a setting (the demo playlist is exempt), YouTube's bot check reported plainly, archive /download/ links; 1.0.4: WAV and AIFF downloads tagged as ID3 frames (they failed with TypeError); 1.0.5: one download per source, Clear all, server-side download tabs, next download starts at once, playlists hide unavailable tracks; 1.0.6: download multi-select and bulk actions, finished Ogg/Opus transcodes no longer replay; 1.1.0 (from main, 2026-11-29): Phase 27 (§40–47 completed, module activation needs a shared secret) and Phase 28 (word-by-word lyrics, the sync editor, sharing with LRCLIB, retimed lyrics for speed edits), YouTube download sources, the full lyrics view, resume, Spotify playlist folders, YouTube source search fixed, duplicates backup folder, Spotify and TIDAL settings from their Music services row; 1.2.0 (from main, 2026-11-29): Phase 29 (Sonara Flow: workflows, triggers, conditions, actions, the editor and rule builder, run history, approvals, export and import, workflow templates, module nodes), a default schedule for subscriptions and Sync all now, Your Library dividers and where what's playing came from, the queue's menu, resolving several duplicate groups at once, administrators download from any source, registry entries for newer versions counted instead of listed as unreadable |

## Phases 11–16 (extended specification, 1.x)
| Phase | Theme | Status |
|-------|-------|--------|
| 11 | Audio recognition and duplicate tiers (§39) | ✅ Backend (migration 0022) and web; paid providers and microphone recognition added in Phase 23 |
| 12 | Sonara Inbox (§41) | ✅ Backend (migration 0023) and web |
| 13 | Sonara Rewind (§40) | ✅ Backend (migration 0024) and web; Wrapped links redirect |
| 14 | Public Now Playing API, events, API keys and widgets (§36) | ✅ Backend (migrations 0025, 0028; Sonara-Docs DEVELOPERS.md) and web |
| 15 | Multi-provider integrations (§38) | ✅ Backend (migration 0026) and web; services without public APIs listed as unavailable; Jamendo, the Internet Archive and feeds added in Phase 23 |
| 16 | Music videos (§37) | ✅ Backend (migration 0027) and web; captions, Vimeo/Dailymotion and hardware transcoding added in Phase 23 |

## Phases 17–22 (extended specification Part 2, §42–48)
| Phase | Theme | Status |
|-------|-------|--------|
| 17 | Workspace and sidebar redesign (§45) | ✅ Backend (migration 0029): library sidebar order, folders, pins, shortcuts, filters and sorts; a live layout with presets and saved layouts; panel preferences; `workspace.updated` events. Web: top bar, Your Library sidebar (drag-and-drop and keyboard reordering, context menus, resizable modes and views), right panel, layout settings, management center, administration, phone navigation with bottom sheets |
| 18 | Recording relationships, covers and versions (§48.1–48.13) | ✅ Backend (migration 0030): compositions; 32 built-in plus custom version types; detection from titles, tags, MusicBrainz, tempo and pitch; credits; relationships with review and cycle prevention; duplicates never merge versions; preferences in search, imports, mixes, radio and smart playlists; composition statistics; Rewind cards; template variables. Web: song pages, version and credit panels, browsing by version type, the review queue, version preferences, Rewind cards, the smart-playlist rule and version-aware shuffle |
| 19 | Module system and event webhooks (§43, §46) | ✅ Backend (migration 0031; Sonara-Docs MODULES.md): manifest validation and compatibility; permission review; service accounts with scoped keys; signed calls; configuration; health and logs; asynchronous hooks with retries; declarative UI extensions; module music services and recognition providers; custom metadata fields; failure isolation; event webhooks. Web: module administration (add, review, permissions, settings, health, update, connection, log, deliveries, remove), one block renderer, extensions in the sidebar, Home, management, menus, imports, Discover, custom fields, Rewind, the right panel and themes; activity sharing; event webhooks |
| 20 | Compilation importer and virtual tracks (§44) | ✅ Backend (migration 0032): track and link sources; chapters from embedded and video chapters, CUE, JSON, descriptions, pasted tracklists, album lengths and silence detection (uncertain); chapter editing; virtual tracks with segment streaming; FFmpeg splitting with duplicate checks, recognition and enrichment; playlists and reports; original kept, archived or removed (downloads only). Web: imports list, chapter editor with a draggable and keyboard-operable timeline, tracklist pasting, boundary detection, processing dialog and report, virtual-track playback with gapless and crossfade, settings |
| 21 | External discovery, wishlist, original recordings (§42, §48.14) | ✅ Backend (migration 0033): hybrid Discover from Deezer, Last.fm and modules; external recordings merged across providers; library matching; sections with real reasons and sources; local feedback; a wishlist that resolves itself and acquires through authorized sources; followed artists; administrator acquisition rules; original-recording discovery with per-type modes; reverse discovery; `original_missing` smart rule. Web: hybrid Discover with reasons and sources, wishlist, following, the original-recording card, other versions on services, discovery settings and acquisition rules |
| 22 | SDKs, mock server, community module registry (§43) | ✅ Backend (Sonara-Docs SDK.md): Python and TypeScript SDKs in Open-Sonara/Sonara-SDK (API client, events, module toolkit, UI blocks, manifests, logging, harness, mock server; tested against the protocol contract `docs/module-protocol-v1.json`); `sonara-registry` signing tools; example module in Open-Sonara/Sonara-Modules with tests and Dockerfile; official and community module directories (each signed with its own key) with checksums, explicit installs and update flags. Web: module directories in Administration → Modules (per-directory status, Official/Community badges, release details, install confirmation) |

## Phase 23 — Completing §36–39
An audit of §36–39 against the code found parts that weren't built. This phase builds those that can be.

| Item | Status | Notes |
|------|--------|-------|
| 23a: AudD and ACRCloud recognition (a 15-second clip after the free providers, daily limit `paid_daily_limit`), microphone recognition (`/recognition/listen`, nothing stored) | ✅ | Backend (tests with mocked services) and web (Identify a song in the top bar, paid-service state and settings). Gateway allows `microphone=(self)` |
| 23b: Jamendo, Internet Archive and RSS/Atom/podcast feed providers: import, previews, feed subscriptions, authorized downloads (Jamendo only where allowed, the archive only with an open license, feed enclosures) | ✅ | Backend done (migration 0034: `track` grants, import source types); `defusedxml` parses feeds; outbound fetches follow and check redirects; web: services, per-service authorized sources, own-source finding, feed subscriptions |
| 23c: Video captions (sidecar, embedded, uploads), Vimeo and Dailymotion videos, hardware transcoding (NVENC, Quick Sync, VA-API, VideoToolbox) with software fallback, MusicBrainz-linked videos and the album in matching | ✅ | Backend done (migration 0034: `video_captions`); fixes Phase 16 video thumbnails, which the artwork `source` constraint rejected; web: Vimeo/Dailymotion player, captions menu and uploads, hardware settings |
| 23d: Python example in the developer portal | ✅ | httpx and websockets |
| Not possible | — | ShazamKit (only inside Apple and Android apps); TIDAL, Qobuz, SoundCloud, Bandcamp (no usable public API) |

## Phase 24 — More services and recognition
| Item | Status | Notes |
|------|--------|-------|
| 24a: `recognition:audio` module permission (clips for library tracks and microphone recordings; modules asked before paid services) | ✅ | Web: permission review, module names and "Open on Shazam" links; Protocol contract regenerated; SDKs: Python `Request.audio()`, TypeScript `audioClip()` |
| 24b: Official Shazam recognition module (ShazamIO) in Sonara-Modules | ✅ | Works against Shazam (0.3–0.7 s per clip); re-released Creative Commons music can come back under the wrong name, so answers wait for review |
| 24c: TIDAL provider (developer platform: catalog, public playlists; metadata only) | ✅ | Migration 0035 (import source types); TIDAL accounts (PKCE) for personal and private playlists |
| 24d: SoundCloud provider (app credentials: search, import, downloads where allowed; oEmbed for single tracks without them) | ✅ | |
| 24e: Simple sidebar style (`left.style: simple`, Simple Sidebar preset) | ✅ | Backend and web (Settings → Sidebar and layout) |

## Phase 25 — One registry
| Item | Status | Notes |
|------|--------|-------|
| 25a: The Sonara registry (registry_version 2): modules, themes and templates in one index; official = signed with the official key over the entry's canonical JSON; official releases must be signed | ✅ | `SONARA_REGISTRY_URL`, `SONARA_REGISTRY_PUBLIC_KEY`, `SONARA_OFFICIAL_PUBLIC_KEY`; the older two directories still read |
| 25b: Themes as data: palettes, radius, font, checked images; WCAG contrast checks; install from the registry or by upload; `theme_id` preference | ✅ | Migration 0036 (`themes`, `user_preferences.theme_id`, artwork source `theme`) |
| 25c: Templates (layout, smart playlist, widget, folder naming, Inbox rules), previewed and applied with Sonara's own validation and permissions | ✅ | |
| 25d: Repositories: Sonara-Registry (v2 index, build and check tools, official templates), Sonara-Themes (Midnight, Paper, Ultraviolet), Sonara-NAS (per-platform files), official module entries exported from Sonara-Modules | ✅ | Everything signed with the official key |
| 25d2: The Nocturne theme and layout (from the maintainer's mock-up), waveform bars in audio analysis (`GET /tracks/{id}/waveform`, migration 0037) | ✅ | Analyzer version 2: existing analyses are redone in the background |
| 25e: Web: themes in appearance settings and administration, the registry's themes and templates | ✅ | Theme picker (pre-paint cache, accent contrast check with a readable shade), admin Themes, Templates browser, theme background images, the waveform progress bar; 476 unit tests, e2e `themes.spec` |

## Phase 26 — Customize everything
| Item | Status | Notes |
|------|--------|-------|
| 26a: Theme components (every part's variant), optional tokens (sidebar, player, panel, glow, waveform) with contrast checks, backgrounds per area with fit and opacity, `requires`/`suggests`, `docs/theme-schema-v1.json` | ✅ | Migration 0038 (`themes.backgrounds`, `components`, `requires`, `suggests`) |
| 26b: Module slots (18 places, with context and permission rules), seek bar markers, new blocks (chips, properties, progress, callout, albums, artists, input, columns), components in pages/cards/panels/slots, a module page as Home | ✅ | |
| 26c: Custom components (`ui:custom_code`): files listed with checksums, downloaded once and served by Sonara in a sandbox (opaque origin, no network); daily-rotating addresses; capabilities with the listening rule; static modules | ✅ | Migration 0038 (`module_assets`, `modules.assets_version`/`assets_error`, runtime `static`, nullable entrypoint) |
| 26d: Themes that require modules: statuses, registry preview, installing requirements with the theme | ✅ | |
| 26e: Official content: Nocturne 1.1.0 with components; the Spectrum module (a neon seek bar and a visualizer, static); SDK bridge helper | ✅ | Published and signed; verified end to end from the registry |
| 26f: Web: theme components, overrides, slots, markers, new blocks, sandboxed components and the bridge, requirements in the admin pages | ✅ | 571 unit tests; e2e customize, module-components, theme-registry, demo |
| 26g: Player bar redesign (a Spotify-like line seek bar by default, a quiet quality label, grouped controls, more room at the edges) | ✅ | e2e `player-bar.spec`; README screenshots retaken |

## Phase 27 — Completing §40–47
An audit of §40–47 against the code (five reviewers, one per area) found parts that weren't built, settings that did nothing and two data-safety bugs. Five builders fixed them in parallel worktrees; merged and tested together.

| Item | Status | Notes |
|------|--------|-------|
| 27a: §40 Rewind: leak-free quiz payloads and clip/cover endpoints, one right answer per question, timeline songs, reverse-rewind artists and statistics, similar-artist distractors, server timing and first-attempt leaderboards, frozen playlists, hideable personality, busiest day for any length, older weeks, time zone setting, native share | ✅ | Migration 0041; `test_rewind.py` (payload leak checks for every type, 30 seeds × 4 difficulties uniqueness) |
| 27b: §41 Inbox: watched folders, filesystem watching with polling fallback, music videos, album decisions, MusicBrainz lookups, review of uncertain recognitions, unsupported files, disk usage per destination, four bug fixes | ✅ | Migration 0039; `test_inbox.py` (27 tests); watchfiles added (MIT) |
| 27c: §42 Discovery: feedback that changes ranking, truthful reasons, periods and languages, discovery-capable sources only, background authorized source finding, storage quota, four new sections, ListenBrainz and MusicBrainz relationships, external-reference playlist entries, remote videos, creator-catalog rules, wishlist resolves on import | ✅ | Migration 0040; `test_external_discovery.py` |
| 27d: §43 Modules and SDK: settings panels, music video modules, shared-secret activation, library scans and Inbox uploads, analysis results, WebSockets and notifications for modules, network shown, storage labelled unavailable, data removal, Deprecation headers; SDK WebSocket clients and mock events | ✅ | Migration 0043; Sonara-SDK and Sonara-Docs updated |
| 27e: §44 Compilations: original handled only after a complete verified split, only the import's own download removable, materializing replaces virtual tracks, settings enforced, recognition of unknown songs, tracklists with lengths, transition detection, tracklist modules | ✅ | Migration 0042; `test_compilations.py`, `test_compilation_chapters.py` |
| 27f: §45 Your Library: Edit details for albums/artists, Liked Songs and wishlist back, drops on Liked Songs, collapsed menus, followed artists, Recently played, drag every entry and into the pins, phone bottom sheets, album details | ✅ | `test_workspace.py`, vitest |
| 27g: §47 acceptance: preferences survive a restart (fresh app, engine and caches), public updates through the widget event stream, streaming keeps working while a module fails or times out | ✅ | `test_preferences_restart.py`, `test_developer.py`, `test_modules.py` |
| Not built | — | "Recognition of samples at intervals" for compilation boundaries (transitions and silence are used); a storage backend interface for modules (labelled unavailable); reorganizing already managed files when classification changes (the spec's default, "don't", holds) |

## Phase 28 — Word-by-word lyrics
| Item | Status | Notes |
|------|--------|-------|
| 28a: Word-by-word display: word timings kept from enhanced LRC (tags, `.lrc`, hand edits) and read from LRCLIB's Lyricsfile (restricted YAML loader); word-synced beats line-synced within a source; LRCLIB lyrics timed by line rechecked every 30 days (migration 0044 schedules the stored ones); `lines[].words` and `word_synced` in the API; the current line fills in word by word (side panel, full view, full-screen player) with a smooth clock between player updates; optional estimate for lyrics timed by line; both personal choices | ✅ | `test_lyricsfile.py`, `test_lyrics_lrc.py`, `test_lyrics.py` (LRCLIB word sync, sidecar without word timings, no downgrade), vitest `lyrics.test.ts`, `LyricsPage` |
| 28b: Sync editor in Sonara: text step, hold or tap a key of your choice (or the big button), lines or words, slow-down only while syncing (`speedOverride`), exact positions from the media element (`readPosition`), delay calibration (eight clicks, median of taps after warm-up; per device), undo, sync again from a line, review with nudges (10/100 ms, line, word or all) and a live preview; saved as a hand edit in enhanced LRC | ✅ | vitest `sync.test.ts`, `lyrics-sync-editor.test.tsx` (hold marks, delay, undo, chosen key, speed restored, another song playing) |
| 28c: Share to LRCLIB: Lyricsfile writer, proof-of-work token (LRCGET's algorithm), publish and flag in the background (`lyrics_contributions`, task `lyrics.contribute`), setting `lyrics.sharing` (off), permission `lyrics.share` (migration 0045), demo guests refused (`public_sharing`), no sending LRCLIB's own lyrics back or the same lyrics twice; web: confirm dialog, report dialog, status line, settings switch | ✅ | `test_lyrics_sharing.py` (mock LRCLIB checks the token), `test_lyricsfile.py` (writer round trip, smallest nonce), vitest `lyrics-sharing.test.tsx`. LRCLIB marks its publish API experimental |
| 28e: Lyrics for speed edits: the original's LRCLIB lyrics retimed by the length ratio, checked against the kind of edit (source `lrclib_original`, below the edit's own lyrics, rechecked every 30 days, never written to sidecars, shared or reported) | ✅ | `test_lyrics_retimed.py` |
| 28d: Automatic sync module (Sonara-Modules; module permission to write word timings, a module protocol change) | ⬜ | Model licenses must allow redistribution (Meta's MMS weights are non-commercial) |

## Phase 29 — Sonara Flow (§49)
Built by six builders in parallel worktrees against a shared contract, then integrated and run on a real stack. Released in 1.2.0; the nine official workflow templates are signed and listed in the registry.

| Item | Status | Notes |
|------|--------|-------|
| 29a: Engine: tables `flow_workflows`, shares, versions, triggers, events, executions, steps and approvals (migration 0047); graph schema 1; restricted expressions and condition trees; durable steps (compare-and-set claims, leases, recovery), skip propagation, joins, For Each, Parallel/Merge, waits, approvals, sub-workflows, retries, cancel; limits, concurrency, loop protection (origin, depth, ancestry, dedup, rate limits, cooldown, automatic suspension), emergency stop; queue `flow` with `flow.step/match/dispatch/tick/cleanup`; permissions `flow.use`, `flow.manage`, API key scope `flow:run`, settings group `flow`; API `/api/v1/flow` | ✅ | `test_flow_expr.py`, `test_flow_conditions.py`, `test_flow_graph.py`, `test_flow_engine.py`, `test_flow_api.py` |
| 29b: Triggers: every Sonara event (31 new hook events, also in the module protocol and both SDKs), schedules, manual runs, webhooks with one-time tokens and optional HMAC; the condition field catalogue and entity loaders | ✅ | `test_flow_triggers.py`, `test_flow_events.py`, `test_flow_entities.py` |
| 29c: Actions (57): library (scans of one library or folder, identify, analyze, genres, tags, organize and move with dry runs), discovery, acquisition (authorized sources only, daily limit, approval follows the owner), playlists, playback (own devices only), notifications, system (library report, integrity, backup, integrations); migration 0048 (`library_scans.sub_path`, `download_jobs.automatic`) | ✅ | `test_flow_actions_*.py` (seven files) |
| 29d: Ecosystem: export and import (`sonara-flow` v1; secrets, ids and "for whom" left out; imports arrive off with a review, destructive switches off), workflow templates (registry kind `workflow`, nine official ones in Open-Sonara/Sonara-Templates), module triggers and actions (manifest `automation`, `automation:triggers`/`automation:actions`, signed action calls) | ✅ | `test_flow_ecosystem.py`; SDK tests (Python 32, TypeScript 36); Sonara-Docs FLOW.md, MODULES.md |
| 29e: Web: Flow list (Mine, Shared, System), the editor (React Flow canvas, palette, generated settings with pickers for every field type, variables, groups, notes, autosave with conflict handling, validation, test runs), the rule builder, run history and execution pages, approvals, sharing, Settings → Flow with the emergency stop, Run workflow in menus, templates and import/export pages | ✅ | Vitest (23 Flow test files); e2e `flow.spec`, `flow-runs.spec`, `flow-logic.spec`, `flow-ecosystem.spec` |
| 29f: Integration: real-stack runs (real actions on the test library, dry run of a destructive action, schedule, event triggers from the UI, For Each, export then import, templates), loop warnings through real actions and triggers, every palette step configured in the editor | ✅ | Full pytest with FFmpeg (991 passed), vitest 844, e2e on a fresh stack with CI's library (desktop 153 passed, 2 skipped; mobile 6) |
| Not built | — | An email action (Sonara sends no email; a module can add one); "alternative recording discovered" from outside discovery (it would send listening data out); existing automatic behaviours (subscriptions, inbox, scheduled scans) keep their own code rather than becoming workflows. Using a registry template can't run on CI (no registry configured there); a mocked download covers it. Not yet exercised end to end: the webhook HMAC signature, the editor's conflict banner, the editor at phone width |

## Phase 30 — Desktop app (Windows first)
The app lives in [Open-Sonara/Sonara-Desktop](https://github.com/Open-Sonara/Sonara-Desktop), with its own versions (0.1.0 released 2026-11-30). 0.1.0 showed the server's web UI; from 0.2.0 it is a player of its own that uses the API and shares the web player's modules (its `scripts/web-files.json` lists them).

| Item | Status | Notes |
|------|--------|-------|
| 30a: Windows app (Electron 45): server picker (checks the address with `GET /api/v1/system/info`, http fallback for home-network addresses, saved servers, a failure screen with Try again), the server's web UI in a window that remembers its bounds, tray (show, change server, keep running when closed, open at sign-in, updates, quit), taskbar thumbnail buttons, `sonara://connect` links the person confirms, installer `/SERVER=`, updates from GitHub releases with one installer per architecture; sandboxed pages, permissions and the bridge only for the connected server, sign-in pages in the window with the site in the title, other links in the browser | ✅ | Sonara-Desktop: 68 unit tests, 3 Electron e2e tests (Windows CI); installers built and installed locally (installer preset, bridge in the packaged app, clean uninstall); connects to a real 1.0.6 server |
| 30b: Web: the `window.sonaraDesktop` bridge for 0.1.0, which shows the web UI: Connect registers the app as a `desktop` device named after the computer; playback goes to the tray menu and taskbar buttons; "this computer" wording. The player from 0.2.0 reuses `lib/desktop/bridge.ts` and `lib/connect/device-info.ts` through its copies | ✅ | Vitest `bridge.test.ts`, `desktop-integration.test.tsx`, `desktop-device.test.ts` |
| 30c: The player (Sonara-Desktop 0.2.0, released 2026-11-30): its own React UI (Home, Search, Your Library, Liked Songs, album, artist, playlist and mix pages, player bar, queue, full-screen Now Playing), synced lyrics, music videos, Sonara Connect, downloads for offline listening; sign-in in the app (password and two-factor; single sign-on and demo through the server's page in a separate window); the main process forwards `/api/…` with the session token taken from `Set-Cookie` and stored encrypted, serves downloads from disk, and authorizes the Connect socket. Web modules shared by copy (`pnpm sync:web`): the API client and types, player store, audio engine, queue sync, Connect, lyrics timing | ✅ | Sonara-Desktop: 78 unit tests, 9 Electron e2e tests against a fake Sonara API (sign-in, playback through the proxy, lyrics, downloads played with the server gone, Your Library editing, full screen, the end of the queue, Settings with the equalizer and explicit content, sign-out); tried against the public demo |
| 30d: The player in Sonara-Desktop 0.3.0 (released 2026-11-30): Your Library editing (playlists, folders, dividers, drag and drop), an equalizer and a desktop Settings page (account, explicit content on this computer, quality, playback, lyrics, videos, compact library, notifications, startup, storage, hardware acceleration, shortcuts), autoplay and radio continuation, playlist editing (reorder by dragging, Edit details, find songs, songs dropped on Your Library), speaker choice. The web audio engine doesn't restart a song that has ended (the end-of-queue loop, two songs at once) and ignores stale play/pause events and routes to a chosen output (`lib/player/output-device.ts`, shared) | ✅ | Sonara-Desktop e2e above; web Vitest player tests |
| Not yet | — | Code signing (SmartScreen warns until a certificate is set up); macOS and Linux builds; an "Open in desktop app" link in the web UI; servers with self-signed certificates can't be used over https; in the player: playlist editing beyond adding and removing songs, smart playlist settings, notifications, YouTube embeds may refuse to play inside the app (then "Open in browser") |

## Phase 31 — Sonara Storage (§50)
Built by nine builders in parallel worktrees (a shared foundation first, then remote libraries, streaming, the cache, jobs, operations, two web builders and the SDK/modules/docs repos) against a shared contract, then integrated: the Flow storage actions create real jobs that keep their workflow origin (migration 0050), jobs wait while a location's background work is restricted, migrations repoint cached copies, changed remote files drop theirs.

| Item | Status | Notes |
|------|--------|-------|
| 31a: Foundation: tables for providers, credentials, capabilities, locations, extra copies, routing rules, migration and replication jobs and items, integrity checks, usage and health records, cache entries and policies (migration 0049, with a local location for every existing library root); `storage.manage`; the adapter interface (capabilities, errors, key validation), local adapter (atomic writes, SMB/NFS timeouts) and S3 adapter (boto3; multipart, integrity order, archive and restore, temporary links, CORS, usage by listing) with the flavor table; credentials (static, env, file; rotation), endpoint validation, the instrumentation layer (circuit breaker with events and notifications, usage counters, rate and concurrency limits), the ranged-read file object, verified object copies, the audio access layer (copies, availability, staged local files, seekable readers, storing new files, sidecars); cache and routing stubs; providers and locations API with connection tests; settings group `storage`; seven storage events; periodic tasks `storage.health`, `storage.usage_flush`, `storage.usage_refresh`, `storage.multipart_cleanup` | ✅ | `test_storage_unit.py`, `test_storage_adapters.py` (moto S3 and a temporary folder), `test_storage_api.py`, `test_storage_health.py`, `test_storage_media.py`, `test_storage_objects.py`, `test_storage_migration.py` |
| 31b: Remote libraries: `POST /library/roots` with `storage_location_id` (enabled remote location; library, or unused general that becomes library; read-only follows the location; managed only when writable); remote-aware root health, overlap checks, Inbox and duplicates folder checks, Flow's library entity (free space from the quota), M3U import and playlist export (`storage://` keys) | ✅ | `test_storage_remote_library.py` |
| 31b: Remote scanning: paged listings with exclusions, sidecars and folder covers from the listing, tags by ranged reads (FFprobe on a temporary link or a staged copy only when mutagen fails), change detection by size, ETag and modification time, known copies, missing only after a complete non-empty listing, outages fail the scan cleanly (all-library scans go on with the others), rate limits through `media.scan_adapter`; `scanner.scan_object` and the `library.scan_object` task | ✅ | `test_storage_remote_library.py`: full scan of MP3 and FFmpeg-made FLAC files with bytes counted, incremental, outage, empty listing, more than 1000 objects, known copies, single objects, read-only library |
| 31b: Audio call sites through the access layer: analysis and fingerprints (`analysis.local_audio`, deferred within the budget), recognition, Inbox placement and undo (`media.store_new`, routing, `after_import`), acquisitions (routing, quota instead of disk space), compilations (staged source, uploaded parts, archived original), quiz clips, sidecar reads and writes, tag rewrites (`media.rewrite_file`), organize (`media.move_within`), duplicate backups and restores (routing for archived files), Flow's file check, new music videos (routing for videos) | ✅ | `test_storage_remote_imports.py` |
| 31c: Remote playback: proxied streaming with range passthrough (`206`, `416`, `HEAD`, `ETag`, `If-Range`, several ranges coalesced) through a bounded read-ahead queue on a thread without a database session, closed on disconnect or a stalled client, ending early on a provider error (the client resumes with a range); direct streaming (`307` to a temporary link with the location's expiry, permissions checked before signing; `direct`, or `auto` when the client plays the original; `proxy=1` never redirects); failover across copies in `copies(purpose="stream")` order and to the cache; `503 media_unavailable` / `409 media_archived` with restore details; transcoding remote files from the cache or a staged copy (transcode cache keyed by the object's ETag too); compilation parts, quiz clips and remote videos (proxied, direct, converted from a staged copy) | ✅ | `test_storage_streaming.py` (moto: ranges, a 3 MiB file through the bounded queue, a mid-stream failure resumed, direct links fetched with `Range`, 403 before any signing, failover to a replica and to the cache, 503/409, a dead provider doesn't slow local streams, transcoding from staging, videos), `test_storage_proxy.py` (range parsing, `If-Range`, a slow client, disconnect, abandoned streams) |
| 31c: `/stream-info` gains `delivery`, `availability` and (for `storage.manage`) `location` on servers with remote storage, without contacting providers; `GET /tracks/{id}/storage`; `availability` in every track summary (one batched query, left out with no query on local-only servers; the map also reports `cached` from ready cache entries) | ✅ | `test_storage_streaming.py` (stream-info local, proxied, direct, transcoded, cached; track storage shape and permissions; availability map; query count of a playlist page on a local-only server unchanged) |
| 31c: Provider event intake (`POST /storage/locations/{id}/events?token=…`: S3 event JSON and SNS envelopes, subscription confirmation only for `sns.<region>.amazonaws.com`, keys inside the prefix queue `library.scan_object(root_id, key)`, 1 MB limit, rate limits per location and for wrong tokens); `POST /storage/locations/{id}/direct-check` (a silent WAV and its temporary link); `SONARA_CSP_MEDIA_ORIGINS` in the gateway's CSP, `docker-compose.yml` and `.env.example` | ✅ | `test_storage_events.py`; `test_storage_streaming.py` (media origins, direct check). `library.scan_object` itself is the scan builder's; the Caddyfile is checked by `caddy validate` when the gateway image is built |
| 31d: The local cache: downloads into `data_dir/cache/storage` (checked, one per file at a time, queued downloads share `max_concurrent_downloads` slots), lookups with hit and miss counts and buffered access bookkeeping, ETag freshness and invalidation, adoption of staged files, pins, eviction (expiry, LRU or LFU, policy files last, never pins; size and free-space limits), restart reconcile, cache-on-play from the play-recording path, prefetch policies (frequent, recent, favorites, playlist, artist, album) within the background budget, the threshold event and notification; settings group `storage_cache`; the cache API (summary, entries, pin and unpin by track, album, artist or playlist, evict, prefetch, policies); `storage.cache_fetch` and `storage.cache_maintain` (also run when the scheduler starts); library roots refuse the cache folder | ✅ | `test_storage_cache.py` (moto S3: outage with the server stopped, concurrent downloads, prefetch with limits, room and budget) |
| 31e: Jobs: routing rules (place, replicate, migrate) over the storage field catalogue with Flow's operators; place rules for audio, lossless, archived, artwork, backups, downloads in progress and the transcode cache; migrations (estimate, copy, verify, switch, confirm playback, optional source deletion, pause, resume, cancel, retry, rollback); replication with on-import batching, preferred copies and copy deletion; integrity checks and a daily sample; tiering; archive restores; artwork, backups and archived duplicates on locations; `storage` activity section; `storage.jobs` and `storage.integrity_sample` | ✅ | `test_storage_routing_unit.py`, `test_storage_routing.py`, `test_storage_migration_jobs.py` (local → S3, S3 → S3 server-side, S3 → local; injected failures; delete_source; job control; rollback; estimates), `test_storage_replication_integrity.py`, `test_storage_wiring.py` (moto S3) |
| 31f: Module storage adapters, core side: manifest `storage` section (validated like the SDKs), `storage:adapter`, `storage_integration` supported, module flavors in `GET /storage/flavors`, settings split into options (non-secret) and an encrypted credential (secret), `ModuleStorageAdapter` (signed JSON calls, streamed ranged reads, streamed uploads with SHA-256 and size), declared capabilities as rows, unusable modules open the location's circuit at once, removal refused while providers use the module; protocol JSON regenerated | ✅ | Tested against a fake module over real HTTP and, when `sonara_sdk` is installed, the SDK's `MemoryStorage` through its own server |
| 31f: Usage and estimated costs (`GET /storage/usage`), thresholds with notifications and background restrictions (`storage.costs`, hourly; `costs.background_allowed`, checked by `media.local_file` for background purposes), storage reports (`POST /storage/reports`, JSON + CSV) | ✅ | Estimates only; the jobs, cache and scan paths call `background_allowed` at integration |
| 31f: Sonara Flow: storage trigger payloads, condition fields (`track.storage_locations`, `track.cached`, `track.has_verified_replica`, `system.storage_free_bytes`), `logic.storage.free_space`, ten storage actions (`storage_location` picker, stripped on export) | ✅ | Move, copy, replicate, verify and restore call the jobs service through `services/storage/automation.py` (`not_supported` until it's merged); cache, pin and evict use the cache service. The web editor needs the `storage_location` picker |
| 31g: Web: Settings → Storage (permission `storage.manage`, sub-navigation shared by every storage page through `settings/storage/layout.tsx`): the overview with alerts and the `storage` settings group; the "Add a storage location" wizard (provider types from `GET /storage/flavors`, existing providers, connection and credentials, where, connection test, options, save switched off, enable after a passing test, add as a music library); a location's page (health history, usage, capabilities, settings, streaming with the direct playback check and CSP/CORS help, event notification address, delete with references); providers with credential rotation; the cache (summary, policies, entries, `storage_cache` settings); usage and estimated costs with the storage report; library folders on storage locations | ✅ | Vitest `location-form.test.ts`, `location-display.test.ts`, `location-wizard.test.tsx`, `providers-page.test.tsx`, `storage-pages.test.tsx`, `library-roots-storage.test.tsx`; e2e `storage-settings.spec` (storage API answered by the test; not run yet: needs the merged stack) |
| 31h: Web: routing rules (`/settings/storage/rules`): list by priority with arrows, on/off, editor (action, routable content types with the others listed and explained, all/any/not condition builder over `GET /storage/rules/fields` with byte, period and choice inputs, destination by tier, kind of copy, schedule, verify, delete source with a warning), Preview, Run now | ✅ | Vitest `conditions.test.ts`, `rules.test.ts`, `condition-editor.test.tsx`; e2e `storage-ops.spec` |
| 31h: Web: migrations and replication (`/settings/storage/migrations`, `/replications`): history by state, the New wizard (selection with the existing pickers and optional conditions, destination, options, schedule, review), the job page (estimate as it arrives, live progress, Start, Pause, Resume, Cancel, Roll back with confirmations, files by state with errors) | ✅ | Vitest `jobs.test.ts`; e2e `storage-ops.spec` |
| 31h: Web: integrity (`/settings/storage/integrity`): 7-day summary, results by result and location, Verify now for a location or a selection, all or a sample | ✅ | e2e `storage-ops.spec` (axe) |
| 31h: Web: Storage section on the track page, the Storage submenu (track, album, artist, playlist menus and selected tracks: cache pin and unpin, Move to storage…, Copy to storage…), Unavailable and Archived marks in track rows (`availability` on tracks) | ✅ | Vitest `availability.test.ts`, `track-row.test.tsx`; e2e `storage-ops.spec` |
| 31h: Web: player: one `proxy=1` retry for direct streams that fail before playing, a fresh stream URL for ones that fail after starting, skip with a message for unavailable or archived tracks (`/stream-info` `delivery` and `availability`, or 503 `media_unavailable`), CORS mode on the audio elements, offline downloads always proxied; "Storage jobs" in the activity button | ✅ | Vitest `stream-recovery.test.ts`, `activity.test.ts`, `pwa.test.ts`. The fallback and expired-URL paths need a real bucket to be exercised end to end |
| 31i: Direct streaming configured from the web: the web server sends the pages' CSP (`web/src/proxy.ts`, `lib/security/csp.ts` equal to the Caddyfile's copy) with the origins of `GET /storage/media-origins` (asked with the visitor's session, 1.5 s, at `SONARA_API_URL`) and the optional `SONARA_CSP_MEDIA_ORIGINS`; `POST /storage/locations/{id}/cors` takes `origins` (or the request's `Origin`), `SONARA_PUBLIC_URL` optional; the Streaming tab's Bucket CORS form and reload guidance | ✅ | `test_storage_api.py` (CORS origins), `test_storage_unit.py` (`web_origin`); Vitest `csp.test.ts` (against the Caddyfile), `page-csp.test.ts`, `location-display.test.ts`, `storage-pages.test.tsx`; checked live through the gateway with a MinIO-style bucket |
| Not built | — | Real-provider runs: everything is tested against moto (a local S3 server) and in-process fakes; the WebDAV, SFTP and Azure adapter modules haven't been run against real servers; SNS message signatures aren't verified (the secret token in the event address authenticates); remote artwork that isn't cached returns 404 while its location is unreachable; a per-location cache eviction route |

## Demo mode
| Item | Status | Notes |
|------|--------|-------|
| Demo mode (`SONARA_DEMO_MODE`): temporary guest accounts (`POST /auth/demo`), deleted with their data after `SONARA_DEMO_GUEST_HOURS` or on sign-out; guest limits per address and in total | ✅ | No migration: `users.kind = 'demo'`, role `demo` created on demand; `demo.purge` every 10 minutes |
| Restricted features for guests (`403 demo_restricted` with `details.feature`): uploads, offline downloads and file paths, download sources, outbound addresses, sharing and public pages, account security, paid recognition, shared changes; guests and people invisible to each other; registration closed | ✅ | Inventory of every endpoint a guest could reach; the operator's accounts are unaffected |
| Web: "Try the demo" on the sign-in page, a banner with the time left, labels on restricted controls | ✅ | e2e `demo.spec` |
| The demo playlist (`SONARA_DEMO_PLAYLIST`): subscribed with automatic downloads from that playlist only, shown to every guest, setup problems shown to administrators; subscriptions follow Jamendo, Internet Archive and SoundCloud playlists | ✅ | Checked by the guest cleanup every ten minutes |

## After 1.0.0 (Unreleased)
| Item | Status | Notes |
|------|--------|-------|
| Your Library dividers (`divider:<id>` sidebar items, top level, not pinnable; + → Add divider, entry menu → Add divider below), right-click menu on the list, steadier and optimistic drag and drop, one library build per move | ✅ | `test_workspace.py::test_dividers`; `workspace.test.ts` (applyMove); e2e `workspace.spec.ts` |
| YouTube source search: YouTube Music results (title only) completed from the regular results or looked up (two at most), regular YouTube always searched; fixes "No authorized source" on Request and imports finding no sources | ✅ | `test_acquisition_unit.py` (search); checked against real YouTube |
| Duplicates backup folder: merged copies move out of the library for manual merges (asked) and automatic ones (`move_files`, any rule), into `backup_folder` or `{quarantine}/duplicates`, checked against libraries, inbox folders and downloads; listed under Backed up and restorable (`duplicate_backups`, migration 0046) | ✅ | `test_duplicates.py` (folder checks, restore, automatic); e2e `recognition.spec.ts` |
| Settings → Integrations: Spotify and TIDAL settings in a dialog from their Music services row; `?settings=spotify|tidal` and the OAuth return open it | ✅ | e2e `integrations.spec.ts`, `services.spec.ts`; unit test for the links |
| YouTube downloads: the source video linked (confirmed, same recording; not for "- Topic" art tracks), its thumbnail as a stand-in cover (artwork source `video`, replaced by file, Cover Art Archive or user covers), older downloads caught up by `acquisition.sources` (every 30 minutes; edits downloaded the old way credited again while untouched, tags rewritten in managed libraries); edit uploads (nightcore, sped up…) credited to the original from title and description, titled "Song (Nightcore)", original artist and editor credits | ✅ | `test_download_sources.py`, `test_upload_source.py` (real nightcore titles and descriptions). YouTube's "Music" card isn't available through yt-dlp, so it isn't used |
| Full lyrics view (`/lyrics`) with personal display choices (preferences.lyrics: where the button opens lyrics, background from artwork, theme or own colour with readable text, size, alignment, dimming, following); "Full view" from the side panel; back and forward buttons on horizontal rows | ✅ | Unit and component tests (lyrics-display, LyricsPage, ScrollRow) |
| Spotify playlists into folders: a folder choice on the Spotify list (none, existing, new, or by name: "December 2026 Playlist" → "2026 Playlist"), multi-select Import/Monitor, a folder field on New subscription and Create playlist; `folder_id`/`folder_name` on Spotify import, apply and subscription create | ✅ | `test_spotify.py` (folders test), vitest `folders.test.ts`, `spotify-playlists.test.tsx` |
| `docker-compose.yml` passes `SONARA_REGISTRY_URL`, `SONARA_REGISTRY_PUBLIC_KEY` and `SONARA_OFFICIAL_PUBLIC_KEY`, defaulting to the official Sonara registry (empty URL turns it off); the server's own default stays off | ✅ | Compose defaults resolved and parsed for unset, empty and custom values; the live registry's index, 11 entries and 12 releases verify with the official key |
| API keys on the website: Settings → Integrations → API keys for Last.fm, AcoustID, AudD, ACRCloud, Jamendo, TIDAL, SoundCloud, MusicBrainz contact and the SSO client secret (secrets encrypted, write-only; environment variables win and show as such); inline on Recognition, Single sign-on and TIDAL's settings | ✅ | `test_service_keys.py` (saving, encryption, audit without values, validation, permissions, environment precedence, undecryptable secrets, token reset); web unit tests; e2e `service-keys.spec.ts` |
| Resume: the position in the current track survives closing the browser; Play on the album or playlist being listened to resumes it (Resume/Pause) | ✅ | Unit tests (player store rehydration, CollectionActions) |
| The web player names WAV and Ogg Vorbis as playable, so they aren't transcoded | ✅ | Unit test; e2e compilations and Spectrum play WAV on a server without FFmpeg |
| `server/scripts/demo_library.py`: a library of made-up music for demos, screenshots and real-audio tests | ✅ | e2e Spectrum checks the visualizer's frequency bands with its album "Saltwater" |
| More manifest rules in `docs/module-protocol-v1.json` (content groups, limits, static modules, asset types); the SDKs check them | ✅ | `test_module_protocol.py`; SDK protocol tests |
| One-time imports ask what to do with missing tracks (check only, look for them, download confident matches); the Imports page explains "Import once" vs "Subscriptions"; link previews offer "Subscribe instead" | ✅ | `test_find_sources.py` (after-match tests), vitest `after-match.test.ts`, e2e `imports.spec`, `services.spec` |
| Subscriptions: a default schedule for new subscriptions (settings group `subscriptions`, Settings → Subscriptions), applied to every existing one on request, and Sync all now (`POST /subscriptions/sync-all`); Your Library highlights where what's playing came from | ✅ | `test_subscriptions.py`; `workspace.test.ts` |
| pnpm 12.23 (was 9.15): the lockfile pins pnpm itself; the web image copies pnpm from `ghcr.io/pnpm/pnpm` (no Corepack); CI on `pnpm/action-setup@v6` | ✅ | Lint, typecheck, 580 unit tests and the build pass locally with pnpm 12; no dependency needs a build script. The image build is first checked by the next Publish images run |
| Activity button in the top bar (`GET /me/activity`): downloads, library scans, imports, subscription syncs, compilation imports, Inbox runs, automations with approvals, backups; sections by permission, own imports and syncs only; polls every 3 s while something runs, refreshed by notifications | ✅ | `test_activity.py`; `activity.test.ts` |
| Module directories set on the website (Settings → Modules → Directory → Directory addresses): the registry, official and community directories with their keys and the official key; a saved directory replaces its environment variables (compose sets the official registry there), "use the server's setting" goes back; `GET /modules/directories`, `PUT`/`DELETE /modules/directories/{kind}`; internal settings key `module_directories`, read through a 15-second per-process cache | ✅ | `test_module_registry.py::test_directories_set_on_the_page`; Vitest `directory-settings.test.tsx`; e2e `module-directory.spec` |

## Known gaps / decisions pending
- GitHub Actions run automatically again (2026-11-29): CI on every push to main and every pull request; Publish images on every push to main (`:edge`, newer pushes cancel older builds) and on version tags (images, then the GitHub release with that version's CHANGELOG section). Documentation-only changes don't trigger either. Jobs use GitHub-hosted runners unless the repository variable `CI_RUNNER` is `self-hosted`: then the maintainer's own runner (`.github/runner/`: a container for Docker hosts and Portainer, or `setup.sh` for a machine of its own); pull requests from forks always run on GitHub's runners. Sonara-Desktop follows the same rule with its own `CI_RUNNER` variable, on these runners once they are registered for the organization (`RUNNER_SCOPE=org` for the container; x86_64 for its Windows cross-builds). Patch releases are cut from `release/1.0`.
- The container packages on ghcr.io (`sonara-server`, `sonara-web`, `sonara-gateway`) are public since 2026-11-28. New packages start private: a new image needs the same switch in its package settings (organization owners only; no API for it).
- Symlink-escape unit test is skipped on Windows (symlinks need elevated rights); it runs in CI on Linux.
- End-to-end tests run against two libraries: a developer's (mixed, some tracks untagged) and CI's generated one (five silent, fully tagged tracks; `tests/make_e2e_library.py`). Tests must pass on both: three that only passed locally (users menu, Uncategorized, nightcore detection) were fixed on 2026-11-29 and checked against a fresh stack with CI's library.
