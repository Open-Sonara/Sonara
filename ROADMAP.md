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
| 10 | Release preparation | **Done** — 1.0.0 prepared; the maintainer pushes the tag |
| 11 | Audio recognition and duplicate tiers | **Done** (extended spec §39) |
| 12 | Sonara Inbox: watched folder and automatic sorting | **Done** (§41) |
| 13 | Sonara Rewind (replaces Wrapped) | **Done** (§40) |
| 14 | Public Now Playing API, events, API keys and widgets | **Done** (§36) |
| 15 | Multi-provider integrations | **Done** (§38) |
| 16 | Music videos | **Done** (§37) |
| 17 | Workspace and sidebar redesign | **Done** (extended spec Part 2, §45) |
| 18 | Recording relationships, covers and alternative versions | **Done** (§48.1–48.13) |
| 19 | Module system and event webhooks | **Done** (§43, §46) |
| 20 | Compilation importer and virtual tracks | **Done** (§44) |
| 21 | External discovery, wishlist and original recordings | **Done** (§42, §48.14) |
| 22 | Developer SDKs, mock server and community module registry | **Done** (§43) |
| 23 | Completing §36–39: paid recognition services and the microphone, Jamendo, Internet Archive and feeds, video captions, Vimeo and Dailymotion, hardware transcoding | **Done** |
| 24 | More services and recognition: audio for recognition modules, the official Shazam module (unofficial API), TIDAL, SoundCloud, a simple sidebar option | **Done** |
| 25 | One registry: signed official entries, theme packages, templates, Sonara-Themes and Sonara-NAS | **In progress** — backend, registry and repos done; web next |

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

## Extended specification, Part 2 (§42–48)

Part 2 is delivered foundation first, as §47 asks. The provider capability architecture, versioned API, event bus
and fingerprint database came with Phases 11–16. Phases 17–19 add the remaining foundations: flexible sidebar
architecture, unified recording identities and module interfaces. Feature phases follow.

## Phase 17 — Workspace and sidebar redesign
A global top bar (home, back/forward, search, discover, profile, notifications, active device) and a resizable "Your Library" sidebar:
- Library contents: Liked Songs, playlists, smart playlists, folders, pinned and saved albums, followed artists, genres, page shortcuts and, later, module destinations and the wishlist.
- Organizing: filters, six sorts, custom order with drag-and-drop and keyboard alternatives, pins, context menus filtered by permission, and a create menu.
- Sidebar modes: collapsed, compact, standard and expanded; list, detailed and grid views.

Also: an optional resizable right panel (Now Playing, queue, lyrics, video, details, artist, related, history), layout presets and saved layouts, a music management center, settings and administration taken out of the main sidebar, and a mobile layout with bottom navigation and bottom sheets. All preferences are stored per user on the server.

## Phase 18 — Recording relationships, covers and alternative versions
- Identity: compositions, recordings, releases and audio assets kept apart. Recordings link to compositions (several for mashups and medleys) and to the recordings they were derived from, with cycle prevention.
- Versions: version types (31 built in, more added by administrators) with multiple types per recording. Detection from titles, source titles, tags and MusicBrainz, plus tempo- and pitch-adjusted comparisons from local analysis. Uncertain relationships wait for review, and manual decisions are never overwritten.
- Credits and genres: distinct artist credit roles. Composition genres are kept separate from recording genres.
- Duplicates: duplicate detection never merges different versions.
- Interface and preferences: "Other versions" on track pages and version sections on artist pages. Version preferences apply to search, imports, recommendations, radio, mixes and smart playlists, and shuffle can keep versions apart.
- Statistics, Rewind and files: composition-level statistics and Rewind insights, and new folder-template variables.

