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
| "Path is outside the allowed library locations" | Library folders must be inside `/data/music` (or another `SONARA_LIBRARY_BASES` entry). Mount your music there in `docker-compose.yml`. |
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

## Library and metadata

- **The first scan after upgrading takes longer.** Sonara now records each file's tags (and genres) separately so it can resolve metadata by precedence. Files scanned before that are re-read once, even by an incremental scan.
- **A genre I deleted came back / a tag is ignored.** Deleting a genre that files are tagged with adds that spelling to the ignored list (shown in `GET /genres` as `ignored`). Remove it with `DELETE /api/v1/genres/aliases/{spelling}` or add it as an alias of another genre.
- **An edit didn't stick after a rescan.** Edited fields are locked and kept; check the field's lock in the editor. Album and artist renames keep the old name as an alias, so files tagged with the old name stay on the renamed album/artist.
- **MusicBrainz enrichment is slow or shows "MusicBrainz is busy".** MusicBrainz allows about one request per second, so a first pass over a large library takes hours; when it answers 503 the worker backs off and retries later. Progress: `GET /api/v1/metadata/enrichment`.
- **A track got the wrong MusicBrainz match.** Pick the right recording in the editor's MusicBrainz tab, or reject the match (it won't be looked up automatically again). Edited fields are locked and never changed by enrichment.
- **Last.fm shows as not configured.** Set `SONARA_LASTFM_API_KEY` for the api and worker and add `lastfm` to the library enrichment providers. "API key is invalid" in the worker log stops Last.fm lookups until the key is fixed.
- **I don't want Sonara to contact MusicBrainz.** Remove `musicbrainz` and `coverartarchive` from the library enrichment providers (or turn enrichment off).
- **A track plays as the original although a lower quality is selected.** The stream response carries `X-Sonara-Transcode-Unavailable: true` when FFmpeg is missing or the transcode failed (see the API log). Lossy files already at or below the selected bitrate are never transcoded; `GET /api/v1/tracks/{id}/stream-info` explains the decision.
- **Other devices never appear in the Connect picker.** A reverse proxy in front of Sonara must pass WebSocket upgrades for `/ws/*`. If the proxy changes the `Host` header, set `SONARA_PUBLIC_URL` to the address in the browser, or the socket is refused as cross-site (the browser console shows a failed `/ws/connect`).
- **Lyrics don't appear.** `GET /api/v1/tracks/{id}/lyrics` shows the state. `lookup: "later"` means LRCLIB found nothing or failed recently (retried after 30 days or a day; editors can force a lookup). `lookup: "disabled"` means `lyrics.lrclib_enabled` is off. LRCLIB matches on title, artist and duration, so fix wrong tags first.
- **Audio analysis says FFmpeg is missing.** The Docker image includes FFmpeg; a manual install needs `ffmpeg` on the worker's PATH. Status: `GET /api/v1/metadata/analysis`.
- **A track was put in the wrong mood or activity.** Dismiss it (review dashboard or the editor), or set the list yourself in the editor, which locks it. Analysis-based moods are estimates; turn them off with `background.auto_categorize`.
- **Duplicates found by sound don't appear.** Fingerprints need `fpcalc` (Chromaprint; included in the Docker image) and audio analysis turned on; identifier-based duplicates (ISRC, MusicBrainz) are found without it. Status: `GET /api/v1/metadata/analysis`.
- **I merged duplicates and want a removed file back.** Files moved on request are in `{SONARA_DATA_DIR}/trash/<date>/<library>/` with their library path; move it back into the library and rescan.
- **Two albums or artists should be one.** Use merge (album or artist page → Merge). Merges can't be undone, so check the selection first.
- **Someone lost their authenticator app.** A recovery code works in place of a code. Without one, an administrator turns two-factor sign-in off for them (Settings → Users, or `DELETE /api/v1/users/{id}/2fa`); they can set it up again afterwards.
- **Single sign-on returns to the sign-in page with an error.** The message names the problem. `provider_misconfigured`: the issuer in Settings → Single sign-on must match the provider's discovery document exactly. `token_rejected`: check the client id, `SONARA_OIDC_CLIENT_SECRET` and that the provider has `<SONARA_PUBLIC_URL>/api/v1/auth/oidc/callback` as a redirect URI (without `SONARA_PUBLIC_URL`, the address the browser used). `no_account`: link the account from Settings → Account first, or allow automatic registration. `expired`: the sign-in took over 10 minutes or was finished in another browser.
- **A webhook stopped sending.** After five failed deliveries in a row it turns itself off and you get an account notification; the last error is shown next to it. Fix the address and turn it back on. Webhooks to a local service need `notifications.allow_private_networks`; this server's own address (localhost) is always refused.
- **A restricted user can't find some music.** Check their content restrictions (Settings → Users → Edit): hidden explicit tracks and library-folder limits apply everywhere for that user, by design.

## Resetting

- Reset a password: `docker compose exec api sonara reset-password <username>`.
- Start completely fresh (**deletes all Sonara data, not your music**): `docker compose down -v` and remove `SONARA_DATA_PATH`.

## Getting help

Open an issue with: Sonara version (`/api/v1/system/info`), platform, relevant log lines (secrets are redacted automatically, but double-check), and the `request_id` of failing requests.
