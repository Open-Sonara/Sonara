# Dependencies and Licenses

Sonara is licensed **AGPL-3.0-or-later**. All dependencies must be compatible. This list covers direct dependencies; transitive dependencies are tracked by the lockfiles (`server/uv.lock`, `web/pnpm-lock.yaml`).

## Server (Python)

| Package | Purpose | License | Phase |
|---------|---------|---------|-------|
| FastAPI | HTTP API framework | MIT | 1 |
| Uvicorn | ASGI server | BSD-3-Clause | 1 |
| SQLAlchemy | ORM / SQL toolkit | MIT | 1 |
| psycopg 3 | PostgreSQL driver | LGPL-3.0 | 1 |
| Alembic | Database migrations | MIT | 1 |
| Pydantic / pydantic-settings | Validation, configuration | MIT | 1 |
| email-validator | Email address validation | Unlicense | 1 |
| argon2-cffi | Argon2id password hashing | MIT | 1 |
| redis-py | Redis/Valkey client | MIT | 1 |
| Celery (+ kombu) | Background task transport | BSD-3-Clause | 1 |
| cryptography | Credential encryption (Fernet, HKDF) | Apache-2.0 / BSD-3-Clause | 1 |
| python-multipart | Form/file uploads | Apache-2.0 | 1 |
| Mutagen | Audio tag reading/writing | GPL-2.0-or-later | 2 |
| Pillow | Artwork validation, thumbnails, color palettes | MIT-CMU (HPND) | 2 |
| yt-dlp (+ yt-dlp-ejs) | Authorized media acquisition provider (run as a subprocess) | Unlicense | 4 |
| deno (PyPI wheel, via `yt-dlp[deno]`) | JavaScript runtime yt-dlp needs for YouTube | MIT | 4 |
| Chromaprint `fpcalc` (Debian `libchromaprint-tools`, run as a subprocess) | Audio fingerprints for duplicate detection | LGPL-2.1 | 6 |
| croniter | Custom cron schedules for subscriptions | MIT | 5 |
| NumPy | Audio analysis (loudness, tempo, key) | BSD-3-Clause | 6 |
| HTTPX | Spotify Web API and OAuth, MusicBrainz and Cover Art Archive clients | BSD-3-Clause | 4 |
| PyJWT (with `cryptography`) | Verifying OpenID Connect ID tokens | MIT | 9 |
| segno | QR codes (SVG) for authenticator-app setup | BSD-3-Clause | 9 |
| defusedxml | Parsing RSS/Atom/podcast feeds and Sonara Migration's uploaded XML exports safely (no external entities or entity expansion) | PSF-2.0 | 23 |
| watchfiles | Filesystem events (inotify, FSEvents, ReadDirectoryChangesW) for the inbox's continuous mode, in the scheduler process | MIT | 27 |
| PyYAML | Reading LRCLIB's Lyricsfile (word-timed lyrics) with a restricted safe loader; already installed through `uvicorn[standard]` | MIT | 28 |
| boto3 (+ botocore, s3transfer) | Sonara Storage: Amazon S3 and S3-compatible providers (R2, B2, Wasabi, MinIO, Garage, Google Cloud Storage's XML API) | Apache-2.0 | 31 |
| ijson | Sonara Migration: streaming large JSON exports (Spotify, Apple, Google Takeout, ListenBrainz) item by item instead of loading them whole | BSD-3-Clause | 38 |
| pyrage (bundles the Rust `age` crate, MIT / Apache-2.0) | Sonara Vault: age encryption of backups (X25519 recipients, scrypt recovery passphrases), streamed; the files it writes are readable by the reference `age` tool | MIT | 40 |
| fpdf2 (brings fonttools, MIT) | Sonara Insights: PDF files of reports, and the direction of right-to-left text in pictures; fonttools reads the fonts in `<data>/fonts` and takes the letters a PDF uses out of them | LGPL-3.0-only | 43 |
| Geist (the files `Geist-Regular.ttf` and `Geist-SemiBold.ttf` in `server/sonara/assets/fonts`, with their license) | The font of pictures and PDF files made on the server | SIL OFL 1.1 | 42, 43 |

Development only: pytest (MIT), pytest-cov (MIT), fakeredis (BSD-3-Clause), ruff (MIT), mypy (MIT), types-defusedxml (Apache-2.0), types-PyYAML (Apache-2.0), moto[server] (Apache-2.0; a local S3 server for the storage tests, nothing contacts AWS), pypdf (BSD-3-Clause; reads back the PDF files the tests make).

## Web (TypeScript)

| Package | Purpose | License |
|---------|---------|---------|
| Next.js, React | UI framework | MIT |
| Tailwind CSS | Styling | MIT |
| Radix UI / shadcn/ui | Accessible primitives / component recipes | MIT |
| cn (shadcn) | Tailwind class-name merging | MIT |
| sonner | Toast notifications | MIT |
| TanStack Query | Server-state management | MIT |
| Zustand | Client state (playback) | MIT |
| lucide-react | Icons | ISC |
| Geist | Font | SIL OFL 1.1 |
| Vitest, Testing Library, Playwright | Testing | MIT / Apache-2.0 |
| @axe-core/playwright | Accessibility checks in end-to-end tests (development only, not shipped) | MPL-2.0 |

## Runtime services and binaries

| Component | Purpose | License |
|-----------|---------|---------|
| PostgreSQL | Database | PostgreSQL License |
| Valkey | Broker, cache, pub/sub (Redis-compatible) | BSD-3-Clause |
| Caddy | Gateway reverse proxy | Apache-2.0 |
| FFmpeg / FFprobe (Debian build) | Transcoding, analysis, technical metadata (Phase 2+) | LGPL-2.1+ / GPL-2.0+ (build-dependent) |
| tini | Container init | MIT |

## External services (all optional)

| Service | Use | Terms |
|---------|-----|-------|
| Spotify Web API | Playlist metadata import (never audio) | Spotify Developer Terms; operator supplies their own app credentials |
| YouTube (via yt-dlp) | Playlist enumeration and acquisition from sources the operator authorizes | Platform terms apply; operator responsibility |
| MusicBrainz / Cover Art Archive | Metadata and artwork | CC0 (core data) / per-image licenses; rate limit 1 req/s with descriptive User-Agent |
| Deezer API | Catalog search and metadata, public playlists, 30-second previews (no account) | Deezer API terms; about 50 requests per 5 s; no full-track streaming or downloads |
| Apple iTunes Search API | Apple Music catalog lookups, artwork and previews (no account) | Apple's terms for the Search API; about 20 requests per minute |
| ListenBrainz (and compatible servers) | Importing a user's public listening history; scrobbling to the accounts people connect | Public listens of the named account without a token; plays are sent with the person's own user token, at most 1 request/s |
| AcoustID | Recognizing unidentified music by fingerprint (compressed fingerprint and duration only, never audio) | Free for non-commercial use with the operator's own application key; 3 requests/s. Paid recognition services are never required |
| LRCLIB | Synced/plain lyrics, cached locally | Free public API, no key; descriptive User-Agent requested; lyrics rights remain with their owners |
| Last.fm | Tags, artist info; scrobbling to the accounts people connect | Last.fm API terms; operator supplies the API key (and its shared secret for scrobbling). Since 1 December 2026 everything but scrobbling needs Last.fm Pro |
