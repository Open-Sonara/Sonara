# Configuration

Sonara has two kinds of configuration:

1. **Environment variables** — deployment facts (paths, database, ports, limits). Set them in `.env` next to `docker-compose.yml`. Changes need `docker compose up -d`.
2. **Server settings** — preferences edited in the UI (*Settings → Server*) and stored in the database. Changes apply immediately.

## Environment variables

### Compose-level (`.env`)

| Variable | Default | Description |
|----------|---------|-------------|
| `SONARA_DB_PASSWORD` | — (**required**) | Password for the bundled PostgreSQL. |
| `SONARA_PORT` | `8080` | Host port of the gateway (UI + API). |
| `SONARA_MUSIC_PATH` | `./music` | Host folder mounted at `/data/music`. |
| `SONARA_DATA_PATH` | `./data` | Host folder mounted at `/data` (config, artwork, cache, backups, downloads, inbox, quarantine). |
| `SONARA_VERSION` | `latest` | Image tag: `latest`, a version (`1.0.0`) or `edge`. |
| `PUID` / `PGID` | `1000` / `1000` | User/group the server processes run as. `0` is refused. |
| `TZ` | `Etc/UTC` | Time zone (used for schedules such as the maintenance hour). |
| `SONARA_GATEWAY_TRUSTED_PROXIES` | `private_ranges` | Proxies the gateway trusts for `X-Forwarded-*` (Caddy syntax: CIDRs or `private_ranges`). |
| `SONARA_MAX_UPLOAD_SIZE` | `200MB` | Maximum request body size through the gateway. Raise it (e.g. `2GB`) to upload larger music videos; the `videos.max_upload_mb` setting applies too. |

### Server (`SONARA_*`, read by api / worker / scheduler)

