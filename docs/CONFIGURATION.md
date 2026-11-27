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
| `SONARA_MUSIC_PATH` | `./music` | Host folder mounted at `/music`. |
| `SONARA_DATA_PATH` | `./data` | Host folder mounted at `/data`. |
| `SONARA_DOWNLOADS_PATH` | `./downloads` | Host folder mounted at `/downloads`. |
| `SONARA_VERSION` | `latest` | Image tag: `latest`, a version (`0.1.0`) or `edge`. |
| `PUID` / `PGID` | `1000` / `1000` | User/group the server processes run as. `0` is refused. |
| `TZ` | `Etc/UTC` | Time zone (used for schedules such as the maintenance hour). |
| `SONARA_GATEWAY_TRUSTED_PROXIES` | `private_ranges` | Proxies the gateway trusts for `X-Forwarded-*` (Caddy syntax: CIDRs or `private_ranges`). |
| `SONARA_MAX_UPLOAD_SIZE` | `200MB` | Maximum request body size through the gateway. |

### Server (`SONARA_*`, read by api / worker / scheduler)

| Variable | Default | Description |
|----------|---------|-------------|
| `SONARA_DATABASE_URL` | — | Full SQLAlchemy URL (`postgresql+psycopg://user:pass@host:5432/db`). If unset, the `SONARA_DB_*` parts are used. |
| `SONARA_DB_HOST` / `_PORT` / `_USER` / `_PASSWORD` / `_NAME` | `postgres` / `5432` / `sonara` / — / `sonara` | Database connection parts (safe for passwords with special characters). |
| `SONARA_DATABASE_POOL_SIZE` | `10` | Connections per process (plus equal overflow). |
| `SONARA_REDIS_URL` | `redis://redis:6379/0` | Redis/Valkey URL. |
| `SONARA_AUTO_MIGRATE` | `true` | The api applies migrations at startup. When `false`, run `sonara migrate` yourself. |
| `SONARA_LIBRARY_BASES` | `/music` | Comma-separated container paths library roots may live under. The directory browser cannot leave them. |
| `SONARA_DATA_DIR` | `/data` | Base for config, artwork, cache and backups. |
| `SONARA_CONFIG_DIR` / `SONARA_ARTWORK_DIR` / `SONARA_CACHE_DIR` / `SONARA_BACKUP_DIR` | under `SONARA_DATA_DIR` | Override individual locations (e.g. cache on fast disk). |
| `SONARA_DOWNLOADS_DIR` | `/downloads` | Acquisition staging. |
| `SONARA_SECRET_KEY` | auto | ≥ 32 characters. If unset, generated once and stored in `$SONARA_CONFIG_DIR/secret.key`. Changing it invalidates stored third-party credentials. |
| `SONARA_SETUP_TOKEN` | — | Required by the wizard to create the first admin, if set. |
| `SONARA_PUBLIC_URL` | — | External URL (used in links). |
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
| `audio` | Preferred formats (ordered), default streaming quality, transcoding codec and bitrates, storage limit for managed acquisitions. |
| `library` | Organization template for acquired files (default `{album_artist}/{album}/{disc_track} - {title}`), excluded patterns, metadata enrichment providers. Existing files are never reorganized without explicit action. |
| `background` | Scan schedule, filesystem watching, default playlist sync frequency, download concurrency, metadata refresh interval, automatic categorization, maintenance window. |
| `accounts` | Public registration (off by default) and the role given to self-registered users. |
| `matching` | Confidence thresholds for linking imported tracks: `auto_threshold` (default 95) links automatically, `review_threshold` (default 80) proposes a match for review. |
| `acquisition` | Enable/pause acquisition, require approval, destination managed library, file-size and duration limits, minimum free disk space. Only administrator-authorized sources can ever be acquired. |

### Organization template placeholders

`{artist}`, `{album_artist}`, `{album}`, `{year}`, `{disc}`, `{track}`, `{disc_track}` (e.g. `1-03` or `03`), `{genre}`, `{title}`, `{recording_id}`. The template must contain `{title}` and be a relative path; each segment is sanitized for Linux, Windows (SMB) and macOS file systems.
