# Troubleshooting

Start with `docker compose ps` and `docker compose logs -f api worker scheduler gateway`. Every API error includes a `request_id`; search the api logs for it.

## The stack does not start

| Symptom | Cause / fix |
|---------|-------------|
| `Set SONARA_DB_PASSWORD in .env` | Create `.env` from `.env.example` and set the password. |
| `api` stays `starting` / unhealthy | Check `docker compose logs api`. Common causes: database not reachable (wrong password after changing it — the bundled Postgres keeps the password from first start; change it inside Postgres or recreate the `postgres-data` volume), or a failed migration (the log shows the Alembic error). |
| `worker` / `scheduler` log "waiting for migrations" | They wait for the api to migrate the schema. Make sure the api is healthy. If you set `SONARA_AUTO_MIGRATE=false`, run `docker compose run --rm api migrate`. |
| `Refusing to run Sonara as root` | `PUID`/`PGID` is `0`. Use an unprivileged user. |
| Port already in use | Change `SONARA_PORT`. |

## Setup wizard

| Symptom | Fix |
|---------|-----|
| "An administrator has already been created" | Someone (possibly you, in another tab) finished step 1. Sign in with that account to continue. If you lost the password: `docker compose exec api sonara reset-password <username>`. |
| "The setup token is incorrect" | Use the value of `SONARA_SETUP_TOKEN` from your `.env`. |
| "Path is outside the allowed library locations" | Library folders must be inside `/music` (or another `SONARA_LIBRARY_BASES` entry). Mount your music there in `docker-compose.yml`. |
| "directory is not readable by the Sonara process" | The `PUID`/`PGID` user cannot read the folder. Fix permissions on the host or adjust `PUID`/`PGID`. |
| "a managed library must be writable" | Managed libraries need write access for `PUID`/`PGID`, and the mount must not be `:ro`. |

## Sign-in problems

| Symptom | Fix |
|---------|-----|
| "Too many attempts" | Login is rate-limited per username and IP. Wait for the time shown. |
| Logged out immediately / cookies not kept | Behind HTTPS, make sure your proxy sends `X-Forwarded-Proto` and is within `SONARA_TRUSTED_PROXIES`/`SONARA_GATEWAY_TRUSTED_PROXIES`. On plain HTTP with `SONARA_COOKIE_SECURE=true`, browsers drop the cookie — use `auto`. |
| "Missing or invalid CSRF token" | Reload the page. If it persists, clear cookies for the site. |
| All users' IP addresses show the proxy's IP | Add your proxy to `SONARA_GATEWAY_TRUSTED_PROXIES`. |

## System status shows a service as down

*Settings → System status* reports database, Redis, worker and scheduler health.

- **Worker/scheduler down:** check their containers; they publish a heartbeat to Redis every ~20 s.
- **Redis down:** background jobs pause; browsing and streaming continue.

## Resetting

- Reset a password: `docker compose exec api sonara reset-password <username>`.
- Start completely fresh (**deletes all Sonara data, not your music**): `docker compose down -v` and remove `SONARA_DATA_PATH`.

## Getting help

Open an issue with: Sonara version (`/api/v1/system/info`), platform, relevant log lines (secrets are redacted automatically, but double-check), and the `request_id` of failing requests.