| Variable | Default | Description |
|----------|---------|-------------|
| `SONARA_DATABASE_URL` | — | Full SQLAlchemy URL (`postgresql+psycopg://user:pass@host:5432/db`). If unset, the `SONARA_DB_*` parts are used. |
| `SONARA_DB_HOST` / `_PORT` / `_USER` / `_PASSWORD` / `_NAME` | `postgres` / `5432` / `sonara` / — / `sonara` | Database connection parts (safe for passwords with special characters). |
| `SONARA_DATABASE_POOL_SIZE` | `10` | Connections per process (plus equal overflow). |
| `SONARA_REDIS_URL` | `redis://redis:6379/0` | Redis/Valkey URL. |
| `SONARA_AUTO_MIGRATE` | `true` | The api applies migrations at startup. When `false`, run `sonara migrate` yourself. |
| `SONARA_LIBRARY_BASES` | `/data/music` | Comma-separated container paths library roots may live under. The directory browser cannot leave them. |
| `SONARA_DATA_DIR` | `/data` | Base for config, artwork, cache and backups. |
| `SONARA_CONFIG_DIR` / `SONARA_ARTWORK_DIR` / `SONARA_CACHE_DIR` / `SONARA_BACKUP_DIR` | under `SONARA_DATA_DIR` | Override individual locations (e.g. cache on fast disk). |
| `SONARA_DOWNLOADS_DIR` / `SONARA_INBOX_DIR` / `SONARA_QUARANTINE_DIR` / `SONARA_VIDEOS_DIR` | under `SONARA_DATA_DIR` | Acquisition staging, the Sonara Inbox, files waiting for review, and music videos. |
| `SONARA_SECRET_KEY` | auto | ≥ 32 characters. If unset, generated once and stored in `$SONARA_CONFIG_DIR/secret.key`. Changing it invalidates stored third-party credentials. |
| `SONARA_SETUP_TOKEN` | — | Required by the wizard to create the first admin, if set. |
| `SONARA_PUBLIC_URL` | — | External URL (used in links, and accepted as a browser origin for the Connect WebSocket when a proxy rewrites the `Host` header). |
| `SONARA_ACOUSTID_API_KEY` | — | Your own AcoustID application key ([register one](https://acoustid.org/new-application)). Lets recognition look unidentified music up on AcoustID (free for non-commercial use). Without it, only Sonara's own fingerprint database is used. |
| `SONARA_LASTFM_API_KEY` | — | Your own Last.fm API key ([create one](https://www.last.fm/api/account/create)). With `lastfm` in the library enrichment providers, Last.fm tags fill in genres and suggest moods. Kept out of the settings API on purpose. |
| `SONARA_MODULE_REGISTRY_URL` | — | Address of a community module directory (`registry.json`); the project's is `https://raw.githubusercontent.com/Open-Sonara/Sonara-Registry/main/registry.json`. Administrators can then browse it and install modules from it in Administration → Modules. Nothing is ever installed or updated automatically. See [MODULES.md](MODULES.md#community-module-directory). |
| `SONARA_MODULE_REGISTRY_PUBLIC_KEY` | — | Ed25519 public key (base64 of the 32 raw bytes, or PEM) that the directory must be signed with (`registry.json.sig`). With it, an unsigned or tampered directory is refused, and modules can be marked official. Without it, the directory is shown as unverified. |
| `SONARA_MAX_TRANSCODES` | `2` | FFmpeg transcodes running at once per API process. When all are busy, listeners get the original file if their browser can play it. |
| `SONARA_OIDC_CLIENT_SECRET` | — | Client secret for single sign-on, if your identity provider gives the client one (confidential client). Leave it unset for public clients, which use PKCE alone. Never stored in the database. |
| `SONARA_MUSICBRAINZ_CONTACT` | project page | Contact (URL or e-mail) included in the User-Agent sent to MusicBrainz and the Cover Art Archive, as their usage policy asks. |
| `SONARA_COOKIE_SECURE` | `auto` | `auto` (HTTPS detected via trusted proxy headers), `true`, `false`. |
| `SONARA_TRUSTED_PROXIES` | private ranges | CIDRs whose `X-Forwarded-For`/`-Proto` headers the API trusts. |
| `SONARA_CORS_ORIGINS` | — | Extra allowed origins (only needed for third-party web clients). |
| `SONARA_SESSION_IDLE_DAYS` | `30` | Sessions expire after this much inactivity. |
| `SONARA_SESSION_ABSOLUTE_DAYS` | `90` | Maximum session lifetime. |
| `SONARA_LOGIN_RATE_LIMIT_PER_USER` | `10` | Failed logins per username per window. |
| `SONARA_LOGIN_RATE_LIMIT_PER_IP` | `20` | Failed logins per IP per window. |
| `SONARA_LOGIN_RATE_LIMIT_WINDOW_S` | `900` | Rate-limit window (seconds). |
| `SONARA_MAX_DOWNLOAD_CONCURRENCY` | `4` | Ceiling for the download concurrency setting. |
| `SONARA_WORKER_CONCURRENCY` | `4` | Celery worker processes. |
| `SONARA_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `SONARA_LOG_FORMAT` | `json` | `json` or `console`. |
| `SONARA_ENVIRONMENT` | `production` | `production`, `development`, `test`. |

## Server settings (UI / API)

Edited in *Settings → Server* or via `PUT /api/v1/settings/{group}`. See [API.md](API.md#settings-administration) for exact fields and limits.

| Group | Highlights |
|-------|-----------|
| `audio` | Preferred formats (ordered), default streaming quality, transcoding (on/off, codec, bitrates, `cache_limit_gb` for the transcode cache, default 10 GB), storage limit for managed acquisitions, and `offline_downloads` (default on: listeners may keep tracks in their browser for offline listening). Transcoding needs FFmpeg (included in the Docker image). |
| `library` | Organization template for acquired files (default `{album_artist}/{album}/{disc_track} - {title}`), excluded patterns, and metadata enrichment: `enabled`, `providers` (`musicbrainz` and `coverartarchive` are on by default; `lastfm` needs `SONARA_LASTFM_API_KEY`), `fetch_artwork`, `prefer_embedded_artwork`. Existing files are never reorganized without explicit action. |
| `background` | Scan schedule, filesystem watching, default playlist sync frequency, download concurrency, metadata refresh interval, automatic categorization, maintenance window. |
| `accounts` | Public registration (off by default) and the role given to self-registered users. |
| `matching` | Confidence thresholds for linking imported tracks: `auto_threshold` (default 95) links automatically, `review_threshold` (default 80) proposes a match for review. |
| `acquisition` | Enable/pause acquisition, require approval, destination managed library, file-size and duration limits, minimum free disk space. Only administrator-authorized sources can ever be acquired. |
| `integrations` | `spotify_client_id` (your Spotify developer app's client ID), optional `spotify_redirect_uri`, and `disabled_providers` (music services that must never be contacted). Edited in *Settings → Integrations*. |
| `analysis` | Local audio analysis: `enabled` (default on; needs FFmpeg, included in the Docker image) and `max_minutes` analyzed per file. CPU only. Automatic mood/activity inference follows `background.auto_categorize`. |
| `metadata` | `precedence`: which source wins for each metadata field after hand-edited (locked) fields — default `authoritative` (identifier-verified provider data), `embedded` (file tags), `enrichment` (provider data found by search), `inferred` (e.g. titles from filenames). Changing it re-resolves the library in the background. Editable with `metadata.edit`. |
| `oidc` | Single sign-on: `enabled`, `provider_name` (button label), `issuer`, `client_id`, `scopes`, `username_claim`, `auto_register` (create accounts on first sign-in, default off) with `default_role`, `link_by_email` (link to an account with the same address when both the provider and Sonara consider it verified, never for administrators or two-factor accounts; default off), `groups_claim` and `allowed_groups`. Register `<SONARA_PUBLIC_URL>/api/v1/auth/oidc/callback` at your provider; the secret goes in `SONARA_OIDC_CLIENT_SECRET`. |
| `backups` | Scheduled backups: `enabled` (default on), `interval` (`daily`/`weekly`), `keep` (default 7), `include_secret_key`, `include_artwork`. See [BACKUPS.md](BACKUPS.md). |
| `maintenance` | `maintenance_mode` with a `message` (only administrators can use Sonara meanwhile), and `check_for_updates` (daily GitHub release check, default off). |
| `notifications` | `webhooks_enabled` (default on) lets users send their notifications to Discord or other services; `allow_private_networks` (default off) also allows `http://` and private-network addresses for services on your own network. Loopback and link-local addresses are always refused. |
| `videos` | Music videos: `enabled`, `auto_match` (search YouTube for official videos of new tracks; default off), `allow_uploads`, `max_upload_mb`, `quota_gb` for local and uploaded videos, `transcode` (convert files browsers can't play, with FFmpeg). Local videos live in `SONARA_VIDEOS_DIR` (default `/data/videos`). Editable with `library.manage`. |
| `inbox` | The Sonara Inbox (off by default): `mode` (continuous, every 5 minutes, hourly, daily, manual), `readiness` (`stable` for `stable_seconds`, or a `marker_name` file), `operation` (`move`, `copy`, `hardlink`, `reflink`; moves across filesystems are copied and verified first), `default_root_id`, routing `rules`, folder `templates` (default and conditional), `identify`, what to do with `unidentified` files and `duplicates`, `quarantine_operation`, `remove_empty_folders`. Editable with `library.manage`. See [API.md](API.md#sonara-inbox--librarymanage). |
| `recognition` | Recognizing unidentified music: `enabled`, `auto_queue` (find unidentified tracks automatically), `acoustid` (allow AcoustID lookups when `SONARA_ACOUSTID_API_KEY` is set), `auto_apply` with `auto_apply_score` (default 0.9). Editable with `metadata.edit`. |
| `duplicates` | `action` for tier 1–2 duplicates (`ask` by default; `keep_both`, `keep_best`, `keep_original`, `keep_smallest`, `prefer_lossless`, `quarantine`, `ignore`), `min_confidence` (default 0.97), `show_related`. Files are never deleted. Editable with `library.manage`. |
| `versions` | Alternative versions and recording relationships: `enabled`, `use_musicbrainz` (read MusicBrainz relationships when enrichment is on), `tempo_detection`, `type_auto_confirm` (0.8), `auto_confirm` (0.9), `review_floor` (0.5), `max_title_group` (30). Editable with `metadata.edit`. See [API.md](API.md#recording-versions-and-relationships-). |
| `compilations` | The compilation importer: `enabled`, `default_mode` (`virtual` or `split`), `min_segment_s`, `silence_noise_db`, `silence_min_ms`. Splitting and silence detection need FFmpeg; virtual tracks don't. Editable with `library.manage`. |
| `discovery` | External discovery: `enabled`, `refresh_hours` (24), `hidden_gem_fans` (50,000), `new_release_days` (30), `originals_enabled`, `originals_per_run` (100). Last.fm suggestions use `SONARA_LASTFM_API_KEY`. Editable with `acquisition.manage`. |
| `lyrics` | `lrclib_enabled` (default on: LRCLIB is free and needs no key), `prefetch` (background lookups, default on), `write_sidecar` (also save fetched synced lyrics as `.lrc` files in managed roots, default off). Editable with `metadata.edit`. |

### Connecting Spotify

Spotify access is metadata only (playlist names and tracks); audio for missing songs comes from YouTube under the authorized-source policy.

1. Sign in at developer.spotify.com and create an app (Web API). Under Spotify's 2026 rules a development-mode app needs its owner to have Premium, and only a few allowed users (5) can connect: add each person's Spotify account under *User Management*.
2. Add the redirect URI Sonara shows in *Settings → Integrations*. It is `{SONARA_PUBLIC_URL}/api/v1/integrations/spotify/callback` when `SONARA_PUBLIC_URL` is `https://…`, otherwise `http://127.0.0.1:8080/api/v1/integrations/spotify/callback` (Spotify only accepts https or loopback addresses). Set `spotify_redirect_uri` if your address differs, e.g. another port.
3. Paste the app's client ID into Sonara. No client secret is needed (PKCE).
4. Each user clicks *Connect Spotify*. If the browser can't open the redirect address (a loopback URI while using Sonara from another device), copy the address of the page that failed to load and paste it into Sonara.

Only playlists you own or collaborate on can be imported or monitored. Tokens are encrypted with `SONARA_SECRET_KEY`; changing the key means users must reconnect.

### Organization template placeholders

`{artist}`, `{album_artist}`, `{album}`, `{year}`, `{disc}`, `{track}`, `{disc_track}` (e.g. `1-03` or `03`), `{genre}`, `{title}`, `{recording_id}`, and the version placeholders `{version_type}` (empty for originals), `{original_artist}`, `{original_title}`, `{performing_artist}`, `{remix_artist}`, `{editor}`, `{composition_id}`. The template must contain `{title}` and be a relative path; each segment is sanitized for Linux, Windows (SMB) and macOS file systems.