## Phase 19 — Module system and event webhooks
- Modules: sidecar modules described by a manifest, with compatibility checks, permission review, scoped service credentials, configuration schemas, health checks and logs. Lifecycle: register, enable, disable, reload, update, unregister and remove data. Failures are isolated from playback.
- Hooks and interfaces: asynchronous hooks with timeouts, retries and structured failures. Remote provider interfaces for discovery, metadata and recognition.
- Interface extensions: declarative extensions (sidebar destinations, settings panels, dashboard cards, context-menu actions, discovery sections, metadata fields, Rewind cards), with no script injection.
- Webhooks: event webhooks with signed, retried deliveries.

## Phase 20 — Compilation importer and virtual tracks
Long recordings (album compilations, DJ mixes, concerts, CUE sheets) become tracks:
- Boundaries from chapters, descriptions, CUE and JSON chapter files, or pasted timestamps, using a forgiving timestamp parser. Optional silence-based detection is marked uncertain.
- A timeline editor for boundaries.
- Output as split files (FFmpeg) or non-destructive virtual tracks that play, seek and queue like any track. Either way, tracks are fingerprinted, identified and de-duplicated, and a playlist in the original order and a report are made.
- The original is kept, archived or removed only as configured.

## Phase 21 — External discovery, wishlist and original recordings
Hybrid Discover:
- Candidates come from enabled providers, are matched against the library and labeled "remote" vs "local".
- Sections come with honest explanations and source attribution, and feedback stays local.
- Each candidate has track actions.

Also:
- A permanent discovery wishlist with states, resolved automatically when the music arrives.
- Followed external artists.
- Optional rule-based acquisition within quotas and permissions.
- Original-recording discovery for covers and edits (disabled, suggest, ask, automatic, wishlist; per version type).
- Reverse discovery of alternative versions with limits.

## Phase 22 — Developer SDKs, mock server and community module registry
- SDKs: Python and TypeScript, with API clients, authentication helpers, event subscriptions, provider interfaces, configuration schemas, structured logging and testing utilities.
- Tooling: a mock Sonara server, example modules and module development documentation. The SDKs live in [Sonara-SDK](https://github.com/Open-Sonara/Sonara-SDK), and modules in [Sonara-Modules](https://github.com/Open-Sonara/Sonara-Modules).
- Registry: an optional community module registry with release information, checksums and review status. Official and community modules are told apart, and nothing installs automatically.

## Phase 23 — Completing §36–39
An audit of §36–39 found parts that hadn't been built; this phase builds the ones that can be.
- Recognition (§39): the optional AudD and ACRCloud services (a short clip, after the free providers, within a daily limit), and identifying music playing nearby with the microphone (explicit permission, nothing kept).
- Music services (§38): Jamendo (Creative Commons music; downloads where artists allow them), the Internet Archive (downloads only with an open license) and RSS/Atom/podcast feeds (import, subscribe, enclosures), all through the acquisition authorization policy.
- Videos (§37): captions for local videos (sidecar files, embedded subtitles, uploads), Vimeo and Dailymotion videos, and hardware-accelerated transcoding (NVENC, Quick Sync, VA-API, VideoToolbox) with a software fallback.
- Developer portal (§36): a Python example next to the JavaScript one.

Not possible: ShazamKit (Apple offers it only inside Apple and Android apps), and TIDAL, Qobuz, SoundCloud and Bandcamp (no usable public API).

## Phase 24 — More services and recognition
- Recognition modules: the `recognition:audio` permission lets an approved module receive a short clip of the music being recognized, including microphone recordings. Such modules are asked before the paid services.
- The official [Shazam recognition module](https://github.com/Open-Sonara/Sonara-Modules/tree/main/shazam-recognition), built on the unofficial ShazamIO client: optional, clearly labeled, never required.
- TIDAL (catalog and playlists through TIDAL's developer platform) and SoundCloud (with an Artist Pro developer key; embedded players without one).
- A simple sidebar style (main pages and a plain list of playlists) next to the Your Library sidebar.

## Phase 25 — One registry
- One directory for modules, themes and templates in Sonara-Registry. Official entries are signed with the official key, so official and community entries can share the index; Sonara needs a single address.
- Themes become data packages (colors, radius, fonts from an approved list, checked images), not modules, and never arbitrary stylesheets or scripts. Official themes live in sonara-themes.
- Templates (layouts, smart-playlist rules, folder naming, Inbox rules, widget styles) start as a registry entry type.
- sonara-nas holds the NAS deployment templates once container images are published.

## Phase 26 — Customize everything
People can change nearly anything without touching Sonara's code, in three layers:
- Themes choose a built-in variant for every part of the interface (seek bar, player bar, Now Playing, sidebar, cards, buttons, track rows, headers, page background, typography, effects, icons) and add backgrounds for the page, sidebar, player, side panel and sign-in page. Still data, still contrast-checked.
- Modules put declarative content in many more places (slots on Home, album, artist and playlist pages, track details, Now Playing, the player bar…), add seek bar markers, use new blocks, and can provide Home.
- With an administrator's approval (`ui:custom_code`), modules ship their own interface code as custom components: a different seek bar, a visualizer, artwork, an animated background, embedded pages. They run in a sandbox without network access or access to Sonara, from files checked against the manifest, and talk to Sonara through a small bridge.
- Themes can require modules and be installed together with them; static modules need no service of their own.

## Phase 27 — Completing §40–47
An audit of §40–47 found parts that hadn't been built, settings that did nothing, and two ways a compilation import could lose a file. This phase fixes them:
- Rewind (§40): quizzes that never reveal the answer and always have exactly one, server-timed challenges where only the first attempt counts, frozen playlists of finished periods, more question variants, a hideable personality, a time zone setting.
- Inbox (§41): several watched folders, filesystem watching, music videos, album-level decisions, MusicBrainz lookups before routing, picking a match for uncertain files, disk space per destination.
- Discovery (§42): feedback that changes the ranking, reasons that are always true, languages and release periods, the remaining sections, ListenBrainz and MusicBrainz relationships, sources found only where downloading is authorized, a storage quota, creator-catalog rules, references to outside songs in playlists.
- Modules (§43): settings panels, music video modules, activation with a shared secret, library scans, file handover into the Inbox, analysis results, live events for modules.
- Compilations (§44) and Your Library (§45): safe handling of the original, recognition of unknown songs, album lengths, transitions, tracklist modules; followed artists, recently played, reordering and pinning every entry, bottom sheets on phones.
- Acceptance (§47): tests that preferences survive a restart, that public pages update without polling, and that a failing module can't stop playback.

## Phase 28 — Word-by-word lyrics
Lyrics that light up word by word, and a way for people to sync them themselves and share the result with everyone who uses LRCLIB (no separate service to run):
- Word-by-word display: word timings from LRCLIB's Lyricsfile, from enhanced LRC in files and from hand edits; an optional, clearly labelled estimate for lyrics timed by line.
- A sync editor in Sonara: hold a key of your choice (press when a word starts, let go when it ends) or tap, slow the song down, calibrate for your reaction time and Bluetooth delay, line pass then word pass, fix and nudge on a timeline. Saved on your server.
- Sharing to LRCLIB from Sonara (off by default, administrator switch and permission, never for demo guests): publish a Lyricsfile through LRCLIB's anonymous proof-of-work API, report wrong lyrics. Publishing is permanent, and Sonara says so first.
- An optional automatic sync module (Sonara-Modules, off by default): vocal separation and forced alignment on the server, with a new module permission to hand word timings back. Its drafts go through the editor before they can be shared.

## Phase 29 — Sonara Flow (§49)
A visual automation engine: people build workflows from triggers, conditions, logic, data steps and actions, and Sonara runs them in the background, safely and durably:
- A drag-and-drop editor (canvas, palette, settings built from each step's fields, groups, notes, variables, undo, autosave, validation, test runs that simulate destructive steps) and a simpler rule builder (When → Only if → Then) that saves the same kind of workflow.
- Triggers for every Sonara event (library, acquisition, playback, your own actions, system), schedules, manual runs from track, album, artist and playlist menus, and signed webhooks. Conditions on metadata, audio, files, listening history and context, with nested and/or/not.
- Actions that call Sonara's own services with the same permission checks as doing it by hand: library, discovery, acquisition (authorized sources only), playlists, playback, notifications and system maintenance.
- A durable engine: every step stored, waits and approvals that hold no worker, retries, For Each, Parallel and Merge, sub-workflows, and protection against loops (depth, origin tracking, rate limits, cooldowns, automatic suspension) plus an emergency stop.
- Sharing, run history, approvals, export and import with a review, workflow templates from Open-Sonara/Sonara-Templates through the registry, and module-provided triggers and actions.

## Phase 30 — Desktop app (Windows first)
A desktop music player for Sonara, from [Open-Sonara/Sonara-Desktop](https://github.com/Open-Sonara/Sonara-Desktop): an Electron app that connects to a server by its address and plays from it with an interface of its own (a player, like Spotify's desktop app; library management and administration stay in the web app). It shares the web player's engine, queue sync, Connect and lyrics code.
- Windows first: x64 and Arm installers with automatic updates from GitHub releases. macOS and Linux follow from the same code.
- Home, Search, Your Library, album, artist, playlist and mix pages, the queue, synced lyrics, music videos, Sonara Connect, and downloads that play without a connection to the server.
- Media keys and the system media overlay; a tray icon; taskbar buttons and tray controls.
- Locked down: the window only shows the app's own pages, the session token stays in the main process, links open in the browser, never connecting to a server without the person's click.

## Phase 31 — Sonara Storage (§50)
Music and other media can live on more than the server's own disks, while a recording keeps its identity, playlists, likes and history wherever its file is. Local folders stay the default; everything else is optional.
- Storage locations on this server (including Docker-mounted SMB/CIFS and NFS shares), on S3-compatible services (Amazon S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO, Garage, Google Cloud Storage, any other) and through Sonara modules (official WebDAV, SFTP and Azure Blob adapters). Connection tests and detected capabilities, encrypted credentials with rotation, safe endpoints.
- Remote music libraries: indexed from bucket listings (tags from ranged reads, no full downloads), incremental scans, bucket event notifications; played proxied through Sonara or directly from the bucket with short-lived links; failover to other copies and the cache; nothing is marked missing during an outage.
- A local cache of remote music with policies (frequent, favorites, playlists, artists, albums, recent) and pins.
- Routing rules, migrations (verified, never deleting a source before its copy is checked, with rollback), replication, tiering, integrity checks and archive restores.
- Usage counting with estimated costs, warnings and limits on background work; storage triggers, conditions and actions in Sonara Flow.

## Phase 32 — Lyrics, sound and videos
- Change a song's lyrics from every source it could use, previewed against the playing song, with timing nudges (10 ms, 100 ms, 1 s) and tap-to-offset before confirming; Sync it yourself from the preview.
- The sync editor shows the word being held and a live waveform timeline, and marks can be fixed afterwards.
- Advanced EQ: parametric bands, a response curve editor, EQ preamp and auto gain, saved presets, Equalizer APO import; a person's own EQ per song, replacing or added on top of the default.
- Music videos take over from the playing song without pausing it (crossfaded handoff and back).

## Phase 33 — Completing §48 (recording relationships)
- Duplicate merges keep version types, credits, relationships and reviews; credits keep where they came from; an uploader never becomes the performer; the Inbox and duplicates tell versions, quality variants and masterings apart; one recording can appear on several releases.
- The unreleased type, keywords for custom types and version types from modules; ISRC, MusicBrainz, work and ISWC evidence; text alone never confirms a link; tempo- and pitch-adjusted audio comparison; evidence shown; genre suggestions; source titles.
- A missing originals collection with bulk review; stricter original validation with the earliest, best-known and direct source; links when an original arrives; reverse discovery with ranking, caps and loop guards; administrator defaults and caps; Other Versions grouped by kind.
- Statistics and Rewind credit the performance; new Rewind cards; lyrics sources in a chosen order (lrc.red optional) and retimed suggestions; organization templates filled from credits; Sonara Flow triggers, conditions and actions for recording relationships.

## Phase 34 — Completing §50.21 (hybrid storage, bandwidth and cost protection)
- Network-aware routing (local listeners play local files, remote listeners get a cloud replica), stored streaming variants, lossless-only and remote quality preferences, media keys with 304s, a browser streaming cache and offline copies played from the device.
- Transfer metering per user, device, media, purpose and delivery (direct links as estimates), provider pricing profiles, billing periods, budgets with warnings and an emergency suspension, billed charges, Cloud Usage.
- Transfer allowances with atomic reservations and ordered fallbacks, simultaneous stream limits, rate limits, bounded proxying, protective actions and abnormal usage detection; an optional Cloudflare Worker gateway for strict limits on R2.
- A background transfer manager (bandwidth, jobs, windows, pauses), videos and variants in replication, Sonara Flow nodes and eleven templates for bandwidth and costs.

## Phase 35 — Sonara Collections (§51)
- Collections of what you want complete (discographies, albums and releases, recording sets, versions, videos, rules) with requirements, stored recording matches, album completeness against the edition's tracklist, edition comparison and a Discography view; MusicBrainz and Deezer catalogs within a request budget.
- Monitoring with modes and inheritance (artist, release, profile, library, server), exclusion rules, collection profiles, a batched catalog refresh for new and upcoming releases, optional automatic enrollment and digests.
- Missing recordings shared by every collection, verified arrivals, acquisition through the wishlist and the acquisition engine with previews, priorities and one limiter shared with Flow and Discover.
- The Collections center (overview, matrix, listening modes, sharing, history and milestones, import and export, previewed cleanup, missing videos, Rewind insights), Flow actions and templates, replication with Sonara Storage.
- Downloads that go into a playlist and are split into tracks when they're a whole album or mix.

## Phase 36 — Sonara Quality (§52)
- Technical analysis (loudness, peaks, clipping, effective bit depth, diagnostics), integrity verification at six depths, suspected transcodes from weighted signals and spectrograms; a storage outage is never counted as damage, and nothing in Quality changes audio.
- Quality profiles with ordered tiers, fallback modes, monitoring policies and mastering preferences, eight official profiles, assignments from the server down to a recording, compliance per recording, smart playlist rules.
- Upgrades from authorized sources, other files, duplicates and the Inbox, with identity and mastering checks, a review queue, one quality watchlist with its own search budget, and optional automatic upgrades within the acquisition limiter shared with Collections, Flow and Discover.
- Safe replacement through private staging, verification and a checked backup, replacement strategies, protected backups with retention and previewed cleanup, rollback and the Backup manager.
- Honest stream quality, another version during storage outages, playback quality modes, variants after upgrades, backup-only locations and storage optimization; the overview, upgrade history and exports, and comparing versions with matched loudness and a blind test.
- Collections judge quality apart from ownership; Sonara Flow triggers, actions and ten templates, notifications, reports and Rewind's sound quality.

## Phase 37 — Sonara Watch (§53)
Following and monitoring music in one center, built on the catalog, Collections, Quality, subscriptions and smart playlists Sonara already has. Released in 1.9.0.
- Following and monitoring apart, by catalog identity (artists outside the library too), monitored releases, a monitoring pass with adaptive intervals and per-provider budgets, batched detection through ListenBrainz, Provider status, and automatic monitoring rules with previews.
- Release intelligence: a lifecycle with date precision and confidence, date history and conflicts across catalogs, catalog change events, progressive album completion, release-week retries and regional availability from MusicBrainz release events.
- Monitoring targets with one shared check for everyone: labels, compositions (covers, nightcore, remixes and other versions), credits and collaborations, discovery searches, announcement feeds and module target types; music videos from YouTube channels; external playlists with change history, the wishlist and limited automatic downloads, and public Deezer and TIDAL playlists.
- Upcoming releases, the release calendar, reminders, Watch notifications once per person with a durable summary and quiet hours, and private calendar feeds.
- Release Radar, thirteen generated playlists, the Discovery Inbox with relevance and reasons, and new smart playlist rules.
- The Watch center (overview, monitored artists and releases moved from Collections, activity, release pages, settings), monitoring profiles with precedence and four new official profiles, Sonara Flow actions and templates, Rewind's Watch insights, and Watch data in the export and deletion.

## Phase 38 — Sonara Migration (§54)
Bringing music, playlists, history and settings from other music apps, servers and accounts into Sonara, with a preview that writes nothing, a person's approval, a report and a rollback, over the import, matching, Storage, Collections, Quality, Watch and Flow services Sonara already has. Released in 1.10.0.
- Plans, previews in a rolled-back transaction with a fingerprint, approval, durable jobs in batches with checkpoints, pause, resume, retry and recovery; encrypted credentials, safe uploads and archives, network rules for sources, and permissions that keep personal sources to their owner.
- Sources: Subsonic and OpenSubsonic servers, Plex, Jellyfin (Emby best effort) and Lidarr; Spotify and TIDAL libraries with consent asked when a migration starts; playlist files in every common format, iTunes, Music and MusicBee XML, beets, ListenBrainz, Last.fm and the Spotify, Apple and YouTube Music data exports; folders and storage buckets; module adapters; platforms that can't be read listed with the reason and an alternative.
- Folders adopted where they are (read-only by default), copied, moved or cloud-copied through Sonara Storage, path mappings for every way a path is written, move and rename detection in scans, and estimates of storage, transfer and cost.
- Recording identity with sticky decisions, version-aware reference recordings that fill in when music arrives, metadata policies with history and undo, covers that only get better, and no duplicates on repeated runs.
- Playlists with their order and duplicates, smart playlists translated rule by rule, favorites, ratings and follows in bulk, listening history and play counts without double counting or made-up listening time, imported-history preferences, and coverage notes in Statistics and Rewind.
- The Migration center: a step-by-step wizard, account mapping with claim links, the review queue, measured progress, follow-up automation, imported monitoring and Lidarr quality profiles started only after review, exports and Sonara migration bundles, rollback with a preview, reports, incremental and scheduled synchronization, the cutover checklist, plan templates and Sonara Flow actions.

## Phase 39 — Subsonic apps
Listening in Subsonic and OpenSubsonic apps on phones, desktops and speakers (Symfonium, Amperfy, Feishin, Supersonic, DSub, play:Sub and others) through an OpenSubsonic-compatible API at `/rest`, over the library, playlists, favorites, ratings, history and play queue Sonara already has. Released in 1.11.0.
- App passwords and API keys made only for Subsonic apps, shown once and stored encrypted; never the account password or Sonara API keys. The `subsonic.use` permission, a server switch, token sign-in that older apps need and an administrator can turn off, throttled failed sign-ins and audits.
- Browsing by folders and by tags, album lists, artists with their information, similar artists and top songs, genres, random songs, search (also the empty search apps use to sync offline), cover art, the scan status and starting a scan; each person's content restrictions apply everywhere.
- Streaming and downloads under the website's rules (transcoding to a format and bit rate, starting part-way, storage allowances and protection), stored lyrics with synchronized lines and word timings, and plays reported as Sonara listening history without double counting.
- Playlists, favorites, ratings, bookmarks, what's playing now and the play queue, which is the same queue as Sonara's own players, so listening moves between an app and the website.
- Subsonic apps pages in the settings: a person's app passwords and API keys with the address and username to type, and for administrators the server's switches and everyone's credentials.

## Phase 40 — Sonara Vault (§55)
Backups, versioning and recovery for the whole server, in the Vault center (`/vault`): recovery points on this server and on storage locations, policies, verification, restore tests, selective restore, the recycle bin, revision history and protection before destructive operations. Released in 1.12.0.
- Recovery points of the database (one consistent snapshot while Sonara runs), configuration, the secret key and media, written to every destination of a policy, with files stored once, incremental and differential chains, age encryption with recovery kits, passphrases and offline keys, and a backup before every update.
- Policies with eight official profiles, schedules in their own time zones, restic-style retention with Sonara's own keeps, budgets, 3-2-1 assessments, recovery objectives, verification at eight levels and restore tests into a temporary database.
- The Explorer to browse and compare recovery points, selective restore with conflict policies, previews and undo, the recycle bin with deletion records that keep deleted data deleted after a restore, and revision history for playlists, workflows, settings, profiles and metadata.
- Protected operations: before Sonara deletes or rewrites something, Vault keeps what would be lost, or the operation doesn't run; rollback afterwards.
- Whole-server recovery from the command line without Sonara's database, and recovery mode until an administrator approves going back to normal.
- Reports, notifications with digests, Flow conditions and actions, sixteen automation templates and `vault.*` events for modules.

## Phase 41 — Sonara Time Machine (§56)
Your own listening explored through the years, in the Time Machine center (`/time-machine`), over the listening history Sonara and Migration already keep: past periods and their statistics, a timeline, On This Day, historical soundtracks, sessions, rediscovery, listening eras, taste evolution, life chapters and memories, and historical playlists, library and Rewind. Released in 1.13.0.
- Daily and monthly summaries of each person's history, counted in the background and kept in step with imports, merges, deletions and time zone changes, and coverage on every answer (sources, gaps, pauses, imported totals), so missing history never reads as silence.
- Periods from a day to a decade, seasons, "years ago", eras and life chapters; period statistics, a timeline from years down to a day's hours, On This Day, and listening sessions rebuilt from plays.
- Historical soundtracks with eleven strategies, seeds, frozen snapshots, dynamic playlists and ten presets; the exact recording or a version the person approved, never a collapsed version.
- Forgotten favorites, milestones and first known listens, artist journeys, and missing recordings with the actions a person may take.
- Listening eras found and named from measured listening only, taste evolution across periods, and nostalgia suggestions labelled as suggestions.
- Life chapters and memories with approximate dates, references and private images; exclusions, the export, and deleting Time Machine data so that it stays deleted after a Vault restore.
- Historical playlists and library from Vault's revisions and recovery points, and Historical Rewind for any period up to ten years.
- Sharing with people and roles on the same server, with previews and redactions; a daily run, opt-in notifications with quiet hours, Flow conditions and actions, eleven automation templates and `timemachine.*` events for modules.

## Phase 42 — Sonara Blend (§57)
Playlists made from the music taste of several people on one server, in the Blends center (`/blends`), from what each of them chose to share: taste profiles and musical compatibility, fair playlists that say why each track is there, voting and curating, discoveries, history and Blend Rewind, optional challenges, guests without an account, and extensions from modules. Released in 1.14.0.
- Consent first: eleven switches per Blend, taking part without a name, nothing read before someone agrees and no role or administrator above their choices; nine types, six roles, invitations by name and by link.
- Taste profiles from listening, likes, ratings and version preferences; musical compatibility in ten categories that is about music, not people; what people have in common and what connects different tastes; a taste document to take to another server as a guest.
- Playlists from nine sources in eight modes and seven weightings, with a measured share for everyone, content and sound rules, one version of each song for the group, an explanation for every track, refreshes on a schedule and when people or taste change, and past playlists to keep.
- Votes, vetoes, suggestions, exclusions and curating; discoveries new to everyone, requests and a watchlist for what's missing, and collections of a Blend.
- Statistics, what people found through each other, how a Blend changes, Blend Rewind, the playlist on any day and reconstructions with their coverage, and challenges that are optional and give playback back.
- Guests without an account, covers drawn or designed, notifications with digests, Flow conditions and actions with five templates, `blend:extend` extensions and `blend.*` events for modules, the Vault, the export and deleting what a Blend made of someone.

## Phase 43 — Sonara Insights (§58)
What a person listens to, what the library holds and how the server does, in the Insights center (`/insights`), which takes the place of Statistics: listening, taste and discoveries, the library and its quality, storage, traffic and costs, with dashboards, reports and files of one's own, cards and sharing, and scrobbling. Everyone, administrators included, sees only their own listening. Released in 1.15.0.
- One way to count for Statistics, Rewind, Time Machine and Insights, plays that say on which device, from where and how much was heard, and an explanation behind every number: what it rests on, for how many plays it's known, and what isn't known is never 0.
- Listening over time, heatmaps, sessions, the whole history, rankings in 19 lists, pages for one artist, album or track, taste in plain sentences, discoveries, what became of recommendations, achievements, and up to four periods side by side.
- The library with a completeness score and 22 checks, audio quality, storage with projections, bandwidth, costs kept apart by how they're known, acquisition, automation, devices and the server, each behind the permission that guards it elsewhere.
- Dashboards with 92 ready-made widgets or one's own questions, reports on a schedule, files in six formats and modules' own, filters, and playlists that keep themselves up to date.
- Statistics cards, sharing with people on the server, links without an account, a public profile and cards on other websites, all without private sessions and hidden music and off until someone turns them on; scrobbling to ListenBrainz, compatible servers and Last.fm.
- Deleting chosen plays so that they stay deleted, limits for how long things are kept, weekly checks of the counts, Flow triggers and steps with six templates, `insights:extend` extensions and `insights.*` events for modules, and the Vault.

## Phase 44 — Sonara Visualizer (§59)
Pictures that follow the music, drawn by the browser with Sonara's own engine: in the player, immersive and ambient, on other screens, in streaming software and on lights, with presets, collections, rules and timelines in the Visualizer center (`/visualizer`). Playback always comes first, and every picture is held to at most three flashes a second. Released in 1.16.0.
- One engine without a framework for the website and the desktop app: what the player plays after the equalizer, the server's stored analysis where the browser can't hear the song (iPhone and iPad, embedded players, another device), WebGL 2, Canvas 2D or a lightweight picture, quality per device, a watchdog, and the flash limiter as the last step of every picture.
- 28 presets from layers of every kind (spectrum, waveform, spectrogram, meters, particles, shapes, fluid, shaders, MilkDrop, 3D scenes, covers, text, lyrics, the music video), 15 effects, 12 transitions and colors from eight sources.
- The gallery, a preset editor with layers, mappings to the music, a node graph and shader code, and presets as files: MilkDrop, Butterchurn, Shadertoy and ISF, drawn by Sonara's own renderer, with the original kept.
- Collections that take turns, rules with "Why this one?", timelines for one recording, pictures and silent clips, settings per person and per device.
- Displays on another screen, overlays for streaming software, programs with a key over `/ws/visualizer`, and lights (WLED, Home Assistant, Philips Hue, OpenRGB) that change at most three times a second and go back to how they were.
- Sonara Flow, themes, modules (presets, file readers, module visualizers, `audio.analysis`), templates, the Vault, Insights, Rewind as visuals, and a look of their own for playlists, Collections, Blends, eras and chapters, also one a Blend shares with its members.

## Demo mode
`SONARA_DEMO_MODE` runs a public demo with temporary guest accounts that can't bring content in, take files out or change what other people see.

## After 1.0
Home Assistant, Chromecast/AirPlay, mobile apps (the desktop app is Phase 30; it shows what’s playing in the person’s Discord status, also for the web player, since a web page can’t reach the Discord app itself).
