# Sonara API

Base path: **`/api/v1`**. Interactive OpenAPI documentation is generated automatically and served at **`/api/docs`** (Swagger UI) and **`/api/openapi.json`**. This document describes conventions and the contract the web client relies on; the OpenAPI schema is authoritative for field-level detail.

Status legend: ✅ implemented · 🗓️ planned (phase noted).

---

## Conventions

### Authentication

| Client | Mechanism |
|--------|-----------|
| Browser | `sonara_session` cookie (`HttpOnly`, `SameSite=Lax`, `Secure` on HTTPS) set by login/registration/setup. |
| API clients | `Authorization: Bearer <session token>` (token returned once in `token` when `"issue_token": true` is sent at login). |

**CSRF.** Cookie-authenticated requests using `POST`, `PUT`, `PATCH` or `DELETE` must include `X-CSRF-Token` with the session's CSRF token. The token is returned as `csrf_token` by login, registration, setup-admin, refresh and `GET /auth/me`, and is also set in the readable `sonara_csrf` cookie. Bearer-authenticated requests are exempt. Failure → `403 csrf_failed`.

### Requests and responses

- JSON bodies (`Content-Type: application/json`), UTF-8.
- Timestamps: ISO-8601 UTC, e.g. `2026-11-27T18:04:05.123Z`.
- IDs: UUID strings.
- Every response carries `X-Request-ID`.

### Pagination

Cursor-based. Request: `?limit=50&cursor=<opaque>` (`limit` 1–200, default 50). Response:

```json
{ "items": [ ... ], "next_cursor": "eyJr..." }
```

`next_cursor` is `null` on the last page.

### Errors

```json
{
  "error": {
    "code": "validation_error",
    "message": "username: must be 3-32 characters",
    "details": { "fields": { "username": ["must be 3-32 characters"] } },
    "request_id": "01JD..."
  }
}
```

| HTTP | `code` | Meaning |
|------|--------|---------|
| 400 | `bad_request` | Malformed request. |
| 400 | `path_not_allowed` | Path outside the allowed library bases or otherwise unsafe. |
| 401 | `unauthenticated` | No valid session. |
| 401 | `invalid_credentials` | Wrong username or password. |
| 403 | `forbidden` | Authenticated but lacking permission. |
| 403 | `csrf_failed` | Missing/incorrect `X-CSRF-Token`. |
| 403 | `account_disabled` | Account is disabled. |
| 403 | `registration_closed` | Public registration disabled and no valid invite. |
| 403 | `demo_restricted` | Demo mode: guests can't use this feature; `details.feature` is one of the `restricted` keys of `GET /auth/demo`. |
| 404 | `not_found` | Resource does not exist or is not visible to the caller. |
| 409 | `conflict` | Uniqueness or state conflict (e.g. username taken). |
| 409 | `setup_already_completed` | Setup endpoint called after setup. |
| 409 | `setup_admin_exists` | First administrator already created. |
| 409 | `test_required` | Storage: a location can only be enabled within 24 hours of a passing connection test. |
| 409 | `media_archived` | Storage: the file is in archive storage and must be restored first; `details.reason` is `archived`. |
| 409 | `not_supported` | Storage: the provider or location can't do this (no buckets, no temporary links, no restore…). |
| 404, 409, 412, 422, 502, 503 | `storage_*` | Storage errors: `storage_object_not_found` (404), `storage_object_archived`, `storage_quota_exceeded`, `storage_read_only` (409), `storage_precondition_failed` (412), `storage_invalid_key`, `storage_endpoint_not_allowed` (422), `storage_access_denied`, `storage_checksum_mismatch`, `storage_error` (502), `storage_unavailable` (503). Messages never contain credentials. |
| 422 | `validation_error` | Body/query failed validation; `details.fields` maps field → messages. |
| 429 | `rate_limited` | Too many attempts; `Retry-After` header set. |
| 500 | `internal_error` | Unexpected error (logged with request id). |
| 503 | `service_unavailable` | A dependency (database, Redis) is unavailable. |
| 503 | `media_unavailable` | Storage: no copy of the file can be read right now; `details.reason` is `unavailable`, `missing` or `budget` (a download limit). A provider outage is never reported as `missing`. |

On `/api/v1/storage/*` routes, `422 validation_error` never repeats what was sent: messages are fixed phrases ("is required", "is too long"), and field names that aren't plain identifiers show as `*`, because request bodies can hold credentials.

### Deprecated endpoints

Within `/api/v1` changes are additive. When an endpoint is deprecated (announced in the CHANGELOG, kept for at least two minor releases and six months), its successful answers carry `Deprecation: @<unix time>` (RFC 9745), `Sunset: <HTTP date>` (RFC 8594) once the removal date is known, and `Link: <…>; rel="deprecation"` pointing at the announcement; OpenAPI marks it `deprecated`. Routes opt in with the `sonara.api.deprecation.deprecated(since=…, sunset=…, link=…)` dependency. No endpoint is deprecated today.

---

## Health and system

### `GET /health` ✅
Liveness. No authentication, no dependency checks. → `200 {"status": "ok"}`

### `GET /health/ready` ✅
Readiness: database and Redis reachable, migrations applied. → `200 {"status":"ok","checks":{"database":"ok","redis":"ok","migrations":"ok"}}` or `503` with failing checks.

### `GET /system/info` ✅ (public)
```json
{
  "name": "Sonara",
  "version": "1.0.0",
  "api_version": "v1",
  "setup_completed": true,
  "registration_open": false,
  "demo_mode": false,
  "server_time": "2026-11-27T18:04:05Z",
  "maintenance": { "enabled": false, "message": "" }
}
```

### `GET /system/status` ✅ (permission `system.view`)
```json
{
  "version": "1.0.0",
  "started_at": "2026-11-27T17:00:00Z",
  "services": {
    "database":  { "status": "ok", "latency_ms": 1.2, "detail": "PostgreSQL 17.6" },
    "redis":     { "status": "ok", "latency_ms": 0.4, "detail": null },
    "worker":    { "status": "ok", "last_heartbeat_at": "2026-11-27T18:04:00Z", "detail": null },
    "scheduler": { "status": "down", "last_heartbeat_at": null, "detail": "No heartbeat received" }
  },
  "storage": [
    { "label": "Data", "path": "/data", "total_bytes": 1000, "free_bytes": 500, "used_bytes": 500 }
  ]
}
```
`status` ∈ `ok` | `degraded` | `down`.

### `GET /integrations` ✅ (authenticated)
Registry of optional integrations and whether they are usable in this build.
```json
{ "items": [
  { "id": "spotify", "name": "Spotify", "description": "Import and monitor your Spotify playlists (metadata only)…",
    "available": true, "available_in": null, "configured": false, "status": "not_configured" },
  { "id": "musicbrainz", "name": "MusicBrainz", "description": "Identify recordings and enrich metadata…",
    "available": false, "available_in": "Phase 6", "configured": false, "status": "unavailable" }
] }
```
`status` ∈ `unavailable` (not in this build; `available_in` names the phase) | `not_configured` | `configured` | `error`. Spotify is `configured` once an administrator has saved a client ID in the `integrations` settings group.

---

## Setup (first run)

### `GET /setup/status` ✅ (public)
```json
{
  "completed": false,
  "admin_exists": false,
  "requires_setup_token": false,
  "steps": { "admin": false, "library": false, "audio": false, "integrations": false, "background": false }
}
```
`steps.*` become `true` once the corresponding step has been saved at least once (`library` = at least one library root exists).

### `POST /setup/admin` ✅ (public, only while no administrator exists)
Body: `{ "username": "zoey", "password": "…", "display_name": "Zoey", "email": null, "setup_token": null }`
→ `201` [Session response](#session-response) + cookies. Errors: `409 setup_admin_exists`, `403 forbidden` (bad setup token), `422`.

Password policy: 10–256 characters; must not equal the username.

### `GET /setup/summary` ✅ (permission `system.manage`)
```json
{
  "library_roots": [ LibraryRoot ],
  "settings": { "audio": {…}, "library": {…}, "background": {…}, "accounts": {…} },
  "integrations": [ Integration ],
  "services": { "database": {…}, "redis": {…}, "worker": {…}, "scheduler": {…} }
}
```

### `POST /setup/integrations/ack` ✅ (permission `system.manage`)
Marks the integrations step as reviewed. → `204`.

### `POST /setup/complete` ✅ (permission `system.manage`)
Marks setup complete. Requires an administrator (always true when called). Library roots are optional (a server can start empty). → `200` setup summary. `409 setup_already_completed` if already done.

---

## Authentication

### Session response
Returned by login (and its second step), register, refresh, setup-admin and `POST /auth/demo`:
```json
{
  "user": User,
  "preferences": Preferences,
  "csrf_token": "b64…",
  "session": { "id": "uuid", "expires_at": "2027-02-25T…Z" },
  "token": null,
  "features": { "offline_downloads": true, "webhooks": true, "single_sign_on": false, "demo": null }
}
```
`token` is only populated when the request body included `"issue_token": true` (API clients). `features` is the same object as in `GET /auth/me`, so a client knows at once whether it's a demo guest.

### `User`
```json
{
  "id": "uuid",
  "username": "zoey",
  "display_name": "Zoey",
  "email": null,
  "is_active": true,
  "roles": ["admin"],
  "permissions": ["library.view", "library.scan", "…"],
  "history_enabled": true,
  "email_verified": false,
  "two_factor_enabled": false,
  "password_set": true,
  "restrictions": { "hide_explicit": false, "library_root_ids": [] },
  "created_at": "…",
  "last_login_at": "…"
}
```
`password_set` is false for accounts created through single sign-on that never set a password. `email_verified` is true when an administrator set the address (or a matching invitation or identity provider did), and false after the user changes it themselves.

### `Preferences`
```json
{
  "theme": "dark",
  "accent_color": null,
  "streaming_quality": "original",
  "custom_bitrate_kbps": null,
  "preferences": {}
}
```
`theme` ∈ `dark` | `light` | `system`. `accent_color` is `#rrggbb` or `null` (use the theme default). `streaming_quality` ∈ `original` | `high` | `standard` | `data_saver` | `custom` (`custom_bitrate_kbps` 32–512 required when custom; streams snap it to the nearest of 64, 96, 128, 160, 192, 256 or 320 kbps). `preferences` is a free-form object (≤ 16 KB) for UI state. Its `playback.eq` (the default equalizer, Phase 32) is checked like the other equalizer data: see [Equalizer](#equalizer--librarystream).

### `POST /auth/login` ✅
Body: `{ "username": "zoey", "password": "…", "remember": true, "issue_token": false }`. `username` also accepts the email address. `remember: false` makes the cookie a browser-session cookie (server-side expiry still applies).
→ `200` session response + cookies. Errors: `401 invalid_credentials`, `403 account_disabled`, `429 rate_limited`.

When the account has two-factor sign-in on, a correct password returns `401 two_factor_required` with `details: { challenge, methods: ["totp", "recovery"], expires_in: 300 }` and no session yet.

### `POST /auth/login/2fa` ✅
Body `{ "challenge": "…", "code": "123456" }`: a code from the authenticator app, or one of the recovery codes (case and dashes don't matter). → `200` session response, with `remember` and `issue_token` taken from the login request. A code can't be used twice, and a recovery code works once (the user gets an `account` notification with the number left). A wrong code answers `401 invalid_code` (try again); an expired, used or closed challenge answers `401 challenge_expired` (start again with the password). The challenge is single-use, expires after 5 minutes and closes after 5 wrong codes; codes are also limited to 10 attempts per user per 15 minutes (`429`).

### Two-factor sign-in ✅
Optional, per user, with any authenticator app (TOTP: SHA-1, 6 digits, 30 s, one step of clock drift either way).
- `GET /auth/2fa` → `{ enabled, enabled_at, recovery_codes_left, available }`. `available` is false for accounts without a password (single sign-on only): their identity provider handles a second factor.
- `POST /auth/2fa/setup` body `{ password }` → `{ secret, otpauth_url, qr_svg }`. `qr_svg` is an SVG QR code of `otpauth_url` to scan; `secret` is for typing in by hand. Nothing changes until it's confirmed. `409` if it's already on.
- `POST /auth/2fa/enable` body `{ code }` → `{ recovery_codes: [10] }`, shown only now. Turns it on, signs out your other sessions and sends an `account` notification.
- `POST /auth/2fa/disable` body `{ password, code }` → `204` (the code may be a recovery code).
- `POST /auth/2fa/recovery-codes` body `{ password }` → `{ recovery_codes }`: ten new codes; the old ones stop working.
- `DELETE /users/{id}/2fa` (`users.manage`) → `204`: an administrator turns it off for someone who lost their phone and recovery codes; the user is notified.

### Single sign-on (OpenID Connect) ✅
Optional sign-in through an identity provider such as Authentik, Authelia, Keycloak, Zitadel or Google, configured in the `oidc` settings group. Register `<SONARA_PUBLIC_URL>/api/v1/auth/oidc/callback` as the redirect URI (without `SONARA_PUBLIC_URL` the address the browser used is assumed).
- `GET /auth/oidc` (public) → `{ enabled, provider_name }` for the sign-in page's button.
- `GET /auth/oidc/start?next=/path` (public, a browser navigation) → `303` to the provider. Authorization code flow with PKCE (`S256`) and a nonce; the single-use `state` lives 10 minutes and is bound to this browser by an `HttpOnly` `sonara_oidc` cookie.
- `GET /auth/oidc/callback` (from the provider) → `303` to `next` (same-site paths only, `/` otherwise) with session cookies, or to `/login?error=<code>`. Codes: `disabled`, `expired` (unknown or reused state, or a different browser), `denied`, `provider_unreachable`, `provider_misconfigured`, `token_rejected`, `invalid_token`, `not_allowed` (not in `allowed_groups`), `no_account`, `already_linked`, `account_disabled`.
  - The ID token must be signed with an asymmetric algorithm (RS*, PS*, ES*, EdDSA) by a key from the provider's JWKS (re-fetched once for an unknown key), and have the configured issuer, this client as audience (`azp` when there are several), a valid `exp`/`iat` (60 s leeway) and the nonce. Missing claims are filled from the userinfo endpoint when its `sub` matches.
  - Accounts are found by the provider's issuer and subject. Otherwise, with `link_by_email`, a **verified** e-mail address links to the Sonara account with that address, but only when that account's address is verified on the Sonara side too (`email_verified`: set by an administrator, a matching invitation or the provider) and the account is neither an administrator (`system.manage` or `users.manage`) nor using two-factor sign-in; the link is audited and the user notified; with `auto_register`, a new account is created (username from `username_claim`, made unique; display name from `name`; role `default_role`; no password: `password_set: false`). Otherwise the sign-in is refused (`no_account`).
  - Sonara's own two-factor step is skipped: the identity provider is responsible for it.
- `POST /auth/oidc/link` (signed in) → `{ url }`: open it in the same browser to link your provider account to this Sonara account; the callback then returns to `/settings/account?linked=1`.
- `GET /me/identities` → `{ items: [{ id, provider, issuer, email, created_at, last_login_at }] }` · `DELETE /me/identities/{id}` → `204`, or `409` when it's the only way into an account without a password.
- `POST /auth/password` accepts a missing `current_password` for accounts without a password, so they can set one.

### `POST /auth/logout` ✅
Revokes the current session, clears cookies. → `204`. A demo guest that signs out is deleted right away, with everything it created.

### `POST /auth/refresh` ✅
Rotates the session token (old token invalid immediately). → `200` session response.

### `GET /auth/me` ✅
→ `200 { "user": User, "preferences": Preferences, "csrf_token": "…", "session": {…}, "features": { "offline_downloads", "webhooks", "single_sign_on", "demo" } }` or `401 unauthenticated`. `features` are the server-wide switches the client needs (`audio.offline_downloads`, `notifications.webhooks_enabled`, single sign-on configured). `demo` is `null` unless demo mode is on; then `{ "guest": true, "expires_at": "…", "guest_hours": 3, "restricted": { "<feature>": "<description>" }, "playlist": { "id", "name" } | null }` (`guest: false`, `expires_at: null` and an empty `restricted` for the operator's own accounts). `offline_downloads` is `false` for guests.

### `GET /auth/sessions` ✅
→ `{ "items": [ { "id", "user_agent", "ip_address", "created_at", "last_seen_at", "expires_at", "current": true } ] }`

### `DELETE /auth/sessions/{id}` ✅
Revoke one of your own sessions. → `204`.

### `POST /auth/password` ✅
Body `{ "current_password": "…", "new_password": "…" }` → `204`. Revokes all other sessions.

### `GET /auth/invites/{token}` ✅ (public)
→ `{ "valid": true, "role": "user", "email": null, "expires_at": "…" }` (`valid: false` with other fields null for unknown/expired/used tokens).

### `POST /auth/register` ✅ (public)
Body `{ "username", "password", "display_name": null, "email": null, "invite_token": null }`. Allowed when public registration is enabled (`accounts.public_registration`) or a valid invite is supplied; in demo mode only with an invite. → `201` session response. Errors: `403 registration_closed`, `409 conflict`, `422`, `429`.

### Demo mode ✅ (`SONARA_DEMO_MODE`)
A public demo server: visitors try Sonara without an account. Each visitor gets a temporary guest account (`users.kind = "demo"`, role `demo` with `library.view`, `library.stream`, `playlists.create`, `imports.create`); after `SONARA_DEMO_GUEST_HOURS` (default 3) the guest and everything it created are deleted (checked every ten minutes, and at once when it signs out). Guests are never listed to anyone, and nobody is listed to guests. The operator's own accounts are ordinary accounts. Public registration is closed while demo mode is on.

- `GET /auth/demo` (public) → `{ "enabled": true, "guest_hours": 3, "restricted": { "<feature>": "<description>" } }` (`enabled: false`, `guest_hours: null`, `restricted: {}` when off).
- `POST /auth/demo` (public) → `201` session response for a new guest (session and cookies end when the guest does). `404` when demo mode is off; `429` after `SONARA_DEMO_GUESTS_PER_IP` new guests from one address in an hour; `503 service_unavailable` when `SONARA_DEMO_MAX_GUESTS` guests exist.

What guests can't do answers `403 demo_restricted` with `details.feature`:

| Feature | Refused for guests |
|---------|--------------------|
| `uploads` | `PUT /playlists/{id}/artwork` |
| `file_downloads` | Offline downloads (`features.offline_downloads` is false); playlist exports use stream addresses instead of file paths |
| `acquisition` | `POST /imports/{id}/find`, `POST /me/wishlist/{id}/find-source` (download requests need `acquisition.request`, which guests don't have) |
| `outbound` | `POST/PATCH /subscriptions`, `POST /subscriptions/{id}/sync`, `POST /imports/youtube`, feed links in `POST /integrations/resolve` and `/integrations/import`, `POST/PATCH /me/webhooks` and `…/test`, `POST/PATCH /me/event-webhooks` and `…/test` |
| `public_sharing` | Playlists other than `private` (create, update, smart playlists), `PUT /playlists/{id}/members/{user}`, `POST/PATCH /me/widgets`, widget templates, `PUT /me/public-profile` |
| `account` | `POST /auth/password`, two-step sign-in setup, `POST /auth/oidc/link`, changing the email in `PATCH /me`, `POST /me/api-keys`, Spotify and TIDAL account linking (`…/authorize`, `…/complete`) |
| `paid_services` | `POST /recognition/listen` uses recognition modules only (refused when there are none) |
| `shared_changes` | `POST /tracks/{id}/lyrics/fetch`, `POST /tracks/{id}/original/search`, `POST /tracks/{id}/original/lookup`, `POST /compilations/{id}/process`, `POST /compilations/{id}/materialize` |
| `automations` | Sonara Flow: every write and run under `/flow` (guests also lack `flow.use`) |

**The demo playlist** (`SONARA_DEMO_PLAYLIST`, at most `SONARA_DEMO_PLAYLIST_MAX_TRACKS` tracks): with the guest cleanup, every ten minutes, Sonara makes sure the first administrator is subscribed to that link (a YouTube playlist or channel, a Jamendo, Internet Archive or SoundCloud playlist, or a feed; not Spotify) with automatic downloads, that downloads are authorized from that playlist only, and that its playlist is visible to everyone. Once the first sync knows the source's title, the playlist is named after it. `features.demo.playlist` is then `{ id, name }` for everyone (the web app links to it from the guest banner); administrators also get `features.demo.playlist_status` (`{ state: off | waiting | error | ready, message?, playlist_id?, name? }`).

Matches confirmed in a guest's imports aren't remembered as library-wide service links. Guests' Rewind challenges are deleted with them. Administration needs permissions guests don't have.

---

## Current user

### `PATCH /me` ✅
Body (all optional): `{ "display_name", "email", "history_enabled" }` → `200 User`.

### `GET /me/preferences` ✅ · `PUT /me/preferences` ✅
Full `Preferences` object in and out. `timezone` (an IANA name such as `Europe/Berlin`, or `null` for UTC) is used for Rewind periods computed on the server; it is left unchanged when the field isn't sent. `422` for an unknown zone. `preferences.rewind.show_personality: false` hides the Rewind listening personality (see [Rewind](#sonara-rewind--librarystream)). Inside `preferences`, the keys other endpoints manage (`modules`, set by `PUT /me/module-sharing`, and `recent_searches`) are kept as they are and ignored when sent, so a save from an older copy can't undo them. A `preferences.playback` sent without `eq` keeps the stored `eq` when its `eq_gains` are the stored ones (a player from before Phase 32 changed another setting); different `eq_gains` replace it (that player's 10-band EQ was changed).

Phase 34: `streaming_quality` also takes `lossless`; `custom_codec` (`opus` | `aac` | `mp3` | null) is custom quality's codec; `remote_streaming_quality` (any quality, or `null` for "the same as `streaming_quality`"), `remote_custom_bitrate_kbps` (required when it's `custom`) and `remote_custom_codec` apply on remote connections (see `storage_streaming.local_networks`). Older clients that send the whole object without these fields keep what's stored. `preferences.playback.preload_next` (`auto` | `always` | `off`, a web player setting) says whether the web player buffers the next track ahead.

Phase 36 (Sonara Quality): `preferences.playback.quality_mode` is the playback mode, one of `original` (original only: never reduced, never another asset), `highest_compatible` (the original whenever the client can play it), `balanced` (`high` on local connections, `standard` on remote ones), `data_saver`, `automatic` (the original on local connections, `standard` on remote ones, `data_saver` when the client says its connection is metered) or `custom` (the default: `streaming_quality` and `remote_streaming_quality`, exactly as before). A mode other than `custom` stands in for the user's own qualities; a device's override and a quality asked for in the request still win, and an allowance can still lower it. It applies at track boundaries (each track is one stream request); measured-throughput adaptive streaming (HLS/DASH or a client heuristic) isn't built. `preferences.playback.alternate_assets` (`true` by default) lets another asset of a recording play when every copy of the preferred one is unreachable (never in `original`). `422` for an unknown mode or a non-boolean switch. A `preferences.playback` sent without them keeps the stored ones (a player from before 1.8.0 changed another setting).

---

## Users and roles (administration)

### `GET /roles` ✅ (`users.manage`)
→ `{ "items": [ { "code": "admin", "name": "Administrator", "description": "…", "permissions": ["…"] } ] }`

### `GET /users` ✅ (`users.manage`)
Query: `q` (matches username/display name/email), `limit`, `cursor`. → paginated `User`.

### `POST /users` ✅ (`users.manage`)
Body `{ "username", "password", "display_name": null, "email": null, "roles": ["user"] }` → `201 User`.

### `GET /users/{id}` ✅ · `PATCH /users/{id}` ✅ (`users.manage`)
PATCH body (all optional): `{ "display_name", "email", "is_active", "roles", "password", "restrictions" }`. Disabling a user or changing their password revokes their sessions. You cannot remove the last active administrator or disable yourself.

**Content restrictions** (`restrictions: { hide_explicit, library_root_ids }`) limit what a user can see and play: `hide_explicit` hides tracks tagged explicit (tracks without the tag stay visible), and a non-empty `library_root_ids` limits them to those library folders. They're enforced on the server for every request the user makes: browsing, search and suggestions, album and artist pages (shown when at least one of their tracks is allowed), playlists (hidden tracks' slots are left out), the queue, streaming, lyrics, listening events, statistics, recommendations and radio. Hidden items answer `404`. Unknown folder ids return `422`. Changes are audited (`user.restrictions`).

### `DELETE /users/{id}` ✅ (`users.manage`)
→ `204`. Cannot delete yourself or the last administrator.

### `POST /users/{id}/revoke-sessions` ✅ (`users.manage`)
→ `204`.

### Invites ✅ (`users.manage`)
- `GET /invites` → `{ "items": [ Invite ] }` where `Invite = { id, role, email, created_by: {id, username} | null, created_at, expires_at, used_at, used_by: {id, username} | null, revoked_at, status }`, `status` ∈ `pending` | `used` | `expired` | `revoked`.
- `POST /invites` body `{ "role": "user", "email": null, "expires_in_hours": 72 }` (1–720) → `201 { "invite": Invite, "token": "…", "path": "/register?invite=…" }`. The token is shown once.
- `DELETE /invites/{id}` → `204` (revokes).

---

## Settings (administration)

### `GET /settings` ✅ (`system.manage`)
→ `{ "audio": AudioSettings, "library": LibrarySettings, "background": BackgroundSettings, "accounts": AccountSettings, "matching": MatchingSettings, "acquisition": AcquisitionSettings, "integrations": IntegrationSettings, "metadata": MetadataSettings, "analysis": AnalysisSettings }`

### `GET /settings/limits` ✅ (`system.manage`)
Read-only deployment ceilings from the environment: `{ "max_download_concurrency": 4, "worker_concurrency": 4 }`.

### `GET /settings/service-keys` ✅ · `PUT /settings/service-keys` ✅ (`system.manage`)
API keys for other services, set in Settings → Integrations → API keys: `lastfm` (`lastfm_api_key`), `acoustid` (`acoustid_api_key`), `audd` (`audd_api_token`), `acrcloud` (`acrcloud_host`, `acrcloud_access_key`, `acrcloud_access_secret`), `jamendo` (`jamendo_client_id`), `tidal` (`tidal_client_id`, `tidal_client_secret`, optional `tidal_country`), `soundcloud` (`soundcloud_client_id`, `soundcloud_client_secret`), `musicbrainz` (optional `musicbrainz_contact`) and `oidc` (optional `oidc_client_secret`). Each key's environment variable (`SONARA_` + the name upper-cased) still works and wins; such a key can't be changed here.

GET → `{ "services": [ { "id": "tidal", "name": "TIDAL", "description": "…", "url": "https://developer.tidal.com/dashboard" | null, "configured": false, "fields": [ { "name": "tidal_client_id", "label": "Client ID", "secret": false, "required": true, "env": "SONARA_TIDAL_CLIENT_ID", "source": "settings" | "environment" | null, "value": "abc" | null, "hint": null, "placeholder": null, "max_length": 100, "error": null } ] } ] }`. `configured`: every required key has a value (a service with none required: any key). Secrets (`secret: true`) are write-only: `value` is always null. `error` says when a saved secret can't be decrypted any more (Sonara's secret key changed), so it must be entered again.

PUT `{ "values": { "tidal_client_id": "abc", "tidal_country": "gb", "audd_api_token": null } }` saves the listed keys only; `null` or `""` removes a saved key. Values are trimmed (`acrcloud_host` lower-cased, `tidal_country` upper-cased) and checked; 422 field errors are keyed `values.<name>` (unknown names, environment-set keys, length, format). Answers like GET. The audit log records `settings.service_keys` with the changed names, never values. Saved secrets are encrypted (Fernet, from Sonara's secret key) in `system_settings` (`service_keys`); other processes see a change within 15 seconds; changing TIDAL's or SoundCloud's app credentials drops the access token fetched with the old ones.

### `GET /settings/{group}` ✅ · `PUT /settings/{group}` ✅ (`system.manage`)
PUT takes the full group object; unknown keys are rejected; the stored, normalized object is returned.

**AudioSettings**
```json
{
  "preferred_formats": ["flac", "opus", "m4a", "mp3"],
  "default_streaming_quality": "original",
  "transcoding": { "enabled": true, "codec": "opus", "high_kbps": 256, "standard_kbps": 160, "data_saver_kbps": 64, "cache_limit_gb": 10 },
  "storage_limit_gb": null,
  "offline_downloads": true
}
```
Formats ⊆ `flac, alac, wav, opus, ogg, m4a, aac, mp3`. Codec ∈ `opus`, `aac`, `mp3`. Bitrates 32–512 with `data_saver ≤ standard ≤ high`. `storage_limit_gb` null = unlimited (applies to managed acquisitions). `transcoding.cache_limit_gb` (1–10000) caps the transcode cache, trimmed hourly. With `transcoding.enabled` false, originals are always sent. `offline_downloads` lets the web app keep tracks in the browser for offline listening.

**LibrarySettings**
```json
{
  "organization_template": "{album_artist}/{album}/{disc_track} - {title}",
  "excluded_patterns": ["**/.*", "**/@eaDir/**", "**/#recycle/**"],
  "enrichment": { "enabled": true, "providers": ["embedded", "musicbrainz", "coverartarchive"], "fetch_artwork": true, "prefer_embedded_artwork": true }
}
```
Template placeholders: `{artist}`, `{album_artist}`, `{album}`, `{year}`, `{disc}`, `{track}`, `{disc_track}`, `{genre}`, `{title}`, `{recording_id}`, and the version placeholders (see [Recording versions](#recording-versions-and-relationships-)). The template must contain `{title}` and must not contain `..` or absolute paths. Templates apply only to files Sonara acquires; existing files are never reorganized without explicit action.

`version_templates` (Phase 33, default `{}`) gives version types folders of their own: `{ "<version type slug>": "<template>" }`, e.g. `{ "nightcore": "{original_artist}/Nightcore/{title}" }`. Each template is checked like `organization_template`; an empty one is dropped; a slug must be lower-case letters, digits and `_` (at most 50 entries). The template of a track's main version type (the most specific of its confirmed types, nightcore before remastered) is used for organizing, downloads and the Inbox instead of the library's template (or a library folder's own); originals and versions without one keep it. Nothing moves until a file is organized (the Flow action, whose dry run names the new place).

**BackgroundSettings**
```json
{
  "scan_enabled": true,
  "scan_interval_minutes": 360,
  "watch_filesystem": false,
  "playlist_sync_default": "daily",
  "download_concurrency": 2,
  "metadata_refresh_days": 30,
  "auto_categorize": true,
  "maintenance_enabled": true,
  "maintenance_hour": 4
}
```
`playlist_sync_default` ∈ `hourly`, `every_6_hours`, `every_12_hours`, `daily`, `weekly`, `manual`. `download_concurrency` 1–`SONARA_MAX_DOWNLOAD_CONCURRENCY`. `scan_interval_minutes` 15–10080. `maintenance_hour` 0–23 (server time zone).

**AccountSettings**
```json
{ "public_registration": false, "default_role": "user" }
```
`default_role` ∈ `user`, `restricted`.

**MetadataSettings** (`metadata`; editable with `metadata.edit`)
```json
{ "precedence": ["authoritative", "embedded", "enrichment", "inferred"] }
```
Each category exactly once. Locked fields always win. Changing the order re-resolves every track in the background (`metadata.reresolve` task).

**LyricsSettings** (`lyrics`; editable with `metadata.edit`)
```json
{ "lrclib_enabled": true, "prefetch": true, "write_sidecar": false, "sharing": false,
  "provider_order": ["embedded", "sidecar", "lrclib", "lrcred", "retimed"], "retimed_lyrics": "apply",
  "lrcred_enabled": false, "lrcred_contact": null }
```
`lrclib_enabled` allows LRCLIB lookups (free and keyless, so on by default). `prefetch` looks lyrics up in the background, not only when someone opens them. `write_sidecar` also saves fetched synced lyrics as `<audio name>.lrc` next to the file, in managed library roots only, never overwriting an existing file. `sharing` (off by default) lets people with `lyrics.share` publish lyrics to LRCLIB and report wrong ones (see Lyrics → Sharing with LRCLIB); it needs `lrclib_enabled`. Phase 33: `provider_order` ranks the sources (each once; sources left out are added at the end in their usual order; a repeated one is `422`): synced lyrics always beat plain text, and among them the earlier source wins, with word timings beating line timings within a source (and within the file's tags and its `.lrc` file when they're next to each other). `retimed` is a speed edit's original lyrics retimed to it (`retimed` or `lrclib_original`). `retimed_lyrics`: `apply` keeps them automatically when the edit has no synced lyrics of its own; `suggest` only offers them in the lyrics chooser. `lrcred_enabled` (off by default) also asks lrc.red; it needs `lrcred_contact`, an email address sent in every request as lrc.red's terms ask (`422` without one, or for something that isn't an email address). `prefetch` works through the library when LRCLIB or lrc.red is on.

**NotificationSettings** (`notifications`)
```json
{ "webhooks_enabled": true, "allow_private_networks": false }
```
`webhooks_enabled` lets users add webhooks and send to them. `allow_private_networks` also allows administrators' webhooks (`system.manage`) to `http://` addresses and private networks (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, fc00::/7, …), for services on your own network such as Home Assistant or ntfy. This server's own addresses (loopback) and link-local addresses stay refused either way.

**BackupSettings** (`backups`)
```json
{ "enabled": true, "interval": "daily", "keep": 7, "include_secret_key": true, "include_artwork": true, "keep_local_copy": false }
```
Scheduled backups (`maintenance.backup`); `keep` (1–100) counts scheduled backups only. `keep_local_copy` (Phase 31): when a storage routing rule sends backups to a location, also keep the file in the backup folder (off: it's deleted once the upload is verified).

**StorageSettings** (`storage`; editable with `storage.manage`)
```json
{ "allow_private_endpoints": false, "default_url_expiry_s": 300, "health_check_interval_s": 300,
  "failure_threshold": 3, "circuit_base_s": 30, "circuit_max_s": 900, "staging_max_gb": 10,
  "background_fetch_daily_gb": 50, "default_scan_rps": 20, "integrity_daily_sample": 50,
  "verify_by_readback": true, "remote_backups_include_secret_key": false }
```
Sonara Storage (see [Storage](#storage--storagemanage-phase-31)). `allow_private_endpoints` lets providers that also allow it use endpoints on private networks (and plain `http://` there). After `failure_threshold` failed requests in a row a location's circuit opens for `circuit_base_s` seconds, doubling up to `circuit_max_s` (at least `circuit_base_s`) while it keeps failing; locations are probed every `health_check_interval_s`. `staging_max_gb` bounds temporary downloads of remote files; `background_fetch_daily_gb` bounds what analysis, fingerprints and prefetch download per location per day (0: no limit). `verify_by_readback` reads uploads back when the provider can't check a SHA-256 itself. Backups sent to remote locations leave out the secret key unless `remote_backups_include_secret_key`.

**MaintenanceSettings** (`maintenance`)
```json
{ "maintenance_mode": false, "message": "", "check_for_updates": false }
```

**OidcSettings** (`oidc`)
```json
{ "enabled": false, "provider_name": "Single sign-on", "issuer": null, "client_id": null,
  "scopes": "openid profile email", "username_claim": "preferred_username", "auto_register": false,
  "default_role": "user", "link_by_email": false, "groups_claim": "groups", "allowed_groups": [] }
```
`issuer` must be `https://` (`http://` only for localhost) and match the provider's discovery document exactly (apart from a trailing slash). `scopes` must include `openid`. Turning it on needs `issuer` and `client_id`. The client secret, when the provider needs one, comes from `SONARA_OIDC_CLIENT_SECRET` and is sent with HTTP Basic (or in the form if the provider only supports that). `allowed_groups` limits sign-in to people with one of these values in `groups_claim`.

**IntegrationSettings**
```json
{ "spotify_client_id": null, "spotify_redirect_uri": null, "tidal_redirect_uri": null }
```
`spotify_client_id` is the 32-hex-character client ID of a Spotify developer app the operator created (stored lower-case; no client secret is needed because Sonara uses PKCE). `spotify_redirect_uri` overrides the default callback address and must be `https://…` or a `http://127.0.0.1…` / `http://[::1]…` loopback address (Spotify rejects other `http://` addresses). See [Spotify integration](#spotify-integration-). `tidal_redirect_uri` does the same for [TIDAL accounts](#tidal-accounts-).

---

## Library roots ✅ (`library.manage`, read with `library.view`)

**LibraryRoot**
```json
{
  "id": "uuid", "name": "Main library", "path": "/data/music",
  "read_only": true, "managed": false, "enabled": true,
  "excluded_patterns": [],
  "created_at": "…", "updated_at": "…",
  "last_scan_started_at": null, "last_scan_completed_at": null,
  "health": { "exists": true, "readable": true, "writable": false, "free_bytes": 123, "total_bytes": 456 },
  "storage": { "location_id": "uuid", "kind": "local", "flavor": "disk", "location_name": "Main library",
               "health_status": "healthy", "remote": false }
}
```
`storage` (Phase 31) is the root's storage location. Creating a folder root creates its local location on the built-in provider "This server" (same name, or "Name (2)" when taken; mode from `read_only`; enabled). `read_only` stays authoritative and the location's mode follows it; deleting the root deletes that location unless something else uses it.

A **remote library** lives on a remote storage location (`remote: true`, `path` = `storage://<location id>`, never a folder; see [Storage › Remote libraries](#remote-libraries)). For it, `health` describes the location instead of a folder: `exists` while the location is enabled, `readable` and `writable` while it isn't unavailable, and `free_bytes`/`total_bytes` are what's left of the location's quota and the quota (null without one). Folder overlap checks don't apply to remote libraries.

- `GET /library/roots` → `{ "items": [LibraryRoot] }`
- `POST /library/roots` body `{ "name", "path", "read_only": false, "managed": false, "enabled": true, "excluded_patterns": [], "create": false }`. `create: true` creates the directory (inside an allowed base) — used for "create an empty managed library". Rules: path must be inside an allowed library base; must not overlap (be inside or contain) another root; `managed` requires `read_only: false` and a writable directory. → `201 LibraryRoot`. Errors: `400 path_not_allowed`, `409 conflict`, `422`.
- `POST /library/roots` body `{ "name", "storage_location_id", "read_only": false, "managed": false, "enabled": true, "excluded_patterns": [] }` (Phase 31) adds a **remote library** instead; send either `path` or `storage_location_id`, not both (`422`). Rules:
  - the location must be enabled (tested and enabled under Storage; otherwise `422`, field `storage_location_id`), on a remote provider (a folder location on "This server" is added by its `path`, `422`), and either a `library` location without a library or a `general` location nothing uses yet, which becomes `library` (`409` with `details.references` otherwise);
  - the library is read-only when the location is (or when `read_only` is sent), and `managed` needs a writable library (`422`);
  - audited as `library_root.create` with `remote: true`; an enabled root queues an incremental scan, as folder roots do.
- `POST /library/roots` body `{ "name", "path", "read_only": false, "managed": false, "enabled": true, "excluded_patterns": [], "create": false }`. `create: true` creates the directory (inside an allowed base) — used for "create an empty managed library". Rules: path must be inside an allowed library base; must not overlap (be inside or contain) another root, or Sonara's cache folder (`data_dir/cache`: the storage cache and staging are never a library, 422); `managed` requires `read_only: false` and a writable directory. → `201 LibraryRoot`. Errors: `400 path_not_allowed`, `409 conflict`, `422`.
- `PATCH /library/roots/{id}` body: any of `name`, `read_only`, `managed`, `enabled`, `excluded_patterns` (path is immutable) → `200 LibraryRoot`.
- `DELETE /library/roots/{id}` → `204`. Removes the root from Sonara only; never deletes files. A remote library's objects stay in the bucket and its location stays, as a `general` location.
- `GET /library/browse?path=/data/music/sub` → directory browser restricted to allowed bases:
```json
{
  "path": "/data/music",
  "parent": null,
  "bases": ["/data/music"],
  "entries": [ { "name": "Rock", "path": "/data/music/Rock", "readable": true, "writable": false } ]
}
```
With no `path`, `path` is `null` and `entries` lists the bases. Hidden directories are omitted; symlinks escaping the base are omitted.

---

## Library scanning ✅

- `POST /library/scan` (`library.scan`) body `{ "root_id": null, "kind": "incremental" }` (`kind` ∈ `incremental` | `full`; `root_id` null = all enabled roots) → `202 Scan`. If a scan for the same scope is already queued or running, that scan is returned instead of creating another.
- `GET /library/scans?limit=20` (`library.scan`) → `{ "items": [Scan] }`, newest first.
- `GET /library/scans/{id}` · `POST /library/scans/{id}/cancel` (`library.scan`).
- API keys and modules: the `library:scan` scope (module permission `library:scan`). Keys made before it existed keep using `library:read` (reading scans) and `library:write` (starting and cancelling them).
- `GET /library/stats` (`library.view`) → `{ "tracks", "albums", "artists", "duration_ms", "size_bytes", "missing_files", "unreadable_files" }`.

Adding a library root automatically queues an incremental scan of it. Scheduled scans follow `background.scan_interval_minutes` / `scan_enabled`.

**Scan**
```json
{
  "id": "uuid", "root": { "id": "uuid", "name": "Main" } , "kind": "incremental",
  "state": "running", "trigger": "manual",
  "files_seen": 1200, "files_added": 40, "files_updated": 3, "files_unchanged": 1150, "files_missing": 7,
  "errors": 1, "error_samples": [ { "path": "Artist/broken.mp3", "error": "unrecognized audio format" } ],
  "message": null, "sub_path": null, "created_at": "…", "started_at": "…", "finished_at": null
}
```
`state` ∈ `queued` | `running` | `completed` | `failed` | `cancelled`. `trigger` ∈ `manual` | `scheduled` | `setup` | `root_added` | `watch` | `automation` (a Sonara Flow workflow). `sub_path` is the folder of the root a scan covers alone (only Flow's "Scan a folder" sets it; `null` for whole roots): only files under it are read or marked missing.

Remote libraries (Phase 31) are scanned from a listing of their bucket: see [Storage › Remote libraries](#remote-libraries). A scan of one remote library whose storage can't be listed fails with a `message` that says so and marks nothing missing; a scan of every library records that as one of `error_samples` and goes on with the others.

## Browsing ✅ (`library.view`)

**Track**
```json
{
  "id": "uuid", "title": "Get Lucky (feat. Pharrell Williams)",
  "artists": [ { "id": "uuid", "name": "Daft Punk" }, { "id": "uuid", "name": "Pharrell Williams" } ],
  "album": { "id": "uuid", "title": "Random Access Memories" },
  "album_artist": { "id": "uuid", "name": "Daft Punk" },
  "duration_ms": 369000, "track_number": 8, "disc_number": 1, "year": 2013, "explicit": false,
  "version_tags": [], "artwork_url": "/api/v1/artwork/uuid", "stream_url": "/api/v1/tracks/uuid/stream",
  "added_at": "…",
  "format": { "codec": "flac", "container": "flac", "bitrate_kbps": 1411, "sample_rate_hz": 44100,
              "bit_depth": 16, "channels": 2, "lossless": true, "size_bytes": 41234567, "playability": "native" },
  "genres": [ { "id": "uuid", "name": "Disco", "slug": "disco" } ],
  "liked": false, "rating": 4,
  "loudness": { "track_gain_db": -6.5, "album_gain_db": -7.25, "peak": 0.98, "lufs": null, "source": "replaygain" },
  "lyrics": "synced",
  "has_video": false,
  "version_types": [],
  "composition_id": "uuid",
  "segment": null
}
```
`artists` lists primary artists in tag order, then featured artists. `playability` ∈ `native` (all mainstream browsers) | `some_browsers` (e.g. ALAC: Safari only) | `requires_transcoding` (WMA, APE, WavPack…; streamed as a transcode). Only tracks with a present audio file are listed.

`loudness` (null when unknown) is the gain for volume normalization. It comes from ReplayGain tags when the file has them (`source: "replaygain"`); otherwise it is `-18 − lufs` from local analysis (`source: "analysis"`, the ReplayGain 2.0 target). `lyrics` ∈ `unknown` | `available` (plain) | `synced` | `none` (instrumental or nothing found). `has_video` is true when a confirmed music video is linked.

`source_title` (Phase 33) is added when the recording came from somewhere with another title (a video title, or the file's own title before the Inbox identified it) and is left out otherwise. `media_key` (Phase 34) is the original file's stable media key (`<audio file id>.<content version>.orig`, see "Streaming & artwork"); clients key cached copies by it, never by a URL. It's left out for a track without a file (a part of a compilation).

`availability` (Phase 31) is added on servers with an enabled remote storage location, wherever tracks are listed (track lists, albums, playlists, search, the queue, history, recommendations): `available` (a copy can be read now), `cached` (only this server's cache of a remote file can), `unavailable` (every copy is on a location that can't be reached right now; nothing is deleted and it plays again when the location is back), `archived` (only copies that need a restore) or `missing`. It costs one query per response. On servers that store everything locally the field is left out and costs no query (a cached check every 30 seconds), so clients there behave as before. Parts of a compilation don't carry it.

- `GET /tracks?sort=title|added&album_id=&artist_id=&genre_id=&uncategorized=&era=&mood_id=&tag_id=&language=&limit=&cursor=` → paginated `Track`. With `ids=…` (repeatable, up to 200) it returns exactly those tracks in that order instead (unknown or hidden ids are left out). `genre_id` includes sub-genres; `uncategorized=true` lists tracks without any genre; `era` is `before-1950`, a decade such as `1990s`, or `unknown`; `mood_id` takes a mood or activity; `language` a BCP 47 code (`zxx` instrumental).
- `GET /tracks/{id}` → `Track`.
- `GET /albums?sort=title|added|year|artist&artist_id=&genre_id=&era=&limit=&cursor=` → paginated `Album` = `{ id, title, artist: {id, name}, year, album_type, compilation, track_count, duration_ms, artwork_url, added_at }`. `track_count` and `duration_ms` include the album's appearances (below), and an album with only appearances is still listed. `sort=artist` is not cursor-paginated. With `ids=…&ids=…` (up to 50) → exactly those albums, in the order given (unknown ids are left out), without paging.
- `GET /albums/{id}` → `Album` + `{ release_date, label, total_discs, artwork_colors: { primary, vivid, palette[] } | null, tracks: [Track], appearances: [{ track: Track, disc_number, track_number, source }] }` (tracks in disc/track order). `appearances` (Phase 33, §48.2) are recordings on this album that are other albums' tracks: when a duplicate merge folds this album's copy of a recording into a track on another album, the album keeps it here (`source: "merge"`, with the folded copy's disc and track numbers; `track.album` is the track's own album). Sonara Flow's "play album" plays them after the album's own tracks.
- `GET /artists?limit=&cursor=` → paginated `{ id, name, album_count, track_count, artwork_url }` sorted by sort name ("The Beatles" under B). With `ids=…&ids=…` (up to 50) → exactly those artists, in the order given.
- `GET /artists/{id}` → artist + `{ biography, albums: [Album], appears_on: [Album], tracks: [Track] }` (`tracks`: the 20 most recently added).
- `GET /search?q=&limit=10` → `{ query, tracks: [Track], albums: [Album], artists: [Artist], top: { kind: track | album | artist, id } | null }`. Prefix matching, accent- and case-insensitive, typo tolerant (trigram word similarity); matches titles, artists (including featured) and album names.
  - **Order**: a result's own name first — named exactly what was typed (punctuation ignored), then starting with it, then containing it as a word — then results found through another name (a song by an artist whose name has the word) or a near spelling. What the signed-in person plays rises within that: each doubling of their plays adds half a step, at most two and a half, so a song played a lot can pass an exact name nobody played. Albums count their songs' plays, artists their credited songs'. Version preferences still apply (excluded versions last).
  - `top`: the best result of any kind by that order; only a result whose own name matches can be it (never a near spelling), and on a tie an artist comes before a song and a song before an album. It is also in its own list. `null` when nothing matches by name.
- `GET /search/extras?q=&limit=50` → `{ query, interpretation: { chips: [{ label, words, condition }], text, matched, tracks: [Track] } | null, playlists: [{ id, name, kind, track_count }], genres: [{ id, name }], moods: [{ id, name, kind }], tags: [{ id, name }] }`. **Phrase understanding**: words such as genre, mood/activity and language names (and their aliases), decades ("2010s", "'90s", "nineties"), "from 1999", "under/over N minutes", "unplayed"/"never played", "favorite"/"liked", "recently added", "recently played", formats ("flac", "mp3"…, "lossless", "hi-res"), "fast"/"slow" and "by <artist>" become smart-playlist conditions (each reported as a chip, in typed order; `condition` uses the smart playlist rule format, so a client can turn a search into a smart playlist). Remaining words still match titles, artists and albums. `interpretation` is null when nothing was recognized. Playlists are yours and those shared with everyone.
- `GET /search/suggest?q=&limit=8` → `{ items: [{ type: artist | album | track | genre | mood, id, label }] }` — names starting with what was typed.
- `GET /search/recent` · `POST /search/recent` body `{ query }` · `DELETE /search/recent` — the last 20 searches, kept with the user's preferences (synced across devices).

## Genres and eras ✅

A track can have several genres. Genre tags from every source are normalized (case, accents, punctuation and spacing are ignored, so "Hip-Hop", "hip hop" and "HipHop" are the same; "&", "+" and a lone "n" mean "and") and mapped through the taxonomy: genre names plus **aliases**. Multi-genre tags are split on `;`, `/`, `|`, `,` and `\`. Unknown genres found in a file's own tags become new genres with `auto_created: true, needs_review: true`, so nothing is lost; unknown genres from providers are not created. Aliases with no genre mark spellings to **ignore** (seeded: `unknown`, `genre`, `misc`, `none`, `n/a`, `default`, `various`…). The seed taxonomy is the spec's hierarchy (Pop, Rock, Metal, Electronic, Hip-hop with sub-genres; R&B, Soul, Jazz, Blues, Classical, Country, Folk, Soundtrack, Video game music, Anime music, Instrumental, Experimental, Other). "Uncategorized" is not a genre: it is the set of tracks without one.

Genre sources and confidence: `user` 1.0, `embedded` 0.9, `musicbrainz` 0.8, `lastfm` 0.6. Last.fm genres only fill in tracks that have no genre from their own tags or MusicBrainz. A track's genres are the user's choice when its `genres` field is locked, otherwise every automatic source's genres.

- `GET /genres` (`library.view`) → `{ items: [Genre], uncategorized_count, ignored: [spelling] }`; `Genre` = `{ id, name, slug, parent_id, is_system, auto_created, needs_review, description, track_count, aliases: [spelling] }` (flat list; build the tree from `parent_id`). Aliases are listed in normalized form (`hiphoprap`).
- `GET /genres/{id}` → `Genre`.
- `POST /genres` (`metadata.edit`) body `{ name, parent_id?, description? }` → `201 Genre`. Tracks already tagged with that spelling join it. `409` if the name is already a genre or alias (or ignored).
- `PATCH /genres/{id}` (`metadata.edit`) body any of `{ name, parent_id, description, needs_review }`. Renaming keeps the old spelling as an alias. Parents can't form cycles; nesting is limited to 4 levels. Editing clears `needs_review` unless it is sent.
- `DELETE /genres/{id}` (`metadata.edit`) → `{ ignored: [spelling] }`. Built-in genres can't be deleted (rename or merge them); genres with sub-genres can't be deleted. Spellings of the genre that files are tagged with are added to the ignored list, otherwise the next scan would recreate it.
- `POST /genres/{id}/merge` (`metadata.edit`) body `{ source_ids }` — sources' tracks, sub-genres and aliases move to the target and their names become aliases of it; the sources are deleted (built-in genres can be merged).
- `POST /genres/{id}/aliases` body `{ alias }` → `Genre` · `POST /genres/ignored` body `{ alias }` → `204` · `DELETE /genres/aliases/{alias}` → `204`. Tracks tagged with the spelling are re-classified immediately.
- `GET /eras` (`library.view`) → `{ items: [{ id, label, start_year, end_year, track_count, album_count }] }`: `before-1950`, one entry per decade present in the library (future decades appear automatically), and `unknown`. A track's era year is its album's original release year, else its own year, else the album's release year.

## Metadata editor ✅ (`metadata.edit`)

**Sources and precedence.** Every source's values for a track are stored (`embedded` tags, `filename`, `musicbrainz`). Effective values are chosen per field by the `metadata` settings group's `precedence` (default `authoritative` → `embedded` → `enrichment` → `inferred`), where `authoritative` is identifier-verified provider data, `enrichment` is provider data matched by search, and `inferred` covers guesses such as a title taken from the filename. Artists (with their MusicBrainz ids) and the album identity (album, album artists, compilation flag, release ids) are each taken from a single source. **Fields edited by a person are locked** and are never overwritten by scans, enrichment or precedence changes; unlocking re-resolves the field from the sources. Saving a different precedence re-resolves the whole library in the background.

**Track fields:** `title`, `artists` (names, primary), `featured_artists`, `album` + `album_artist` (one lock: `album`), `track_number`, `disc_number`, `year`, `explicit`, `isrc`, `composer`, `genres`, `moods`, `activities`, `languages`.

- `GET /tracks/{id}/metadata` → `{ track: Track, fields: { name: { value, source, locked } }, sources: [{ source, category, verified, values }], genres: [{ id, name, source, confidence }], moods: [{ id, name, kind, source, confidence }], suggestions: [{ id, name, kind, source, confidence }], change_set_id }`. `fields.genres.value`, `fields.moods.value` and `fields.activities.value` are `[{ id, name }]`; `fields.languages.value` is `[{ code, status, source }]`; `source` is where the value came from (`user`, `embedded`, `filename`, …). `moods` lists every assignment (all sources, including decisions); `suggestions` are uncertain ones waiting for review.
- `PATCH /tracks/{id}` body any of `{ title, artists, featured_artists, album, album_artist, track_number, disc_number, year, explicit, isrc, composer, genre_ids, mood_ids, activity_ids, languages, lock: [field], unlock: [field] }` → the metadata object with `change_set_id`. Each edited field is locked. `lock` without a value freezes the current value (`genres`: the current genres become the user's choice). `album: null` removes the track from its album. A field can't be edited or locked and unlocked in the same request.
- `POST /tracks/bulk-edit` body `{ track_ids (≤ 1000), artists?, featured_artists?, album?, album_artist?, disc_number?, year?, explicit?, composer?, genre_ids? | add_genre_ids? + remove_genre_ids?, lock?, unlock? }` → `ChangeSet`. Title, track number and ISRC can't be bulk-set.
- `GET /albums/{id}/metadata` · `PATCH /albums/{id}` body any of `{ title, album_artist, release_year, release_date (YYYY-MM-DD), original_year, label, album_type, compilation, lock, unlock }` → `{ id, fields: { name: { value, locked } }, change_set_id }`. `album_type` ∈ `album`, `single`, `ep`, `compilation`, `live`, `soundtrack`, `remix`, `other`. Renaming (or changing the album artist) keeps the old identity as an alias, so files tagged with the old title stay on this album. `409` (with `details.album_id`) when another album by the same artist already has the title: merge instead.
- `GET /artists/{id}/metadata` · `PATCH /artists/{id}` body any of `{ name, sort_name, lock, unlock }`. Renaming keeps the old spelling as an alias; the sort name follows the name unless locked. `409` (with `details.artist_id`) when another artist already has the name: merge instead.
- `PUT /albums/{id}/artwork` · `PUT /artists/{id}/artwork` (multipart `file`: JPEG, PNG, WebP or GIF up to 20 MB) → metadata object; the image is locked. `DELETE …/artwork` goes back to the artwork found in the files and unlocks it.
- `POST /albums/{id}/merge` · `POST /artists/{id}/merge` body `{ source_ids }` → `ChangeSet`. Tracks, favorites and aliases move to the target, gaps in the target's fields are filled from the sources, and the sources' names become aliases (rescans stay merged). Merging artists also merges their same-titled albums. **Merges can't be undone.**

**History and undo.** Every edit is a change set:
- `GET /metadata/changes?entity_type=&entity_id=&limit=&cursor=` → paginated `ChangeSet` = `{ id, actor: {id, username} | null, source, action (edit | bulk_edit | merge | undo), entity_type, entity_count, summary, undoable, undone_at, reverts_id, created_at }`.
- `GET /metadata/changes/{id}` → `ChangeSet` + `entries: [{ entity_type, entity_id, field, old_value, new_value, old_locked, new_locked, created_at }]`.
- `POST /metadata/changes/{id}/undo` → `{ change_set (the undo, itself undoable), conflicts: [{ entity_type, entity_id, field, reason }] }`. Fields changed again since are reported as conflicts and left alone; lock states are restored. `409` if already undone or not undoable.

## Moods, activities and languages ✅

Moods (Happy, Energetic, Relaxed, Melancholic, Romantic, Atmospheric, Aggressive, Dark, Nostalgic, Uplifting, Focused, Dreamy, Emotional, Peaceful) and listening activities (Gaming, Working, Studying, Driving, Exercising, Sleeping, Relaxing, Parties, Background listening, Late-night listening) are subjective, so every assignment keeps its **source** and **confidence**:

| Source | Confidence | From |
|--------|-----------|------|
| `embedded` | 0.9 | the file's MOOD tag (aliases: "chill" → Relaxed, "workout" → Exercising…) |
| `musicbrainz` | 0.7 | MusicBrainz tags naming a mood or activity |
| `lastfm` | 0.4–0.7 | Last.fm tags, by tag weight (artist-wide tags count for less) |
| `analysis` | 0.35–0.7 | local audio analysis (energy, tempo, mode, brightness…) |
| `rules` | 0.45–0.85 | genres, moods and audio features (e.g. video game music → Gaming; high energy at 115–165 BPM → Exercising) |

Automatic assignments at **0.5 or more** count; those between 0.35 and 0.5 are **suggestions** for review. Analysis- and rule-based inference is controlled by `background.auto_categorize`; tag-based moods always apply. A person can accept or dismiss a single suggestion (kept across re-classification), or set the whole list in the editor (`mood_ids` / `activity_ids` lock the list; automatic values stop applying until unlocked).

Languages are BCP 47 codes (`zxx` = instrumental, `mul` = mixed). The file's LANGUAGE tag is `known` (ISO 639-2 codes and English names are normalized: `eng` → `en`); MusicBrainz release language, the title's writing system (Hangul → `ko`, kana → `ja`, Thai, Greek, Hebrew, Georgian, Armenian) and instrumental markers in the title or genre are `inferred`. An artist's nationality is never used. Effective languages: the user's choice, else known languages, else the most confident inference ≥ 0.6; none means unknown (`und` in counts).

- `GET /moods` (`library.view`) → `{ moods: [Mood], activities: [Mood] }`; `Mood` = `{ id, name, slug, kind, description, track_count }`. `GET /moods/{id}` → `Mood`. Browse with `GET /tracks?mood_id=`.
- `GET /languages` → `{ items: [{ code, track_count }] }` (`und` = tracks without a language).
- `POST /tracks/{id}/moods/{mood_id}/accept` · `POST …/dismiss` · `DELETE …/decision` (`metadata.edit`) → `204`.
- `GET /metadata/review` (`metadata.edit`) → `{ enrichment, genres, moods, unknown_language }` counts for the review dashboard.
- `GET /metadata/review/moods?limit=50&offset=0` → `{ items: [{ track: Track, suggestions: [{ id, name, kind, source, confidence }] }], total }`.

## Audio analysis ✅

Optional, local, CPU-only (FFmpeg decodes, numpy analyzes; no external service). Each track's audio file is analyzed once and kept until the file changes or the analyzer version changes; files that can't be decoded are not retried until then. The `analysis.run` schedule works through the library every 15 minutes on the `analysis` queue, one file at a time, with FFmpeg at low CPU priority.

Measured: integrated loudness (ITU-R BS.1770 / EBU R128, LUFS), loudness range (EBU Tech 3342, LU), sample peak (dBFS), tempo (BPM with a regularity score), musical key and mode (with Camelot code and a confidence), leading/trailing silence. **Estimates** (labelled as such): energy and danceability. Instrumentalness, vocal presence, acousticness, embeddings and GPU acceleration need machine-learning models that are not part of this build (listed in `not_included`).

- `GET /tracks/{id}/analysis` (`library.view`) → `{ features: { status (ok | failed), error, analyzer_version, duration_ms, loudness_lufs, loudness_range_lu, peak_dbfs, bpm, bpm_confidence, key, mode, camelot, key_confidence, energy_estimate, danceability_estimate, leading_silence_ms, trailing_silence_ms, analyzed_at, stale, not_included } | null }`.
- `GET /tracks/{id}/waveform` (`library.view`) → `{ bars: [0–255 × 160], count, duration_ms }` — loudness bars for a waveform progress bar: the loudest 100 ms in each of 160 equal stretches, square-root scaled so the loudest is 255. `404` until the track has been analyzed with analyzer version 2 (existing analyses are redone in the background), and always for virtual (compilation) tracks, which aren't analyzed. Cached for a day.
- `POST /tracks/{id}/analysis` (`metadata.edit`) → analyze now (seconds); `503` when FFmpeg is not installed.
- `GET /metadata/analysis` (`metadata.edit`) → `{ enabled, ffmpeg_available, fpcalc_available, problem, analyzer_version, max_minutes, counts: { analyzed, failed, pending }, fingerprints: { fingerprinted, failed, pending }, not_included }`. The same runs also compute Chromaprint fingerprints (first two minutes, with `fpcalc`) for duplicate detection.
- `POST /metadata/analysis/run` → `202` — start a run now.
- Results from audio analysis modules (`analysis:write`): see Modules → "Data from modules". `GET /tracks/{id}/analysis/modules` lists them next to Sonara's own; they never replace it.

**Settings group `analysis`** (`metadata.edit`): `{ "enabled": true, "max_minutes": 15 }` — `max_minutes` (1–60) caps how much of each file is analyzed.

## Duplicates ✅ (`library.manage`)

Duplicates come in four **tiers**:

| Tier | `kind` | Found by |
|------|--------|----------|
| 1 | `exact` | identical file contents (same SHA-256 checksum) |
| 2 | `identical` | the same recording by Chromaprint fingerprint (similarity ≥ 0.95 for every link), whatever the name, codec or bitrate |
| 3 | `same_recording` / `possible` | the same ISRC or MusicBrainz recording id (same version tags, durations within 3 s) or fingerprints that match ≥ 0.85; `possible`: same title, primary artist, version and duration within 2 s with no fingerprint to confirm |
| 4 | `related` | other versions of the same song (title and primary artist match, but a different version, a different duration or fingerprints that differ), and copies the audio analysis measures as mastered differently. Not duplicates: they can only be dismissed, never merged |

Versions include the recording's version types (Phase 18). Recordings with different version types are never duplicates, however closely their fingerprints match, so automatic actions can't touch them. Examples: a remaster and the original, clean and explicit edits, a nightcore edit.

**Classes (Phase 33, §48.8).** Each group also has a `duplicate_class`, the finer distinction a person sees:

| `duplicate_class` | Kind | What it is |
|-------------------|------|------------|
| `identical_files` | `exact` | the same file contents |
| `re_encode` | `identical`, `same_recording` | the same recording at about the same quality (another codec at a similar bitrate counts) |
| `quality_variant` | `identical`, `same_recording` | the same recording at different qualities: lossless and lossy, a bitrate 1.25 times or more apart, another sample rate or bit depth |
| `similar_metadata` | `possible` | same title, artist and length, no fingerprint to confirm |
| `mastering` | `related` | fingerprints or identifiers say the same recording, but the local analysis measures another mastering: integrated loudness 1.5 LU or more apart, loudness range 2 LU or more apart, or the peak 2 dB or more apart with 0.75 LU of loudness; or only a remaster label differs. Grouped on their own, never merged (identical files stay `exact` whatever the analysis says) |
| `modified_performance` | `related` | edits of the same performance (version types of the `edit`, `release` or `derivative` categories, or that keep the original performance: nightcore, sped up, remix, radio edit…) |
| `independent_performance` | `related` | other performances (`performance` or `arrangement` types: live, acoustic, cover…) |
| `other_version` | `related` | other version types |
| `different_recording` | `related` | the same title and artist and the same versions, but fingerprints that differ |

Groups found before classes existed have `duplicate_class: null` (exact and metadata-only groups already resolved got theirs).

Fingerprints are compared at the best alignment, so leading silence and different encodings don't matter. Detection runs after scans that change files and after fingerprinting; "keep both" decisions are remembered. With the `duplicates` settings below, tier 1 and 2 groups can be resolved automatically; tiers 3 and 4 always wait for a person.

- `GET /library/duplicates?status=open|resolved&tier=&limit=50&offset=0` → `{ items: [Group], total, tiers: { "1": n, "2": n, "3": n, "4": n } }`. Without `tier`, tiers 1–3 are listed (ordered by tier, then confidence); `tier=4` lists related recordings. `Group` = `{ id, kind, tier, duplicate_class, status, resolution (merged | kept_both), confidence, suggested_keep_track_id, members: [{ track: Track, reasons: [checksum | isrc | musicbrainz | fingerprint | metadata | other_version | same_song | mastering], similarity, file_count }], warnings: [string], created_at, resolved_at }`. `warnings` (open groups of tiers 1–3) say why the recordings shouldn't be merged without a look: someone confirmed different version types on them (or one confirmed what the other rejected), or confirmed them as recordings of different songs. Automatic actions and bulk `keep_suggested` skip such groups; a merge of one group still goes ahead. The suggested track is the best quality (lossless, bit depth, sample rate, bitrate, size). Tier 2 confidence is the weakest link's similarity; tier 1 is 1.0.
- `POST /library/duplicates/scan` → `202` — run detection now.
- `GET /library/duplicates/{id}` → `Group`.
- `POST /library/duplicates/{id}/resolve` body `{ action: "keep_both" | "merge", keep_track_id?, remove_files? }` → `{ group, kept_track_id, merged, warnings, dropped_links, files_moved_to_trash, files_left_in_place, backup_problem }`. **Merge** keeps one track (default: the suggested one); the other tracks' files become additional files of it, and playlist entries, favorites, ratings, play statistics, listening history, queue entries and import/subscription/download links move to it. **Recording data moves too** (Phase 33), in the same transaction: version types (a person's decision beats detection, then confirmed > rejected > suggested, then confidence), credits (one per role and name; a person's beats a detected one; when the kept track's credits are locked its list stays as it is, and the merged track's lock moves over when the kept one has none), relationships in both directions (links to compositions, what it was derived from, and what other recordings were derived from it; a link the kept track already has is combined, the stronger decision winning, and links that would point the kept track at itself or close a derivation loop are dropped), similarity scores, a composition's original recording, the review trail and the local fingerprint database. When the merged track was on another album, that album keeps the recording as an appearance (`track_releases`; see `GET /albums/{id}`), as do albums it already appeared on. A `recording_relationship_reviews` row (subject `recording`, action `merge`) records what moved and what was dropped; `dropped_links` counts the confirmed or hand-made links that couldn't be carried over. `warnings` repeats the group's warnings (the merge went ahead). **Files are not deleted**: with `remove_files: true`, the other files in writable libraries are moved to the duplicates backup folder, `<folder>/<date>/<library>/<path>` with the file id's first 8 characters before the extension (`backup_folder` in the settings below, or `{quarantine}/duplicates`: `SONARA_QUARANTINE_DIR`, default `/data/quarantine`), and each is recorded so it can be restored; `files_moved_to_trash` counts them. Files in read-only libraries are left in place, and so is every file when the folder can't be used (`backup_problem` says why: it now overlaps a folder Sonara scans, or isn't writable). `409` if the group was already resolved, or when merging related recordings (tier 4).
- `POST /library/duplicates/resolve { group_ids: [1–100], action: "keep_suggested" | "keep_both", remove_files? }` → `{ resolved, skipped, merged, files_moved_to_trash, files_left_in_place, backup_problem }`. Several groups at once: `keep_suggested` merges each into its suggested (best-quality) track, as a merge without `keep_track_id` does; `keep_both` keeps every track (dismisses related versions). Groups already resolved or gone, and with `keep_suggested` related versions (they can't be merged) and groups with `warnings` (merged one by one, after a look), are `skipped`; each group is its own step, so one that fails doesn't stop the rest. Recorded in the audit log.
- `GET /library/duplicates/backups?status=backed_up|restored&limit=50&offset=0` (`library.manage`) → `{ items: [Backup], total, folder, folder_problem }`, newest first (`status` defaults to `backed_up`). `Backup` = `{ id, group_id, track_id (the track kept), library_root_id, root_name, relative_path (where it was), backup_path (where it is), title, artist, size_bytes, status, automatic (moved by an automatic decision), created_at, restored_at, restored_path }`. `folder` is the backup folder merges use now; `folder_problem` why it can't be used, if so.
- `POST /library/duplicates/backups/{id}/restore` (`library.manage`) → `Backup`. Moves the file back to its place in its library (`name (2).ext` when that's taken; `restored_path` says where) and queues a scan of the library, so it's a track again (and a duplicate again until you decide). `409` when it was restored already, its library was removed or is read-only, or the file is no longer in the backup folder (the message gives its path). Recorded in the audit log.

**Settings group `duplicates`** (`library.manage`): `{ "action": "ask", "min_confidence": 0.97, "show_related": true, "move_files": false, "backup_folder": null }`. `action` ∈ `ask` (default: everything waits for review) · `keep_both` · `keep_best` (merge, keeping the best quality) · `keep_original` (the track added first) · `keep_smallest` · `prefer_lossless` (a lossless track, the earliest added) · `quarantine` (`keep_best` with `move_files`) · `ignore` (no duplicate suggestions at all). With `move_files`, automatic merges move the other copies to the backup folder, as `remove_files` does (the web app also ticks that box by default). `backup_folder` is an absolute path as Sonara sees it (in Docker, inside the container; null: `{quarantine}/duplicates`); saving refuses (`422`, field `backup_folder`) a folder outside `/data`, `SONARA_LIBRARY_BASES` and the quarantine folder, one that overlaps a library, an inbox folder or the downloads folder (the copies would come back as tracks), and one Sonara can't write to. Automatic actions apply only to tier 1 and 2 groups whose confidence is at least `min_confidence` (0.9–1.0) and that have no `warnings`; they are recorded in the audit log and announced to library managers. `show_related` turns tier 4 suggestions on or off.

## Recognition ✅ (`metadata.edit`)

Recognizes music whose identity is unknown. A track is **unidentified** when it has no MusicBrainz recording id and its title came from the file name (`reason: "untagged"`), its title is a placeholder like `track01`, `Audio_123456` or `unknown song` (`generic_title`), or it has no real artist (`unknown_artist`). The `recognition.run` schedule (every 30 minutes, and right after fingerprinting) queues them and, for each:

1. uses the file's Chromaprint fingerprint and SHA-256 checksum (computed then if the analysis runner hasn't yet),
2. asks Sonara's own fingerprint database: identical copies in the library, then every stored fingerprint of a compatible duration (±3 s). A match with an identified library track copies that track's identity; a match with a remembered recording gives its MusicBrainz id,
3. when the local answer isn't conclusive and `SONARA_ACOUSTID_API_KEY` is set (with `acoustid` on), sends the compressed fingerprint and duration (never audio) to [AcoustID](https://acoustid.org) — free for non-commercial use, three requests a second, shared by all workers,
4. when that still isn't conclusive, asks the optional paid services that are configured and switched on: [AudD](https://audd.io) (`SONARA_AUDD_API_TOKEN`, `audd`) and [ACRCloud](https://www.acrcloud.com) (`SONARA_ACRCLOUD_HOST`, `SONARA_ACRCLOUD_ACCESS_KEY`, `SONARA_ACRCLOUD_ACCESS_SECRET`, `acrcloud`). They receive a 15-second mono MP3 clip cut with FFmpeg (from a third into the file), at most `paid_daily_limit` requests a day in all; over the limit the job records "daily limit … reached". AudD gives no score: its match counts 0.9 when its length agrees with the file (within 7 s), otherwise 0.85. ACRCloud's score is used (at most 0.95). Their own signatures are never stored,
5. merges the candidates per recording and decides: a candidate at or above `auto_apply_score` that leads any *different* song by at least 0.1 is `matched` (and applied when `auto_apply` is on); anything from 0.5 waits for review (`review`); otherwise `no_match`, tried again after 30 days.

Applying writes the identity as the track's `recognition` source (verified, so it ranks as `authoritative` above placeholder tags; locked fields never change), re-categorizes the track, links the stored fingerprint to the recording and asks MusicBrainz enrichment for the full details (release, genres, artwork) by that recording id. It is recorded in the change history as `action: "recognize"`. Library managers get a notification after runs that identified tracks or left some for review. Recognized files dropped into the Sonara Inbox are organized into folders there. ShazamKit isn't offered: Apple only provides it inside Apple and Android apps.

**Job** = `{ id, status, reason, best_score, candidates: [Candidate], providers, error, attempts, next_attempt_at, decided_at, created_at, updated_at, track: Track }`; `status` ∈ `queued` | `matched` | `review` | `no_match` | `failed` | `applied` | `rejected`. **Candidate** = `{ key, provider (local | acoustid | audd | acrcloud | module:…), provider_name, providers, score (0–1), method (fingerprint | checksum), recording_id, track_id, title, artist, album, duration_s, link }` — `track_id` is the identified library track that is the same recording; `link` is the service's page for the song (AudD), when given.

- `GET /recognition/summary` → `{ enabled, unidentified, jobs: { status: n }, needs_review, potential_duplicates, fingerprints: { total, identified, orphaned }, fpcalc_available, acoustid_configured, services: [{ id (audd | acrcloud), name, configured, enabled }], paid_used_today, paid_daily_limit, microphone: Listening, problem }` — `problem` is the last provider error (e.g. a rejected AcoustID key).
- `GET /recognition?status=&limit=50&offset=0` → `{ items: [Job], total }`; `status` also accepts `needs_review` (`matched` + `review`). Best scores first.
- `POST /recognition/queue` body `{ track_ids?: [uuid], all_unidentified?: bool }` → `202 { queued }` — recognize these tracks (again), or every unidentified track (also retrying `no_match` and `failed` ones), and start a run.
- `GET /recognition/{id}` → `Job`.
- `POST /recognition/{id}/apply` body `{ candidate?: key }` → `Job` — apply a suggestion (the best one by default). `422` for an unknown key, `409` when there is nothing to apply.
- `POST /recognition/{id}/reject` → `Job` — none is right; the track is left alone and not retried automatically.
- `POST /recognition/approve` body `{ ids: [uuid] }` (up to 200) → `{ applied, skipped, skipped_ids }` — bulk approval of each job's best suggestion (`matched` and `review` jobs only).
- `DELETE /recognition/{id}` → `204` — forget a job (it comes back only while the track is still unidentified, or when queued again).
- `GET /recognition/fingerprints/summary` (`system.manage`) → `{ total, identified, orphaned }`.
- `DELETE /recognition/fingerprints?scope=orphaned|all` (`system.manage`) → `{ deleted }`. With `all`, files still in the library are added back by the next analysis run from their stored fingerprints. Fingerprints are otherwise kept permanently, also after their files are gone (`orphaned`), so a recording that returns under another name is recognized locally.

**Identifying what the microphone hears** (`library.view`; needs AudD or ACRCloud):
- `GET /recognition/listen` → `Listening` = `{ available, reason, services: [name] }` — `reason` says why it isn't available (switched off, no service set up, or today's paid limit reached).
- `POST /recognition/listen` multipart `audio` (a few seconds recorded in the browser: WebM, Ogg, MP4/M4A, MP3, WAV; at most 5 MB) → `{ status (matched | no_match), matches: [Candidate & { isrc, release_year, library_track: Track | null }], providers, error }`. The recording is converted to a 20-second MP3 in a temporary folder, sent to AudD first and then ACRCloud (when AudD knows nothing), and deleted; nothing is stored or logged. `library_track` is the library's copy (by MusicBrainz id, ISRC, or a confident title and artist match). 30 requests an hour per person; each request counts towards `paid_daily_limit`. `403` when switched off, `409` (`details.reason: "unavailable"`) without a service or over the daily limit, `409` (`details.reason: "service_error"`) when every service failed (worth retrying), `422` for an empty, too long or unreadable recording. The web app asks for microphone permission only when you press the button, records once and stops.

**Settings group `recognition`** (`metadata.edit`): `{ "enabled": true, "auto_queue": true, "acoustid": true, "audd": true, "acrcloud": true, "paid_daily_limit": 100, "microphone": true, "auto_apply": true, "auto_apply_score": 0.9 }` — `auto_queue` finds unidentified tracks on every run (otherwise only queued ones are processed), `acoustid`/`audd`/`acrcloud` allow those services when their keys are configured, `paid_daily_limit` (0–100 000) caps paid requests a day (library and microphone together), `microphone` allows microphone recognition, `auto_apply_score` (0.5–1.0).

## Sonara Inbox ✅ (`library.manage`)

Drop music (single files or whole folders) into the inbox folder (`SONARA_INBOX_DIR`, default `/data/inbox`) or any extra **watched folder**, and Sonara identifies, organizes and imports it into your libraries. Off by default (`inbox.enabled`). An inbox folder must not overlap any library, the quarantine, the music videos folder, Sonara's own folders or another inbox folder; such a folder is skipped (`status.problems`), and a run with nothing else to do refuses to start.

**Watched folders.** The main inbox's settings are the `inbox` settings group (`enabled`, `mode`, `operation`, `default_root_id`). Extra folders each have their own `enabled`, `mode`, `operation` and `default_root_id` (null: the inbox's default library) and their own durable schedule (`scheduled_tasks` row `inbox.run` with the folder's id). Paths go through the path checks: they must be inside `SONARA_LIBRARY_BASES`, Sonara's data folder (`SONARA_DATA_DIR`) or the downloads folder, can't be the data folder itself, and can't overlap a library, the quarantine, the main inbox, another watched folder or Sonara's folders. Removing a folder never touches its files; its journal keeps the folder's location, so restore and rollback still work.

**Processing modes** (`mode`): `continuous`, `every_5_minutes`, `hourly`, `daily`, `manual` (only `POST /inbox/run`). `continuous` watches for filesystem events (watchfiles: inotify, FSEvents or ReadDirectoryChangesW) in the **scheduler process** (`sonara scheduler`, a thread; no extra container): after changes have been quiet for 5 seconds a pass over that folder is queued, and a second one `stable_seconds` later, when the files can pass the completeness check. A check every minute runs as a safety net. Events don't reach Sonara on network filesystems (NFS, SMB/CIFS, sshfs, 9p, virtiofs…, detected from the mount table) or with `watch_method: "polling"`; such folders are only checked every minute, and `status.folders[].watch` says so (`state`: `events` · `polling` · `inactive` when the scheduler isn't running · `off` for the other modes, with `detail`). When files are still arriving, a folder's next scheduled pass is brought forward to when they can be complete.

**What a run does**, for each file that is complete and not handled before (once per folder, `source_path`, `size_bytes` and `mtime`):

1. **Complete?** With `readiness: "stable"` a file must have been seen with the same size and modification time `stable_seconds` apart (two looks; copies that keep their old times can't skip this), and nothing in its top-level folder (or the loose file) may have changed for as long. With `readiness: "marker"` the top-level folder must contain `marker_name` (default `.sonara-ready`, removed afterwards) and the file must not have changed since the last look. Hidden files, `.part`/`.tmp`/`.crdownload`-style partial downloads and symlinks are ignored.
2. **Kind.** Audio (the library's audio formats), a music video (`.mp4`, `.m4v`, `.mov`, `.mkv`, `.webm` with a video stream, found with ffprobe or, without it, from the MP4 track handlers; an `.mp4`/`.m4a` with only sound stays audio), a sidecar (`.txt`, `.cue`, `.nfo`, `.log`, `.m3u`, images, subtitles…; always left alone) or unsupported (anything else: `unsupported: "leave"` leaves it, `"quarantine"` quarantines it with reason `unsupported`). Music videos while music videos are turned off count as unsupported.
3. Reads tags and technical details (unreadable → quarantine `corrupt`), computes the SHA-256 checksum and the Chromaprint fingerprint.
4. Looks for the same file (tier 1; library files of the same size get their checksum on demand, so this works without fpcalc) or recording (tier 2, fingerprint ≥ 0.95) in the library. A tier 2 match whose versions differ (Phase 33, §48.7) is a related recording, not a duplicate, and is imported: the file's versions come from its title and tags, the track's from its title markers and version types, so a remaster, a clean or radio edit or an extended mix that sounds like a library track gets in. `duplicate_of_track_id` stays empty and `details.related_to: { track_id, versions, library_versions }` names the track.
5. When the tags don't say what the music is (no or placeholder title, no artist) and `identify` is on, recognizes it like [Recognition](#recognition--metadataedit) does (Sonara's fingerprint database, then AcoustID if configured). A clear match is used; matches in the review band (plausible, not certain) → quarantine `uncertain_metadata` with `details.candidates`, where a person can pick one; nothing → quarantine `unknown_recording`. With `unidentified: "import"` both are imported with the `unidentified` template instead.
6. With `lookup_metadata` on (default) and the library's enrichment using MusicBrainz, looks the file up on MusicBrainz by recording id (its tags, or the recognized recording) or ISRC, and fills what the tags lack: album, album artist, release type, year, track and disc numbers, genres, language (`details.musicbrainz: { method, recording_id, release_id, filled }`, or `{ error }` when MusicBrainz was unreachable; the file is still handled). No title/artist searches are made.
7. Duplicates follow `duplicates`: `quarantine` (default), `skip` (left in the inbox, not tried again) or `import` (the duplicates page will list them).
8. **Album decisions.** Files of one album (the same folder, or its `CD1`/`Disc 2` folders, and the same album name) share album-level decisions: album artist (the most common tag; without one, the shared track artist, or `Various Artists` and compilation when the track artists differ — not for loose files in the inbox itself), compilation, disc and track counts, year, release type, primary genre (named as the genre taxonomy names it, so `hip hop` and `Hip-Hop` route alike), destination library (the most common choice) and template. They only shape the destination; the files' own tags are cataloged as they are (`details.album_group: { files, album_artist, various, compilation, discs, year, genre }`).
9. Chooses the destination library: matching routing rules by `priority`, then the folder's default library, then `default_root_id`; without any default, the first writable managed library. A library that can't receive files (missing, disabled, read-only or not managed) is skipped (`details.skipped_destinations`). When none is left the item is `failed` with reason `no_library`: the file stays in the inbox and is tried again on the next run (`status.waiting_for_library` counts these in the latest run). Music videos always go to the music videos folder (`SONARA_VIDEOS_DIR`).
10. Renders the folder template (see below). A destination that already exists, or that another file of the same run claims, goes to quarantine (`conflict`, or `duplicate` when it is the same file). Missing write access → `permissions`.
11. Records the plan in the journal, then places the file with the folder's `operation`: `move` (default; an atomic rename on the same filesystem, otherwise copy → verify size and SHA-256 → rename → only then remove the original), `copy`, `hardlink` or `reflink` (Linux `FICLONE`: Btrfs, XFS with reflink, bcachefs, ZFS with block cloning; each falls back to a verified copy where the filesystem can't). Temporary files never appear under the final name.
12. Catalogs the file right away — audio into the library, applying the recognized or picked identity (as the track's `recognition` source; MusicBrainz then fills in the rest); music videos through the videos service (details, thumbnail, links to matching tracks) — and copies `cover`/`folder`/`front` images of the folder next to the music (never overwriting). With `remove_empty_folders` on, the folders this run emptied are removed (and their parents once empty); other folders and other files (`.txt`, `.cue`…) are left alone.

Files that can't be classified safely go to `{SONARA_QUARANTINE_DIR}/inbox/<date>/<original path>` (watched folders add their name: `<date>/<folder>/<original path>`), moved, or copied with `quarantine_operation: "copy"`. Already organized library files are never reorganized. Library managers get a notification after runs that imported or quarantined files.

**Templates.** Placeholders: `{artist}`, `{album_artist}`, `{album}`, `{title}`, `{track}`/`{track_number}` (two digits), `{disc}`/`{disc_number}`, `{disc_track}` (`2-05` on multi-disc albums), `{year}`, `{decade}` (`1980s`), `{genre}`/`{primary_genre}`, `{language}`, `{codec}`, `{bitrate}`, `{source}` (`inbox`), `{date_added}`, `{recording_id}`, and the version placeholders `{version_type}`, `{original_artist}`, `{original_title}`, `{performing_artist}`, `{remix_artist}`, `{editor}`, `{composition_id}` (Phase 18); a template may end in `.{ext}` (the real extension is always used). Every template needs `{title}`; empty values disappear with their separators; each folder name is sanitized for every major filesystem, and paths can't leave the library. Conditional templates are tried in this order, the first that applies and is set wins: `unidentified`, `soundtrack`, `various_artists`, `compilation`, `multi_disc`, `single`, `album` (anything that isn't a single), then `default`. Music videos use `music_video` (required; default `{artist}/{title}`), inside the music videos folder.

**Routing rules** = `{ name, priority (0–1000, lowest first), field, operator, value, root_id }` with `field` ∈ `codec` · `lossless` (`true`/`false`) · `genre` · `language` · `album_type` · `artist` · `album_artist` · `compilation` · `soundtrack` · `version_type`, and `operator` ∈ `equals` · `contains` · `in` (comma-separated values). Comparisons ignore case and accents. `genre` with `equals`/`in` follows the genre taxonomy: any spelling or alias of a genre matches, and a parent genre matches its sub-genres (`Hip-hop` catches `Trap`). `album_type` is the album type from the release type tags (Picard's `RELEASETYPE`/`MusicBrainz Album Type`) or MusicBrainz, else the compilation flag or a soundtrack genre, else `single` or `album`; a rule matches it or any of the release types (`album`, `single`, `ep`, `compilation`, `soundtrack`, `live`, `remix`, `dj-mix`, `spokenword`, `other`…).

**Run** = `{ id, trigger (schedule | manual | preview), dry_run, status (queued | running | completed | failed | rolled_back), scope (all | main | folder), folder_id, counts: { imported, quarantined, skipped, failed, planned, waiting, other_files, deferred }, usage, error, started_at, finished_at, created_at }`. `usage` = `{ planned_bytes, additional_bytes, maybe_bytes, free_bytes: { root_id: n }, destinations: [{ key, kind (library | videos | quarantine), root_id, name, files, bytes, additional_bytes, maybe_bytes, free_bytes, same_device, fits (yes | maybe | no | unknown), filesystem_needed_bytes }] }`: moves and hard links within one filesystem need no space, across filesystems they are copies; previewed reflinks on one Linux filesystem count as `maybe_bytes` (no space only if the filesystem can share blocks); destinations on one filesystem share its free space for `fits`.
**Item** (the journal and import report) = `{ id, run_id, folder_id, source_path, batch, kind (audio | video | other), size_bytes, status (planned | importing | imported | quarantined | skipped | failed | restored | deleted | rolled_back), reason (unknown_recording | corrupt | unsupported | uncertain_metadata | duplicate | conflict | permissions | no_library), operation, destination_root_id, destination_path, quarantine_path, details: { tags, source (tags | recognition | review | person), changes: { field: [before, after] }, candidates, recognized, musicbrainz, album_group, duplicate_tier, template, rule, skipped_destinations, same_device, quarantine_operation, codec, bitrate, lossless }, score, duplicate_of_track_id, track_id, video_file_id, error, created_at, updated_at }`. Video items have no `destination_root_id`; their `destination_path` is inside the music videos folder.

- `GET /inbox/status` → `{ enabled, mode, path, exists, writable, quarantine_path, pending: { ready, waiting, other_files, bytes } (all folders), quarantined, problems (all folders), runnable (some folder can run), waiting_for_library, watch (the main inbox's), folders: [{ id (null for the main inbox), name, path, main, enabled, mode, operation, default_root_id, exists, writable, pending, problems, watch: { state, detail } }], last_run_id, last_run_at }`.
- `POST /inbox/run` body `{ folder? ("all" default · "main" · a watched folder's id) }` → `202 { run_id }` — process now (also when automatic processing is off). `422` for an unknown value, `404` for an unknown folder.
- `POST /inbox/preview` (same body) → `202 { run_id }` — simulate: every decision (destination, metadata changes, album decisions, duplicates, conflicts, quarantine reasons, disk usage per destination) without touching a file. Items of a preview stay `planned` (or show the quarantine reason they would get).
- `GET /inbox/folders` → `{ items: [Folder] }`; `POST /inbox/folders` body `{ name, path, enabled?, mode?, operation?, default_root_id?, create? }` → `201 Folder` (`400` outside the allowed locations, `409` overlapping a library, an inbox folder or Sonara's folders, `422` for a missing folder or a library that can't receive files); `PATCH /inbox/folders/{id}` (any of the fields; `default_root_id: null` uses the inbox's default) → `Folder`; `DELETE /inbox/folders/{id}` → `204` (files and journal kept). Folder = `{ id, name, path, enabled, mode, operation, default_root_id, created_at, updated_at }`.
- `GET /inbox/runs?limit=20&offset=0` → `{ items: [Run], total }`; `GET /inbox/runs/{id}` → `Run`; `DELETE /inbox/runs/{id}` → `204` deletes a preview (`409` for real runs, which stay in the journal). Previews also expire after 30 days.
- `GET /inbox/items?run_id=&folder_id=&status=&reason=&limit=50&offset=0` → `{ items: [Item], total }`. Without `run_id`, previews are left out — `status=quarantined` is the quarantine dashboard.
- `POST /inbox/runs/{id}/rollback` → `{ rolled_back, kept }` — undo a run from its journal: moved files go back to their place in their inbox folder, Sonara's copies and links are removed (only when unchanged), their tracks leave the library (videos leave the videos catalog), quarantined files return. Rolled-back files aren't processed again until they change. `409` for previews and unfinished runs.
- `POST /inbox/items/{id}/retry` body `{ title?, artist?, album?, root_id?, allow_duplicate?, allow_unidentified? }` → `Item` — process a quarantined file again, optionally with the right details (they become the track's identity) or allowances; it stays in quarantine with the new reason if it still can't be imported.
- `POST /inbox/items/{id}/review` body `{ candidate, root_id?, allow_duplicate? }` → `Item` — import a quarantined file as one of its recognition candidates (`candidate` = the candidate's `key` from `details.candidates`; its details become the track's identity, `details.source: "review"`). `422` for a key that isn't among the candidates, `409` when the item isn't in quarantine.
- `POST /inbox/items/{id}/restore` → `Item` — put a quarantined file back into its inbox folder (it is processed again on the next run). When the quarantine holds a copy of a file still in the inbox (`quarantine_operation: "copy"`), the copy is removed instead of making a second file.
- `DELETE /inbox/items/{id}/file` → `Item` — permanently delete a quarantined file (the only way Sonara deletes inbox audio, and only on request). `409` when the item isn't in quarantine.
- `POST /inbox/templates/preview` body `{ template }` → `{ examples: [{ track_id, title, path }] }` — where recent library tracks would go, with every placeholder filled as the inbox fills it (genre and language included); `422` with the reason for an invalid template.
- `GET /inbox/reasons` → `{ reasons, quarantine_reasons }` (`no_library` items wait in the inbox as `failed`, so it isn't a quarantine reason).

**Settings group `inbox`** (`library.manage`): `{ "enabled": false, "mode": "every_5_minutes", "watch_method": "auto", "readiness": "stable", "stable_seconds": 120, "marker_name": ".sonara-ready", "operation": "move", "default_root_id": null, "rules": [], "templates": { "default": "{album_artist}/{album}/{disc_track} - {title}", "single": null, "album": null, "compilation": "Compilations/{album}/{disc_track} - {artist} - {title}", "various_artists": null, "soundtrack": null, "multi_disc": null, "unidentified": "Unidentified/{title}", "music_video": "{artist}/{title}" }, "identify": true, "unidentified": "quarantine", "duplicates": "quarantine", "unsupported": "leave", "lookup_metadata": true, "quarantine_operation": "move", "remove_empty_folders": true }`. `enabled`, `mode`, `operation` and `default_root_id` are the main inbox's; `watch_method` ∈ `auto` (filesystem events where they work) · `polling` (always the minute check); `unsupported` ∈ `leave` · `quarantine`.

## MusicBrainz enrichment ✅ (`metadata.edit`)

When `library.enrichment.enabled` is on and `musicbrainz` is among its `providers` (the default), the worker looks every track up on MusicBrainz in the background (the `metadata.enrich` schedule runs every 10 minutes; MusicBrainz allows about one request per second, so a large library takes hours the first time). For each track:

1. **Recording id** from the file's tags → `method: "recording_id"`, verified.
2. **ISRC** → `method: "isrc"`, verified when the best recording for that ISRC also reaches the review threshold on title/artist/duration.
3. **Search** by title and first artist → `method: "search"`. Candidates are scored with the import matching engine (version-aware: a live or remixed recording never matches a studio title). At or above the automatic threshold the match is applied; in the review band it is kept for a person (`status: "review"`); below, the track is `no_match`.

The match becomes the track's `musicbrainz` source: verified matches rank as `authoritative` and search matches as `enrichment` in the precedence order, and locked fields never change. Values include title, primary and featured artists (with MusicBrainz artist ids), album and album artists, release and release-group ids, track/disc numbers and totals, release date and year, original year, ISRC, label, album type, the release's language, and genres (MusicBrainz genre names map through the genre taxonomy; unknown ones are not created). The release is chosen to keep albums together: the album's existing release first, then one with the same title and track count, official, without secondary types, earliest. With `coverartarchive` among the providers and `fetch_artwork` on, the release's front cover is downloaded from the Cover Art Archive when the album has no artwork (or, with `prefer_embedded_artwork: false`, replaces file artwork; chosen covers are never replaced). Matched and not-found tracks are looked up again after `background.metadata_refresh_days`; changed identifying tags (title, artists, album, ISRC, MusicBrainz ids) queue a new lookup. Enrichment that changes a track is recorded in the change history as `action: "enrich"`, `source: "provider:musicbrainz"` (not undoable: lock or edit the fields, or reject the match).

**Enrichment** = `{ provider, status, method, score, recording_id, release_id, candidates, last_error, attempted_at, next_attempt_at }`; `status` ∈ `pending` | `matched` | `review` | `no_match` | `rejected` | `error`; `method` ∈ `recording_id` | `isrc` | `search` | `manual`. `candidates` (review and search) = `[{ recording_id, title, artist, length_ms, isrcs, release_id, album, date, country, track_number, disc_number, release_type, score, factors }]`.

- `GET /tracks/{id}/enrichment` → `Enrichment`.
- `POST /tracks/{id}/enrichment/refresh` → look the track up now (a few seconds) → `Enrichment`. `503` when MusicBrainz is busy or unreachable.
- `GET /tracks/{id}/enrichment/search?title=&artist=` → `{ items: [candidate] }` (live search; defaults to the track's title and first artist).
- `POST /tracks/{id}/enrichment` body `{ recording_id, release_id? }` → apply a chosen recording (and release) as verified (`method: "manual"`). `422` if the release doesn't contain the recording; `404` for an unknown recording.
- `DELETE /tracks/{id}/enrichment` → remove the MusicBrainz values and stop automatic lookups (`status: "rejected"`).
- `POST /metadata/enrichment/refresh` body `{ track_ids }` → `202 { queued }` — queue tracks for the next run (also un-rejects them) and start a run.
- `POST /metadata/enrichment/run` → `202` — start a run now.
- `GET /metadata/enrichment` → `{ musicbrainz_enabled, cover_art_enabled, lastfm_enabled, lastfm_key_configured, counts: { status: n }, lastfm_counts: { status: n }, user_agent }` (`pending` includes tracks never looked up).

**Last.fm (optional).** With `SONARA_LASTFM_API_KEY` set and `lastfm` among `library.enrichment.providers`, the same runner fetches each track's Last.fm top tags (falling back to the artist's tags) after MusicBrainz, about four requests per second. Tags weighted 10+ are kept as the track's `lastfm` source: genre-like tags (weight 25+) map onto existing genres only when the track has no genres from its tags or MusicBrainz, and mood/activity-like tags become moods with confidence by weight. Unknown tags are ignored; no genres or moods are created. State is tracked like MusicBrainz (`provider: "lastfm"`, `method: "track" | "artist"`) and refreshed after `metadata_refresh_days`. An invalid key stops the run until it is fixed.
- `GET /metadata/review/enrichment?limit=50&offset=0` → `{ items: [{ track: Track, enrichment: Enrichment }], total }` — matches waiting for a person; accept one with `POST /tracks/{id}/enrichment`, dismiss with `DELETE`.

## Streaming & artwork ✅

- `GET /tracks/{id}/stream?quality=&bitrate=&formats=&device_id=&purpose=&metered=` (`library.stream`) — the audio with `Accept-Ranges: bytes`; `Range` requests return `206` with `Content-Range`, unsatisfiable ranges return `416`. Browsers authenticate with the session cookie, so the URL can be used directly as an `<audio>` source.
  - **Direct or transcoded.** The original file is sent whenever possible. Sonara transcodes (FFmpeg, fixed arguments, low priority) only when the client can't play the codec or a lower quality was asked for. Lossy files are never "upgraded" to a higher bitrate, and a transcode is never reported as lossless.
  - `quality` ∈ `original` | `lossless` | `high` | `standard` | `data_saver` | `custom` (with `bitrate` 32–512 kbps, snapped to the nearest of 64, 96, 128, 160, 192, 256 or 320, and optionally `codec` ∈ `opus` | `aac` | `mp3`). At most `SONARA_MAX_TRANSCODES` transcodes run at once per API process; when all are busy for 15 s, the original file is sent if the client can play it. Without it, the device's override (`device_id`) applies, then the user's `streaming_quality`, then the server default. Bitrates and the codec (`opus` → Ogg, `aac` → MP4, `mp3`) come from the `audio.transcoding` settings.
  - Phase 34: `lossless` sends a lossless file as it is, or as FLAC (`X-Sonara-Transcoded: flac; lossless`) when the client can't play its codec but plays FLAC; a lossy file is never re-encoded to FLAC (it plays as it is, or as a lossy transcode). A lossy file in a codec the client can't play is transcoded at no more than its own bitrate, whatever the quality.
  - Phase 34, remote connections: the client counts as local when its address (honouring `SONARA_TRUSTED_PROXIES`) is in `storage_streaming.local_networks`, else remote. On a remote connection the order is the device's `remote_quality_override`, the user's `remote_streaming_quality`, the device's `quality_override`, `audio.default_remote_streaming_quality`, then as above. The network only changes which quality and which copy are chosen, never what may be played.
  - Phase 34, stored variants: while `storage_streaming.variants_enabled` is on, an enabled variant profile serving the quality replaces the transcoding settings' codec and bitrate for it, and a current stored variant of that profile is sent instead of an on-demand transcode (`X-Sonara-Variant: <profile key>`; from this server's variant folder as a file, or from its storage location, direct or proxied like an original's copy).
  - Phase 34, media keys: every response except a redirect carries the media key as a strong `ETag` and in `X-Sonara-Media-Key`: `<audio file id, 32 hex>.<content version, 16 hex>.<encoding>`, where the content version is the file's SHA-256 prefix (else a hash of its ETag and size, or its size and modification time) and the encoding is `orig` or the transcode's encoding key (`opus-128-48000-2-1a2b3c4d`: codec, bitrate, sample rate, channels, a hash of the FFmpeg version and arguments). Every copy of a file has the same key; never a URL. `If-None-Match` listing it (or `*`) answers `304 Not Modified` with that `ETag` and no body, before any storage is read (also with `Range`, and for `HEAD`). `If-Range` with it works on local, cached and proxied responses.
  - `formats` lists the codecs the client can play (`flac,opus,aac,mp3`, …). Without it, the codecs every mainstream browser plays are assumed. When the configured codec isn't listed, the first listed one of `opus`, `aac`, `mp3` is used.
  - Transcodes are cached under `<cache>/transcode` per file version and encoding key (Phase 34: codec, bitrate, sample rate, channels and a hash of the FFmpeg version and arguments; caches from before are simply made again). Concurrent requests share one FFmpeg run, and later requests (including range requests) are served from the cache. The cache is trimmed hourly to `transcoding.cache_limit_gb`, least recently used first.
  - Headers: `X-Sonara-Transcoded: opus; 160 kbps` on a transcode. `X-Sonara-Transcode-Unavailable: true` when transcoding failed or FFmpeg is missing and the original was sent instead. If the client can't play the original either, the response is `503`.
  - `HEAD` answers with the same headers and no body.
  - Phase 36 (Sonara Quality): the asset comes from one selection used by the stream and `stream-info` alike: the recording's preferred asset (its copies in the usual order, never a copy on a backup-only location or a protected backup), then, when every copy of it is unreachable (what the database, the locations' health and the filesystem say; nothing is contacted) and the listener's mode allows it (`quality.alternate_asset_fallback` and `preferences.playback.alternate_assets`, both on by default, never in the `original` mode), another present asset of the recording, best first. Never a retired asset. An unreachable copy is never marked missing or corrupt; a refused allowance never switches assets. Without a `quality` the listener's playback mode picks one (`metered=true`: the client's hint for the `automatic` mode). While a promoted asset's stored variants are being made, the previous asset's current variant may be sent instead of an on-demand transcode. What a stream sent is recorded with the next listening event (`listening_events.delivered`).
  - `purpose` (Phase 34) says why the client wants the bytes: `stream` (default, playing now), `prefetch` (the next track, preloaded), `offline` (an offline download) or `sync` (a library sync); anything else is `422`. On servers with an enabled remote storage location it's recorded as the traffic class of the transfer (see "Storage" → "Cloud Usage"); it never changes what is sent. The web player sends `offline` for offline downloads.
  - **Files on remote storage** (Phase 31, see "Storage" → "Streaming remote files") keep this contract: ranges, `206`, `416`, `ETag` and `If-Range` work the same. A location set to stream direct answers `307` to a short-lived link instead; `proxy=1` never redirects. When no copy can be read the answer is `503 media_unavailable` with `details.reason` (`unavailable`, `missing` or `budget`), or `409 media_archived` (`details.reason: "archived"`, and `details.restore: { in_progress, expires_at }` when a restore is known).
  - **Playback limits** (Phase 34, only once an administrator sets any up; see "Storage" → "Allowances and usage protection"): the stream is authorized first, and refused with `403 quota_exhausted` (an allowance is used up; `details`: `allowance`, `allowance_id`, `period`, `resets_at`, `limit_bytes`, `used_bytes`, `granted_bytes`, `enforcement`, `what_to_do`), `403 approval_required` (used up, administrators were asked), `403 playback_restricted` (a protective action; `details.until`, `details.reason`), `403 prefetch_disabled` / `403 offline_disabled` / `403 video_restricted` (for `purpose=prefetch`, offline downloads and videos), `503 cloud_playback_suspended` (cloud playback is suspended and the file has no copy on this server or in its cache), `503 quota_unavailable` (a strict limit can't be checked: Redis is down), `429 stream_limit` (too many devices streaming; `details.limit`, `details.active`, `Retry-After`) or `429 rate_limited`. Every refusal has `details.reason` (the same code) and a message that says what to do. `purpose` (`stream`, `prefetch`, `offline`, `sync`) says what the bytes are for. A refused stream is not worth retrying. A stream through Sonara can end early when an allowance runs out mid-way (an open-ended range is shortened to what's left, so the next range request gets the refusal).
- `GET /tracks/{id}/stream-info` (same parameters, `library.stream`) → `{ url, transcoded, quality, codec, bitrate_kbps, lossless, sample_rate_hz, reason, media_key, audio_file_id, bit_depth, verified_lossless, fallback, mode }` (Phase 34: `media_key` of what the stream would send, and `variant`, the profile key, when a stored variant would be sent). It describes what the stream request would send, without sending it, for quality badges. `url` is the stream URL with the same parameters (`purpose` included when it isn't `stream`); `reason` is a short explanation such as `"original file"`, `"standard quality"` or `"FLAC can't be played here"`.
  - Phase 36 (Sonara Quality), always: `audio_file_id` (the asset whose bytes are sent: another asset of the recording on a fallback, or the previous asset while its stored variant is sent), `lossless` (true only for a lossless delivery: never for a transcode to a lossy codec), `bit_depth` (only for a lossless delivery, else `null`), `verified_lossless` (the lossless source is verified: decoded, intact, no suspicious indicators), `fallback` and, when it is one, `fallback_reason` (`preferred_unreachable` | `previous_variant`), `mode` (the listener's playback mode); `authenticity` (`no_indicators` | `possible_lossy_origin` | `likely_lossy_origin` | `confirmed_by_source` | `not_assessable`) appears for a lossless delivery Sonara Quality has analysed. Players show "Hi-Res" only for a lossless delivery above 16 bit or 48 kHz that isn't suspected of lossy origin, and never "lossless" for a lossy delivery.
  - While playback limits are set up (Phase 34) it adds `prefetch_allowed` (whether the player may load the next track ahead), `quality_hint` (`high` | `standard` | `data_saver` when an allowance below its warning level lowers the quality; the stream applies it too), `enforcement` (`strict`: every byte through Sonara is counted; `estimated`: direct streaming, counted from the size of what's linked) and `remaining_bytes` of the tightest allowance; none of them appear otherwise. It runs the same authorization as a dry run (nothing is reserved or counted except the stream request rate limit) and answers a refused stream with the same error.
  - On servers with an enabled remote storage location (Phase 31) it adds `delivery` ∈ `local` | `cached` (this server's cache of a remote file) | `proxied` (a remote file sent through Sonara) | `direct` (a redirect to a short-lived link) | `gateway` (a redirect to the location's cloud gateway, Phase 34), `availability` (as in track summaries) and, for `storage.manage`, `location: { id, name, tier }` of the copy that would be used. It never contacts a storage provider: the database, the locations' health and the cache index decide. When nothing can be read it answers like the stream would (`503 media_unavailable` / `409 media_archived`). Players use it to recover from a failed stream: retry a `direct` or `gateway` stream with `proxy=1`, skip an `unavailable` or `archived` one. Phase 34 adds `network` (`local` | `remote`, where the server thinks the client is), and `delivery` follows each location's routing preference for that network.
- `GET /artwork/{id}?size=64|128|256|512` (`library.view`) — WebP thumbnail of the nearest size ≥ the request (or the largest available); without `size` the original image. Responses are immutable (`Cache-Control: private, max-age=31536000, immutable`).
- `GET /artwork/{id}/public-link` (`library.view`) → `{ url, absolute }`: a link to the cover that works without signing in (`/api/v1/public/artwork/{id}?sig=`, signed with the server's key, covers only), for places that load pictures themselves, such as a Discord status. `url` is absolute (and `absolute: true`) when `SONARA_PUBLIC_URL` is set, otherwise a path on this server. `404` for unknown artwork.

## Lyrics ✅

Lyrics are stored in the database, so they keep working offline. Sources, best first by default (the order is the `lyrics.provider_order` setting; a hand edit or chosen lyrics, locked, always win): synced lyrics in the file's tags (ID3 `SYLT`, or LRC text in `USLT` / Vorbis `LYRICS` / MP4 `©lyr`) → a sidecar `.lrc` next to the audio → LRCLIB word-synced → LRCLIB synced → lrc.red synced (when it's on) → for a speed edit, its original's lyrics retimed (`retimed`, or `lrclib_original`) → plain lyrics from the tags → a sidecar without timestamps → LRCLIB plain → lrc.red plain. Synced lyrics always beat plain text. Within the same source, lyrics with word timings (enhanced LRC: `<mm:ss.xx>` before each word) beat lyrics timed by line. Tags and sidecar files are read during scans. Incremental scans also re-read an unchanged file when its tags or a new `.lrc` hold lyrics that aren't stored yet.

**LRCLIB** (`lrclib.net`, free, no key) is asked about tracks without synced lyrics, and about tracks whose LRCLIB lyrics are timed by line (in case someone has since synced them word by word):
- It runs in the background every 15 minutes when `lyrics.prefetch` is on, and on demand when someone opens a track's lyrics.
- The exact-signature lookup comes first (title, primary artist, album, duration). Then search results are scored by the matching engine: at least 80, duration within 5 s, and version tags must agree, so live or remixed recordings never get studio lyrics.
- Only the title, artist, album and duration are sent, with a descriptive User-Agent. Requests go one at a time, spaced across workers (about 85 a minute), and honor `Retry-After`.
- When nothing is found, the track is retried after 30 days. A failed lookup is retried after a day. An instrumental result isn't retried automatically. LRCLIB lyrics timed by line are checked again every 30 days until they have word timings; a newer LRCLIB record never replaces word timings with lyrics timed by line.
- **Speed edits** (nightcore, sped up, slowed, slowed + reverb, daycore, 8D audio, from the title or the source title) that LRCLIB has no synced lyrics for get their original's: LRCLIB is searched for the base title ("Northern Lights" for "Northern Lights (Nightcore)") by the original artist credit or the track's artist, versions are skipped, the matching engine must score at least 80 (length ignored), and the original's length divided by the edit's must fit the kind of edit (1.05–1.6 for nightcore and sped up, 0.6–0.95 for slowed and daycore, 0.97–1.03 for 8D). Every line and word time is divided by that ratio. They're stored with source `lrclib_original` (never written to a sidecar, never shared or reported), and LRCLIB is asked again every 30 days: the edit's own lyrics replace them. Phase 33: when the edit's original is in the library (a confirmed `derived_from` link) and has synced lyrics stored, those are used first (source `retimed`, `provider_id` the original's id), with its timing offset applied and the ratio from both recordings' measured BPM when both have it and it fits the kind of edit (their lengths otherwise). The kind of edit comes from the track's version types first, then its titles; a version type someone rejected doesn't count, and a recording that is also a cover or another performance or arrangement never borrows another recording's timing. With `retimed_lyrics: suggest` nothing is kept automatically; the chooser offers them.
- **lrc.red** (Phase 33, off by default; `lyrics.lrcred_enabled` with `lrcred_contact`): its public API (`https://lrc.red/api`) is free on two conditions, which Sonara keeps: every request names Sonara with a link and the server's contact address in the User-Agent, and lrc.red is credited and linked wherever its lyrics are shown (`Lyrics.source_url`, `LyricsCandidate.link`; the web app links them). Lookups search `GET /search.json?q=<artist> <title>`, keep entries the matching engine scores 80+ within 5 s of the track's length (an edit only takes an edit's lyrics, and the other way round), and read the best one: `GET /s/{isrc}.json`, then `GET /s/{isrc}.lyricsfile.yaml` for word timings (read with the Lyricsfile limits) or `GET /s/{isrc}.lrc` for line timings. Requests are one at a time across workers (at most two a second), honor `Retry-After` on 429 and back off on 5xx. lrc.red is only asked when what LRCLIB found ranks below what lrc.red could give. Its lyrics are stored with source `lrcred` (`provider_id` the ISRC), never written to a sidecar and never shared or reported to LRCLIB; chosen in the chooser, they stay `lrcred` even when retimed by hand.
- Word timings come from the record's Lyricsfile (LRCLIB's YAML format, read when `hasWordSync` is true; draft 1.0, read with size limits and without aliases, duplicate keys or custom tags). They are stored as enhanced LRC in `lrc`. An unreadable Lyricsfile falls back to the record's LRC. With `lyrics.write_sidecar`, the `.lrc` written next to the audio leaves word timings out, since not every player reads them.

**Lyrics**
```json
{
  "track_id": "uuid", "status": "found", "source": "lrclib", "synced": true, "word_synced": true,
  "lines": [
    { "time_ms": 500, "text": "Over the ridge", "words": [
      { "time_ms": 500, "end_ms": 900, "text": "Over " }, { "time_ms": 900, "end_ms": 1100, "text": "the " },
      { "time_ms": 1100, "end_ms": 1600, "text": "ridge" } ] },
    { "time_ms": 2000, "text": "The sky turns green", "words": [] }
  ],
  "plain": "Over the ridge\nThe sky turns green",
  "lrc": "[00:00.500]<00:00.500>Over <00:00.900>the <00:01.100>ridge<00:01.600>\n[00:02.000]The sky turns green",
  "language": null, "offset_ms": 0, "locked": false,
  "fetched_at": "…", "next_retry_at": null, "error": null, "lookup": "not_needed"
}
```
- `status` ∈ `unknown` (nothing stored yet) | `found` | `none` | `instrumental` | `error`. `source` ∈ `user` | `embedded` | `sidecar` | `lrclib` | `lrclib_original` | `retimed` | `lrcred`. `source_url` (Phase 33): for `lrcred`, the song's page on lrc.red (show it with the lyrics); null otherwise.
- `lines` are sorted, with the file's own `[offset:]` tag applied. A line with several timestamps appears once per timestamp. Clients add `offset_ms` (positive shows each line later), to words too.
- `words` holds a line's word timings (empty when the line is timed as a whole); `word_synced` is true when any line has them. Each word's `text` includes the space after it, so a line's words join into its `text`. A word lasts until `end_ms`; `end_ms` is null when nothing marks the end (the line's last word without a closing timestamp). In enhanced LRC a timestamp with no text after it marks where the word before it ends, and on a repeated line the word timings belong to its first timestamp and move along for the others.
- `lookup` ∈ `available` (a lookup would run now) | `later` (waiting for the retry time) | `not_needed` (hand-edited or chosen, or synced lyrics no lookup could beat in the provider order: by default synced from the file, or word-synced from LRCLIB; never for retimed lyrics) | `disabled` (LRCLIB and lrc.red both off). When the provider order puts a lookup above the file's own lyrics, the background lookups ask once for tracks whose lyrics came from the file, then on the usual retry schedule.
- `locked` is true for a hand edit and for lyrics someone chose (`POST /tracks/{id}/lyrics/choose`, Phase 32a), whatever their source: lookups and rescans never replace them.

Endpoints:
- `GET /tracks/{id}/lyrics` (`library.view`) → `Lyrics`. Never contacts LRCLIB.
- `POST /tracks/{id}/lyrics/fetch?force=` (`library.view`) → `Lyrics`. Looks the track up now when `lookup` is `available`; otherwise it returns what is stored. `force=true` (`metadata.edit`) ignores the retry schedule but never replaces hand-edited lyrics. Returns `503` when LRCLIB and lrc.red are both turned off.
- `PUT /tracks/{id}/lyrics` (`metadata.edit`) body `{ lrc?, plain?, instrumental?, language? }` → `Lyrics`. Saves a hand edit and locks it. `lrc` must have an LRC timestamp on most lines and may carry word timings; plain text is derived from it when `plain` is omitted. `instrumental: true` (with no text) marks the track as having no lyrics. Each field is limited to 100,000 characters. Audited as `lyrics.update`.
- `DELETE /tracks/{id}/lyrics` (`metadata.edit`) → `Lyrics`. Forgets the stored lyrics, including a hand edit, then reads the file's tags and sidecar again; LRCLIB fills the gap later. Audited as `lyrics.reset`.
- `PUT /tracks/{id}/lyrics/offset` (`metadata.edit`) body `{ offset_ms }` (−60000…60000) → `Lyrics`. Applies to synced lyrics only, for everyone. The offset resets when the timings change.

**Changing lyrics** (Phase 32a; `metadata.edit`; demo guests never: `shared_changes`). The web app lists the lyrics a track could use, previews one against the song, lets the person fix its timing, and only then makes it the song's lyrics.
- `GET /tracks/{id}/lyrics/candidates?refresh=` → `{ track_id, duration_ms (the track's), items: [LyricsCandidate], lrclib (ok | disabled | not_searched (no title or artist) | unavailable | error), lrclib_error, lrcred (the same states, for lrc.red), lrcred_error }`. Phase 33: with lrc.red on, its two best-scored catalog entries are listed (`lrcred:<isrc>`, with `link`; cached like LRCLIB's). A speed edit (see above; never a cover) also lists its original's lyrics retimed to it: `retimed:library` (source `retimed`, the original's stored lyrics, with `ratio`, `ratio_basis` `bpm` or `duration`, and `original_track_id`) and `retimed:lrclib:<id>` (source `lrclib_original`, by the lengths). After what's stored, candidates are grouped in the provider order. Saves nothing. Lists what's stored now (`current`), the file's tags (`embedded`) and sidecar `.lrc` (`sidecar`), read now, and LRCLIB's records for the track: the exact-signature match and the search results for the title without version decorations by the primary artist, each record once. The same lyrics appear once (the first of current, embedded, sidecar, LRCLIB; a record matching what's stored lends it its title, artist, album and length). LRCLIB records come best first: the signature match, then lengths within 3 s of the track's, then the matching engine's score, then word timings over line timings over plain text. Empty records are left out. LRCLIB's answers are cached for the track for 10 minutes (`refresh=true` asks again); requests share the lookups' throttle. With LRCLIB turned off (`lrclib: "disabled"`) or unreachable, the file's lyrics and the stored ones are still listed.
- **LyricsCandidate** = `{ id (current | embedded | sidecar | lrclib:<id> | lrcred:<isrc> | retimed:library | retimed:lrclib:<id>), source (lrclib | lrcred | embedded | sidecar | retimed | lrclib_original; for current, the stored source), ratio, ratio_basis, original_track_id (retimed candidates; null otherwise), link (lrc.red: the song's page there), current, provider_id, title, artist, album, duration_ms (as LRCLIB has them; null for the file's own lyrics), duration_match (within 3 s of the track's length; null when either is unknown), signature (LRCLIB's exact match), kind (word_synced | synced | plain | instrumental), synced, word_synced, instrumental, lines (as in Lyrics), plain, lrc, offset_ms (the stored correction; current only), locked (current only) }`.
- `POST /tracks/{id}/lyrics/choose` body `{ candidate, lrc?, plain?, instrumental?, offset_ms (−60000…60000, default 0), language? }` → `Lyrics`. Makes a candidate the track's lyrics, locked like a hand edit (lookups and rescans leave it alone; `DELETE` goes back to the file and LRCLIB). Without `lrc`, `plain` or `instrumental` the candidate is kept as it is; with them, the text sent is kept (validated like `PUT`). The source records where the lyrics came from: the candidate's own (`lrclib` with its `provider_id`, `embedded`, `sidecar`, or the stored one for `current`) when the text and every line and word timing are the candidate's, so LRCLIB's lyrics are still never shared back and can be reported; `user` (a hand edit, shareable) when the person changed the words or retimed them. `offset_ms` becomes the track's offset (synced lyrics only; 0 otherwise). `language` keeps the stored one when omitted. An LRCLIB record that isn't cached any more is fetched by its id (`GET /api/get/{id}`; `503` when LRCLIB is off or unreachable, `404` when it's gone), an lrc.red entry by its ISRC, and retimed lyrics are worked out again; `404` for `current`, `embedded` or `sidecar` lyrics that aren't there any more, `422` for an unknown candidate. Audited as `lyrics.choose` (`{ candidate, source, kind, retimed, stored_source, offset_ms, synced }`).

**Sharing with LRCLIB** (Phase 28c; `lyrics.share`, and the `lyrics.sharing` setting on, which is off by default; demo guests never: `public_sharing`). LRCLIB is public and keeps every version of what is published, so the web app confirms first. Only the song's title, artist, album and length go with the lyrics, never who shared them.
- `Lyrics` also carries, for the person asking: `share` ∈ `available` | `unavailable` (with `share_reason`: no lyrics, lyrics that came from LRCLIB, unknown length, no artist) | `not_allowed` (no `lyrics.share`) | `disabled` (setting off or LRCLIB off), and `can_report` (the lyrics came from LRCLIB and can be reported there).
- `POST /tracks/{id}/lyrics/share` → `202 Contribution`. Lyrics from a hand edit (the sync editor saves one), the file's tags or a sidecar can be shared; lyrics from LRCLIB can't. LRCLIB receives `{ trackName, artistName (the primary artists, comma-separated), albumName (the album, or the title for a single), duration (s) }` with the lyrics, the track's `offset_ms` applied: word-synced lyrics as a Lyricsfile (draft 1.0: lines, word timings, the plain text), lyrics timed by line as `syncedLyrics` (classic `[mm:ss.xx]` LRC, which every LRCLIB client reads) with `plainLyrics`, and plain lyrics as `plainLyrics`. `409` when the same lyrics were already shared (or are being shared), `422` when there's nothing shareable, `503` when sharing is off. Audited as `lyrics.share`.
- `POST /tracks/{id}/lyrics/report` body `{ reason? }` (≤ 500 characters) → `202 Contribution`. Flags LRCLIB's current lyrics of the record this track got (`provider_id`). `422` for lyrics that didn't come from LRCLIB, `409` while a report about them is being sent. Audited as `lyrics.report`.
- `GET /tracks/{id}/lyrics/contributions` → `{ items: [Contribution] }`, newest first (20).
- **Contribution** = `{ id, kind (publish | report), status (queued | working | sent | failed), title, artist, word_synced, message (why it failed), created_at, finished_at }`.
- Both are sent by a background task (`lyrics.contribute`): it asks LRCLIB for a challenge (`POST /api/request-challenge`), finds the nonce whose SHA-256 of prefix + nonce is at most the target (a few seconds of CPU; gives up after 240 s, before the challenge's 5 minutes run out), and sends `X-Publish-Token: {prefix}:{nonce}` with `POST /api/publish` or `POST /api/flag`.

## Playlists ✅

Every `Track` returned to an authenticated user carries `liked: true|false`.

**Playlist**
```json
{
  "id": "uuid", "name": "Late Night", "description": "", "kind": "custom", "folder_id": null,
  "visibility": "private", "collaborative": false,
  "owner": { "id": "uuid", "username": "zoey", "display_name": "Zoey" }, "is_owner": true,
  "access": { "role": "owner", "can_edit": true, "can_share": true, "can_add": true, "can_remove": true,
              "can_remove_own": true, "can_reorder": true },
  "member_count": 2, "entry_count": 42, "duration_ms": 9876543, "version": 7,
  "artwork_url": null, "cover_urls": ["/api/v1/artwork/…"], "created_at": "…", "updated_at": "…"
}
```
`cover_urls` holds up to four album artworks for a generated mosaic when `artwork_url` is null.

**Who can open and change a playlist**
- `visibility` ∈ `private` (only the owner), `shared` (the owner and the people it is shared with) or `authenticated` (every signed-in user can open and duplicate it).
- **Members** are people a playlist is shared with: `viewer`s can open it; `collaborator`s can also add tracks, remove the tracks they added, and — when the owner allows it — remove any track (`can_remove`) and reorder (`can_reorder`). Members keep access while the playlist is `shared` or `authenticated`; making it `private` hides it from them without removing them from the list.
- Collaborators need `playlists.create`. Smart and source-managed playlists fill themselves, so they can only be shared to view. `collaborative` is true while a playlist has at least one collaborator.
- Renaming, describing, moving, sharing and deleting stay with the owner. `access` describes what the signed-in user can do (`role` ∈ `owner` | `collaborator` | `viewer` | `public`).
- **Conflict-safe edits:** entry changes lock the playlist row, so collaborators' changes apply one at a time and fractional positions never collide. Mutations accept an optional `expected_version`; a mismatch returns `409 conflict` with `details.current_version`.

- `GET /playlists` → `{ "folders": [Folder], "playlists": [Playlist], "liked_count": 12 }` — own playlists in sidebar order, then playlists shared with you, then others' `authenticated` playlists (each group by name).
- `GET /tracks/{id}/playlists?editable=` → `{ items: [Playlist] }`: playlists you can open that hold the track (not smart playlists); with `editable=true`, only those you can add to.
- `POST /playlists` (`playlists.create`) body `{ name, description?, folder_id?, visibility?, track_ids? }` → `201 Playlist`.
- `GET /playlists/{id}` · `PATCH /playlists/{id}` body any of `{ name, description, folder_id, visibility, expected_version }` · `DELETE /playlists/{id}`. A `PATCH` that only changes `visibility` also works on source-managed playlists.
- `GET /playlists/{id}/entries?sort=position|title|artist|album|duration|added&direction=asc|desc&q=&genre_id=&available=&limit=200&cursor=` (`available=true` leaves out slots whose track isn't in the library) → paginated `{ id, position, added_at, added_by, added_by_user: { id, username, display_name } | null, track: Track | null, unavailable_title, unavailable_artist }`. `genre_id` keeps tracks with that genre or a sub-genre (`404` for an unknown genre). Every order is paginated with `next_cursor`: `position` by key, the others are sorted by the database and paged by offset. Entries whose track is gone sort last. Entries whose track is no longer available keep their slot with `track: null` and the snapshot title/artist.
- `POST /playlists/{id}/tracks` body `{ track_ids?, album_id?, artist_id?, playlist_id?, before_entry_id?, after_entry_id?, skip_duplicates?, expected_version? }` → `{ added, skipped_duplicates, entry_ids, playlist }`. Inserts at the end unless a reference entry is given. Duplicates are kept unless `skip_duplicates`.
- `DELETE /playlists/{id}/entries/{entry_id}` · `POST /playlists/{id}/entries/remove` body `{ entry_ids, expected_version? }` → `Playlist`.
- `PATCH /playlists/{id}/order` body `{ entry_ids, before_entry_id?, after_entry_id?, expected_version? }` — moves the listed entries (in the given order) before/after the reference entry, or to the end. Ordering uses fractional keys, so a move rewrites only the moved rows.
- `POST /playlists/{id}/duplicate` body `{ name? }` → `201 Playlist` (works on any playlist you can view).
- `PUT /playlists/{id}/artwork` (multipart `file`; owner) → `Playlist` with `artwork_url` set: a custom cover instead of the generated mosaic. Images are validated like other artwork (JPEG, PNG, WebP, GIF; size and decompression-bomb limits); invalid files return `422`. `DELETE /playlists/{id}/artwork` goes back to the mosaic.
- `POST /playlists/{id}/merge` (owner or collaborator) body `{ playlist_ids: [1–20], skip_duplicates?: false, delete_sources?: false, expected_version? }` → `{ added, skipped_duplicates, deleted: [uuid], playlist }`. Appends the entries of the listed playlists (any you can open), in order and including unavailable slots. `delete_sources` deletes them afterwards, and is refused (`422`) unless you own every source and none is source-managed.
- `GET /playlists/{id}/export?format=m3u8|json|csv&paths=absolute|relative|url` → file download. M3U8 lists container paths by default; CSV values starting with `= + - @` are prefixed to prevent formula injection. A file in a remote library (Phase 31) has no path on the server: `paths=absolute` writes its storage key, `storage://<location id>/<key>`, which an M3U import into the same server matches back to the file.

**Sharing and activity**
- `GET /people?q=&limit=20` (`playlists.create`) → `{ items: [{ id, username, display_name }] }` — other active users whose username or display name contains `q`.
- `GET /playlists/{id}/members` → `{ owner, visibility, members: [{ user, role, can_remove, can_reorder, added_at }] }`. Only the owner and members can see it (`403` for others who can open the playlist).
- `PUT /playlists/{id}/members/{user_id}` (owner) body `{ role: "viewer" | "collaborator", can_remove?, can_reorder? }` → the member list. Adds or updates a member; a `private` playlist becomes `shared`. `422` for yourself, unknown or disabled users, collaborators without `playlists.create`, and collaborators on smart or source-managed playlists. The member is notified when they are added or become a collaborator.
- `DELETE /playlists/{id}/members/{user_id}` → `204`. The owner removes someone, or a member removes themselves to leave.
- `GET /playlists/{id}/activity?limit=50&cursor=` (anyone who can open it) → paginated `{ id, action, actor: { id, username, display_name } | null, details, created_at, updated_at }`, newest first. Actions: `created`, `duplicated` (`{ from }`), `merged` (`{ from: [names], count }`), `cover_changed`, `cover_removed`, `renamed` (`{ from, to }`), `description_changed`, `visibility_changed` (`{ from, to }`), `tracks_added` / `tracks_removed` (`{ count, tracks: [{ title, artist }] }`, at most five names), `reordered` (`{ count }`), `member_added` / `member_updated` / `member_removed` / `member_left` (`{ user: { id, name }, role, can_remove, can_reorder }`). Repeated additions, removals or moves by the same person within ten minutes are merged into one entry. Each playlist keeps its newest 1000 entries.
- When a collaborator adds or removes tracks, the owner gets a notification ("Sam added 3 tracks to “Road Trip”"), merged while unread.

**Folders** (`playlists.create` to create): `POST /playlist-folders` `{ name, parent_id? }` (nesting depth ≤ 4) · `PATCH /playlist-folders/{id}` `{ name }` · `DELETE /playlist-folders/{id}` (sub-folders are removed; their playlists move to the top level).

## Smart playlists ✅ (`playlists.create`)

A smart playlist is a playlist with `kind: "smart"` whose entries come from rules. Matching tracks are written as ordinary entries, so playing, sharing, exporting and duplicating work as for any playlist (a duplicate is an ordinary, editable copy). Adding, removing or reordering entries by hand returns `403`.

**Rules** are a tree: `{ "match": "all" | "any", "rules": [condition | group] }`, nested up to 4 levels, at most 50 conditions; a condition is `{ field, op, value?, value2? }`. `GET /smart-playlists/fields` lists every field with its operators, unit and range:

| Field | Kind | Operators |
|-------|------|-----------|
| `title`, `artist`, `album`, `composer` | text (accent/case-insensitive) | `eq`, `ne`, `contains`, `not_contains` (+ `empty`, `not_empty` for album and composer) |
| `artist_id`, `album_id` | exact entity | `eq`, `ne` |
| `genre` (includes sub-genres), `mood` (mood or activity), `language` (BCP 47), `tag` | reference | `eq`, `ne`, `empty`, `not_empty` |
| `year`, `duration` (s), `bpm`, `energy`, `danceability` (0-1, estimates), `loudness` (LUFS), `rating` (1-5), `bitrate` (kbps), `sample_rate` (Hz), `bit_depth` | number | `eq`, `ne`, `gt`, `lt`, `between`, `empty`, `not_empty` |
| `play_count`, `skip_count` | number | `eq`, `ne`, `gt`, `lt`, `between` |
| `key` | Camelot code (`8A`) | `eq`, `ne`, `empty`, `not_empty` |
| `added`, `last_played` | date | `in_last` / `not_in_last` (days), `before` / `after` (YYYY-MM-DD), and for `last_played` `empty` (never) / `not_empty` |
| `favorite`, `lossless`, `explicit` | boolean | `eq` (`explicit` also `empty`) |
| `format` | codec (`flac`, `mp3`, `opus`…) | `eq`, `ne` |

`ne` and `not_contains` also match tracks where the value is unknown. Listening fields (`last_played`, `play_count`, `skip_count`, `favorite`, `rating`) use the playlist owner's data. Rules referring to something deleted later keep the last entries and report `error`.

**Order and size:** `sort` ∈ `added`, `title`, `artist`, `album`, `year`, `last_played`, `play_count`, `rating`, `bpm`, `energy`, `duration`, `random` (stable until reshuffled), `release_date` (Phase 37), `sort_direction` `asc`/`desc`; `limit_tracks` (≤ 5000) and/or `limit_minutes`.

**Refresh:** a smart playlist is marked dirty when music is imported or goes missing, metadata, genres, moods or tags change, analysis or enrichment finishes, and when its owner listens, likes or rates something. Dirty playlists refresh within five minutes (`smart_playlists.refresh` schedule) and immediately when opened; every smart playlist also refreshes every six hours.

- `GET /smart-playlists/fields` → `{ fields: [{ name, label, kind, ops, personal, unit, minimum, maximum }], sorts, formats, keys, max_tracks, max_conditions, max_depth }`.
- `GET /smart-playlists/templates` → `{ items: [{ name, description, rules, sort, sort_direction }] }` — the specification's examples (Recently Added, Gaming Mix, Forgotten Favorites, Late Night, My 2000s Collection, Hidden Gems, Workout Mix) built from this library's genres and moods.
- `POST /smart-playlists/preview` body `{ rules, sort?, sort_direction?, limit_tracks?, limit_minutes? }` → `{ matched, track_count, duration_ms, tracks: [Track] (first 50) }`.
- `POST /smart-playlists` body `{ name, description?, folder_id?, visibility?, rules, sort?, sort_direction?, limit_tracks?, limit_minutes? }` → `201 SmartPlaylist` = `{ playlist: Playlist, rules, sort, sort_direction, limit_tracks, limit_minutes, matched, refreshed_at, error, uses_listening_data }`.
- `GET /smart-playlists/{id}` (anyone who can see the playlist) · `PUT /smart-playlists/{id}` (owner; same body as preview) · `POST /smart-playlists/{id}/refresh` · `POST /smart-playlists/{id}/reshuffle` (new random order). Rename, describe, move and share with `PATCH /playlists/{id}`.

## Recommendations and radio ✅ (`library.stream`)

Everything is built from tracks that are in the library and personal to the listener: their plays (recent plays count more, half-life 45 days), completions, skips, likes and ratings become affinities for tracks, artists, genres and moods. Tracks skipped in the last 14 days (and not played through since) and hidden tracks/artists are left out, the number of tracks per artist is limited (the `discovery.diversity` preference; relaxed for genres with few artists), and lists are ordered with a daily seed so they stay put for the day. Listeners with almost no history get a **cold start**: "Start here" (a varied first look led by what other people on this server play and rate), New in Your Library and mood mixes. Track similarity combines genres (with parent genres), moods, shared artists, sound (tempo with half/double time, energy, danceability, Camelot key) and era — a hand-built sound profile, not a machine-learned embedding.

**Collections** (rebuilt once a day per listener and time-zone offset, cached in Redis): `daily-1`…`daily-6` (one per favourite genre family, alternating familiar favourites and unplayed tracks that fit), `discover` (unplayed tracks that fit your taste), `daypart-<morning|afternoon|evening|night>` (what you usually play at this time of day; needs some history), `on-repeat` (most played in the last 30 days, or the `discovery.on_repeat_days` preference), `repeat-rewind` (played often 3–24 months ago, not in the last 60 days), `new` (added in the last 30 days, best fits first) and `mood-<slug>` (mood and activity mixes).

- `GET /recommendations/home?tz_offset=&refresh=` → `{ cold_start, sections: [{ id, title, subtitle, mixes: [{ id, kind, title, subtitle, track_count, artwork_urls }], tracks: [Track] }] }`. Sections: `made-for-you`, `on-repeat` and `new` (with their first tracks), `repeat-rewind`, `moods`. `tz_offset` is minutes east of UTC; `refresh=true` rebuilds today's set.
- `GET /mixes/{id}?tz_offset=` → `{ id, kind, title, subtitle, tracks: [Track] }`; `404` for a mix not in today's set.
- `POST /mixes/{id}/save` body `{ name? }` (`playlists.create`) → `201 Playlist` — an ordinary copy of the mix.
- `POST /mixes/refresh` → `204` — forget today's set (it is rebuilt on the next request).
- `GET /radio/track/{id}?limit=50&exclude=…` → `{ tracks }` — the seed first, then the most similar tracks; pass the ids already queued as `exclude` to continue the station without repeats.
- `GET /radio/artist/{id}?limit=50&exclude=…` → `{ tracks }` — the artist, related artists and similar tracks.
- `GET /artists/{id}/related?limit=12` (`library.view`) → `{ items: [{ id, name, artwork_url, score, reasons }] }` — by genre and mood profile, credits on the same tracks and listeners in common. `artwork_url` is the picture the artist's page shows: its own, else one of its album covers.
- `GET /recommendations/hidden` · `POST /recommendations/hidden` body `{ entity_type: "track" | "artist", entity_id }` · `DELETE /recommendations/hidden/{type}/{id}` — hidden items never appear in recommendations or radio (they stay in the library).

**Preferences** (`PUT /me/preferences`, `preferences.discovery`): `{ "diversity": "low" | "balanced" | "high", "on_repeat_days": 1-365 }` — 4, 2 or 1 tracks per artist in mixes of about 40.

## Custom tags ✅

Labels shared across the library ("road trip", "needs a better copy"), usable in smart playlists and browsing (`/tracks?tag_id=`).

- `GET /tags` (`library.view`) → `{ items: [{ id, name, slug, track_count }] }`.
- `POST /tags` body `{ name }` → `201` (`409` if the name exists, ignoring case and accents) · `PATCH /tags/{id}` · `DELETE /tags/{id}` (`metadata.edit`).
- `PUT /tracks/{id}/tags` body `{ tag_ids }` → the track's tags · `POST /tracks/bulk-tags` body `{ track_ids (≤ 1000), add_tag_ids, remove_tag_ids }` → `{ updated }` (`metadata.edit`). The track metadata payload includes `fields.tags`.

## Favorites (Liked Songs) ✅ (`library.stream`)

- `PUT /me/favorites/{type}/{id}` · `DELETE /me/favorites/{type}/{id}` — `type` ∈ `track`, `album`, `artist`, `playlist`; idempotent; `204`.
- `GET /me/favorites/tracks?limit&cursor` → paginated `{ liked_at, track: Track }`, newest first (Liked Songs).
- `GET /me/favorites/{type}/ids?ids=…&ids=…` → `{ "items": [uuid] }` — which of the given ids are liked.
- `PUT /me/ratings/track/{id}` body `{ rating: 1-5 }` · `DELETE /me/ratings/track/{id}` → `204`. `Track.rating` is the viewer's rating (or null).

## Devices and Sonara Connect ✅ (`library.stream`)

A device is one player: a browser, an app or a speaker. A browser keeps its device id in local storage, and only one tab per browser should hold the connection. A listener's devices see each other, hand playback over and control each other. The queue itself stays on the server (`/playback/queue`); Connect carries presence, playback state and commands. Presence and state live in Redis and expire. The device list is the only durable part.

**Device**
```json
{ "id": "uuid", "name": "Living room", "device_type": "browser", "client_name": "Sonara Web", "client_version": "0.1.0",
  "quality_override": null, "last_active_at": "…", "created_at": "…", "online": true, "active": false }
```
- `GET /devices` → `{ items: [Device] }`, most recently active first.
- `POST /devices` body `{ name, device_type?, client_name?, client_version?, capabilities? }` → `201 Device`.
  - `device_type` ∈ `browser` | `desktop` | `mobile` | `tablet` | `tv` | `speaker` | `other` (default `browser`).
  - `capabilities` is at most 2 KB.
  - A listener keeps at most 50 devices. Registering another forgets the device that has been away longest, never a connected one.
- `PATCH /devices/{id}` body `{ name?, quality_override?, remote_quality_override? }`. `quality_override` ∈ `original` | `lossless` | `high` | `standard` | `data_saver`, or `null` to clear it. Streams requested with this `device_id` use it unless the request names a quality. `remote_quality_override` (Phase 34, same values) applies on remote connections instead; devices list it too.
- `DELETE /devices/{id}` → `204`. Its open socket is closed with code 4404.
- `GET /playback/connect` → `{ devices: [Device], active_device_id, state, server_time }`. `server_time` lets clients advance a playing device's position without trusting their own clock. Removing the device that reported `state` clears it.
- `POST /playback/transfer` body `{ device_id, play: true }` → the same shape.
  - The device must be connected, otherwise `409`.
  - Every device receives a `transfer` event. The named device loads the queue and continues from `state.position_ms`, playing if `play` is true. The others stop.

**WebSocket** `GET /ws/connect?device_id=` (outside `/api/v1`, routed by the gateway)
- **Authentication:** the session cookie or `Authorization: Bearer`.
- **Origin:** browsers must connect from Sonara's own origin: the request's `Host`, `SONARA_PUBLIC_URL` or one of `SONARA_CORS_ORIGINS`. Other origins are refused at the handshake.
- **Close codes:** authentication problems are reported by accepting the socket and then closing it with 4401 (signed out, or no `library.stream`), 4403 (forbidden) or 4404 (unknown or removed device).
- **Session checks:** the session is re-checked every minute, so signing out closes open sockets.
- **Limits:** messages are JSON text of at most 16 KB. More than 100 messages in 10 s closes the socket (1008).
- **Presence:** ping every 25 s to stay listed as online. Presence expires after 75 s.

Client → server:
- `{ "type": "ping" }` → `{ "type": "pong" }`.
- `{ "type": "state", "state": { track_id, position_ms, duration_ms, playing, volume, shuffle, repeat, queue_version } }` reports what this device is playing.
  - `volume` is 0–1 and `repeat` is `off` | `all` | `one`. Unknown fields are dropped.
  - A device that reports `playing: true` becomes the active device.
  - A paused device that isn't active doesn't overwrite the active device's state.
  - The other devices receive `state`.
- `{ "type": "command", "target": device_id, "action": "play" | "pause" | "toggle" | "next" | "previous" | "seek" | "volume" | "shuffle" | "repeat", "value": … }`
  - `seek` takes milliseconds, `volume` 0–1, `shuffle` a boolean and `repeat` `off` | `all` | `one`.
  - The target must be one of your devices and connected. Only the target receives the command, as `{ type: "command", from, action, value }`.

Server → client:
- `hello` `{ device_id, devices, active_device_id, state, server_time }` on connect.
- `devices`: the same snapshot, sent whenever a device joins, leaves, is renamed or is removed.
- `active` `{ device_id }`.
- `state` `{ state: { …, device_id, updated_at } }`.
- `command`.
- `transfer` `{ device_id, play, state }`.
- `notification` `{ notification: Notification, unread }` when a new notification arrives (see Notifications).
- `error` `{ code, message }`, where `code` is one of `bad_message`, `too_large`, `bad_state`, `bad_command`, `unknown_device`, `device_offline` or `unknown_type`.

Several API replicas share Connect events through Redis pub/sub.

## Playback queue & history ✅ (`library.stream`)

- `GET /playback/queue` → `{ tracks: [Track], current_index, position_ms, shuffle, repeat_mode, context: { type, id } | null, version, updated_at }`. Unavailable tracks are dropped automatically.
- `PUT /playback/queue` body `{ track_ids (≤ 2000), current_index, position_ms, shuffle, repeat_mode, context?, expected_version? }` — replace the remembered queue. `context.type` is `album`, `artist`, `playlist`, `liked`, `search`, `queue` or (Phase 35) `collection`.
- `PATCH /playback/queue` body any of `{ current_index, position_ms, shuffle, repeat_mode, expected_version }`. Saving only `position_ms` leaves `version` unchanged, so `version` (and Connect's `queue_version`) changes only when the queue itself does. A new `current_index` without `position_ms` sets `position_ms` to 0: the saved position was the previous track's.
- `POST /playback/events` body `{ client_event_id, track_id, started_at, played_ms, final, context?, cached? }` → `{ recorded, counted, completed, skipped }`. `cached` (Phase 34, optional): the client played its own cached copy; it goes into the playback events' payloads (`client_cached`), with `network` (`local`/`remote`, from the client's address when the server knows its home networks), for Sonara Flow. A remote file is kept in the server's cache on play (`cache_on_play`) only once the play counts, not when it starts. Send progress during playback and once more with `final: true`. Rules: a play counts once `played_ms ≥ min(30 s, 50 % of duration)`; complete ≥ 90 %; a final report under 30 s that never counted is a skip; reports are idempotent per `client_event_id`; reported time is capped by the wall-clock time since `started_at`; overlapping plays of the same track are counted once. Nothing is stored when the user disabled history (`recorded: false`).
- `GET /me/history?limit&cursor` → paginated `{ played_at, played_ms, completed, track }` (counted plays, newest first).
- `DELETE /me/history?since=` — delete your listening history and statistics, or with `since` (ISO 8601) only plays that started at or after that moment; per-track statistics are rebuilt from what remains.
- `GET /me/export` → a JSON download (`sonara-<username>-<date>.json`) with everything Sonara keeps about you: account and preferences, playlist folders, your playlists with their tracks (and smart playlist rules), favorites, ratings, items hidden from recommendations, devices, per-track statistics and the complete listening history, and the equalizer (saved presets and songs' own EQs, `equalizer: { presets, songs }`). Tracks are described by title, artists, album, duration, ISRC and MusicBrainz id so the file is useful outside Sonara. Passwords, session tokens and other users' data are never included. `format` is `sonara-user-export`, `version` 1.

## Equalizer ✅ (`library.stream`)

Phase 32. The web player builds every band as a Web Audio `BiquadFilterNode`, so the band types and their behaviour are the browser's. Everything here belongs to the person signed in; nobody else can read or change it.

**Band** `{ type, freq, gain, q, enabled }`:
- `type` ∈ `peaking` | `lowshelf` | `highshelf` | `lowpass` | `highpass` | `notch`.
- `freq` 20–20000 Hz (stored to 0.1 Hz); `gain` −24 to +24 dB (stored to 0.01 dB; only peaks and shelves use it; default 0); `q` 0.1–20 (stored to 0.001; default 0.71). Shelves keep `q` but browsers give them a fixed slope (Q 0.71); low and high pass take `q` as a plain quality factor (0.71 is a Butterworth response). `enabled` defaults to `true`.
- Unknown fields are refused (`422`).

**Chain** `{ bands: [Band] (at most 16, applied in order), preamp_db (−24 to +12, default 0) }`.

**The default EQ** lives in the preferences (`PUT /me/preferences`), as `preferences.playback.eq` = Chain + `{ enabled, auto_gain }`: `enabled: false` bypasses every equalizer (songs' own too); `auto_gain: true` lowers the level by the highest point of the curve heard (preamps included), so the EQ can't push anything over 0 dB. `422` names the first invalid field (`playback.eq.bands.0.gain: …`). The player also keeps `playback.eq_preset` (a built-in preset's key, `saved:<preset id>` or `custom`) and `playback.eq_gains` (the 10 graphic gains, 32 Hz to 16 kHz) for players from before Phase 32.

**Presets** (named curves the person saved):
- `GET /me/eq-presets` → `{ items: [EqPreset] }`, by name. `EqPreset` = Chain + `{ id, name, created_at, updated_at }`.
- `POST /me/eq-presets` body Chain + `{ name }` (1–60 characters; spaces collapsed) → `201 EqPreset`. A name the person already uses (ignoring case) → `422` on `name`; more than 100 presets → `409`.
- `PATCH /me/eq-presets/{id}` body any of `{ name, bands, preamp_db }` → `EqPreset` (rename, or save a new curve into it).
- `DELETE /me/eq-presets/{id}` → `204`. Someone else's preset → `404`.

**Songs' own EQ** (it plays while that song is heard, on every device):
- `TrackEq` = Chain + `{ track_id, mode, updated_at }`. `mode` = `replace` (the song's EQ instead of the default) or `layer` (the default EQ, then the song's, in series).
- `PUT /me/track-eq/{track_id}` body Chain + `{ mode }` → `TrackEq` (creates or replaces it). `404` for a track that doesn't exist or that the person's content restrictions hide.
- `DELETE /me/track-eq/{track_id}` → `204` ("use the default for this song"; nothing to do when there is none).
- `GET /me/track-eq/lookup?ids=…&ids=…` (at most 50) → `{ items: [TrackEq] }` for those that have one; the player asks for the current and the next song at once. Songs the person can no longer see are left out.
- `GET /me/track-eq?limit=1-100&cursor=` → `{ items: [{ track: Track, eq: TrackEq }], next_cursor, total }`, most recently changed first.
- Deleting a track or the person removes their songs' EQs and presets.

## Listening statistics ✅ (`library.stream`)

Statistics are personal and computed from the listener's own history. **Listening time** is the sum of `played_ms` over every listening event in the period (counted or not); a **play** follows the play-counting rules above; **artists** are the artists credited with the performance, so a duet counts for both; a track counts for each of its effective genres. Phase 33: a recording's own `performer` or `cover_artist` credits that name a library artist (with its `featured` credits) win; otherwise a same-performance edit (nightcore, sped up, slowed, remaster…: every version type it has keeps the original performance) with a confirmed `derived_from` link counts for the primary and featured artists of the recording it was made from, never for its editor (the channel the file credits); otherwise the track's primary and featured artists. Credits Sonara derived from a link stop counting when the link is rejected. This applies to every period, past ones included, and to Rewind (top and rising artists, new favorites, the favorite-artists playlist, the quiz). **Songs** (compositions) count plays of recordings with a confirmed link only, in statistics and Rewind alike; a recording performing several songs (a mashup, a medley) counts for each.

Every endpoint takes a period: `range` ∈ `7d` | `30d` (default) | `90d` | `365d` | `all`, or an explicit `year` (and optionally `month`), plus `tz` (IANA name, default `UTC`) for days, hours and weekdays. Responses include `period` = `{ key, start, end, first_day, last_day, days, tz }`; for the current year or month, `last_day` is today. An unknown `tz` or a `month` without `year` returns `422`.

- `GET /statistics/overview` → `{ period, listening_ms, plays, completed, skips, tracks, artists, albums, active_days, daily_average_ms, current_streak, longest_streak, top_hour, genre_count, genre_diversity, new_artists, first_played_at, history_enabled }`.
  - `daily_average_ms` divides listening time by the days in the period.
  - Streaks are `{ days, start, end }` (local dates): `longest_streak` within the period, `current_streak` over all time, still alive when the last listening day was yesterday.
  - `top_hour` (0–23) is the hour with the most listening time.
  - `genre_diversity` is the normalized Shannon entropy of plays across genres (0 = one genre, 1 = perfectly even; `null` without genre data).
  - `new_artists` counts artists first played ever during the period.
- `GET /statistics/tracks?order=plays|time|skips&limit=50` → `{ items: [{ track: Track, plays, listening_ms, skips, last_played_at }] }`. `order=skips` lists the most frequently skipped tracks.
- `GET /statistics/artists?limit=50` → `{ items: [{ artist: { id, name, artwork_url }, plays, listening_ms, tracks }] }`.
- `GET /statistics/albums?limit=50` → `{ items: [{ album: { id, title, artist, year, artwork_url }, plays, listening_ms }] }`.
- `GET /statistics/compositions?limit=50` → songs across all their versions (see [Recording versions](#recording-versions-and-relationships-)).
- `GET /statistics/genres?limit=50` → `{ period, items: [{ genre: { id, name, slug }, plays, listening_ms, share }], genre_count, diversity }`.
- `GET /statistics/history?bucket=hour|weekday|day|month|year` → `{ period, bucket, items: [{ key, plays, listening_ms }] }`, zero-filled. Keys: hour `0`–`23` (most active listening hours), ISO weekday `1` (Monday)–`7`, day `YYYY-MM-DD` (daily totals; at most 731 days), month `YYYY-MM` (monthly trends), year `YYYY` (yearly trends).
- `GET /statistics/discoveries?limit=50` → `{ items: [{ artist, first_played_at, plays }] }` — recently discovered artists: first played ever during the period, newest first, with their plays in the period.

**Sonara Wrapped** (deprecated: use [Rewind](#sonara-rewind--librarystream), which replaces it; these endpoints keep working for older clients)
- `GET /statistics/wrapped?year=&month=&tz=` → a year or month in review: `{ period, available, listening_ms, minutes, plays, completed, skips, tracks, artists, albums, active_days, new_artists, top_tracks, top_artists, top_albums, top_genres (five of each), genre_count, genre_diversity, top_hour, top_weekday, busiest_day: { key, plays, listening_ms } | null, longest_streak, first_play: { track, played_at } | null, months: [12 monthly buckets for a year, empty for a month], previous_listening_ms }`. `available` is false when there are no plays. `previous_listening_ms` is the previous year's or month's listening time, for comparisons.
- `GET /statistics/wrapped/periods?tz=` → `{ items: [{ year, plays, months: [{ month, plays }] }] }`, newest first: the years and months that have plays.
- Share cards are drawn by the client from this data. They show only the listener's own figures and artwork, never the server's address or other users.

## Developer access, Now Playing and widgets ✅

The guide for integrations (authentication, scopes, events protocol, examples, widgets, limits) is
[DEVELOPERS.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/DEVELOPERS.md). Endpoints:

**Now Playing** (`library.stream`; API keys: `playback:read`)
- `GET /me/now-playing` → `{ playing, status (playing | paused | stopped), track: { id, title, artists: [{ id, name }], album: { id, name, release_year, artwork_url }, duration_ms, genres, explicit, url } | null, playback: { position_ms, started_at, updated_at, playback_rate, shuffle, repeat, volume } | null, music_video: { available }, device: { id, name, type } | null }`. A paused state older than 30 minutes counts as stopped. Clients compute the position from `position_ms` + time since `updated_at` while playing.
- `GET /me/recently-played?limit=20` → `{ items: [{ played_at, track }] }`.
- `GET /me/playback` → Now Playing plus `devices` (the Connect device snapshot).

**API keys** (signed-in sessions only; keys can't manage keys)
- `GET /me/api-keys` → `{ items: [{ id, name, prefix, scopes, created_at, last_used_at, expires_at, revoked_at }], scopes }`.
- `POST /me/api-keys` body `{ name, scopes, expires_in_days? }` → `201` with `token` (`snr_…`, shown once). Scopes: `playback:read`, `playback:write`, `library:read`, `library:write`, `playlists:read`, `playlists:write`, `statistics:read`, `downloads:read`, `downloads:write`, `imports:write`, `library:scan` (start and follow library scans), `inbox:write` (`POST /inbox/uploads`), `flow:run` (`POST /flow/workflows/{id}/run`: run a Sonara Flow workflow you can run). `analysis:write` and `automation:events` exist only on modules' service keys. At most 25 active keys.
- `DELETE /me/api-keys/{id}` → the revoked key; deleting a key that is already revoked removes it for good (`204`).
- With `Authorization: Bearer snr_…` a request acts as the owner within the key's scopes, matched by method and path; outside them `403` (`details.missing_scope`, or `details.api_key` for things keys can never do: accounts, sessions, administration, settings, keys, widgets, privacy). Revoked or expired keys get `401`.

**Public profile** (signed-in sessions only)
- `GET /me/public-profile` → `{ handle, now_playing, history, statistics, hide_explicit, hidden_artist_ids, hidden_playlist_ids, private_until, private_session }`. Everything is off by default; explicit tracks are hidden by default.
- `PUT /me/public-profile` body (any subset; the read-only `private_until` and `private_session` are ignored, so a GET response can be sent back) `{ handle (3–32 of a-z 0-9 - _, starting with a letter or digit), now_playing, history, statistics, hide_explicit, hidden_artist_ids, hidden_playlist_ids, private_minutes (start a private listening session; 0 ends it) }`. Handles are unique (case-insensitive) and never default to the login name.

**Public endpoints** (no sign-in; 240 requests per minute per address; `404` unless shared)
- `GET /public/users/{handle}/now-playing` → Now Playing without device, volume or links into the app; explicit tracks (unless allowed), hidden artists and private sessions show as not playing.
- `GET /public/users/{handle}/recently-played?limit=` (needs `history`), `GET /public/users/{handle}/statistics` (needs `statistics`; 30-day totals, top five tracks and artists), `GET /public/users/{handle}/now-playing.svg`.
- `GET /public/artwork/{id}?sig=&size=` — artwork from public responses; links are signed with the server's key.

**Widgets**
- `GET /me/widgets` → `{ items: [{ id, name, prefix, token, options, allowed_domains, created_at, last_used_at, revoked_at }], defaults, fonts }` — `token` (`wgt_…`) is the public identifier in every embed URL (kept encrypted so its owner can copy the codes again; `null` once revoked); `POST /me/widgets` body `{ name, options, allowed_domains }` → `201` widget; `PATCH /me/widgets/{id}`; `DELETE /me/widgets/{id}` revokes (and removes a widget that is already revoked, `204`); `POST /me/widgets/preview` body `{ options }` → `{ svg, data }` for a live preview.
- Options: `{ theme (dark | light), background (#rrggbb | null), transparent, accent, radius (0–32), layout (compact | expanded), font (system | serif | mono | rounded), show_artwork, show_progress, show_artist, show_album, show_duration, when_idle (last_played | message | hide), idle_message, link_back }`. Allowed domains: host names, `*.example.com` for subdomains.
- `GET /public/widgets/{token}.json` (`{ now_playing, last_played, options }`, CORS only for allowed domains), `.svg`, `.png`, `.html` (iframe/OBS; `frame-ancestors` limited to allowed domains), `.js` (inserts the iframe), `/events` (server-sent events with fresh JSON on playback changes). Revoked tokens get `404`.

**Events**
- `GET /api/v1/ws` (WebSocket) and `GET /api/v1/events?channels=&since=` (server-sent events): see [DEVELOPERS.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/DEVELOPERS.md#real-time-events). Event `{ id, type, version: 1, ts, seq, session_id, payload }`; the last 200 events per user are kept for a day for recovery.
- An API key opens either with any channel scope (`playback:read`, `library:read`, `playlists:read`, `downloads:read`); each channel then needs its own scope. Modules' service keys get the channels their grants cover (see Modules).
- Sonara's own widget page (`.html`) follows `/public/widgets/{token}/events` and polls the JSON every 15 seconds only while that stream is down.

## Sonara Rewind ✅ (`library.stream`)

Your listening, told as a story: for a week, month, quarter, year, all time or any date range, from your own history on this server only. Cards appear only when there is enough data (a period needs at least 5 plays; most cards have their own minimum); nothing is estimated and nobody is compared with anyone. Rewind replaces Wrapped.

**Periods** (`{period}` in paths): `2026` · `2026-Q4` · `2026-11` · `2026-W47` (ISO week) · `all` · `2026-01-15..2026-03-31` (custom, up to ten years). Days follow the user's time zone (`timezone` in `PUT /me/preferences`, set in Settings → Profile, or `?tz=`; UTC when neither is set).

**Archive.** Finished weeks, months, quarters and years are stored the first time they are built (and every six hours by the `rewind.finalize` schedule, which also notifies the user, category `rewind`, when their year or month is ready). Stored reports, and the track lists of their playlists, stay exactly as they were, even when metadata or history change later, until the user regenerates them. Running periods, all-time and custom ranges are computed live.

**Report** = `{ version, kind (week | month | quarter | year | lifetime | custom), period: { key, start, end, first_day, last_day, days, tz }, totals: { listening_ms, plays, completed, skips, tracks, artists, albums, active_days }, available, cards: [Card], personality, personality_hidden, hidden_cards (Phase 33: the version insights the user turned off), metrics, finalized, stored, generated_at }`. Cards, each `{ type, … }`, in this order when present (the version cards, listed under Recording versions, come last):

| `type` | Fields |
|--------|--------|
| `listening_time` | `minutes`, `hours`, `previous_minutes` (the previous period, when it has data) |
| `variety` | `tracks`, `artists`, `albums` (unique) |
| `albums_discovered` | `count` (albums first played ever in the period) |
| `top_track` / `top_artist` / `top_album` | the most played (2+ plays) with `plays` and four `runners_up` |
| `top_genre` | `genre`, `share`, `others` |
| `top_decade` | `decade` (`1980s`), `share` (of plays of dated tracks) |
| `longest_streak` | `days`, `start`, `end` (2+ days) |
| `busiest_day` | `date`, `minutes`, `plays` (the day with the most listening time; any period length, lifetime included) |
| `top_hour` | `hour` (0–23) |
| `first_track` / `last_track` | `track`, `played_at` |
| `repeat_day` | the most repeated track in a single day: `track`, `date`, `plays` (3+) |
| `rising_artist` | the largest increase over the previous period: `artist`, `plays`, `previous_plays` |
| `new_favorites` | artists first heard in the period with 3+ plays |
| `genre_shift` | `gained` / `lost`: `{ genre, from, to }` (share change of 5+ points; both periods need 20+ plays) |

Tracks, artists and albums in cards are snapshots `{ id, title/name, artists, album, album_id, artwork_id, year }`.

**Personality** (optional, entertainment only) = `{ code, name, summary, reasons: [text], runner_up, note }` or `null` when no pattern stands out (and below 20 plays): The Night Owl (35%+ of plays between 10 pm and 4 am), The Genre Explorer (12+ genres and an evenness of 0.75+), The Nostalgic Listener (40%+ of plays of dated music were of songs 20+ years old), The Repeat Button (one track is 10%+ of plays, or 10+ plays of one song in a day), The Soundtrack Collector (25%+ of plays are of soundtracks and scores), The Electronic Dreamer (40%+ of plays are electronic music), The Album Completionist (80%+ of the tracks of 3+ albums with five or more tracks), The Musical Time Traveler (4+ decades with 10%+ each). Genre shares count each play once, whatever number of matching genres its track has. The strongest pattern relative to its threshold wins. `reasons` name only the patterns that met their thresholds, with the threshold, and `summary` matches the value (“Most of your listening…” only above 50%). Reports made before version 2 keep the wording they were stored with until regenerated. Users can hide it: `preferences.rewind.show_personality = false` (`PUT /me/preferences`) returns `personality: null` and `personality_hidden: true` from every report (stored ones keep it, so turning it back on shows it again) and `personality: null` in the archive.

- `GET /rewind/{period}?tz=` → `Report`.
- `POST /rewind/{period}/regenerate` → `Report` — rebuild and replace a stored report and its frozen playlists.
- `GET /rewind/periods?tz=` → `{ tz, years: [{ year, plays, quarters: [{ quarter, plays }], months: [{ month, plays }] }], weeks: [{ key, year, week, first_day, plays }] }` — `weeks` lists every ISO week with listening, newest first (`year` is the ISO week-numbering year).
- `GET /rewind/archive` → `{ items: [{ period_key, kind, first_day, last_day, available, minutes, plays, artists, top_track, top_artist, personality, generated_at }] }` — stored reports, newest first, for revisiting and comparing.
- `GET /rewind/{period}/playlists` → `{ items: [{ key, name, description, track_ids, track_count }], frozen }` — collections with at least 5 available tracks: `top_100`, `favorite_artists` (three songs from each of your top ten artists), `discovered_genre`, `forgotten_favorites` (loved before, not played in the last three months of the period), `year_in_music` (top eight of each month), `late_night`, `discoveries` (first heard in the period), `most_repeated`. For a finished week, month, quarter or year (`frozen: true`) the track ids were stored with the report when it was finalized (a finished period is finalized the first time its report or playlists are asked for); tracks that no longer exist or can't be played are left out, and the lists are rebuilt only by `POST …/regenerate`. Running periods, all time and custom ranges are built from the history as it is now (`frozen: false`).
- `POST /rewind/{period}/playlists/{key}` body `{ name? }` (`playlists.create`) → `201 { playlist_id, name }` — save a collection (the same tracks as listed) as a normal, private playlist.

**Quizzes.** Personal quizzes are made from your listening in a period (all time by default); challenges from the library. Every question has exactly one right answer, checked when it is generated: choices are compared by their folded labels (songs as “title — artists”, also by core title and artists, so two versions of one song are never both offered; artists by folded name), the statistic or date a question names is held by one choice only, and album covers never come with an album that has the same (content-addressed) artwork or core title. Types:

- `guess_song` — a clip; which song?
- `guess_artist` — a title (and a clip); who performs it?
- `album_cover` — a cover; which album?
- `most_played` — which of four songs you played most (distinct counts; copies of one song are counted together).
- `listening_time` — your hours to the nearest hour, in four adjacent ranges that share no boundary (“10 to 12 hours”, “13 to 15 hours”).
- `timeline` — which artist *or song* (of those played in the period) you discovered first, ever; the four were first played on different days.
- `release_year` — when a recording came out (songs released again under another year are skipped).
- `genre_challenge` — a clip of a track that belongs to one genre family only.
- `reverse_rewind` — a real statistic of the period (plays, minutes listened, days listened or peak month) → which song *or artist*.

Difficulty, for personal quizzes: `easy` (your most played music, 15 s clips), `normal` (all you played, 10 s), `hard` (less played music, 5 s, closer choices: distractors drawn from the tracks most similar to the answer, neighbouring play counts, discovery dates and statistics, closer release years), `expert` (rarely played music, 3 s, the most similar tracks first: similar artists and sound by the library similarity used for radio, release years one apart). Challenges pick songs at random from the library, so there difficulty changes only the clips, how close the distractors are and the release-year spread. Questions with a clip are made only when FFmpeg is installed.

**What a client sees of a question** reveals nothing that identifies the answer: `{ index, type, prompt, media: { clip?: { url, duration_s }, cover?: { url } }, choices: [{ label }] }`. There are no track, album, artist or artwork ids; clips and covers come from quiz-scoped URLs (below) that check the quiz is yours. Correct answers stay on the server and are revealed one at a time, after each answer. Questions are served one at a time and in order; the server records when each one was first served and measures the time bonus from then (the client's clock is never used).

Scoring: points = 100 × difficulty (1, 1.5, 2, 3) × (1 + streak bonus + time bonus), where the streak bonus is +10% per right answer in a row after the first (up to +50%) and the optional time bonus is up to +50% for answering at once, shrinking to nothing over ten seconds from when the question was first served (an audio question's clip length is not counted). Achievements: `first_quiz`, `perfect_round`, `streak_5`, `expert_clear`, `regular` (ten quizzes), `challenger`. Practice rounds (below) earn none and set no high score.

**Quiz** = `{ id, period, difficulty, challenge_id, time_bonus, practice, question_count, next_question, answers: [{ question, choice, correct, points, elapsed_ms }], score, correct, streak, finished_at }`.

- `POST /rewind/quizzes` body `{ period?, difficulty, count (3–20), time_bonus }` → `201 Quiz`. `422` when there isn't enough listening or music yet.
- `GET /rewind/quizzes/{id}` → `Quiz` (your own only).
- `GET /rewind/quizzes/{id}/questions/{n}` → the question as above. The next unanswered question starts its clock the first time it is fetched (fetching it again doesn't restart it); answered ones can be fetched again; a later one is `409`.
- `GET /rewind/quizzes/{id}/questions/{n}/clip?formats=&quality=&bitrate=&device_id=` → audio: only the question's seconds, cut on the server with every tag and picture removed, encoded with the same format negotiation as `/tracks/{id}/stream` (the transcode it would make, or else the server's transcoding codec, or the first of `formats` it can make, at up to the high-quality bitrate). Cached with the transcodes. `404` for a question that wasn't served yet or has no clip, `503` without FFmpeg. Challenge attempts are quizzes, so this covers challenges too.
- `GET /rewind/quizzes/{id}/questions/{n}/cover?size=` → the question's cover image (`404` before the question is served).
- `POST /rewind/quizzes/{id}/answers` body `{ question, choice }` → `{ correct, correct_choice, explanation, points, score, streak, elapsed_ms }`. Questions are answered in order; `409` when answered before, out of order or finished. `elapsed_ms` is measured by the server (null if the question was never served); an `elapsed_ms` sent by older clients is ignored.
- `POST /rewind/quizzes/{id}/finish` body `{ leaderboard? }` → `{ score, correct, questions, accuracy, best_streak, high_score, new_high_score, achievements: [{ code, name }], practice, on_leaderboard }`.
- `GET /rewind/achievements` → `{ items: [{ code, name, earned_at }], high_scores: { difficulty: score } }` (practice rounds left out).

**Challenges** are shared quizzes about the library (not anyone's history): guess the song, artist, cover, year or genre. Only a person's first attempt counts: `POST …/quiz` resumes an unfinished attempt (its clock keeps running), and once the first attempt is finished every new attempt is `practice: true`, which never reaches the leaderboard.
- `POST /rewind/challenges` body `{ name, difficulty, count, days (1–90) }` → `201 { code, name, difficulty, questions, expires_at, attempt }` — share the code.
- `GET /rewind/challenges/{code}` → the same summary; `attempt` is your first attempt `{ quiz_id, finished, score, correct, on_leaderboard, practice_attempts }` or `null`. `POST /rewind/challenges/{code}/quiz` → `201 Quiz` (`409` after it expired).
- `GET /rewind/challenges/{code}/leaderboard` → `{ items: [{ rank, name, score, correct, questions }] }` — participants who finished their first attempt with `leaderboard: true` (opt-in), shown by display name, with score and right answers from that one attempt; visible only to people who took the challenge (and its creator).

**Sharing.** Share cards (story, square, wide) are drawn by the client from report data and can be downloaded as PNG, sent to the system share sheet (Web Share with the image file, where the browser supports it) or copied to the clipboard as an image (for posts, chats and personal websites). They show only the listener's own figures, artwork and (if they choose) display name — never the server's address, usernames, file paths or keys; the share sheet gets only the image and a title, no link.

## Playlist imports ✅ (`imports.create`)

Workflow: upload or paste → background matching against the local library → review → apply as an ordered playlist. Imports are private to their owner.

- `POST /imports/file` (multipart: `file`, optional `name`, optional `after_match`) → `201 { "items": [Import] }`. Accepts a Spotify account-data export (`Playlist1.json` — one import per playlist — or `YourLibrary.json`), CSV (Exportify columns or generic `title`/`artist`/`album`/`duration`/`isrc`), Sonara's JSON export, M3U/M3U8, or plain text. Max 10 MB / 10 000 tracks.
- `POST /imports/text` body `{ name, text, after_match? }` — one track per line: `Artist - Title`, `Title by Artist`, or a Spotify track link.
- `POST /imports/spotify` body `{ url, name?, after_match?, folder_id?, folder_name? }` → `201 Import` — imports a Spotify playlist by link through your [Spotify connection](#spotify-integration-) (`source_type: "spotify_api"`, ISRCs included). Only playlists you own or collaborate on can be read (Spotify API rules since 2026); others return `422` with that explanation. Without a connection, `422` points to Settings → Integrations or a data export. `folder_id` (one of your playlist folders, else `422`) or `folder_name` (a top-level folder with that name in any case, made if there is none; not both) is remembered on the import (`Import.folder_id` / `Import.folder_name`) and used when its playlist is created; a folder named this way is only made then.
- `GET /imports` · `GET /imports/{id}` → `Import` = `{ id, name, description, source_type, source_ref, state, playlist_id, total, matched, review, unmatched, skipped, error, created_at, finished_at }`; `state` ∈ `queued` | `matching` | `ready` | `applied` | `failed` | `cancelled`.
- `GET /imports/{id}/entries?status=&limit=100&cursor=` → paginated `{ id, position, title, artists, album, duration_ms, isrc, source_url, status, decision, score, factors, track: Track | null, candidates: [{ score, factors, track }] }`. `status` ∈ `matched` (linked) | `review` (suggested, not linked until accepted) | `unmatched` | `rejected` | `skipped` | `pending`. `decision` ∈ `auto` | `review` | `manual` | `user` | `file` (an M3U path pointing at a library file).
- `POST /imports/{id}/entries/{entry_id}/decision` body `{ action: "accept" | "select" | "reject" | "skip", track_id? }` — `select` links a track you choose.
- `POST /imports/{id}/approve` body `{ min_score? }` — accept every review suggestion at or above `min_score` (default: the review threshold).
- `POST /imports/{id}/apply` body `{ name?, folder_id?, folder_name? }` → `{ import, playlist }`. Creates an `imported` playlist in the original order; entries that are not matched keep their slot as unavailable. Later decisions and retries update the slots. The playlist goes into the folder chosen at import (a remembered folder deleted since means the top level); sending `folder_id` or `folder_name` replaces that choice, and `folder_id: null` alone means the top level.
- `DELETE /imports/{id}` — delete an import and its entries (a playlist created from it is kept).
- **What happens after matching** (`after_match` on every way of creating an import, default `match`): `match` only matches against the library; `find` then searches sources for the entries that aren't matched, exactly like `POST /imports/{id}/find` with `all_unmatched` (needs the `acquisition` demo feature: guests get `403 demo_restricted`); `download` also queues the confident matches (needs `acquisition.request`, else `403` when creating the import). A YouTube playlist or channel import with `download` requests each missing entry's own video instead of searching, and reports `after_match_result: { queued, already_present, not_authorized }`. The step runs once, when matching first finishes (a retry doesn't repeat it); `import.find.auto` is `true` for a search it started, and the import's notification is sent when the search is done. Imports carry `after_match` and `after_match_result`.
- `POST /imports/{id}/find` body `{ entry_ids?, all_unmatched?, download? }` → `202 { searching, import }` — searches YouTube (YouTube Music songs first, then regular results) for entries that are not in the library and scores every result with the matching engine against the imported title, artists, album and duration. Each entry gets `found_candidates` (`[{ url, title, artist, channel, duration_s, score, factors }]`, best first), `found_score`, and `found_url` when the best score reaches the review threshold. With `download: true` (needs `acquisition.request`), candidates at or above the auto threshold are queued for acquisition, still subject to the authorized-source policy. Progress is reported in `import.find` (`{ total, done, found, queued, not_authorized, download, finished }`) while the import is `queued`/`matching`. Entries imported from Jamendo, the Internet Archive or a feed aren't searched for: their own source is the candidate (`score: 100`, `factors: { own_source: true }`, `channel` = the service).
- `POST /imports/{id}/entries/{entry_id}/acquire` body `{ url }` (`acquisition.request`) → `201 Download` — download a chosen candidate.
- `POST /imports/{id}/retry` — re-run matching for entries that are not matched yet (e.g. after adding music). `POST /imports/{id}/cancel`.

**Matching.** Candidates come from ISRC/MusicBrainz identifiers and accent-insensitive trigram search. Scores combine title (version decorations removed), artists (featured and collaboration credits understood), duration and album, using only factors both sides provide. Version markers are compared explicitly: live, remix, acoustic, instrumental, karaoke, demo, sped up, slowed, cover and extended versions never auto-link to a different version; remaster/radio-edit labels and clean/explicit differences lower confidence to review. Only exact (normalized) titles or shared identifiers can auto-link. **`factors` keys** (only present when compared): `identifier` (`isrc` | `musicbrainz` | `file_path`) for identifier matches; otherwise `title` and `artist` similarity (0–1), `album` similarity and `duration` score (0–1) when both sides have them, `duration_delta_s` (seconds or null), `version_mismatch` (list such as ["live"]), `edition_mismatch` (list such as ["remaster"]), `explicit_mismatch` (true), `fuzzy_title` (true: the title is similar but not identical, so it cannot auto-link). Thresholds live in the `matching` settings group: `{ "auto_threshold": 95, "review_threshold": 80 }`.

## Acquisition ✅

Acquisition only works for sources an administrator has authorized, and only into an enabled, writable **managed** library. Sonara never handles DRM-protected, private, members-only, age-gated or region-blocked media: such items fail with `failure_kind: "unavailable"`.

**Authorized sources** (`acquisition.manage` to change, `acquisition.request` to view)
- `GET /acquisition/sources` → `{ items: [{ id, provider, scope_type, scope_value, label, notes, created_at }] }`.
- `POST /acquisition/sources` body `{ scope_type: "video" | "track" | "playlist" | "channel" | "provider", url?, provider? (youtube | jamendo | internet_archive | soundcloud | feeds; for `provider` scope), label?, notes?, confirm_all? }` — `provider` (everything from that service) requires `confirm_all: true`. Channel grants are checked after resolving an item's channel. Per service:
  - YouTube: `video`, `playlist`, `channel` links.
  - Jamendo: `track` (a track link) or `channel` (an artist link). Tracks whose artist doesn't allow downloads always fail with `failure_kind: "policy"`.
  - Internet Archive: `track` (an `archive.org/download/<item>/<file>` link) or `channel` (an item: `archive.org/details/<item>`, or its file list `archive.org/download/<item>`). Items without a Creative Commons or public-domain `licenseurl` aren't downloaded while the acquisition setting `archive_open_license_only` is on (the default), except files of the demo playlist's item (`SONARA_DEMO_PLAYLIST`, chosen by the operator); access-restricted items never are.
  - Feeds: `channel` with the feed's address (it is fetched to check it is a feed); `track` for one item.
  - SoundCloud (needs app credentials): `track` (a track link, resolved through the API) or `channel` (an artist link). Only tracks whose artist made them downloadable are downloaded (`failure_kind: "policy"` otherwise); the API token goes only to `api.soundcloud.com`, never to the file host it redirects to.
- `DELETE /acquisition/sources/{id}` (revoke).
- `GET /acquisition/status` → `{ enabled, paused, require_approval, destination, destination_error, providers: [{ provider, … }], counts }` — YouTube reports `{ provider, status, yt_dlp_version, js_runtime }`; Jamendo, the Internet Archive, SoundCloud and feeds `{ provider, name, available, reason }`.

**Downloads** (`acquisition.request`; approve needs `acquisition.approve`; pause/resume needs `acquisition.manage`)
- `POST /downloads` body `{ url, playlist_id?, priority?, split? }` → `201 Download` (single videos; playlists go through `POST /imports/youtube`). There is one job per source: an identical active request returns the existing job, and a request for a source with an earlier finished, failed or cancelled job brings that job back (requeued, or `skipped` when the item is in the library) instead of adding another. An item already in the library returns a `skipped` job (`message: "Already in your library."`). `403` with `details.reason: "not_authorized"` when no grant could apply. The track goes into `playlist_id` only when it is one of your own custom or imported playlists (not a smart or synced one).
- **Split after downloading** (Phase 35): `split: { replace_in_playlist?: true, same_artist?: false }` says it's a whole album or mix. See [Split a download into tracks](#split-a-download-into-tracks-phase-35). `Download.split` is then `{ state, replace_in_playlist, same_artist, import_id, message }` (null for a plain download). `422` (`split`) for a video download.
- `GET /downloads?state=…&state=…&limit=200` (at most 500) → `{ items: [Download], counts: { state: n }, paused }`: running first, then by priority, newest first (ties by id, so the order is stable); `counts` covers every job, whatever `state` filters. `GET /downloads/{id}`.
- `POST /downloads/{id}/approve` · `/cancel` · `/retry` · `PATCH /downloads/{id}/priority` `{ priority }` (−10…10) · `POST /downloads/retry-failed` · `POST /downloads/clear` (completed, skipped, cancelled) · `POST /downloads/clear-all` (`acquisition.manage`: cancels running downloads and removes every other job; subscriptions queue what they still miss at their next sync) · `POST /downloads/bulk` body `{ action: cancel|retry|remove|approve, ids? (≤ 1000) | states? }` → `{ affected }`: acts on the picked downloads or on every download in those states (a whole tab); jobs the action doesn't apply to are left alone, `remove` cancels running ones instead, `approve` needs `acquisition.approve` · `POST /downloads/pause` · `POST /downloads/resume`.

**Download** = `{ id, state, failure_kind, provider, source_id, source_url, title, artist, uploader, duration_s, priority, progress (0–1), bytes_done, bytes_total, speed_bps, eta_s, attempts, max_attempts, next_attempt_at, message, result_track_id, import_entry_id, target_playlist_id, created_at, started_at, finished_at }`. `state` ∈ `queued` | `awaiting_approval` | `resolving` | `downloading` | `verifying` | `importing` | `completed` | `failed` | `cancelled` | `skipped`. `failure_kind` ∈ `unavailable` | `policy` | `invalid` | `transient` | `disk_full` | `internal` | `cancelled`. Transient failures retry with exponential backoff (up to 4 attempts); a low-disk condition waits and re-checks without consuming attempts.

**What a download takes from its source.** Titles and artists come from the source's structured music metadata when it has some (YouTube Music). An uploader is never taken for the performing artist (§48.4): only an artist's own channel ("Artist - Topic", "ArtistVEVO") or yt-dlp's structured `artist`/`creator` field names the performer when the title doesn't. With no artist named anywhere the track is "Unknown Artist", which sends it to recognition (it counts as unidentified) and version detection. YouTube and SoundCloud downloads, subscription downloads included, credit who uploaded them (`recording_artist_credits` role `uploader`, origin `source`). Existing tracks' artists and tags are not rewritten. Otherwise:
- An **edit upload** (nightcore, daycore, sped up, slowed, slowed + reverb, 8D audio; from the title's decorations, or a channel with "nightcore" in its name) is credited to the song it was made from. The original artist and song come from labelled description lines (`Artist ➥ …`, `Song: …`, `Original: Artist - Song`), else from the title without its decorations ("Song - Artist" or "Artist - Song", settled by a description line naming one with the other, by an artist already in the library, and otherwise by the title's form: "Nightcore - Song - Artist", "Artist - Song (Sped Up)"). The download is titled "Song (Nightcore)" and credited to the original artist (an edit keeps the original performance); `recording_artist_credits` get the original artist (`original_artist`), the channel (`editor`) and the uploader (`uploader`), origin `source`. An edit that names no original artist is credited to "Unknown Artist", never to the channel. The video title is kept as `source_title` for version detection, and original-recording discovery looks for the original. YouTube's "Music" card isn't read: yt-dlp doesn't provide it.
- Anything else is split at " - " as "Artist - Title", with noise like "(Official Video)" removed. YouTube playlist imports, subscriptions, catalog lookups of YouTube links and the search for download candidates read titles the same way, with the artist left empty (unknown) when nothing names one.

Request hints that only repeat the video's title and channel (playlists, subscriptions) don't override this; curated hints (an import entry's title) do.

**From YouTube, also the video and a cover.** A completed YouTube download links its video to the track: confirmed, `same_recording` (the audio came from it, so it plays in sync), `kind` from the title. YouTube's auto-generated "Artist - Topic" uploads are left out (a still image of the cover). When the track has no artwork (none in the file, none on its album), the video's largest thumbnail (`maxresdefault`, `sddefault` or `hqdefault` from `i.ytimg.com`), with letterbox bars trimmed and cropped to a centred square, becomes the file's and the album's artwork, stored with source `video`. That artwork is a stand-in: a cover in the file, one from the Cover Art Archive (even with `prefer_embedded_artwork`) or one a person picks replaces it, and rescanning a file without a cover keeps it. Songs downloaded before this existed catch up in the background (`acquisition.sources`, every 30 minutes, 50 per run; each tried at most once a month).

**Edits downloaded before credits were read from uploads** (credited to an artist called "Nightcore") are credited again by the same task, 10 per run: only while the track's title and artist are still what its download gave it (`download_jobs.title`/`artist`), no title or artist lock, and only in a managed, writable library. The upload is read again (yt-dlp) for its description, the file's title and artist tags are rewritten, the file is catalogued again (MusicBrainz enrichment and version detection take another look), and the original artist, editor and uploader credits are added. An edit that names no original artist is retitled but keeps the artist it has (the channel isn't made the artist).

**YouTube playlists**
- `POST /imports/youtube` (`imports.create`) body `{ url, name?, limit?, after_match? }` → `201 Import` — enumerates a playlist or channel (metadata only) and matches it against the library like any other import.
- `POST /imports/{id}/acquire` (`acquisition.request`) body `{ entry_ids?, all_unmatched? }` → `{ queued, already_present, not_authorized, jobs }`. A grant on the source playlist authorizes its entries. Completed acquisitions link the import entry (`decision: "acquired"`) and fill the applied playlist's slot in its original position.

**Settings group `acquisition`**: `{ enabled, paused, require_approval, destination_root_id, max_file_size_mb, min_duration_s, max_duration_s, min_free_space_gb, archive_open_license_only, admins_any_source }`. `archive_open_license_only` (default `true`): Internet Archive items download only with a Creative Commons or public-domain license; when off, the administrator is responsible for what is copied. `admins_any_source` (default `true`): people who may authorize sources (`acquisition.manage`) download from any source they request themselves (downloads, music videos, wishlist and original requests, their imports and subscriptions) without a grant; the job remembers who asked, so it passes the check when it runs. Everyone else, and automatic requests, still need an authorized source; off, administrators do too. Requests from users without `acquisition.approve` (and future automatic subscription acquisitions) wait in `awaiting_approval` while `require_approval` is on.

## Subscriptions (synchronized sources) ✅ (`imports.create`; automatic downloads also need `acquisition.request`)

A subscription monitors a YouTube playlist or channel, a Jamendo, Internet Archive or SoundCloud playlist (or artist), or a Spotify playlist you own or collaborate on, and mirrors it into a **source-managed playlist** (read-only for users; it follows the source order). Each sync detects added, removed and reordered items, matches new items against the library, and — depending on `acquisition_mode` — leaves missing items as unavailable slots (`none`), queues them for approval (`manual_approval`), or acquires them automatically from authorized sources (`automatic`). Items with a probable local copy (match score in the review band) are never downloaded automatically. Removing an item from the source never deletes audio. Subscriptions are private to their owner.

- `GET /subscriptions` · `GET /subscriptions/{id}` → `Subscription` = `{ id, name, provider, source_kind, source_id, source_url, mode, acquisition_mode, schedule, cron, enabled, playlist_id, min_duration_s, max_duration_s, max_entries, removal_policy, last_sync_at, last_success_at, last_error, next_sync_at, counts: { status: n }, created_at }`.
- `POST /subscriptions` body `{ url, name?, mode: "sync" | "snapshot" | "metadata_only", acquisition_mode: "none" | "manual_approval" | "automatic", schedule: "hourly" | "every_6_hours" | "every_12_hours" | "daily" | "weekly" | "manual" | "custom", cron?, removal_policy: "unlink" | "keep", min_duration_s?, max_duration_s?, max_entries?, authorize_source?, folder_id?, folder_name? }` → `201` and an initial sync is queued. The mirrored playlist goes into `folder_id` (one of your folders) or `folder_name` (a top-level folder found by name in any case, or made), as for `POST /imports/spotify`. `authorize_source: true` (requires `acquisition.manage`) also authorizes the playlist/channel for downloads in the same step. `url` may also be an RSS, Atom or podcast feed (`provider: "feeds"`, `source_kind: "channel"`): each sync reads the feed's audio items, and new items are downloaded from their enclosures once the feed (or all feeds) is authorized. `snapshot` syncs once and then switches to `manual`; `metadata_only` never downloads. `409` if you already subscribe to the source.
- `PATCH /subscriptions/{id}` (any of the fields above plus `enabled`) · `DELETE /subscriptions/{id}?keep_playlist=true` (the playlist becomes an ordinary playlist, or is deleted with `keep_playlist=false`).
- `POST /subscriptions/{id}/sync` → `202 SyncRun` (an active run is reused).
- `POST /subscriptions/sync-all` → `202 { queued, running }`: checks every one of your subscriptions now (turned-off ones and snapshots excepted); `running` counts those already being checked.
- `GET /subscriptions/defaults` → `{ schedule, cron }`: what new subscriptions start with. `POST /subscriptions` without `schedule` uses it.
- `POST /subscriptions/apply-schedule { schedule, cron? }` (`system.manage`) → `{ updated }`: gives every subscription on the server this schedule (each can be changed on its own afterwards); `custom` needs a valid `cron`. Recorded in the audit log.
- **Settings group `subscriptions`** (`system.manage`): `{ "default_schedule": "daily", "default_cron": null }`, the schedule new subscriptions start with (`hourly`, `every_6_hours`, `every_12_hours`, `daily`, `weekly`, `manual` or `custom` with a cron expression).
- `GET /subscriptions/{id}/history` → `{ items: [{ id, trigger, state, added, removed, reordered, matched, queued, unavailable, videos_linked, error, created_at, started_at, finished_at }] }`.
- YouTube subscriptions link each entry's video to its track on every sync (`videos_linked` counts the new links), so syncing again catches up entries from before: confirmed and `same_recording` when the track's audio was downloaded from that video, confirmed but another recording when the entry matched a track you already had. Art tracks ("- Topic" uploads), videos you rejected and videos turned off (Settings → Videos) are left out.
- `GET /subscriptions/{id}/entries?status=` → `{ items: [{ id, item_id, source_url, position, title, artists, album, duration_ms, isrc, status, track_id, score, download_job_id, message, found_url, found_score, found_candidates, first_seen_at, removed_at }] }`; `status` ∈ `pending` | `matched` | `unmatched` | `acquiring` | `awaiting_approval` | `unavailable` | `filtered` | `failed` | `removed`. `found_*` are filled for Spotify sources (same candidate shape as import entries).
- `POST /subscriptions/{id}/entries/{entry_id}/acquire` (`acquisition.request`) body `{ url }` → `201 SubscriptionEntry` — download a chosen candidate (for example one of `found_candidates`) for an item that was not acquired automatically. Still subject to the authorized-source policy (`403 not_authorized`). `409` if the item is already matched or downloading.

**Spotify sources.** `url` may be a Spotify playlist link once you have [connected Spotify](#spotify-integration-). Spotify never provides audio: each sync reads the playlist's metadata (with ISRCs), matches it against your library, and for missing songs searches YouTube with the import matching engine. `automatic` downloads only candidates at or above the auto threshold; `manual_approval` queues candidates at or above the review threshold for approval. Weaker candidates stay `unmatched` with `message: "No confident YouTube match (best score N); pick one manually."` and can be picked with the acquire endpoint above. Downloads still need an authorized source that covers the YouTube result — usually a channel grant or the provider-wide grant. `authorize_source` is rejected for Spotify links (there is nothing on Spotify to authorize). If the connection breaks (revoked access, expired refresh token), syncs fail with `last_error` and the account shows `status: "error"` until you reconnect.

## Music videos ✅

A track can have several videos: `official`, `lyric`, `live`, `acoustic`, `visualizer`, `user` and `alternate`.
Each video has a source:
- **YouTube** videos play in YouTube's own embedded player (privacy-enhanced `youtube-nocookie.com`). **Vimeo** (`player.vimeo.com` with `dnt=1`) and **Dailymotion** videos, linked by address, play in their own players too.
- **Local** files in the videos folder (`SONARA_VIDEOS_DIR`, default `/data/videos`; scanned every six hours) and **uploaded** files stream from Sonara with range support. When a browser can't play a file as it is (for example MKV, or H.265/HEVC), FFmpeg converts it once into the cache, in the background, with the encoder chosen in `hardware_acceleration` (falling back to software when the hardware encoder fails).

Audio-only playback never depends on videos.

**Video** = `{ id, title, artist, kind, source (youtube | vimeo | dailymotion | local | upload), official, channel, duration_ms, thumbnail_artwork_id, thumbnail_url, local_copy, playback, captions: [Caption] }`. `playback` is one of:
- `{ type: "youtube" | "vimeo" | "dailymotion", embed_url, watch_url }` — to start at a position, add `start=<s>` (YouTube, Dailymotion) or `#t=<s>s` (Vimeo) to `embed_url`.
- `{ type: "file", stream_url, direct, qualities, width, height }`

**Caption** = `{ id, language, label, source (sidecar | embedded | upload), url }` (local and uploaded videos only; embedded players show their own). `url` serves WebVTT. Captions come from:
- sidecar files next to the video: `Name.vtt`, `Name.srt`, or with a language code `Name.en.vtt`, `Name.pt-BR.srt`. They are read when the video is catalogued and on every scan, and follow their files;
- text subtitle streams inside the file (SubRip, MP4 text, WebVTT, ASS), converted with FFmpeg;
- uploads (WebVTT or SubRip, at most 2 MB). SubRip is converted to WebVTT.

**Link** = `{ video, status (suggested | confirmed | rejected), confidence, same_recording, sync_offset_ms, is_default, decided_at }`:
- `is_default`: the video the music video button plays (players fall back to the first confirmed one). The first confirmed video of a track becomes it, and a local or uploaded video confirmed for a track (linked, matched, downloaded or confirmed in review) takes it over from a YouTube, Vimeo or Dailymotion video, so your own copy plays first. `PATCH … { is_default: true }` chooses another; a service video chosen that way stays the default.
- `sync_offset_ms`: video time = audio time + offset, for switching between audio and video at the same moment.
- Switch at the same position only when `same_recording` is true. Videos with intros or other arrangements are not the same recording; start them from the beginning instead of claiming a seamless switch.
- Never let audio and video be heard together, apart from a short crossfade when one hands over to the other. Phase 32: the web player keeps the song playing while the video loads, muted, at the matching moment; once the video really plays within ~40 ms of the song (YouTube: ~150 ms) it crossfades (0.4 s) and pauses the song, and going back does the reverse. It plays local and uploaded videos in CORS mode so their sound can go through its Web Audio graph (volume, equalizer, normalization, output device): a video on a storage location that streams direct needs CORS on the bucket, like songs, and is fetched again with `proxy=1` otherwise.

**Automatic matching** (on request, or with `videos.auto_match` for tracks added in the last two weeks, each looked up once a month, by the `videos.scan` schedule):
- First, the YouTube videos MusicBrainz links to the track's recording (when it has a MusicBrainz id and MusicBrainz enrichment is on): the recording's URL relationships and those of its "music video" recording. These are curated, so they get confidence 0.95 and the official one is confirmed (lyric videos and visualizers are suggested).
- Then a YouTube search for "artist title official video", scoring the title, the artist (also from the channel), official channels (the artist's channel or VEVO, "official video" in the title), the duration and the album named in the title.
- Never suggests art-track ("- Topic") uploads, covers, karaoke, reactions, or live and remix videos of studio recordings.
- A clearly official video (confidence ≥ 0.85) is confirmed; the rest wait for review. Rejected suggestions don't come back.

**Local files:**
- Technical details come from ffprobe (container, codecs, size, duration, bitrate) and a thumbnail from FFmpeg; without them, files are still catalogued.
- Names like `Artist - Title (Official Video).mp4` are matched to tracks.
- Supported formats: MP4, M4V, WebM, MOV and MKV. Browsers play H.264, VP8, VP9 and AV1 directly.

**Endpoints:**
- `GET /tracks/{id}/videos?include_rejected=` (`library.stream`) → `{ items: [Link], kinds }`, default and confirmed first.
- `POST /tracks/{id}/videos` body `{ url, kind?, title? }` (`metadata.edit`) → `201 { items }` — link one YouTube, Vimeo (`vimeo.com/<id>`) or Dailymotion (`dailymotion.com/video/<id>`, `dai.ly/<id>`) video (confirmed). Vimeo details come from its oEmbed endpoint and Dailymotion's from its public API; the thumbnail is stored as artwork. `422` when the video can't be found (or is private).
- `POST /tracks/{id}/videos/match` (`metadata.edit`) → `202` — search in the background.
- `PATCH /tracks/{id}/videos/{video_id}` body `{ status?, sync_offset_ms? (±600 000), same_recording?, is_default?, kind? }` (`metadata.edit`) → `{ items }`.
- `DELETE /tracks/{id}/videos/{video_id}` (`metadata.edit`) → `204`.
- `GET /videos/review` (`metadata.edit`) → `{ items: [{ track_id, title, videos: [Link] }] }` — suggestions, best first.
- `GET /videos/{id}` → `Video`.
- `GET /videos/{id}/stream?quality=original|1080p|720p|480p&proxy=&purpose=` (`library.stream`; also `HEAD`) → the file with `Range` support. `purpose` as for `/tracks/{id}/stream` (Phase 34: recorded as the traffic class, media type `video`).
  - `202 { preparing, retry_after_s }` while a converted copy is made.
  - `409` when it needs converting but FFmpeg is missing or conversion is off.
  - A video on a storage location (Phase 31) streams through Sonara with ranges, or answers `307` to a short-lived link when the location streams direct (`proxy=1` prevents that). Converted copies are made from a staged download and kept locally. `503 media_unavailable` when the location can't be reached or the object is gone (`details.reason`), `409 media_archived` when it's archived.
- `POST /videos/upload` multipart `file`, optional `track_id` (`metadata.edit`) → `201 Video`. Limited by `max_upload_mb` (`422`) and `quota_gb` (`409`).
- `GET /videos/{id}/captions` (`library.stream`) → `{ items: [Caption] }`.
- `GET /videos/{id}/captions/{caption_id}.vtt` (`library.stream`) → `text/vtt`.
- `POST /videos/{id}/captions` multipart `file`, optional `language` (e.g. `en`, `pt-BR`) and `label` (`metadata.edit`) → `201 Caption`. `409` for Vimeo/YouTube/Dailymotion videos or after 30 tracks; `422` for anything but WebVTT/SubRip text.
- `DELETE /videos/{id}/captions/{caption_id}` (`metadata.edit`) → `204`; `409` for sidecar and embedded captions (change their files instead).
- `GET /videos/hardware` (`library.manage`) → `{ ffmpeg, encoders: { nvenc, qsv, vaapi, videotoolbox }, selected, vaapi_device, vaapi_device_present, last_problem: { at, message } | null }` — which hardware H.264 encoders this FFmpeg build has (whether the hardware works is only known by converting), the chosen one, and the last time it failed and software was used.
- `POST /videos/{id}/download` (`acquisition.request`) → `202 { job_id, state, created }`. Keeps a local copy of a YouTube video (`409` for other sources) (MP4, up to 1080p), only from sources an administrator authorized (`403` `not_authorized` otherwise). It is a normal download job with `media: "video"`. The copy is a `local` video linked to the same tracks (with the same status, offset and recording), takes over the default where a confirmed link's default plays from a service (see `is_default`), and the YouTube video reports `local_copy: true` from then on.
- `POST /videos/scan` (`library.manage`) → `202`.
- `GET /videos` → `{ enabled, videos_dir, ffmpeg_available, used_bytes, quota_bytes, files, linked_tracks, suggestions }`.
- `GET /me/video-preferences` · `PUT /me/video-preferences` body `{ prefer_video?, auto_acquire? (never | requested | liked | playlists | artists), playlist_ids?, artist_ids?, quality? (auto | original | 1080p | 720p | 480p) }`.
  - `auto_acquire` other than `never`/`requested` lets the `videos.scan` schedule request local copies of confirmed official YouTube videos for your liked songs, chosen playlists or chosen artists.
  - Only authorized sources are downloaded; the rest are skipped.

**Settings group `videos`** (`library.manage`): `{ "enabled": true, "auto_match": false, "allow_uploads": true, "max_upload_mb": 2048, "quota_gb": 50, "transcode": true, "hardware_acceleration": "none" }` — `hardware_acceleration`: `none` (libx264), `nvenc` (NVIDIA), `qsv` (Intel Quick Sync), `vaapi` (VA-API on `SONARA_VIDEO_VAAPI_DEVICE`, default `/dev/dri/renderD128`) or `videotoolbox` (macOS). The GPU must be passed to the container; a failing encoder falls back to software and is reported in `GET /videos/hardware`.

Now Playing reports `music_video.available` when the track has a confirmed video.

## Music services ✅

Sonara talks to other music services through one provider interface. Every provider declares what it supports
(capabilities below) and does only what the service's documented API, your account and its terms allow; anything
else answers with a structured error, never a crash. The local library stays the source of truth: Sonara keeps
working when a service is down or turned off.

| Provider | Capabilities | Needs |
|----------|--------------|-------|
| `local` (your library) | track search, catalog metadata, artwork, authorized streaming | — |
| `spotify` | playlist import and sync, catalog metadata, OAuth | a Spotify client ID and each user's connected account |
| `youtube` (also YouTube Music links) | playlist import and sync, track search, music videos, authorized acquisition | yt-dlp; acquisition only from authorized sources |
| `deezer` | track/album/artist search, playlist import (public playlists, albums, artists' top tracks), catalog metadata, artwork, 30-second previews | — |
| `apple_music` | track/album/artist search and lookup, catalog metadata, artwork, previews (public iTunes Search API) | — (playlists need MusicKit, not used) |
| `musicbrainz` | track search, catalog metadata, release import | — |
| `listenbrainz` | listening-history import (public listens) | the ListenBrainz user name |
| `jamendo` | track/album/artist search, playlist import (albums, artists' top tracks, public playlists), catalog metadata, artwork, full-length previews, authorized acquisition (only where the artist allows downloads) | `SONARA_JAMENDO_CLIENT_ID` (free, non-commercial) |
| `internet_archive` | item search (`album_search`), item import (an item as an album, its audio files as tracks), catalog metadata, artwork, previews, authorized acquisition (only items with a Creative Commons or public-domain license) | — |
| `tidal` | track/album/artist search, link import (tracks, albums, artists' top tracks, public playlists), catalog metadata, artwork. Metadata only: TIDAL's audio is never streamed or downloaded | `SONARA_TIDAL_CLIENT_ID`, `SONARA_TIDAL_CLIENT_SECRET` (an app at developer.tidal.com), `SONARA_TIDAL_COUNTRY` |
| `soundcloud` | with an app: track/playlist/artist search, link import (tracks, playlists and sets, artists' tracks), catalog metadata, artwork, authorized acquisition (only tracks their artist made downloadable). Without one: a single track link is described through oEmbed | `SONARA_SOUNDCLOUD_CLIENT_ID`, `SONARA_SOUNDCLOUD_CLIENT_SECRET` (an app at developers.soundcloud.com; SoundCloud requires Artist Pro) |
| `feeds` (RSS, Atom, podcasts) | import a feed's audio items as a playlist, subscriptions, catalog metadata, authorized acquisition of enclosures | — (each feed is authorized for downloads separately, or all feeds) |

Capabilities: `track_search`, `album_search`, `artist_search`, `playlist_import`, `playlist_export`, `playlist_sync`, `catalog_metadata`, `artwork`, `music_videos`, `audio_previews`, `recommendations`, `authorized_streaming`, `authorized_acquisition`, `library_import`, `history_import`, `oauth`. Services without a usable public API (Qobuz, which only gives partners access, and Bandcamp) are listed as unavailable with the reason; third-party modules can add services (ids `mod_…`).

Integration errors use `error.code` `integration_<reason>` with `details: { provider, reason }`: `unrecognized`/`unsupported` (`422`), `auth_required`/`disabled` (`409`), `not_found` (`404`), `unavailable` (`503`), `provider_error` (`424`: not 502, which proxies such as Cloudflare replace with their own page).

- `GET /integrations/providers` (`library.view`) → `{ items: [{ id, name, description, available, enabled, capabilities, requires, terms, health: { last_success_at, last_error, last_error_at, requests }, reason }] }`.
- `PUT /integrations/providers/{id}` body `{ enabled }` (`system.manage`) — a turned-off provider is never contacted (stored in the `integrations` settings group as `disabled_providers`).
- `POST /integrations/providers/{id}/check` (`system.manage`) → `{ ok, error?, health }`.
- `GET /integrations/providers/{id}/search?q=&kind=track|album|artist&limit=20` (`library.view`) → `{ items }` — catalog search at that service (tracks: `{ provider, id, title, artists, album, duration_ms, isrc, explicit, release_year, url, artwork_url, preview_url }`).
- `POST /integrations/resolve` body `{ url }` (`imports.create`) → `{ provider, kind (track | album | artist | playlist), id, url, name, owner, artwork_url, total, shown, counts: { matched, review, unmatched }, items: [{ track, match: { status, track_id, score, identifier } }], importable, subscribable }` — paste any supported link: the provider and kind are detected, the metadata fetched and each track matched to your library (by known service id first, then ISRC and the version-aware matcher). Nothing changes. A link no integration recognizes is fetched once to see whether it is an RSS, Atom or podcast feed (through the outbound safeguards: public addresses only, redirects checked, at most 10 MB, parsed without DTD entities); otherwise `integration_unrecognized`. `subscribable` is true when the link can also be followed as a [subscription](#subscriptions-synchronized-sources--importscreate-automatic-downloads-also-need-acquisitionrequest) (a feed, or a playlist or channel of YouTube, Spotify with your connection, Jamendo, the Internet Archive or SoundCloud).
- `POST /integrations/import` body `{ url, name?, after_match? }` (`imports.create`) → `201 { batch_id, name, source_type, total }` — creates a normal [playlist import](#playlist-imports--importscreate) (matching, review, apply). When it is applied, the service ids of matched tracks are remembered.
- `GET /tracks/{id}/identifiers` (`library.view`) → `{ track_id, isrc, musicbrainz_recording_id, fingerprinted, external_ids: [{ provider, id, url, source }] }` — one recording, its identifiers at every service (from imports and acquisitions). Different versions (live, remix…) stay separate tracks.
- `POST /me/history/import` body `{ provider: "listenbrainz", username }` (`library.stream`) → `202` — imports public listens (newest first, up to 20 000) as counted plays of matching library tracks (by MusicBrainz id, ISRC, then title and artist), each only once, and updates your statistics. Needs listening history turned on. A notification reports the result.
- `GET /me/history/import` → `{ status: { state (queued | running | completed | failed), provider, username, fetched, added, already_known, unmatched, error? } | null }`.

## TIDAL accounts ✅

People can connect their own TIDAL account (OAuth with PKCE, scopes `playlists.read user.read`) to list and import their own playlists, private ones included. It uses the app in `SONARA_TIDAL_CLIENT_ID`/`_SECRET`; the app must list the redirect address `GET /integrations/tidal` shows (`tidal_redirect_uri`, by default `SONARA_PUBLIC_URL` + `/api/v1/integrations/tidal/callback`). Tokens are stored encrypted and refreshed when needed. Metadata only.

- `GET /integrations/tidal` → `{ configured, redirect_uri, connected, account: { display_name, external_user_id, status (connected | expired), last_error } | null, scopes }`.
- `POST /integrations/tidal/authorize` (`imports.create`) → `{ authorize_url }` — open it; TIDAL sends the browser back to the callback, which returns to `/settings/integrations?tidal=connected` (or `?tidal=error&message=`).
- `POST /integrations/tidal/complete` body `{ url }` (`imports.create`) — when the browser couldn't reach the callback, paste the address it ended on.
- `DELETE /integrations/tidal` → `204` — disconnect and forget the tokens.
- `GET /integrations/tidal/playlists` (`imports.create`) → `{ items: [{ id, name, description, track_count, image_url, url, in_sonara }] }`. Import one with `POST /integrations/import { url }`: links to TIDAL playlists are read with your account when you've connected one, so private playlists work too. `in_sonara` says whether you already imported the playlist (see [Already in Sonara](#already-in-sonara) under the Spotify integration).

## Spotify integration ✅

Metadata only: Sonara reads playlist names and track metadata and never streams, downloads or decrypts Spotify audio. Each user connects their own Spotify account with the OAuth authorization-code flow with PKCE; access and refresh tokens are encrypted with the server secret (`provider_accounts`). Spotify's 2026 developer rules apply:

- The operator creates an app at developer.spotify.com, adds the redirect URI that Sonara shows, and saves its client ID in the `integrations` settings group. For development-mode apps created since February 2026, the app owner needs Spotify Premium, each developer gets one client ID, and only a small number of allowed users (5) can sign in; add each Sonara user's Spotify account in the app's dashboard.
- Scopes: `playlist-read-private playlist-read-collaborative`.
- Playlist items can only be read for playlists the user **owns or collaborates on**. Followed or Spotify-curated playlists cannot be imported this way (use a data export or CSV instead).
- Redirect URIs must be `https://…` or a loopback `http://127.0.0.1:PORT/…`. The default is `{SONARA_PUBLIC_URL}/api/v1/integrations/spotify/callback` when the public URL is https, otherwise `http://127.0.0.1:8080/api/v1/integrations/spotify/callback`. When the browser can't reach the redirect address (e.g. a loopback URI while using Sonara from another device), the page fails to load; copy its full address from the address bar into `POST /complete`.

Endpoints (prefix `/integrations/spotify`):
- `GET` (authenticated) → `{ configured, redirect_uri, connected, account: { display_name, external_user_id, status, last_error } | null, scopes }`. `account.status` ∈ `connected` | `error`.
- `POST /authorize` (`imports.create`) → `{ authorize_url }` — open it in the browser. The state and PKCE verifier are kept for 10 minutes and bound to the requesting user. `422` if no client ID is configured.
- `GET /callback?code&state&error` — where Spotify sends the browser back. Completes the connection and redirects (`303`) to `/settings/integrations?spotify=connected`, or `/settings/integrations?spotify=error&message=…`. Not signed in → `/login?next=/settings/integrations`.
- `POST /complete` (`imports.create`) body `{ url }` (the full redirect address) → the status object above. `400` when the address has no code, the sign-in was cancelled, or the state is unknown or expired (states are single-use); `403` when a different user started the sign-in; `422` when Spotify rejects the code.
- `DELETE` → `204` — disconnect and forget the stored tokens (Spotify subscriptions stop syncing until you reconnect).
- `GET /playlists` (`imports.create`) → `{ items: [{ id, name, owner_name, is_owner, collaborative, track_count, image_url, url, can_monitor, in_sonara }] }` — your playlists (owned and followed). `can_monitor` is true for owned and collaborative playlists; only those can be imported or subscribed to.

### Already in Sonara

Each playlist listed by `GET /integrations/spotify/playlists` and `GET /integrations/tidal/playlists` has `in_sonara`: `null` when you haven't brought it into Sonara, otherwise

```json
{ "status": "imported", "name": "Road Trip", "playlist_id": "uuid", "import_id": "uuid", "subscription_id": null }
```

- `status` is `monitored` when you subscribe to it, `imported` when one of your imports of it still has its Sonara playlist, or `importing` when an import of it hasn't made its playlist yet (queued, matching or ready for review). When several apply, `monitored` wins over `imported`, and `imported` over `importing`; of several imports, the newest one is linked.
- `name` is the Sonara playlist's name; without a playlist (an import not finished, or a subscription whose playlist was deleted), the import's or the subscription's name. `playlist_id` is `null` then.
- `import_id` (for `imported` and `importing`) or `subscription_id` (for `monitored`) says which one, to link to it.
- An import whose playlist was deleted, or that failed or was cancelled before making one, doesn't count; a subscription counts while it exists, even if its playlist was deleted (subscribing again is refused until it's removed). Only your own imports and subscriptions count.
- Imports are matched by the service's playlist id, read from the link the import was made from (so `?si=…`, `/intl-de/`, `spotify:playlist:…` or `listen.tidal.com` links all match); file imports such as a Spotify data export have no playlist id and never match. The web app hides these playlists until you choose to show them.

## Notifications ✅

Each user has a notification center. Services add notifications inside their own transaction; unread notifications about the same thing are merged (`count` goes up and the entry moves to the top). Connected devices get a `notification` event over Sonara Connect once the change is committed.

**Notification**
```json
{ "id": "uuid", "category": "playlists", "title": "Sam added 3 tracks to “Road Trip”", "body": "",
  "data": { "playlist_id": "uuid", "actor_id": "uuid", "tracks": 3 }, "count": 2, "read": false,
  "created_at": "…", "updated_at": "…" }
```
Categories (users only receive the ones their permissions allow):

| Category | Who | What |
|----------|-----|------|
| `playlists` | everyone | A playlist was shared with you or you became a collaborator; a collaborator added or removed tracks in your playlist (merged per person while unread). |
| `imports` | `imports.create` | Your import is ready ("40 matched, 3 to review, 2 not found") or failed. |
| `subscriptions` | `imports.create` | A synced source has new items; a sync failed (repeated failures merge). |
| `downloads` | `acquisition.request` | Your download failed (further failures merge into "3 downloads failed"); for approvers, downloads waiting for approval (one notification with the current count). |
| `library` | `library.scan` | A scan finished with added or missing files or errors, or failed. |
| `system` | `system.view` | A scheduled background task failed twice or more in a row (merged while unread). |
| `account` | everyone, can't be muted | A sign-in from a browser and address not seen on your account in 90 days, a password change, and webhooks turned off after failing. |

- `GET /notifications?unread=false&category=&limit=30&cursor=` → `{ items: [Notification], next_cursor, unread_count }`, most recent activity first.
- `GET /notifications/unread-count` → `{ unread_count }`.
- `POST /notifications/read` body `{ ids?: [uuid], all?: false, read?: true }` → `{ unread_count }`. Marks the given notifications (or all) read, or unread with `read: false`.
- `DELETE /notifications/{id}` → `204` · `DELETE /notifications?read_only=false` → `{ unread_count }`.
- `GET /me/notification-settings` → `{ categories: [{ key, label, description, muted, mutable }] }` (only categories you can receive) · `PUT /me/notification-settings` body `{ muted: [key] }`. `account` can't be muted.
- Retention: read notifications are deleted after 30 days, unread ones after 180, and each user keeps at most 500 (`maintenance.notifications`, daily).
- Muting a category stops it everywhere: in the notification center and on webhooks.

**Webhooks** send your new notifications on to a Discord channel or any service that accepts JSON. Merges into an unread notification don't send again. Deliveries run in the worker and are retried after 30 s, 2 min and 10 min on network errors, `429` (honoring `Retry-After` up to 10 min) and `5xx`; other `4xx` answers fail at once. Five failed deliveries in a row turn the webhook off and send an `account` notification.

- `GET /me/webhooks` → `{ items: [Webhook] }` with Webhook = `{ id, name, kind: "discord" | "generic", url_hint, categories, enabled, signed, last_status: "ok" | "retrying" | "failed" | null, last_error, last_sent_at, failures, created_at }`. The address is stored encrypted and never returned; `url_hint` shows the host and the first path segment; the rest of the path, Discord tokens and query strings are hidden.
- `POST /me/webhooks` body `{ name, kind, url, categories: [] }` → `201 Webhook` plus `secret` (generic webhooks only, shown once). Empty `categories` means every category you receive. At most 10 per user. `403` when webhooks are turned off on the server.
  - `discord`: the URL Discord shows under *Integrations → Webhooks* (`https://discord.com/api/webhooks/<id>/<token>`; `discordapp.com`, `canary.` and `ptb.` hosts also work). Messages are an embed with the title, body, time and category, posted as "Sonara" with mentions disabled.
  - `generic`: an `https://` address on the public internet (`http://` and private networks only for administrators, and only when `notifications.allow_private_networks` is on). The body is `{ "type": "notification", "notification": Notification, "user": { id, username } }` with headers `X-Sonara-Event: notification`, `X-Sonara-Delivery` (unique id), `X-Sonara-Timestamp` (Unix seconds) and `X-Sonara-Signature: sha256=<hex HMAC-SHA256 of "<timestamp>.<body>" with the secret>`.
- `PATCH /me/webhooks/{id}` body any of `{ name, url, categories, enabled }`. Turning a webhook back on resets its failure count.
- `DELETE /me/webhooks/{id}` → `204`.
- `POST /me/webhooks/{id}/test` → `{ ok, status_code, error, webhook }`. Sends a test message now; failed tests don't count toward turning the webhook off.
- `POST /me/webhooks/{id}/secret` → `{ secret }`: a new signing secret for a generic webhook.
- **Request safety:** the host is resolved once and every address is checked. Loopback, link-local (including cloud metadata addresses), multicast, unspecified and reserved addresses are always refused, private networks unless allowed. The request goes to the checked address with the real host in `Host` and as the TLS server name, so certificates are still verified. Redirects are never followed; timeout 10 s.

## Activity ✅

`GET /me/activity` → what runs in the background that you may see, for the activity button in the top bar (the web app polls it every 3 s while something runs, 10 s while something only waits its turn, 30 s otherwise, and refreshes it when a download, scan, import, sync or automation notification arrives).

```json
{ "active": 4, "attention": 1,
  "sections": [{ "key": "downloads", "running": 1, "queued": 2, "waiting": 1, "attention": 1, "failed_recent": 0,
                 "finished_recent": 12, "current": "Midnight City", "current_detail": "M83", "progress": 0.42,
                 "items_done": null, "paused": false, "last_finished_at": null }] }
```

| Section | Who | Counts |
|---------|-----|--------|
| `downloads` | `acquisition.request` | Everyone's downloads, as on the downloads page: `running` (resolving, downloading, verifying, importing), `queued`, `waiting` (awaiting approval or paused), `attention` (awaiting approval, for `acquisition.approve`); `current`/`current_detail`/`progress` are the oldest running download's title, artist and share done; `paused` when the queue is paused. |
| `scans` | `library.scan` | Library scans: `current` is the library being scanned (null: every library), `current_detail` the folder of a one-folder scan, `items_done` the files checked so far; `last_finished_at`. |
| `imports` | `imports.create` | Your imports matching (`running`, with `current` and `progress`) and queued. |
| `subscriptions` | `imports.create` | Syncs of your subscriptions (`current`: the one syncing). |
| `compilations` | `imports.create` | Your compilation imports being processed. |
| `inbox` | `library.manage` | Inbox runs; `last_finished_at`. |
| `automations` | `flow.use` or `flow.manage` | Runs of your workflows (and system workflows with `flow.manage`): `running`, `queued` (pending), `waiting` (waiting or awaiting approval); `attention` is the approvals you can decide. |
| `backups` | `system.manage` | Backups; `last_finished_at`. |
| `storage` | `storage.manage` | Migrations and replication jobs: `running` (a worker has it), `queued` (estimating, scheduled, or started and waiting for a worker); `current` describes the job running longest ("Moving 1,204 files to Archive", "Copying 52 files to Backup B2", "Putting back 3 files moved to Archive"), `progress` its share of bytes done and `items_done` its files done; `attention` counts integrity checks that failed (mismatch or missing) in the last 24 hours; `failed_recent` jobs that failed or finished with errors. |

`failed_recent` and `finished_recent` count what ended in the last 24 hours. `active` is the sum of `running` and `queued`, `attention` the sum of the sections' `attention`. Someone without any of these permissions gets no sections.

## Backups, maintenance and updates ✅ (`system.manage`)

See [BACKUPS.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/BACKUPS.md) for what a backup contains and how to restore one (restores run from the command line with Sonara stopped).

- `GET /admin/backups` → `{ items: [Backup] }`, newest first. Backup = `{ id, kind: "manual" | "scheduled", status: "queued" | "running" | "completed" | "failed", filename, size_bytes, details: { tables, rows, includes, alembic_revision, storage? }, error, created_at, started_at, finished_at, file_present, storage_location: { id, name } | null }`.
  - When a storage routing rule places `backups` on a location (Phase 31), each backup is uploaded there after it's written (verified) and `storage_location` names it. `details.storage` = `{ location, uploaded, local_copy, secret_key_left_out }` (or `{ location, uploaded: false, error }` when the upload failed and the file stayed in the backup folder). The local file is deleted once the upload is verified unless the backup setting `keep_local_copy` is on (off by default). Backups sent to a location leave out the secret key unless `storage.remote_backups_include_secret_key` is on.
- `POST /admin/backups` → `202 Backup`: back up now, in the background. Administrators are notified when it finishes or fails.
- `GET /admin/backups/{id}/download` → the `.tar.gz` file (audited; it can contain the secret key), streamed from its storage location when it's only there. `sonara restore --backup-id ID` restores such a backup (it's downloaded first).
- `DELETE /admin/backups/{id}` → `204` (deletes the file too, and its object on a storage location, audited as `storage.object.delete`; `409` while running). Retention (`keep`) deletes remote objects the same way.
- **Maintenance mode** (`maintenance` settings group): while on, every authenticated request from someone without `system.manage` answers `503 maintenance` with the configured message, except `/auth/*`. `GET /system/info` includes `maintenance: { enabled, message }` for the sign-in page. Background work continues.
- `GET /admin/update` → `{ current, latest, url, available, checked_at, error, enabled }` · `POST /admin/update/check` (`409` unless `maintenance.check_for_updates` is on). The daily check asks the GitHub releases API for the latest Sonara release and notifies administrators once per new version. It's off by default and sends nothing about this server.
- Administrators also get a notification when a storage location (data, downloads, music) drops below 5 % free, or below 5 GB on disks larger than 25 GB (`maintenance.disk_check`, hourly).

## Administration overview ✅

- `GET /admin/overview` (`system.view`) → `{ version, generated_at, library, people, playback, jobs }`:
  - `library`: `{ tracks, missing_tracks, albums, artists, playlists, audio_files, audio_bytes }`.
  - `people`: `{ users, active_users, signed_in_last_24h, with_sessions }`.
  - `playback`: `{ devices_online, users_online, playing_now }` from Sonara Connect presence.
  - `jobs`: `{ downloads: { queued, running, awaiting_approval, failed_last_7_days }, imports_active, recent_imports: [{ id, name, state, total, matched, finished_at }] (last 7 days), last_scan: { state, kind, created_at, finished_at, files_added, files_missing, errors } | null, failing_tasks: [{ task, error, last_run_at }], failing_subscriptions }`.
  - Service health and disk space are in `GET /system/status`.
- `GET /admin/config/export` (`system.manage`) → a JSON download (`sonara-configuration-<date>.json`): every settings group plus non-secret deployment settings (public URL, paths, proxies, concurrency). Secrets are never included, only whether they're set (`lastfm_api_key_set`, `oidc_client_secret_set`, `secret_key_from_environment`, `setup_token_set`).

## Audit log ✅ (`audit.view`)

`GET /admin/audit-logs?limit&cursor&action=` → paginated `{ id, actor: {id, username} | null, action, target_type, target_id, ip_address, details, created_at }`.

## Workspace and library sidebar ✅ (signed in; not available to API keys)

Phase 17. Everything is per user and kept on the server, so it follows you across devices and restarts. Changes
publish a `workspace.updated` event (`{ what: "library" | "layout" | "panels" }`) to your other sessions.

**Your Library.** Entries have keys: `liked`, `playlist:<id>`, `folder:<id>`, `album:<id>`, `artist:<id>`,
`genre:<id>`, `page:<destination>` (later also `module:<module>:<destination>`, `wishlist` and `divider:<id>`).
- `GET /me/library?filter&sort&q&include_hidden` → `{ filter, sort, items: [{ key, kind (liked | playlist | smart_playlist | folder | album | artist | genre | page), id, title, subtitle, description, artwork_url, cover_urls, folder_id, position, pinned, creator, is_owner, track_count, duration_ms, added_at, last_played_at, play_count, hidden, actions, destination, year, followed, saved }] }`.
  - Lists Liked Songs, your playlists and folders, playlists shared with you or saved, saved albums, saved artists and artists you follow for new releases (`POST /me/following`; one entry when both, `followed: true`, subtitle `Artist · Following`), and the genres and pages you added.
  - Albums carry `year` (release year), `track_count` (tracks the library has) and `duration_ms` (their total length). `saved` marks saved albums, artists and playlists.
  - Pinned entries come first (in pin order), then the rest. Entries in folders carry `folder_id`: build the tree by walking the list.
  - `filter`: `all`, `playlists`, `albums`, `artists`, `genres`, `folders`, `smart`, `downloads`. "Downloads" returns what can be kept offline; each device filters it by what it has stored.
  - `sort`: `custom` (default), `recent_played`, `recent_added`, `alphabetical`, `creator`, `most_played`. Play counts come from listening with a context (playlists, Liked Songs) and from track statistics (albums, artists).
  - `actions` lists what the UI may offer (`play`, `shuffle`, `pin`/`unpin`, `rename`, `edit`, `move`, `share`, `duplicate`, `remove`, `delete`, `open`), already filtered by ownership and permissions. The backend still checks each action.
- `POST /me/library/move { key, before?, after?, folder_id?, pinned? }` → 204.
  - Puts any entry (albums, artists, genres, shortcuts, Liked Songs, the wishlist and shared playlists too) before or after a sibling; with no neighbour it goes to the end. Pinned entries reorder among the pins.
  - Sending `folder_id` (null for the top level) moves your own playlist or folder into that folder. A folder can't go inside itself, and nesting is limited to 4 levels.
  - `pinned: true` pins the entry next to `before`/`after` (pinned entries; none: the end of the pins); `pinned: false` unpins it next to unpinned siblings. Dragging into or out of the pinned area uses this.
  - Drag-and-drop and keyboard "move up/down/to folder" both use this.
- `POST /me/library/dividers { before?, after? }` → `201` the new entry (`kind: "divider"`, `title: "Divider"`, `actions: ["remove"]`). A divider is a line between entries at the top level of Your Library: next to `before`/`after` (unpinned top-level entries; otherwise `422`), or above the first unpinned entry. It moves like any entry (`POST /me/library/move`), but can't be pinned or go into a folder (`422`), and `DELETE /me/library/items?key=divider:<id>` removes it. Dividers are listed only with `filter=all`, `sort=custom` and no `q`. At most 100.
- `POST /me/library/liked { track_ids? | album_id? }` (`library.stream`) → `{ added }`: adds tracks, or an album's tracks, to Liked Songs (dropping them on Liked Songs).
- `PUT /me/library/pins?key=` pins an entry (newest first; at most 50). `DELETE /me/library/pins?key=` unpins it.
- `PUT /me/library/items?key=` adds an entry: a genre or page shortcut, or a saved album, artist or playlist. It also shows a hidden entry again.
- `DELETE /me/library/items?key=` removes an entry. Shortcuts are removed; saved albums, artists and playlists are unsaved (an artist is unfollowed too); shared playlists, Liked Songs and the wishlist are hidden, and `PUT /me/library/items?key=liked` (or `wishlist`) brings them back. Your own playlists and folders return 409: move or delete them instead. Nothing deletes music.
- `GET /me/library/recent?limit=` → recently played collections (playlists, albums, artists, Liked Songs). The sidebar shows them in its "Recently played" section.
- `GET /me/library/destinations` → `{ items: [{ id, key, title, group (library | management | settings | administration), description, added }] }`. Only the pages your permissions allow are listed. The web app maps `id` to its routes.
- Page entries (`kind: page`) carry the same object as `destination`: `{ id, key, title, group, description, added }`.

**Layouts.** A layout is `{ left: { style (library | simple), mode (collapsed | compact | standard | expanded), view (list | detailed | grid), width 72–720 }, right: { open, view (now_playing | queue | lyrics | video | details | artist | related | history | module), module_panel, width 260–640 }, player (bar | fullscreen), density (comfortable | compact), home (default | discovery | library | management) }`.
The **live layout** (what is on screen) is kept apart from **saved layouts** (named snapshots), so resizing a panel never creates or changes a saved layout. The right panel starts closed. The Classic and Discovery Focus presets open it.
- `GET /me/workspace` → `{ layout, active_layout_id, layouts: [{ id, name, preset, active, config, updated_at }], presets: [{ id, name, description, config }], panels }`.
  - `layout` is the live layout (defaults until changed).
  - `active_layout_id` is the saved layout applied last, if any.
  - Presets: `classic`, `compact`, `library_focus`, `fullscreen_player`, `discovery_focus`, `simple_sidebar`, `management`.
  - `left.style`: `library` (default) is the Your Library sidebar with filters, sorts, folders and pins; `simple` shows the main pages (Home, Search, Library, Genres & moods, Imports and the like) and a plain list of playlists under them.
- `PATCH /me/workspace/layout` changes the live layout with a partial config (deep-merged, e.g. `{ "left": { "width": 360 } }`) and returns the Workspace.
- `POST /me/workspace/presets/{preset}/apply` makes the preset the live layout and returns the Workspace.
- `POST /me/workspace/layouts { name, preset?, config?, activate=true }` saves a layout (at most 20; names unique per user).
  - It saves the given config, the preset, or by default a snapshot of the live layout.
  - With `activate` it also becomes the live layout.
  - Returns the saved layout.
- `PATCH /me/workspace/layouts/{id} { name?, config? }` edits a saved layout. Edits apply to the live layout when it is the active one.
- `POST …/{id}/activate` makes a saved layout the live layout.
- `DELETE …/{id}` deletes a saved layout; the live layout stays.
- Unknown keys and out-of-range values are refused with field errors (`config.left.width`).

**Panels.** `PUT /me/workspace/panels/{panel}` merges and validates. Panels:
- `library`: `{ filter, sort, expanded_folders, recent_open }`. `expanded_folders` holds sidebar folder ids (UUIDs); `recent_open` (default true) keeps the sidebar's "Recently played" section open.
- `mobile_nav`: `{ tabs }`, 2–5 of `home`, `search`, `discover`, `library`, `now_playing`, `rewind`, `statistics`, `history`, `management`.
- `top_nav`: `{ show_device_indicator }`.

## Recording versions and relationships ✅

Phase 18. Sonara keeps four things apart:
- a **composition**: the musical work;
- a **recording**: a performance or interpretation of it (a track);
- a **release**: an album;
- an **audio asset**: a file.

**Links between recordings.**
- `recording_of`: a recording performs a composition. A recording can perform several (mashups and medleys).
- `derived_from`: a recording was made from another recording (nightcore, sped up, slowed, remaster, remix, edit).
- Derivations never form a loop. Deleting a recording deletes only its links.
- **Version types** say what a recording is, possibly several at once (a live acoustic cover).

**Detection** runs in the background (`versions.detect`, every 15 minutes, for new or retitled tracks) and on request.

What it reads:
- The title and the **source title** (such as a video title, kept apart from the display title). Titles are never rewritten. Downloads keep their source title and the start of their description (`source_description`, at most 2000 characters, read again for the original artist an edit upload names); a file the Inbox renamed after identifying it keeps its own title as the source title (Phase 33).
- Tags: `SUBTITLE`/`VERSION`/`TIT3`, `REMIXER`/`MIXARTIST`, and (Phase 33) the MusicBrainz work id (`MUSICBRAINZ_WORKID`, `TXXX:MusicBrainz Work Id`) and `ISWC`.
- The ISRC and MusicBrainz recording id of the recording (Phase 33).
- MusicBrainz relationships, when MusicBrainz enrichment is on: work links with cover/live/instrumental attributes, remix/edit/DJ-mix/mash-up links, remixer/producer/arranger credits, composers and lyricists.
- Last.fm tags of the recording itself (`nightcore`, `cover`, `slowed and reverb`…), as weak evidence: a type found only there is a suggestion (Phase 33).
- The audio, in the background pass (Phase 33): see Audio compared after undoing a speed or pitch change below.

**Where credits come from (Phase 33).** Each automatic credit keeps its origin: `title` (0.8), `source_title` (0.75), `tags` (0.9) or `musicbrainz` (0.95), with that `confidence` and the `evidence` it was read from (the title's decoration, the tag, "MusicBrainz"). A pass refreshes and removes only the credits of the origins it looked at again: the title, source title and tags always; MusicBrainz only in a pass that reached it (the background pass with MusicBrainz enrichment on). "Detect again" uses local evidence, so it never removes what MusicBrainz said, and a pass that can't reach MusicBrainz keeps it too. A credit found again keeps the stronger origin. Credits a person set (`user`), what an upload said (`source`) and an edit's performer and editor credits (`derived`) are never changed by detection. Credits detected before this were all stored as `title`; migration 0052 relabels the ones only MusicBrainz gives and marks MusicBrainz-tagged recordings for detection again, so a pass with MusicBrainz restores what a local re-detection removed.

How titles are read:
- Only decorations count: bracketed parts, a trailing "- …", or a leading "Nightcore - ". "Live Forever" is not a live version.
- Custom and module types are found by their `keywords` (whole words in decorations, any case: "Song (Vaporwave)").
- A mashup or medley title naming its songs ("A x B", "A vs. B", "A / B") suggests a `derived_from` link to each song's recording in the library and to its composition (`method: "mashup_title"`), never confirmed on the title alone.
- Names in decorations become credits: "(X Remix)" names the remixer, "(cover by Y)" the cover artist, "(X cover)" or "(originally by X)" the original artist.

How other versions are linked:
- Detection looks for other recordings with the same base title. A shared title alone never links two songs by different artists.
- A recording that says it is a cover, or another independent performance, is the exception, and then only as a suggestion.
- Candidates are the recordings with the same base title, recordings with the same ISRC or MusicBrainz recording id (whatever their title; `evidence.found_by: "isrc"`), and, for a same-performance edit whose title matches nothing, a bounded set of recordings by its artist (or the original artist it credits) with a plausible length (`found_by: "audio"`).
- Evidence raises confidence:
  - the same performer;
  - the original artist named in the title;
  - a MusicBrainz work (a link from MusicBrainz, or the work id or ISWC in the file's tags: confirmed, `origin: "tags"`);
  - the same ISRC or MusicBrainz recording id;
  - a fingerprint match;
  - a speed change in which tempo, length and pitch move together. This comes from the local analysis (BPM, key) and catches nightcore and slowed edits that fingerprints miss;
  - the audio matching once a measured speed or pitch change is undone (`evidence.audio`).
- **Text alone never confirms a link** (Phase 33): without an independent signal (a fingerprint, the tempo relation, the adjusted audio comparison, the same ISRC or MusicBrainz recording, or a person) a link stays a suggestion, capped just below `auto_confirm`, and its evidence says `text_only: true`. A cover that names the original artist ("Song (X cover)") used to be confirmed on its title; it's now a confident suggestion.
- Links at or above `auto_confirm` are applied; uncertain ones wait for review.
- Titles shared by many recordings ("Intro") never link automatically.
- A person's confirmations, rejections and edits are never overwritten, and rejected links are not suggested again.

**MusicBrainz recording links** (Phase 33). When MusicBrainz says a recording is a remix, an edit, a DJ-mix or a mash-up "of" other recordings, each of them that is in the library (by MusicBrainz recording id) becomes a confirmed `derived_from` link (`origin: "musicbrainz"`, `evidence: { musicbrainz_link, musicbrainz_recording }`); a mash-up gets one per recording.

**Audio compared after undoing a speed or pitch change** (Phase 33). A plain fingerprint misses a nightcore, sped-up, slowed or pitched edit, so the background pass compares candidate pairs by sound after undoing the change the analysis measured (tempo ratio, length ratio, key shift): FFmpeg decodes a window of each file (a resampled edit is slowed back with its pitch, a time-stretched one with `atempo`, a pitch shift is shifted back), each window gets a bit fingerprint, and pieces that agree on one alignment count. Up to `audio_matches_per_run` pairs per pass; files in remote libraries follow their location's "fetch for analysis" rule and the daily budget (pairs that can't run now wait for a later pass). Results are kept in `recording_similarity_scores` (method `fp_adjusted`, `details: { transform: resample | stretch | pitch, ratio, semitones, offset_s, pieces, aligned }`) and are never redone unless they failed. A match adds `evidence.audio: { transform, ratio, semitones, offset_s, score, match }` and is an independent signal. When neither recording says it's an edit, the audio proposes the type (nightcore, daycore, sped up, slowed; `origin: "audio"`, always a suggestion) for the one that isn't the release (the other has an ISRC or MusicBrainz id, or is on an album); its `derived_from` link then waits for review. Audio similarity embeddings need machine-learning models that aren't part of Sonara; nothing claims them.

**Credits on same-performance edits.** When a nightcore, sped-up or remastered recording is confirmed as derived from another, the original performers are credited as `performer`. The artist the file names instead becomes the `editor`, never a performer. Performing artists (`track_artists`) are not changed automatically.

**Reviewed links.** A link a person confirmed or rejected is never changed or removed by detection, and the song it belongs to isn't pruned. That holds after the reviewer's account is deleted: `reviewed_at` stays when `reviewed_by_id` becomes null. The review trail (`recording_relationship_reviews`) outlives the recordings it is about (`track_id` becomes null).

**Genre suggestions** (Phase 33). A recording never inherits genres blindly. Two kinds of suggestions wait for someone to accept or dismiss them: the original's genres for a confirmed same-performance edit (`reason: "original_recording"`), and genres a version type implies (orchestral → Classical, piano → Classical or Instrumental, music box → Instrumental, lo-fi → Lo-fi, chiptune → Chiptune; `reason: "version_type"`), only when that genre exists in the library. Accepting adds the genre to the track's genres as an edit (undoable in the history; the genres are then kept as chosen); dismissing stops it being suggested again.

**Version types.**
- `GET /version-types` (`library.view`) → `{ items: [{ slug, name, description, category, same_performance, builtin, browsable, track_count, keywords, module_id, active }] }`.
  - `category` is one of `original`, `edit`, `performance`, `arrangement`, `derivative`, `release`, `other`.
  - There are 33 built-in types, from `cover`, `nightcore`, `slowed_reverb` and `8d_audio` to `remastered`, `clean`, `unreleased` (Phase 33: "Unreleased", "Leaked") and `unknown`.
  - `keywords`: words and phrases that name a custom or module type in titles (plain text, never patterns).
  - `module_id`: the module that registered the type; `active` is false while that module is switched off, no longer allowed, no longer declares it, or was removed without its data. An inactive type keeps its assignments but isn't offered, browsed or detected.
- `POST /version-types { name, slug?, description?, category, same_performance, keywords? }`, `PATCH /version-types/{slug}` (`keywords` too) and `DELETE /version-types/{slug}` (`library.manage`). Keywords: up to 20, each 1–60 letters, digits, spaces and `' & + . -` (`422` otherwise); titles that mention new keywords are detected again. Built-in types can only be renamed or hidden (no keywords: they have their own patterns). A module's type can only be hidden (`409` otherwise), and deleted only while it's inactive.
- `GET /version-types/{slug}/tracks?limit&cursor` browses recordings of a type (empty for an inactive type).

**One recording.**
- `GET /tracks/{id}/versions` (`library.view`) → `{ track_id, types: [{ slug, status, origin, confidence, evidence, sources, module_id }], credits: [{ id, name, role, artist_id, origin (user | title | source_title | tags | musicbrainz | source | derived), verified, confidence, evidence }], credits_locked, compositions: [Relationship], derived_from: [{ relationship, track, similarity }], derivatives: [{ relationship, track, similarity }], other_versions: [{ track, types, relation (original | version), status, relationship_id, confidence, similarity }], original: { track, missing, title, artist }, source_title, source_description, genre_suggestions: [{ id, name, slug, reason, confidence, evidence }] }`.
  - `original.missing` is true for a version whose original recording isn't in the library.
  - A type's `evidence` is the best source's text; `sources` (Phase 33) lists every source that agreed, best first: `[{ origin (title | source_title | tags | musicbrainz | provider | audio | module), confidence, evidence, module_id? }]`. A type found only by weak sources (`provider`, `audio`) is a suggestion.
  - A relationship's `evidence` is an object (`{ "title": …, "same_artist": true, "original_artist_named": […], "isrc": …, "musicbrainz_recording": …, "tempo": { "kind", "bpm_ratio", "duration_ratio" }, "fingerprint": 0.97, "audio": {…}, "found_by": "isrc" | "audio", "text_only": true, "musicbrainz_work_id": …, "iswc": …, "mashup_title": … }`).
  - `similarity` (Phase 33): what was measured between this recording and that one: `[{ method (fingerprint | tempo | fp_adjusted), score, details, computed_at }]`.
  - In `other_versions`, `status`, `relationship_id` and `confidence` describe that other recording's own link to the song (or to this recording), not this recording's link.
- `GET /tracks/{id}/versions/compare?other=` (`library.view`) → `{ track_id, other_id, similarity: [Similarity], relationships: [Relationship] }`: what was measured between two recordings and the `derived_from` links between them (either way).
- Tracks also carry `version_types` and `composition_id` everywhere they are listed, and `source_title` when it differs from the title (left out otherwise).

Editing (`metadata.edit`):
- `POST /tracks/{id}/versions/detect` detects now.
- `PUT /tracks/{id}/version-types { types }` sets exactly these types, confirmed; the others are rejected. An inactive module type can't be added (`422`) unless the track already has it.
- `PUT /tracks/{id}/source { source_title?, source_description? }` (≤ 500 and ≤ 2000 characters) edits where the recording came from; detection reads them again, the title doesn't change. → the versions payload.
- `POST /tracks/{id}/genre-suggestions/{genre_id} { status: accepted | dismissed }` → the versions payload; `404` without such a suggestion.
- `PUT /tracks/{id}/credits { credits: [{ name, role, artist_id? }] }` replaces the credits and locks them against detection.
  - Roles: `original_artist`, `performer`, `cover_artist`, `remixer`, `editor`, `producer`, `featured`, `composer`, `songwriter`, `arranger`, `uploader`, `source_channel`.
  - `DELETE /tracks/{id}/credits/lock` unlocks them.
- `POST /tracks/{id}/relationships { kind: recording_of | derived_from, composition_id? | related_track_id? | new_composition? }` creates a confirmed link. A derivation loop returns 422.
- `PATCH /relationships/{id} { status: confirmed | rejected }`.
- `DELETE /relationships/{id}` removes a link made by hand; automatic links are rejected instead, so detection doesn't suggest them again. `?forget=true` deletes an automatic link too, and a later detection pass may suggest it again.
- Automatic songs left with at most one recording are removed by the next `versions.detect` pass. Songs made or verified by hand, songs with a MusicBrainz work id, and songs with a hand-made or confirmed link are kept.

A Relationship is `{ id, kind, status (suggested | confirmed | rejected), origin (auto | user | musicbrainz | tags), method, confidence, evidence, track_id, composition, related_track, track, created_at, similarity }`. `method`: `title` (detection), `defines` (the recording a composition was made from), `musicbrainz`, `work_id`, `iswc`, `mashup_title`, `manual`. `similarity` compares the recording with the one it's made from, or with its composition's original.

**Review** (`metadata.edit`):
- `GET /versions/review?limit&offset` → `{ relationships (best first, with both tracks and their `similarity`), total, types: [{ track, type }] }`.
- `POST /versions/review { relationship_ids, status }`.
- `POST /versions/review/types { track_id, slug, status }`.

**Compositions.**
- `GET /compositions?q&genre_id&limit&cursor` → `{ id, title, original_artist, musicbrainz_work_id, verified }`. `genre_id` browses the compositions of a genre and its sub-genres (Phase 33).
- `GET /compositions/{id}` → `{ …, iswc, language, notes, origin, original_track, artists: [{ name, role, artist_id }], genres: [{ id, name, slug, source }], recordings: [{ track, types, relation, status, plays }], plays }`. `plays` are yours, across all recordings.
- `POST /compositions { title, original_artist?, musicbrainz_work_id?, genre_ids?, original_track_id? }`.
- `PATCH /compositions/{id}`: title, original artist, work id, original track, ISWC, language, notes, and `artists` with the roles composer, songwriter, lyricist or arranger.
- `PUT /compositions/{id}/genres` with a bare JSON list of genre ids (`["…", "…"]`, not an object).
- `POST /compositions/{id}/merge?into=`.
- `DELETE /compositions/{id}`: the recordings stay.
- Composition genres are separate from each recording's genres. A new composition takes the genres of its original recording; a cover keeps its own.

**Artists.** `GET /artists/{id}/versions` → `{ own, remixes_by, covers_by, covers_of, related }` (Tracks). `covers_of` are other artists' performances of this artist's songs; `related` are edits and remixes of them.

**Preferences.** `GET /me/version-preferences` and `PUT /me/version-preferences` take `{ mode, preferred_types, excluded_types, explicit, separate_versions, substitute_in_imports }`.
- `mode`: `include_all`, `prefer_original`, or `prefer_types` (with `preferred_types`).
- `explicit`: `any`, `explicit` or `clean`.

Where they apply:
- Search ranks excluded versions last and, among equally relevant results, preferred versions first.
- Recommendations, mixes and radio never include excluded versions, and keep one version of a song per list (the preferred one).
- Smart playlists leave out excluded versions unless their rules use `version_type`.
- Playlist imports and subscription matching:
  - never pick an excluded version automatically, unless the imported title asks for it;
  - settle near-ties by preference;
  - with `substitute_in_imports`, use your preferred version of a matched song.
- `separate_versions` asks players to keep versions of one composition apart when shuffling (`composition_id` is on every track). Smart playlists sorted at random (`sort: random`) apply the same spacing on the server (recordings of one composition at least eight places apart where possible; nothing dropped).
- Smart playlists whose rules don't use `version_type` also follow `prefer_types` / `prefer_original` (Phase 33): when the playlist would hold several recordings of one composition (confirmed links) and one of them is of a preferred kind (or the original), only that one is kept, at the place of the first one listed. Compositions none of whose recordings is preferred keep all of them.

**Statistics.** `GET /statistics/compositions` takes the same period parameters as the other statistics and returns `{ items: [{ composition, plays, recordings: [{ track, plays }] }] }`. Plays of every recording of a song are added up. Recording and artist statistics stay per recording and performer.

**Rewind** adds cards when the data exists (songs count recordings with a confirmed link only, like statistics):
- `top_composition`: most played across versions (2+ versions played), with `composition_id`;
- `version_mix`: `alternative_share` of listening on alternative versions, `basis` `listening_time` (Phase 33: by listening time; older reports: `plays`), and `favorite_type` `{ slug, name, plays }`;
- `top_cover` and `top_original`;
- `favorite_cover_artist` (Phase 33): `{ artist, plays, covers }`: who performed the covers played most (credited like artist statistics; 2+ plays);
- `favorite_remix` (Phase 33): `{ track, plays, remixers }`: the remix played most (2+ plays);
- `favorite_remixer`: `{ name, artist_id, plays }` (`artist_id` is null for a remixer who isn't a library artist);
- `most_versions`: the song with the most versions the listener played or liked in the period (3+), `{ composition_id, title, original_artist, count, played, liked }` (Phase 33; older reports counted the library's versions and have no `played`).

Version insights can be turned off one by one: `preferences.rewind.hidden_cards` (`PUT /me/preferences`) lists the card types to leave out (only the eight above; others are ignored). Every report then comes without them and with `hidden_cards`; stored reports keep them, so turning one back on shows it again.

**Smart playlists** have a `version_type` field: `eq`/`ne` a type, `empty` for no version type, `not_empty` for any. Phase 33 adds `composition_genre` (kind `genre`): recordings whose composition has the genre or one of its sub-genres (`empty`: no composition genre), whatever the recording's own genres.

**Folder templates** (library, acquisition and Inbox) know these placeholders:
- `{version_type}`: empty for originals, so a `{version_type}/` folder disappears;
- `{original_artist}`, `{original_title}`, `{performing_artist}`, `{remix_artist}`, `{editor}`, `{composition_id}`.

Phase 33: for a track in the library they come from the database, and the title only fills what it doesn't know: `{version_type}` from its confirmed version types (the title's, minus types someone rejected, while none is confirmed); `{original_artist}` and `{original_title}` (versions only) from its confirmed song (the composition's original artist and title), else the recording it was made from, else an `original_artist` credit; `{performing_artist}` as artist statistics credit it (a nightcore edit: the original performers); `{remix_artist}` and `{editor}` from its credits; `{composition_id}` the confirmed song's MusicBrainz work id, else Sonara's composition id. A download knows what its upload says (an edit's original artist and title; its channel is the `{editor}`); an Inbox file its title. `library.version_templates` give version types folders of their own (see LibrarySettings).

Inbox routing rules can match `version_type`, for example to send nightcore edits to their own library. By default recordings are filed by their performing artist and release, never copied into several folders.

**Settings group `versions`** (`metadata.edit`): `{ "enabled": true, "use_musicbrainz": true, "tempo_detection": true, "type_auto_confirm": 0.8, "auto_confirm": 0.9, "review_floor": 0.5, "max_title_group": 30, "audio_matches_per_run": 40 }`. Version types written in titles count as confirmed from `type_auto_confirm`; source titles (0.75) and weaker evidence wait for review. `audio_matches_per_run` (0–1000, Phase 33): how many pairs each pass compares by sound (with `tempo_detection`; 0 turns it off).

**Version types from modules** (Phase 33): see Modules → "Version types from modules".

## Modules ✅

Phase 19. Modules are third-party extensions that run as separate services. The protocol, manifest reference, signatures, hooks, interface blocks and provider operations are in [MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md).

**Administration** (`system.manage`; API keys never reach these):

| Endpoint | What it does |
|----------|--------------|
| `GET /modules` | List modules (Module) |
| `POST /modules/validate { manifest \| manifest_url }` | Check a manifest without registering: `{ manifest, compatible, problems, warnings, permissions: [{ id, description }], capabilities: [{ id, interface }], events, network: { required, enforced: false, note }, automation: { triggers: [{ id, label }], actions: [{ id, label, destructive, permission }] } }` |
| `POST /modules { manifest \| manifest_url, secret? }` | Register a module (201). It stays `registered` until enabled, or `incompatible`. `secret`: the one the module was started with (`SONARA_MODULE_SECRET`; at least 32 characters of letters, digits and `- _ + / = . ~`); without it Sonara makes one to copy into the module. Errors: 409 for a duplicate id, 422 with field paths such as `manifest.frontend.sidebar.0.source`. |
| `GET /modules/{id}` | One module, with `config_schema`, `config` (secret values masked), `frontend`, `provider`, `versions` and `assets` (custom component files: `{ declared, stored, version, error, source (base_url \| module), allowed }`) |
| `POST /modules/{id}/permissions { grant, deny }` | Review requested permissions |
| `POST /modules/{id}/enable` | → `{ module, warning }`. 409 until every permission is decided, or when the module is incompatible. |
| `POST /modules/{id}/disable` | Stop using the module at once: no restart, its key dies, hooks, providers and extensions stop |
| `PUT /modules/{id}/config` | Save settings (a JSON object), validated against the manifest. Errors are reported as `config.<key>`. → `{ config, warning }` |
| `POST /modules/{id}/reload` | → `{ health, warning, update_available }`. Also downloads the custom component files again. |
| `POST /modules/{id}/update { manifest \| manifest_url }` | Move to another version; new permissions wait for review |
| `POST /modules/{id}/health` | Check health now |
| `GET /modules/{id}/connection` | `{ module_id, api_url, api_key, secret, granted, scopes, signature }`. Audited. |
| `PUT /modules/{id}/secret { secret }` | Use the secret the module was started with for every request to it (pre-shared; the SDKs refuse activations they can't verify). An enabled module is activated again → `{ warning }`. Audited. |
| `GET /modules/{id}/logs?limit` | The module's log: health, hooks, calls, actions, lifecycle |
| `GET /modules/{id}/deliveries?limit` | Hook deliveries |
| `DELETE /modules/{id}?remove_data=` | Remove the module. With `remove_data=true` also what Sonara kept for it: its custom field values and analysis results, identifiers at its music service (`mod_…`) on library tracks and discovered recordings, its place in recommendations and people's provider choices, and candidates only it suggested in open recognitions. People's own data is kept but unlinked: followed artists, compilation sources, and playlist subscriptions (paused). |
| `GET /modules/directories` | Where each directory is: `{ directories: [{ kind: registry \| official \| community, title, source: settings \| environment \| default, url, public_key, official_public_key (registry only), environment: {…what applies without this page}, environment_source: environment \| default, env: {…the variables' names}, default: {…the official values}, problems: { field: message } }], defaults: { registry, official, community }, project_registry: {…the registry's defaults, as in 1.3.0} }`. Where values come from, first match wins: saved on this page; the environment, when the address variable is set (set to nothing: off; keys only from the directory's own variables); the Sonara project's official directories (registry `Sonara-Registry/main/registry.json`, official `Sonara-Modules/main/registry.json`, community `Sonara-Registry/main/community.json`, all signed with the official key) |
| `PUT /modules/directories/{kind} { url, public_key, official_public_key? }` | Set a directory on the website. It replaces the directory's environment variables as a whole (an empty `url` turns it off, an empty key means none) and takes effect at once in every process (within 15 s), with the six-hour copy of that directory dropped. Addresses are `http(s)` without a user name or password (≤ 500 characters); keys must be Ed25519 public keys (base64 of the 32 raw bytes, or PEM). `official_public_key` exists for the registry only. Audited (`modules.directories.update`). → the listing; `422` with `fields` otherwise |
| `DELETE /modules/directories/{kind}` | Follow the directory's environment variables again → the listing |
| `GET /modules/registry` | The module directories, official and community (Phase 22), see below |
| `POST /modules/registry/refresh` | Download the directories again and flag updates of installed modules |
| `GET /modules/registry/{id}/preview?version=&directory=` | What a release asks for before installing it: the manifest is downloaded and checked like an install (checksum, signature, identity, compatibility), nothing is registered → the `POST /modules/validate` report plus `{ id, version, directory, official, manifest_sha256, signature_checked }` |
| `POST /modules/registry/{id}/install { version?, directory? }` | Install a release, or move an installed module to it → `{ action: installed \| updated, module }`. Without `version`, the newest compatible release; `directory` (`registry` \| `official` \| `community`, as the entry's `directory` says) is optional. 409 when no release runs here, the version is already installed, or the manifest's checksum or signature doesn't match; 422 when the manifest can't be downloaded from a public `https://` address or doesn't match the release. |

Custom component files (`ui:custom_code`, Phase 26) are downloaded and checked when the module is enabled, when the permission is granted while it's enabled, after an update and on reload; revoking the permission removes them. A warning in the enable/reload answer says when they couldn't be downloaded (`assets.error`); the components stay off until then.

A Module is `{ id, name, description, author, license, homepage, repository, version, update_available, runtime (container | remote | static), entrypoint (null for static modules), manifest_url, capabilities: [{ id, interface }], status (registered | enabled | disabled | incompatible), official, health (unknown | healthy | degraded | unhealthy), health_checked_at, health_detail, last_error, permissions: [{ id, description, status, decided_at }], events, warnings, problems, network: { required, enforced, note }, enabled_at, created_at, updated_at }`. `network` repeats what the manifest says about network access; Sonara doesn't run modules, so it can't enforce it (`enforced` is always false).

**Settings panels** (`frontend.settings_panels`): `GET /modules/extensions` lists a panel with a `source` to everyone its `permission` allows (Settings → Module settings shows its blocks, fetched with `GET /modules/{id}/ui/<source>` like any page; `input` and `button` blocks run page actions); a panel without one is the module's settings form and is listed to administrators only.

**Modules' service accounts and events.** A module's service key opens `GET /api/v1/ws` and `GET /api/v1/events` with the channels its grants cover: `library` (`library:read`, the same library events people get), `download` (its own download requests), and `playback` (`playback:read`) and `playlist` (`playlists:read`) for the people who share their activity with modules, each event a copy with the person's `user_id` in `payload`.

**Music videos from modules.** Modules with the `music_videos` provider capability are asked (`get_music_videos`) during video matching, after MusicBrainz and the YouTube search. Their videos must be YouTube, Vimeo or Dailymotion videos (they play in that service's player) and are scored like YouTube's results, never above the module's own `confidence`; a clearly official one is confirmed, the rest wait for review. A failing module is skipped; switching the module's service (or YouTube, Vimeo or Dailymotion) off in Integrations skips it.

**Workflow triggers and actions from modules** (Sonara Flow, Phase 29). A manifest's `automation` section declares `triggers: [{ id, label, description, produces: [{ path, type, label }] }]` and `actions: [{ id, label, description, fields, produces, destructive, idempotent, permission?, scopes, dry_run, timeout_ms }]`. Triggers need the module permission `automation:triggers`, actions `automation:actions` (both reviewed like any permission; static modules can't have either). Ids are 1–40 of `[a-z0-9_-]` (no dots). Action `fields` use Flow's field shape with a safe subset of types (`text`, `textarea`, `number`, `boolean`, `select`, `multiselect`, `duration`, `datetime`, `template`, `track`, `album`, `artist`, `playlist`, `genre`, `mood`, `key_value`, `list`); only `text` fields can be `secret`; the key `retry` is reserved. A condition is an action whose output holds a boolean.
- `POST /modules/self/automation/events { trigger, payload?, user_id?, execution_id? }` (the module's service key; scope `automation:events`, which only modules granted `automation:triggers` get) → `202 { accepted, event_id, listening, trigger }`. `trigger` must be one of the module's declared triggers (`422`); `payload` is a JSON object of at most 64 KB (`413`) without `user_id` or `event` (Sonara sets those). With `user_id` the event is about that person, and it's only accepted when they share their activity with modules (`403`, `details.reason: "not_shared"`). `execution_id`: when the event results from one of the module's action calls, pass that call's `context.execution_id`, so loop protection counts the event as caused by that run. `event_id` is `null` and `listening` false when no enabled workflow listens. At most 120 events a minute per module (`429`). Anyone else gets `403`.
- Sonara calls an action with `POST <entrypoint>/sonara/v1/automation/actions/<id>`, signed like every call, with `{ action, config, context: { execution_id, workflow_id, node_id, step_id, attempt, test, dry_run, scope, user_id } }`; `X-Sonara-User` is the workflow's owner. The module answers `{ outputs: {...}, would? }` or `{ error: { code, message, retry } }`, within the action's `timeout_ms` (1–60 s, default 10 s) and 256 KB. When the context says `dry_run: true` it must not change anything; actions that don't declare `dry_run` are skipped in test runs. See Sonara Flow → Module-provided nodes.

**Data from modules** (also for API keys with the matching scope):
- `POST /inbox/uploads` multipart `file`, optional `batch` (a folder name; files of one album share it; default `upload-<module id or user name>`) and `complete` (default `true`: writes the batch's marker file when the Inbox waits for one) (`inbox.upload`; modules: `inbox:upload`; API keys: `inbox:write`) → `201 { path, batch, size_bytes, sha256, readiness, complete }`. The file is streamed into a hidden temporary file inside the inbox folder and moved to `<inbox>/<batch>/` without replacing anything (`name (2).flac`…); the Inbox then processes it like any file in its folder. `409` while the Inbox is off; `422` for a type the Inbox doesn't import, an empty file, more than 2 GB, or an unsafe batch name.
- `PUT /tracks/{id}/analysis/module` body `{ bpm? (20–400), key? (A–G with # or b), mode? (major | minor), energy?, danceability?, valence?, acousticness?, instrumentalness?, speechiness?, confidence? (each 0–1), loudness_lufs? (−70–10), labels? (up to 20, 1–60 characters), extra? (up to 20 named text, number or boolean values) }` (modules granted `analysis:write` only; `403` for anyone else) → `{ module_id, module, module_version, values, conflicts: [{ field, module, sonara }], updated_at }`. It replaces that module's previous result for the track. `DELETE` the same path → `204`.
- `PUT /tracks/{id}/version-types/module { types: [{ slug, confidence (0–1), evidence? (≤ 300) }] }` (up to 10; modules granted `versions:write` only, scope `versions:write`; `403` for anyone else) → the track's assignments `[{ slug, status, origin, confidence, evidence, sources, module_id }]`. It replaces what the module said about the track before. Each type must be active (`422`). The module's word is kept as its source on the assignment (origin `module`): confirmed from `type_auto_confirm`, a suggestion below it; a person's decision (or a rejection) is never changed. `DELETE` the same path withdraws everything the module said about the track → `204`.
- `GET /tracks/{id}/analysis/modules` (`library.view`) → `{ items: [same shape] }`. Sonara's own analysis is never changed and stays what Sonara uses; `conflicts` lists where a module's bpm (more than 2 apart), key, mode, energy or danceability (more than 0.15) or loudness (more than 1.5 LU) differs from it. Results stay when a module is removed, unless its data is removed too.

**Version types from modules** (Phase 33). A manifest's `version_types: [{ slug, name, description?, category (edit | performance | arrangement | derivative | release | other), same_performance?, keywords? }]` (up to 20; slug 2–32 of `[a-z0-9_]` starting with a letter; keywords as for administrators' types) needs the permission `versions:write`. The types exist while the module is enabled and the permission granted (`active: true`); switched off, the permission revoked, a type no longer declared, or the module removed without its data: the type stays with its assignments but is inactive. Removing the module with its data deletes its types (their assignments with them; recordings stay) and withdraws its suggestions on other types. A slug Sonara already has (built-in, an administrator's or another module's) isn't taken over: the module's type is skipped and its log says so. Suggesting types for tracks: `PUT /tracks/{id}/version-types/module` above.

**The module directories** (`GET /modules/registry`) → `{ configured, server_version, directories: [Directory], modules: [Entry] }`.
- A Directory is `{ kind (registry | official | community), configured, url, name, verified, signature_required, fetched_at, error, module_count, theme_count, template_count, skipped: [{ position, id, problems }], newer }`: the Sonara registry (`SONARA_REGISTRY_URL`) first, then the older official and community directories. An id an earlier directory lists is reported in a later one's `skipped` and ignored. `newer` counts the registry entries whose type or template kind this version of Sonara doesn't know (a newer Sonara's, such as a new template kind): they are left out without being reported as unreadable.
- An Entry is `{ id, name, description, author, license, official, directory, categories, repository, documentation, homepage, security_review: { status (reviewed | unreviewed | flagged), reviewed_at, reviewer, notes, report_url }, releases: [{ version, manifest_url, manifest_sha256, manifest_signature, released_at, notes, changelog_url, sonara_api_version, minimum_sonara_version, maximum_sonara_version, image, image_digest, runtime (container | remote | static, when the registry says), problems }], latest, latest_compatible, compatible, installed_version, installed_status, update_available }`.
- Releases come newest first. `problems` says why a release can't run on this server.
- `official`: in the Sonara registry, true only when the entry carries an `official_signature` that the official key (`SONARA_OFFICIAL_PUBLIC_KEY`) verifies over its canonical JSON (the entry without `official` and `official_signature`, keys sorted, no spaces, UTF-8); an official entry's releases must be signed with the same key. In the older directories, true only for entries from the official directory whose signature was verified. The entry's own `official` field is always ignored.
- When a download fails, the last good copy is returned with `error` set. Sonara never installs anything by itself. The index format is in [MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md#community-module-directory).

## Themes and templates ✅

**Themes** are data packages: the twelve color tokens (`background`, `surface`, `surface_alt`, `text`, `text_muted`, `accent`, `accent_text`, `border`, `danger`, `success`, `warning`, `focus`) for `dark` and/or `light`, plus optional `sidebar`, `player`, `panel`, `glow`, `waveform_played` and `waveform_rest`; a `radius` (0–24), a `font` (`system` | `serif` | `mono` | `rounded`); optional images (`preview`, and backgrounds `background` (the page), `sidebar`, `player`, `panel`, `login`: `{ url (https), sha256, fit (cover | top | tile | contain), opacity (0.05–1) }`, at most 2 MB, stored as artwork); `components`, the variant every part of the interface uses (Phase 26, below); `requires` (modules, `[{ type: "module", id, minimum_version? }]`, up to 5) and `suggests` (templates, `[{ type: "template", id }]`). Stylesheets and scripts are refused. Every palette is contrast-checked: text on `background`/`surface`/`surface_alt` ≥ 4.5:1, `text_muted` ≥ 3:1, `accent_text` on `accent` ≥ 4.5:1, `accent` and `focus` on `background` ≥ 3:1; failing themes get `422` listing each pair. With the optional tokens: `text` on `sidebar`, `player` and `panel` ≥ 4.5:1 and `waveform_played` on `player` (or `background`) ≥ 3:1. An accent below 4.5:1 against the background is a warning (fine for controls, not for small text), and so is a `waveform_rest` below 1.5:1. The format is in [THEMES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/THEMES.md); [docs/theme-schema-v1.json](theme-schema-v1.json) is the format as JSON Schema.

**Components** (every part is optional; the defaults are Sonara's own look, `GET /themes` → `defaults`):

| Part | Fields |
|------|--------|
| `seek_bar` | `style` (plain \| thin \| waveform \| mirrored \| dots \| module; default plain: a slim line), `bars` 40–160, `gap` 0–4, `rounded`, `component` (with style module), `fallback` (when there's no waveform or the component isn't available) |
| `player_bar` | `layout` (standard \| centered \| compact \| floating), `artwork` (square \| rounded \| circle \| hidden), `background` (solid \| blur \| transparent) |
| `now_playing` | `artwork` (square \| rounded \| circle \| vinyl), `chips` (format, quality and genre chips), `background` (none \| artwork_blur \| glow), `artwork_component`, `visualizer` |
| `sidebar` | `style` (solid \| transparent \| glass), `active` (pill \| bar \| tint), `icons` |
| `cards` | `artwork_radius` (0–48, null = the theme's radius), `artists` (circle \| rounded \| square), `shadow` (none \| soft \| glow), `hover` (none \| lift \| glow \| zoom), `titles` (below \| overlay) |
| `buttons` | `shape` (pill \| rounded \| square), `style` (solid \| soft \| outline) |
| `track_rows` | `striped`, `artwork`, `numbers`, `hover` (tint \| outline) |
| `headers` | `style` (plain \| gradient \| artwork_blur \| glow) |
| `background` | `style` (solid \| gradient \| glow \| image; image needs `images.background`), `gradient_angle` 0–360, `component` |
| `typography` | `heading_font` (a font, null = the theme's), `scale` 0.85–1.25, `heading_weight` (400–800, null = Sonara's own), `letter_spacing` (tight \| normal \| wide), `uppercase_labels` |
| `effects` | `glow` (none \| soft \| strong), `blur`, `motion` (full \| reduced \| none; people's reduced-motion setting wins), `borders` (none \| subtle \| strong), `scrollbars` (thin \| default) |
| `icons` | `stroke` (thin \| regular \| bold) |

`component`, `artwork_component` and `visualizer` name a custom component as `"<module id>:<component id>"` of a module the theme lists in `requires` (targets `seek_bar`, `artwork`, `visualizer`, `background`; see Modules).

**Theme** = `{ id, name, version, author, license, description, official, source (registry | upload), enabled, modes: { dark?, light? }, radius, font, components (every part, defaults filled in), preview_url, background_url, backgrounds: { <main | sidebar | player | panel | login>: { url, fit, opacity } }, requires: [{ id, minimum_version, status (enabled | installed | outdated | missing), name, version }], suggests, contrast: { <mode>: { ok, checks: [{ foreground, background, ratio, minimum, ok }], warnings } }, installed_at, updated_at }`.

- `GET /themes` → `{ items: [Theme], selected, defaults }` — installed themes (administrators also see switched-off ones); `selected` is your `theme_id`; `defaults` is every part's built-in variant.
- `GET /themes/{id}` → `Theme`.
- `POST /themes/check { theme }` (`system.manage`) → `{ id, name, version, contrast }` — validate without installing (`422` with every problem).
- `POST /themes { theme }` (`system.manage`) → `201 { action (installed | updated), theme }` — install from JSON; replaces a theme with the same id.
- `PATCH /themes/{id} { enabled }` · `DELETE /themes/{id}` (`system.manage`). Deleting clears everyone's choice of it.
- Choose one with `PUT /me/preferences { …, theme_id }` (`null` for Sonara's own colors; `422` for a missing or switched-off theme, unless it's the unchanged current choice, so clients can send the whole preferences object). `theme` stays the dark/light/system choice.
- An installed theme and a module's named color set (`frontend.themes`) are alternatives: choosing one clears the other in the web app, and an installed theme wins if both are set.

**Templates** are reusable configurations from the registry, copied into your account (or the server settings) when applied. `kind` and what applying creates:

| Kind | Content | Creates | Needs |
|------|---------|---------|-------|
| `layout` | a layout config | a saved workspace layout (not activated) | — |
| `smart_playlist` | `rules`, `sort`, `sort_direction`, `limit_tracks`, `limit_minutes`, `description` | a private smart playlist | `playlists.create` |
| `widget` | `options`, `allowed_domains` | a Now Playing widget | `library.stream` |
| `organization` | `template` | the library's folder template | `system.manage` |
| `inbox_rules` | `rules` | Inbox rules added to the existing ones (same names skipped) | `system.manage` |
| `workflow` | a Sonara Flow workflow file (`format: "sonara-flow"`) | a workflow, switched off and unpublished, with the import review (see Sonara Flow → Import, export and templates) | `flow.use` |
| `collection_profile` | a portable collection profile (Phase 35) | a personal collection profile, automatic acquisition at most `suggest`, replication off, marked for review (see Sonara Collections) | `collections.use` |
| `collection` | a portable collection file (Phase 35) | a paused collection with monitoring and acquisition off, marked for review | `collections.use` |

A template may carry up to 10 `tags` (1–40 characters each); the registry lists them as the entry's `categories`. Workflow template entries may also carry `requires: { permissions, modules }`.

**From the Sonara registry** (`SONARA_REGISTRY_URL`, see [Modules](#modules-)):
- `GET /registry` (`library.view`) → `{ configured, server_version, themes: [Entry & { installed_version, update_available }], templates: [Entry & { kind }] }` — entries as in the module directories, with releases and `problems`.
- `GET /registry/themes/{id}/preview?version=` (`system.manage`) → `{ id, name, version, official, manifest_sha256, components, contrast, requires: [{ id, minimum_version, status, installed_version, in_registry, name, registry_version, official }], suggests }` — the release, downloaded and checked, not installed.
- `POST /registry/themes/{id}/install { version?, with_requirements? }` (`system.manage`) → `{ action, theme, modules }` — the release manifest is downloaded and checked (checksum; signature for official entries, which must have one), validated and installed (`409` when that version is installed). With `with_requirements`, the modules it requires that aren't here (or are too old) are installed from the registry first: `modules: [{ id, action (installed | updated | already_installed | not_in_registry), status, version?, needs_review? }]`. Their permissions still wait for review, and they still have to be enabled.
- `GET /registry/templates/{id}?version=` (`library.view`) → the template (`{ id, kind, name, version, content, … }`) plus `{ official, can_apply, manifest_sha256 }` — what applying would create.
- `POST /registry/templates/{id}/apply { version?, name? }` → `201 { kind, …ids }` (`layout_id`, `playlist_id`, `widget_id`, `organization_template`, `added`, or `workflow_id` with `review`); `403` without the kind's permission. Content is validated with the same rules as Sonara's own forms.

**For everyone:**
- `GET /modules/extensions` → `{ items: [{ module: { id, name, version, health, runtime }, sidebar, settings_panels, dashboard_cards, context_actions, page_actions, import_providers, discovery_sections, metadata_fields, rewind_cards, right_panels, themes, slots, seek_bar_markers, components }] }`.
  - Only enabled modules are listed, and only the items your permissions allow.
  - Sidebar items carry `key` (`module:<id>:<item>`), which you add to Your Library with `PUT /me/library/items?key=` or use as a layout's Home (`home: "module:<id>:<item>"`).
  - Pages, cards, panels and slots have either `source` (blocks, below) or `component` (an embed component of the same module).
  - `slots`: `{ id, title, slot, source | component, refresh_s, context (track_id | album_id | artist_id | playlist_id | null) }`. Slots about what's playing (`now_playing.*`, `player.extra`, `full_screen.bottom`) and `seek_bar_markers` are listed only when the module may read playback and you share your listening with modules; album, artist and track slots need the module's `library:read`, playlist slots `playlists:read`.
  - `components`: `{ id, title, description, target (embed | seek_bar | visualizer | artwork | background), entry, url, capabilities, height, permission }` — only when the module has `ui:custom_code` and its files are here. `url` is the sandboxed entry page (its token changes daily, so refresh the list). `capabilities` are what the component may use: `module.actions` is removed from components that receive what you listen to unless the module may read playback and you share your listening. The bridge is in [MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md#custom-components).
- `GET /modules/{id}/ui/{source}` → a page of declarative blocks fetched from the module. Returns 404 for an undeclared source, and 424 `module_unavailable` when the module fails or sends content outside the block schema. Blocks: `heading`, `text`, `stats`, `list`, `table`, `tracks`, `badge`, `link`, `button`, `divider`, `chips`, `properties`, `progress`, `callout`, `albums`, `artists`, `input` and `columns`.
- `GET /modules/{id}/slots/{item}?track_id=|album_id=|artist_id=|playlist_id=` → the slot's blocks for its context. `422` when the slot's context is missing or another one is given; `403` when it's about what's playing and you don't share your listening; `424 module_unavailable` as above.
- `GET /modules/{id}/markers/{item}?track_id=` → `{ markers: [{ position_ms, label, kind (chapter | cue | highlight) }], ranges: [{ start_ms, end_ms, label, tone }] }` for the track being played (needs shared listening, `403` otherwise).
- `GET /modules/{id}/ui-assets/{token}/{path}` (no sign-in; the token is in `components[].url`) → a component file with `Content-Security-Policy: sandbox allow-scripts; default-src 'none'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'…`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Access-Control-Allow-Origin: *`. `404` for an unknown file, an expired token, or a module that's off, lost `ui:custom_code` or whose files didn't check out.
- `POST /modules/{id}/actions/{action} { target_type?, target_ids?, value? }` → `{ message, blocks }`. Runs a context action (targets must match the declaration), a page action (buttons on the module's pages, no targets) or an import provider.
- `GET /modules/fields/{track|album|artist}/{id}` → `{ items: [{ module_id, module, id, label, type, description, value }] }`.
- `PUT /modules/{module_id}/fields/{field}/{entity_type}/{id} { value }` (`metadata.edit`) sets a field value; null clears it. Values are checked by type: number, `https://` URL or ISO date.
- `GET /me/module-sharing` and `PUT /me/module-sharing { share_activity }`: let modules receive events about your own activity (playback, playlists, Rewind, discovery). Off by default.

**Integration points:**
- **Music services:** modules with a `provider` section appear in `GET /integrations/providers` (ids `mod_…`), and their `url_patterns` work in `POST /integrations/resolve` and `/integrations/import`.
- **Recognition:** `recognition_provider` modules take part in recognition after Sonara's fingerprint database and AcoustID, and before the paid services. Modules granted `recognition:audio` also receive a 15-second MP3 clip with each library request and are asked about microphone recordings (`POST /recognition/listen`) before AudD and ACRCloud; `GET /recognition/listen` then counts them as available services. Their candidates may carry `isrc` and an `https` `link`.
- **Isolation:** every call to a module has a timeout and a 1 MB limit. After five failures in a row a module is paused for a minute.

## Event webhooks ✅ (signed in)

Your own webhooks for Sonara events. They are separate from notification webhooks (see Notifications). The event types and payloads are the hook events in [MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md#hooks).

**Which events you can subscribe to:**
- events about your own activity (playback, likes, playlists, preferences, Rewind, discovery);
- library events with `library.view` (Sonara Quality's `quality.*` events also need `quality.use`);
- downloads with `acquisition.request`;
- `user.created` with `users.manage`;
- system events (`system.started`, maintenance, storage, backups, integrations, modules, failed jobs) with `system.manage`.

The full list, with each event's payload, is in the Sonara Flow section (Trigger events).

**Endpoints:**
- `GET /me/event-webhooks/events` → `{ items: [{ type, scope }] }`.
- `GET /me/event-webhooks` → `{ items: [EventWebhook] }`.
- `POST /me/event-webhooks { name, url, event_types }` (201). `secret` is shown once. At most 10. Addresses are checked like notification webhooks: https, and private networks only when an administrator allows them.
- `PATCH /me/event-webhooks/{id} { name?, url?, event_types?, enabled? }`. Turning a webhook back on resets its failures.
- `DELETE /me/event-webhooks/{id}`.
- `POST /me/event-webhooks/{id}/test` → `{ ok, status, error }`. Sends a `ping` event.
- `GET /me/event-webhooks/{id}/deliveries?limit` → `{ items: [{ id, event_id, event_type, status (pending | delivered | retrying | failed | skipped), attempts, response_status, error, duration_ms, next_attempt_at, created_at, delivered_at }] }`.

**Delivery:**
- The body is `{ id, type, version: 1, ts, user_id, payload }`, plus `origin: { execution_id, workflow_id, correlation_id, depth }` when a Sonara Flow run caused the event.
- Headers: `X-Sonara-Event`, `X-Sonara-Delivery`, `X-Sonara-Timestamp`, and `X-Sonara-Signature: sha256=HMAC(secret, "<timestamp>.<body>")`.
- Deliveries are retried on network errors, 429 and 5xx after 30 s, 2 min, 10 min and 1 h.
- Five failed deliveries in a row turn the webhook off and notify you.
- Deliveries are kept for 14 days (failed ones for 30).

## Compilation importer ✅ (`imports.create`)

Phase 20. Turns long recordings into tracks: album compilations, continuous DJ mixes, soundtracks, concerts, videos with several songs, and files with a CUE sheet.

**Sources:**
- A track already in the library. Its embedded chapters (read with ffprobe) or a `.cue` file next to it are used when present.
- An authorized link. Its video chapters, or timestamps in its description, are read first. The audio is downloaded through the acquisition engine, where authorized sources and approvals apply (`acquisition.request`). It becomes the source when it arrives in the library.
  - The link's uploader is never taken for the artist; only an artist the service itself names becomes the album artist.
  - When the library already has the link's audio (the download job is `skipped`) or another request's download is reused, the file isn't this import's own: `source.removable` stays `false`.
- With the setting `enabled` off, new imports, processing and `materialize` answer 403 `{ details: { reason: "disabled" } }`. Existing imports stay readable and can be deleted.

**Chapters:**
- Each chapter is `{ start_ms, end_ms, title, artist, album, excluded, uncertain }`. Exclude intros, adverts or outros.
- When a source only gives starts, each chapter ends at the next start, and the last at the recording's end.
- Album tracklists that give lengths (`1. Title 3:42`) are read as lengths: each track starts where the previous one ends. `times: auto` picks lengths when the times don't increase, or when times after the titles add up to about the recording's length (within 15 s or 3 %); `starts` and `lengths` choose explicitly. The response's `times` says which was used.
- Boundaries that were worked out rather than given are marked `uncertain`: silences, transitions, album or pasted lengths. Continuous mixes rarely have clean gaps, so check them.
- A chapter's artist is the one its tracklist, CUE sheet or chapter data names. Without one it is the album artist only when `same_artist` is set ("every song is by the album artist"); otherwise the track is `Unknown Artist`. All tracks of an import share one album artist: the import's, the artist every chapter shares, or `Various Artists`.

**Processing** happens in the background and makes a playlist in the original order and a report. There are two modes:
- **`virtual`:** each chapter becomes a track that plays its span of the original. Nothing is copied, and the original keeps its continuous listening.
  - Tracks have `segment: { source_track_id, source_title, start_ms, end_ms, source_stream_url }`, and `format` is `null` (a part owns no file of its own).
  - Players can play the original between those offsets. `GET /tracks/{id}/stream` sends the span as its own file, cut once with FFmpeg and cached. Without FFmpeg it returns 503 with that explanation.
  - Virtual tracks are available exactly when the original is. They can later be turned into files.
- **`split`:** each chapter is cut into its own file with FFmpeg, tagged and checked for duplicates against the library (checksum and fingerprint), then stored in a writable library with its folder template. Needs FFmpeg and `library.manage`.
  - Copy mode keeps the original codec. `accurate` re-encodes lossy sources for exact boundaries; lossless sources always become FLAC.
  - Duplicates are not stored again; the playlist uses the existing track.
  - Songs without a confident artist are queued for recognition, and new tracks for MusicBrainz enrichment. Virtual parts own no file to listen to, so they are identified once they become files.
- `materialize` makes a split import (`options.materialize_of`) of the parts that are still virtual, without a second playlist. When a part becomes a file, its virtual track is folded into it: playlist entries, likes, ratings, statistics and history move, and the virtual track is deleted. Parts that couldn't be made stay virtual. The virtual import's report gets `materialized_into`.

**The original:**
- It is kept by default.
- `archive` moves it out of the library to `<data>/compilations/archive` (writable libraries only).
- `remove` deletes only the file this import's own download created (`source.removable`). A file the library already had is never deleted, even when a link points to it.
- Either happens only after every chapter that isn't excluded was made (or found as a duplicate) and its file is still there, only when the run wasn't cancelled, and never while virtual tracks of another import play the recording. Otherwise the original is kept and the report says why (`original: "kept, because 1 of 3 chapters weren't made"`, `original_requested`, `verified: false`).

**Endpoints:**

| Endpoint | What it does |
|----------|--------------|
| `GET /compilations` | Your imports (all of them with `library.manage`) |
| `GET /compilations/options` | `{ enabled, default_mode: virtual \| split, ffmpeg, min_segment_s, tracklist_providers: [{ id, name }] }`: what the importer can do here. The process dialog starts on `default_mode`. |
| `POST /compilations { track_id \| url, name? }` | Start an import (201) |
| `GET /compilations/{id}` | The import, see below |
| `PATCH /compilations/{id} { name?, album?, album_artist?, same_artist? }` | Edit the import. `same_artist`: chapters without an artist are by the album artist. |
| `PUT /compilations/{id}/chapters { chapters }` | Save the edited chapters all at once. Overlaps (`chapters.N.start_ms`) and spans past the end are refused; fields a GET returned may be sent back. → `{ compilation, warnings, errors }` |
| `POST /compilations/{id}/parse { text, format: auto \| timestamps \| cue \| json, times: auto \| starts \| lengths }` | Chapters from a pasted tracklist, CUE sheet or JSON chapter file. → `{ compilation, warnings, errors, times: starts \| lengths }` |
| `POST /compilations/{id}/from-source { kind: chapters \| cue \| description }` | Use the chapter information found with the source again |
| `POST /compilations/{id}/detect { method: silence \| transitions \| album \| durations, album_id?, durations_ms?, noise_db?, min_silence_ms?, min_length_s? }` | Boundaries from silences (FFmpeg `silencedetect`), from transitions and acoustic changes in the sound (`transitions`, see below), from an album's track lengths, or from given lengths. All uncertain. 503 without FFmpeg for `silence` and `transitions`. |
| `POST /compilations/{id}/from-provider { provider }` | Chapters from a module that supplies tracklists (`tracklists` provider capability, `get_tracklist` operation). 404 for an unknown provider or no tracklist, 424 when the module fails. `chapter_origin` becomes `provider`. |
| `POST /compilations/{id}/process { mode: virtual \| split, root_id?, original: keep \| archive \| remove, create_playlist, accurate, skip_duplicates, replace_in_playlists? }` | → 202, status `processing`. Errors: 409 while the link is still downloading; 503 for `split` without FFmpeg; 422 for a playlist in `replace_in_playlists` you can't change or that doesn't hold the recording. |
| `GET /compilations/{id}/playlists` | Playlists holding the recording where the tracks can take its place (Phase 35, see above) |
| `POST /compilations/{id}/materialize { root_id? }` | Turn a finished virtual import's remaining parts into files (a new split import; 202). 409 while one is running or when every part is already a file. Not for demo guests. |
| `POST /compilations/{id}/cancel` | Cancel processing |
| `DELETE /compilations/{id}?remove_virtual_tracks=` | Delete the import record. Files and playlists stay; with `remove_virtual_tracks` its virtual tracks (which own no file) go too, with the album and artists made for them once nothing else uses them. |

#### Split a download into tracks (Phase 35)

`POST /downloads` with `split` asks for a whole album or mix to be split once it's in the library. The download itself follows the acquisition rules as always (authorized sources, approvals, limits).
- Only for people who may use the compilation importer (`imports.create`) while it is turned on (and not demo guests). For anyone else it stays a plain download: `split.state` is `skipped` and `split.message` says why. This is checked again when the download finishes.
- While the job runs, the source's chapters, description and named artist are kept with it. When the track is in the library (`completed`, or `skipped` because the library had it), the worker (`compilations.after_download`) starts an import from it, with the same detection as a library track or a link: the video's chapters, chapters in the file, a CUE sheet next to it, or timestamps in the description. The source is `kind: "url"` with `download_job_id`; `removable` only when this download created the file. The album artist is the one the service names, else the downloaded track's artist (never the uploader); `split.same_artist` sets `same_artist`.
- **Confident chapters** are processed right away with `default_mode` from the settings (`virtual` when the person can't split into files or FFmpeg is missing), keeping the original (`original: keep`). Confident means: chapters the source gave (video or file chapters, a CUE sheet), at least two, with titles that aren't only numbers, none worked out or uncertain, no parsing warnings, covering at least 90 % of the recording.
- Anything else is **never cut on a guess**: description timestamps (they may be starts or lengths), numbered chapters, gaps, or nothing found. The import stays a `draft` with `options.review` (why), and the person gets a notification (category `imports`, "Review the tracks to split", `data: { kind: "compilation", import_id }`).
- With `playlist_id` and `replace_in_playlist` (the default), the tracks take the recording's place in that playlist (`options.replace_in_playlists`) and no extra playlist is made (`create_playlist: false`). Without them, the import makes its own playlist as usual.
- A recording that was split before (a completed import of the same track whose chapters were all made) isn't split again: its tracks are used (`split.state: done`, with that import's id when it's yours), so the library doesn't list the same songs twice.
- `split.state`: `waiting` (for the download), `processing`, `review`, `done`, `failed` (the message says why; if reading the chapters failed, a notification with `data: { kind: "download", download_id }`), `cancelled` (the import was cancelled or deleted: it stays one track), `skipped`. A finished download whose split task was lost is sent again by the acquisition reconcile pass after two minutes.

#### The tracks take the recording's place in playlists (Phase 35)

- `GET /compilations/{id}/playlists` → `{ items: [{ id, name, kind, owned, entries, replaceable, reason, suggested }] }`: your playlists, and ones you can add to, that hold the recording. Other people's playlists you can only look at aren't listed. `reason` says why a playlist can't be changed: a smart playlist (its rules choose its tracks), a playlist kept in sync with its source, or a shared playlist where you may only remove tracks you added and someone else added the recording. `entries` is how many times the recording is in it; `suggested` marks the download's playlist.
- `POST /compilations/{id}/process` takes `replace_in_playlists: [playlist id]` (at most 200; default none). Each must be `replaceable` (else `422`, field `replace_in_playlists`).
- Once processing completes and every chapter that isn't excluded was made (or found as a duplicate), the tracks go in, in order, where the recording first was, and every entry of the recording goes. A part the playlist already holds isn't added again. Each playlist is checked again and changed on its own; one that can't be changed any more is left as it was. A cancelled, failed or partly failed run leaves every playlist as it was.
- Whether the original stays in the library is the `original` option (kept by default; a file the library already had is never deleted).
- `report.playlists`: `[{ playlist_id, name, replaced, added, reason }]`.
- When parts of a virtual import become files (`materialize`) and a part turns out to be a track a playlist already holds, the virtual part's entry there goes instead of becoming a second copy.

`GET /compilations/{id}` returns:
- `{ id, name, album, album_artist, chapter_origin, mode, status (draft | processing | completed | failed | cancelled), options, playlist_id, report, error, source, chapters, … }`.
- `chapter_origin` says where the current chapters came from: `chapters` (embedded or video chapters), `cue`, `description`, `tracklist` (pasted timestamps), `json`, `album` (an album's track lengths), `durations` (pasted lengths), `silence`, `transitions`, `provider` (a tracklist module), or `manual` (saved from the editor).
- `same_artist`: chapters without an artist are by the album artist.
- `source` is `{ kind, track_id, url, provider, download_job_id, title, duration_ms, status (downloading | ready | failed), error, stream_url, has: { chapters, cue, description }, description, removable }`. `removable`: the file was downloaded by this import itself.
- `report` (after processing): `{ mode, created, duplicates, failed, excluded, playlist_id, original, original_requested?, verified?, root?, unidentified, recognition_queued, retired_virtual?, cancelled?, playlists? }`.
- `options` also holds `replace_in_playlists` and, for an import a download started, `download_job_id` (and `review` while it waits for review).
- Each chapter also has `id`, `position`, `status` (pending, done, duplicate, failed, skipped), `track_id` and `error`.

**Tracklist formats:**
- `00:00 - Song`
- `0:00 Artist - Title`
- `1:02:35 Artist - Title`
- `Track 01 [00:00:00] - Opening`
- `1. Song 3:42`
- ranges such as `00:00 - 03:42 Song`
- brackets, en and em dashes, `|` and bullets
- fractions such as `00:01:02.500`

**Transitions** (`method: transitions`): the recording is decoded with FFmpeg to 8 kHz mono PCM and cut into half-second frames (loudness and a 16-band spectral shape, computed with numpy). Boundaries are the strongest peaks of a novelty curve (how different the 10 s before and after a moment sound) plus loudness dips, at least `min_length_s` apart (default 60 s, never below `min_segment_s`). They are guesses: when fewer than half sit at a pause, a warning says the recording sounds like a continuous mix whose songs blend together.

CUE sheets use `TRACK`/`TITLE`/`PERFORMER`/`INDEX 01`. JSON chapter files can be a list of `{start, end?, title, artist?}` (seconds or `hh:mm:ss`), ffprobe's `{"chapters": [{start_time, end_time, tags.title}]}`, yt-dlp chapters, or `start_ms`/`end_ms`.

**Settings group `compilations`** (`library.manage`): `{ "enabled": true, "default_mode": "virtual", "min_segment_s": 10, "silence_noise_db": -40, "silence_min_ms": 1500 }`. `enabled` off refuses new imports, processing and `materialize` (403); `default_mode` is where the process dialog starts.

## External discovery, wishlist and original recordings ✅ (`library.stream`)

Phase 21. Discover now separates three things:
- music already in your library (the Phase 7 shelves);
- music available through enabled services;
- music that can be acquired from authorized sources.

### Sources and pipeline

**Sources:**

| Source | What it supplies |
|--------|------------------|
| Deezer (public API) | Similar artists, top tracks, recent releases, albums, genre charts, previews, release years |
| Last.fm (with `SONARA_LASTFM_API_KEY`) | Similar artists, top tracks, similar tracks (`track.getSimilar`), tag charts: genres, decades ("80s"), languages ("japanese"), moods ("chill") |
| ListenBrainz (public API, no account; one call a second) | Similar artists from listening data (`/1/lb-radio/artist/{mbid}`), an artist's most listened recordings (`/1/popularity/top-recordings-for-artist/{mbid}`) |
| MusicBrainz (public API; one call a second) | Artist relationships: members, bands, collaborations, other names. Their tracks come from a source with top tracks (Deezer). Also search, for originals and versions |
| Modules with `recommendations` | Their own recommendations |
| Apple Music | Search, for originals and versions |

Spotify's recommendation endpoint is not needed or used. YouTube, Spotify, SoundCloud, Apple Music, TIDAL, Jamendo and the Internet Archive offer no recommendations Sonara may use; `GET /discover/external/sources` says so for each.

**Pipeline:**
1. Your taste is read from local data only:
   - artists you play most, hearted artists, artists you discovered in the last 30 days, artists whose songs in your library sound like your favorites (tempo, energy, danceability and key from local analysis), and artists of recordings you liked in Discover;
   - preferred genres and moods, songs you like, the decade you play most;
   - repeated skips (an artist skipped at least three times in 30 days, more often than played, ranks lower);
   - your interests (artists, genres, languages, periods), followed artists and feedback.
   Each seed keeps the signal it came from, and reasons name only that signal ("an artist you said you like", "an artist you hearted", "an artist you discovered recently"…).
2. Each source is asked a bounded number of questions.
3. Results are normalized into **external recordings**, merged across providers by ISRC, else by title and artist.
4. Each recording is matched against the library. Owned music is left out when you ask for new music only (the default).
5. Anything you dismissed, hid or excluded through version preferences is dropped.
6. What remains is ranked: "more" and "less" (on a recording or an artist) move the recording and its artist, skips count against an artist, and a release year inside a preferred period counts for it (its reason says so).

Every item lists its real reasons and the providers it came from. No models are trained on third-party data. Moods feed Discover only through Last.fm mood tags; otherwise they shape library mixes only.

### Endpoints

**Discover:**
- `GET /discover/external` → `{ generated_at, enabled, sources: [{ id, name }], sections: [Section] }`.
  - A Section is `{ id, section, seed, title, subtitle, items: [Candidate] }`.
  - Section types:
    - `new_for_you`
    - `artists_like`
    - `because` (per seed artist)
    - `new_releases` (followed artists, last 30 days)
    - `this_week`
    - `hidden_gems` (artists with fewer than 50,000 fans)
    - `trending_genres` (per genre)
    - `explore_genre` (a genre you rarely play, a different one each day)
    - `unheard_albums` (albums and EPs by artists you like that aren't in the library; Deezer)
    - `similar_songs` (tracks similar to songs you like or liked in Discover; Last.fm)
    - `favorite_era` (per decade: the one you play most, or one you chose as a period; Last.fm decade tags)
    - `languages` (per language you chose; Last.fm language tags)
    - `discovery_mix`
    - `alternative_versions`
  - A section whose source isn't enabled is simply absent; `GET /discover/external/sources` (`signals`) tells which ones the server can make, and Discover says which need Last.fm.
  - A Candidate is `{ id, section, seed, score, confidence, reasons: [{ code, text }], providers, status, recording, related_track_id, local_track, wishlisted }`. `status` is `new`, `wishlisted`, `dismissed` or `owned`.
  - A Recording is `{ id, title, artists, album, duration_ms, release_year, explicit, artwork_url, preview_url, genres, links: [{ provider, name, url }], local_track_id, can_find_video }`. Previews are the services' own 30-second previews. `can_find_video` is true for remote recordings MusicBrainz can be asked about (an ISRC or a MusicBrainz id) while MusicBrainz is enabled.
  - `wishlisted` is true while the recording is on your wishlist and not dismissed.
- `GET /discover/external/sources` → `{ items: [{ id, name, discovery, enabled, offers, reason }], signals: { languages, eras, similar_songs, moods, periods } }`. Every music service: whether it can suggest music, what it offers, or why it can't (or why it is off). `signals` says what the enabled sources can do with your interests.
- `GET /discover/external/recordings/{id}/videos` → `{ items: [{ source: "youtube", video_id, url, embed_url }], reason }`. The YouTube videos MusicBrainz editors link to the recording (by its MusicBrainz id, else its ISRC), played in YouTube's embedded player; `reason` says why there are none.
- `POST /discover/external/refresh` → `{ queued }`. Rebuilds your suggestions in the background, at most once every ten minutes. They are also refreshed every `refresh_hours` for people who listened in the last three weeks.

**Feedback** (kept in Sonara, never sent to services):
- `POST /discover/external/feedback { subject: recording | artist | genre, key, action, label? }`. Actions: `like`, `dislike`, `heard`, `own`, `not_interested`, `hide`, `more`, `less`.
  - On a recording: `dislike`, `heard`, `own` and `not_interested` dismiss it; `like` and `more` rank it and its artist higher and make the artist a seed ("an artist you liked in Discover") and the song a seed for similar tracks; `less` ranks it and its artist lower.
  - On an artist: `hide` and `dislike` hide all of them; `more`/`like` and `less` rank them.
  - On a genre: `hide`, `dislike` and `less` drop it from every section, using the genres or tags known for each recording (and the genre a section is about); current suggestions in it are dismissed right away.
- `GET /discover/external/feedback` lists what you said; `DELETE /discover/external/feedback/{id}` undoes it.

**Preferences:**
- `GET /me/discovery-preferences` and `PUT /me/discovery-preferences` take `{ enabled, interests: { genres, artists, languages, periods }, providers, exclude_owned, auto_acquire, original_mode, original_overrides, reverse_enabled, reverse_types, reverse_max_per_composition, auto_per_day, min_confidence, auto_per_week, reverse_acquire, original_defaults, limits }`.
  - Phase 33: `auto_per_week` (0–350, default 20) and `auto_per_day` limit automatic acquisitions of originals and other versions; `reverse_acquire` acquires the best versions reverse discovery finds. `limits` (read-only) holds the administrator's `min_confidence_floor`, `max_auto_per_day` and `max_auto_per_week`.
  - Until you change `original_mode` or `original_overrides`, `GET` returns the administrator's defaults with `original_defaults: true`, and saving other preferences keeps following them. Changing a mode makes them yours; sending them unchanged with `original_defaults: true` goes back to the defaults.
  - `languages` are names or codes ("Japanese", "jpn", "fr"); they need Last.fm (language tags). `periods` are "1980s", "80s", "1994" or "1985-1995": they rank by release year where a service gives one, and whole decades get a `favorite_era` section with Last.fm.
  - `providers` should name discovery-capable sources (see `GET /discover/external/sources`); empty means all of them.

**Wishlist:**
- `GET /me/wishlist?status` lists entries. `POST /me/wishlist { recording_id | (title, artists, album?), note? }` adds one; there are no duplicates: adding something already on the list returns the existing entry (restored to `interested` if it was dismissed), so acquire or find-source can follow either way.
- `PATCH /me/wishlist/{id} { note?, status: interested | dismissed }` and `DELETE /me/wishlist/{id}`.
- `POST /me/wishlist/{id}/find-source` starts a search in the background (task `wishlist.find_source`) and answers with the entry in `searching`; poll the list for the result.
  - It searches YouTube (through the acquisition provider), and Jamendo (with a client ID), SoundCloud (with app credentials) and the Internet Archive once an administrator authorized something there. Hits are scored like imports; close ones (50+) are kept, best first, in `source_candidates`.
  - A candidate is `authorized` only when acquiring it would be allowed: a grant covers it (the provider, its channel or creator, or the item) and the service allows the download (Jamendo download allowed, an archive item with an open license, a SoundCloud track made downloadable).
  - The entry becomes `source_available` (with `source_url`) only for an authorized candidate scoring 80 or more; otherwise `unavailable`, and `message` says whether unauthorized hits were found.
- `POST /me/wishlist/{id}/acquire { url? }` (`acquisition.request`) goes through the acquisition engine: authorized sources, approvals and duplicate checks apply (and, for automatic requests, the storage quota). Pass `url` to request one of the authorized alternatives.
- An entry is `{ id, title, artists, album, duration_ms, status, origin (discovery | original | manual | rule | reverse), source_url, message, note, download_job_id, recording, track, related_track_id, created_at, resolved_at, source_candidates: [{ url, provider, provider_name, title, artist, channel, duration_s, score, authorized, note, claims }], searched_at, automatic }`. `claims` (Phase 36) is what the source says about the file it would deliver (`codec`, `bitrate_kbps`, `lossless`, `format`, `source`, `provider` …; labelled claimed until a download is measured; `{}` on older entries).
- States: `interested`, `searching`, `source_available`, `awaiting_approval`, `queued`, `processing`, `added`, `unavailable`, `dismissed`.
- Entries resolve on their own when matching music reaches the library, however it arrives: right away when a download or the inbox imports a track, after a scan that added tracks (it queues `wishlist.reconcile`), every ten minutes, and while the list is open.

**External-reference playlist entries:**
- `POST /playlists/{id}/external-entries { recording_id, before_entry_id?, after_entry_id? }` → 201 `{ entry_id, in_library, playlist_id }` (`library.stream` and the right to add to the playlist). Adds a recording found outside the library; 409 when it is already in the playlist. When the library has it already, the slot links the track.
- `GET /playlists/{id}/entries` shows such a slot with `track: null` and `external: { recording_id, title, artists, album, artwork_url, preview_url, links }` until a matching track is imported; then `track` is filled (on import, after scans and every ten minutes).
- Your Library shows a `wishlist` entry while entries are open.

**Following:** `GET /me/following`, `POST /me/following { name | artist_id, provider?, external_id? }` and `DELETE /me/following/{id}`. Followed artists feed "New releases". Since Phase 37 these are follows only: an artist you only monitor isn't listed, following one you monitor keeps the monitoring, and unfollowing never stops monitoring (stop it on the artist or in Watch). Following counts toward `watch.max_followed_artists_per_user` (409 `details.limit`); a name matches an artist you follow only while no MusicBrainz id tells two artists of that name apart.

### Original recordings and other versions

These endpoints cover §48.9–48.14. Phase 33 keeps what Sonara knows about each missing original in a stored record (`missing_original_records`, see DATABASE.md).

**Who and what the original is**, best first: the recording MusicBrainz says this one is a remix or edit of (looked up once for tracks with a MusicBrainz recording id); the cover an edit was made from when the credits name a cover artist (a nightcore of a cover looks for the cover: its direct source); the composition's original artist or the recording's `original_artist` credit; the recording's own artist for versions an artist usually makes of their own songs (not covers or translations); otherwise only the title (`identity: none`: the original isn't established). When someone confirms or chooses the original of a title-only version, `identity` becomes `person` (established) and `artist` the chosen recording's artist.

**Validation:** a candidate must be the same song (base title, also when the title names the artist: "Artist - Song"), by that artist, without version markers of its own (a cover is accepted only as a direct source), and its length must fit the kind of version: nightcore and sped up 1.05–1.6 times shorter than the original, slowed and daycore 0.6–0.95, 8D audio ±5%, an extended mix longer, anything else 0.4–2.5. A candidate with the version's own ISRC is the version itself and is dropped. Confidence starts at 0.9 (MusicBrainz), 0.85 (credit or cover artist), 0.75 (same artist) or 0.45 (title only, capped at 0.5); a fitting length adds 0.05, an ISRC MusicBrainz lists for the parent makes it at least 0.97, each further service +0.04, a release after the version −0.1, before it +0.02. The reasons and evidence are kept (`reasons` on each candidate, `evidence` on the record).

- `GET /tracks/{id}/original` → `{ status: in_library | missing | not_a_version, title, artist, original_track, mode, candidates, wishlist, record_status, identity, established, confirmed, earliest, best_known, direct_source, last_searched_at }`.
  - A version derived from a recording in the library (`derived_from`) counts as `in_library` (its parent recording is there).
  - `candidates` leave out the ones rejected for everyone and the ones you dismissed.
  - `earliest`, `best_known` and `direct_source` are `{ recording_id, title, artists, release_year, provider, external_id, why }` or null, set only when established: the earliest release year found by the original artist; the candidate found on the most services when it leads; the recording the version was made from (MusicBrainz, a credited cover, or a speed edit whose length fits).
  - `mode` is your effective mode for this version type (your own, or the administrator's default until you choose).
- `POST /tracks/{id}/original/search` (demo guests: refused, `shared_changes`) searches the enabled services. When the original turns out to be in the library, the version is linked to it (`method: library_original`, origin `discovery`; confirmed from the versions settings' `auto_confirm`, otherwise waiting for review) when its identity is established, or queued for relationship detection otherwise.
- `POST /tracks/{id}/original/action { action, candidate_id? }`:
  - `wishlist`, `acquire` (`acquisition.request`), `dismiss` (the candidate is hidden for you and never acted on automatically for you), `always` (`acquisition.request`; an `auto` override for this version type, starting from the administrator's defaults if you never chose your own).
  - With `metadata.edit` (people who review versions): `confirm` (the candidate given, else the best one, is the original: it becomes the record's candidate, listed first, counts as certain, lifts rejections of it, and the link made when it arrives is confirmed in your name; when it is in the library already, the version is linked to it now), `reject` (the candidate given, else the best one, is not the original, for everyone: the next candidate takes its place, else the record becomes `rejected`), `ignore` / `unignore` (stop or resume looking, for everyone).
- `POST /tracks/{id}/original/lookup { q (1-200), limit? (1-25, default 10, per service) }` (`metadata.edit`; demo guests: refused, `shared_changes`) → `{ items: [Recording] }`: the enabled services' results for your own words, to choose the original by hand. Every result is offered (the validation above doesn't filter them) except the version itself (its ISRC); nothing becomes a candidate until it's chosen. At most 30 results.
- `POST /tracks/{id}/original/choose { track_id | recording_id | url }` (`metadata.edit`, exactly one; `409` when the track isn't an alternative version) → the same as `GET …/original`:
  - `track_id`: a track in the library is the original (or, for edits and derivatives, the recording the version was made from). Linked at once with hand-made, confirmed links (origin `user`): `recording_of` the song the chosen track performs, which gets it as its original recording when it has none (a placeholder song detection made for the version is merged into it), and `derived_from` the chosen track for edits and derivatives. `422` for the version itself or a recording made from it.
  - `recording_id` (from a lookup, or any candidate) or `url` (a link to a track on an enabled service that can look tracks up; `422` otherwise, `404`/`424` when the service can't find it): kept as a candidate for everyone (confidence 1, "Chosen by a person.") and confirmed in your name, as with `confirm`.
  - Once a person confirmed or chose a candidate, searches (yours and the hourly pass) no longer replace it: they only check whether it reached the library, and link the version to it when it has. `reject` it to let searches look again.
- **When the original arrives** (a wishlist entry of origin `original` or `rule` reaches `added`, by its download or by an import that matches it), the version is linked to it: `recording_of` the original's composition and, for edits and derivatives, `derived_from` the original (cycles refused), `method: acquired_original`, origin `discovery`. Confirmed when someone confirmed the candidate or from `auto_confirm`; otherwise it waits in the review queue. A version found by reverse discovery that arrives (origin `reverse`) is linked to its original the same way (`acquired_version`). Detection may confirm these links but never rewrites or drops them. `track.original_discovered` fires with `resolved: true`.
- The hourly `discovery.originals` pass brings the records up to date (new versions get one, arrived originals resolve theirs, recordings that stopped being versions lose theirs), searches `originals_per_run` versions (never searched first, then searched longest ago; not again within a week; never ignored ones or recordings Sonara acquired by itself), then applies each person's mode to versions they play, like or keep in playlists.
- Modes, set globally and overridden per version type; until you choose your own, the administrator's `default_original_mode` and `default_original_overrides` apply:
  - `disabled`;
  - `suggest` (default; shown on the track page);
  - `ask` (one notification);
  - `wishlist`;
  - `auto` (wishlist plus acquisition when confidence is at least your `min_confidence`, never below the administrator's `min_confidence_floor`, within your daily and weekly limits, with `acquisition.request`).
  - `ask`, `wishlist` and `auto` act only on established originals (not title-only guesses, unless someone confirmed the candidate) reaching the administrator's floor, and never on versions or candidates of a type you excluded in your version preferences.
- **Limits:** automatic acquisitions of originals and other versions (automatic originals, the originals rule, reverse discovery) count when their download was requested, toward `auto_per_day` and `auto_per_week`, each capped by the administrator's `max_auto_per_day` / `max_auto_per_week`.
- Originals never replace versions in playlists.
- Recordings Sonara acquired by itself (any automatic request, or a reverse-discovery version) never start an original search or seed reverse discovery, so there are no chains.
- The smart playlist field `original_missing` collects versions whose original isn't in the library.

**Reverse discovery** (`reverse_enabled`, `reverse_types`) finds versions of the originals you play most, up to `reverse_max_per_composition` each, in words for every version type ("music box", "slowed reverb", "8 bit", a module type's name…). A result counts only when it is the same song, says it is that kind of version in a title decoration, names the original artist (credited, or in its title: "Song (Artist cover)", "Nightcore - Song [Artist]") and, for speed edits, has a length that fits. Types you excluded in your version preferences are never searched or offered. Results are ranked by the match, how much you play the original, whether you play the version's artist or genres, and your Discover feedback (dismissed recordings and hidden artists are left out). With `reverse_acquire` (and `acquisition.request`) the best new ones are acquired, at most three per refresh, within your limits, your minimum confidence and the storage quota, as wishlist entries of origin `reverse`. `track.alternative_version_discovered` fires for each version found for the first time.
- `GET /tracks/{id}/versions/external` lists the versions found for you (not dismissed).
- `POST /tracks/{id}/versions/search { version_types?, limit? (1-50, default 20) }` (demo guests: refused, `shared_changes`) searches now, for one track, in the types given, else your reverse discovery types, else common ones (cover, nightcore, remix, acoustic, live, instrumental, sped up, slowed); at most 8 types. For a version it looks for versions of its original. Replaces your earlier list for that track. Returns the candidates, best first; empty when the original artist isn't known (nothing could be checked).

### Missing originals (`library.view`)

- `GET /library/missing-originals?status=&version_type=&q=&limit=&offset=` → `{ items, total, counts, limit, offset }`.
  - `status`: `open` (default: not `resolved` or `ignored`), `all`, or one of `missing`, `candidate`, `wishlisted`, `acquiring`, `resolved`, `ignored`, `rejected`. `version_type` filters by a version type the recording has; `q` matches the version's title and the original's title or artist. `limit` 1–200 (50), most actionable first (candidates, then by confidence).
  - `counts` has the number of records in each status.
  - An item is `{ track, version_types, relationship (derived_from | recording_of), status, original_title, original_artist, identity, established, candidate, confidence, confirmed, availability (available | unavailable | unknown, null without a candidate), wishlist, earliest, best_known, direct_source, evidence, last_searched_at, updated_at }`. `candidate` is the best one you haven't dismissed (a Candidate, as in Discover). `availability` says whether a wishlist search found an authorized source for it. `wishlist` is your entry for this original.
  - The first page (`offset` 0) brings the records up to date first (a few statements).
- `POST /library/missing-originals/actions { track_ids (1-100), action }` → `{ items: [{ track_id, ok, status, message }] }`. Each one succeeds or fails on its own.
  - `wishlist`, `find_source` (adds it to your wishlist and looks for an authorized source in the background; demo guests: refused, `acquisition`) and `dismiss` need `library.stream`; `acquire` and `always` need `acquisition.request`; `confirm`, `reject`, `ignore` and `unignore` need `metadata.edit`; `search` (at most 20 at a time; demo guests: refused) searches the services again. A missing permission is 403 for the whole request.

### Automatic acquisition rules (`acquisition.manage`)

- `GET /discover/acquisition-rules`.
- `POST /discover/acquisition-rules { name, kind: recommendations | followed_releases | genres | originals | creator_catalogs, config: { limit_per_week, genres?, min_score?, catalogs? }, enabled }`.
  - `creator_catalogs` takes `catalogs`: 1-20 links to a Jamendo artist, an Internet Archive item or a SoundCloud user, each authorized under Settings → Acquisition (422 otherwise). It acquires their tracks, newest first, for the administrator who made the rule (they appear on that person's wishlist as `automatic`). A track already in the library (or a likely match), already requested or already on the wishlist is skipped; a catalog whose grant was revoked is skipped (`not_authorized` in the result).
- `PATCH /discover/acquisition-rules/{id}`, `DELETE /discover/acquisition-rules/{id}`, and `POST /discover/acquisition-rules/{id}/run`.

Rules run daily. They apply only to people who turned on `auto_acquire` and may request downloads (creator catalogs: the rule's administrator), and only within the weekly limit. Phase 33: an `originals` rule follows each person's original preferences: it acquires only where their mode for the version type is `auto`, for established originals reaching their `min_confidence` (never below the administrator's floor), never a candidate rejected for everyone or dismissed by them, never versions or candidates of an excluded type, and within their daily and weekly limits for automatic acquisitions (`not_allowed` in the result counts the ones their preferences kept out). Every request goes through authorized sources, approvals, the storage quota and duplicate checks. Nothing a person already owns, wishlisted or dismissed is requested again.

**Storage quota for automatic acquisitions:** `auto_acquire_quota_gb` caps what automatic requests (rules and automatic originals, marked `automatic` on the wishlist) put in the library, counted from their imported audio files. A rule stops when it is full (`quota_full: 1` in the result), automatic requests are refused, and the acquisition engine fails a rule-made download that would go over it (checked before downloading and again with the real file size). 0 turns automatic acquisition off.

**Settings group `discovery`** (`acquisition.manage`): `{ "enabled": true, "refresh_hours": 24, "hidden_gem_fans": 50000, "new_release_days": 30, "originals_enabled": true, "originals_per_run": 100, "auto_acquire_quota_gb": 25, "default_original_mode": "suggest", "default_original_overrides": {}, "min_confidence_floor": 0.7, "max_auto_per_day": 10, "max_auto_per_week": 40 }`. `originals_per_run` (1–1000) is how many versions the hourly pass searches. Phase 33: `default_original_mode` and `default_original_overrides` (version type slugs → mode, at most 40) apply to people who never chose their own; automatic actions on originals and other versions need at least `min_confidence_floor` (0.5–1); `max_auto_per_day` (0–200) and `max_auto_per_week` (0–1000) cap each person's automatic acquisitions of originals and other versions.

---

## Sonara Flow ✅ (`flow.use`; system workflows and anyone's workflows: `flow.manage`)

Visual automation (Phase 29): workflows are graphs of triggers, logic, transforms and actions that run in the background on the `flow` worker queue. Prefix `/flow`. Writes and runs are refused to demo guests (`demo_restricted`, feature `automations`). Errors use the usual envelope; Flow-specific codes:

| Code | Status | When |
|------|--------|------|
| `flow_disabled` | 409 | Flow is turned off (`settings.flow.enabled`); `details.reason` is `flow_disabled`. |
| `flow_suspended` | 409 | The emergency stop is on (`settings.flow.suspended`); `details.reason` is `flow_suspended`. |
| `workflow_suspended` | 409 | This workflow is suspended; resume it first. |
| `validation_error` | 422 | Publishing or testing an invalid graph: `details` is `{ errors, warnings }` (each `{ node_id, field, message, position }`). |
| `payload_too_large` | 413 | A graph over 1 MB, a webhook body or test payload over 64 KB, a workflow file over 2 MB. |

### Who may do what

- **Personal and shared workflows** act as their owner. The owner (with `flow.use`) does everything. People and roles they're shared with get `view`, `run` or `edit` (and need `flow.use`). `flow.manage` sees, edits, suspends and cancels anyone's workflows and runs.
- **System workflows** act as the system; only `flow.manage` sees, creates, edits or enables them.
- Sharing, deleting, turning on and off, suspending and regenerating webhook addresses: the owner or `flow.manage`. Editing drafts, publishing, testing and options: `edit` access too.
- **Every node declares the permission it needs** (`permission` in the catalogue). The acting user must hold it when the node runs, or the step fails with `permission_missing`. A manual, API or test run started by someone other than the owner also needs every permission the graph's nodes need (`403`, `details.missing`).
- An owner who loses `flow.use` (or is deactivated) stops receiving events, and their workflows' steps fail with `permission_missing`.

### Catalogue

`GET /flow/nodes` → `{ nodes: [NodeType], fields: [Field], operators: { type: [op] }, filters: [name] }`.

- **NodeType** = `{ type, category, group, label, description, icon, inputs, outputs: [{ id, label, optional? }], fields: [{ key, label, type, required, expressions, help, default, options, min, max, placeholder, secret, show_if }], produces: [{ path, type, label }], permission, scopes, destructive, idempotent, emits, available, unavailable_reason, module, dry_run }`. Every node type is listed; those you can't use have `available: false` and a reason.
- **Node field types**: `text`, `textarea`, `number`, `boolean`, `select`, `multiselect` (`options`), `duration` (seconds), `cron`, `datetime`, `template`, `condition` (a condition tree), `variable_name`, `key_value`, `list` (of values or templates); pickers whose value is an id: `track`, `album`, `artist`, `playlist`, `playlist_folder`, `user`, `role`, `library_root`, `device`, `genre`, `mood`, `version_type`, `event`, `workflow`, `notification_webhook` (a stored webhook, never its address), `subscription` (one of the person's subscriptions, `GET /subscriptions`), `storage_location` (a storage location, `GET /storage/locations`), `collection` (a collection the person can see, `GET /collections`) and `collection_profile` (a collection profile they can use, `GET /collection-profiles`) (Phase 35); and `users`, a list of people (ids, or templates that give one; at most 100), such as an Approval's `users`. People pickers search `GET /flow/people`.
- **Ports**: triggers have no input; other nodes have `in`. Actions also have an optional `error` output. `logic.switch` lists only `default` in the catalogue: its `case:<key>` outputs come from its `cases`, a list of `{ key, label?, value }` (chosen when `value` matches the node's `value` field by its `operator`) or `{ key, label?, condition }` (chosen when the condition holds); a list of keys or a `{ key: value }` mapping are accepted too. The first matching case wins. Per-node retry lives in `config.retry = { attempts, backoff_s }` on any node.
- **Field** (conditions) = `{ id, label, group, type, operators, entity, subject, options? }`; types `text`, `number`, `boolean`, `date`, `duration` (seconds), `bytes`, `list`, `enum`. Text comparisons ignore case. `entity` is the kind of item the field's values name, for a picker (`playlist`, `library_root`, `version_type`; `null` for plain values); `subject` is what the field reads (`track`, `library`, `user`; `null` for system values); `options` are the known values of enums and of some lists. The fields are listed under Condition fields below.
- Node types shipped by the core: triggers `trigger.<event>` (one per hook event, with an optional `filter` condition evaluated before anything is recorded), `trigger.schedule`, `trigger.manual`, `trigger.webhook`; logic `logic.if`, `logic.switch`, `logic.filter`, `logic.foreach`, `logic.parallel`, `logic.merge`, `logic.wait`, `logic.wait_until`, `logic.approval`, `logic.stop`, `logic.subflow`, `logic.storage.free_space`; `variable.set`; transforms `transform.template`, `transform.pick`, `transform.list`, `transform.math`, `transform.date`; actions `action.notify.in_app`, `action.flow.run_workflow`, and the built-in actions listed under **Actions** below. Modules add `trigger.module.<module id>.<trigger id>` and `module.<module id>.<action id>` (see Module-provided nodes).

### Actions

Built-in actions call the same service functions as Sonara's own API routes, with the same checks, so a workflow can never do more than its owner could do by hand. The rules every action follows:

- **Permission and scopes.** Each action declares the permission the acting user needs (checked when the step runs: `permission_missing`) and the workflow scopes it may be used in (checked on publish). Server-wide operations (scans, file moves, the Inbox quarantine, pausing the download queue, backups) are **system-only**.
- **Who it acts for.** Personal and shared workflows act for their owner. Actions that need a person (playlists, playback, wishlist, preferences, discovery feedback) take an `as_user` field in **system** workflows only: required there, refused elsewhere. That person must be an active account (not a demo guest), hold the permission too, and their content restrictions apply.
- **Entities as the owner sees them.** Track, album, playlist and other ids come from pickers or `{{trigger.*}}` (track fields default to `{{trigger.track.id}}`) and are loaded as the acting person sees them: something hidden from them is `not_found`.
- **Dry runs.** Test runs never change anything: `simulated` actions return `{ simulated: true, would: "…" }` with a plain sentence of what they would do; `safe` (read-only) actions really run.
- **Destructive actions** (`destructive: true`) need `confirm_permanent: true` before they touch a file (`confirmation_required` otherwise; imported workflows get it switched off). No action deletes audio.
- **Lists** (discovery results, several tracks) come out as `items` plus `count`, ready for `logic.foreach`; fields marked "one or a list" accept a list from an earlier step (`{{nodes.<id>.items}}`); entity pickers take a literal list only through an expression.
- **Errors** are `{ code, message }`: `not_found`, `config_invalid`, `permission_missing`, `conflict`, `forbidden`, `path_not_allowed`, `unavailable` (retried by the node's retry policy), `disabled`, `demo_restricted`, `confirmation_required`, plus action-specific codes below. An action's optional `error` output receives them.
- **Not provided:** sending email (Sonara has no email sending; a module can add it). "Execute approved module action" comes with module nodes; "Run another workflow" is `action.flow.run_workflow`.

#### Library

Metadata is written through the metadata editor, so each change is a change set in the history (undoable there) and **locks the fields it changes**, as edits in the editor do. **Locked fields are left alone**: the step skips them and reports them (`skipped_locked`, or `skipped: "locked"`), unless its `change_locked` option is on (the owner could change them in the editor too). Recognition and enrichment keep their own rules (they never overwrite locked fields).

| Type | Label | Permission | Scopes | Destructive | Dry run | Fields → outputs |
|---|---|---|---|---|---|---|
| `action.library.scan` | Scan library | `library.scan` | system | no | simulated | `root_id` (empty: every library folder), `kind` (`incremental` \| `full`) → `scan_id`, `created` (false: a scan of that root was already running and is returned), `state`. The scan runs in the background (`trigger: "automation"`). |
| `action.library.scan_folder` | Scan a folder | `library.scan` | system | no | simulated | `root_id`, `sub_path` (relative, `/`-separated, must exist inside the root: `path_not_allowed`), `kind` → as above plus `sub_path`. Only files under the folder are read or marked missing. |
| `action.library.identify` | Identify recording | `metadata.edit` | all | no | simulated | `track_id`, `when` (`now` \| `queue`) → `status` (`applied` \| `matched` \| `review` \| `no_match` \| `queued`), `best_score`, `candidates`, `recording_id`. Recognition's own rules: clear matches are applied when automatic applying is on, the rest wait in the recognition review. Fails with `disabled`, `recognition_failed` or `unavailable`. |
| `action.library.fingerprint` | Generate fingerprint | `metadata.edit` | all | no | simulated | `track_id` → `status`, `duration_s`. Unavailable without fpcalc; `fingerprint_failed`. |
| `action.library.analyze` | Analyze audio | `metadata.edit` | all | no | simulated | `track_id` → `bpm`, `key`, `mode`, `camelot`, `energy`, `danceability`, `loudness_lufs`, `duration_ms` (the track's Analyze button). Unavailable without FFmpeg; `analysis_failed`. |
| `action.library.enrich` | Refresh metadata | `metadata.edit` | all | no | simulated | `track_id`, `when` → `status` (`matched` \| `review` \| `no_match` \| `error` \| `queued`), `score`, `recording_id`, `lastfm`. MusicBrainz (and Last.fm tags when configured), like the track's Refresh button. |
| `action.library.assign_genre` | Assign genre | `metadata.edit` | all | no | simulated | `track_id`, `genre_id` (one or a list), `mode` (`add` \| `replace` \| `remove`), `change_locked` → `changed`, `genres`, `skipped` (`locked` \| `unchanged`). |
| `action.library.assign_mood` | Assign mood | `metadata.edit` | all | no | simulated | `track_id`, `mood_id` (moods or activities, one kind per step), `mode`, `change_locked` → `changed`, `moods`, `skipped`. |
| `action.library.add_tag` | Add tag | `metadata.edit` | all | no | simulated | `track_id` (one or a list), `tag` (a name, matched like the tag list), `create` (default on) → `tag {id, name}`, `tracks`. |
| `action.library.remove_tag` | Remove tag | `metadata.edit` | all | no | simulated | `track_id` (one or a list), `tag` → `tag`, `tracks` (the tag itself stays). |
| `action.library.update_metadata` | Update metadata | `metadata.edit` | all | no | simulated | `track_id`, `changes` (field → value; fields `title`, `artists`, `featured_artists`, `album`, `album_artist`, `track_number`, `disc_number`, `year`, `explicit`, `isrc`, `composer`, `languages`; lists may be comma-separated text; other fields are refused on publish), `change_locked` → `changed`, `skipped_locked`. |
| `action.library.lock_metadata` | Lock metadata | `metadata.edit` | all | no | simulated | `track_id`, `fields` (multiselect of the editor's track fields) → `locked`, `already`. |
| `action.library.organize` | Organize file | `library.manage` | system | **yes** | simulated (names the new place) | `track_id`, `confirm_permanent` → `moved` (false: already in place), `from`, `to`, `library`. Moves the file to the place its library's organization template gives it. |
| `action.library.move` | Move recording to another library | `library.manage` | system | **yes** | simulated | `track_id`, `root_id` (destination), `confirm_permanent` → as above. |
| `action.library.flag_review` | Flag recording for review | `metadata.edit` | all | no | simulated | `track_id` → `queued`. Puts the track in the metadata review queue (Metadata → Review → MusicBrainz matches) for a person to search, choose a match or reject; nothing about the track changes. |
| `action.library.quarantine` | Move eligible file to quarantine | `library.manage` | system | **yes** | simulated | `item_id` (an Inbox item), `confirm_permanent` → `quarantined`, `path`, `reason`. Eligible: files the Inbox left in place, unsupported files (`unsupported: leave`) and skipped duplicates (`duplicates: skip`), still unchanged in the inbox. They are placed like any quarantined file and can be retried, restored or deleted from the quarantine. |

Organizing and moving work only between **managed, writable** libraries (`conflict` for read-only or unmanaged ones: Sonara never writes to read-only roots). The destination comes from the library's organization template (or the server default), with " (2)" added when the name is taken. The file moves like the Inbox moves files: a rename on the same filesystem, otherwise a copy that is verified before the original is removed. A `.lrc` lyrics file next to it moves too. The track keeps its id, so playlists, history and statistics stay attached. Nothing is deleted. The audit log records `library.scan`, `library.file_moved` and `inbox.quarantine` with the workflow and execution.

#### Discovery

Lists come out as `items` (plain objects) plus `count`, ready for `logic.foreach`. Library tracks carry `track_id`; recordings found on music services carry `recording_id` (an external recording), which "Add recording to wishlist" and "Queue authorized acquisition" (mode `search`) accept. `as_user` (system workflows only) names the person whose taste, wishlist or suggestions are used.

| Type | Label | Permission | Scopes | Destructive | Dry run | Fields → outputs |
|---|---|---|---|---|---|---|
| `action.discover.find_original` | Find original recording | `library.stream` | all | no | simulated (lists earlier candidates) | `track_id` (default `{{trigger.track.id}}`), `search` (default on) → `status` (`in_library` \| `missing` \| `not_a_version`), `original_track_id`, `title`, `artist`, `items` [{recording_id, candidate_id, title, artists, album, confidence, providers, local_track_id}], `count`. The search is Sonara's original-recording search (candidates are kept library-wide, as the track page's Search does). |
| `action.discover.find_versions` | Find covers, nightcore versions and remixes | `library.view` | all | no | simulated (lists without searching) | `track_id`, `version_types` (multiselect of version slugs; default cover, nightcore, remix; empty = all), `source` (`library` \| `services` \| `both`), `search` (Phase 33, default off), `limit` (1–50, with `search`), `as_user` → `items` (library: {track_id, version_types, relation, status}; suggestions: {recording_id, version_types}), `library_count`, `suggested_count`, `searched`. Library: recording relationships and version types (versions service). Services: the reverse-discovery suggestions Sonara found for that track for the person (the track page's list). With `search` on, the enabled music services are searched for this track's versions first (reverse discovery's per-track search, `external_discovery.originals.find_versions`; nothing is downloaded; `unavailable` when the server has no such search). |
| `action.discover.find_videos` | Find music videos | `metadata.edit` | all | no | simulated (lists current links) | `track_id` → `items` [{video_id, title, kind, official, source, channel, url (watch link), status, confidence, local_copy}], `found`, `confirmed_video_id`. Runs Sonara's own matching (MusicBrainz links, YouTube search, video modules): a clear official video is linked, everything else waits in Videos → Review. |
| `action.discover.related_artists` | Find related artists | `library.view` | all | no | simulated (library part runs) | `artist_id` or `track_id` (its first artist), `source`, `limit` (1–50), `as_user` → `items` [{artist_id?, name, score?, reasons?, provider?, url?, source}], `artist`. Library: the related-artists recommender; services: similar artists from the enabled discovery sources. |
| `action.discover.similar_tracks` | Find similar tracks | `library.stream` | all (system needs `as_user`) | no | simulated (library part runs) | `track_id`, `source`, `limit`, `as_user` → `items` (library: the track-radio picks for the person; services: similar songs as external recordings). |
| `action.discover.missing_album_tracks` | Find missing album tracks | `library.view` | all (a service in system workflows needs `as_user`) | no | simulated (library part runs) | `album_id` (default `{{trigger.track.album_id}}`), `service` (`none` \| `deezer` \| `apple_music` \| `tidal` \| `jamendo` \| `soundcloud`; saved workflows with the old value `apple` keep working) → `missing_numbers`, `missing_positions` [{disc_number, position, title}] and `source`: when Sonara Collections knows the album's edition (`source: collections`), the positions of its tracklist that no owned recording satisfies (`missing_numbers`: those on disc 1); otherwise (`source: tags`) the numbers below the album's tagged track count that no available library track has (single-disc albums). `items` (the service tracklist's songs that match no library track, as external recordings), `album`, `service_album_url`. Uses the provider album search and link preview (matching) services. |
| `action.discover.add_to_wishlist` | Add recording to wishlist | `library.stream` | all (system needs `as_user`) | no | simulated | `recording_id`, or `title` + `artist`; `album`, `note` → `item_id`, `status`, `created`, `title`. Never adds the same recording twice. |

#### Acquisition

| Type | Label | Permission | Scopes | Destructive | Dry run | Fields → outputs |
|---|---|---|---|---|---|---|
| `action.acquisition.queue` | Queue authorized acquisition | `acquisition.request` | all | no | simulated | `mode`: `url` (`url`, `media` audio \| video, `playlist_id`), `search` (`recording_id`, or `title` + `artist`: the best authorized source), `wishlist` (`wishlist_item_id`: searched again among authorized sources, then followed; counts toward the automatic-discovery storage quota); `priority` (−10…10), `as_user` → `job_id`, `state`, `title`, `url`, `priority`, `created`, `wishlist_item_id`. Daily quota: yes. |
| `action.acquisition.request_approval` | Request acquisition approval | `acquisition.request` | all | no | simulated | As above (modes `url` and `search`); the download always waits for approval (`awaiting_approval`, approvers notified). Daily quota: yes. |
| `action.acquisition.retry` | Retry failed acquisition | `acquisition.request` | all | no | simulated | `job_id` (default `{{trigger.job_id}}`) → `job_id`, `state`, `title`. Marks the job automatic. Daily quota: yes. |
| `action.acquisition.cancel` | Cancel acquisition | `acquisition.request` | all | no | simulated | `job_id` → …, `cancelled`. Nothing is deleted; it can be retried. |
| `action.acquisition.set_priority` | Change job priority | `acquisition.request` | all | no | simulated | `job_id`, `priority` (−10…10; the dispatcher starts higher first) → job. |
| `action.acquisition.pause_queue` | Pause acquisition queue | `acquisition.manage` | system | no | simulated | → `paused`, `changed`. The existing `acquisition.paused` setting (Downloads → Pause). |
| `action.acquisition.resume_queue` | Resume acquisition queue | `acquisition.manage` | system | no | simulated | → `paused`, `changed`; queued downloads are sent to the workers. |
| `action.acquisition.sync_subscription` | Synchronize external playlist | `imports.create` | all (system needs `as_user`) | no | simulated | `subscription_id` (a `subscription` picker: the person's subscription) → `run_id`, `created`, `state`, `name`. The subscription's Sync now (background); its own settings decide what it acquires. |

**Workflows never skip the authorized sources.** Every download a workflow requests or re-queues is *automatic*: `acquisition.request(..., automatic=True)` and `retry(..., automatic=True)` ignore `admins_any_source` even when the workflow's owner is an administrator, and the job keeps `download_jobs.automatic = true`, so the check at download time (channel grants) applies the list too. The approval policy follows the requester (the owner, the system workflow's `as_user`, or nobody: then approval is needed whenever `require_approval` is on). Requests count toward the workflow's `daily_acquisitions` (`quota = "acquisition"`; over it the step fails with `limit_reached:daily_acquisitions`); acquisition on/off, the pause, durations, sizes, free space and duplicate checks still apply, and wishlist requests also respect the automatic-discovery storage quota. Demo guests can't acquire. Step error codes include `not_authorized`, `no_authorized_source`, `conflict`, `not_found`, `permission_missing`, `demo_restricted`.

#### Playlists

Every playlist action works as the person the workflow acts for: the owner (personal and shared workflows) or, in system workflows, the person chosen in `as_user` (required there, refused elsewhere; that person needs the permission too and their content restrictions apply). It calls the same service functions as the playlist API, so only the owner's playlists, or playlists the owner may add to as a collaborator, can change; other people's private playlists are `not_found`, view-only ones `forbidden`. None is destructive. All write in the step's transaction (idempotent) and emit `playlist.created` / `playlist.updated` where they change entries.

| Type | Label | Permission | Dry run | Key fields → outputs |
|---|---|---|---|---|
| `action.playlist.create` | Create playlist | `playlists.create` | simulated | `name` (template), `description`, `folder_id` or `folder_name` (found case-insensitively among top-level folders, or created), `visibility`, `track_ids` (optional track or list), `reuse` (use an own playlist with that name in that folder) → `playlist_id, name, created, added` |
| `action.playlist.add_track` | Add to playlist | `playlists.create` | simulated | `playlist_id`, `track_id` (one id or a list; default `{{trigger.track.id}}`), `skip_duplicates` (default on) → `added, skipped, entry_ids` |
| `action.playlist.remove_track` | Remove from playlist | `playlists.create` | simulated | `playlist_id`, `track_id` (one or a list; every entry of those tracks) → `removed` |
| `action.playlist.refresh_smart` | Refresh smart playlist | `playlists.create` | simulated | `playlist_id` (own smart playlist) → `changed, matched, error` |
| `action.playlist.duplicate` | Duplicate playlist | `playlists.create` | simulated | `playlist_id` (any playlist the person can open), `name` (default "… (copy)") → `playlist_id, name, entries` |
| `action.playlist.export` | Export playlist | `library.view` | simulated | `playlist_id`, `format` (`m3u8` \| `json` \| `csv`), `paths` (`url` default \| `relative` \| `absolute`) → `file, filename, format, bytes, entries, content` |
| `action.playlist.create_folder` | Create playlist folder | `playlists.create` | simulated | `name`, `parent_id`, `reuse` (default on: an own folder with that name under that parent) → `folder_id, name, created` |
| `action.playlist.artwork` | Update playlist artwork | `playlists.create` | simulated | `playlist_id` (own playlist), `mode` (`track`: the track's cover, `reset`: back to the generated mosaic), `track_id` → `artwork_id` |

Export writes the same file the playlist page downloads (`playlists.export_playlist`) to `<data dir>/exports/playlists/<user id>/<name>-<playlist id prefix>.<ext>`, replacing that playlist's previous export in the same format. The step output names it (`file`, relative to the data directory) and holds the text itself (`content`) when it is at most 64 KB, so later steps (a webhook, a notification) can use it. There is no download route for it.

#### Playback

Sonara Connect on the acting person's own devices only (owner, or `as_user` in system workflows). Devices are looked up with `devices.get_own` and events go to that person's Connect channel, so another person's device is `not_found`; a device that isn't connected is `device_offline` (retryable). The device field defaults to the device playing now (the active device). Events are published after the step's transaction commits. All need `library.stream`, work in every scope (system: with `as_user`), are not destructive, not idempotent, and simulated in dry runs.

| Type | Label | How | Key fields → outputs |
|---|---|---|---|
| `action.playback.start` | Start playback | replaces the remembered queue (`PUT /playback/queue` logic) with the tracks, then sends the device a `transfer` event with `state: null` (it loads the queue from the start and plays) | `source` (`track` \| `tracks` \| `album` \| `playlist`), `track_id` / `track_ids` / `album_id` / `playlist_id`, `shuffle`, `device_id` → `device_id, device, tracks` |
| `action.playback.add_to_queue` | Add to queue | appends to the remembered queue; a connected target device gets a `transfer` with its current state, so it reloads the queue and continues where it is | `track_id` (one or a list), `device_id` → `added, queue_length, notified` |
| `action.playback.play_next` | Play next | inserts after the current track, same as above | same |
| `action.playback.pause` | Pause playback | Connect command `pause` | `device_id` → `device_id, device, action, value` |
| `action.playback.resume` | Resume playback | command `play` | `device_id` |
| `action.playback.volume` | Change volume | command `volume` (percent / 100) | `volume` (0–100), `device_id` |
| `action.playback.shuffle` | Shuffle | command `shuffle` | `enabled`, `device_id` |
| `action.playback.repeat` | Repeat mode | command `repeat` | `mode` (`off` \| `all` \| `one`), `device_id` |
| `action.playback.transfer` | Transfer playback | the steps of `POST /playback/transfer` (active device, `transfer` with the last state, `devices` snapshot) | `device_id` (required), `play` (default on) → `device_id, device` |

Commands from a workflow reach the device as `{ type: "command", from: "flow", action, value }`.

#### Notifications

| Type | Label | Permission | Scopes | Destructive | Dry run | Fields → outputs |
|---|---|---|---|---|---|---|
| `action.notify.discord` | Send Discord message | — (flow.use) | all | no | simulated | `webhook_id` (notification_webhook, a stored Discord webhook), `title`, `body` → `sent`, `status`, `webhook` |
| `action.notify.webhook` | Send webhook | — (flow.use) | all | no | simulated | `webhook_id` (a stored generic webhook), `title`, `body`, `data` (key_value, added to the message's `data`) → `sent`, `status`, `webhook` |
| `action.notify.admin_alert` | Alert administrators | — (flow.use) | all | no | simulated | `title`, `body`, `severity` (info, warning, critical: prefixes the title), `permission` (system workflows only; default `system.manage`) → `sent`, `title` |
| `action.notify.request_review` | Request manual review | `library.view` | all | no | simulated | `track_id` (optional, default `{{trigger.track.id}}`), `reason`, `reviewers` (metadata.edit, library.manage, system.manage) → `sent`, `track_id` |

- Webhooks are chosen by id, never by address. Personal and shared workflows use their owner's webhooks; system workflows only webhooks owned by someone holding `flow.manage`. The message is sent at once through the webhook service (outbound address checks, signing, Discord formatting) as a notification of category `flow` (no notification row is created; the webhook's category filter doesn't apply). The result is recorded on the webhook as for other deliveries; a failure fails the step with `webhook_failed` (retried by the node's retry policy when the error is temporary), `webhooks_disabled` or `webhook_disabled`.
- Alerts and review requests are in-app notifications (category `flow`). Repeated alerts from one workflow, and repeated reviews of one track, merge into one unread entry with a count. Personal and shared workflows always alert `system.manage` holders.
- There is no email action: Sonara has no email sending (a module can provide one).

#### System

| Type | Label | Permission | Scopes | Destructive | Dry run | Fields → outputs |
|---|---|---|---|---|---|---|
| `action.system.library_report` | Generate library report | `system.view` | all | no | simulated (computes the real report, skips the notification) | `samples` (files listed per problem, 0–200), `notify` (none, me, admins: system workflows only) → `summary`, `counts` {tracks, albums, artists, duration_ms, size_bytes, missing_files, unreadable_files, analysis_failed, fingerprint_failed}, `duplicates` {open, related, by_tier}, `analysis`, `fingerprints`, `libraries` [{id, name, files, missing, unreadable, size_bytes}], `storage` [{label, path, total_bytes, free_bytes, used_bytes}], `problems` [{problem, track_id, title, library, path, detail}], `sent` |
| `action.system.verify_integrity` | Verify audio integrity | `library.scan` (+ `metadata.edit` to decode) | all | no | simulated (runs the read-only checks; a decode is only described) | `mode` (library, track), `track_id`, `decode`, `limit` → `ok`, `problems`, `counts` (library), `track_id`, `file`, `decoded` |
| `action.system.backup` | Trigger backup | `system.manage` | system | no | simulated | `retention` (rotate: counted and pruned with the scheduled backups; keep: until deleted) → `backup_id`, `status`, `already_running` |
| `action.system.refresh_integration` | Refresh integration | `system.manage` | all | no | simulated | `provider` (a music service id such as `musicbrainz`, or a module's `mod_…`), `fail_if_unhealthy` → `ok`, `provider`, `name`, `error`, `health` |
| `action.system.discovery_feedback` | Discovery feedback | `library.stream` | all (system: `as_user`) | no | simulated | `subject` (track, artist, genre: of the track; artist_name, genre_name), `feedback` (less, more, hide), `track_id`, `name`, `as_user` → `subject`, `key`, `feedback` |

- Integrity checks use what Sonara already records: files the scanner marked `unreadable` or `missing`, and failed analyses and fingerprints that still describe the file. For one track it also checks the file is on disk with its scanned size; `decode` runs the audio analysis now (a full FFmpeg decode, like the track's Analyze button) and reports `decode_failed`. Problem kinds: `unreadable`, `missing`, `missing_on_disk`, `changed`, `unreachable`, `no_file`, `analysis_failed`, `fingerprint_failed`, `decode_failed`.
- A backup started while another is queued or running isn't started again (`already_running: true`). The audit log records `backup.create` with the workflow and execution ids.
- Unknown or turned-off services fail with `integration_unknown_provider` or `integration_disabled`; an unhealthy service gives `ok: false`, or fails with `integration_unavailable` when `fail_if_unhealthy` is on.
- Feedback on a track (less or hide) hides it from Sonara's own recommendations and mixes, like "Don't recommend". Feedback on an artist or genre tunes Discover, like the More/Less like this buttons.

#### Versions

Recording relationships (Phase 33). They call the versions service as its API routes do. A confirmed link or a version type is a decision of the workflow's owner (`metadata.edit`), or in a system workflow of the person in `as_user` (who needs `metadata.edit`); suggestions need no person and wait in the versions review queue (Metadata → Versions → Review, `GET /versions/review`), with `origin: flow`, `method: flow` and the workflow and run as their evidence. Links someone rejected are never overruled, and detection never undoes a confirmed link.

| Type | Label | Permission | Scopes | Destructive | Dry run | Fields → outputs |
|---|---|---|---|---|---|---|
| `action.versions.link` | Link recordings | `library.view` (confirming: `metadata.edit`) | all (confirming in system workflows needs `as_user`) | no | simulated | `track_id`, `kind` (`derived_from`: made from `related_track_id`; `recording_of`: the song of `related_track_id`, or `composition_id`), `status` (`suggested`, default, or `confirmed`), `confidence` (1–99 %, suggestions; default 50), `as_user` → `relationship_id`, `status`, `created`, `unchanged` (an existing link was left as it was: a suggestion never changes an existing link). Derivation loops fail with `config_invalid`; a song is required for `recording_of` (`not_found` when the other recording has none). Emits `track.relationship_established`, `track.relationship_review_requested`, `track.alternative_discovered`. |
| `action.versions.assign_type` | Assign recording version | `metadata.edit` | all (system needs `as_user`) | no | simulated | `track_id`, `version_type` (a version type slug), `mode` (`add`, default: keep its other confirmed types; `replace`: make it its only one) → `version_types`, `changed`. The same as setting the types on the track page (`PUT /tracks/{id}/version-types`); types left out become rejected. |
| `action.versions.create_review` | Create relationship review | `metadata.edit` | all | no | simulated | `track_id`, `what` (`both`, default, `relationships`, `types`), `below` (optional, 1–100 %: only automatic results less confident than this) → `queued`, `waiting`, `relationship_ids`, `version_types`. Sends the recording's confirmed **automatic** relationships and version types back to the review queue (they become suggestions again; statistics and smart playlists stop counting them until confirmed). What a person decided (their links, confirmations and types) and the link an original makes to its own song are never touched. Emits `track.relationship_review_requested` (one per item). |

Other relationship automations use the existing actions: Find original recording, Find covers, nightcore versions and remixes (with `search`), Queue authorized acquisition, Add to playlist (with the `track_id` of a found version), Notify. Every node's dry run says what it would do.

#### Storage

Sonara Storage (Phase 31). The actions need `storage.manage` (pausing acquisitions: `acquisition.manage`) and run in **system** workflows only. Location fields are `storage_location` pickers: exporting a workflow removes their value and lists them in `needs_setup`. Test runs simulate every action (nothing is created, copied or deleted).

| Type | Label | Permission | Scopes | Destructive | Dry run | Fields → outputs |
|---|---|---|---|---|---|---|
| `action.storage.move` | Move media to a storage location | `storage.manage` | system | yes (`delete_source`) | simulated | `what` (track, album, artist, playlist, library, Phase 35: `collection` a collection's owned recordings with `collection_id`, Phase 34: `all` the entire library, `source_location` everything on `source_location_id`) with `track_id` (one id or a list), `album_id`, `artist_id`, `playlist_id` or `library_root_id`; `location_id`; `media` (audio, video, both: music videos too); filters `lossless_only`, `favorites_only`, `conditions` (storage rule conditions as JSON, checked when publishing); `delete_source` (default off; turned off on import); `verify` (checksum, size) → `job_id`, `job_name`, `state`, `kind`. A migration job (`trigger: flow`): copy, verify, switch playback to the new copy, keep the old one as a secondary copy unless `delete_source`. Emits `storage.migration_completed` (when the job ends). |
| `action.storage.copy` | Copy media to a storage location | `storage.manage` | system | no | simulated | the same media fields, `location_id` → `job_id`, `job_name`, `state`, `kind`. A replication job with role `secondary`. Emits `storage.replication_completed`. |
| `action.storage.replicate` | Replicate media | `storage.manage` | system | no | simulated | the same media, `media` and filter fields, `location_id`, `role` (replica, backup, secondary), `variants` (stored streaming variants too) → as above. "Replicate entire library" is `what: all`. |
| `action.storage.cache` | Cache media locally | `storage.manage` | system | no | simulated | `track_id` (one id or a list), `pin` → `cached`, `queued`, `already_local`, `not_cached`, `without_file`. Tracks in local library folders count as `already_local`. |
| `action.storage.pin` | Pin media in the cache | `storage.manage` | system | no | simulated | `track_id`, `unpin` → `changed`, `already_local`. Pinned files aren't removed by ordinary eviction. |
| `action.storage.evict` | Evict cached media | `storage.manage` | system | no | simulated | `free_gb` (0: only what the cache settings make eligible) → `evicted`, `freed_bytes`. Pinned files stay; remote originals are never touched. |
| `action.storage.verify` | Verify media integrity | `storage.manage` | system | no | simulated | `what` (the media kinds above, or `location` with `location_id` and `sample_size`, 0: all) → `queued`. Emits `storage.integrity_failed` (for failures). |
| `action.storage.restore` | Restore archived media | `storage.manage` | system | no | simulated | `track_id`, `days` (1–365) → `requested`, `results` [{track_id, …}]. |
| `action.storage.pause_acquisitions` | Pause acquisitions | `acquisition.manage` | system | no | simulated | → `paused`, `changed`. The same as `action.acquisition.pause_queue`, in the Storage group. |
| `action.storage.report` | Generate storage report | `storage.manage` | system | no | simulated | `days` (1–366), `notify` (none, admins) → `report_id`, `url`, `csv_url`, `sent`. Writes the JSON and CSV report (see Storage → Reports). |
| `logic.storage.free_space` | Storage location has space | `storage.manage` | all | — | safe | `location_id`, `min_free_gb` → ports `yes`, `no`, `unknown` (a location that can't tell: remote without a quota); `free_bytes`, `has_space`, `location` {id, name}. Free space is what the quota leaves, and for local folders also their disk. |
| `action.storage.generate_variant` | Generate optimized audio variant | `storage.manage` | system | no | simulated | `track_id`, `profile` (a streaming variant profile key) → `queued`, `profile`. Calls the streaming variants service; unavailable without it. Emits `storage.variant_generated`. |
| `action.storage.set_streaming_quality` | Change preferred streaming quality | `storage.manage` | system | no | simulated | `user_id` (default `{{trigger.user_id}}`), `device_id` (optional: that device's own setting), `quality` (original, high, standard, data_saver) → `previous`, `quality`. The same preferences as Settings → Playback. |
| `action.storage.set_delivery` | Change playback routing policy | `storage.manage` | system | no | simulated | `location_id`, `mode` (proxied, direct, auto; gateway where the server has it) → `previous`, `mode`. The location's `streaming_mode` (audited as `storage.location.update`, as the workflow's creator). |
| `action.storage.prefer_location` | Switch storage provider | `storage.manage` | system | no | simulated | `what` (track: `track_id`; all: every file with a copy there), `location_id`, `stop` → `changed`, `without_copy`. Makes the present copies on the location the ones streamed first (`preferred_for_streaming`), or stops preferring them. |
| `action.storage.pause_background` | Pause background transfers | `storage.manage` | system | no | simulated | `kinds` (empty: all), `until` (resumed, hours with `hours`, billing_period), `reason` → `until`, `kinds`. See Storage → Background transfers. |
| `action.storage.resume_background` | Resume background transfers | `storage.manage` | system | no | simulated | `kinds` → `resumed` (jobs). |
| `action.storage.disable_prefetching` | Disable prefetching | `storage.manage` | system | no | simulated | `enable` (turn it on again) → `prefetch`, `changed`. The `storage_cache.prefetch` setting. |
| `action.storage.suspend_cloud_playback` · `resume_cloud_playback` | Suspend / Resume cloud playback | `storage.manage` | system | no | simulated | `location_id` (empty: every remote location), `hours` (0: 30 days, the longest a suspension lasts), `reason` → `until` · `resumed` (resume takes `location_id`: empty lifts every suspension). A protective action for everyone (`storage_protective_actions`, source `flow`), listed under Usage protection, where an administrator can lift it. |
| `action.storage.user_bandwidth` | Apply user bandwidth restrictions | `storage.manage` | system | no | simulated | `user_id`, `period` (day, week, month), `limit_gb` (0 removes it) → `limit_bytes`. Keeps one user-scoped transfer allowance named "Set by a workflow" (`allowances.set_user_allowance`); allowances made by hand are never changed. |
| `logic.storage.strict_enforcement` | Storage location enforces strictly | `storage.manage` | all | — | safe | `location_id` → ports `strict` (playback through Sonara or a managed gateway can be held to a strict limit), `estimated` (direct links: they can't be revoked once issued); `enforcement`, `delivery`, `location`. |

- Migrations, replications, integrity checks and restores are created through the storage jobs service; on a server without it these steps fail with `not_supported`. The cache actions fail with `not_supported` while the storage cache isn't available, and with `cache_disabled` when caching is switched off. Other step errors: `not_found` (a track, album or location that's gone), `location_disabled`, `config_invalid`.
- Jobs started by a workflow carry the step's origin, so the events they emit when they finish follow the usual recursion rules.
- Actions that call a service the server doesn't have (streaming variants, playback allowances) are listed with `available: false` and the reason, and fail with `not_supported` if run.

#### Collections (Phase 35)

Sonara Collections. The actions call the Collections services as their API routes do, with the same access checks (`view`, `edit`, `manage` of the collection) and `collections.use`; personal and shared workflows act for their owner, system workflows for the person in `as_user` ("For whom"), which actions marked *person* require there. `collection_id` fields are `collection` pickers (default `{{trigger.collection_id}}`; removed on export), `profile_id` fields `collection_profile` pickers. Long work makes a job: the step returns `job_id`, `state`, `kind` at once, or with `wait` on waits for it (checked every minute, without holding a worker, up to `wait_timeout`, 60 s–24 h) and returns its `result`; a failed or cancelled job fails the step (`job_failed`), a wait that runs out fails it with `timeout`. Jobs and downloads keep the step's origin. A part of Collections not on the server fails the step with `not_supported` (the message names it). Every action that changes something is simulated in test runs; the three lists really run (read-only).

| Type | Label | Permission | Scopes | Dry run | Fields → outputs |
|---|---|---|---|---|---|
| `action.collection.create` | Create collection | `collections.use` | all (*person*) | simulated | `kind`, `name`, `description`, `artist_id` (kind artist), `album_id` (kind release), `definition` (JSON, other kinds), `scope` (personal, system: `collections.manage`), `monitoring`, `acquisition_mode` (both default off), `profile_id`, `reuse` (default on: an existing collection with this name and kind is used) → `collection_id`, `name`, `created`, `kind`. Origin `flow`. |
| `action.collection.update` | Update collection | `collections.use` | all (*person*) | simulated | `collection_id`, `name`, `description`, `monitoring`, `acquisition_mode` (empty: unchanged), `profile_id`, `clear_profile` → `collection_id`, `changed`. |
| `action.collection.pause` · `resume` | Pause / Resume monitoring | `collections.use` | all (*person*) | simulated | `collection_id` → `collection_id`, `state`, `changed`. |
| `action.collection.add_requirement` | Add recording requirement | `collections.use` | all (*person*) | simulated | `collection_id`, `what` (track: `track_id`; recording: `external_recording_id` from discovery; musicbrainz: `musicbrainz_recording_id`; isrc: `isrc`) → `added`, `requirement_ids`. Source `flow`. |
| `action.collection.remove_requirement` | Remove recording requirement | `collections.use` | all (*person*) | simulated | `collection_id`, `requirement_id` (default `{{trigger.requirement_id}}`) → `removed`. |
| `action.collection.ignore_requirement` · `restore_requirement` | Ignore / Restore requirement | `collections.use` | all (*person*) | simulated | `collection_id`, `requirement_ids` (one id or a list, at most 500), `reason` (ignore) → `items` [{requirement_id, ok, state, message}], `changed`. |
| `action.collection.scan` | Scan collection | `collections.use` | all (*person*) | simulated | `collection_id`, `wait`, `wait_timeout` → job (kind `scan`). |
| `action.collection.refresh_artist` | Refresh artist discography | `collections.use` | all (*person*) | simulated | `artist_id` (default `{{trigger.artist_id}}`), `wait` → job (kind `refresh`), within the catalog request budget. |
| `action.collection.refresh_release` | Refresh release metadata | `collections.use` | all (*person*) | simulated | `collection_id` (an album or release collection), `wait` → job (kind `refresh`). |
| `action.collection.monitor_artist` | Monitor artist | `collections.use` | all (*person*) | simulated | `artist_id`, `mode` (empty: the profile's, or the default), `profile_id`, `acquisition_mode` → `artist_id`, `mode`, `result`. Needs `collections.monitoring_enabled`. |
| `action.collection.unmonitor_artist` | Stop monitoring artist | `collections.use` | all (*person*) | simulated | `artist_id` → `artist_id`. |
| `action.collection.monitor_release` | Monitor release | `collections.use` | all (*person*) | simulated | `album_id` (default `{{trigger.album_id}}`), `preferred_edition_id`, `mode`, `profile_id`, `acquisition_mode` → `collection_id`, `name`. |
| `action.collection.set_profile` | Change monitoring profile | `collections.use` | all (*person*) | simulated | `what` (collection, artist), `collection_id` or `artist_id`, `profile_id` (empty: none) → `profile_id`. |
| `action.collection.find_missing` | Find missing recordings | `collections.use` | all | simulated | `collection_id`, `limit` (1–500) → `items` [{id, missing_recording_id, title, artist, release, status, priority}], `count`, `total`. Creates or links the shared missing-recording records first; nothing is downloaded. |
| `action.collection.recordings` | List collection recordings | `collections.use` | all | safe | `collection_id`, `limit` → `items` [{id, track_id, title, artist}], `count`, `total` (the owned recordings). |
| `action.collection.find_missing_originals` | Find missing originals | `collections.use` | all | safe | the same → owned versions whose original isn't in the library (Phase 33's records). |
| `action.collection.find_missing_videos` | Find missing music videos | `collections.use` | all | safe | the same → owned recordings without a confirmed music video. |
| `action.collection.acquire` | Request authorized acquisition | `collections.use` | all (*person*) | simulated | `missing_recording_id` (default `{{trigger.missing_recording_id}}`), `collection_id` (optional) → `status`, `job_id`, `message`, `result`. A download from an authorized source for people with `acquisition.request` (approval where the server asks), otherwise a wishlist entry; counts against `daily_acquisitions`. |
| `action.collection.wishlist` | Add requirement to wishlist | `library.stream` (+ `collections.use`) | all (*person*) | simulated | `missing_recording_id` → `status`, `message`. |
| `action.collection.preview` | Preview collection completion | `collections.use` | all (*person*) | simulated | `collection_id`, `include_replication`, `wait` → job (kind `preview`; done when `ready`; `result` is the estimate, labelled estimated). |
| `action.collection.complete` | Complete selected collection | `collections.use` | all (*person*) | simulated | `collection_id`, `preview_job_id` (a confirmed preview, needed above the confirmation thresholds), `requirement_ids` (optional), `wait` → job (kind `complete`). Through the collection's acquisition mode; counts against `daily_acquisitions`. |
| `action.collection.replicate` | Request collection replication | `storage.manage` | all | simulated | `collection_id`, `location_id`, `role`, `media`, `variants`, `defer` (now, billing_period), `wait` → job (kind `storage_replication`) and `estimate`. A Sonara Storage replication job that starts by itself once estimated. |
| `action.collection.prefer_location` | Prefer a storage location for a collection | `storage.manage` | system | simulated | `collection_id`, `location_id`, `stop` → `changed`, `without_copy`. |
| `action.collection.generate_variants` | Generate streaming variants for a collection | `storage.manage` | system | simulated | `collection_id`, `profile` → `queued`, `recordings`. |
| `action.collection.report` | Generate collection report | `collections.use` | all | safe (no notification in test runs) | `collection_id` (empty: all your collections; system workflows without a person: every collection), `days` (1–366), `notify` (none, me) → `text`, `collections`, `missing`, `releases_discovered`, `requirements_discovered`, `completed`, `completed_names`, `became_incomplete`, `acquired`, `requested`, `failed`, `replications`, `nearly_complete` [{collection_id, name, missing, completion}], `sent`. From the history and stored statistics (notification category `collections`). |

Spec actions met by existing nodes: Notify user (`action.notify.in_app`), Create manual review (`action.notify.request_review`), find the original or the videos of one track (`action.discover.find_original`, `action.discover.find_videos`), request a link (`action.acquisition.queue`), streaming variants of tracks (`action.storage.generate_variant`); Sonara Storage's move, copy, replicate and verify take `what: collection`.

#### Quality (Phase 36)

Sonara Quality. The actions call the Quality services as their API routes do (`services/quality`); nothing in Flow judges quality itself. A recording's files, preferred asset, profile assignments, fallback decisions, upgrade candidates and backups are shared by everyone, and personal workflows receive Quality's `system` events, so actions that change them need `quality.manage` and run in **system** workflows only; actions that only ask for something need `quality.use` and run anywhere. Personal and shared workflows act for their owner; system workflows act for the person in `as_user` ("For whom"), which actions marked *person* require there, or as Sonara itself. Jobs, watchlist entries and searches a step starts keep the step's origin, so what they cause later (`quality.upgrade_completed`, never `track.imported`) stays within the workflow's chain and depth limits. Test runs simulate every action. Steps that start a job return `quality_job_id`, `state`, `kind` at once, or with `wait` on wait for it (checked every minute, up to `wait_timeout`, 60 s–24 h) and return its `result`; a failed or cancelled job fails the step (`job_failed`). A `quality_conflict` fails the step with its `details.reason` as the code (`accepted_permanently`, `track_busy`, `no_backup_location`, …); a part of Quality not on the server fails it with `not_supported`.

| Type | Label | Permission | Scopes | Dry run | Fields → outputs |
|---|---|---|---|---|---|
| `action.quality.analyze` | Analyze audio quality | `quality.use` | all | simulated | `track_id`, `all_files` (off: the preferred present file), `wait` (off: continue at once with the job's id; on: wait for the job, without holding a worker, up to `wait_timeout`: default 1 hour, at most a day) → job (kind `analyze`), `track_id`. |
| `action.quality.verify` | Verify audio integrity (Quality) | `quality.use` | all | simulated | `track_id`, `level` (`container`, `partial_decode`, `full_decode` (default), `checksum`, `comprehensive`), `wait`, `wait_timeout` (as for analyzing) → job (kind `verify`), `track_id`, `level`. |
| `action.quality.search_upgrade` | Search for a quality upgrade | `quality.use` | all | simulated | `track_id`, `wait`, `wait_timeout` (as for analyzing) → job (kind `search`), `searches_left`. Spends Sonara Quality's own daily search budget, not `daily_acquisitions`: with none left the step fails with `limit_reached:quality_searches`. Nothing is downloaded by searching. |
| `action.quality.request_upgrade` | Request a quality upgrade | `quality.use` | all | simulated | `track_id`, `profile_id` (optional; removed on export) → `watch_id`, `status`, `request_only`, `track_id`. The upgrade watchlist (`reason: flow`); without `acquisition.request` it stays a request. |
| `action.quality.monitor` | Turn quality monitoring on or off | `quality.use` | all (*person*) | simulated | `track_id`, `enabled` → `track_id`, `monitoring` (`manual`, `off`). |
| `action.quality.report` | Generate quality report | `quality.use` | all | simulated | `period` (`day`, `week`, `month`: 30 days), `send` → `report` (as `GET /quality/report`), `sent` (to the person it acts for; system workflows without one: the quality managers). |
| `action.quality.assign_profile` | Set quality profile | `quality.manage` | system (*person*) | simulated | `profile_id` (removed on export), `target` (`track`, `album`, `artist`, `library_root`, `server`) and its id → `assignment_id`, `target`, `target_id`. |
| `action.quality.accept_fallback` | Accept quality fallback | `quality.manage` | system (*person*) | simulated | `track_id`, `permanent` (off: approve it as a temporary fallback that stays monitored) → `track_id`, `permanent`. |
| `action.quality.decide_candidate` | Approve or reject an upgrade candidate | `quality.manage` | system (*person*) | simulated | `candidate_id` (default `{{trigger.candidate_id}}`), `decision` (`approve`, `reject`), `permanently`, `reason` → `candidate_id`, `decision`, `quality_job_id` (approved: the upgrade job). Approving a candidate that downloads (a provider's or a module's, no upgrade of the recording under way) counts toward the workflow's `daily_acquisitions` (none left: `limit_reached:daily_acquisitions`; rejections and files already here don't count), and the download is automatic: only from the authorized sources (an administrator's any-source rights don't apply) and within the shared automatic-acquisition limits (otherwise the upgrade waits, `waiting_for: budget`). `auto_upgrade_enabled` doesn't apply: it governs the upgrades Sonara starts on its own. |
| `action.quality.set_preferred` | Set preferred audio file | `quality.manage` | system (*person*) | simulated | `track_id`, `audio_file_id` (empty: let the ranking choose) → `track_id`, `audio_file_id`. Never deletes or moves a file. |
| `action.quality.backup` | Back up audio file | `quality.manage` | system | simulated | `track_id`, `wait`, `wait_timeout` → job (kind `backup`, key `quality:backup:<audio file id>`), `track_id`, `backup_id` (when waited for). Queues a backup of the preferred present file (reason `manual`, the recording's retention): a worker copies and verifies it. No backup location fails the step at once (`no_backup_location`); a full, unreachable or paused location makes the job wait. |
| `action.quality.verify_backup` | Verify audio backup | `quality.manage` | system (*person*) | simulated | `backup_id` (default `{{trigger.backup_id}}`) → `quality_job_id`, `state`, `backup_id`. |
| `action.quality.restore` | Restore previous audio file | `quality.manage` | system | simulated | `track_id`, `backup_id` (default `{{trigger.backup_id}}`; empty: the most recent verified backup), `retire_current` (off by default: the current file stays), `wait`, `wait_timeout` → job (kind `rollback`), `track_id`. Retired files are kept. With `wait`, a restore that fails fails the step (`job_failed`). |

Spec actions met by existing nodes: notify (`action.notify.in_app`; Quality's own notifications go through category `quality`), wait for approval (`logic.approval`), and workflows that should act on every recording of a list run `logic.foreach` over these actions.

### Graphs, expressions and conditions

A graph is `{ schema: 1, nodes: [{ id, type, label, position, config, group, disabled }], edges: [{ id, source, source_port, target, target_port }], groups, notes, variables: [{ name, type, value, description }] }`.

**Validation** (draft saves report it; publishing and test runs require no errors): node ids 1–64 of `[A-Za-z0-9_-]`, unique; known node types (a missing module's node is an error on publish, a warning in drafts); the node type allowed in the workflow's scope; at least one trigger, nothing connected into a trigger; edges between existing nodes and ports; no cycles (repeat with For Each or Wait Until); nodes inside a For Each body only connected from inside it, loops nested at most 4 deep; fields checked against their declared type, choices and range; expression syntax errors with their `position`; at most 300 nodes, 600 edges, 64 KB of configuration per node and 1 MB per graph. Warnings: nodes nothing reaches, merges with fewer than two inputs, `nodes.<id>` references to missing nodes.

**Secrets**: values of `secret: true` fields are stored encrypted and never returned: the API shows `"__set__"`. Send `"__set__"` back to keep the stored value.

**Expressions** (`{{ … }}` in fields with `expressions: true`): our own small language, never Python or JavaScript.
- Paths `a.b.c`, `a[0]`, `a["key"]`; literals (strings, numbers, `true`, `false`, `null`, lists `[1, 2]`); `== != < <= > >= and or not + - * / %` and parentheses; filters `value | name(args)`: `lower upper trim length default(x) join(sep) first last round(n) truncate(n) date(fmt) number text bool unique sort(key?) split(sep) replace(old, new) sum abs`. A filter applies to the value just before it (`(a + b) | round` rounds the sum); a leading minus binds tighter (`-3 | abs` is 3).
- A value that is exactly one `{{ expr }}` keeps its type (a list stays a list); otherwise expressions are rendered into the text. Missing paths are `null` (empty in text) and never fail.
- Names starting with `_` are refused. Limits: 1,000 characters per expression, brackets nested 32 deep, 10,000 evaluation steps, text of 100,000 characters, lists of 10,000 items, values nested 64 deep.
- Roots: `trigger` (the trigger's data plus entities resolved from `<kind>_id` keys, as the owner sees them: `trigger.track.title`), `vars`, `nodes.<id>` (a node's output), `item` and `index` (inside For Each and Filter), `execution` (`id`, `started_at`, `workflow.{id,name}`, `test`, `correlation_id`), `user` (the owner's `id`, `name`, `username`; null for system workflows), `now`, `system`. Any other root reads `trigger.<root>`: `{{track.title}}`, `{{library.name}}`, `{{playlist.name}}`.

**Conditions**: `{ all: [...] }`, `{ any: [...] }`, `{ not: {...} }` or `{ field, op, value }` where `field` is a catalogue field or `expr:<expression>`, and `value` may hold templates. Operators: `eq ne contains not_contains starts_with ends_with gt lt gte lte between exists not_exists empty not_empty matches in_last not_in_last`. `matches` is a case-insensitive **glob** (`*` any run of characters, `?` one character), never a regular expression. `in_last` / `not_in_last` take a duration (`90`, `45m`, `12h`, `7d`, `2w`, `1d12h`). At most 10 levels and 100 comparisons.

### Workflows

- `GET /flow/workflows?scope=personal|shared|system|all&q=` → `{ items: [WorkflowSummary] }`.
- **WorkflowSummary** = `{ id, name, description, scope, owner: { id, name } | null, enabled, suspended, suspended_reason, has_draft_changes, version, trigger_summary, last_execution: { id, state, started_at } | null, runs_24h, failures_24h, can_edit, can_run, origin, warnings, skipped_total }`. In summaries `warnings` is the **number** of current warnings; `skipped_total` counts skipped runs.
- `POST /flow/workflows { name, description?, scope (personal | shared | system), graph?, options? }` → `201` Workflow (disabled). At most 500 per owner.
- `GET /flow/workflows/{id}` → **Workflow** = WorkflowSummary + `{ draft, draft_revision, draft_updated_at, draft_updated_by, published, options, shares: [{ user_id, role, access, name }], warnings: [Warning], webhooks: [{ node_id, configured, signed, created_at }], schedules: [{ node_id, next_run_at, last_run_at }], created_at, updated_at }`. Here `warnings` is the list.
- `PATCH /flow/workflows/{id} { name?, description?, options?, enabled? }` → Workflow. Turning on needs a published version that still validates and a workflow that isn't suspended; `enabled` needs owner or `flow.manage`.
- **Options** (all optional; `null` = the server's default): `cooldown_s` (0–604800), `max_runs_per_hour` (1–10000), `chain_events`, `timeout_minutes` (≤ `max_minutes`), `max_actions` (≤ the server's), `daily_acquisitions` (0–1000), `concurrency` (1–10, default 1: executions of this workflow running at once; more queue as `pending`), `retry: { attempts 0–5, backoff_s 1–3600 }` (default for actions), `on_failure: "stop" | "continue"` (default `stop`: an unhandled failure fails the run; `continue` lets other branches finish, ending `partial`). Raising `max_runs_per_hour` or `daily_acquisitions` above the server's defaults needs `flow.manage` (`403`, `details.fields`).
- `PUT /flow/workflows/{id}/draft { graph, revision }` → `{ revision, validation: { errors, warnings } }`. Autosave: invalid graphs are saved; a stale `revision` is `409` with `details: { revision, draft }`.
- `POST /flow/workflows/{id}/validate { graph }` → `{ errors, warnings }`.
- `POST /flow/workflows/{id}/publish` → `{ version, workflow, webhooks: [{ node_id, token, url }] }`. Validates the draft (`422` with `details.errors`), stores it as the next immutable version and rebuilds the trigger index. `webhooks` lists new webhook triggers' addresses: **their tokens are shown only here**.
- `GET /flow/workflows/{id}/versions` → `{ items: [{ number, created_at, created_by: { id, name } | null, checksum }] }`; `GET /flow/workflows/{id}/versions/{n}` → the same with `graph`.
- `POST /flow/workflows/{id}/duplicate` → `201` Workflow, disabled, "… (copy)". Shares aren't copied, so the copy is a personal workflow (a system one stays a system one); a copy of someone else's workflow is yours, without its secrets.
- `DELETE /flow/workflows/{id}` → `204`. Cancels its active runs, then deletes it with its versions, run history and approvals (owner or `flow.manage`; audited as `flow.workflow.delete`).
- `PUT /flow/workflows/{id}/shares [{ user_id? | role?, access: view | run | edit }]` → Workflow. Replaces the shares; sharing a personal workflow makes it `shared`, and removing every share makes it `personal` again. System workflows can't be shared (`409`).
- `POST /flow/workflows/{id}/suspend` · `POST /flow/workflows/{id}/resume` → Workflow. Suspending cancels queued runs; running ones stop after their current node; waiting ones stay until it's resumed. Resuming clears the failure counters.
- `GET /flow/workflows/{id}/warnings` → `{ items: [{ kind, message, workflows: [{ id, name | null }] }] }`. Kinds: `cycle` (enabled workflows whose actions' `emits` start each other, or that run each other, with chaining on: loop prevention will stop the loop), `cycle_inactive` (the same, but chaining is off somewhere so it can't loop now), `loop_prevented` and `depth_exceeded` (events skipped for that reason in the last day). Other people's workflows are named only if you can see them.
- `GET /flow/workflows/{id}/last-results` → `{ nodes: { node_id: { state, at, summary } } }`: each node's latest step over the last 25 runs (test runs included).
- `POST /flow/workflows/{id}/webhooks/{node_id}/token` → `{ node_id, token, url }`: a new address for a published webhook trigger; the old one stops working.

### Runs

- `POST /flow/workflows/{id}/run { entity_type?, entity_id?, input? }` → Execution. Runs the **current version** from a manual trigger (the one whose `entity` matches `entity_type` when given; `409` if there's none). The item must exist and be visible to you; it becomes `trigger.<entity_type>` (plus `entity_type`, `entity_id`, `entity_name`), `input` becomes `trigger.input`, `started_by` is you. Works on disabled (but published, unsuspended) workflows. Also open to **API keys with the `flow:run` scope** (`trigger.kind` is then `api`). Rate limits and cooldowns apply: over them the Execution comes back `skipped`.
- `POST /flow/workflows/{id}/test { graph? (default: the draft), sample?: { entity_type?, entity_id?, payload?, trigger_node_id? }, approvals?: "approved" | "rejected" }` → Execution (`test: true`, `version: 0`). A dry run: actions with `dry_run: "simulated"` change nothing and output `{ simulated: true, would }`, `safe` nodes really run, `skipped` ones don't; waits don't wait; approvals take the requested port (default `approved`); sub-workflows run as test runs too. `sample.payload` (≤ 64 KB) becomes the trigger's data. Test runs start at once, never count towards limits, and the events they cause never start workflows. Needs `edit` access.
- `GET /flow/manual?entity_type=track|album|artist|playlist` → `{ items: [{ id, name }] }`: published, unsuspended workflows you can run on that kind of item (for context menus).
- `GET /flow/people?q=&ids=&limit=` → `{ items: [{ id, username, display_name }] }`: people to choose in step settings (an Approval's deciders, whom a system workflow's step acts for). Active accounts of people (never demo guests), **you included**, matched by user name or display name (`limit` 1–50, default 20); `ids` (comma-separated, at most 50; invalid ones are ignored) names people chosen earlier instead. Needs `flow.use` or `flow.manage`.

### Executions

- `GET /flow/executions?workflow_id=&state=&limit=&cursor=` → `{ items: [ExecutionSummary], next_cursor }`, newest first, for workflows you can see.
- **ExecutionSummary** = `{ id, workflow: { id, name }, version, state, reason, test, dry_run, trigger: { kind, label }, started_at, finished_at, duration_ms, steps_total, steps_failed, depth, created_at, skip_count }`. States: `pending`, `running`, `waiting`, `awaiting_approval`, `completed`, `partial` (finished, but a branch failed into an `error` output or `on_failure: continue` let it), `failed`, `cancelled`, `timed_out`, `skipped` (didn't start: `rate_limited`, `cooldown`, `loop_prevented`, `depth_exceeded`, `filter_error: …`; one row per workflow per minute, `skip_count` counts them). Trigger kinds: `event`, `schedule`, `manual`, `api`, `webhook`, `test`, `subflow`, `retry`. Failure reasons are the failing step's error code or `limit_reached:actions | minutes | loop_items | steps | daily_acquisitions`, `stopped: …` for Stop, `suspended`.
- `GET /flow/executions/{id}` → **Execution** = ExecutionSummary + `{ correlation_id, parent_execution_id, steps: [Step], variables, children: [{ id, workflow: { id, name }, state }], action_count, running_ms, started_by: { id, name } | null, event_id }`.
- **Step** = `{ id, node_id, node_type, label, state, attempt, item_index, scope, port, started_at, finished_at, duration_ms, output, error: { code, message } | null, simulated, handled, wake_at, expires_at, approval_id, retrying }`. States `pending`, `running`, `waiting`, `completed`, `failed`, `skipped`, `cancelled`. `wake_at` is set while a wait, Wait Until check or retry is due; `expires_at` while an Approval waits for a decision (with `approval_id`) or a Wait Until waits for its deadline (it takes `timeout` then); `scope` names the For Each iteration (`loop:3`). Outputs and variables are stored with secrets removed.
- `POST /flow/executions/{id}/cancel` → Execution. Pending, waiting and approval steps stop at once; a running step finishes its node first. Needs `run` access.
- `POST /flow/executions/{id}/retry` → Execution: a new execution with the same trigger data, on the current version (not for test runs: `409`).

### Approvals (signed in)

- `GET /flow/approvals?state=pending|all` → `{ items: [{ id, execution_id, workflow: { id, name }, node_label, message, requested_at, expires_at, can_decide, state (pending | approved | rejected | expired | cancelled), decided_by: { id, name } | null, decided_at, note, permission }] }`: approvals you can decide, decided, were asked for, or that belong to workflows you administer.
- `POST /flow/approvals/{id} { decision: "approve" | "reject", note? }` → the approval. People holding the approval's permission (default `flow.manage`), the named people, and `flow.manage` may decide; `409` once decided, expired or cancelled. The run continues on `approved` or `rejected`; nobody deciding before `expires_at` takes `expired`.

### Incoming webhooks (no sign-in)

`POST /flow/hooks/{token}` with a JSON body (≤ 64 KB; it becomes `trigger.body`, with `trigger.headers.{content_type, user_agent, delivery}` and `trigger.received_at`) → `202 { execution_id }` or `202 { skipped: reason }` (`disabled`, `suspended`, `flow_disabled`, `flow_suspended`, `rate_limited`, `cooldown`, `duplicate`). Unknown tokens `404`. When the trigger has a signing secret, send `X-Sonara-Timestamp` (Unix seconds, within 5 minutes) and `X-Sonara-Signature: sha256=HMAC-SHA256(secret, "<timestamp>.<body>")` (the scheme of Sonara's outgoing webhooks), else `401`. `X-Sonara-Delivery` or `Idempotency-Key` (≤ 64 characters) makes retries of one delivery start one run. At most 60 requests a minute per webhook (`429`).

### Import, export and templates

**The portable file** (`<name>.sonara-flow.json`): `{ format: "sonara-flow", format_version: 1, name, description, version, author, min_sonara, scope (personal | system), graph, options, requires: { permissions: [...], modules: [{ id, version }] }, needs_setup: [{ node_id, field }] }`. `needs_setup` is an addition to the contract's shape: what export removed, so an import can ask for it again (`node_id` is `null` for a workflow variable, `field` then `variables.<name>`).

- `GET /flow/workflows/{id}/export?version=` → the file of the draft, or of a published `version` (`404` for an unknown one). View access. Removed: values of `secret: true` fields and anything stored encrypted; values of picker fields that point at things stored here (`notification_webhook`, `device`, `playlist`, `playlist_folder`, `user`, `users`, `library_root`, `workflow`, `subscription`) and of `as_user` (whom a system workflow's action acts for) and `subscription_id`, unless they hold an expression (in a `users` list, the entries that are expressions stay); any other literal id (a UUID or a list of them, in any setting or variable: an approval's people, a condition on one playlist, a sub-workflow input). Owner, shares, editors, run history and node results are never in it; `author` is `null` and `min_sonara` is this server's version. `requires.permissions` are the nodes' permissions; `requires.modules` the modules whose nodes it uses (`>=<installed version>`).
- `POST /flow/import { file, name? }` → `201 { workflow, review }` (`no_demo`). The file must be a JSON object of at most 2 MB (`413`) in this format: unknown keys, another `format`, a newer `format_version`, a `min_sonara` newer than this server, invalid options or a graph that can't work here (unknown node types, broken connections, loops, no trigger, limits) are `422` (`validation_error`, with `details.fields` or `details.errors`). Settings that still need choosing don't refuse the file; they block publishing until they're filled in. The workflow is created **switched off and unpublished** (`origin: "import"`), owned by you: personal, or `system` when the file says so and you have `flow.manage`. A system file with nodes only system workflows may use is `403` (`details.missing: ["flow.manage"]`) for others. Secrets a file carries are dropped; `max_runs_per_hour` and `daily_acquisitions` above the server's defaults are dropped for people without `flow.manage`. **Destructive nodes** have their "permanently …"-style options turned off: in a destructive node (and in a node of a module this server doesn't have) every boolean that is on and named `confirm…`, or containing `permanent`, `delete`, `purge`, `erase` or `wipe`, becomes `false` (plus any field the node type lists in `confirm_fields`). In every node, `confirm_permanent` (the destructive actions' confirmation) and `change_locked` (changing locked metadata) are turned off too. An imported workflow can't run until you publish it (`409` before) and can't be turned on before that.
- **Review** = `{ permissions, permissions_missing, destructive: [{ node_id, label, message }], external: [{ node_id, label, message }], modules_missing: [{ id, version }], needs_setup: [{ node_id, field }], scope, scope_changed, validation: { errors, warnings } }`. `permissions`: what its nodes need (it acts as you, so steps needing one in `permissions_missing` would fail). `destructive`: nodes whose options were turned off, or that can make changes that can't be undone. `external`: module calls and module triggers, webhook triggers, webhook actions and other actions that reach outside Sonara. `modules_missing`: modules whose nodes aren't available here. `needs_setup`: what the file asks to choose again (or to turn on, like a confirmation that is still off), plus required settings that are empty. `permissions_missing`, `scope`, `scope_changed` and `validation` are additions to the contract's shape.
- `GET /flow/templates` → `{ items: [Template], configured }`: the workflow templates (`kind: "workflow"`) of the registry this server reads (`SONARA_REGISTRY_URL`), official ones first. **Template** = `{ id, name, description, source (official | registry), tags, requires: { permissions, modules }, signed, author, version, compatible, review_status, repository, documentation }`. `source` is `official` and `signed` true only when the entry's `official_signature` verifies with the official key. `tags` are the entry's `categories`; `requires` comes from the entry. `version` is the newest release that runs here. The fields after `signed` are additions to the contract's shape.
- `POST /flow/templates/{id}/use { version?, name? }` (the body is optional) → `201` Workflow plus `review` (the import review). The template's release is downloaded and checked like any registry template (checksum; official ones must carry a valid signature), then imported like a file, with `origin` `template` (official) or `registry`. `404` for an unknown id or a template that isn't a workflow, `422` when its file can't be imported. Audited as `flow.template.use`; imports as `flow.workflow.import`.
- Registry templates of kind `workflow` can also be applied with `POST /registry/templates/{id}/apply` → `{ kind: "workflow", workflow_id, name, review }`.
- To check files against this server's node catalogue from the command line: `cd server && uv run python -m sonara.services.flow.portable FILE…` (prints the problems; exits 1 when a file can't be imported).

### Module-provided nodes

Modules declare workflow triggers and actions in their manifest's `automation` section (see Modules and [MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md)). Their nodes are in the catalogue with `module: { id, name, version }` and the module's name as `group`:

- `trigger.module.<module id>.<trigger id>` (needs the module permission `automation:triggers`) starts a run when the module fires the trigger (`POST /modules/self/automation/events`, see Modules). It has the optional `filter` of event triggers. `trigger.*` is the module's payload plus `user_id` (when the event is about one person) and `event: { id, type: "module.<module id>.<trigger id>", at }`. Without a `user_id` it's a system event (system workflows, and personal ones whose owner has `library.view`); with one, only that person's workflows (and system workflows) receive it.
- `module.<module id>.<action id>` (needs `automation:actions`): Sonara calls the module, signed. Its `fields`, `produces`, `permission` (checked against the owner like any node), `scopes`, `destructive` and `idempotent` come from the manifest. `dry_run` is `simulated` when the action declares dry-run support (test runs call it with `context.dry_run: true` and show its `would`), `skipped` otherwise. Step error codes: the module's own `error.code`, `module_timeout`, `module_unreachable` and `module_paused` (retried by the node's retry policy), `module_error` (HTTP errors; 429 and 5xx are retried), `module_bad_response` (not a JSON object, `outputs` not an object, or more than 256 KB), `module_unavailable`.
- A module that is missing, disabled or not granted the permission makes its nodes unavailable: the catalogue lists them with `available: false` and the reason, drafts get a warning, publishing and turning on are refused (`422`), and a running step fails with `unknown_node`.

### Events, recursion and limits

- Every hook event (`hooks.emit`) is handed to Flow when an enabled workflow listens to its type (a cached check otherwise). Personal and shared workflows receive `user` events about their owner and `system` events their owner's permissions allow (the event-webhook rules); system workflows receive everything. The trigger's data is the event payload, plus `user_id` (the event's person) and `event: { id, type, at }`.
- Events caused by a running workflow carry its origin (also as `origin: { execution_id, workflow_id, correlation_id, depth }` in event-webhook and module deliveries). That includes what jobs it started cause later: storage jobs, collection jobs and downloads (Phase 35: `download_jobs.origin`) keep the step's origin, so `download.started`, `download.completed`, `download.failed`, `track.imported` and the `collection.*` events of a workflow's download run inside it. They start other workflows only when those have `chain_events` on (default off: they're ignored silently); then a run deeper than `max_depth`, or of a workflow already in the chain, is recorded as `skipped` (`depth_exceeded`, `loop_prevented`). The same rules apply to sub-workflows (`logic.subflow`, `action.flow.run_workflow`).
- One execution per workflow, trigger node and event (`dedup_key`). Rate limits and cooldowns skip runs; 5 failed runs in a row, or hitting the hourly limit 3 hours running, suspends the workflow and notifies its owner (`flow.manage` for system workflows).
- Per execution: `max_actions` action steps, `max_minutes` running time (waits excluded; then `timed_out`), `max_loop_items` items per For Each or Filter, 10,000 steps. Acquisition actions also count against `daily_acquisitions` per workflow.
- Schedules (`trigger.schedule`: `interval`, `hourly`, `daily`, `weekly`, `monthly`, `once`, `cron`, with a time zone) are checked every minute; after downtime a schedule runs once for what it missed. Waits and approval expiry are also checked every minute, so a wait lasts at least about a minute.

### Trigger events

Each hook event is a trigger `trigger.<event>`, and the same events reach modules and event webhooks. **Scope** `user` events are about one person (`user_id`): personal workflows get only their owner's, modules only those of people who share their activity with modules. `system` events go to system workflows, and to personal workflows, webhooks and modules whose owner holds the permission behind the module permission shown (`library:read` → `library.view`, `downloads:read` → `acquisition.request`, `users:read` → `users.manage`, `events:subscribe` → `system.manage`); Sonara Quality's `quality.*` events also need `quality.use` for personal workflows and webhooks (modules need only `library:read`). Keys named `<kind>_id` resolve entities (`trigger.track`, `trigger.album`, `trigger.download` from `job_id` …), except for `track.removed`, whose track is gone.

| Event | Scope (permission) | Payload | When |
|---|---|---|---|
| `track.discovered` | system (`library:read`) | `track_id, file` | A scan found a new file. |
| `track.imported` | system (`library:read`) | `track_id, source (inbox \| download), job_id?` | A track arrived through the Inbox or a download. |
| `track.removed` | system (`library:read`) | `track_id, title, reason (files_gone \| import_undone \| merged), merged_into?` | A track left the library. |
| `track.identification_requested` | system (`library:read`) | `track_id, reason` | Queued for recognition. |
| `track.identified` | system (`library:read`) | `track_id, recording_id, score (0-100), providers, automatic` | Recognition's match was applied (automatically or by someone). |
| `track.identification_failed` | system (`library:read`) | `track_id, outcome (no_match \| failed), best_score, providers` | Recognition found nothing or couldn't run. |
| `track.metadata_updated` | system (`library:read`) | `track_id, source (user \| undo \| musicbrainz \| recognition), fields` | Any edit path: the editor, bulk edits, undo, album and artist edits (once per track), MusicBrainz, recognition. |
| `track.genre_assigned` | system (`library:read`) | `track_id, genres, genre_ids, source (automatic \| user)` | A track's effective genres gained one. |
| `track.analysis_completed` | system (`library:read`) | `track_id, bpm, key` | Audio analysis finished. |
| `track.duplicate_detected` | system (`library:read`) | `group_id, kind, tier, duplicate_class, confidence, track_ids` | Duplicates were grouped. |
| `track.file_missing` | system (`library:read`) | `track_id, audio_file_id, file, root_id` | A scan no longer found a file. |
| `track.original_missing` | system (`library:read`) | `track_id, original_title, original_artist, version_types` | A recording became a version whose original isn't in the library (once, when that becomes true). |
| `track.alternative_discovered` | system (`library:read`) | `track_id, kind (derived_from \| recording_of), original_track_id, composition_id, status, confidence, origin, method` | A new link between recordings of the same song (detected or made by hand). |
| `track.alternative_imported` | system (`library:read`) | `track_id, version_types, main_type, source (download \| inbox \| scan)` | Phase 33: a recording that arrived in the last two days turned out to be an alternative version: version detection gave it a version type other than original. Once per recording (`track.imported` fires before detection). |
| `track.original_discovered` | system (`library:read`) | `track_id, candidate: { title, artist, provider, external_id, recording_id }, confidence, resolved, original_track_id?` | Phase 33: original-recording discovery found a new best candidate for a version's original (`resolved: false`), or the original arrived and was linked (`resolved: true`, with `original_track_id`). |
| `track.alternative_version_discovered` | user (`library:read`) | `track_id, candidate: { title, artist, provider, external_id, recording_id }, version_types, confidence` | Phase 33: reverse discovery found another version of a song (`track_id` is the original in the library) on a service for the first time, for this person. |
| `track.relationship_established` | system (`library:read`) | `track_id, relationship_id, kind, composition_id, related_track_id, original_track_id, confidence, origin, method, how (confirmed \| linked \| automatic)` | Phase 33: a relationship became confirmed: someone confirmed a suggestion, recordings were linked by hand or by a workflow, or detection confirmed it (a new link, or a suggestion it became sure about). Not for the link an original makes to the song it defines. |
| `track.relationship_review_requested` | system (`library:read`) | `track_id, subject (relationship \| version_type), relationship_id, kind, composition_id, related_track_id, original_track_id, confidence, version_type` | Phase 33: something waits in the versions review queue: a new suggested relationship, a new suggested version type, or results a workflow sent back for review. |
| `album.added` · `artist.added` | system (`library:read`) | `album_id, title, artist_id` · `artist_id, name` | First appearance in the library. |
| `library.scan_requested` · `library.scan_completed` | system (`library:read`) | `scan_id, root_id, kind` · `scan_id, added, missing` | |
| `download.requested` | system (`downloads:read`) | `job_id, provider, state, media, title, artist` | |
| `download.started` | system (`downloads:read`) | `job_id, provider, media, title, artist, attempt` | A worker started (or retried) it. |
| `download.completed` | system (`downloads:read`) | `job_id, track_id` | |
| `download.failed` | system (`downloads:read`) | `job_id, provider, media, title, artist, failure_kind, message, attempts` | Failed for good (after retries); `user_id` is the requester. |
| `acquisition.approval_requested` | system (`downloads:read`) | `job_id, provider, media, title, artist, requested_by_id` | A download waits for approval. |
| `playlist.sync_completed` | user (`playlists:read`) | `subscription_id, added, removed, matched, queued` | |
| `subscription.entry_added` | user (`playlists:read`) | `subscription_id, playlist_id, title, artists, album, status, track_id?, job_id?, url` | A sync found a new (or returning) entry. |
| `source.discovered` | user (`downloads:read`) | `wishlist_item_id, title, artists, provider, source_title, channel, url, score, related_track_id` | A search found a new authorized source for a wishlist entry. |
| `playback.started` · `playback.completed` | user (`playback:read`) | `track_id, event_id, started_at` · `track_id, event_id, played_ms, counted, skipped`; Phase 34: `network` (local, remote) and `client_cached` when known (also on `playback.skipped`) | |
| `playback.skipped` | user (`playback:read`) | `track_id, event_id, played_ms` | The final report of a play under 30 s that didn't count. |
| `playback.paused` | user (`playback:read`) | `track_id, device_id, position_ms` | A Connect device reported a pause. |
| `playback.queue_finished` | user (`playback:read`) | `track_id, tracks, context_type, context_id` | The last track of the saved queue played to the end, repeat off. |
| `playback.device_changed` | user (`playback:read`) | `track_id, device_id, previous_device_id, position_ms` | Playback moved to another device (Connect state reports). |
| `listening.milestone` | user (`statistics:read`) | `kind (track_plays \| listening_hours), value, track_id` | A track's play count reached 10, 25, 50, 100, 250, 500, 1000; total listening reached 1, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000 hours. Each fires when it's crossed (again only if history was deleted and it's reached again). |
| `track.liked` | user (`library:read`) | `track_id` | Added to Liked Songs. |
| `track.disliked` | user (`library:read`) | `track_id, via (not_recommended)` | "Don't recommend" on a track (`POST /recommendations/hidden`): Sonara's dislike. |
| `playlist.created` · `playlist.updated` | user (`playlists:read`) | `playlist_id, name` · `playlist_id, version, entry_count` | |
| `playlist.track_added` | user (`playlists:read`) | `playlist_id, track_id, entry_id, added_by_id` | One per added track; `user_id` is the playlist's owner. |
| `artist.followed` | user (`library:read`) | `artist_id?, name, provider` | |
| `user.preference_changed` | user (`library:read`) | `area (general \| account \| discovery \| versions \| videos), changed` | Settings changed: their names only, never their values. |
| `discovery.requested` | user (`library:read`) | `mixes` | Discovery mixes were made. |
| `rewind.generated` | user (`statistics:read`) | `period` | |
| `notification.created` | user (`notifications:read`) | `notification_id, category, title, body` | |
| `user.created` | system (`users:read`) | `user_id, username` | |
| `system.started` | system (`events:subscribe`) | `version` | |
| `maintenance.completed` | system (`events:subscribe`) | `task, status (succeeded \| failed), error` | A scheduled `maintenance.*` task finished. |
| `storage.threshold_reached` | system (`events:subscribe`) | `location, free_bytes, total_bytes, threshold_bytes, free_percent` | A storage location became low (the hourly disk check; fires on the change, again after it recovered). |
| `storage.quota_exceeded` | system (`events:subscribe`) | `location {id, name}, used_bytes, quota_bytes` | A storage location reached its quota (usage refresh or an upload); once per crossing. |
| `storage.provider_unavailable` | system (`events:subscribe`) | `location {id, name, kind, flavor}, error, since` | A storage location's circuit opened (it stopped answering, or its module was switched off or paused); its files show as unavailable, never missing. Fires on the change. |
| `storage.provider_recovered` | system (`events:subscribe`) | `location {id, name, kind, flavor}, unavailable_for_s` | It answers again. |
| `storage.cache_threshold_reached` | system (`events:subscribe`) | `used_bytes, max_bytes, percent, free_bytes` | The cache passed 90 % of its size or its minimum free space; once per crossing. |
| `storage.replication_completed` | system (`events:subscribe`) | `job {id, name}, location {id, name}, items_done, items_failed, bytes, collection_id?` | A replication job finished (`collection_id`: the collection it was asked for, Phase 35). |
| `storage.migration_completed` | system (`events:subscribe`) | `job {id, name}, destination {id, name}, state, items_done, items_failed, bytes` | A migration job finished (`completed`, `completed_with_errors`, `failed`). |
| `storage.integrity_failed` | system (`events:subscribe`) | `asset_type, asset_id, track_id, location {id, name}, result, detail` | A stored copy failed its check (`mismatch`, `missing`, `error`). |
| `storage.bandwidth_threshold_reached` | system (`library:read`) | `scope (installation \| provider \| location \| user), scope_id, period (day \| week \| month \| billing), percent, used_bytes, limit_bytes` | Phase 34: transfer passed a percentage of a transfer alert (`storage_budget.transfer_alerts`), or a location's daily download limit (`percent` = how far over). Once per crossing. |
| `storage.request_threshold_reached` | system (`library:read`) | `scope, scope_id, period, percent, requests, limit` | Storage requests passed a percentage of a request alert. Once per crossing. |
| `storage.budget_threshold_reached` | system (`library:read`) | `scope (installation \| provider), scope_id, percent, estimated_cost, allowance, currency` | The billing period's estimated cost passed a warning percentage of an allowance. An estimate, never the bill. Once per crossing and period. |
| `storage.cache_hit_rate_low` | system (`library:read`) | `rate, threshold, period_days` | The cache's hit rate (percent) fell below `storage_budget.cache_hit_rate_floor`. At most once a day. |
| `storage.billing_period_reset` | system (`library:read`) | `provider_id (null: the installation), period_start, period_end` | A new billing period started (`period_end` exclusive). |
| `storage.abnormal_usage_detected` | system (`library:read`) | `user_id, indicators, score, actions` | Unusual media requests; the configured actions were taken. |
| `storage.user_quota_exhausted` | system (`library:read`) | `user_id, scope, period, limit_bytes, actions` | Someone used up a transfer allowance. |
| `storage.variant_generated` | system (`library:read`) | `track_id, audio_file_id, profile, location_id` | A streaming-optimized variant was made. |
| `backup.completed` | system (`events:subscribe`) | `backup_id, kind, filename, size_bytes` | |
| `integration.unavailable` | system (`events:subscribe`) | `integration, name, kind (module \| provider), detail` | A module turned unhealthy, or a music service's last request failed (checked every 5 minutes; fires on the change). |
| `module.installed` · `module.updated` | system (`events:subscribe`) | `module_id, name, version, source, status` · `+ previous_version` | |
| `job.failed` | system (`events:subscribe`) | `task, error` | A background task raised; once per task per 10 minutes; Flow's own `flow.*` tasks never count. |

Trigger nodes' `produces` lists the payload keys, `user_id` for `user` events, the resolved entities' fields and `event.id`, `event.at`.

### Condition fields

The catalogue (`fields` in `GET /flow/nodes`). Track fields read the trigger's track (or the item a Filter tests) as the owner sees it; listening fields are the owner's, or server totals for system workflows (rating: the average; favorite: liked by anyone). Missing values are `null`, so only `exists` / `not_exists` match them.

- **Music metadata**: `track.title`, `track.artist`, `track.album` (text); `track.genre` (list), `track.genre_family` (the genres and their parent genres), `track.subgenre` (the track's genres that sit under a parent genre), `track.mood`, `track.activity`, `track.language` (codes), `track.tags` (custom tags), `track.version_types` ("Recording version", slugs; picker `version_type`); `track.release_year` (number); `track.explicit` (boolean).
- **Audio characteristics**: `track.bpm`, `track.bitrate` (kbps), `track.sample_rate` (Hz), `track.bit_depth`, `track.fingerprint_confidence` and `track.metadata_confidence` (0-100: the applied recognition match, else the latest attempt's best; the MusicBrainz match score) (numbers); `track.key` ("A minor"), `track.codec` (text); `track.duration` (duration); `track.file_size` (bytes); `track.audio_quality` (enum): `hires_lossless` (lossless above 16 bits or 48 kHz; since Phase 36 lossless as Sonara Quality knows it, and a measured effective bit depth wins over the header's, so a padded 24-bit file is `lossless`), `lossless`, `high_lossy` (256 kbps or more; 192 for AAC, Opus and Vorbis), `low_lossy` (below; `null` when a lossy file's bitrate is unknown).
- **Library information**: `track.exists_locally`, `track.is_version`, `track.original_exists` (`null` for recordings that aren't versions), `track.related_available` (Phase 33: another recording of the same song, the recording it was made from, or one made from it, not rejected, can be played), `track.has_music_video` (a confirmed video), `track.has_duplicates` (an open duplicate group), `track.album_complete` (Sonara Collections' count of its album against the edition's tracklist when it knows it, otherwise as many numbered tracks in the library as the album's track total; `null` without either) (booleans); `track.playlist_ids` (list of playlist ids the owner can open; picker `playlist`); `track.library_root_id` (text; picker `library_root`); `track.missing_metadata` (list of `title`, `artist`, `album`, `year`, `genre`, `artwork`; a title only from the file name and "Unknown Artist" count as missing); Phase 33: `track.composition_versions` (number: recordings with a confirmed link to its song, itself included; `null` without a confirmed song) and `track.relationship_confidence` (number 0–100: the most confident of its relationships that weren't rejected, either direction; `null` without any).
- **Listening behavior**: `listening.play_count`, `listening.skip_count`, `listening.rating` (1-5) (numbers); `listening.last_played` (date); `listening.listened_time` (duration); `listening.favorite`, `listening.top_artist` (the track's artist is among the owner's 20 most played over 90 days; the server's for system workflows) (booleans).
- **Storage**: `track.storage_locations` (list of location ids holding a present copy of the track's file: its library's location and stored copies; picker `storage_location`), `track.cached` (a ready copy in the local cache), `track.has_verified_replica` (a stored copy whose last check passed) (booleans); `system.storage_free_bytes` (bytes: the least free space among enabled storage locations that know theirs). A location's own free space is the node `logic.storage.free_space` (fields take no parameters). "Not played within a period" is `listening.last_played` with `not_in_last`.
- **Storage, Phase 34** (empty, `null`, on a server without the service behind them): `track.has_cloud_replica` (a present stored copy on a remote location), `track.has_optimized_variant` (a current streaming variant) (booleans); `system.remaining_bandwidth_bytes` (bytes: what's left of the installation's monthly transfer allowance), `system.remaining_budget` (number: what's left of the estimated cost allowance this billing period), `system.remote_streams` (number: streams from outside the home network now); `user.within_allowance` (boolean: the owner, or the event's person, has transfer allowance left; none set counts as within); `playback.connection` (enum `local`, `remote`) and `playback.client_cached` (boolean): only in runs started by playback events (`network` and `client_cached` in their payloads), empty otherwise. Whether a location enforces strictly is the node `logic.storage.strict_enforcement`.
- **System information**: `system.free_bytes` (the least free space among the data folder, downloads and music folder bases), `system.data_free_bytes`, `library.free_bytes` (where the trigger's library folder, or its track's, lives) (bytes); `system.download_queue` (queued, awaiting approval or running downloads), `system.workers_online` (workers with a heartbeat in the last 90 s) (numbers); `system.worker_available` (boolean); `system.available_providers` (list: set up, switched on, last request didn't fail); `system.time_of_day` ("HH:MM", the owner's time zone), `system.day_of_week` (enum `mon`…`sun`); `user.permissions` (list: the owner's; for system workflows the event's person's).

- **Collections** (Phase 35; stored statistics, never recounted; `null` for people with content restrictions): over the trigger's collection (`collection_id`) `collection.name` (text), `collection.kind`, `collection.scope`, `collection.state`, `collection.monitoring`, `collection.acquisition_mode` (enums), `collection.completion` (%; `null` when nothing is eligible), `collection.eligible`, `collection.missing`, `collection.unverified`, `collection.replication` (% of owned recordings with a verified copy elsewhere), `collection.acquisition_room` (automatic acquisitions the Collections limits allow now) (numbers), `collection.complete`, `collection.monitored`, `collection.preferred_edition_available` (released, not withdrawn), `collection.acquisition_allowed` (booleans), `collection.profile_id` (picker `collection_profile`); over the trigger's requirement (`requirement_id`) `requirement.missing`, `requirement.quality_ok` (the recording is at the collection's preferred quality) (booleans), `requirement.state`, `requirement.satisfaction`, `requirement.quality_state` (`preferred`, `acceptable`, `temporary`, `below_quality`, `not_assessable`, `not_applicable`) (enums), `requirement.match_confidence` (0-100), `requirement.allowed_versions` (list, picker `version_type`); `missing_recording.status` (enum), `missing_recording.required_version`; `artist.monitored`, `album.monitored` (booleans); `album.complete` (Library information); `track.collection_ids` ("Track belongs to collection", picker `collection`); `system.replication_allowed` (Storage: no budget allowance reached, no pause, inside the replication window).

- **Quality** (Phase 36; what Sonara Quality stored, never judged in Flow; a recording that's new or changed since its last assessment is assessed first, as `GET /tracks/{id}/quality` does; empty for a recording no shared profile governs, and for owners without `quality.use`, the `system.*` values included): `track.quality_tier` (text: the tier key), `track.quality_tier_kind` (`preferred`, `acceptable`, `temporary`, `emergency`, `rejected`), `track.quality_compliance` (`preferred`, `acceptable`, `temporary`, `below_minimum`, `not_assessable`, `unavailable`, `no_profile`), `track.quality_monitoring` (`off`, `manual`, `auto`), `track.integrity_status` (`unknown`, `ok`, `warnings`, `failed`, `unavailable`: couldn't be read, never "damaged"), `track.authenticity` (`no_indicators`, `possible_lossy_origin`, `likely_lossy_origin`, `confirmed_by_source`, `not_assessable`) (enums); `track.temporary_fallback`, `track.fallback_accepted` (permanently), `track.quality_upgrade_available` (a real candidate exists), `track.quality_watched` (an active watchlist entry), `track.verified_lossless`, `track.has_verified_backup` (booleans); `track.effective_bit_depth` (number, measured only); `track.quality_profile_id` (picker `quality_profile`); `system.quality_searches_left` (number: Sonara Quality's searches left today), `system.backup_room_bytes` (bytes: room left under the backup quota; empty without one); over the trigger's candidate (`candidate_id`) `quality_candidate.eligible`, `quality_candidate.requires_approval`, `quality_candidate.lossless` (claimed) (booleans), `quality_candidate.source` (text).

Not offered, because Sonara doesn't store them: a dislike count or state (the dislike exists only as the `track.disliked` event).

**Expressions** see the same values: `system.free_bytes`, `system.data_free_bytes`, `system.download_queue`, `system.workers_online`, `system.available_providers`, `system.time_of_day`, `system.day_of_week`, `system.storage_free_bytes`, `system.quality_searches_left`, `system.backup_room_bytes` (computed once per step), and on entities:
- `trigger.track`: `id, title, artist, artists, album, album_id, genres, genre, subgenres, genre_family, moods, activities, languages, tags, version_types, duration, year, release_year, track_number, disc_number, explicit, composer, isrc, musicbrainz_recording_id, added_at, version_tags, bpm, key, camelot, energy, danceability, codec, bitrate, sample_rate, bit_depth, file_size, lossless, audio_quality, available, exists_locally, library {id, name}, library_root_id, is_version, original_exists, original_track_id, composition_id, composition_versions, relationship_confidence, related_available, has_music_video, has_duplicates, album_complete, playlist_ids, missing_metadata, fingerprint_confidence, metadata_confidence, play_count, skip_count, last_played, listened_time, favorite, rating, top_artist, storage_locations, cached, has_verified_replica, has_cloud_replica, has_optimized_variant, collection_ids, quality_tier, quality_tier_kind, quality_compliance, temporary_fallback, fallback_accepted, quality_upgrade_available, quality_monitoring, quality_watched, quality_profile_id, integrity_status, authenticity, verified_lossless, effective_bit_depth, has_verified_backup`;
- `trigger.album`: `id, title, artist, artist_id, year, release_date, album_type, label, compilation, total_tracks, track_count, complete, complete_source (`collections` or `tags`), has_artwork, genres, favorite, monitored`;
- `trigger.artist`: `id, name, sort_name, musicbrainz_id, has_artwork, track_count, album_count, followed, monitored, favorite, play_count`;
- `trigger.playlist`: `id, name, description, owner {id, name}, kind, smart, track_count, duration, visibility, collaborative, folder_id, created_at, updated_at` (only playlists the owner can open);
- `trigger.download` (`job_id`): `id, state, provider, media, title, artist, uploader, source_url, failure_kind, message, attempts, max_attempts, priority, progress, requested_by {id, name}, track_id, created_at, started_at, finished_at` (owners with `acquisition.request`);
- `trigger.device`: `id, name, type, client, client_version, last_active_at, online, active` (the owner's own devices);
- `trigger.subscription`: `id, name, provider, source_kind, source_url, mode, acquisition_mode, schedule, enabled, playlist_id, last_sync_at, last_success_at, last_error, entries` (the owner's own);
- `trigger.user`: `id, name, username`, plus `roles, permissions, active, created_at` for themselves, `users.manage` and system workflows;
- `trigger.library` (`root_id`): `id, name, read_only, managed, enabled, files, last_scan_completed_at, free_bytes, total_bytes`, plus `path` for system workflows and `library.manage`.
- `trigger.collection` (`collection_id`, Phase 35): `id, name, kind, kind_label, scope, state, owner_id, monitoring, acquisition_mode, monitored, origin, needs_review, profile_id, profile, artist_id, album_id, release_group_id, edition_id, eligible, satisfied, owned, playable, quality_ok, replicated, unverified, missing, excluded, completion, complete, replication, provisional, stats_at, preferred_edition_available, acquisition_room, acquisition_allowed` (collections the owner can see; counts `null` for people with content restrictions);
- `trigger.requirement` (`requirement_id`): `id, collection_id, kind, state, satisfaction, missing, owned, quality_ok, quality_state, title, artist, release, disc_number, position, duration, track_id, missing_recording_id, allowed_versions, substitution, playable, replicated, source, match_confidence, match_state`;
- `trigger.missing_recording` (`missing_recording_id`): `id, title, artist, release, status, priority, required_version, isrc, musicbrainz_recording_id, duration, candidate_confidence, candidates, track_id, download_job_id, deferred_reason, failure_kind, discovered_at, last_searched_at` (wanted by a collection the owner can see, or on their wishlist).
- `trigger.quality_candidate` (`candidate_id`, Phase 36): `id, track_id, state, source, provider, title, codec, lossless, bitrate_kbps (claimed until measured), eligible, requires_approval, tier_steps, rejected_permanently, created_at`; `trigger.quality_backup` (`backup_id`): `id, track_id, audio_file_id, state, protection, reason, location_name, size_bytes, original_tier, verify_ok, verified_at, retain_until, created_at` (no paths or keys); `trigger.quality_job` (`quality_job_id`): `id, kind, state, step, waiting_for, track_id, candidate_id, error, created_at, finished_at` (owners with `quality.use` who can see the track).

Entity values are read when first used and kept for the step. Entities never carry secrets (tokens, passwords, webhook addresses) or email addresses.

### Notifications

Flow notifications use the category `flow` ("Automations"). Their `data`: `kind` (`flow_approval` for approval requests, `flow` otherwise), `workflow_id`, `execution_id` (when about a run), `approval_id` (approvals), and `event: "suspended"` for suspensions.

### Settings group `flow` (`flow.manage` or `system.manage`)

`GET` / `PUT /settings/flow`: `{ "enabled": true, "suspended": false, "max_concurrent": 4, "max_depth": 3, "max_actions": 200, "max_minutes": 60, "max_runs_per_hour": 60, "chain_events": false, "max_loop_items": 500, "daily_acquisitions": 25, "history_days": 30 }`. `enabled` off: no trigger fires and no run starts (waiting runs stay waiting). `suspended` is the emergency stop: like off, and running executions stop as `cancelled` (reason `suspended`) after their current node; queued ones are cancelled. `max_concurrent` counts running executions (not waiting ones; test runs and sub-workflows aren't held back). `max_runs_per_hour`, `chain_events` and `daily_acquisitions` are per-workflow defaults; `max_actions`, `max_minutes`, `max_loop_items` and `max_depth` are limits. Finished runs are kept `history_days` days, failures twice as long.

## Sonara Collections (Phase 35; `collections.use`, shared and system collections: `collections.manage`)

Collections list what someone wants complete — an artist's discography, an album, a set of covers, a list they keep — and show what the library owns and what's missing. They never move, copy or delete media, and they never grant acquisition: requests go through the wishlist and the acquisition engine with their usual permissions (`acquisition.request`, `acquisition.approve`). Everything that acts on its own (monitoring, automatic acquisition, enrollment) is off until an administrator turns it on (settings group `collections`). API keys use `library:read` / `library:write` for `/collections` and `/collection-profiles`.

Parts of Phase 35 that aren't built yet answer **`501 not_supported`** (`details.feature`). Other codes:

| Code | Status | When |
|------|--------|------|
| `collections_disabled` | 409 | An administrator turned Collections off (`settings.collections.enabled`); existing collections stay readable. |
| `not_supported` | 501 | That part of Collections isn't built yet, or a module collection kind (`module:<id>:<key>`) before modules can declare one. |
| `conflict` | 409 | The per-person limit of collections (`details.limit`), changing an archived collection, an impossible state change, cancelling a finished job. |

Lists use cursor pagination (`{ items, next_cursor }`). Long operations answer **202** with `{ job }` (a collection job, below).

### Who may do what

- **Personal** collections: their owner only (nobody else sees them, managers included).
- **Shared** collections: the owner; people and roles they're shared with get `view` (read-only) or `edit` (collaborative; definition and requirements). `collections.manage` manages them.
- **System** collections (`owner_id` null): everyone with `collections.use` views them; `collections.manage` creates, changes and deletes them (audited).
- Monitoring, the acquisition mode, the profile, sharing, archiving and deleting need the owner or a manager (`access` `owner` or `manage`).

### Collections

- `GET /collections?scope=all|mine|personal|shared|system&state=current|active|paused|archived|all&kind=&q=&sort=name|updated|completion&limit=&cursor=` → `{ items: [Collection], next_cursor }`. `state=current` (default) is active and paused; `completion` sorts lowest first, not-applicable last.
- `POST /collections { kind, name, description?, scope?: personal | system, definition?, profile_id?, monitoring?, acquisition_mode?, artwork_url? }` → 201 Collection. `kind`: `artist`, `release`, `release_group`, `recording_set`, `version_set`, `video_set`, `dynamic`, `custom`; `definition` per kind (validated; 422 / 404 for ids that don't exist):
  - `artist`: `{ artist_id | musicbrainz_artist_id, release_types: [album, single, ep, broadcast, other, live, compilation, soundtrack, remix, …], include_appearances, include_unofficial }`
  - `release`: `{ album_id | edition_id }` · `release_group`: `{ release_group_id, preferred_edition_id?, edition_ids? }`
  - `version_set`: `{ version_types: [1-8 slugs], artist_id? | composition_id?, include_missing_originals }` · `video_set`: `{ video_kinds, artist_id? | album_id? }`
  - `dynamic`: `{ rules }` (a smart playlist rule tree) · `recording_set`: `{}` · `custom`: `{ notes? }`
- `GET /collections/{id}` → Collection: `{ id, kind, name, description, scope, owner_id, owner_name, access (owner | manage | edit | view), state, state_changed_at, definition, artist_id, album_id, release_group_id, edition_id, profile_id, monitoring, acquisition_mode, artwork_id, artwork_url, origin, needs_review, stats, refreshed_at, created_at, updated_at }`. `stats`: `{ eligible, satisfied, owned, playable, quality_ok, replicated, unverified, missing, excluded, completion (null: not applicable), provisional, extra, computed_at }`. Since Phase 36 `satisfied` equals `owned` (quality never makes an owned recording unsatisfied), `quality_ok` counts owned recordings at the profile's preferred quality, and `extra` carries `quality` (the coverage, as `quality_coverage` below), `quality_profile` and `quality_semantics` (2: counted with Sonara Quality's states).
- `PATCH /collections/{id} { name?, description?, definition?, artwork_url?, profile_id?, monitoring?, acquisition_mode? }` → Collection. Not on archived collections (409). Switching `profile_id` judges the owned recordings' quality again at once (Phase 36); editing a collection profile's settings is picked up by the next `collections.reconcile` pass.
- `DELETE /collections/{id}` → `{ id, name, requirements_removed, media_removed: 0 }`. The definition, its requirements and shares go; history stays; recordings, playlists, favorites and listening history are never touched.
- `POST /collections/{id}/pause`, `/resume`, `/archive`, `/restore` → Collection.
- `GET /collections/config` → `{ enabled, monitoring_enabled, auto_acquire_enabled, enrollment_enabled, max_collections_per_user }`.

### Requirements, statistics and catalog (identity)

Pages read only stored rows; no provider is called while a request is served. Catalog work (discographies, editions, tracklists) happens in collection scans and catalog refreshes, within the catalog request budget (settings `catalog_requests_per_run` / `catalog_requests_per_day`; MusicBrainz's one request per second is shared server-wide and catalog requests yield every other slot to interactive lookups).

**Requirements**
- `GET /collections/{id}/requirements?state=eligible|excluded|ignored&satisfaction=owned|owned_quality_fail|unverified|missing&quality=preferred|acceptable|temporary|below_minimum|unknown|upgrade_available|unavailable|review&q=&edition_id=&limit=&cursor=` (view) → `{ items: [Requirement], next_cursor }` in `sort_key` order. Requirement: `{ id, requirement_key, identity_key, kind (recording | edition_track | composition | video), title, artist_name, release_title, disc_number, position, length_ms, state, exclusion_reason, satisfaction, playable, replicated, source (catalog | rule | user | import | module | flow), edition_id, edition_track_id, composition_id, track ({ id, title, artists, album_id, album, duration_ms, available } or null), track_hidden (a restricted person may not see the track), match_id, missing_recording_id, priority_override, version_constraint, quality_constraint, chosen_track_id, satisfied_at, checked_at, quality_state, quality_label, upgrade_available }`. `quality_state` (owned, eligible requirements only; null otherwise): Sonara Quality's judgement of the recording's preferred present asset under the collection's quality profile — `preferred`, `acceptable`, `temporary` (a temporary fallback; one accepted permanently counts as acceptable), `below_quality`, `not_assessable` (a fact the profile needs is unknown, or nothing present to judge), `not_applicable` (no quality profile and no `quality_constraint`); `quality_label` says it in words. `owned_quality_fail` remains the satisfaction of an owned recording below the quality wanted: it is still owned. `upgrade_available` is true only when Sonara Quality found a real candidate for the recording. The `quality` filter (owned, eligible requirements): a state (`below_minimum` is `below_quality`), `unknown` (not assessed or not assessable), `upgrade_available`, `unavailable` (can't play now, or its file failed verification) and `review` (an upgrade candidate or a missing recording's candidate waits for review); 422 otherwise.
- `POST /collections/{id}/requirements { items: [{ track_id | external_recording_id | musicbrainz_recording_id | isrc | edition_track_id | composition_id (+ versions), title?, artist?, version_constraint?, quality_constraint? }] }` (edit) → 201 `{ added, requirement_ids }`. Keys that exist are left as they are. 404 for unknown ids, 422 for an item that names nothing usable or a malformed ISRC, 409 `max_requirements_per_collection` (details `maximum`, `value`), 409 for archived and rule-based (`dynamic`) collections.
- `DELETE /collections/{id}/requirements/{requirement_id}` (edit) → 204. Only requirements added by hand, an import, a module or a workflow; catalog and rule requirements answer 409 (exclude or ignore them instead, so a scan doesn't bring them back). Never touches media.
- `POST /collections/{id}/scan` (edit) → 202 `{ job }` (kind `scan`, deduplicated per collection). The job fetches what the collection's catalog lacks within the budget (an artist's discography never fetched, release groups' editions, the chosen editions' tracklists), rebuilds the requirements (stable keys: rows are updated in place), matches them, applies exclusion rules, re-checks satisfaction and recomputes the statistics; its `result` is `{ added, updated, kept, removed, provisional, capped, catalog_fetched }`. A rebuild that couldn't see the whole catalog never removes catalog requirements; the collection is marked provisional. Creating a collection or changing its definition queues a scan.
- What each kind requires: `artist` every recording of the artist's release groups of the chosen types once (a recording on a single and the album is one requirement), each group standing for the owned edition, else its standard official one; `release` every position of the album's edition (provisional positions from the album's own tags without a catalog tracklist; none for a multi-disc album whose tags may count per disc); `release_group` every position of the preferred edition and of each further edition monitored on its own; `version_set` owned recordings of the chosen version types (+ their originals with `include_missing_originals`); `video_set` a music video of the chosen kinds per owned recording; `dynamic` the owned recordings the rules match; `recording_set` / `custom` what is added.

**Statistics**
- `GET /collections/{id}/statistics` (view) → `{ ownership, satisfied, playable, quality, quality_coverage, quality_profile, originals, alternatives, videos, replication, unverified, missing, excluded, quality_fail, provisional, computed_at, storage: { owned_bytes, estimated_missing_bytes, estimated: true }, estimated_bytes, estimated: true, restricted }`; each measure is `{ eligible, satisfied, percent }` with `percent` null when nothing is eligible ("not applicable", never 100 %). Excluded and ignored requirements leave every denominator. Ownership counts a recording once however many files, replicas or collections it has; an owned recording whose file is unreachable stays owned (only `playable` drops). Quality never decides ownership (Phase 36): `satisfied` equals `ownership`, and a recording below the quality wanted stays owned and is counted in `quality_fail`. Sonara Quality judges the owned recordings against the collection's quality profile (its collection profile's `quality.profile_id` or `profile_key`, or a `collection` quality assignment; the legacy keys `lossless`, `min_bitrate_kbps` and `prefer_verified` are read as a fallback). `quality` is `{ eligible: recordings a profile applies to, satisfied: those at the preferred quality, percent }` (percent null: "Not applicable", no profile); `quality_coverage`: `{ applicable, preferred, acceptable, temporary, below_quality, not_assessable, not_applicable }` (acceptable and temporary fallbacks reported apart); `quality_profile`: `{ applicable, id, name, source (assignment | profile | official | legacy | null), legacy }`. A requirement's own `quality_constraint` (`lossless`, `min_bitrate_kbps`, `min_sample_rate_hz`, `min_bit_depth`, `formats`) can only lower its state. Estimated bitrates never decide a rule; an unknown fact makes the recording not assessable, not failing. Videos are a separate measure except in a `video_set`. Restricted people get counts of the music they may see, computed for them.

**Catalog**
- `GET /artists/{id}/discography?release_type=&ownership=owned|partial|missing&completion=complete|incomplete&year=&monitored=&limit=&cursor=` (`library.view`) → `{ artist: { id, name, musicbrainz_id }, items: [Release], next_cursor, refreshed_at, provisional, catalog_known, categories: { <category>: count }, total }`, oldest first. `release_type` is a category: `studio`, `single`, `ep`, `live`, `compilation`, `soundtrack`, `collaboration`, `appearance`, `re_recording`, `remix`, `other` (422 otherwise). Release: `{ release_group_id, edition_id, album_id, title, artwork_url, release_date, year, category, primary_type, secondary_types, edition: { label, kinds, status, country, catalog_state } | null, editions, owned_editions, expected, owned, missing, unverified, playable, quality_fail, completion, provisional, computed, monitored, monitored_release, external (not in the library), availability (available | partly_unavailable | null), quality (meets | below_quality | upgrade_available | null), upcoming }`. `quality` comes from Sonara Quality's assessment of the album's recordings under their own profiles: `upgrade_available` when a real candidate exists for one, `below_quality` when one is below its minimum or an unaccepted temporary fallback, `meets` only when every recording is assessed preferred or acceptable; null while anything is unknown, unassessed or without a profile. An owned album that is an edition of a known release group is listed once, as its group.
- `GET /albums/{id}/completeness` (`library.view`) → `{ album_id, title, edition, expected, owned, missing, unverified, playable, quality_fail, replicated, completion, provisional, computed, catalog_state, issues: [{ kind, count, items }], tracks: [Position], extra_tracks, can_fetch, computed_at }`. The album is compared with the tracklist of the edition it is, never with another edition's or with `albums.total_tracks` alone: without a catalog tracklist the expectation comes from the tags (`provisional`), and is unknown (`expected` null) for a multi-disc album. Issue kinds: `missing_track`, `missing_disc`, `missing_bonus`, `wrong_number`, `wrong_disc`, `duplicate`, `wrong_version`, `wrong_release`, `unavailable`, `unverified`, `quality`. Position: `{ disc_number, position, title, length_ms, is_bonus, identity_key, edition_track_id, isrc, musicbrainz_recording_id, satisfaction, track_id, track, playable, match: { id, state, confidence, method, reviewed } | null, candidate_track_id, issues }`. Reading never writes (an album without an edition is evaluated from its tags).
- `GET /albums/{id}/missing` (`library.view`) → `{ items: [Position] }`: positions no owned recording satisfies (`missing`) or whose candidate waits for review (`unverified`).
- `POST /albums/{id}/completeness/refresh` (`collections.use`) → 202 `{ job }` (kind `scan`, no collection): links the album to its edition, fetches the tracklist when a provider knows the edition (its MusicBrainz release id, a barcode-matched catalog edition), within the budget, and recomputes. 409 `collections_disabled` when Collections is off.
- `GET /albums/{id}/editions` (`library.view`) → `{ album_id, release_group_id, edition_id, editions: [Edition + this_album], comparison: Comparison | null, more }` (the first six editions compared).
- `GET /release-editions/compare?ids=<2-6 edition ids of one group>` (`library.view`) → Comparison `{ editions: [Edition + extra_discs, different_order, exclusive], recordings: [{ key, title, length_ms, in: [{ disc_number, position, bonus, state } | null per edition], owned, track_id, shared, exclusive_to, bonus, alternate_mastering, missing }], summary: { shared, exclusive, bonus, alternate_masterings, owned, missing } }`. 422 for fewer than two, more than six or editions of several groups.
- `GET /release-groups/{id}` (`library.view`) → `{ id, title, artist_id, artist_name, primary_type, secondary_types, first_release_date, category, musicbrainz_release_group_id, refreshed_at, upcoming, editions: [Edition], default_edition_id, preferred_edition_id, collection_id }`.
- `GET /release-editions/{id}` (`library.view`) → Edition `{ id, release_group_id, album_id, title, artist_name, edition_label, edition_kinds, status, country, release_date, barcode, disc_count, track_count, artwork_url, musicbrainz_release_id, catalog_state (complete | partial | provisional | error), refreshed_at, providers, stats }` with `tracks: [Position]` and `issues`.
- `GET /library/album-completeness?state=incomplete|complete|unknown|all&q=&sort=completion|title&limit=&cursor=` (`library.view`) → `{ items: [{ album_id, title, artist: { id, name }, artwork_url, year, edition_id, edition_label, catalog_state, expected, owned, missing, unverified, playable, quality_fail, completion, provisional, computed, computed_at }], next_cursor, pending, restricted, totals: { complete, incomplete, unknown } | null }` from the stored edition statistics; `pending` counts owned albums not evaluated yet.
- `POST /library/album-completeness/check` (`collections.use`) → 202 `{ job }` (kind `scan`, key `scan:albums`): evaluates every owned album (links editions, computes statistics; no provider requests). The scheduled reconcile evaluates a bounded batch each run as well.

**Recording matches** (§51.10)
- States: `verified` (an identifier — MusicBrainz recording or release-track id, ISRC, the provider's track id — or a person), `high_confidence` (the automatic band corroborated by a matching length or the same disc and position on the owned edition), `review` (automatic band without corroboration), `possible`, `conflicting` (one track that would be two positions of an edition), `rejected`. Verified and high-confidence matches own a recording; the others leave it `unverified`. Title similarity alone never verifies; covers, remixes, live and other versions never stand in for a recording that isn't one.
- `GET /recording-matches?state=review|possible|conflicting&collection_id=&limit=&cursor=` (`metadata.edit`) → `{ items: [{ id, identity_key, state, confidence, method, evidence, origin, reviewed_at, expected: { title, artist, release, edition_id, disc_number, position, length_ms, isrc }, track, updated_at }], next_cursor }`, newest first.
- `POST /recording-matches/{id}/confirm` / `reject` (`metadata.edit`) → `{ id, state }`. Decisions are kept through every catalog refresh and rescan; a rejected pair is never proposed again. Nothing deletes media.
- `POST /recording-matches { identity_key, track_id, requirement_id? }` (`collections.use`) → 201 `{ id, state }`. People with `metadata.edit` or `collections.manage` make a `verified` match for every collection and album. Anyone else names a requirement of a collection they can edit: that requirement takes the track (for that collection only) and the match waits in `review` for a reviewer (`collection.review_required` kind `match`); without a requirement 403. 409 when a reviewer rejected that pair.

API keys reach `/release-groups`, `/release-editions` and `/recording-matches` with `library:read` / `library:write`.

### Monitoring and profiles

Following an artist **is** monitoring with a mode (one `followed_artists` row per person and artist; `/me/following` keeps working). Monitoring needs `collections.monitoring_enabled` (off by default: `409 conflict`, `details.reason` `monitoring_disabled`) and stays within `max_monitored_artists_per_user` / `max_monitored_releases_per_user` (`409 conflict`, `details.limit`). Nothing here deletes or moves media: stopping monitoring, unfollowing or deleting a profile keeps every recording.

**Modes** (`mode`): `manual` (gaps are listed; the catalog is refreshed only when you ask, nothing is requested by itself), `selected` (only releases you monitor one by one), `studio` (studio albums: album releases without secondary types), `existing` (releases dated on or before the day monitoring began), `future` (releases dated after it), `full` (existing and future), `completionist` (full, plus bonus tracks of every edition and alternative recordings), `custom` (your own toggles). Choosing a mode presets the toggles `existing`, `future`, `alternatives`, `videos` (and `release_types: ["album"]` for `studio`); a toggle that differs from the preset makes the mode `custom`. Release-level collections (`release_group`, `release`) accept `manual`, `selected`, `full`, `completionist`, `custom`; artist collections every mode but `selected`; other kinds `manual`, `full`, `completionist`, `custom` (422 otherwise).

**Inheritance**: each setting comes from the first level that sets it — the artist (or release) itself, its profile, your library defaults (`/me/collection-preferences`: `defaults` and `default_profile_id`), then the server (`collections.monitoring_defaults`). Every effective setting is `{ value, source, limited? }` with `source` `artist` | `release` | `profile` | `library` | `server` | `mode`; `limited` names the rule that lowered it (`acquisition_permission`: without `acquisition.request` ask/auto become `wishlist`; `auto_acquire_disabled`: auto becomes `ask` while the server's automatic acquisition is off, as acquisition itself lowers it; `manual_mode`: manual monitoring never goes beyond `suggest`).

- `GET /artists/{id}/monitoring` → `{ artist_id, name, followed, followed_artist_id, monitored, paused, monitoring_started_at, collection_id, profile: { id, name, official_key, needs_review } | null, settings: { mode, release_types, existing, future, alternatives, videos, acquisition_mode, notify, refresh_interval_hours }, overrides, catalog: { identities: [{ provider, external_id, state, fetched_at, next_refresh_at, last_error, failures }], refreshed_at, release_groups, upcoming, can_refresh }, server: { monitoring_enabled, max_monitored_artists_per_user, monitored_artists } }`. `overrides` are the values set for this artist (the rest is inherited).
- `POST /artists/{id}/monitor { mode?, profile_id?, release_types?, existing?, future?, alternatives?, videos?, acquisition_mode?, notify? }` → the same shape. Follows the artist if needed, monitors it with an `artist` collection (its requirements and gaps; kept in sync with the effective settings; none for `selected`), schedules a catalog refresh and emits `artist.monitoring_enabled`. Fields left out are inherited. `release_types` are among `album`, `single`, `ep`, `broadcast`, `other`, `live`, `compilation`, `soundtrack`, `remix`, `dj_mix`, `mixtape`, `demo`, `spokenword`, `interview`, `audiobook`, `audio_drama`, `field_recording`. A profile that `needs_review` can't be used yet (409).
- `PATCH /artists/{id}/monitoring { …same fields }` → the same shape; `null` returns a field to its inherited value (`profile_id: null` unsets the profile). 409 when the artist isn't monitored.
- `DELETE /artists/{id}/monitor` → 204. Monitoring goes back to `disabled` (the follow stays), the artist collection is archived (restore it, or monitor again), `artist.monitoring_disabled` is emitted. Since Phase 37 following and monitoring are independent: unfollowing a monitored artist (`DELETE /me/following/{id}`) keeps monitoring it, and a row that is neither followed nor monitored goes. `GET /artists/{id}/monitoring` also answers `paused_reason` (`person` | `cap`).
- `POST /artists/{id}/refresh-discography` → 202 `{ job }` (kind `refresh`, one per artist while active): the artist's catalog is fetched within the catalog request budget (`catalog_requests_per_run`, `catalog_requests_per_day`). Works with monitoring off (it fills the Discography tab); 409 `details.reason` `no_catalog_identity` when Sonara knows no catalog id for the artist (no MusicBrainz id and no service id).
- `GET /albums/{id}/monitoring` → `{ album_id, title, monitored, collection_id, kind, release_group_id, preferred_edition_id, mode, acquisition_mode, state, settings: { mode, acquisition_mode, alternatives, videos, notify, refresh_interval_hours }, server: { monitoring_enabled, max_monitored_releases_per_user, monitored_releases } }`.
- `POST /albums/{id}/monitor { preferred_edition_id?, mode? (default selected), acquisition_mode?, profile_id? }` → 201 Collection: a `release_group` collection for the album's release group with the preferred edition (the album's own edition by default), or a `release` collection of the album when no release group is known yet. Monitoring the same release again updates (and restores) that collection.
- `DELETE /albums/{id}/monitor` → 204 (monitoring off, the collection archived); 404 when you don't monitor it.
- `GET /me/monitored-artists?limit=&cursor=` → `{ items: [{ followed_artist_id, artist_id, name, artwork_url, mode, acquisition_mode, release_types, existing, future, alternatives, videos, notify, profile: { id, name } | null, collection_id, completion, eligible, satisfied, monitoring_started_at, paused, refreshed_at, next_refresh_at, catalog_state: ok | pending | error | none }], next_cursor }` (by name).
- `GET /me/monitored-releases?limit=&cursor=` → `{ items: [{ collection_id, name, kind, album_id, release_group_id, edition_id, artist_id, artist_name, mode, acquisition_mode, state, profile_id, completion, eligible, satisfied, release_date, refreshed_at }], next_cursor }`.
- `GET /releases/upcoming?limit=&cursor=` → `{ items: [{ release_group_id, title, artist_id, artist_name, release_type, secondary_types, release_date, date_precision: year | month | day, artwork_url, editions, provider, announced: true }], next_cursor }`: releases still to come of the artists and releases you monitor, soonest first. Since Phase 37 this is Sonara Watch's upcoming query (`GET /watch/upcoming`): a day date from today on, a month or year date while that period isn't over and the release isn't out (after the dated releases of its period); cancelled and withdrawn releases and those your content restrictions hide are left out. Announced releases are placeholders, never available recordings.
- `GET /me/collection-preferences` → `{ digest_frequency: instant | daily | weekly | null (null: the server's default), effective_digest_frequency, events: [{ key, label, enabled }], defaults: { mode?, release_types?, existing?, future?, alternatives?, videos?, acquisition_mode?, notify? }, default_profile_id, enrollment: { enabled, favorites, min_plays, playlist_ids, min_albums, genres, mode, profile_id }, server: { enabled, monitoring_enabled, enrollment_enabled, auto_acquire_enabled, digest_frequency, refresh_interval_hours, max_collections_per_user, max_monitored_artists_per_user, max_monitored_releases_per_user, max_auto_acquisitions_per_user_day, max_auto_acquisitions_per_user_week, max_storage_gb, monitoring_defaults }, usage: { collections, monitored_artists, monitored_releases } }`. Event keys: `new_release`, `upcoming_release`, `missing_found`, `approval_required`, `acquisition_completed`, `acquisition_failed`, `album_completed`, `collection_completed`, `review_required`, `quota_reached`, `replication_completed`, `monitoring_started`, `monitoring_paused`, `provider_unavailable`.
- `PUT /me/collection-preferences { digest_frequency?, events?: { key: bool }, defaults?, default_profile_id?, enrollment? }` → the same shape (only the parts given change). Changing `defaults` or `default_profile_id` re-resolves your monitored artists. With the server's `digest_frequency` `off`, notifications are instant for everyone. Enrollment rules (all optional, off by default, and only while the server's `enrollment_enabled` is on): `favorites` (artists you added to your favorites), `min_plays` (your plays of the artist's tracks, 1–100000), `playlist_ids` (artists in your own playlists, ≤ 20), `min_albums` (albums by the artist in the library, 2–100), `genres` (≤ 20 genre names; artists with at least 3 tracks in one). The daily pass monitors at most 20 artists per person and run within `max_monitored_artists_per_user`, never an artist you stopped monitoring or unfollowed, with `mode` and `profile_id` (or your defaults). Workflows can monitor artists with Sonara Flow actions.
- `POST /collections/{id}/requirements/actions { requirement_ids (≤ 500), action: exclude | ignore | restore, reason? }` (`edit` access) → `{ items: [{ requirement_id, ok, state, message }] }`. A person's decision is kept: exclusion rules never change a requirement someone excluded, ignored or restored. Excluded and ignored requirements leave the completion denominator; restore brings them back.

**Exclusion rules** live in a collection's `definition.exclusions` (any kind) and in a profile's `settings.exclusions`: `{ presets: [live_recordings | live_albums | karaoke | instrumental | clean | explicit | radio_edits | remasters | re_recordings | commentary | interviews | regional_duplicates | unofficial | bootlegs | compilation_appearances | music_videos | alternative_language], artist_ids, release_group_ids, edition_ids, genres, tags, rules }` where `rules` is a condition tree (`{all|any|not}`, leaves `{ field, op, value }`, Flow's operators) over the fields `release_year`, `release_country`, `release_language`, `release_status`, `release_type`, `secondary_types`, `edition_kinds`, `duration_s`, `version`, `title`, `artist`, `bonus`, `media_kind`, `genre`, `tag`. Rules apply to catalog requirements (requirements added by hand, by an import or a workflow stay until a person excludes them); the monitoring mode adds its own (`existing`/`future` by release date against the day monitoring began, `studio` without secondary types, bonus tracks outside the preferred edition unless `completionist`, alternative recordings and videos only when turned on). `exclusion_reason` says why (`user`, `preset:<key>`, `artist`, `release`, `genre`, `tag`, `rule`, `mode:<what>`).

**Profiles** (`/collection-profiles`; system profiles need `collections.manage` to change, official ones are read-only):

- `GET /collection-profiles` → `{ items: [Profile] }`: official profiles first, then other system profiles, then yours. Profile: `{ id, name, description, scope, origin, official_key, official, needs_review, reviewed_at, editable, settings, used_by: { artists, collections }, created_at, updated_at }`.
- `GET /collection-profiles/options` → what the profile editor offers: `{ modes: [{ mode, label, description }], release_types, presets: [{ key, label }], fields: [{ id, label, type, ops, options? }], events: [{ key, label }], preferred_editions, versions: [{ slug, name }], limits: { max_acquisitions_per_week, max_storage_gb, min_confidence, refresh_interval_hours, max_versions_per_composition } }`.
- `POST /collection-profiles { name, description?, scope: personal | system, settings }` → 201 Profile. `PATCH /collection-profiles/{id} { name?, description?, settings?, reviewed?: true }` → Profile (`reviewed` clears `needs_review`). `DELETE` → 204 (artists and collections that used it keep monitoring with inherited settings).
- `settings` (every key optional): `mode` (not `disabled`), `release_types`, `excluded_release_types`, `existing`, `future`, `alternatives`, `videos`, `versions` (version type slugs to include, ≤ 16), `include_missing_originals`, `max_versions_per_composition`, `include_bonus_tracks`, `include_deluxe_editions`, `preferred_edition` (`original`, `standard`, `deluxe`, `remastered`, `any`), `preferred_language`, `quality: { profile_id, profile_key, lossless, min_bitrate_kbps, prefer_verified }` (`profile_id`: a Sonara Quality profile, a system one or one of the collection profile owner's own, 422 otherwise and not carried in exports; `profile_key`: a quality official's key; the other keys are the legacy rules, read when no quality profile applies; `prefer_verified` counts lossless as lossless only once analysis verified it. `preserve_masterings` is accepted and ignored: different masterings are always kept apart), `acquisition_mode`, `storage: { keep_local_original, replicate, location_id, prefer_efficient_formats, avoid_duplicates, cloud_variants }`, `max_acquisitions_per_week`, `max_storage_gb`, `min_confidence`, `refresh_interval_hours`, `notify`, `events: { key: bool }`, `exclusions`. 422 for unknown keys and for values beyond the server's limits (`max_auto_acquisitions_per_user_week`, `max_storage_gb`, `min_match_confidence`, `refresh_interval_hours`, `max_versions_per_composition`).
- `GET /collection-profiles/{id}/export` → `{ format: "sonara-collection-profile", format_version: 1, name, description, min_sonara, settings }`: no ids of this server (storage locations, artists, releases, editions), never credentials.
- `POST /collection-profiles/import { content, name? }` → 201 `{ profile: Profile, review: { needs_review: true, turned_off: [...], stripped: [...], limited: [...], ignored: [...] } }`: a personal profile marked for review, automatic acquisition at most `suggest`, replication off, server-specific ids stripped, values beyond the server's limits lowered, keys this server doesn't know ignored. Templates of kind `collection_profile` import the same way.
- `POST /collection-profiles/{id}/apply { artist_ids, album_ids, collection_ids, library }` → `{ items: [{ kind: artist | album | collection, id, ok, message }], library }`: monitors those artists and albums with the profile (or sets it where they're monitored), sets it on collections you manage, and with `library: true` makes it your library default.
- Official examples (`official_key`): `casual_listener`, `album_collector`, `audiophile`, `nightcore_enthusiast`, `completionist`, `cloud_streaming`, `minimal_storage`.

**Catalog refreshes and new releases**: one batched pass (`collections.catalog_refresh`, every 10 minutes while monitoring is on) refreshes each due artist identity once however many people monitor it (`external_catalog_references.next_refresh_at`; every `refresh_interval_hours`, or less often when every profile monitoring it asks for that; a profile can't ask for more often), and monitored release groups for new editions and tracklists, within the catalog request budget. The first refresh of an artist only records its existing discography; later ones announce new release groups (`release.discovered`, `artist.discography_updated`) and editions (`release.edition_discovered`), check each monitor's eligibility and exclusions, rebuild their collections' requirements, notify (category `collections`, event `new_release` or `upcoming_release`, grouped per artist and day) and apply the acquisition mode through the acquisition pipeline (`wishlist` and `ask` request the new missing recordings; `auto` is left to the limited `collections.acquire` pass). A failed provider keeps the last verified catalog and retries with backoff (1 h doubling up to 7 days); after three failures in a row the people monitoring the artist get `provider_unavailable`. Discover's "New Releases From Artists You Follow" reads these stored releases for artists whose catalog is fresh and asks the music service only for the others.

**Notifications and digests**: Collections notifications (category `collections`) arrive instantly or as one daily or weekly digest (`digest_frequency`; the server's default is `daily`). A digest counts what happened in your collections since the last one (missing recordings found, acquisitions, completions, replications) and opens `/collections`; nothing is sent when nothing happened. Notifications the digest doesn't count are always sent right away: a collection shared with you, milestones, approvals and reviews waiting, an automatic acquisition limit reached and a workflow's collection report. Since Phase 37 new and upcoming releases and monitoring started, paused or unavailable belong to Sonara Watch's digest (category `watch`, `GET /watch/digest`); Collections notifications about them are sent at once.

### Missing recordings and acquisition

A missing recording is one per expected recording (its identity), shared by every collection and person that wants it, so it's requested once. Requests go through the wishlist and the acquisition engine with their usual rules (authorized sources only, approvals, one download per source, Discover's storage quota for automatic requests); acquisitions keep their own verified import (they don't pass through the Inbox). A recording counts as found only when the track that arrived **is** it: the same MusicBrainz recording id or ISRC, a verified recording match, or Sonara's matching score at the automatic threshold with the version veto (a cover, remix, nightcore or other version never stands in for an original; a wanted version must be that version). Otherwise a person decides (status `review`). A failed or cancelled download never resolves anything. An owned recording on an unreachable disk is still owned: nothing is acquired again for it. Imports resolve what they verifiably are right away (downloads, the Inbox) and every ten minutes (scans and identity changes, `tracks.collections_checked_at`).

- `GET /library/missing-recordings?status=open|all|<status>[,<status>…]&collection_id=&q=&sort=priority|discovered|title&limit=&cursor=` → `{ items: [MissingRecording], next_cursor }` for collections you can see and your own wishlist. MissingRecording: `{ id, identity_key, title, artist_name, release_title, length_ms, isrc, musicbrainz_recording_id, required_version, quality_constraint, status, priority, priority_score, priority_override, candidate_confidence, candidates, authorized_candidates, discovered_at, discovery_source, last_searched_at, search_count, next_retry_at, deferred_reason, failure, decision, decided_at, download_job: { id, state, message, progress, failure_kind, created_at, finished_at } | null, resolved_track_id, resolved_at, collections: [{ id, name }] (≤ 5), collections_count }`. `status` is one of `missing`, `searching`, `candidate_found`, `review`, `awaiting_approval`, `wishlisted`, `queued`, `acquiring`, `processing`, `verifying`, `completed`, `unavailable` (three searches found no usable authorized source), `temporarily_unavailable` (a service couldn't be searched), `failed` (the download failed; retried later), `ignored`, `excluded` (every collection that wanted it excluded it); `open` is all but `completed`, `ignored`, `excluded`. `priority` is the override when set, else the score.
- `GET /library/missing-recordings/counts?collection_id=` → `{ <each status>: n, open, total, deferred }`.
- `GET /library/missing-recordings/history?collection_id=&limit=&cursor=` → `{ items: [{ id, action (acquisition_requested | recording_acquired | acquisition_failed | duplicate_avoided), collection_id, collection_name, title, artist, missing_recording_id, job_id, track_id, reason, automatic, verified, count, actor, at, updated_at }], next_cursor }` (kept in the collection history, so it outlives a cleared downloads list).
- `GET /library/missing-recordings/{id}` → MissingRecording plus `source_candidates` (`[{ url, provider, provider_name, title, artist, channel, duration_s, score, authorized, note, claims, fits, rejected }]`; `claims` as on wishlist entries), `matches` (recording matches for its identity), `wishlist` (your entries), `missing_originals` (Phase 33 records about it, linked, never copied), `decided_by`, `priority_factors` (`[{ factor, points }]`; factors read from listening data only when they're your own), `policies` (`[{ collection_id, name, mode, source }]`: the acquisition mode that applies and which layer decided — `collection`, `profile`, `versions`, `server`, `permissions`, `state`) and `can` (`{ acquire, approve, decide }`).
- `PATCH /library/missing-recordings/{id} { priority_override: -100..100 | null }`: the recording's own override when you may decide for everyone who wants it (a collection or acquisition manager, or you can edit every collection that wants it and nobody else's wishlist has it); otherwise it orders your own collections' requests only.
- `POST /library/missing-recordings/{id}/{action}` → `{ id, status, message, outcome, job_id }`, and `POST /library/missing-recordings/actions { ids (≤ 100; search ≤ 20), action }` → `{ items: [{ id, ok, status, message }] }` (each on its own). Actions:
  - `search`: search the authorized acquisition providers now (not twice in ten minutes; at most 30 searches an hour each; `429 rate_limited`).
  - `acquire`: with `acquisition.request` a download is requested (approval per the acquisition settings, or your collection's `ask` mode); without it the recording goes on your wishlist. `outcome`: `requested`, `awaiting_approval`, `wishlisted`, `already_owned`, `duplicate_avoided` (a download for it is already on its way), `review` (the best source isn't close enough: a person checks it), `no_source`. With a quality profile for the collection (Phase 36), Sonara Quality chooses among the sources from what they claim (`candidates.select_for_acquisition`): the preferred or a permanently acceptable quality is requested; a temporary fallback the profile allows is requested and, once it arrives, goes on Quality's upgrade watchlist; "ask before a fallback" (or sources whose quality can't be told) gives `review` with the source it would take, and approving it takes that source as a temporary fallback; when nothing qualifies the answer is `no_source` with Quality's reason and the requirement stays unresolved. Without a quality profile the best match is requested, as before.
  - `approve`: a download awaiting approval (`acquisition.approve`), a downloaded recording Sonara couldn't verify (accepted as the one wanted), or a source that wasn't close enough (then requested).
  - `reject`: the same three; the source is never requested again for it, a downloaded recording stays in the library (it just doesn't count), and automatic passes leave it alone for a week.
  - `ignore`, `restore`: stop looking for it / look again (deciding for everyone, as for the override); `wishlist`: put it on your wishlist (`library.stream`).
- `GET /collections/{id}/missing` (the same list for one collection).
- `POST /collections/{id}/preview { requirement_ids?, include_replication }` → 202 `{ job }`: a `preview` job. The same rules return the same job. Once `ready`, `result`: `{ estimated: true, expected: { artists, releases, recordings }, existing, quality_upgrades, missing, excluded, unverified, duplicates_avoided: { total, same_recording, already_requested, already_owned }, to_acquire, ignored, storage: { estimated, basis (acquired | library | default), bytes_per_recording, local_bytes, cloud_bytes, acquisition_bytes, replication_bytes, replication_locations, acquisition_seconds, replication_seconds }, cost: { estimated, notice, locations, totals: [{ currency, one_time, storage_per_month }], not_priced }, quotas: [{ key, label, value, maximum, minimum?, unit, applies_to, blocks }], unavailable: { count, items }, policies: { mode, source, collection_mode, monitoring, profile, auto_acquire_enabled, requester_can_request, require_approval, authorized_sources_only, quality_known_before_download: false }, needs_confirmation, thresholds, missing_items, computed_at }`. Sizes come from the average bitrate of what Sonara acquired before (or of the library, or 160 kbps) and costs from the prices entered for storage locations: estimates, never a provider's bill.
- `POST /collection-jobs/{id}/confirm` → 202 `{ job }` (the `complete` job). `409` with `details.reason` `preview_expired` (not ready, or a day old), `preview_stale` (the collection's definition, profile, modes or exclusions changed since: preview again), `preview_used`.
- `POST /collections/{id}/complete { preview_job_id?, requirement_ids? }` → 202 `{ job }` (`complete`, one per collection at a time): asks for each missing recording in priority order as you, through the collection's mode (`wishlist`: wishlist entries; `ask`: downloads wait for approval; otherwise your own permission decides). `409` `preview_required` above `confirm_over_requirements` recordings or `confirm_over_gb` estimated (with `missing`, `estimated_bytes` and the thresholds), `nothing_missing`, or an archived collection. Its result: `{ total, requested, awaiting_approval, wishlisted, already_owned, duplicates_avoided, deferred, review, unavailable, failed, errors }`.
- Automatic acquisition (the `collections.acquire` pass, every 15 minutes while `auto_acquire_enabled` is on) asks for recordings of active, monitored collections (monitoring not `disabled` or `manual`) whose mode isn't `disabled`, highest priority first with the three longest-waiting first of all (so nothing is starved), at most 10 provider searches a run. The mode that applies is the collection's, made stricter by its profile's `acquisition_mode`, by the owner's Discover policy for other versions (and its daily and weekly limits, plus `max_versions_per_composition`), by the server switch (`auto` becomes `ask` while it's off) and by the owner's permissions (no `acquisition.request`: wishlist). The limiter: automatic acquisitions per server and person per day and week (counting Collections', Sonara Flow's and Discover's together), a profile's `max_acquisitions` a week per collection, `max_concurrent_acquisitions`, `max_storage_gb` (present audio Collections acquired; replicas and variants don't count) and a profile's `max_storage_gb`, `min_free_space_gb` / `min_cloud_free_gb` where acquisitions go, Sonara Storage's budget, and Discover's storage quota. A limit that's reached parks the recording (`deferred_reason`, `next_retry_at`; `collection.quota_reached` and a notification once a day) and a run that meets a server-wide limit stops before it searches anything. While automatic acquisition is on, Sonara Flow's and Discover's automatic requests are refused (`409`, `details.reason` `limit`) when the server's or the person's count is used up. Automatic downloads are capped at `max_download_mbps` (yt-dlp sources).
- `GET /collections/review?kind=match|candidate|approval|import&limit=&cursor=` → `{ items: [{ kind, id, collection_id, collection_name, title, detail, created_at, actions, link, … }], next_cursor }` (without `kind`: the newest of each kind, one page); `GET /collections/review/counts` → `{ match, candidate, approval, import, total }`. `match`: possible, conflicting or to-review recording matches for what collections you can see expect (deciding: `metadata.edit`, at `/recording-matches`); `candidate`: missing recordings in `review`; `approval`: downloads for collections that wait for approval (`acquisition.approve` decides); `import`: imported collections and profiles to review. Downloads, version review and Flow approvals keep their own pages.

### Storage, sharing, history and the rest

- `POST /collections/{id}/replicate { location_id, options }` (`storage.manage`; `manage` access) → 202 `{ job_id, kind: "storage_replication", name, state, items_total, items_done, bytes_total, schedule_at, created_at, location_id, estimate, url, starts: "after_review" }`: a Sonara Storage replication job (selection `{ kind: "collections", ids: [id] }`, `origin.collection_id`) of the collection's **owned recordings** (the tracks satisfying its eligible requirements). It's estimated first (items, size, estimated cost with the cost notice, destination room) and waits in `ready` until the person starts it (`POST /storage/replications/{id}/start`, Settings → Storage → Replications); every storage safeguard applies (quotas, budgets, transfer windows and pauses, concurrency), and a recording in several collections, or already on the destination, is copied once. `options`: `role` (`replica` default, `backup`, `secondary`), `media` (`audio` default, `video`, `both`), `variants` (bool: the stored streaming variants too), `lossless_only` (bool), `defer` (`now`, `billing_period`, or an ISO time: when it may start). `403` without `storage.manage` (an administrator can add a storage rule with the `collection` field instead), `404` for an unknown location, `409` for an archived collection or `collections_disabled`, `422` for bad options.
- `GET /collections/{id}/replication` (`view`) → `{ owned, replicated, cloud, percent, by_location: [{ location: { id, name, tier, remote }, replicated, percent }], jobs: [replication job, as above, newest 5] }`: replication completeness, kept apart from ownership. `owned` counts the collection's owned recordings, `replicated` those whose file has a present copy on another location that passed its last check, `cloud` those with such a copy on a remote (non-local) provider; `percent` is `replicated / owned` (`null` when nothing is owned: not applicable). Copies never make anything owned, and an unreachable copy never makes it missing. `collection_requirements.replicated` follows the copies after every storage replication or migration job; a collection whose owned recordings all got a verified copy fires `collection.threshold_reached` (`measure: "replication"`, `value: 100`, `threshold: 100`) and records `replication_completed` in its history.
- Storage rules (`/storage/rules`) take three Collections fields: `collection` (enum; system and shared collections — personal ones are private, replicate those from their page), `album_complete` and `monitored_artist` (booleans). So "copy this collection's new recordings to R2" is a `replicate` rule with `schedule: on_import` and `{ field: "collection", op: "eq", value: <id> }`; "keep completed albums on two providers" two rules with `album_complete`.
- Collection-level playback preference (§51.34) is a data change on the members' copies (`preferred_for_streaming`, the same as "Switch storage provider"), done by the Flow action "Prefer a storage location for a collection"; the stream handler never looks collections up.

#### Overview, widgets and pins (Phase 35 B5)

- `GET /collections/overview` → `{ counts, scopes, recently_completed, recently_discovered, active_jobs, milestones, widgets, pinned, generated_at }`. `counts`: `{ collections, monitored_artists, monitored_releases, complete_albums, incomplete_albums, provisional_albums, restricted, missing_recordings, missing_originals, missing_videos, pending_acquisitions, awaiting_review, temporarily_unavailable, temporarily_unavailable_sources, collection_jobs }`. `scopes` says which numbers are about the collections you can see (`yours`) and which are library-wide (`library`: complete/incomplete albums from the stored album statistics, missing originals). Album numbers are `null` with `restricted: true` for people with content restrictions (stored aggregates can't respect them). `missing_recordings` / `awaiting_review` are `null` while the acquisition part isn't available. `recently_completed`: verified completions of the last 30 days; `recently_discovered`: release groups of artists you follow added to the catalog in the last 30 days (`upcoming` when the date is in the future). `widgets` is your dashboard layout.
- Widgets are the workspace panel `collections_dashboard`: `PUT /me/workspace/panels/collections_dashboard { widgets?: [counters, recently_completed, recently_discovered, active_jobs, milestones] (order), hidden?: [...] }` (422 for unknown widgets).
- Pins: the Collections page is `page:collections`; one collection is `collection:<uuid>` (`PUT /me/library/items?key=collection:<uuid>` adds it to Your Library, `PUT /me/library/pins?key=…` pins it; 404 for a collection you can't see). Library entries of kind `collection` open `/collections/<id>`.

#### Sharing

- `GET /collections/{id}/shares` (owner or manager) → `{ items: [{ user_id, role, name, access: view | edit, can_use }] }` (`can_use` false: that person lacks `collections.use` and can't open it yet).
- `PUT /collections/{id}/shares { shares: [{ user_id | role, access: view | edit }] }` (at most 100) replaces the shares and answers the same list. A personal collection with shares becomes `shared`; without shares, `personal` again. 409 for system collections (managers manage them) and archived ones; 404 for unknown people or roles; 400 when a share names both or neither; demo guests are refused (`public_sharing`). People named in a new share are notified (category `collections`). Sharing passes the definition and the library-wide state of its recordings — never media, the owner's listening data, priorities or decisions.

#### History and milestones

- `GET /collections/{id}/history?action=&action=&limit=&cursor=` → `{ items: [{ id, collection_id, action, label, verified, count, details, actor: { id, name } | null, created_at, updated_at }], next_cursor }`, newest first. `count` > 1: a burst of the same action merged. `details` holds ids, names and counts only. History is kept `history_days` (settings, default 365; rows a milestone refers to stay) and outlives a deleted collection.
- `GET /collections/milestones` → `{ items: [{ code, title, description, achieved_at, collection_id, name, details, ongoing }] }`, newest first. Codes: `first_completed_album`, `first_completed_discography`, `tenth_completed_album`, `hundredth_acquired_recording`, `first_completed_soundtrack`, `largest_completed_collection` (a personal best, moved when a bigger collection completes), `first_fully_replicated_collection` — all from verified history rows only — and `longest_monitored_artist` (`ongoing: true`, from your follows with monitoring on; `details.days`). Reaching one sends a notification. Wording is about collecting, never listening.

#### Listening modes

- `GET /collections/{id}/listen?mode=in_order|album_marathon|discography_journey|evolution|original_and_cover|version_explorer|newly_completed|rediscover&limit=` (1–2000, default 500) → `{ mode, label, description, tracks: [Track], total, truncated, skipped_unavailable, message, context: { type: "collection", id, name } }`. Only owned recordings that satisfy an eligible requirement (`owned` or `owned_quality_fail`; not unverified matches, not excluded) and that can play now (`available`, and with remote storage not archived or unreachable; those are counted in `skipped_unavailable`); content restrictions apply. External references never appear. Album marathon: complete releases only (an edition whose eligible requirements are all owned, or an album the library statistics call complete), in release order. Discography journey: oldest release first. Evolution: up to three per release (your most played first), oldest first. Original and cover / version explorer: each song's original followed by playable covers / other versions from the library. Newly completed: the whole collection when it was completed in the last 30 days, else what joined it in the last 30 days, newest first. Rediscover: your least-played first. `message` explains an empty list. Play the tracks with queue context `{ type: "collection", id }`; streaming, routing and allowances are the normal player's. 422 for an unknown mode.

#### Matrix

- `GET /collections/{id}/matrix?release_type=&status=complete|incomplete&limit=1-100&cursor=` → `{ rows, next_cursor, total_rows, columns, release_types, states, statuses }`. A row is an edition (or, for requirements without one, a release title): `{ id, edition_id, title, artist, edition_label, release_date, release_types, album_id, release_group_id, catalog_state, requirements, eligible, owned, excluded, complete, completion, truncated, cells }`, in release order. A cell is a requirement: `{ requirement_id, label ("2" or "2-5"), disc, position, title, artist, state, state_label, satisfaction, requirement_state, exclusion_reason, playable, track_id, missing_recording_id, missing_status, length_ms, kind }`. `state`: `owned` (owned and available), `missing`, `awaiting_acquisition` (its missing recording is being searched, wishlisted, queued, acquired or awaits approval), `review` (an unverified match or a candidate to review), `excluded` (excluded or ignored), `temporarily_unavailable` (owned, can't play now), `below_quality` (owned, below the quality wanted), `upgrade_available` (owned, and Sonara Quality found a real better candidate), `not_available` (owned but hidden from you by content restrictions); `states` maps each to words (never colour alone). A cell also carries `quality_state` (as a requirement's). At most 400 cells per row (`truncated`).

#### Missing music videos

- `GET /collections/videos?state=missing|suggested|no_copy|all&kind=&kind=&collection_id=&artist_id=&q=&limit=&cursor=` → `{ items: [{ track_id, title, artist, album, album_id, state (missing | suggested | no_copy | complete), confirmed: [{ video_id, title, kind, kind_label, status, source_kind, official, local_copy }], suggested }], next_cursor }`, sorted by title. `missing`: no confirmed video of the kinds (`official`, `lyric`, `live`, `acoustic`, `visualizer`, `user`, `alternate`; any kind when none given; a video collection's own kinds with its `collection_id`); `suggested`: only suggestions waiting in Music video review; `no_copy`: a confirmed YouTube video without a local copy. Scope: the library, an artist, or a collection's owned recordings (a video collection's artist or album). Content restrictions apply.
- `GET /collections/videos/summary?kind=&collection_id=&artist_id=` → `{ kinds, all_kinds, counts: { recordings, with_video, missing, suggested, no_local_copy }, percent, auto_acquire, limits: { enabled, quota_bytes, used_bytes, downloaded_bytes, collections_cap_bytes }, can_download }`. Video completeness is its own measure: it never changes audio completeness unless the collection asks for videos (`video_set`).
- `POST /collections/videos/{video_id}/download` (`acquisition.request` and `collections.use`) → 202 `{ job_id, state, created }`: a local copy through the video system (authorized sources only). 409 `not_confirmed` unless the video is confirmed for a recording; 409 with `details.reason: video_limit_reached` when the video quota (`videos.quota_gb`) or Collections' cap for downloaded videos (`collections.max_video_storage_gb`, `details.limit`) is reached. Bandwidth allowances for video apply as for any video download.

#### Import and export

- `GET /collections/{id}/export?format=json|csv&public=true|false` → a collection file (`Content-Disposition` names it `<name> <date>.sonara-collection.json`) or CSV. The file: `{ format: "sonara-collection", format_version: 1, name, description, kind, definition, subject: { artist, album, release_group, edition, editions, composition }, artwork_url, profile: { name, official_key }, monitoring, acquisition_mode, scope, requirements: [{ kind, title, artist, release, disc_number, position, length_ms, isrc, musicbrainz_recording_id, musicbrainz_release_id, provider_ids: { <service>: <id> }, versions, version_constraint, quality_constraint, state, exclusion_reason, source }], public, exported_at, sonara_version, needs_setup? }`. Subjects are named by name and public catalog ids (MusicBrainz ids, barcodes); smart-playlist rules name genres, moods and tags by slug, artists and albums by name and MusicBrainz id (`{ "value": { "ref": {…} } }`). A public export (default) leaves out this server's ids, the owner, shares, history and decisions; `public=false` (owner or manager; 403 otherwise) also keeps this server's ids (`definition`, requirements' `track_id`) for a backup here. Never file paths, storage keys, signed URLs or credentials (an artwork address that looks signed is dropped). CSV columns: `title, artist, album, duration_ms, isrc, musicbrainz_recording_id, disc, position, kind, state, exclusion_reason, provider_ids` (`service:id;…`).
- `POST /collections/import { content | text (+ filename) | url, name? }` → 201 `{ collection, review }` (exactly one source; 422 otherwise). `content`: a collection file (413 above 4 MB, 422 when this server can't read it: another format, a newer `format_version`, invalid fields). `text`: a playlist file — CSV (Exportify, generic, or this API's CSV), M3U/M3U8, plain text (`Artist - Title` lines), a Spotify or Sonara playlist export, or a collection file — becomes a recording set. `url` (`imports.create`): a service's playlist or album through the existing importers (errors as `/integrations/resolve`). The collection is created **paused**, with monitoring and acquisition off and `needs_review: true` (`origin: import`); a system file becomes personal unless you have `collections.manage`. Subjects are found by their local id (backups made here) or MusicBrainz id; one that isn't here never widens the collection: an album, release, video set or rule set that can't be found becomes a recording set of the file's recordings (`review.kind_changed`, `review.notes`). Requirements: by MusicBrainz recording id or ISRC, else as an external recording (a service's id kept as an identifier, else the exact title and artist); never a library track chosen by title alone — the matching engine verifies what the library has. Lists above 300 recordings are added by an `import` job (`review.requirements.job_id`). `review`: `{ format, kind, kind_in_file, kind_changed, scope, scope_changed, state, needs_review, notes, automation: { monitoring_in_file, acquisition_mode_in_file, monitoring, acquisition_mode }, requirements: { in_file, added, skipped, with_identifiers, exclusions_in_file, exclusions_applied, pending, job_id? }, catalog_exclusions }`. Imports emit `collection.review_required` (`kind: import`). Template kind `collection` uses the same file and review (`origin: template`).

#### Lifecycle and media cleanup

- Archiving or deleting a collection cancels its active collection jobs and its pending downloads (`queued`, `awaiting_approval`) that nothing else waits for (a wishlist entry, another collection's requirement, a target playlist); recordings, playlists, favorites and listening history stay.
- `POST /collections/{id}/cleanup-preview` (owner or manager) → 202 `{ job }` (kind `cleanup_preview`; deduplicated per collection). When it's `ready` (for 24 hours), `result`: `{ total, removable, protected, removable_bytes, counts: { other_collections, playlists, favorites, storage_policy, replica, backup, read_only, no_files }, labels, items: [{ track_id, title, artist, reasons, removable, size_bytes }], truncated, notice }`. A recording is protected when another collection wants it, it's in a playlist, someone liked it, an enabled storage routing rule matches it, it has a verified copy or a backup on another location, all its files are in read-only libraries, or it has no file. Nothing is removed by a preview.
- `POST /collections/{id}/cleanup { preview_job_id, track_ids, confirm: true }` (owner or manager **and** `library.manage`) → `{ moved, files, bytes, skipped: [{ track_id, reasons }], track_ids, where, restorable: true }`. Only recordings the preview listed as removable (422 otherwise), checked again now (anything referenced since is skipped). Their files move to the duplicates backup folder (Duplicate review → Backed-up files, restorable; remote libraries: a verified copy first), a scan of their library is requested, and the library removes the recordings after its usual grace period. Never deletes, never touches read-only libraries, never runs on its own (unmonitoring an artist never removes media). 409 for an expired or used preview. More than 200 recordings run as a `cleanup` job (`{ job }`). Audited (`collections.cleanup`).
- Job kind `report` (Flow's weekly collection report): `{ collection_id, name, days, statistics, activity: { <action>: count } }` for the last `params.days` (default 7).

#### Rewind

- `GET /rewind/{period}` reports gain `collection_insights` (apart from the listening `cards`): `collection_albums_completed { count, examples }`, `collection_artists_monitored { count }`, `collection_recordings_acquired { count }`, `collection_largest_completed { name, recordings }`, `collection_top_artist { artist, recordings }`, `collection_top_genre { genre, recordings }`, `collection_alternative_type { slug, name, recordings }`, `collection_duplicates_avoided { count }`, `collection_growth { months: [{ month, recordings }], total }`, `collection_new_favorites { count, tracks }` — each only with real data from your own collections in the period (verified completions and acquisitions, requirements satisfied then). `preferences.rewind.hidden_cards` also turns these off one by one; share cards leave them out unless you add them.

#### Smart playlists

- `GET /smart-playlists/templates` gains the collection templates of §51.28 (`collections: true`) whose rule fields exist on this server: Original Recordings, Favorite Artists' Discographies (new field `artist_liked`, "Artist you liked", personal), Newly Released Music, Alternative Versions Collection, and — with the collection rule fields — Recently Completed Albums, Almost Complete Albums, Recently Acquired Missing Songs, Complete Soundtracks, Available Cloud Collection. "Exclusive Bonus Tracks" is offered only once a bonus-track rule field exists (none yet), and "Available Offline Collection" isn't offered: offline copies live on each device, not on the server.
- Smart playlist rule fields over Collections (`GET /smart-playlists/fields`): `collection` ("In collection": `eq` / `ne` a collection id — an owned recording that satisfies an eligible requirement of it; `not_empty` / `empty` — of any / none of the collections the playlist's owner can see; someone else's private collection never matches), `album_completion` (number, 0–100, from stored album completeness), `album_complete` (bool), `album_type` (`album`, `single`, `ep`, `compilation`, `live`, `soundtrack`, `remix`, `other`), `cloud_replica` (bool: a verified copy on a remote location) and `artist_liked` (bool, personal).

### Collection jobs

`GET /collections/{id}/jobs` (newest 20), `GET /collection-jobs/{id}`, `POST /collection-jobs/{id}/cancel` → Job: `{ id, kind (scan | refresh | preview | complete | replicate | report | import | export | cleanup_preview | cleanup | reconcile), collection_id, state (queued | running | ready | completed | failed | cancelled), progress, params, result, error, expires_at, created_at, started_at, finished_at }`. Asking for the same job twice while one is active returns that job. A `ready` preview expires after a day.

### Events

- Hook events (modules, event webhooks, Flow triggers, group "Collections"): `collection.created`, `collection.updated`, `collection.completed`, `collection.incomplete`, `collection.archived`, `collection.threshold_reached`, `collection.quota_reached`, `collection.requirement_discovered`, `collection.requirement_satisfied`, `collection.requirement_unavailable`, `collection.review_required`, `artist.monitoring_enabled`, `artist.monitoring_disabled` (scope `user`: the collection's owner; system collections reach system workflows only), `artist.discography_updated`, `release.discovered`, `release.edition_discovered`, `album.completed`, `album.incomplete` (scope `system`), and `album.liked`, `artist.liked` (favorites). Payloads carry ids, names and counts (see `docs/module-protocol-v1.json` and the Flow trigger descriptions), never URLs or secrets. Missing originals, imports, downloads and replications keep their existing events (`track.original_missing`, `track.imported`, `download.completed`, `storage.replication_completed`).
- Real-time (`/ws`, `/events`), channel `collection` (`library:read`): `collection.progress` (throttled snapshots), `collection.updated` (batched per run), `collection.review_changed`, `collection.monitoring_changed`. After a reconnect, refetch the REST state.
- Notifications: category `collections` (`collections.use`).

### Settings group `collections` (`acquisition.manage` or `system.manage`)

`GET` / `PUT /settings/collections`: `{ "enabled": true, "monitoring_enabled": false, "auto_acquire_enabled": false, "enrollment_enabled": false, "refresh_interval_hours": 168, "catalog_requests_per_run": 60, "catalog_requests_per_day": 2000, "max_collections_per_user": 200, "max_monitored_artists_per_user": 50, "max_monitored_releases_per_user": 200, "max_requirements_per_collection": 5000, "max_auto_acquisitions_per_day": 25, "max_auto_acquisitions_per_week": 100, "max_auto_acquisitions_per_user_day": 10, "max_auto_acquisitions_per_user_week": 40, "max_concurrent_acquisitions": 2, "max_storage_gb": 25, "max_video_storage_gb": 10, "max_download_mbps": 0, "max_versions_per_composition": 3, "min_free_space_gb": 20, "min_cloud_free_gb": 0, "min_match_confidence": 0.9, "priority_weights": { "explicit_request": 50, "favorite_artist": 30, "almost_complete": 25, "wishlist": 20, "missing_original": 15, "frequently_played_artist": 15, "frequently_played_release": 10, "recent_release": 10, "collection_importance": 10, "high_confidence": 10, "source_available": 5, "large_file": -10, "low_storage": -15, "low_bandwidth": -10, "age_per_day": 1 }, "confirm_over_requirements": 50, "confirm_over_gb": 5, "digest_frequency": "daily", "history_days": 365, "monitoring_defaults": { "mode": "full", "release_types": ["album", "ep"], "existing": true, "future": true, "alternatives": false, "videos": false, "acquisition_mode": "disabled", "notify": true } }`. A person's limits can't exceed the server's; `max_storage_gb`, `max_video_storage_gb` and `max_download_mbps` 0 mean no extra limit (the acquisition engine's and Sonara Storage's own limits always apply). Turning `monitoring_enabled`, `auto_acquire_enabled` or `enrollment_enabled` on switches on the matching scheduled pass. `monitoring_defaults` is the last level of monitoring inheritance (people's library defaults and profiles win); its `existing`, `future`, `alternatives` and `videos` count when `mode` is `custom` (other modes preset them). `digest_frequency` is the default for people who didn't choose; `off` sends Collections notifications instantly to everyone.

---

## Sonara Quality (Phase 36; `quality.use`, shared assets and profiles: `quality.manage`)

Sonara Quality knows how each recording is encoded, whether its files are intact, whether a lossless file is really lossless, and which better versions exist — and replaces audio only through a staged, verified, reversible pipeline. Analysis, verification and classification never change or delete audio. Everything that acts on its own (library scans, monitoring, automatic upgrades, backup maintenance, automatic cleanup) is off until an administrator turns it on (settings group `quality`). API keys use `library:read` / `library:write` for `/quality`, `/audio-files` and the `/tracks/{id}/…` routes below.

Every part of Phase 36 is built. **`501 not_supported`** (`details.feature`) is left only as a safeguard, for a quality job or preview whose kind this server has no handler for. Other codes:

| Code | Status | When |
|------|--------|------|
| `not_supported` | 501 | A quality job or ready preview whose kind this server has no handler or confirmer for (a safeguard). |
| `quality_conflict` | 409 | The operation can't run now (`details.reason`: another upgrade or rollback of the track is active, no backup location, …). |
| `conflict` | 409 | Cancelling, pausing or resuming a job in the wrong state; confirming a preview that isn't ready or expired. |
| `forbidden` | 403 | Missing `quality.use`, or `quality.manage` for a change to shared assets or profiles (`details.missing`). |

Lists use cursor pagination (`{ items, next_cursor }`, newest first; cursors are opaque). Operations that start work answer **202** with `{ job }` (a quality job, below). Recordings are tracks (`/tracks/{id}`); assets are audio files (`/audio-files/{id}`). Responses never carry file paths, credentials or signed URLs; claimed qualities (tags, headers, provider metadata) are labelled claimed until measured, and estimates are labelled estimates.

### Who may do what

- `quality.use` (admin, library_manager, user): see quality information, analyse and verify individual recordings, keep personal quality profiles, request upgrades, monitor recordings, follow their own jobs.
- `quality.manage` (admin, library_manager): shared and system profiles and assignments, approving upgrades and anything that changes a shared file (the preferred asset, rollbacks, cancelling upgrades), bulk verification, authenticity overrides, pinned masterings, backups (verify, restore, delete, cleanup), storage optimization previews (with `storage.manage`), retired assets in the storage view and streams of them, the monitoring budget; sees every quality job.
- The settings group `quality` needs `system.manage`.
- Which storage location holds a copy or a backup (`location_id`, `location_name`, the storage view's `location`) is shown only to people with `quality.manage` or `storage.manage`, everywhere in Quality; for everyone else those fields are `null`.
- Content restrictions apply to every Quality read and to the actions on one recording: a restricted person sees and counts only recordings they can see (lists, counts, the digest and reports leave the others out; one recording, file, candidate or backup they can't see is 404, and so are `/tracks/{id}/…` actions on it: analyze, verify, search, request, monitor, accept or approve a fallback, its profile, preferred file, pinned mastering and rollback).

### Quality jobs (implemented)

`GET /quality/jobs?kind=&state=&track_id=&active=&limit=&cursor=` (your jobs; every job with `quality.manage`), `GET /quality/jobs/{id}`, `POST /quality/jobs/{id}/cancel`, `/pause` (queued and waiting jobs pause at once, running ones at their next checkpoint: `pausing`), `/resume`, `POST /quality/jobs/{id}/confirm` (202: confirm a `ready` preview — backup cleanup, storage optimization). Job: `{ id, kind (analyze | analyze_scan | verify | verify_scan | spectrogram | classify | search | upgrade | rollback | backup | backup_verify | backup_cleanup | variant_refresh | optimize_preview | report), state (queued | running | pausing | paused | waiting | ready | completed | failed | cancelled), step (validating | acquiring | staged | verifying | analyzing | matching | comparing | awaiting_approval | backing_up | registering | switching | confirming | refreshing | restoring | finishing | undoing), waiting_for (approval | backup_location | backup_capacity | storage | window | budget | acquisition), track_id, audio_file_id, candidate_id, created_by_id, progress, params, result, error, attempts, next_attempt_at, expires_at, created_at, started_at, finished_at, updated_at }`. Asking for the same work twice returns the active job; one upgrade or rollback per recording at a time.

### Analysis and integrity (implemented, QA)

Analysis and verification read the bytes once per pass (a remote file is staged once for analysis, verification and the spectrogram) under a background purpose, so Sonara Storage's analysis rules, fetch budget and transfer windows apply. Nothing here changes, renames, repairs or deletes audio. A file whose storage doesn't answer (a NAS hiccup, a local `OSError`, an object storage outage, a budget that says wait) is **deferred** (analysis) or **unavailable** (integrity): never failed, never corrupt, and a current result stays. Starting work that decodes needs FFmpeg on the server; without it the routes answer **`503 ffmpeg_missing`** (header checks still work).

- `GET /audio-files/{id}/analysis` → `{ audio_file_id, track_id, current_algorithm_version, status (missing | ok | failed | deferred), current, error, algorithm_version, analyzed_at, elapsed_ms, measured, spectral, claims, diagnostics, authenticity }`. `current` is false when the result is of another algorithm version or of an older version of the file. `measured`: decoded facts (`duration_ms`, `samples`, `sample_rate_hz`, `channels`, `bit_depth` for integer sources, `effective_bit_depth`, `sample_peak_dbfs`, `true_peak_dbtp`, `integrated_lufs`, `loudness_range_lu`, `dc_offset` per channel, `clipped_samples`, `clip_runs`, `channel_correlation`, `mono_in_stereo`, `silence`, `decode_errors`, `audio_md5_ok`, …); `spectral`: `cutoff_hz`, `cutoff_confidence`, 128 `bands` (dB), `band_hz`, `energy_above`, and `summary { text, shape, cutoff_hz, drop_db, nyquist_hz }` (the spectrogram in words); `claims`: what headers and tags say (`codec`, `codec_profile`, `container`, `bitrate_kbps`, `bitrate_mode`, `encoder`, `lossless`, `extension_mismatch`, `unsupported`, …). `diagnostics`: `[{ code, severity (error | warning | advisory), confidence, value, message }]` with codes `clipping`, `excessive_silence`, `internal_silence`, `channel_imbalance`, `unexpected_mono`, `phase_cancellation`, `abrupt_ending`, `duration_mismatch`, `unusual_loudness`, `dc_offset`, `encoding_artifacts` (choices such as silence or mono are advisory, never errors). `authenticity`: `{ verdict, analysis_verdict, confidence (0–1), signals: [{ code, value, weight, message }], override: { verdict, by_id, by_name, at, note } | null }`; verdicts `no_indicators`, `possible_lossy_origin`, `likely_lossy_origin`, `confirmed_by_source` (only from a person), `not_assessable`. A heuristic never deletes or replaces anything; a band-limited old recording isn't "likely lossy" on its spectrum alone; YouTube provenance is never verified lossless.
- `GET /audio-files/{id}/integrity?limit=` → `{ audio_file_id, track_id, status (unknown | ok | warnings | failed | unavailable), level, checked_at, checks: [{ id, level, result (ok | warnings | failed | unavailable | skipped), failure, trigger, detail, decoder_messages, measured_duration_ms, header_duration_ms, content_version, storage_check_id, job_id, checked_at }] }` (newest first). Failure classes: `unreadable_header`, `no_audio_stream`, `decode_errors`, `truncated`, `duration_mismatch`, `checksum_mismatch`, `audio_md5_mismatch`, `unsupported`, `empty`. `unavailable` keeps the file's last status (a file never verified shows `unavailable`).
- `GET /audio-files/{id}/spectrogram?start_ms=&end_ms=&width=300–3000&height=150–1500`: the PNG (`image/png`, cached by the file's version and the algorithm) when rendered, else **202** `{ job }` (a `spectrogram` job; fetch again when it completes). `start_ms`/`end_ms` zoom into a segment (at least 1 s). Never rendered inside the request. A retired file is served only from the cache (409 `quality_conflict`, `reason: retired`, otherwise).
- `PUT /audio-files/{id}/authenticity` (`quality.manage`): `{ verdict | null, note (≤ 1000) }` records (or clears) a person's verdict as evidence, in history; answers the analysis (as above). 409 `quality_conflict` (`reason: not_analysed`) before an analysis.
- `GET /tracks/{id}/quality/technical` → `{ track_id, title, ffmpeg, can_manage, files: [{ audio_file_id, primary, status, codec, container, facts, analysis, integrity: { status, level, checked_at, latest } }] }`: the track page's technical part, every file that isn't retired, the primary first. `facts` are the file's quality facts, each `{ value, provenance (measured | claimed | estimated), source, confidence }`.
- `POST /tracks/{id}/quality/analyze` (202, `quality.use`): `{ audio_file_ids: [] }` (≤ 50; empty: every present file of the track). One file starts an `analyze` job, several an `analyze_scan`. 409 `quality_conflict` (`reason: retired` or `no_present_files`).
- `POST /tracks/{id}/quality/verify` (202): `{ level (default full_decode), audio_file_ids: [] }`. Levels: `metadata` (the headers read), `container` (FFprobe finds a decodable audio stream; a header length that disagrees is a warning; a wrong extension is a warning, never renamed), `partial_decode` (the first and last 15 s decoded; audio missing at the end that the header promises is `truncated`), `full_decode` (every sample, frame errors counted even when FFmpeg exits 0, the decoded length against the header's sample count, a FLAC file's STREAMINFO MD5 against the decoded audio), `checksum` (the bytes against the recorded SHA-256 through Storage's copy check; the first check records it), `comprehensive` (full decode, analysis and checksum from one staged copy). One or two decoder errors are a warning, more fail.
- `POST /quality/verify` (202, `quality.manage`): `{ level (default partial_decode), track_ids: [] (≤ 1000; empty: the library) }`, one `verify_scan` job.
- `GET /quality/health` (Audio Health) → `{ files, present, missing, unreadable, integrity: { unknown, ok, warnings, failed, unavailable }, analysis: { current, stale, failed, deferred, never }, authenticity: { no_indicators, possible_lossy_origin, likely_lossy_origin, confirmed_by_source, not_assessable, inflated_resolution }, diagnostic_errors, recent_failures: [Check + File], recent_unavailable: [Check + File], skipped_formats: [{ library_root_id, library_name, extension, count }], scans: { analysis_enabled, verification_enabled, window_start, window_end, timezone, library_scan_level, acquisition_level }, ffmpeg, active_jobs, algorithm_version }`. Unavailable files are counted apart from damaged ones. `skipped_formats` are audio files in formats Sonara doesn't catalogue, from each library's latest whole-library scan.
- `GET /quality/analysis/queue?limit=&cursor=` → `{ items: [File + { reason (never | deferred | failed | changed | stale), integrity_status, error, created_at }], next_cursor, counts: { awaiting_analysis, awaiting_verification }, active_jobs: [Job] }`.
- `GET /quality/suspected-transcodes?kind=lossy_origin|resolution&limit=&cursor=` → `{ items: [File + { authenticity, analyzed_at, effective_bit_depth, cutoff_hz, current }], next_cursor }`: files whose verdict (a person's override counts) is possible or likely lossy origin; `kind=resolution` lists upsampled or padded files instead.
- `GET /quality/integrity-failures?limit=&cursor=` (Corrupted Recordings) → `{ items: [File + { integrity_status, integrity_level, checked_at, check }], next_cursor }`: files whose last verification failed, never ones that were only unavailable.
- File (in lists): `{ audio_file_id, track_id, title, artist, codec, container, sample_rate_hz, bit_depth, bitrate_kbps, primary, file_status }`.
- The scheduled runner (`quality.run`, every 15 minutes while `analysis_scan_enabled` or `verification_scan_enabled` is on) starts one budgeted scan at a time inside the window (`max_files_per_run`, `max_minutes_per_run`, `max_concurrency`, `max_temp_gb`, below playback): files due for analysis first (primaries first; retired files keep their last result), verifying those due for verification from the same decode; then verification of the rest at `verification.library_scan`. A scan writes one history entry and one event per outcome with `count`. Imports run the header probe when `probe_on_import` is on; downloads pass the integrity gate at `verification.acquisition` (`container` by default) before they're catalogued: a damaged download fails (`invalid`), an unreadable one retries.

### Profiles, assignments and status (implemented)

A **quality profile** says which encodings a person or the server wants, in ordered **tiers** (best first). Each tier has a `kind` (`preferred`, `acceptable`, `temporary`, `emergency`, `rejected`) and up to 8 **rules** (alternatives): codec families, a minimum bitrate **per codec** (bitrates are only compared within a codec: Opus 128 and MP3 320 can share a tier), sample rate and bit depth ranges, channels, a size cap, `lossless` and `verified` (verified lossless: decoded as lossless, integrity checked by decoding, no sign of a lossy source, never from YouTube). Missing facts never pass a rule: a recording whose facts can't decide is **not assessable**, never "compliant" and never "corrupt". A higher bitrate, sample rate or bit depth alone is never an improvement, and a lossless file made from a lossy source never is.

- `GET /quality/profiles` → `{ items: [Profile], personal_profile_id, default_settings, options }`: the eight officials first (created on first use: Strict Audiophile, Flexible Audiophile, Balanced Listener, Storage Efficient, Original Preservation, Archival, Hybrid Cloud, Data Saver), then system profiles and your own. `default_settings` is a new profile's settings (its codec order comes from `audio.preferred_formats`); `options` lists codecs (with a common bitrate guideline for lossy ones, never used to compare codecs), tier kinds, fallback modes, monitoring policies, integrity and authenticity minimums, masterings, replacement and retention values, `can_manage`, `replace_without_backup_allowed`, `max_tiers` (12) and `max_rules` (8).
- Profile: `{ id, name, description, scope (personal | system), origin (user | official | template | import | registry), official_key, official, needs_review, reviewed_at, editable, version, owner_id, settings, used_by (assignments), relies_on: [{ key, label, on }], created_at, updated_at }`. `relies_on` names the Sonara Storage and playback settings an official profile depends on and whether they're on (Hybrid Cloud: streaming variants and an audio replication rule; Data Saver: streaming variants with a data saver variant; Original Preservation: streaming variants; Archival: an `audio_backups` routing rule). Profiles never create variants or backups themselves.
- `GET /quality/profiles/{id}` → Profile: an official, a system profile or your own personal one (someone else's personal profile is 404).
- `POST /quality/profiles` (201): `{ name, description, scope, settings }` (`scope` `system` needs `quality.manage`; at most 100 personal profiles each). `PATCH /quality/profiles/{id}`: `{ name, description, settings }` (any change bumps `version`; changed settings re-assess the recordings the profile governs in a `classify` job). `DELETE /quality/profiles/{id}` (204; its assignments go). Officials answer **409** `conflict` (`details.reason` `official_profile`): copy them. System profiles need `quality.manage`; someone else's personal profile is 404.
- `POST /quality/profiles/{id}/copy` (201): `{ name, scope }`, an editable copy. `POST /quality/profiles/{id}/review`: marks an imported or template profile reviewed; until then it isn't used for decisions and can't be assigned.
- `GET /quality/profiles/{id}/export` → `{ format: "sonara.quality_profile", version: 1, name, description, settings }` (no ids; the content of a `quality_profile` template). `POST /quality/profiles/import` (201): `{ content, name }` → `{ profile, review: { needs_review, turned_off, stripped, limited, ignored } }` (each `[{ field, message }]`): a personal profile marked for review, with upgrade monitoring turned off and "replace without backup" turned into "replace with backup"; settings this server doesn't know are listed in `ignored`. Format versions newer than this server's are refused (422).
- `POST /quality/profiles/preview`: `{ settings, sample (1–5000, default 2000) }` → `{ counts: { preferred, acceptable, temporary, below_minimum, not_assessable, unavailable }, tiers: [{ key, label, kind, count }], not_assessable, not_assessable_reasons: [{ code, count, example }], sampled, total }`: how the library would classify, over a deterministic sample of available recordings (nothing is stored).
- `GET /quality/personal-profile` / `PUT /quality/personal-profile` (`{ profile_id | null }`) → `{ profile }`: the profile your own view of compliance uses. It never changes shared files: shared replacement follows shared assignments only.
- `GET /quality/assignments?target_kind=&target_id=&profile_id=` → `{ items: [{ id, profile_id, profile_name, target_kind, target_id, target_name, priority, assigned_by_id, created_at }] }`. `PUT /quality/assignments` (`quality.manage`): `{ target_kind (server | library_root | genre | artist | album | track | collection), target_id (null for server), profile_id | null, priority (−100…100; genres: higher first, then genre name) }` → the assignment, or `null` when `profile_id` null removed it. Only system profiles can be assigned (personal: 409 `personal_profile`; needing review: 409 `needs_review`); a missing target is 404. `DELETE /quality/assignments/{id}` (204, `quality.manage`). Assignment changes mark the governed recordings for re-assessment and start the `classify` job.
- Resolution, whole profile: track → album → primary artist → genre (the recording's own genres, or the automatic ones when a person chose none; parent genres count) → library folder (of the primary file) → server default. A system collection's profile (its assignment, else its collection profile's `quality.profile_id`) applies to its requirements.
- `GET /quality/effective?track_id=…` (repeat up to 200) → `{ <track id>: { profile_id, name, version, source (track | album | artist | genre | library_root | server | collection | personal | null), shared, limited } }`: your own profile when you chose one (`source` `personal`, `shared` false). `limited: ["replace_without_backup"]` while the server doesn't allow replacing without a backup.
- `GET /tracks/{id}/quality` → `{ track_id, profile: { id, name, version, source, shared, limited, official_key, scope } | null, status: { assessed_audio_file_id, assessed_file, compliance, temporary, accepted_permanently, accepted_at, accepted_by_id, monitoring, upgrade_available, pinned_mastering, assessed_at, dirty }, tier, desired, compliance (preferred | acceptable | temporary | below_minimum | not_assessable | unavailable | no_profile), assessable, reasons, dimensions: [{ key (encoding | integrity | authenticity | mastering | compatibility | profile | storage), state (pass | warning | fail | unknown | not_applicable), provenance (measured | claimed | estimated | unknown), reasons, codes }], fallback_mode, needs_approval, approval: { at, by_id } | null, personal, actions: { accept, undo_accept, approve, assign } }`. Tiers are `{ key, label, kind, rank }` (rank 0 is the best). The assessed asset is the recording's best present file under the shared profile; `personal` is the same assessment under your own profile when it differs.
- `PUT /tracks/{id}/quality/profile` (`quality.manage`): `{ profile_id | null }`, this recording's own assignment; answers the recording's quality. `POST /tracks/{id}/quality/accept-fallback` (`quality.manage`): `{ permanent }` accepts the current acceptable, temporary or below-minimum asset permanently (Sonara stops looking for a better one; 409 `nothing_to_accept` when it already meets the preferred tier), or undoes that. `POST /tracks/{id}/quality/approve-fallback` (`quality.manage`): approves a temporary fallback under an "ask before fallback" profile (it stays temporary and monitored; 409 `not_temporary` otherwise). Both answer the recording's quality.

Profile `settings` (validated; every key present in answers; errors name the field, such as `settings.tiers.0.rules.0.min_bitrate_kbps`):

```json
{ "tiers": [ { "key": "lossless", "label": "Lossless", "kind": "preferred",
               "rules": [ { "codecs": ["flac", "alac"], "lossless": true, "verified": false, "min_bitrate_kbps": {},
                            "min_sample_rate_hz": null, "max_sample_rate_hz": null, "min_bit_depth": null,
                            "max_bit_depth": null, "min_channels": null, "max_channels": null, "max_size_mb": null } ] },
             { "key": "high", "label": "High-quality lossy", "kind": "acceptable",
               "rules": [ { "codecs": ["opus", "aac", "mp3"], "min_bitrate_kbps": { "opus": 128, "aac": 192, "mp3": 224 } } ] } ],
  "fallback": { "mode": "temporary", "minimum_tier": null },
  "monitoring": { "enabled": false, "policy": "until_preferred", "target_tier": null, "max_attempts": null },
  "improvement": { "min_tier_steps": 1, "bitrate_step_pct": 50, "integrity": true, "compatibility": true, "require_approval": false },
  "mastering": { "preference": "keep_current", "cross_mastering": "ask" },
  "integrity_min": "not_failed", "authenticity_min": "not_suspected", "replacement": null,
  "retention": { "policy": null, "days": null, "keep_versions": null, "protection": null } }
```

- Codec families: `flac`, `alac`, `pcm`, `wavpack`, `ape`, `dsd`, `wma_lossless`, `tta`, `tak`, `truehd`, `mlp` (lossless); `opus`, `aac`, `he_aac`, `he_aac_v2`, `vorbis`, `mp3`, `wma`, `mpc`, `ac3`, `eac3`, `dts` (lossy; HE-AAC is told apart from AAC-LC by the codec profile). An empty `codecs` list accepts any codec. 1–12 tiers with unique keys (`[a-z0-9][a-z0-9_-]{0,31}`), at least one that isn't `rejected`.
- `fallback.mode`: `strict` (only preferred tiers count), `acceptable` (preferred and acceptable), `temporary` (temporary and emergency tiers count as temporary fallbacks), `ask` (like temporary, but a person approves each fallback), `best_available` (the best that exists counts), `existing_only` (keep what's owned; only a candidate reaching the desired tier is an improvement). `fallback.minimum_tier` names the lowest permitted tier; below it a recording is `below_minimum`.
- `monitoring.target_tier` is the desired tier (default: the first preferred tier); it must be at or above the minimum. Desired and minimum are independent.
- `monitoring` (shared profiles only; a personal profile never puts recordings on the shared watchlist; everything also needs the server's `monitoring_enabled`): `enabled` puts the recordings the profile governs that are below the desired tier on the watchlist (reason `below_target`, `requested_profile_id` the profile), searched and offered, never downloaded unless automatic upgrades are allowed; turning it off stops those entries again (`profile_monitoring_off`), entries people asked for stay. `policy`: `until_preferred` (until the desired tier), `stop_on_acceptable` (until an acceptable or preferred tier: `acceptable_reached`), `preferred_mastering` (at the desired tier, goes on while the current file is known to be another mastering than the pinned one or `mastering.preference`; recordings at the target known to be another mastering join with reason `mastering`; when Sonara can't tell, the target tier is enough), `significant_only` (only candidates at least `improvement.min_tier_steps` tiers better, or with nothing playable owned, or replacing a damaged or suspected file, are offered; same-tier gains are excluded), `never` (Sonara doesn't watch these recordings on its own: no profile entries, temporary fallbacks don't join, and entries it added itself stop with `profile_never`; a person, a collection or a workflow can still ask). `max_attempts`: searches per recording before its entry stops (`exhausted`; null: the server's `max_search_attempts`).
- `mastering.preference`: `keep_current` (upgrades must match the current or pinned mastering), `original`, `remastered` (which mastering is wanted), `any`. Sonara knows a recording is the original or a remaster only from title markers and version types, its album's edition words and release editions, and its album's release and original years (the first release is the original; a later release says nothing about remastering); a candidate's title without a marker may be either. A known unwanted mastering is excluded while the current file is known to be the wanted one; the wanted mastering, or an unwanted one while the current file's isn't known, goes to review (`mastering_different`, keep both offered, never automatic). Inside one tier, acquisition sources of the wanted mastering rank first. A pinned mastering wins over the preference.
- `improvement`: a candidate must be at least `min_tier_steps` tiers better; in the same tier only a removed defect (`integrity`), a verified lossless file replacing a suspected transcode, a format that plays directly (`compatibility`) or, inside one codec, a bitrate at least `bitrate_step_pct` percent higher counts. `require_approval` asks a person every time. Another mastering is never an improvement by itself (`mastering.cross_mastering` `never` refuses it, `ask` asks).
- `integrity_min`: `any`, `not_failed`, `verified` (checked at least once), `decoded` (checked by decoding). `authenticity_min`: `any`, `not_suspected` (a likely transcode doesn't count as lossless), `no_indicators` (analysed and clean). `replacement`: one of the `quality` settings' replacement strategies (null: the server default). `retention`: overrides of the backup retention defaults.

Smart playlist rule fields (`GET /smart-playlists/fields`): `quality_tier` (kind `quality_tier`: `eq` / `ne` a tier kind, `empty` / `not_empty`), `quality_compliance` (kind `quality_compliance`: `eq` / `ne` a compliance value; a recording without a quality status counts as `no_profile`) and `temporary_fallback` (bool). Library ranking: a recording's primary file is its pinned file while present, otherwise its best present file under its effective shared profile; without quality profiles the order is unchanged (lossless, then bitrate). Duplicate merges rank copies the same way, and a lossless copy likely made from a lossy source no longer counts as lossless.

### Upgrades, watchlist and review

An upgrade **candidate** is a better asset of a recording that Sonara found: a provider result (`source` `provider`: the authorized sources the acquisition finder searches, never a catalog's mere availability), another file of the track (`library`), a better copy that is another track in an open duplicate group (`duplicate`), a file the Inbox quarantined as the same recording (`inbox`) or a module's (`module`). One candidate per recording and source; `/quality/upgrades/{id}` is the candidate id through its whole life (found → review → approved → requested → staged → verified → promoting → promoted, or excluded / rejected / failed / expired).

Candidate: `{ id, track_id, track: { id, title, artist, primary_audio_file_id }, watch_id, source, provider, source_key, url (a provider's public page, never signed), title, claimed, match, measured, improvement, state, reason, review_reason, awaiting_approval, rejected_permanently, decided_by_id, decided_at, audio_file_id, related_track_id, download_job_id, inbox_item_id, expires_at, created_at, updated_at }`.
- `awaiting_approval`: its upgrade has the downloaded file and waits for a person to approve it (only `quality.manage` decides then).
- `claimed`: what the source says about the file it would deliver (`codec`, `codec_profile`, `container`, `bitrate_kbps`, `sample_rate_hz`, `bit_depth`, `channels`, `lossless`, `size_bytes`, `duration_ms`, `format`, `source` — `yt_dlp_format`, `archive_original`, `archive_derivative`, `archive_file`, `jamendo_download`, `soundcloud_original`, `feed_enclosure`, `file_header` — and `provider`). Always labelled claimed: a provider's quality is known only once the file is downloaded and measured (`measured`, filled by the upgrade pipeline). YouTube results carry yt-dlp's description of the audio format the download would pick (the closest two per search); a search result alone claims nothing but its provider.
- `match`: identity first, `{ verdict (same | review | different), confidence, mastering (same | different | unknown), method, reasons }`. Another version (live, cover, remix, nightcore and other edits, acoustic, re-recording, instrumental, clean against explicit …) or a length more than 10 s off is another recording (`different`: excluded, never approvable). A remaster or another mix is the same performance mastered again: `mastering` `different`, always a person's decision. Before a download a provider's mastering is `unknown`; it's compared once the file is measured (a pinned mastering is respected).
- `improvement`: the comparison with the current asset under the recording's effective profile, `{ assessed, eligible, tier_steps, requires_approval, reasons, codes, significant, monitoring_policy, mastering_preference_setting, mastering_preference?, profile_id, shared, fallback_mode, tier, desired_tier, current_tier, compliance, review_reason }` (tiers `{ key, label, rank, kind }`). Only a better tier is an improvement; a higher bitrate or sample rate alone never is. `significant`: what the `significant_only` policy offers (see `monitoring` above). `mastering_preference` (only when the profile prefers the original or a remaster and nothing is pinned): `{ preference, candidate (original | remastered | null: not known), current, wanted, effect (exclude | review | preferred | none), note }`. `assessed` is false while quality profiles aren't available on the server: such candidates are listed but never eligible or upgraded automatically.
- `state` `excluded` (with `reason`): another recording, below the profile's minimum, not the preferred tier under a strict profile (or under "existing recording only" for a download), not an improvement, not a significant one under `significant_only`, or a known unwanted mastering. `review` (with `review_reason`): `low_confidence`, `version`, `mastering_different`, `mastering_unknown` (its mastering can't be compared before it's measured), `profile` (the profile asks for approval), `ask_before_fallback`, `inbox`.

Routes:
- `GET /quality/upgrades?state=&track_id=&source=&open_only=true&limit=&cursor=`: Available Upgrades, newest first (`open_only`: found, requested, staged, verified, review, approved, promoting). `GET /quality/upgrades/{id}`.
- `POST /quality/upgrades/{id}/approve` (202 `{ job }`, `quality.manage`; a download also needs `acquisition.request`): starts the upgrade pipeline. 409 `quality_conflict` with `details.reason`: `rejected_permanently`, `different_recording`, `excluded`, `merge_in_duplicates` (the better copy is another track: merge in Duplicates, `details.track_id`), `state`, `track_busy` (another upgrade or rollback of the recording is active). `POST /quality/upgrades/{id}/cancel` (`quality.manage`; the upgrade pipeline).
- `POST /quality/upgrades/{id}/reject`: `{ permanently, reason }` → the candidate. Rejecting once needs `quality.use` (it stays rejected until what the source claims changes); for good needs `quality.manage` (never offered again). A candidate whose upgrade waits for approval (`awaiting_approval`) is declined only with `quality.manage` (403 otherwise; declining cancels that upgrade). An upgrade already under way: 409 `in_progress` (cancel it instead).
- `GET /quality/reviews?reason=&limit=&cursor=`: candidates waiting for a person, **oldest first**. `POST /quality/reviews/{id}`: `{ decision, collection_id, note }` → `{ candidate, job | null }`. `approve` and `reject` / `reject_permanently` as above; `keep_both` (`quality.manage`; a download also `acquisition.request`) attaches the file without replacing anything (a duplicate-group copy: both tracks stay as they are); `use_for_collection` (`collection_id` required; edit access to that collection) points that collection's requirement at the better copy that is another track (409 `not_a_track` otherwise); it changes only that collection (its history records it), so the candidate stays open.
- `GET /quality/watchlist?status=&reason=&collection_id=&limit=&cursor=`: entries `{ id, track_id, track, status (active | paused | satisfied | stopped | exhausted), reason (requested | collection | flow | mastering | temporary_fallback | below_target; a damaged or suspected file is watched through its profile, as `below_target`), target_tier_rank, requested_by_id, requested_profile_id, collection_id, request_only, attempts, empty_searches, last_searched_at, next_search_at, failure, deferred_reason, stopped_reason, monitoring, upgrade_available, created_at, updated_at }`, newest first. One active entry per recording: asking again keeps it and makes it stronger (reason, target, `request_only` lifted when the new request may download). `request_only`: asked by someone without `acquisition.request`, or through a personal profile or collection — listed and searched, never downloaded automatically. `failure`: every provider failed on the last search (`{ at, providers, problems, blocked, reason }`); the last state is kept. `stopped_reason`: `disabled`, `accepted`, `target_reached`, `acceptable_reached`, `max_attempts`, `merged`, `profile_monitoring_off`, `profile_never`.
- `GET /quality/fallbacks?limit=&cursor=`: recordings whose current asset is a temporary fallback, `{ track_id, title, tier_key, tier_rank, tier_kind, desired_tier_rank, compliance, monitoring, watch_status, upgrade_available, assessed_audio_file_id, assessed_at, created_at }`. Temporary fallbacks are watched for upgrades unless a person accepted them or turned their monitoring off.
- `GET /quality/monitoring/budget` (`quality.manage`): `{ searches_left, searches_per_day, used_today, searches_per_run, monitoring_enabled, auto_upgrade_enabled, per_provider: { <provider>: { searches_today, searchable, blocked_until, last_outcome (ok | rate_limited | error) } }, resets_at }`. The budget is per UTC day and counted from the search jobs themselves (a restart doesn't reset it): one unit per recording searched plus one per YouTube result described. A provider answering HTTP 429 is left out for 15 minutes, doubling with each 429 in a row up to a day. A search when the budget is spent waits (`waiting_for` `budget`) until `resets_at`.
- `GET /tracks/{id}/quality/candidates?open_only=true&limit=&cursor=`: the recording's alternatives and candidates.
- `GET /tracks/{id}/quality/upgrades`: `{ track_id, monitoring (off | manual | auto), pinned_mastering, upgrade_available, accepted_permanently, watch | null }` (its Quality section).
- `POST /tracks/{id}/quality/search-upgrades` (202 `{ job }`, kind `search`): search now within the budget; asking again while one is queued returns it. 409 `accepted_permanently` when the current file was accepted for good.
- `POST /tracks/{id}/quality/request-upgrade`: `{ profile_id (your own or a system profile), target_tier_rank (0–20) }` → the watchlist entry. 409 `accepted_permanently`.
- `PUT /tracks/{id}/quality/monitor`: `{ mode: manual | auto }` → the entry. `manual` searches and offers what's found; `auto` (`quality.manage`) may also start upgrades on its own while `auto_upgrade_enabled` is on, only for an eligible candidate of the same recording and mastering under a shared profile, and within the shared automatic-acquisition limits (Collections' day, week and concurrency caps; they count automatic upgrades whatever Collections' own switch says). Going back from `auto` to `manual` needs `quality.manage` too: without it, asking for `manual` on a recording set to `auto` changes nothing (the entry comes back, still `auto`). `DELETE` (204): monitoring off; without `quality.manage` only for your own request and not while monitoring is `auto` (403 otherwise).
- `PUT /tracks/{id}/quality/pinned-mastering` (`quality.manage`): `{ mastering: current | file:<audio file id> | edition:<release edition id> | null }` → as `GET /tracks/{id}/quality/upgrades`. `current` is stored as `file:<id>` of the current asset.

Scheduled monitoring (`quality.monitor`, off until `monitoring_enabled`; a pass starts when something is on the watchlist or would join it: a recording governed by a shared profile that monitors, or a temporary fallback nobody accepted permanently): each pass expires provider candidates not found again within 30 days, stops the entries shared profiles no longer monitor, puts temporary fallbacks and the recordings shared profiles monitor on the watchlist (up to 200 each per pass, from the assessed status), closes entries whose target tier was reached (`satisfied`, following the profile's `monitoring.policy`) or whose fallback was accepted (`stopped`), retries automatic upgrades the limits deferred, and queues up to `searches_per_run` due searches within what's left of `searches_per_day`. An empty search backs off (`search_backoff_hours`, doubling up to `max_backoff_days`); an entry stops after the profile's `monitoring.max_attempts` (else `max_search_attempts`) searches (`exhausted`). Sonara doesn't put a recording back on its own once a person ended its entry or it was searched as often as allowed; asking again does. Events: `quality.upgrade_available` (a new eligible candidate; one that's only acceptable or temporary sends `quality.fallback_available` instead unless something preferred is offered for the recording), `quality.fallback_available` (once per search and recording, for the best new acceptable or temporary candidate from any source, providers, the library, duplicates or the Inbox, while nothing preferred is offered), `quality.approval_required` (a candidate entered review; `quality_job_id` null), real-time `quality.candidates_changed` (`{ track_ids }`, once per search) and `quality.review_changed` (`{ count }`). History: `upgrade_requested`, `upgrade_discovered`, `upgrade_approved` (`automatic` for Sonara's own), `upgrade_rejected`, `mastering_pinned`, `monitoring_changed`.

### Assets, rollback and backups

A recording keeps its id through every change of file: playlists, likes, history, lyrics and collection links never move. An upgrade or rollback runs as a job (one per recording at a time: `409 track_busy` otherwise) and never deletes the file playing now before its replacement is in place and readable; outages make it wait (`waiting_for: storage`), they never count as damage.

- `GET /tracks/{id}/audio-files?include_retired=true` (`quality.use`) → `{ track_id, preferred_audio_file_id, primary_audio_file_id, items, active_jobs }`. Each item (an asset): `{ id, track_id, status (present | missing | retired | …), status_detail, preferred (pinned), primary (playing now), superseded_by_id, codec, container, bitrate_kbps, sample_rate_hz, bit_depth, channels, duration_ms, size_bytes, lossless, integrity_status, integrity_level, integrity_checked_at, authenticity, source, summary, library_root { id, name, read_only }, acquired_at, created_at, copies [{ id, location_id, location_name, role, state, verify_ok, verified_at, protected, retain_until }], backups [Backup] }`, the playing asset first; `location_id` and `location_name` only for `quality.manage` or `storage.manage` (else `null`). 404 for a recording you can't see. `active_jobs`: the recording's upgrade or rollback in progress (Job). Never paths, object keys or URLs.
- `PUT /tracks/{id}/preferred-audio-file` (`quality.manage`): `{ audio_file_id | null }` → `{ track_id, preferred_audio_file_id, primary_audio_file_id }`. Null clears the pin (the ranking decides). Only a present asset of the recording (422 otherwise; `409 not_present`); `409 track_busy` while an upgrade is switching files or a rollback runs. History `preference_changed`; hook `quality.preferred_changed` (`reason: manual`; only when the file that plays changes, not for a pin on the file already playing).
- `POST /quality/upgrades/{id}/cancel` (`quality.manage`) → Job: cancels the candidate's upgrade and undoes what it started (the download, the new file and its temporary file, the pin, the backup it made); `409` when none is active or it already switched (restore the previous file instead). What an upgrade left behind when it failed or was cancelled without undoing itself (a worker that stopped) is undone by the `quality.reconcile` housekeeping pass (every 10 minutes; `result.upgrades_swept`).
- `GET /tracks/{id}/quality/rollback-preview?backup_id=&audio_file_id=` (`quality.use`) → `{ track_id, restore_audio_file_id, current_audio_file_id, backup_id, backup_state, reachable, needs_restore, already_preferred, busy_job_id, before, after }` (`before`/`after`: quality summaries). Without ids: the asset the last replacement took over from. `409` when there's nothing to restore or the backup can't restore anything (`backup_unusable`).
- `POST /tracks/{id}/quality/rollback` (202, `quality.manage`): `{ backup_id?, audio_file_id?, retire_current: false }` → `{ job }` (kind `rollback`). A retired asset comes back from its verified backup (checked against the original file's SHA-256, put back where it was, numbered when the path is taken); an asset still in the library (keep both) is just made preferred again. The replacement stays an asset unless `retire_current` (then it's backed up and retired like an upgrade retires, or kept with a warning). `409 no_backup`, `backup_unreachable` (its location can't be reached now; nothing is guessed), `already_preferred`, `track_busy`. A damaged backup fails the rollback (`backup_damaged`) and the current file stays. History `asset_restored`, `rollback_completed` (`rollback_failed`); hooks `quality.preferred_changed` (`reason: rollback`), `quality.rollback_completed`.
- `GET /quality/backups?state=&track_id=&limit=&cursor=` (`quality.use`) → `{ items: [Backup], next_cursor }`, newest first; deleted backups only with `state=deleted`. Backup: `{ id, audio_file_id, track_id, track_title, replacement_audio_file_id, location_id, location_name, state (creating | verified | failed | restoring | restored | expired | deleted), protection (protected | standard), protected (protected right now: within its retention), retain_until (null: indefinitely), reason (upgrade | manual | rollback_safety | corruption_recovery), policy { strategy, retention, days, keep_versions, original, reused_copy }, size_bytes, source_sha256, backup_sha256 (hex), verified_at, verify_ok, same_device (on the library's disk: no protection against a disk failure), original_tier, original_quality, created_at, updated_at, restored_at, deleted_at, created_by_id, job_id, reachable }`. `location_id` and `location_name` only for `quality.manage` or `storage.manage` (else `null`).
- `GET /quality/backups/summary` (`quality.use`) → `{ states { state: count }, used_bytes, quota_bytes, configured (a Storage routing rule sends "audio backups" somewhere), maintenance_enabled, automatic_cleanup, cleanup_confirm_over }`.
- `GET /quality/backups/{id}` → Backup.
- `POST /quality/backups/{id}/verify` (202, `quality.manage`) → `{ job }` (kind `backup_verify`): the provider's full-object SHA-256 when it has one, else the copy is read back and hashed; every check is a `storage_integrity_checks` row. A mismatch or a missing copy makes the backup `failed` (hook `quality.backup_failed`, `reason` `checksum_mismatch`, `size_mismatch` or `missing`); an outage changes nothing.
- `POST /quality/backups/{id}/restore` (202, `quality.manage`) → `{ job }`: a rollback to the backed-up asset.
- `DELETE /quality/backups/{id}?confirm=true` (204, `quality.manage`): deletes the backup's copy (the retired asset can't be restored afterwards). Without `confirm=true`: 400. A backup protected within its retention also needs `system.manage` (403 otherwise); `409` while it's being made or restored or the recording has an upgrade or rollback in progress. History `backup_deleted`; hook `quality.backup_expired` (`count: 1`, `deleted: true`, `reason: deleted`).
- `POST /quality/backups/cleanup-preview` (202, `quality.manage`): `{ filters: { expired_only: true, include_failed: true, track_id, location_id, reason, older_than_days } }` (unknown filters: 422) → `{ job }` (kind `backup_cleanup`, `ready` with `result { backup_ids, count, bytes, kept [{ backup_id, reasons }], kept_count, large, confirm_over }`; one preview per person, a new one replaces it; it expires after a day). A backup is kept, with its reasons, while it's protected, in use, its replacement is missing or failed its integrity check, it's the recording's only copy, it's a preserved original, `keep_versions` keeps it, or the recording is busy.
- `POST /quality/jobs/{id}/confirm` (202) carries out a preview of at most `cleanup_confirm_over` backups; `POST /quality/backups/cleanup-confirm` (202, `quality.manage`): `{ job_id, confirm_large }` carries out any preview, and one of more than `cleanup_confirm_over` backups needs `system.manage` and `confirm_large: true` (400 `confirm_large: required` otherwise). Either way a new `backup_cleanup` job deletes the planned backups, checking each one again first (`result { deleted, deleted_ids, kept, bytes_freed }`; hook `quality.backup_expired` with `deleted: true`, `reason: cleanup`, which may include backups that hadn't expired).
- Backups go where Sonara Storage routes the content type `audio_backups` (never a library's location). Without such a rule, "replace with backup" waits (`waiting_for: backup_location`; the review decision `keep_both` keeps both files instead: the waiting upgrade continues with that strategy); a full location or the `backup_quota_gb` waits too (`backup_capacity`, hook `quality.backup_quota_reached`, at most once a day per location). Backup copies are background transfers (Phase 34): they take the `backups` bandwidth limit of Storage's background transfer manager, and while background backups are paused (`POST /storage/background/pause`, the Flow action "Pause background transfers") or, on a location that isn't on this server, its cost restriction, a budget flag or a transfer allowance pauses background work, the backup waits (`waiting_for: storage`): nothing is copied or replaced meanwhile. Without a backup location or room, hook `quality.backup_failed` says so with `reason: no_backup_location` or `no_capacity` and `backup_id` null, at most once a day per file. `quality.backup_failed` carries `reason` as a code (`checksum_mismatch`, `size_mismatch`, `missing`, `interrupted`, `location_unavailable`, `no_capacity`, `no_backup_location`) and `message` in words; the history entry `backup_failed` keeps the words in `details.reason` and the code in `details.code`. "Protected" is enforced by Sonara, not by a provider's object lock: a protected copy can't be deleted under `DELETE /storage/copies/{id}` (`409 protected`), and replication and migrations never reuse, replace or promote a backup copy. The `quality.backups` schedule (with `backup_maintenance_enabled`) verifies backups every `backup_verify_interval_days`, announces expiring ones (`quality.backup_expiring`), expires them (`quality.backup_expired` with `deleted: false`, `reason: expired`) and only with `automatic_cleanup` deletes up to `cleanup_confirm_over` expired backups per run (`deleted: true`, `reason: automatic_cleanup`).

### Streaming and storage

- Playback: the asset selection, playback modes and truthful stream info are part of `GET /tracks/{id}/stream` and `/stream-info` (see "Streaming & artwork") and `preferences.playback.quality_mode` / `alternate_assets` (see `PUT /me/preferences`).
- `GET` / `HEAD /audio-files/{id}/stream?quality=&bitrate=&formats=&device_id=&proxy=&codec=` (`quality.use` and `library.stream`): one specific asset of a recording, like `/tracks/{id}/stream` (ranges, transcoding, media keys, Phase 34 authorization and metering). Never a retired asset or a copy on a backup-only location (or a protected backup) without `quality.manage`; `404` otherwise, and for an asset outside the listener's libraries. Streams of one asset on purpose aren't recorded as what a listening event delivered.
- `GET /tracks/{id}/quality/storage` (`quality.use`) → `{ track_id, mode, alternate_assets, variants_enabled, assets: [{ audio_file_id, status, preferred, codec, lossless, bitrate_kbps, sample_rate_hz, bit_depth, size_bytes, copies: [{ role (primary | secondary | backup | replica | archive), state, kind (library | local | remote), location, tier, playback_allowed, protected }], variants: [{ profile_key, label, codec, bitrate_kbps, state, current, origin (import | request | bulk | flow | playback | upgrade), size_bytes, stored (server | location | none), remote_copies }] }], plays: { local, remote, local_fallback, remote_fallback } }`: where each asset is stored, its stored streaming variants and what a stream would play from inside and outside the local network right now (the same selection; `null`: nothing readable). Retired assets only for `quality.manage`; `location` (a name, never a path) only for `quality.manage` or `storage.manage`.
- `GET /quality/optimization?kinds=` (`quality.use`; `kinds` repeatable) → `{ estimated: true, notice, savings_bytes, computed_at, items: [{ kind, label, count, bytes, savings_bytes, available, unavailable_reason, action, groups?, costs? }] }`. Kinds: `obsolete_variants` (outdated variants, failed regenerations holding bytes, variants of switched-off or removed profiles and of retired assets, except while a promotion still keeps them), `oversized_variants` (variants a lossy source at or below the profile's bitrate gets nothing smaller from), `duplicate_encodings` (open duplicate groups of identical files or re-encodes; `groups`), `suspected_lossy_sources` (lossless files suspected of lossy origin; never counted as savings), `redundant_copies` (copies on more than one remote location, backups and protected copies left out; `costs: { estimated, notice, locations: [{ location_id, name, currency, storage_per_month }], totals, not_priced }` from the locations' prices, for `storage.manage`), `archival` (files nobody played for a year, when a cold or archive location exists; a move, not a saving) and `temporary_files` (the transcoding cache, trimmed automatically). `savings_bytes` is `null` where removing them isn't a saving; `available: false` (with `unavailable_reason`) when the server has nothing it applies to. `action` is `{ type: "preview", action }` or `{ type: "link", href }` (Duplicates, Storage rules, Suspected transcodes). Every number is an estimate; originals are never deleted here.
- `POST /quality/optimization/preview` (202, `quality.manage` and `storage.manage`): `{ action: remove_obsolete_variants | remove_oversized_variants }` → `{ job }`, an `optimize_preview` job (key `quality:optimize:<action>:<user id>`) that becomes `ready` with `{ action, kind, estimated, count, bytes, variant_ids (≤ 5000), more, notice }` for 24 hours. `POST /quality/jobs/{id}/confirm` (both permissions) runs it as a second `optimize_preview` job (`params.confirmed`), which checks each variant again and deletes it through Storage's variant cleanup (its local file, its copies' objects, its row); result `{ removed, kept, freed_bytes }`. `422` for another action or any `filters`.
- Variants around a promotion (no route): when an upgrade or a rollback makes another asset preferred, a `variant_refresh` job (key `quality:variants:<new asset id>`, params `{ old_audio_file_id, new_audio_file_id, serve_previous }`) requests the profiles the previous asset had (plus every enabled one with `variants_on_import`) for the new asset (`audio_variants.origin = upgrade`), made by Storage's own `storage.variants` task within `variant_daily_limit`; it waits (`waiting_for: storage`) while they're made (at most 7 days), records `variant_regenerated` in the history, keeps the previous variants for a grace period (at least an hour, and at least the longest `url_expiry_s` of the locations holding them) and then deletes them and the variants of the recording's retired assets (never the preferred asset's, never an original). `result.phase`: `generating` → `grace` → `done`. A rollback cancels a refresh that would retire the asset coming back. Replication never copies an outdated variant or one of a retired asset, and the variant sweep never queues them again.

### Overview, history and comparison (implemented)

All three read only what the person may see: content restrictions apply (a restricted person's counts, comparisons and history leave out recordings they can't see).

**Overview.** `GET /quality/overview?library_root_id=&artist_id=&album_id=&collection_id=&codec=&tier_kind=&location_id=` (every filter optional; `collection_id` must be a collection you can see, else 404; `tier_kind` is one of `preferred | acceptable | temporary | emergency | rejected`; a malformed id or tier is 422):

```json
{
  "metrics": {
    "analyzed": { "available": true, "value": 812, "total": 1040 },
    "awaiting_analysis": { "available": true, "value": 221, "total": 1040, "failed": 7 },
    "preferred_compliance": { "available": true, "value": 640, "total": 990, "not_assessable": 12 },
    "acceptable_compliance": { "available": true, "value": 300, "total": 990, "not_assessable": 12 },
    "temporary_fallbacks": { "available": true, "value": 18 },
    "suspected_transcodes": { "available": true, "value": 9, "likely": 4, "possible": 5 },
    "integrity_failures": { "available": true, "value": 2 },
    "available_upgrades": { "available": true, "value": 31 },
    "active_upgrades": { "available": true, "value": 3, "waiting_for_approval": 1, "scope": "all" },
    "backup_bytes": { "available": true, "value": 5368709120, "count": 40, "protected_bytes": 4294967296 },
    "estimated_savings_bytes": { "available": true, "value": 1073741824, "estimated": true }
  },
  "filters": { "codec": "flac" },
  "parts": { "analysis": true, "integrity": true, "spectrogram": true, "profiles": true, "evaluator": true, "upgrades": true, "lifecycle": true, "backups": true, "preference": true, "optimization": true, "streaming": true },
  "recordings": 1040,
  "compliance": { "preferred": 640, "acceptable": 300, "temporary": 18, "below_minimum": 20, "not_assessable": 12, "unavailable": 0, "no_profile": 0, "unassessed": 50 },
  "formats": [{ "codec": "flac", "lossless": true, "count": 700 }, { "codec": "mp3", "lossless": false, "count": 340 }],
  "options": { "library_roots": [{ "id": "…", "name": "Music" }], "collections": [{ "id": "…", "name": "Favourites" }], "locations": [{ "id": "…", "name": "Bucket", "provider": "Cloud" }], "tier_kinds": ["preferred", "acceptable", "temporary", "emergency", "rejected"] }
}
```

- A metric that can't be given is `{ "available": false, "value": null, "reason", "feature": <part> }`, never a zero: `reason: "not_computed"` when nothing is computed yet (the storage estimate, until Storage Optimization made one). `parts` says which parts of Quality this server has (all of them since 1.8.0; a missing part's metrics would say `reason: "not_built"`).
- Counts are of recordings (tracks), by their playing asset: `analyzed` has a current analysis (status ok, this algorithm, the file's bytes); `awaiting_analysis` has none, a stale one or a deferred one (failed analyses are `failed`, listed in Audio Health). Compliance counts come from the recordings' quality status; `total` is the recordings governed by a profile and `compliance.unassessed` the recordings Quality hasn't assessed. `suspected_transcodes` and `integrity_failures` count assets (retired ones aside). `active_upgrades` counts your own upgrades (`scope: "yours"`), or everyone's with `quality.manage` (`"all"`). `backup_bytes` sums live backups (`count`, `protected_bytes`). `estimated_savings_bytes` is always an estimate, of the whole library (`unfiltered: true` when filters are set).
- `formats` lists recordings by the codec of their playing asset (the `codec` filter doesn't narrow it, so every choice stays listed). `options` feeds the filters: library folders (a restricted person sees only theirs), your collections that aren't archived, storage locations (only with `quality.manage` or `storage.manage`) and tier kinds. Artists and albums are searched (`/search`).

**History.** `GET /quality/history?track_id=&action=&actor_id=&outcome=&verified=&since=&until=&limit=&cursor=`, newest first (`action` may repeat: `?action=asset_replaced&action=rollback_completed`; actions are `history.ACTIONS`: `analysis_completed`, `analysis_failed`, `classified`, `integrity_verified`, `integrity_failed`, `authenticity_overridden`, `fallback_accepted`, `fallback_approved`, `upgrade_requested`, `upgrade_discovered`, `upgrade_approved`, `upgrade_rejected`, `upgrade_started`, `upgrade_failed`, `upgrade_cancelled`, `asset_attached`, `asset_replaced`, `asset_retired`, `asset_restored`, `backup_created`, `backup_verified`, `backup_failed`, `backup_expired`, `backup_deleted`, `rollback_completed`, `rollback_failed`, `preference_changed`, `mastering_pinned`, `monitoring_changed`, `profile_created`, `profile_changed`, `profile_deleted`, `profile_assigned`, `variant_regenerated`; outcomes `ok | failed | cancelled | skipped | pending`; `since` inclusive, `until` exclusive; an unknown action or outcome is 422). `GET /tracks/{id}/quality/history?limit=&cursor=`: one recording's (404 for a recording you can't see). Entry:

```json
{ "id": "…", "created_at": "2026-05-01T10:00:00+00:00", "action": "asset_replaced", "outcome": "ok", "verified": true, "count": 1,
  "track_id": "…", "track_title": "Song", "artist_name": "Artist", "audio_file_id": "…",
  "actor": { "kind": "person", "id": "…", "name": "Lea" }, "origin": { "kind": "flow", "workflow_id": "…", "execution_id": "…" },
  "before": { "codec": "mp3", "bitrate_kbps": 320, "lossless": false, "tier": "acceptable" }, "after": { "codec": "flac", "lossless": true, "tier": "lossless" },
  "details": { "reason": "upgrade" } }
```

- `actor.kind` is `sonara` (automation), `you` or `person`; `id` and `name` only with `quality.manage`. `origin.kind` is `flow` (a Sonara Flow step), the origin's own kind (`schedule`, `module`, …) or `other`; its ids only with `quality.manage`.
- Without `quality.manage`: other people's profile changes are left out (personal profiles are private), other people's entries keep only plain details (`reason`, `step`, `level`, `failure`, `count` …, never names), and `actor_id` other than your own is 403. A restricted person sees entries about recordings they can see, and their own.
- Entries survive deletions and storage changes: they hold ids, quality characteristics, and the recording's title and artist (kept after the recording is gone, `track_id` null), never a path, a location or a URL.
- `GET /quality/history/export?format=csv|json&<the same filters>`: the whole filtered history as a download (`Content-Disposition: attachment; filename="sonara-quality-history-YYYYMMDD.csv"`, `Cache-Control: no-store`), streamed in batches, with the same visibility as the list. Filters are checked before anything is sent (422 / 403). JSON is an array of the entries above; CSV has the columns `created_at, action, outcome, verified, count, track_id, track_title, artist_name, audio_file_id, actor, origin, before_codec, before_bitrate_kbps, before_sample_rate_hz, before_bit_depth, before_lossless, before_tier, after_… (the same six), details` (`details` as JSON). A cell starting with `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading `'`, so a spreadsheet never runs it as a formula.

**Comparison.** `GET /quality/compare?audio_file_id=…` (repeat 2–6 different assets, of one recording or several: masterings, versions), or `GET /quality/compare?track_id=…` (a recording's own assets, one to six: the playing one first; retired ones only with `quality.manage`). An asset that isn't found, is retired (without `quality.manage`) or belongs to a recording you can't see is 404 (`details.audio_file_id`); fewer than 2 or more than 6 is 422, and so is a recording with no audio file of its own (a part of a compilation). Read-only: nothing is analysed or rendered (spectrograms come from `GET /audio-files/{id}/spectrogram`, on demand).

```json
{
  "assets": [{
    "audio_file_id": "…", "track_id": "…", "status": "present", "primary": true, "preferred": false, "playable": true,
    "identity": { "title": "Song", "artists": ["Artist"], "album": "Album", "isrc": "…", "version_types": [{ "slug": "remaster", "name": "Remaster" }], "same_recording": true },
    "mastering": { "state": "reference", "pinned": null },
    "codec": { "codec": { "value": "flac", "provenance": "claimed", "source": "tags", "confidence": null }, "codec_profile": {…}, "container": {…}, "encoder": {…}, "lossless": {…}, "lossless_basis": "decoded", "verified_lossless": true },
    "bitrate": { "bitrate_kbps": {…}, "bitrate_mode": {…} }, "sample_rate": { "sample_rate_hz": {…} }, "bit_depth": { "bit_depth": {…}, "effective_bit_depth": {…} },
    "channel_layout": { "channels": {…}, "channel_layout": {…} }, "duration": { "duration_ms": {…}, "leading_silence_ms": 120 }, "size": { "size_bytes": {…} },
    "provenance": { "source": "qobuz", "acquired_at": "…", "added_at": "…", "authenticity": {…}, "analysis_current": true },
    "integrity": { "available": true, "status": "ok", "level": "full_decode", "checked_at": "…" },
    "loudness": { "integrated_lufs": {…}, "loudness_range_lu": {…}, "true_peak_dbtp": {…}, "source": "quality_analysis", "level_lufs": -9.1, "gain_db": -4.9, "sources": ["quality_analysis"] },
    "spectrogram": { "available": true, "cutoff_hz": {…}, "summary": null },
    "tier": { "available": true, "profile": { "id": "…", "name": "Lossless", "source": "server", "shared": true }, "tier": { "key": "lossless", "label": "Lossless", "rank": 0, "kind": "preferred" }, "desired": {…}, "compliance": "preferred", "reasons": [] },
    "storage": { "copies": [{ "kind": "library", "state": "present", "protected": false, "provider_kind": "local", "health": "healthy", "playback_allowed": true, "location_id": "…", "location": "Music" }] }
  }],
  "reference_audio_file_id": "…", "same_recording": true, "track_ids": ["…"],
  "level_match_lufs": -14.0, "level_match_source": "quality_analysis",
  "playback": { "available": true, "reason": null },
  "preference": { "available": true, "allowed": true },
  "parts": { … }
}
```

- The fifteen dimensions: identity, mastering, codec, bitrate, sample rate, bit depth, channel layout, duration, size, provenance, integrity, loudness, spectrogram, tier and storage. Values are facts `{ value, provenance (measured | claimed | estimated), source, confidence }`. Measurements never say which version sounds better.
- Level matching: `level_match_lufs` is the integrated loudness (EBU R128) of the quietest asset, and each asset's `loudness.gain_db` (≤ 0) turns it down to that. The loudness comes from Quality's analysis when every asset has a current one, else from feature analysis when every asset has one that still describes its bytes (`level_match_source`); null when not every asset has the same kind.
- `mastering` compares each asset with the first (`reference`) using the duplicate finder's thresholds (`similar`, `different` with `loudness_lu`, `range_lu`, `peak_db`, or `unknown`; `basis` names the source): a hint, never proof. `pinned` is the recording's pinned mastering.
- `tier` is QP's evaluation under the effective profile (your personal one for display); `compliance: "no_profile"` without one. `integrity.available` and `spectrogram.available` are true on this release (a server without those parts would say `false`, as `tier` would with `reason: "not_built"`).
- `storage.copies`: the library copy and the asset's other copies (replicas, backups, archives); location names and ids only with `quality.manage` or `storage.manage`; never a path, an object key or a URL.
- `playback.available`: whether an asset can be streamed here (`GET /audio-files/{id}/stream`, which needs `library.stream`; `reason` `no_permission` without it). `preference`: whether the preferred asset can be chosen here (`available`: `PUT /tracks/{id}/preferred-audio-file` exists on this server; `allowed`: you have `quality.manage` and the assets are of one recording).

### Events

- Hook events (modules, event webhooks, Flow triggers, group "Quality"; every one `system` scope, modules need `library:read`, event webhooks and personal and shared workflows need their owner to hold `library.view` and `quality.use`): `quality.analysis_completed`, `quality.analysis_failed`, `quality.integrity_failed`, `quality.suspected_transcode`, `quality.profile_violation`, `quality.target_achieved`, `quality.fallback_accepted`, `quality.fallback_available`, `quality.upgrade_available`, `quality.approval_required`, `quality.upgrade_started`, `quality.upgrade_completed`, `quality.upgrade_failed`, `quality.preferred_changed`, `quality.backup_created`, `quality.backup_failed`, `quality.backup_expiring`, `quality.backup_expired`, `quality.backup_quota_reached`, `quality.rollback_completed`. Payloads carry ids (a quality job is `quality_job_id`) and plain quality values; bulk work (analysis and verification scans, cleanups) sends one event with `count` and at most 100 ids and no single `track_id`, including `quality.integrity_failed` and `quality.suspected_transcode`. `quality.upgrade_completed` fires for every verified upgrade, with `promoted` true when the new asset became the preferred one and false when it was kept beside it (keep both, never replace, another mastering). Upgrades never fire `track.imported`.
- Real-time (`/ws`, `/events`), channel `quality` (`quality.use`; API keys `library:read`): `quality.progress` (throttled job snapshots), `quality.job_updated`, `quality.status_changed` (batched `{ track_ids, count }`), `quality.candidates_changed`, `quality.review_changed`, `quality.backup_updated`. After a reconnect, refetch the REST state.
- Notifications: category `quality` (`quality.use`), with severities and an optional digest (below).

### Collections, notifications, reports and Rewind (implemented)

- **Collections** judge quality only through Sonara Quality (see Sonara Collections: requirements' `quality_state`, the `quality` filter, statistics' `quality_coverage` and `quality_profile`, the matrix's `below_quality` and `upgrade_available`, discography's `quality`). Owned recordings stay owned whatever their quality. A collection's quality profile is a `collection` assignment (`PUT /quality/assignments`), else its collection profile's `quality.profile_id` or `profile_key` (the official collection profiles reference the quality officials: Audiophile → Flexible Audiophile, Minimal Storage → Storage Efficient, Cloud Streaming → Hybrid Cloud), else the legacy keys. Statistics recounted with Quality's states for the first time (`stats.extra.quality_semantics` 2) are recounted silently: no completion or threshold events. Collections' acquisitions pass the collection's quality profile to source selection ("No source meets the collection's quality profile." when every usable source was filtered out); recordings that arrive as a temporary fallback of a collection with `fallback.mode` `temporary` go on the upgrade watchlist (`reason: collection`).
- `POST /collections/{id}/quality/upgrade-requests` (`quality.use` and view access to the collection) `{ track_ids?: [] (≤ 500), states?: [below_quality | temporary | acceptable] (default below_quality, temporary), limit? (1–500, default 100) }` → `{ requested, items: [{ track_id, ok, watch_id, request_only, reason, message? }] }`: puts the collection's owned recordings (the ones named, or every owned recording in one of `states`) on the one upgrade watchlist (`reason: collection`, the collection's profile). Per item, `reason` is `not_owned` (not a recording the collection owns) or a `quality_conflict` reason (`accepted_permanently`, …). 409 `quality_conflict` (`no_profile`) when the collection has no quality profile.
- `GET /quality/notifications` (`quality.use`) → `{ frequency (instant | daily | weekly: how you get them now), chosen_frequency (null: the server's default), default_frequency, digests_available, min_severity, chosen_min_severity, default_min_severity, muted, events: [{ event, severity (info | warning | error), in_digest }], last_digest_at }`. `PUT /quality/notifications { frequency?, min_severity? }` (null: back to the server's default; only the keys given change) → the same. Notifications below your threshold aren't sent (notifications without a severity always are). While you get Quality as a daily or weekly digest, only notifications about events the digest counts (`in_digest`) are held; the rest still arrive at once, so nothing is held that the digest wouldn't mention. The digest (`quality.digest`, hourly while the server's `digest_frequency` isn't `off`) counts what the durable history says happened in the period, plus what waits now (upgrades to review, backups expiring within `backup_expiring_notice_days`); an empty period sends nothing. Notification `data`: `kind: "quality"`, `event`, `severity`, `track_id` when about one recording (a scan sends one notification with `count` for the damaged files or suspected transcodes it found); `event` is left out of notifications no hook event names (an upgrade waiting for a backup location, a restore that didn't finish, a backup cleanup waiting for approval), which carry their own `severity` and are never held for a digest; digests carry `digest: true`, `frequency`, `since`, `counts`, reports `report: true`, `period`, `counts`.
- `GET /quality/report?period=day|week|month` (`quality.use`) → `{ period, since, until, counts: { upgrades_completed, upgrades_found, reviews_waiting, upgrades_failed, integrity_failed, suspected_transcodes, below_profile, analysis_failed, fallbacks_accepted, restored, preferred_changed, backups_created, backups_failed, backups_expiring, backups_expired, analysed } (zero counts left out), text, compliance: { <compliance>: recordings } }` (a month is 30 days; from the history, nothing sent). `POST /quality/reports { period, send }` → 202 `{ job }` (kind `report`; `result`: `{ report, sent }`; with `send` you get it as a notification). The weekly report for the quality managers is the `quality.report` template (Flow: "Generate quality report").
- **Rewind**: `GET /rewind/{period}` reports gain `quality_insights`: `{ cards, library: { available, reason }, listening: { available, reason, covered_plays, total_plays, since } }`. Library cards (people with `quality.use`; the shared library): `quality_upgrades { count, lossless (brought lossless where there was none), fallbacks_replaced, examples: [{ track_id, title, artist, before, after, at }] }` (verified upgrades only), `quality_formats { formats: [{ codec, count }] }`, `quality_restorations { count }`, `quality_compliance { improved, worsened, now }`. The listening card (your own plays) `quality_listening { plays, lossless_share, hires_share, transcoded_share, remote_share, fallback_plays }` counts only plays that recorded what was delivered (from 1.8.0 on): a period without any is `available: false` with the reason, and one that only partly has them says how many plays it covers and since when. Each card exists only with real data; `preferences.rewind.hidden_cards` turns them off one by one.

### Settings group `quality` (`system.manage`)

`GET` / `PUT /settings/quality`: `{ "probe_on_import": true, "analysis_scan_enabled": false, "verification_scan_enabled": false, "analyze_non_primary": true, "window_start": "01:00", "window_end": "06:00", "timezone": "UTC", "max_concurrency": 1, "max_minutes_per_run": 60, "max_files_per_run": 500, "max_temp_gb": 5, "low_priority": true, "verification": { "acquisition": "container", "upgrade_candidate": "full_decode", "library_scan": "partial_decode", "restore": "full_decode" }, "spectrogram_cache_mb": 512, "monitoring_enabled": false, "searches_per_run": 20, "searches_per_day": 200, "search_backoff_hours": 24, "max_backoff_days": 30, "max_search_attempts": 10, "auto_upgrade_enabled": false, "inbox_candidates_to_review": false, "replacement_default": "replace_with_backup", "replace_without_backup_allowed": false, "backup_maintenance_enabled": false, "backup_retention": "90d", "backup_retention_days": 90, "backup_keep_versions": 1, "backup_protection": "protected", "backup_quota_gb": 0, "backup_verify_interval_days": 30, "backup_expiring_notice_days": 7, "automatic_cleanup": false, "cleanup_confirm_over": 20, "alternate_asset_fallback": true, "digest_frequency": "off", "notification_min_severity": "info", "history_days": 0 }`. The window is both-or-neither (HH:MM in `timezone`, an IANA time zone such as `Europe/Berlin`, else 422; may cross midnight) and applies to the scheduled scans only (they start inside it and stop at its end or after `max_minutes_per_run`); upgrade searches have their own limits. `max_search_attempts` applies unless a recording's profile sets `monitoring.max_attempts`; `auto_upgrade_enabled` acts only for recordings whose monitoring is `auto`; `automatic_cleanup` works with `backup_maintenance_enabled` and deletes at most `cleanup_confirm_over` expired backups per daily pass. `replace_without_backup` can be the default only when allowed; `history_days` is 0 (forever) or at least 30. Saving turns the schedules `quality.run` (scans), `quality.monitor`, `quality.backups` and `quality.digest` on or off; `quality.reconcile` always runs and costs one lookup until Quality is used.

---

## Sonara Watch (Phase 37; `library.stream`, monitoring: `collections.use`)

Sonara Watch follows artists, upcoming and new releases, labels, compositions, credits, channels, feeds, discovery searches and external playlists, and turns what it finds into a release calendar, reminders, Release Radar and the Discovery Inbox. It extends Sonara Collections (monitored artists are follows, monitored releases are `release_group` collections, the catalog is the shared `release_groups`), so the Collections monitoring routes keep their paths and keep working. Monitoring never deletes or replaces music, automatic acquisition stays opt-in and goes through the shared limiter and the authorized sources, and a server that never uses Watch makes no new provider requests. Dates keep their precision (`day`, `month`, `year`, `window`, `unknown`) and confidence (`official`, `catalog`, `unconfirmed`, `conflicting`); a date passing isn't availability and a catalog listing isn't a download source.

Parts of Phase 37 that aren't built yet answer **`501 not_supported`** (`details.feature`); the web app lists only the pages that work. Other codes:

| Code | Status | When |
|------|--------|------|
| `not_supported` | 501 | That part of Watch isn't built on this server yet. |
| `conflict` | 409 | A per-person cap is reached (`details`: `{ limit, maximum }`, the `watch` setting that sets it), or the state doesn't allow it. |
| `not_found` | 404 | Not yours, or hidden by your content restrictions (release groups and external recordings are filtered like the library). |
| `forbidden` | 403 | Missing the permission below (`details.missing`). |

Lists use cursor pagination (`{ items, next_cursor }`; cursors are opaque). Refreshes answer **202** with `{ job }` (a collection job of kind `watch_refresh`, `GET /collection-jobs/{id}`) or `{ refreshed_at }` when nothing had to wait. Responses never carry another person's follows, targets, reminders, inbox decisions, relevance reasons or listening signals, and never URLs to private APIs, file paths, tokens or signed links. External text (feed items, titles from providers) is plain text.

### Who may do what

- `library.stream`: following, your preferences, releases and their history, the calendar and upcoming list, reminders, calendar feeds, Release Radar and generated playlists, the Discovery Inbox, videos, activity, artist activity.
- `collections.use`: monitoring (an artist's monitoring, monitored releases, monitoring targets), pausing, resuming and refreshing them, provider status, the enrollment preview, the effective profile and profile copies.
- `imports.create`: external playlists (they are subscriptions).
- `acquisition.manage`: the settings group `watch` and server-wide provider usage. Acquiring anything still needs the acquisition permissions it needs today; Watch never bypasses acquisition restrictions.

### Overview, activity and preferences (WX)

- `GET /watch/overview` (implemented, `library.stream`): `{ metrics: { <key>: value }, unavailable: [<key>], pages: [<page>], widgets: { widgets, hidden }, pinned, catalog: { monitoring_enabled, requests_per_day, providers, local_only } }`. Metric keys `monitored_artists`, `upcoming_releases`, `releases_this_week`, `newly_discovered_recordings`, `pending_approvals`, `acquisition_opportunities`, `recently_completed_releases`, `temporary_quality_fallbacks`, `active_monitoring_jobs`, `provider_failures`, `deferred_jobs`, `monitoring_request_usage` (the `watch_dashboard` panel's widgets), in that order. Each comes from the part that owns it; a metric whose part isn't built on this server is left out of `metrics` and named in `unavailable` (never a fake zero). `pending_approvals` and `acquisition_opportunities` count the missing recordings you can see whose download waits for approval (`awaiting_approval`) or has an authorized source (`candidate_found`); `temporary_quality_fallbacks` counts recordings in collections you can see that Sonara Quality keeps as a temporary fallback. `pages`: the Watch pages built on this server (web nav keys, from the code). `widgets`: your `watch_dashboard` panel (`PUT /me/workspace/panels/watch_dashboard`). `pinned`: `page:watch` is pinned to your sidebar. `catalog.local_only`: this server checks no catalog (monitoring off, no daily request budget or no provider that lists an artist's releases), so Watch works from the library and stored catalog data only.
- `GET /watch/activity?kind=&kind=&artist_id=&musicbrainz_artist_id=&release_group_id=&since=&until=&limit=&cursor=` (implemented, `library.stream`): your own history (`collection_history`, Watch and Collections actions) merged with catalog changes about what you follow or monitor (artists by library or MusicBrainz artist and their release groups, release groups you monitor, what your monitoring targets found), newest first; one cursor pages through both. `{ items: [{ id, source: history | change, kind, at, title, subtitle, count, release_group_id, artist_id, musicbrainz_artist_id, collection_id, details }], next_cursor }`. `kind`: history actions and change types (at most 30; unknown ones answer 422). `artist_id` / `musicbrainz_artist_id` also match the artist's release groups; `since` after `until` answers 422. Never another person's history; release groups, artists and tracks your content restrictions hide are left out.
- `GET /watch/monitoring/artists?filter=all|followed|monitored|paused&q=&artist_id=&musicbrainz_artist_id=&limit=&cursor=` (implemented, `library.stream`): the artists you follow or monitor, by name (the Monitored artists page), or one artist (`artist_id` / `musicbrainz_artist_id`, as the artist page asks; a library artist also matches follows of its MusicBrainz identity). `{ catalog, items: [{ follow_id, name, artist_id, musicbrainz_artist_id, in_library, artwork_url, followed, followed_at, monitoring, state: off | active | paused, paused_reason, monitoring_started_at, profile: { id, name, official } | null, acquisition_mode, policy: { mode, release_types, acquisition_mode, notify, refresh_interval_hours: { value, source, limited? } }, collection_id, completion, latest_release: ReleaseSummary | null, upcoming_release: ReleaseSummary | null, last_success_at, next_check_at, catalog_state: none | pending | ok | error, last_error }], next_cursor }`. `policy` is the effective monitoring policy with where each value comes from (`artist`, `profile`, `library`, `server`, `mode`) and the limit that lowered it; empty for artists you only follow and for people without `collections.use`. Releases from the shared catalog (by library or MusicBrainz artist); release groups your content restrictions hide are left out. Actions use the routes of Following and monitoring below.
- `GET /watch/monitoring/releases?filter=all|active|paused&q=&limit=&cursor=` (implemented, `collections.use`): the releases you monitor (your `release_group` and `release` collections that aren't archived), by name. `{ catalog, items: [{ collection_id, name, kind, state, monitoring, acquisition_mode, profile, policy, completion, eligible, satisfied, release_group_id, album_id, artist_id, artist_name, release: ReleaseSummary | null, refreshed_at, last_success_at, next_check_at }], next_cursor }`. `release` is null while no release group is known, or when your content restrictions hide it. Both lists carry `catalog` (as in the overview), so the pages can say when this server checks no catalog.
- `GET /watch/preferences` (implemented): your Watch preferences, defaults filled in. `PUT /watch/preferences` (implemented): fields left out keep their value; nested objects (`quiet_hours`, `radar`, `calendar`) are replaced whole. `{ regions: ["DE", …] (ISO 3166-1, at most 30), languages: ["de", …] (at most 20), reminders, reminder_offsets: [7, 1, 0] | null (days before; null: the server's), quiet_hours: { enabled, start: "22:00", end: "07:00" } (your time zone; defers webhooks and module delivery, never the in-app row), personalization, default_sort: chronological | relevance, default_profile_id (a monitoring profile you can see), radar: { enabled, size, age_days, refresh_hours, max_per_artist, explicit, owned_only, include_suggestions, exclude_played, snapshots, snapshot_weeks }, generated_playlists: { <key>: bool }, calendar: { view: month | week | agenda | timeline, week_starts: monday | sunday, show_provisional, include_videos, followed_only }, relevance_weights: { <factor>: 0–5 }, events: { <event>: bool } }`. Stored as `preferences.watch` (server-managed: `PUT /me/preferences` keeps it).

### Following and monitoring (WE)

Following and monitoring are independent and work by catalog identity: one `followed_artists` row per person and artist (library artist, MusicBrainz artist, or a service's artist), with `followed` and a monitoring mode (`disabled` = not monitored). The row exists while either is on: unfollowing never stops monitoring, stopping monitoring never unfollows. An artist outside the library is monitored by its MusicBrainz id (its catalog is refreshed and its releases announced like a library artist's); when it enters the library the follow links to it. Nothing here deletes music.

A follow as Watch shows it (`FollowView`): `{ id, name, artist_id, musicbrainz_artist_id, provider, external_id, artwork_url, in_library, followed, followed_at, notify, monitoring (the mode), monitoring_state: off | active | paused, monitoring_paused_reason: person | cap | null, monitoring_started_at, profile_id, collection_id, acquisition_mode, last_checked_at, next_check_at }` (`next_check_at` only while active).

- `GET /watch/artists?followed=&monitored=&paused=&q=&artist_id=&musicbrainz_artist_id=&limit=&cursor=`: your follows and monitored artists (filters combine; `q` matches the name; `artist_id` / `musicbrainz_artist_id` find one artist's row), by name.
- `POST /watch/artists` (201): `{ artist_id | musicbrainz_artist_id | provider + external_id, name (required outside the library), follow: true, monitor: MonitorIn | null }`. `follow: false` with `monitor` monitors without following (a new row has `followed: false`; an existing follow stays followed). Idempotent per identity. `monitor` needs `collections.use` and `collections.monitoring_enabled`. Caps: `watch.max_followed_artists_per_user` for follows, `collections.max_monitored_artists_per_user` for monitoring (paused artists count) → 409 `details.limit`. Records `followed` in the activity log and emits `artist.followed`.
- `GET /watch/artists/{follow_id}`; `PATCH /watch/artists/{follow_id}` `{ followed?, notify?, monitoring?: MonitorPatch }`: `followed` true/false follows or unfollows (monitoring stays), `monitoring.mode` `disabled` stops monitoring (the follow stays), other `monitoring` fields start or change it (`null` inherits again). Turning both off removes the row; the answer is its last state. `DELETE /watch/artists/{follow_id}` (204): stop following and monitoring. Another person's id is 404.
- `POST /watch/artists/{follow_id}/pause` (`collections.use`): monitoring paused by you (`monitoring_paused_reason: person`): the artist isn't refreshed, nothing is notified or acquired for it (its artist collection is paused too), nothing is removed; emits `watch.monitoring_paused`. `POST …/resume`: emits `watch.monitoring_resumed`; 409 `details.limit` when the limit leaves no room (a pause made by a lowered limit, `cap`, ends by itself when there's room again). `POST …/refresh` (202): `{ job }` (kind `refresh`, `params.follow_id`) or `{ refreshed_at }` when refreshed minutes ago; 409 `no_catalog_identity` without a catalog id.
- `POST /watch/releases/{release_group_id}/monitor` (201, `collections.use`): monitor a release group, owned or not: your `release_group` collection (body `ReleaseMonitorIn`: `preferred_edition_id` (an edition of it), `mode`, `acquisition_mode`, `profile_id`; within `max_monitored_releases_per_user`). Monitoring it again updates and restores the same collection. `DELETE` (204: archived, nothing removed; 404 when you don't monitor it), `POST …/pause`, `…/resume` (the collection), `…/refresh` (202 `{ job }` or `{ refreshed_at }`). `GET /watch/releases/{release_group_id}/monitoring` → `{ release_group_id, title, monitored, collection_id, mode, state, acquisition_mode, preferred_edition_id, covered_by: { followed_artist_id, name, paused } | null (an artist you monitor whose monitoring includes it), has_catalog_identity, last_checked_at, next_check_at, last_error, server: { monitoring_enabled, max_monitored_releases_per_user, monitored_releases } }`.
- `GET /watch/providers` (`collections.use`): every catalog provider (and ListenBrainz, used for batched detection) as `{ provider, name, configured, capabilities, unavailable: [{ capability, reason }], health: ok | degraded | failing | blocked | unused, requests_today, cap_today, errors_today, throttled_today, blocked_until, last_success_at }`, then providers Sonara can't use (`capability: "*"`).
- `GET /watch/provider-usage?days=7` (`acquisition.manage`): `{ items: [{ provider, day, requests, errors, throttled, blocked_until, cap }] }`, newest day first.
- `GET /watch/enrollment/candidates?limit=` (`collections.use`): what automatic enrollment would do for you with your rules: `{ items: [{ artist_id, musicbrainz_artist_id, name, rule, reason, action: enroll | propose | over_limit }] }` (nothing changes; works before you turn enrollment on).

**The monitoring pass** (`collections.catalog_refresh`, every 30 minutes): due references are claimed most important first (batched detection's finds, then explicit monitoring), leased for 30 minutes and committed one at a time, each in its own savepoint, so a failing reference never stops the others and a restarted worker picks up after the lease. One reference serves everyone who monitors that artist or release. When a reference is due again is adaptive: `watch.interval_due_hours` within `due_window_days` of a release date, `interval_near_hours` for a release within `near_days`, `interval_far_hours` for an active artist (a release within `active_days` or something announced), `interval_inactive_hours` otherwise (a monitor's own shorter `refresh_interval_hours` wins), ±`jitter_pct`. Failures back off from `backoff_min_minutes`, doubling to `backoff_max_hours`, never before a 429 block ends; after three in a row `watch.monitoring_failed` is emitted and the people relying on it find a monitoring issue in the Discovery Inbox. One refresh adds at most `max_discoveries_per_refresh` release groups (the rest on the next one).

**Budgets:** every request counts against the global catalog budget (`collections.catalog_requests_per_run` / `_per_day`) and the provider's daily cap (`watch.provider_requests_per_day`, counted in Redis and rolled up into `monitoring_provider_usage`). A 429 (MusicBrainz: 503) blocks that provider for `backoff_min_minutes`, doubling with each 429 that day. Spent budgets defer work (references keep their due time), never fail it; the first time a daily budget runs out each day, `quota_reached` is logged, `watch.quota_reached` emitted and acquisition managers notified, and people see "refreshes waiting" in their Discovery Inbox.

**Batched detection** (`watch.detect`, daily, `watch.batch_detection`, on by default): one ListenBrainz fresh-releases request (public, no token; `batch_detection_days` before and after today) finds monitored MusicBrainz artists with a release group Sonara doesn't know yet; their references become due now with a higher priority, so a full discography walk happens only when something changed.

**Automatic enrollment** (`/me/collection-preferences` `enrollment`, off by default): rules `favorites`, `top_artists` (your N most played), `min_minutes` (listened at least N minutes), `min_plays`, `followed` (artists you follow, also outside the library), `recommendations` (artists you liked or asked more of in Discover), `playlist_ids`, `min_albums`, `genres`, plus Flow's "Monitor artist" action. Enrollment monitors without following, within your monitoring limit, never an artist you stopped monitoring. When a run would enroll more than `watch.enrollment_confirm_over` artists for you, it proposes them instead: they appear in the Discovery Inbox (`artist_proposal`, with the reason) for you to monitor or dismiss, and aren't proposed again for 30 days.

### Releases (WR)

Release intelligence over the shared catalog (`release_groups`, `release_editions`). Every query applies your library restrictions explicitly (the catalog tables have no row-level security): a release by an artist in the library is visible when that artist is (one of their tracks is in a library you can open), a release by an artist the library doesn't have stays visible (it isn't library content), and with explicit content hidden a release group whose every edition is explicit isn't listed. A release you may not see answers 404 on every route below. Per-person fields (`followed`, `monitored`, `owned`, missing tracks, completion, acquisition) are computed for you only and never show anyone else's follows.

- `GET /watch/releases?lifecycle=&upcoming=&confirmed=&primary_type=&secondary_type=&followed=&monitored=&owned=&missing=&artist_id=&musicbrainz_artist_id=&album_id=&label=&genre=&date_from=&date_to=&q=&sort=date|-date|title|changed&limit=&cursor=`: release groups you may see, keyset-paged (`{ items, next_cursor }`). Filters combine with AND; list filters (`lifecycle`, `primary_type`, `secondary_type`) repeat the key. `upcoming=true` is the lifecycles still to come (`unconfirmed`, `announced`, `scheduled`, `pre_release`, `partially_released`, `delayed`), `false` the rest. `confirmed=true` is a day date from the catalog or an official source; `false` a provisional one (a month, a year, unconfirmed or disputed). `followed`/`monitored` are by an artist you follow or monitor (or a release you monitor), `owned` an edition in your library, `missing` your missing recordings for it. `album_id` finds the release group of a local album (the album page's panel). `label` and `genre` match an edition's label and the group's genres; `date_from`/`date_to` compare the start of the date's period; `q` matches the title or artist. `sort`: `-date` (default, newest first; undated last), `date` (soonest first; undated last), `title`, `changed` (lifecycle changed, newest first). Each item is a release summary: `release_group_id`, `title`, `artist_name`, `artist_id`, `musicbrainz_artist_id`, `musicbrainz_release_group_id`, `primary_type`, `secondary_types`, `date` (`YYYY`, `YYYY-MM` or `YYYY-MM-DD` as the preferred source gives it: never a day nobody gave), `date_precision`, `date_confidence` (`conflicting` when sources' dates are incompatible; both sides are in the date history), `release_timezone` (only when a source stated one; release days otherwise start at midnight UTC), `lifecycle`, `lifecycle_changed_at`, `announced_at`, `released_at`, `checked_at`, `genres`, `album_id`, `artwork_url`, and for you `followed`, `monitored`, `owned`.
- `GET /watch/releases/{id}`: `{ summary, editions, sources, date_history, changes, tracks, completion, collection_id, acquisition, quality, storage, regions }`.
  - `editions`: `{ id, title, format, country, date, date_precision, label, catalog_number, status, track_count, album_id (only when you may open that album), providers }`, oldest first (at most 200).
  - `sources`: the catalog references it's known through, `{ provider, kind: release_group | release, external_id, state: ok | pending | not_found | error, edition_id, checked_at, date }` (no URLs); `date` is the provider's own date for the release (on its release group reference, or on its albums' references for a provider without groups, like Deezer), so a conflict shows both sides.
  - `date_history` (oldest first) and `changes` (newest 50), as in `/history`.
  - `tracks`: the preferred edition's tracklist for you, `{ position, disc, title, recording_mbid, available_since (out earlier than the edition: a pre-released single), owned_track_id, missing_recording_id, state: owned | released | upcoming | requested | missing }`; `completion`: `{ owned, released, total, partial, edition_id }` (`partial`: some tracks are out before the release).
  - `collection_id`: your `release_group` collection for it (monitoring it), if any; `acquisition`: `{ requested, in_progress, sources_available, missing }` for your missing tracks; `quality`: `{ compliance: { <state>: n }, upgrade_available, assessed, owned }`; `storage`: `{ owned, replicated }`; `regions`: as `/availability`, or `[]`.
- `GET /watch/releases/{id}/history?limit=`: `{ dates: [{ observed_at, provider, edition_id, old_value, new_value, old_precision, new_precision, confidence }] (oldest first; a conflict is a row with `confidence` `conflicting` and no edition), changes: [ChangeEvent] (newest first) }`. Change events: `addition` (newly listed, an older release found late, a new edition, a listed tracklist, tracks added), `update`/`correction` (date, status, label, artwork, credits, tracks removed), `removal` (a listing that went away), `lifecycle`; they carry values and titles, never URLs.
- `GET /watch/releases/{id}/availability`: `{ items: [{ region, state: available | preorder | scheduled | unavailable, available_from, providers, edition_ids, preferred }] }` from release events the providers stated (ISO 3166-1, `XW` worldwide, `XE` Europe), your Watch regions first; regions nobody stated aren't listed (unknown). A catalog listing in a region is never a download source.
- Lifecycle: `unconfirmed`, `announced`, `scheduled`, `pre_release`, `partially_released`, `released`, `available`, `delayed`, `cancelled`, `withdrawn`, `unavailable`, `archived` (catalog level; whether you acquired or completed a release is derived, never stored on the shared row). A day date is out once its day begins (in `release_timezone`, else UTC); a month or year date is out when the period ends, or once it has begun and a provider lists the whole tracklist (`available`). A date wholly later than before is `delayed`; a more precise date inside the old period is a refinement, not a delay. A track out earlier on a single makes the album `pre_release` (`partially_released` once some of its editions are out) and counts as released for you before album day. Cancelled and withdrawn releases keep their history; they never delete or replace music.

### Monitoring targets (WS)

A target watches one thing for you; everyone who watches the same thing shares one reference (`external_catalog_references`, keyed by provider, kind and id) and one check of it, and each person gets what their own filters keep. Checks run in the `watch.targets` pass (and on refresh) within the request budget: when it runs out, a check stops, keeps what it stored and stays due (never a failure). Matches are shared change events (`catalog_change_events` with the reference as `source_kind`/`source_id`); what a check records as history rather than news (a feed's back catalog, an artist's older credits, a version already in the library) is never a match.

- `GET /watch/target-kinds`: `{ items: [{ kind, module_type, label, description, available, reason, count, maximum, fields }] }`, each kind (`composition`, `label`, `credit_role`, `search`, `feed`, `channel`, then each installed module target type): available or why not (MusicBrainz off, no service that searches recordings, channels turned off or not built), your count and the cap.
- `GET /watch/targets?kind=&state=active|paused|archived&q=&limit=&cursor=` (archived ones only when asked), newest first; each with its reference's `last_checked_at`, `next_check_at` and `last_error` (plain text, no addresses), `matches` (a count) and, for feeds and channels, `url`.
- `POST /watch/targets` (201): `{ kind, subject: {…}, filters: {…}, name, module_type (kind module only: "<module id>:<type key>"), profile_id, overrides, monitoring (default future), acquisition_mode (default disabled), priority (−100–100) }`. Creating what you already watch answers with that target (an archived one is revived, within the caps). Caps per kind (`watch.max_compositions_per_user`, `max_labels_per_user`, `max_credit_targets_per_user`, `max_searches_per_user`, `max_feeds_per_user`, `max_channels_per_user`, `max_module_targets_per_user`) and in total (`max_targets_per_user`): 409 with `details: { limit, maximum }`. `acquisition_mode` other than `disabled`/`suggest` is for compositions and channels only (422 otherwise); `auto` needs `acquisition.request`.

| `kind` | `subject` | `filters` |
|--------|-----------|-----------|
| `label` | `{ musicbrainz_label_id }` or `{ name }` (one label with exactly that name) | `{ primary_types: [album, single, ep, broadcast, other], date_from: "YYYY[-MM[-DD]]" }` |
| `composition` | `{ composition_id }` (one you can see, with an original artist) | `{ types: [cover, nightcore, daycore, remix, acoustic, instrumental, live, slowed, sped_up, alternate_mix, remaster, re_recording], min_confidence: 0.5–1 (0.75), max_versions: 1–100 (20), max_acquisitions: 0–10 (3) }` |
| `credit_role` | `{ artist_id }` (with a MusicBrainz id) or `{ musicbrainz_artist_id, name }` | `{ roles: [featured, remixer, producer, composer, lyricist, writer, performer, vocalist, instrumentalist, arranger, conductor, mixer, engineer] }` (at least one: roles are opt-in) |
| `search` | `{}` | `{ provider: musicbrainz \| deezer, genre, tag, primary_type, secondary_type, label, date_from, date_to, country, version_type }`: at least one of genre, tag, label or version type; Deezer takes a label or a version type only; a label and a version type don't combine; `composer` is refused (MusicBrainz's search can't filter by it: monitor a composition instead) |
| `feed` | `{ url }` (RSS or Atom, http or https) | `{ keywords: [≤ 10 words] }` (an item must contain one) |
| `channel` | (Watch's video part, WM) | |
| `module` | `{}` | the module type's declared `fields` |

- What each kind checks: a **label** browses MusicBrainz releases on the label since the last check (a new target 90 days back; at most two pages and 20 new release-group lookups a check) and stores them through the catalog; Inbox kind `label_release`. A **composition** searches every recording service for versions of the song (one search per version type for everyone who watches it, answers cached for a day), each result validated like reverse discovery (the same song, says it is that version, names the original artist, a length that fits a speed change); a version already in the library is never offered; `wishlist` and `auto` act on what's found within `max_acquisitions`, your automatic limits and the storage quota; Inbox kind `alternative_version`. A **credit role** target reads the artist's MusicBrainz relationships (for the relationship roles) and the releases they appear on (for `featured`): appearances on other artists' releases are collaborations (`watch.collaboration_discovered`, Inbox kind `collaboration`), their collaborators are proposed (`artist_proposal`, never monitored or followed for you), compilations and Various Artists releases are kept apart, uploader and source-channel credits never count; the first check offers only what's dated within 60 days. A **search** runs at most once per `watch.search_min_interval_hours` (refreshing sooner answers `{ checked_at }`), offers at most `watch.search_results_per_run` results it hasn't offered before (the first run: only recent ones) and stores them in the shared catalog; Inbox kind `search_match`. A **feed** is fetched conditionally (ETag/Last-Modified) every `watch.feed_interval_minutes`; items without audio become unconfirmed announcements (plain text, at most 50 items and 5 MB, no addresses kept; the first fetch offers only the last 14 days); Inbox kind `announcement`. A **module** target calls the module's `watch_check` (no more often than the type's `min_interval_minutes`, never saying who watches); its items are unconfirmed (a release only names a release group the catalog already has, a recording becomes an external recording, the rest are announcements).
- Feed addresses go through the server's outbound rules with private, loopback and reserved networks always refused (also behind a redirect, at most three, each checked); the address is resolved when it is first added and on every fetch. Nothing in an item is fetched, followed or run.
- `GET /watch/labels/search?q=&limit=10` (≤ 25): `{ items: [{ musicbrainz_label_id, name, country, type, disambiguation }] }` for the label form (one MusicBrainz request; 503 when MusicBrainz is off or doesn't answer).
- `GET` / `PATCH /watch/targets/{id}` (`{ name, filters, profile_id, overrides, monitoring, acquisition_mode, priority }`; new search or module filters move the target to that search's reference, 409 if you already watch it), `DELETE /watch/targets/{id}` (204, archives; nothing acquired is removed), `POST /watch/targets/{id}/pause` · `/resume` (409 while over a cap: a lowered cap pauses your newest targets with reason `cap`, never deletes), `POST /watch/targets/{id}/refresh` (202: `{ job }` of kind `watch_refresh`, or `{ checked_at }` when it was just checked; 409 when paused), `GET /watch/targets/{id}/matches?limit=&cursor=` (change events the target found and its filters keep, newest first). Someone else's target answers 404.
- `GET /watch/artist-activity?artist_id=|musicbrainz_artist_id=` (`library.stream`): `{ releases (their own), appearances: [{ release_group_id, title, role, date, source: musicbrainz | library, … }], compilations (apart), collaborators: [{ musicbrainz_artist_id, name, count }], roles_watched, checked_at, target_id (your credit-role target for them), musicbrainz_artist_id }`, from stored data only (no provider request); an artist hidden from you answers 404, neither id 422.
- Events: every match raises `watch.discovery_matched` for its owner; a target with matches gets one notification (category `watch`, unless its profile says to ignore) and `watch.discoveries_changed`; `watch.monitoring_changed`, `watch.monitoring_paused`, `watch.monitoring_resumed` on changes; `watch.catalog_changed` for new feed announcements; `watch.progress` when a refresh job finishes. History (`collection_history`): `target_created`, `target_paused`, `target_resumed`, `target_archived`, `target_matched`, `collaboration_discovered`.

### Videos and external playlists (WM)

**Music videos.** Videos reach you two ways: a YouTube channel you watch (a monitoring target of kind `channel`) or an artist you monitor with `monitor_videos` on (the existing video matching, one recording at a time, never a search for everything by an artist). Videos have no reliable release dates: they're dated by when Sonara found them (`dated_by: "discovery"`). The video catalog stays `music_videos` and the association with recordings `track_video_links`; a discovery only says that a video reached you, which policy applied and where it stands.

- Watching a channel: `POST /watch/targets` with `{ kind: "channel", subject: { channel_url: "https://www.youtube.com/channel/UC…" | "https://www.youtube.com/@name" } | { channel_id: "UC…" } (and optionally `artist_id`, the library artist whose channel it is), filters }`. Sonara reads the channel's public feed (`youtube.com/feeds/videos.xml`, the latest uploads only, about 15) through the checked outbound client (no private or local addresses, conditional requests, a size cap); an `@handle` is looked up once. Off with `watch.channel_feeds_enabled` false (409 `details.reason` `channel_feeds_disabled`); cap `watch.max_channels_per_user`; one feed request however many people watch a channel, every `watch.feed_interval_minutes` at most. Uploads from before you started watching (more than 14 days earlier) aren't shown.
- Channel `filters`: `{ kinds: [official | lyric | acoustic | live | visualizer | alternate] (empty: any, unclassified included; for automatic copies: official only), exclude: [short | interview | promo | teaser | reaction] (default: all five), exclude_words: [≤ 20 words, ≤ 40 characters each], min_duration, max_duration (seconds, when known), policy: notify | external | wishlist | acquire | replicate }`. Unknown keys answer 422. Without `policy`, your monitoring profile's `video_policy` applies, then the target's `acquisition_mode` (`auto` → acquire, `wishlist` → wishlist), then `notify`.
- Policies: `notify` (a `music_video` notification, once), `external` (listed, playable on its service), `wishlist` (saved for later on this page), `acquire` (an authorized local copy, automatic, within the video storage quota, Collections' video cap and the shared acquisition limiter, at most 3 per check; what has to wait is `deferred` with the reason, tried again at later checks, with one notice a day), `replicate` (acquire, and the Storage rules that copy new videos to another location apply; refused when there's none). `acquire` and `replicate` need `acquisition.request` and YouTube authorized for downloads; only the kinds chosen are copied, never unclassified uploads; for monitored artists only videos confirmed as the recording's video are copied.
- `GET /watch/videos?kind=&state=&artist_id=&limit=&cursor=`: your discovered videos, newest discovery first. `kind`: a kind or `unclassified`; `state`: `new`, `notified`, `external`, `wishlisted`, `acquiring`, `acquired`, `deferred`, `dismissed`, `open` (new, notified, external, deferred) or `all` (default: all but dismissed). An item: `{ id (the music video), title, channel, kind, duration, discovered_at, dated_by, artist_id, track_ids (linked recordings you can see), link_statuses: { <track id>: confirmed | suggested }, policy, state, source (youtube …), origin: channel | artist, target_id, message (why it wasn't copied, or waits), url (the video's page), actions }`.
- `POST /watch/videos/{id}/action`: `{ action: link | unlink | wishlist | acquire | dismiss, params: { track_id } }`. `link`/`unlink` need `metadata.edit` (`link` confirms the video as the recording's video); `acquire` needs `acquisition.request` and room in the video storage quota (409 `video_limit_reached`); `wishlist` and `dismiss` are yours to decide. Answers the updated item. 404 for a video that isn't among yours.
- New videos record one shared change event each (`catalog_change_events`, `change_type` `video`) and the system hook event `watch.music_video_discovered` (`{ change_event_id, music_video_id, artist_id, track_id, kind, title, provider }`); your history gets `video_discovered`. Discovery Inbox source `videos` (kind `music_video`, key `video:<id>`, reasons `watches_channel` / `follows_artist`).

**External playlists.** Your playlist subscriptions (YouTube playlists and channels, the other download sources, Spotify, Deezer and TIDAL playlists, feeds) as Watch sees them. Public Deezer playlists (`deezer.com/playlist/<id>`) and public TIDAL playlists (`tidal.com/browse/playlist/<id>`, read with the server's TIDAL app credentials; without them, 422) can now be subscribed to on the Subscriptions page too; like Spotify they're metadata only (missing songs are looked for on YouTube) and `authorize_source` is refused. Spotify is read with each owner's own connection and only reads playlists you own or collaborate on.

- `GET /watch/playlists/external?limit=&cursor=` (`imports.create`): `{ subscription_id, name, provider, source_url, entries, mode, enabled, notify_changes, acquisition_mode, acquisition_origin: subscription | watch, removal_policy, playlist_id, playlist_name, syncs_into_own_playlist, discovery_playlist_id, discovery_playlist_name, last_synced_at, last_changes: { added, removed, reordered, newly_available, metadata_changed, replaced }, last_error, available, limits (what the provider allows, in plain words), behaviours: [notify | import | sync | wishlist | acquire | discovery_playlist] }`, by name.
- `PATCH /watch/playlists/external/{subscription_id}`: `{ notify_changes, acquisition_mode: none | manual_approval | wishlist | automatic, discovery_playlist: bool, playlist_id: uuid | null }`.
  - `notify_changes`: a `playlist_changed` notification per sync that changed something ("2 added, 1 removed, 1 replaced"), the Discovery Inbox (source `playlists`, kind `playlist_change`, key `entry:<id>`: songs not in your library, 30 days), and the playlist gone or back. While it's on, the Subscriptions page's "N new items" notification isn't sent as well.
  - `acquisition_mode` `wishlist`: songs that aren't in your library (and have no probable local copy) go to your wishlist (origin `playlist`, at most 50 per sync, never twice); nothing is downloaded and no acquisition permission is needed. `automatic` chosen here (`acquisition_origin` `watch`) goes through the shared acquisition limiter (`download_jobs.origin.kind` `watch_playlist`): what has to wait keeps a message and is tried at the next sync, with one notice a day. Choosing a mode on the Subscriptions page (`PATCH /subscriptions/{id}`) keeps today's behaviour (`acquisition_origin` `subscription`). A metadata-only subscription accepts only `none`.
  - `discovery_playlist: true` creates "<name>: new finds" with the songs that aren't in your library yet; each sync appends new ones and fills a slot in once its song is in your library. `false` stops it (the playlist stays, as an ordinary one).
  - `playlist_id`: sync into one of your own ordinary playlists (custom or imported; others 422, someone else's 404): songs in your library are added once (a song already there isn't added twice, and one you took out stays out), and the subscription's `removal_policy` becomes `keep` (with `unlink`, only what the sync added leaves when the source drops it). The earlier synchronized copy stays as an ordinary playlist. `null`: back to a new synchronized copy. Unsubscribing never deletes your own playlist.
- `GET /watch/playlists/external/{subscription_id}/changes?limit=&cursor=`: per sync run, newest first: `{ run_id, at, state: completed | failed, trigger, error, availability: unavailable | available_again | null, counts: { added, removed, reordered, newly_available, metadata_changed, replaced }, items: [{ kind, entry_id, title, artist, position, old_title?, old_entry_id?, field? ("playlist_title" when the playlist was renamed at the source), count? (reordered) }] (at most 200) }`. *Replaced*: a song left while another (or another upload of the same song) came in at its place. *Newly available*: the source offers a song again that it marked unavailable. *Metadata changed*: an entry's title, artists or album changed, or the playlist was renamed. A sync that fails because the source says the playlist is gone (deleted, private, not yours on Spotify) is recorded as `availability: unavailable`. Removals never delete your music.
- Subscriptions API additions: `acquisition_mode` accepts `wishlist`; entry status `wishlisted`; `GET /subscriptions/{id}/history` items carry `metadata_changed`, `replaced`, `newly_available`.
- The user hook event `watch.playlist_changed` (`{ subscription_id, playlist_id, sync_run_id, added, removed, reordered, newly_available, metadata_changed, replaced, available? }`) goes to your own webhooks and workflows after every sync that changed something (with or without `notify_changes`); your history gets `playlist_changed`.

### Calendar, reminders, notifications and calendar feeds (WN)

A release summary here is the one `GET /watch/releases` returns, plus `acquisition_mode` (yours for it: the release's monitoring, else the artist's; null when nothing monitors it). Dates keep their precision: a month or year date is never shown or reminded as a day. "Today" and "this week" are in your time zone (`GET /me/preferences` `timezone`; UTC when unset). Content restrictions apply to every list, the calendar, reminders, notifications and feeds: a restricted person sees releases of library artists they may see only, and none whose editions are all explicit when explicit music is hidden for them.

- `GET /watch/upcoming?days=90&followed=&monitored=&genre=&label=&primary_type=&confirmed=&artist_id=&limit=100` (`days` 1–365, `limit` 1–500) → `{ items: [ReleaseSummary] }`: releases still to come for what you follow or monitor (artists by library id or MusicBrainz id, monitored releases, releases you set reminders for), soonest first. A day date from today on; a month or year date while that period isn't over and the release isn't out, after the dated releases of its period; cancelled, withdrawn, unavailable and archived releases are left out. `confirmed=true`: day dates whose confidence is `official` or `catalog` only; `false`: the rest.
- `GET /releases/upcoming?limit=&cursor=` (Collections, `collections.use`) keeps its item shape and is now the same query filtered to what you monitor (WX33): a month or year date counts while its period isn't over and sorts after the dated releases of that period (it used to sort first); releases your restrictions hide are left out; an invalid cursor answers 400.
- `GET /watch/calendar?start=&end=&followed=&monitored=&genre=&label=&primary_type=&confirmed=&acquired=&missing=&videos=&artist_id=` → `{ start, end, timezone, days: [{ day, releases: [ReleaseSummary], videos: [Video], albums: [LocalAlbum] }], bands: [{ precision: month | year, label: "2026-05" | "2026", releases, albums }], local_only, videos_unavailable }`: releases whose date (at its precision) falls between `start` and `end` inclusive (at most 400 days, else 422). Day dates are in `days` (sorted by artist, then title); month and year dates in `bands` (the web shows them as "Sometime in May 2026" / "Sometime in 2026"; month bands before the year's band). `acquired`: you have an edition in your library; `missing`: out, not cancelled, and not in your library. `videos=true` adds music videos on the day they were found (videos have no reliable release dates; `videos_unavailable` true while this server's videos aren't built). `local_only` true when there's no catalog data for you: `albums` are then your library's albums by their tagged date (`{ album_id, title, artist_id, artist_name, date, precision: day | year }`; your followed and monitored artists' when you have any).
- `GET /watch/reminders?state=pending|sent|cancelled|skipped&release_group_id=` → `{ items: [{ id, release_group_id, offset_days, due_on, state, origin: auto | user | flow, sent_at, precision, date_seen, release: ReleaseSummary }] }`, soonest first (reminders waiting for a day last; without `state`, every reminder but cancelled ones; at most 500). `due_on` is a day in your time zone, null while the release's day isn't known (`precision` month or year: the reminder waits for the day).
- `POST /watch/reminders` (201): `{ release_group_id, offsets: [days before, 0–365, at most 5] | null }` → the release's reminders (`{ items }`). With `offsets`, the release's reminders become exactly those (others are cancelled); null: your offsets (`preferences.watch.reminder_offsets`, else the server's `watch.reminder_offsets_days`). An offset whose day already passed is stored as `skipped`. 409 for a release already out, cancelled or withdrawn; 404 for one you can't see. Records `reminder_created`.
- `DELETE /watch/reminders/{id}` (204): cancel one of your reminders (404 for anyone else's). Records `reminder_cancelled`.
- Automatic reminders (origin `auto`, your offsets) are created when you follow or monitor an artist with releases still to come and when a release still to come is announced to you, unless you turned reminders off (`preferences.watch.reminders`), the follow's notifications are off, or the artist's monitoring profile turns `reminders` off or sets `reminder_offsets`. A reminder you cancelled never comes back by itself.
- When a release's date changes, its reminders follow (a reminder already sent fires again for the new date; one whose day passed is skipped) and you get one "new date" or "delayed" notification per new date; when it's cancelled or withdrawn, its reminders are cancelled and you're told once. The `watch.reminders` pass (every 10 minutes) sends reminders due today where you are: "comes out tomorrow" / "in N days" (`reminder`) and "Out today" (`release_day`; a date passing isn't availability). If several of one release are due at once, only the closest to the release is sent.
- `GET /watch/digest` → `{ frequency: instant | daily | weekly, chosen: … | null (null: the server's default), server_default, available (the server offers digests: `watch.digest_frequency` isn't off), muted (you muted the `watch` category) }`. `PUT /watch/digest`: `{ frequency: "instant" | "daily" | "weekly" | null }` → the same (422 otherwise). Copied from your Collections choice when Watch arrived.
- `GET /watch/calendar-feeds` → `{ items: [{ id, name, prefix, filters, created_at, last_used_at, revoked_at }] }` (active first; tokens are never listed). `POST /watch/calendar-feeds` (201): `{ name (1–100), filters: { followed_only, monitored_only, primary_types: [album | single | ep | broadcast | other], genres: [≤ 20], labels: [≤ 20] } }` → the feed plus `token` and `url` (`<public URL>/api/v1/public/calendar/<token>.ics`), in this answer only. 422 for unknown filter keys; 409 when `watch.calendar_feeds_enabled` is false or the cap `watch.max_calendar_feeds_per_user` is reached (`details: { limit, maximum }`); `demo_restricted` (feature `public_sharing`) for demo guests. `DELETE /watch/calendar-feeds/{id}` (204): revoked at once (calendar apps get 404 from then on); deleting a revoked feed removes it from the list.
- `GET /public/calendar/{token}.ics` (no session; the public limiter, 240 requests a minute per address, else 429) → `text/calendar; charset=utf-8` (`Cache-Control: private, max-age=900`): an RFC 5545 calendar (`PRODID:-//Sonara//Release calendar//EN`, `METHOD:PUBLISH`, refresh every 12 hours) of the feed owner's releases with a known day from 30 days ago to a year ahead, as the owner may see them now (their follows, monitoring, reminders, restrictions and the feed's filters). One all-day `VEVENT` per release group: `UID:<release group id>@sonara`, `DTSTART;VALUE=DATE`, `SEQUENCE` = the number of date changes recorded (plus one once cancelled), `SUMMARY` "Artist – Title", `STATUS` `CONFIRMED`, `TENTATIVE` (date unconfirmed or conflicting) or `CANCELLED` (cancelled or withdrawn, so subscribed calendars drop it), `TRANSP:TRANSPARENT`. Month and year dates aren't events. No artwork and no stream, download, storage or provider links. Unknown and revoked tokens, a deactivated owner, an owner without `library.stream` and feeds turned off on the server all answer the same 404. Only a SHA-256 hash of the token is looked up (an encrypted copy lets the owner copy the address again until it's revoked); `last_used_at` is updated at most every 5 minutes.

### Release Radar, generated playlists and the Discovery Inbox (WD)

**Release Radar** is a smart playlist with generator `release_radar`, kept for you once you turn it on (`preferences.watch.radar.enabled`; off by default). It holds owned recordings released within `age_days` (by the release's own date in your time zone; a month- or year-only date counts only when the whole month or year is inside the window, a reissue by its original date) from artists you follow or monitor, songs you monitor, artists you told Discover you like and, with personalization on, artists you liked or play most, artists related to those and your most played genres. `explicit: false` leaves explicit recordings out, `exclude_played` leaves out what you've played, `max_per_artist` caps each artist, and recordings you rejected (a "not interested" in Discover or an ignored Inbox item) never come back. A recording on several releases is listed once. Its rules are Watch's: editing them through `PUT /smart-playlists/{id}` answers **409**; change the Radar's settings instead.
- `GET /watch/radar` → `{ enabled, playlist_id, refreshed_at, next_refresh_at, entries: [{ track_id, title, artist, artist_id, album, album_id, release_date, date_precision, reasons: [{ code, text }] }], suggestions: [Suggestion], settings, reasons }`. `enabled: false` (and no playlist) until you turn it on; the first `GET` after that builds it. `settings` are the effective ones: `{ enabled, size, age_days, refresh_hours, max_per_artist, explicit, owned_only, include_suggestions, exclude_played, exclude_rejected: true, snapshots, snapshot_weeks, personalization, external_playback: { available: false, reason }, server: { size, age_days, refresh_hours, snapshot_weeks } }` (yours over the server's `watch.radar_*`). `reasons` say what this Radar is built from; listening reasons are left out while personalization is off.
- **Suggestions** sit beside the playlist, never in it (with `include_suggestions`): release groups in the catalog dated to the day within the window that you don't own (`{ kind: "release", item_key, release_group_id, title, artist_name, date, date_precision, …, playable: false, why_unavailable, reasons }`), then Discover's new releases (and, with personalization, this week's picks) as `{ kind: "recording", item_key, external_recording_id, title, artist_name, album, date, explicit, playable: false, why_unavailable, reasons }`. Your content restrictions and `explicit` apply to both. Sonara doesn't play music from outside your library (`external_playback.available` is always false; Spotify is metadata only).
- `POST /watch/radar/refresh` → the Radar, rebuilt now. **409** while it's off; **429** `rate_limited` past 6 refreshes an hour.
- `GET /watch/radar/snapshots` → `{ items: [{ playlist_id, name, created_at, entries, week }] }`, newest first. With `snapshots` on, the hourly pass copies the Radar once a week (your week, your time zone) into a playlist of yours of kind `snapshot` ("Release Radar, week of 2026-12-07"; it can be shared to view, not to edit); empty weeks are skipped and snapshots older than `snapshot_weeks` are deleted.
- The refresh period is `refresh_hours` per playlist (yours, else `watch.radar_refresh_hours`); the `watch.radar` pass refreshes due Radars and other generated playlists with their own period, releases generated playlists whose owner turned them off, and takes snapshots.

**Generated playlists** are smart playlists Watch keeps for you, each with a `generated` key; they appear in your library like any other smart playlist.
- `GET /watch/playlists/generated` → `{ items: [{ key, label, description, enabled, playlist_id, refresh_hours, refreshed_at, available, reason, distinct_recordings }] }` for `release_radar`, `new_releases`, `followed_artists`, `monitored_artists`, `this_week`, `this_month`, `recently_added_releases`, `new_covers`, `new_remixes`, `new_nightcore`, `newly_available_originals`, `newly_completed_albums`, `older_discoveries`, `unplayed_new_music`. A playlist you turned on but deleted is made again, and one you turned off elsewhere is released. `available: false` with a `reason` when a rule it needs is missing on this server. New music videos have no playlist: they're in the Watch videos view.
- `PUT /watch/playlists/generated/{key}`: `{ enabled, keep: true, refresh_hours (1–720) | null, distinct_recordings | null }`. Turning one off with `keep` leaves an ordinary smart playlist (its rules stay; Watch stops managing it); `keep: false` deletes it. `refresh_hours` null follows the library's smart playlist refresh; `distinct_recordings: false` lists every copy of a recording (default true: one per recording by MusicBrainz id or ISRC). `release_radar` turns the Radar on or off.
- `POST /watch/playlists/generated/{key}/refresh` → the playlist's state. **409** while it's off. Unknown keys answer **404**.

Smart playlist rule fields (`GET /smart-playlists/fields`) added for these: `release_date` (date: `in_last` / `not_in_last` days, `before` / `after`, `empty` / `not_empty`; the release's own date as above, unknown dates match only `empty`), `artist_followed`, `artist_monitored` and `composition_monitored` (bool, `eq`: one of the recording's artists you follow / monitor, a monitored composition it records). They use the owner's follows, not listening history. `sort` gains `release_date`.

**The Discovery Inbox** gathers what Watch found for you: release changes (WR), monitoring targets' and collaborations' matches (WS), music videos and playlist changes (WM), the release schedule (WN), and Collections' acquisition opportunities and approvals (`collections.use`). Each item has a stable `item_key` (such as `rg:<release group id>`, `video:<id>`, `missing:<id>`; the same item from two sources is merged), so dismissing, snoozing or ignoring it survives the next scan (`watch_inbox_state`). A source that fails or isn't built yet is listed in `unavailable` and the rest still shows.
- `GET /watch/discoveries?kind=&state=open|snoozed|dismissed|ignored|done|all&sort=chronological|relevance&since=&artist_id=&q=&limit=&cursor=` → `{ items, next_cursor, counts: { <kind>: n, total } (open items), unavailable: [source] }`. `kind` repeats. An item: `{ item_key, kind, title, subtitle, source, observed_at, reasons: [{ code, text }], actions, playable, release_group_id, artist_id, musicbrainz_artist_id, track_id, external_recording_id, music_video_id, target_id, collection_id, missing_recording_id, change_event_id, score, state, snooze_until, details }`. Kinds: `announcement`, `new_release`, `catalog_addition`, `older_release`, `upcoming`, `collaboration`, `artist_proposal`, `alternative_version`, `search_match`, `label_release`, `music_video`, `playlist_change`, `acquisition_opportunity`, `approval`, `monitoring_issue`. `details` holds ids, names, states and counts (never URLs). A snooze that has passed is open again. `sort` defaults to your `default_sort`.
- **Relevance** (`sort=relevance`, `score` from 0 to just under 2): something you monitor explicitly (an artist, release, song, label or target) always ranks above anything speculative, unless your `monitoring_priority` weight is 0; within each tier your `relevance_weights` (0–5 for `artist_affinity`, `listening_frequency`, `favourites`, `genres`, `version_preferences`, `recency`, `monitoring_priority`, `match_confidence`, `collection_requirements`, `source_reliability`, `audio_quality`, `storage_availability`) weigh the item. With personalization off the listening factors (the first five) weigh nothing and listening reasons (`likes_artist`, `listens_often`, `favourite_genre`, `related_artist`, `played` …) are dropped. Popularity isn't a factor. Reasons are yours only.
- `GET /watch/discoveries/{item_key}` (the key percent-encoded; **404** if it isn't in your inbox).
- `POST /watch/discoveries/{item_key}/approve` (`{ params }`), `…/dismiss`, `…/snooze` (`{ until }`: in the future, at most 365 days ahead, else 422), `…/ignore` (never show it again; for a Discover recording also tells Discover you're not interested), `…/done`, `…/restore` (open again) → the item (`approve`: `{ item_key, action, state, result }`).
- `POST /watch/discoveries/actions`: `{ item_keys (1–100), action, params, snooze_until }` → `{ done: [item_key], failed: [{ key, error, message }] }`; each item is applied on its own. Actions an item offers are in its `actions`: `acquire` and `wishlist` (Collections' missing-recording actions, the Wishlist or a release request; `params.acquisition_mode` `ask` | `wishlist` | `auto` for a release, default `ask`), `approve` (a pending approval; an artist proposal monitors the artist), `monitor_artist` (`params.settings`), `monitor_release`, `monitor_composition`, `remind` (`params.offsets`), `add_to_playlist` (`params.playlist_id`: an owned recording, or an external recording as a reference), plus `dismiss`, `snooze`, `ignore`, `done` and `restore`. `play`, `preview`, `view_source` and `adjust_profile` happen in the app (422 here). Actions call the same services and checks as elsewhere (permissions, caps, demo mode, acquisition restrictions); a finished action marks the item done. Restricted artists and recordings never appear and answer 404.

### Monitoring profiles, Flow, Rewind and privacy (WP)

Monitoring profiles are collection profiles (`/collection-profiles`): old profiles stay valid, the official ones stay read-only (copy to edit). Effective settings resolve, most specific first: the target's or follow's own level (its `overrides`; a target's `priority`, `monitoring` and `acquisition_mode` columns too) → the target's or follow's profile → the collection's profile → your default monitoring profile (`preferences.watch.default_profile_id`) → your library defaults (Collections' defaults, and your Watch preferences' `reminders`, `reminder_offsets`, `regions`) → the server's (Watch's are conservative: notify, never automatic). Administrator limits apply last. Profiles that need review, and ones you can't see, are skipped. Collections' own effective monitoring settings (an artist's, a collection's) gained the `default_profile` level too.

- New profile keys (`settings`, all optional): `actions: { <type>: auto | ask | wishlist | notify | ignore }` per discovery type (`default`, the release types `album`, `single`, `ep`, `live`, `compilation`, `remix`, …, the version types `cover`, `nightcore`, `daycore`, `acoustic`, `instrumental`, `slowed`, `sped_up`, `alternate_mix`, `remaster`, `re_recording`, and `older_release`, `announcement`, `collaboration`, `label_release`, `search_match`), `reminders`, `reminder_offsets` (1–5 numbers, 0–365 days before), `video_policy: notify | external | wishlist | acquire | replicate`, `video_kinds` (`official`, `lyric`, `acoustic`, `live`, `visualizer`, `alternate`), `collaboration_roles` (`featured`, `remixer`, `producer`, `composer`, …), `regions` (ISO 3166-1), `refresh_priority` (−100–100), `playlist_behaviour` (`notify`, `import`, `wishlist`, `acquire`, `sync`, `discovery_playlist`), and `events` also takes Watch's notification events. Watch's names for existing keys are accepted and stored under the existing name: `version_types` (`versions`), `version_confidence` (`min_confidence`), `max_versions` (`max_versions_per_composition`), `priority` (`refresh_priority`), `collaborations` (`collaboration_roles`); both names with different values is a 422. Portable profiles carry them too; an imported `video_policy` of `acquire` or `replicate` arrives as `notify` (listed in the review).
- An action never asks for more than the effective acquisition mode allows (`disabled` and `suggest`: `notify`), so the acquisition limits (no `acquisition.request`: wishlist; automatic acquisition off on the server: ask) reach the actions map; `video_policy` `acquire` / `replicate` becomes `wishlist` under the same limits. A type the map doesn't name: `ignore` for an excluded release type, `notify` for a release type the profile doesn't monitor or a version type it doesn't collect, else `default`, else what the acquisition mode allows. Music videos follow `video_policy`.
- `GET /collection-profiles/effective?follow_id=|target_id=|collection_id=` (`collections.use`; none: your defaults): `{ subject: { kind, id, … } | null, settings: { <key>: { value, source, limited? } }, profile_id, chain: [{ level, profile_id, name, official_key?, applied, skipped? }], limits }`. `source` is `target`, `follow`, `target_profile`, `follow_profile`, `collection`, `collection_profile`, `default_profile`, `library`, `server` or `mode`; `limited` is `acquisition_permission`, `auto_acquire_disabled`, `manual_mode`, `acquisition_mode` (an action lowered under the acquisition mode), `server_limit` or `server_interval`. Watch's names come out under both names. Only your own follows, targets and collections (404 otherwise); one id at a time (422).
- `POST /collection-profiles/{id}/copy` (201, `collections.use`): `{ name }` (default "<name> (copy)"): your own editable copy of a profile you can see (official ones included), lowered to the server's limits, without another person's storage location or a quality profile you can't use; a copy of a profile that needs review needs review too. Counts against your 100 profiles.
- `GET /collection-profiles/options` gained `watch: { action_types, actions, video_policies, video_kinds, collaboration_roles, playlist_behaviours, notify_events, defaults }`.
- Official profiles (`official_key`, in this order): `casual_listener`, `release_day_collector` (new), `audiophile` (now named Flexible Audiophile), `discography_collector` (new), `nightcore_enthusiast`, `music_video_collector` (new), `independent_explorer` (new), `minimal_storage` (now Minimal Storage Listener), `cloud_streaming` (now Hybrid Cloud Listener), then Collections' `album_collector` and `completionist`. Casual Listener now monitors future releases (it was `selected`); Nightcore Enthusiast also collects covers; Minimal Storage Listener notifies and keeps within 5 GB. Only Release Day Collector (besides Album Collector) acquires automatically, and only where the server and your permissions allow. They are published as `collection_profile` templates in Sonara-Templates.

**Flow.** Entities: `release` (key `release_group_id`; people with `collections.use`): `id`, `title`, `artist`, `artist_id`, `musicbrainz_artist_id`, `musicbrainz_release_group_id`, `type` (the discovery type: a secondary type that is a release type, else the primary type), `types`, `release_date` (as precise as known), `date_precision`, `date_confidence`, `lifecycle`, `upcoming`, `available`, `confirmed`, `genres`, `announced_at`, `released_at`, `days_until` (day dates only, in the owner's time zone), `followed`, `monitored`, `in_library` (for the workflow's owner); `monitoring_target` (key `target_id`; its owner and system workflows only). Fields (group "Watch"): `artist.followed`, `release.type`, `release.types`, `release.lifecycle`, `release.release_date`, `release.date_precision`, `release.date_confidence`, `release.days_until`, `release.confirmed`, `release.upcoming`, `release.available`, `release.in_library`, `release.followed`, `release.monitored`, `release.genres`, `release.artist_id`, `monitoring_target.kind`, `monitoring_target.paused`, `monitoring_target.priority`, `discovery.confidence`. Actions (group "Watch"; as the person, with the route's permission, the person's caps and the step's origin): `action.watch.follow_artist` (`library.stream`; with `monitor`, `collections.use`), `action.watch.monitor_release`, `action.watch.monitor_composition`, `action.watch.create_search`, `action.watch.refresh` (a target, release or artist), `action.watch.apply_profile` (to a target, or as your default), `action.watch.pause`, `action.watch.resume`, `action.watch.create_reminder` (`library.stream`; origin `flow`), `action.watch.discovery_wishlist` (`library.stream`), `action.watch.report` (a `watch_report` job, `params: { user_id, period: week | month | year }`, key `watch:report:<user id>:<period>`; its result: `{ period, start, end, counts, upcoming, discovered, discovered_count, active_artists, reminders_due, text }`). Monitoring an artist already in the library, a collection's profile, playlists, acquisition, quality and notifications use the existing actions. Parts of Watch not on the server yet fail the step with `not_supported`.

**Rewind.** Reports gained `watch_insights: { discovery: [card], acquisition: [card], playback: [card] } | null` (null without Watch activity; the three never mixed). Cards: `watch_artists_followed` (`count`), `watch_releases_discovered` (`count`, `examples`), `watch_most_active_artist` (`artist`, `releases`; at least two), `watch_versions_discovered` (`count`, composition targets), `watch_videos_discovered` (`count`), `watch_genres` (`genres: [{ genre, releases }]`, `releases`), `watch_release_day_acquisitions` (verified acquisitions on the release's day or the next, day dates only), `watch_preferred_quality` (`count`), `watch_new_favorites` (`count`, `tracks`), `watch_release_to_listen` (`releases`, `median_days`, `fastest`; day dates and your own listening only). Each can be turned off in `preferences.rewind.hidden_cards`; share cards stay off by default.

**Privacy.** `GET /me/export` gained `watch: { follows, targets, reminders, notifications_sent, discovery_inbox, calendar_feeds (never a token), generated_playlists, radar_snapshots, history, preferences }`. `DELETE /me/watch-data?scope=history|all` (any signed-in person, for themselves): `history` (default) deletes your monitoring history (history rows with Watch's and monitoring's actions), reminders already sent or cancelled, the notification ledger, Discovery Inbox decisions and Radar snapshots; `all` also stops your monitoring (collections are archived, never their music), deletes your follows, targets, all reminders and calendar feeds (their links stop working) and `preferences.watch`; generated playlists stay as ordinary smart playlists. Answers `{ deleted: { <kind>: count } }`. Music, your playlists, likes, listening history and collections stay.

### Events

- Hook events (modules, event webhooks, Flow triggers, group "Watch"). System scope (shared catalog; people also need `collections.use`; modules `library:read`): `watch.release_date_changed`, `watch.release_delayed`, `watch.release_cancelled`, `watch.release_available`, `watch.catalog_changed`, `watch.collaboration_discovered`, `watch.music_video_discovered`, `watch.monitoring_failed`, `watch.quota_reached`. User scope (to the person concerned only): `watch.monitoring_paused`, `watch.monitoring_resumed`, `watch.release_approaching`, `watch.release_due`, `watch.discovery_matched`, `watch.playlist_changed`. Payloads carry ids, names, dates and states, never URLs, paths, tokens or listening data. The existing `artist.followed`, `artist.monitoring_enabled`, `artist.monitoring_disabled`, `release.discovered` (the announcement), `release.edition_discovered`, `artist.discography_updated` and `album.completed` stay.
- Real-time (`/ws`, `/events`), channel `watch` (`library.stream`; API keys `library:read`), to the people concerned only: `watch.progress` (`{ job_id, kind, state, progress }`, throttled), `watch.release_changed` (`{ release_group_ids, count, change }`, batched per pass), `watch.discoveries_changed` (`{ count, kinds }`), `watch.reminder_due`, `watch.monitoring_changed`, `watch.radar_updated`. They are hints to refetch; after a reconnect, refetch the REST state.
- Notifications: category `watch` (`library.stream`, digest-capable; the server default is `watch.digest_frequency`, your choice `GET`/`PUT /watch/digest`): release announced, date changed, delayed, cancelled, release day, out, reminders, discoveries, collaborations, music videos, playlist changes and monitoring problems, each once per person and piece of news (`watch_notification_ledger`: a release announced by three providers or two workflows notifies once; a new date is news once per date). A notification's `data` carries `{ kind: "watch", event, severity: info | warning | error, subject_key, release_group_id?, artist_id?, … }` and `link`, an in-app path (`/watch/releases/<id>`), never an external URL; no tokens or signed links. You choose per kind (`preferences.watch.events`), per artist (the follow's `notify`; a pause you chose silences it) and per profile (`notify`, `events`). Unread notifications about the same release and kind merge (`count`); announcements, discoveries, collaborations and videos merge per artist and day. While you get Watch as a daily or weekly digest, everything but monitoring problems and administrator alerts is held for the `watch.digest` pass (hourly), which sends one "Watch today" / "Watch this week" notification counting each release once per kind, from the ledger (nothing is lost when a worker restarts); an empty period sends nothing. During your quiet hours (`preferences.watch.quiet_hours`, your time zone) the in-app notification is written as usual, but webhooks and modules (`notification.created`) get it when the quiet hours end (the hourly digest and the reminder passes deliver them; administrator alerts never wait). Email and Web Push are available through a notification module. Since Phase 37 the Collections digest no longer counts new and upcoming releases or monitoring started, paused or unavailable: Collections notifications it doesn't count (those, approvals, reviews, limits) are sent at once instead of being held.
- API keys: `/watch/*` is `library:read` / `library:write`, like the library.

### Settings group `watch` (`acquisition.manage`)

`GET` / `PUT /settings/watch` (new knobs; monitoring's existing caps stay in `collections`): `{ "batch_detection": true, "batch_detection_days": 30, "provider_requests_per_day": { "musicbrainz": 2000, "deezer": 2000, "listenbrainz": 24 } (under the total collections.catalog_requests_per_day), "interval_due_hours": 4, "due_window_days": 3, "interval_near_hours": 24, "near_days": 30, "interval_far_hours": 168, "active_days": 180, "interval_inactive_hours": 336, "jitter_pct": 15, "backoff_min_minutes": 60, "backoff_max_hours": 168, "release_retry_hours": [1, 6, 24, 72], "max_followed_artists_per_user": 500, "max_targets_per_user": 100, "max_compositions_per_user": 50, "max_labels_per_user": 25, "max_credit_targets_per_user": 10, "max_searches_per_user": 10, "max_feeds_per_user": 25, "max_channels_per_user": 25, "max_module_targets_per_user": 25, "max_discoveries_per_refresh": 50, "search_results_per_run": 25, "search_min_interval_hours": 24, "feed_interval_minutes": 360, "channel_feeds_enabled": true, "enrollment_confirm_over": 10, "calendar_feeds_enabled": true, "max_calendar_feeds_per_user": 5, "reminder_offsets_days": [7, 1, 0], "radar_refresh_hours": 24, "radar_size": 50, "radar_age_days": 14, "snapshot_keep_weeks": 8, "digest_frequency": "daily", "change_events_days": 400, "ledger_days": 400, "inbox_state_days": 365, "usage_days": 90 }`. Schedules (`/settings/schedules`): `watch.detect` (daily; with monitoring and batched detection on), `watch.targets` (10 min), `watch.reminders` (10 min), `watch.digest` (hourly), `watch.radar` (hourly), `watch.cleanup` (daily); each pass skips cheaply while nothing uses it. `collections.history_days` now defaults to 400.

---

## Planned endpoints

| Area | Endpoints | Phase |
|------|-----------|-------|
| Search filters | Structured filters and natural-language queries ("electronic from the 2010s", "unplayed", "flac") as genre, play and quality data become available | 3–6 |
| Real-time | `GET /events` (SSE) | 5 |
| Subsonic | `/rest/*` OpenSubsonic compatibility | post-1.0 |

---

## Storage ✅ (`storage.manage`, Phase 31)

Sonara Storage keeps media on more than the server's own disks: S3-compatible services (Amazon S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO, Garage, Google Cloud Storage's XML API, others) and SMB/NFS shares mounted into the container. A **provider** is an account or endpoint with its credentials; a **location** is a place inside it (a bucket and prefix, or a folder). Everything here needs `storage.manage` (administrators) unless noted, and changes are refused to demo guests (`demo_restricted`, feature `outbound`). Credentials are write-only: no response, log line, audit entry or error repeats them.

### Flavors
`GET /storage/flavors` → `{ "items": [Flavor] }`: the kinds of provider this server can use and the form fields for each.
```json
{ "kind": "s3", "flavor": "r2", "label": "Cloudflare R2", "description": "…",
  "fields": [ { "key": "account_id", "label": "Account ID", "type": "string", "required": true, "placeholder": null,
                "help": "…", "options": null, "target": "options" },
              { "key": "secret_access_key", "label": "Secret access key", "type": "secret", "required": true,
                "placeholder": null, "help": "…", "options": null, "target": "credential" } ],
  "defaults": { "endpoint_url": null, "region": "auto", "addressing_style": "auto" },
  "capabilities": ["content_md5", "cors_config", "delete", "head", "list", "multipart_upload", "presigned_urls", "…"],
  "storage_classes": [ { "name": "STANDARD_IA", "label": "Infrequent Access", "needs_restore": false, "minimum_days": 30 } ],
  "notes": ["R2 has no versioning and no archive classes; Infrequent Access needs no restore."], "module": null }
```
- `type` ∈ `string`, `secret`, `number`, `boolean`, `select`.
- `target` says where a field's value goes: a provider field (`provider`), `provider.options` (`options`), or the credential (`credential`).
- `capabilities` are what Sonara assumes before testing; a connection test detects the real ones.
- `enforcement` (Phase 34): what each delivery method could enforce on this flavor, before any location exists: `{ "direct", "proxied", "gateway" }`, each a DeliveryCapability (see "Quota enforcement capabilities").
- Kinds and flavors: `local` (`disk`, `smb`, `nfs`), `s3` (`aws`, `r2`, `b2`, `wasabi`, `minio`, `garage`, `gcs`, `generic`), and `module` (`<module id>:<key>`, from enabled modules).

### Providers and credentials
**Provider**
```json
{ "id": "uuid", "name": "Backblaze", "kind": "s3", "flavor": "b2", "builtin": false,
  "endpoint_url": null, "region": "us-west-004", "addressing_style": "auto", "allow_private_network": false,
  "has_ca_certificate": false, "connect_timeout_s": 5, "read_timeout_s": 30, "max_attempts": 3, "options": {},
  "pricing": { "currency": "USD", "per_gb_month": 0.006, "per_gb_egress": 0.01, "free_egress_multiple_of_stored": 3,
               "source": "preset", "preset": "b2", "preset_as_of": "2025-06-01" },
  "credential": Credential, "credentials": [Credential], "locations": 2,
  "last_test_at": "…", "last_test_ok": true, "created_at": "…" }
```
**Credential**: `{ "id", "label", "kind": "static"|"env"|"file"|"none"|"module", "state": "pending"|"active"|"retired", "key_hint": "…7QX2", "reference": { "access_key_env"?, "secret_env"?, "access_key_file"?, "secret_file"? }, "created_at", "activated_at", "last_used_at" }`. Never a value: `key_hint` is the access key's last four characters, and `reference` names variables or files. A location's cloud gateway secrets (Phase 34) are stored as credentials of the location's provider but never listed here, and the credential routes answer `404` for them.

- `GET /storage/providers` → `{ "items": [Provider] }`. The built-in provider "This server" (local, disk) comes first; it can't be changed or deleted (409).
- `POST /storage/providers` → `201 Provider`. Body:
  ```
  { "name", "kind", "flavor", "endpoint_url"?, "region"?, "addressing_style"?, "allow_private_network"?, "ca_certificate"?,
    "connect_timeout_s"?, "read_timeout_s"?, "max_attempts"?, "options"?, "pricing"?,
    "credential": { "kind": "static", "access_key_id", "secret_access_key", "session_token"? }
                | { "kind": "env", "access_key_env", "secret_env" }
                | { "kind": "file", "access_key_file", "secret_file" }
                | { "kind": "none" } | { "kind": "module", "values": {} } }
  ```
  - S3 providers need a credential (`none` for public buckets); it becomes the active one.
  - Endpoints are `https://` with no user name, path or query, and every address they resolve to is checked. Loopback, link-local (cloud metadata), multicast and reserved addresses are refused. Private networks (and plain `http://` on them) need both the `storage.allow_private_endpoints` setting and the provider's `allow_private_network`. `SONARA_STORAGE_ALLOW_LOOPBACK` (development and tests only) allows `127.0.0.1`.
  - Flavors derive their endpoint when they can: R2 from `options.account_id` (or send `endpoint_url` = `https://<account id>.r2.cloudflarestorage.com` yourself), B2 and Wasabi from `region`, AWS uses its regional default. `aws`, `b2` and `wasabi` need `region`; `minio`, `garage` and `generic` need `endpoint_url`.
  - `ca_certificate` is a PEM certificate to trust instead of turning TLS checks off (Sonara never does that).
  - `options` accepts `checksum_mode` (`when_required`, the default, or `when_supported`), `payload_signing`, `list_version` (1 or 2), `account_id`, `multipart_threshold_bytes` and `multipart_part_bytes` (5 MiB–5 GiB), and `config` (module adapters).
  - `pricing` (Phase 34) is the provider's **pricing profile** (see "Pricing profiles"); its locations' own `pricing` overrides it key by key. Null values are dropped; an empty object removes every price.
  - `env` names are environment variables, not Sonara's own `SONARA_*` settings (`SONARA_STORAGE_*` names are fine). `file` paths must be under `/run/secrets`, the config folder or `SONARA_STORAGE_SECRET_PATHS`. Their values are read when used and never stored.
  - Audited as `storage.provider.create`.
- `GET /storage/providers/{id}` → Provider.
- `PATCH /storage/providers/{id}` takes the same fields without `kind`, `flavor` and `credential` → Provider (`storage.provider.update`; cached connections are dropped).
- `DELETE /storage/providers/{id}` → `204`, or `409` while it has locations (`details.locations`).
- `POST /storage/providers/{id}/credentials` body = a credential above plus `label` → `201 Credential`, `pending` (`storage.credential.add`).
- `POST /storage/providers/{id}/credentials/{cid}/test` → TestReport: the endpoint, the credential, then a listing of the provider's first location (or its buckets).
- `POST /storage/providers/{id}/credentials/{cid}/activate` → Provider: the credential becomes active and the previous one retires (`storage.credential.activate`). A retired credential can't be activated again (409).
- `DELETE /storage/providers/{id}/credentials/{cid}` → `204` for a pending or retired credential, `409` for the active one (`storage.credential.delete`).
- `GET /storage/providers/{id}/buckets` → `{ "items": [{ "name", "created_at" }] }`; `409 not_supported` for providers without buckets and for credentials that may not list them (type the bucket's name instead).

### Locations
**Location**
```json
{ "id": "uuid", "name": "B2 archive", "purpose": "general", "provider": { "id": "uuid", "name": "Backblaze", "kind": "s3", "flavor": "b2" },
  "bucket": "my-music", "prefix": "sonara/", "base_path": null, "mode": "read_write", "enabled": true,
  "quota_bytes": null, "priority": 100, "tier": "cold", "media_types": ["audio", "lossless"], "storage_class": null,
  "streaming_mode": "proxied", "url_expiry_s": 300, "max_concurrency": 4, "requests_per_second": null,
  "cache_policy": "default", "fetch_for_analysis": true,
  "pricing": {}, "effective_pricing": { "currency": "USD", "per_gb_month": 0.006 }, "thresholds": {},
  "background_restricted": false, "restricted_reason": null, "enforcement": EnforcementMatrix,
  "health": { "status": "healthy", "checked_at": "…", "error": null, "unavailable_since": null },
  "capabilities": { "list": true, "presigned_urls": true, "checksum_sha256": false, "…": false },
  "used_bytes": 123456, "object_count": 42, "usage_checked_at": "…",
  "library_root": null, "events": { "enabled": false, "configured": false }, "gateway": null,
  "paid_fallback": false, "playback_allowed": true,
  "last_test_at": "…", "last_test_ok": true, "created_at": "…" }
```
- `purpose`: a `library` location holds exactly one library root (`library_root`); `general` ones hold copies, backups and artwork.
- `playback_allowed` (Phase 36, default `true`): `false` makes a general location backup-only: playback never reads a copy or a stored variant there by itself (only a Quality manager streaming one asset on purpose), and its copies don't make a track count as available. A library location always allows playback (`422` for `false`; a location becoming a library location gets `true`). Settable on create and `PATCH`. Protected Sonara Quality backups never play by themselves on any location.
- `gateway` (Phase 34): null, or the location's cloud gateway (see "Cloud gateway").
- `health.status` ∈ `unknown`, `healthy`, `degraded`, `unavailable`. An open circuit shows as `unavailable` at once.
- `capabilities` lists every capability: the flavor's declared set, changed by what connection tests detected.
- `pricing` is the location's own prices (an override); `effective_pricing` its provider's profile with them on top (Phase 34). A location that sets no price of its own keeps its provider's currency, whatever its own `currency` says.
- `enforcement` (Phase 34): see "Quota enforcement capabilities".

Routes:
- `GET /storage/locations?purpose=library|general` → `{ "items": [Location] }`, by priority, then name.
- `POST /storage/locations` → `201 Location`, always **disabled**. Body `{ "provider_id", "name", "purpose"?, "bucket"?, "prefix"?, "base_path"?, "mode"?, "quota_bytes"?, "priority"?, "tier"?, "media_types"?, "storage_class"?, "streaming_mode"?, "url_expiry_s"?, "max_concurrency"?, "requests_per_second"?, "cache_policy"?, "fetch_for_analysis"?, "pricing"?, "thresholds"?, "paid_fallback"?, "playback_allowed"? }`:
  - `priority` 0–10000 (lower is preferred); `tier` ∈ `hot`, `warm`, `cold`, `archive`; `media_types` are content types (empty: all); `storage_class` is one of the flavor's classes; `streaming_mode` ∈ `proxied`, `direct`, `auto`, `gateway` (Phase 34; a new location can't use it yet: it needs its gateway set up first); `url_expiry_s` 30–604800; `max_concurrency` 1–64; `cache_policy` ∈ `default`, `always`, `never`.
  - `pricing`: any key of a pricing profile except `billing_cycle_day` (see "Pricing profiles"); existing documents with `{ "currency", "per_gb_month", "per_gb_egress", "per_gb_ingress", "per_1k_class_a", "per_1k_class_b", "minimum_storage_days" }` keep working unchanged. `thresholds`: `{ "monthly_cost_warning", "daily_egress_gb_limit", "restrict_background", "count_estimated" }`. All optional.
  - S3 locations need `bucket`; two locations in one bucket can't have overlapping prefixes.
  - Local locations need `base_path`: an existing folder inside a library base, the data folder or `SONARA_STORAGE_LOCAL_BASES`. It can't be the data folder itself, and it never overlaps a library, another location, or Sonara's config, cache, artwork or backup folders (a copy inside a library would be scanned as new music).
  - `purpose: "library"` on a remote location makes a library location without a library yet: test and enable it, then add it as a library (`POST /library/roots` with `storage_location_id`). A folder on this server becomes a library location by adding the library by its folder; this route refuses `purpose: "library"` for local locations (`422`).
  - Audited as `storage.location.create`.
- `GET /storage/locations/{id}` → Location.
- `PATCH /storage/locations/{id}` takes the same fields without `provider_id`, plus `gateway` (see "Cloud gateway") → Location (`storage.location.update`). Changing `bucket`, `prefix` or `base_path` disables the location until it's tested again, and is refused (409, `details.references`) while files are stored there. A location holding a library can't move, change `mode` (change the library's `read_only` instead) or stop being a library location.
- `DELETE /storage/locations/{id}` → `204`, or `409` with `details.references: { library_root, copies, cache_entries, rules, jobs, videos, artwork, backups, archives }` while anything uses it. `library_root` is `{ "id", "name" }` or null; the others are counts (`jobs`: unfinished jobs).
- `POST /storage/locations/{id}/test` → TestReport. The result is recorded on the location and in its health history, and detected capabilities are stored.
- `POST /storage/test` body `{ "provider": ProviderIn with its credential, "location": LocationIn without provider_id }` → TestReport for a provider and location that aren't saved. Nothing is stored and the test objects are removed.
- `POST /storage/locations/{id}/enable` → Location; `409 test_required` unless the last test passed within 24 hours.
- `POST /storage/locations/{id}/disable` → Location; `409` for a location holding a library (disable the library instead). Both audited (`storage.location.enable|disable`).
- `GET /storage/locations/{id}/health?days=7` (1–30) → `{ "items": [{ "checked_at", "ok", "latency_ms", "error_kind", "message" }] }`, newest first: probes, connection tests and circuit transitions, kept 30 days.
- `POST /storage/locations/{id}/usage/refresh` → Location. Recomputes `used_bytes` and `object_count` (a library folder counts its audio files; anything else is listed), records today's snapshot and checks the quota: `storage.quota_exceeded` and a notification, once per crossing.
- `GET /storage/locations/{id}/browse?prefix=&cursor=` → `{ "prefixes": ["Artist/"], "objects": [{ "key", "size", "last_modified" }], "cursor": null }`: one level of the location (keys relative to its prefix, 200 objects a page), for choosing a prefix.
- `POST /storage/locations/{id}/events-token` → `{ "url" }`: the address a provider sends bucket notifications to (`SONARA_PUBLIC_URL` + `/api/v1/storage/locations/{id}/events?token=…`). It's shown once; only a hash is kept, and a new one replaces the old.
- `POST /storage/locations/{id}/cors` with an optional `{ "origins": ["https://music.example.com", "http://192.168.1.5:8080"] }` → `{ "ok", "detail" }`. Lets the bucket answer GET and HEAD (with `Range`) from the addresses people open Sonara from, for direct streaming with Web Audio: the given `origins` (at most 10, each `http(s)://host[:port]` with nothing after it, normalized: lowercase host, default port dropped), or without them the request's `Origin` header, plus `SONARA_PUBLIC_URL`'s origin when it's set. Sonara's own rule is replaced; the bucket's other CORS rules stay. `422` for an address that isn't an origin. `ok: false` says why when the provider can't, the location is read-only, or no address is known.
- `GET /storage/media-origins` (any signed-in user) → `{ "origins": ["https://my-music.s3.eu-west-1.amazonaws.com"] }`: the origins direct streaming sends browsers to, which the web server adds to the pages' Content Security Policy.
- `POST /storage/locations/{id}/direct-check` → `{ "url", "expires_at" }`: see "Media origins and the direct playback check".
- `POST /storage/locations/{id}/gateway-check` → `{ "url", "expires_at" }`: see "Cloud gateway".

### Network-aware routing and stored streaming variants (Phase 34)
Settings group `storage_streaming` (`GET`/`PUT /settings/storage_streaming`, `storage.manage` or `system.manage`):
```json
{ "local_networks": ["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
                     "169.254.0.0/16", "fe80::/10"],
  "variants_enabled": false,
  "variant_profiles": [
    { "key": "remote_opus_128", "label": "Remote Opus 128", "codec": "opus", "bitrate_kbps": 128,
      "sample_rate_hz": null, "channels": 2, "quality": "standard", "location_id": null, "enabled": true },
    { "key": "data_saver_opus_64", "label": "Data saver Opus 64", "codec": "opus", "bitrate_kbps": 64,
      "sample_rate_hz": null, "channels": 2, "quality": "data_saver", "location_id": null, "enabled": true } ],
  "variants_on_import": false, "variants_on_request": false, "variant_daily_limit": 500 }
```
- `local_networks` (CIDR, at most 64, normalised): clients there are local, the rest remote. It decides the routing order and which quality preference applies, nothing else.
- Profiles: `key` (`[a-z0-9_]{1,32}`, unique), `codec` (`opus`, `aac`, `mp3`: never lossless), `bitrate_kbps` (32–512), `sample_rate_hz` (`44100`, `48000` or null for the source's; Opus is always 48 kHz), `channels` (1, 2), `quality` (`high`, `standard`, `data_saver` or null; at most one enabled profile per quality), `location_id` (a general-purpose location the variants are uploaded to; null keeps them under `<data dir>/variants`), at most 10. Changing a profile's encoding makes its variants outdated; removing a profile deletes its variants' files at the next sweep.
- `variants_on_import` queues every enabled profile's variant for new files; `variants_on_request` queues one when a stream was transcoded on demand for a profile's quality; `variant_daily_limit` (1–100,000) caps generations a day.
- Each location's `route_local` / `route_remote` (`prefer`, `allow`, `avoid`) are location fields (`POST`/`PATCH /storage/locations`).

Routes (`storage.manage`; changes refused to demo guests):
- `GET /storage/network` → `{ "network": "local" | "remote", "client_ip" }`: where the server thinks this browser is.
- `GET /storage/variants` → `{ "enabled", "made_today", "daily_limit", "profiles": [{ "key", "label", "enabled", "quality", "encoding_key", "counts": { "present"?, "pending"?, "generating"?, "failed"?, "outdated"? }, "stored_bytes" }] }` (profiles no longer configured are listed until the sweep deletes their variants).
- `POST /storage/variants/generate` body `{ "profile", "track_ids"?: [uuid] (≤ 500), "all"?: bool }` → `{ "queued" }`. Files whose variant is current, that are missing, or that are lossy at or below the profile's bitrate are skipped. `409` while variants are off; `404` for an unknown or switched-off profile. Audited as `storage.variants.generate`.
- `POST /storage/variants/sweep` → `{ "outdated", "requeued", "deleted", "orphans" }`: outdated detection now (also every ten minutes, `storage.variants`), and deletion of variant objects nothing uses. Only variant objects are ever deleted; originals are never touched.
- Generation runs in the worker (`storage.variants`): the original is read in place, or downloaded once (a background download: the daily budget and cost restrictions apply), its SHA-256 is recorded when missing, FFmpeg encodes with fixed arguments, and the result is stored and recorded (`audio_variants`, and a `media_asset_locations` row with `asset_type: "variant"` on a location). Three attempts; `storage.variant_generated` (`track_id`, `audio_file_id`, `profile`, `location_id`) is emitted for each variant made.

### Streaming remote files
`GET /tracks/{id}/stream` (see "Streaming & artwork") works the same for files on remote locations. Its copies are tried in order: the copy preferred for streaming (if its location is healthy), this server's cache, the primary copy, other copies by location priority, backup copies last. Phase 34: that order is then sorted by each location's routing preference for where the client is (`route_local` / `route_remote`: `prefer` first, `allow`, `avoid` last; a stable sort, so with every location at the default `allow` nothing changes; this server's cache counts as `allow`). An avoided copy still plays when nothing else can be read. A copy whose location is down (circuit open, connection failed), whose object is archived or gone, is skipped for the next one; a provider outage never marks a file missing.
- **Local copies and cache hits** are sent as files, exactly like local libraries.
- **Metering** (Phase 34, servers with an enabled remote location only): every `GET` answered is recorded with the user, `device_id`, media type, `purpose` and delivery: proxied streams count the bytes that reached the client, local files, cache hits and transcodes the bytes served (exact); a direct link records an **estimate** when it's signed (the requested range, else the rest of the object, else duration × bitrate), because Sonara never sees those bytes and a signed link can be used again by anyone who has it until it expires. A local-only server records nothing.
- **Direct**: when the copy's location has `streaming_mode: "direct"` (or `"auto"` and the client can play the original, per `formats`), it can make temporary links, nothing needs transcoding and the request has no `proxy=1`, the answer is `307` to a link valid for the location's `url_expiry_s`, with `Cache-Control: no-store`. Permissions (`library.stream`, and a restricted person's hidden tracks: `404`) are checked before anything is signed. `HEAD` is never redirected. A link that has expired is recovered by requesting the stream URL again, which signs a new one.
- **Cloud gateway** (Phase 34): when the copy's location has `streaming_mode: "gateway"` and a gateway set up, nothing needs transcoding and the request has no `proxy=1`, a `GET` answers `307` to `<gateway url>/m/<playback token>` with `Cache-Control: no-store`, after the same permission checks (and enforcement's allowance decision, where installed). See "Cloud gateway". `HEAD` is never redirected.
- **Proxied** otherwise: the request's `Range` goes to the provider as is (`206` with `Content-Range`, `416` with `Content-Range: bytes */<size>` for ranges outside the object, several ranges coalesced into one), with `Accept-Ranges: bytes`, the object's `ETag` and `Last-Modified`, and `If-Range` against them. The body is read a few chunks ahead of the client (at most 8 chunks of 256 KiB per stream) and the provider connection is closed when the client goes away or stops reading for a minute. If the provider fails mid-stream, the response ends early and the client continues with a `Range` request.
- **Transcoding** a remote file never redirects: a transcode already in the cache is sent without touching the provider; otherwise the file is read from this server's cache (when the location's cache policy keeps files) or downloaded to `data_dir/cache/staging` (up to `storage.staging_max_gb`), transcoded, and the staged copy removed. A new version of the object (another ETag) gets a new transcode. FFmpeg only ever reads local files.
- Parts of compilations and Rewind quiz clips are cut from a cached or staged copy the same way.
- Direct streaming with the web player needs two things in the browser: the page's Content Security Policy must allow the location's origin (the web server adds the origins of `GET /storage/media-origins` by itself, see below), and the bucket's CORS must allow GET and HEAD from Sonara's address (`POST /storage/locations/{id}/cors`, the Streaming tab of the location), because the player reads audio through Web Audio. When either is missing the player retries once with `proxy=1`.

### Track storage
`GET /tracks/{id}/storage` (`storage.manage`) → where a track's file is: its primary copy, its other copies and its cache entry. It reads the database and the locations' health only.
```json
{ "availability": "available",
  "primary": { "id": null, "location": { "id": "uuid", "name": "B2 archive", "tier": "cold", "kind": "s3" },
               "key": "Artist/Album/01 Song.flac", "role": "primary", "state": "present", "size_bytes": 41234567,
               "verified_at": null, "verify_ok": null, "preferred": false, "archived": false, "restore": null },
  "copies": [ { "id": "uuid", "location": { "id": "uuid", "name": "NAS", "tier": "hot", "kind": "local" },
                "key": "music/01 Song.flac", "role": "replica", "state": "present", "size_bytes": 41234567,
                "verified_at": "…", "verify_ok": true, "preferred": true, "archived": false, "restore": null } ],
  "cache": { "state": "ready", "pinned": false, "size_bytes": 41234567, "last_access_at": "…" } }
```
- `primary.id` is null (the primary isn't a stored copy row). `role` ∈ `primary`, `secondary`, `backup`, `replica`, `archive`; `state` ∈ `copying`, `present`, `missing`, `archived`, `restoring`, `failed`, `deleted` (deleted copies aren't listed). The primary's `verified_at`/`verify_ok` come from its latest integrity check.
- `archived` is true for copies that need a restore before they can be read; `restore: { in_progress, expires_at }` is shown only when a restore was requested and the provider reports it.
- `cache` is null when the file isn't in this server's cache. `404` for tracks without a file of their own (parts of compilations).

### Provider events
`POST /storage/locations/{id}/events?token=…` (no sign-in: the secret token authenticates) — bucket notifications for a location that holds a library, so changes show up without waiting for the next scan. The address comes from `POST /storage/locations/{id}/events-token` (shown once).
- Accepts the S3 event JSON that MinIO, Ceph and Amazon S3 (through a webhook bridge) send: `Records[]` with `eventName` `ObjectCreated:*` or `ObjectRemoved:*` (MinIO's `s3:` prefix too) and the URL-encoded `s3.object.key`. Each distinct key inside the location's prefix queues a single-object scan (`library.scan_object`); the scan checks the object itself, so a removal marks a file missing only when the object is really gone. Keys outside the prefix, other buckets, folder markers and Sonara's `.sonara-test/` objects are ignored, and so are test events.
- Accepts the Amazon SNS envelope (any content type): a `SubscriptionConfirmation` is confirmed by visiting its `SubscribeURL` only when that is `https://sns.<region>.amazonaws.com/…` (no redirects followed); a `Notification`'s `Message` is read as above.
- → `200 { "queued", "ignored" }` (plus `"confirmed": true` for a subscription). `401` for a wrong token or an unknown location (the same answer), `429` after repeated wrong tokens from one address or more than 600 notifications a minute for one location, `413` above 1 MB, `400` for a body that isn't a notification.

### Media origins and the direct playback check
- `GET /storage/media-origins` (any signed-in user) → `{ "origins": [...] }`: for every enabled location that streams `direct` or `auto` and can make temporary links, the scheme, host and port its links point to; and the origin of every enabled location's cloud gateway that's set up, in use or not (Phase 34).
- The web server sends the pages' Content Security Policy itself (`web/src/proxy.ts`, production builds only). For each page load of a signed-in visitor it asks this endpoint with the visitor's session (at `SONARA_API_URL`, default `http://api:8000`, within 1.5 s) and adds the origins to `media-src`, together with the optional `SONARA_CSP_MEDIA_ORIGINS`. Signed-out visitors and failed requests get the policy without storage origins. Choosing direct or automatic streaming for a location therefore takes effect at the next page load, with nothing to set in the environment. The gateway's copy of the policy (`deploy/gateway/Caddyfile`) still applies to responses that don't carry one.
- `POST /storage/locations/{id}/direct-check` → `{ "url", "expires_at" }`: a temporary link (valid for the location's `url_expiry_s`) to a short silent WAV, `.sonara-test/direct-check.wav`, uploaded the first time (read-only locations answer `409` until one is put there by hand). The browser plays it in an `<audio>` element to learn whether direct playback works from this page: the CSP and the bucket's CORS together. `409 not_supported` for locations that can't make temporary links (they always stream through Sonara). Refused to demo guests.

### Cloud gateway
Phase 34, optional and off by default. A Cloudflare Worker the administrator deploys in front of a location's private R2 bucket (`deploy/cloud-gateway`, with its README). Stream requests for copies on the location answer `307` to the Worker with a **playback token**; the Worker serves the object only within the token's byte budget, counts range requests exactly, limits a user's simultaneous streams, and reports what it sent. Enforcement capability: `strict` (`gateway.capability(location)`).

**`Location.gateway`**
```json
{ "url": "https://media.example.com",
  "secret": { "id": "uuid", "fingerprint": "sha256:1a2b3c4d", "set_at": "…", "last_used_at": "…" },
  "previous_secret": null, "max_streams_per_user": 2,
  "worker": { "location_id": "uuid", "bucket": "my-music", "key_prefix": "library/" } }
```
- Never a secret: `fingerprint` is the first eight hex digits of its SHA-256. `last_used_at` is when the Worker last called Sonara with it (updated at most hourly). `previous_secret` is the one still accepted during a rotation.
- `worker` is what the Worker's `wrangler.toml` needs (`SONARA_LOCATION_ID`, the bucket binding, `KEY_PREFIX`).

**Setting it up**: `PATCH /storage/locations/{id}` with `"gateway": { "url", "secret"?, "retire_previous"?, "max_streams_per_user"? }` (audited as `storage.location.gateway`, never with the secret):
- `url`: the Worker's `https://` address (a path is allowed; no user name, query or fragment).
- `secret`: write-only, 32–512 characters without spaces; required the first time. Stored encrypted like other credentials. A new one becomes the secret Sonara signs with; the one before stays accepted until `"retire_previous": true` (only one previous secret is kept).
- `max_streams_per_user` 0–100 (0: no limit here): devices of one account streaming through the gateway at once. Enforcement's allowance may set a lower one.
- `"gateway": null` removes it (its secrets are retired); `422` while `streaming_mode` is `gateway`.
- `streaming_mode: "gateway"` is refused (`422`) for non-S3 locations, without a gateway, and for a bucket read without credentials (`none`: a public bucket, so files could be fetched around the gateway).
- `POST /storage/locations/{id}/gateway-check` → `{ "url", "expires_at" }`: a gateway address (valid for `url_expiry_s`) for the short silent WAV `.sonara-test/direct-check.wav` (uploaded the first time), so the browser can try playback through the gateway before or after switching: the Worker's deployment, secret and bucket binding, the page's Content Security Policy and the Worker's CORS. `422` before the gateway is set up. Refused to demo guests.

**Playback token**: `v1.<base64url(claims JSON)>.<base64url(HMAC-SHA256(secret, "v1." + base64url(claims JSON)))>`. Claims: `v` (1), `loc` (location id), `k` (object key with the location's prefix), `u` (user id), `d` (device id or null, from `device_id`), `sid` (stream id: the same for one user, device and file), `jti` (nonce), `iat`, `exp` (`iat` + `url_expiry_s`), `b` (byte budget), `sz` (object size or null), `ct` (content type), `mt` (`audio`|`video`), `p` (purpose: `stream`, `prefetch`, `offline`, `sync`, from the request's `purpose`), `ms` (simultaneous streams for the user; 0: none), `top` (whether the Worker may ask for more budget). The budget starts at the rest of the file from the request's `Range` start, at most 16 MiB; more comes through top-ups. Where enforcement's allowances are installed, the budget is reserved there before the token is made (`403 quota_exhausted` and no redirect when they don't cover it) and top-ups reserve more; the final usage report commits what was used and refunds the rest. A token is a bearer credential until it expires, within its budget: Sonara can refuse it more budget, and a new secret (after the previous one is retired) stops every token at once.

**Callbacks from the Worker** (no sign-in): `POST /storage/gateway/{location id}/usage` and `POST /storage/gateway/{location id}/reserve`, JSON bodies up to 1 MB.
- Authentication: `X-Sonara-Gateway-Timestamp: <unix seconds>` (within 5 minutes of Sonara's clock) and `X-Sonara-Gateway-Signature: v1=<hex HMAC-SHA256(secret, "v1:" + kind + ":" + location id + ":" + timestamp + ":" + body)>`, one `v1=` per secret the Worker holds (comma-separated), checked in constant time against the current and the previous secret. `401` for an unknown location, a stale timestamp or a wrong signature (the same answer); `429` after 30 failures from one address in 10 minutes or more than 1200 calls a minute for one location; `413` above 1 MB; `422` without an `id`.
- Every body has an `id` (a UUID). An id is processed once: a repeat (a retry whose answer was lost, or a replay) gets the first answer with `"duplicate": true` and changes nothing (`storage_gateway_callbacks`).
- `usage`: `{ "id", "location_id", "sent_at", "entries": [{ "token_id", "user_id", "device_id", "stream_id", "purpose", "media_type", "unique_bytes", "gross_bytes", "requests", "final", "exp" }] }` (at most 1000 entries) → `{ "accepted", "ignored" }`. `gross_bytes` (every byte sent, repeats included) and `requests` are recorded as exact transfer with `delivery: "gateway"` (metering, where installed) and in the location's daily totals (`downloaded_bytes`, class B requests); `unique_bytes` (each byte once per token) count towards the token's reservations, settled on its `final` entry. Malformed entries are ignored, not fatal.
- `reserve`: `{ "id", "token", "nbytes", "open_ended" }` → `{ "granted", "budget" }`, or `{ "granted": 0, "code" }` with `code` ∈ `invalid_token`, `token_expired`, `wrong_location`, `top_up_not_allowed`, `not_allowed` (the user is disabled or may no longer stream), `gateway_off`, `file_size` (the token already covers the whole file), `quota_exhausted`, `unavailable`. An open-ended read gets at most 16 MiB at a time.
- Tokens whose final report never arrives are settled a day after they expired by `storage.usage_flush` (what was reported is committed, the rest refunded); a report arriving later is still charged.

### Remote libraries
A library on a remote location (`POST /library/roots` with `storage_location_id`, see [Library roots](#library-roots--librarymanage-read-with-libraryview)) behaves like a folder library, with these differences:

- **Scans** list the bucket under the location's prefix, page by page (1000 keys a page), and use the library's exclusion patterns and supported extensions. `.lrc` sidecars and folder covers (`cover.jpg`, `folder.png`, …) are found in the same listing.
  - An incremental scan compares each object's size, ETag and modification time with the catalog and reads nothing for unchanged ones; a full scan reads every object's tags again.
  - Tags are read with a few ranged requests (a small part of each file); FFprobe on a temporary link (or on a copy staged for the moment) is used only when the tags can't be read that way. Embedded covers, folder covers and sidecar lyrics are kept as for folder libraries.
  - Requests follow the location's `requests_per_second` (or the `storage.default_scan_rps` setting) and `max_concurrency`, and count towards its usage.
  - Keys registered as copies of other files (replicas, backups, a leftover after a move) are known copies: they never become new files, and the scan records when it last saw them.
  - Nothing is marked missing when the listing fails or the provider is unavailable (the scan fails with a message saying so), or when the listing comes back empty while the catalog has files there. Objects in archive storage keep their catalog entry; new ones are cataloged once restored.
  - The scheduled scan covers remote libraries too (incremental).
- **Single objects** (provider event notifications): the `library.scan_object` task (`root_id`, `key`) updates one object: added, changed, or gone (only after a HEAD request answers "not found"). A `.lrc` key re-reads the audio next to it. Disabled libraries ignore it.
- **Analysis and fingerprints** download the file to a staging folder for the moment, within the location's `fetch_for_analysis` and the daily `storage.background_fetch_daily_gb`. When that isn't possible now, nothing is stored and the file is tried again on a later run.
- **New files** (downloads, the Inbox, compilation parts) are uploaded and verified, then cataloged from the local copy (no second download). The library passes through storage routing first. Move and copy work from the Inbox; hard links and reflinks become copies. The Inbox's duplicate check never downloads library files: files in remote libraries count only when their checksum is known. Undoing an Inbox import downloads a moved file back (verified) before deleting the object.
- **Organizing** inside a managed remote library copies the object on the server, verifies it, switches the catalog entry (same ids), then deletes the old object; a `.lrc` next to it moves too. Moving files between a remote library and another library is a storage migration.
- **Duplicate merges** that remove files copy the remote file where storage routing sends archived files (the duplicates backup folder by default), verified, before it leaves the library; `duplicate_backups.storage_location_id` and `object_key` record a copy kept on a location. Restoring puts it back with a verified copy.
- **Read-only** remote libraries are never written to: no uploads, sidecars, moves, tag changes or deletes.
- **Music videos**: a new upload or download goes where storage routing sends videos; with no location it stays in the videos folder, as before (`video_files.storage_location_id`).

### Connection tests
**TestReport**
```json
{ "ok": true, "latency_ms": 412,
  "steps": [ { "key": "endpoint", "label": "Check the endpoint", "ok": true, "skipped": false, "detail": null, "duration_ms": 3 },
             { "key": "credentials", "label": "Read the credentials", "ok": true, "skipped": false, "detail": null, "duration_ms": 0 } ],
  "capabilities": { "list": true, "presigned_urls": true, "versioning": false, "checksum_sha256": false },
  "problems": [], "warnings": [] }
```
Steps run in order and stop at the first failure that makes the rest meaningless:
1. `endpoint` (S3) or `folder` (local): the address or folder is allowed.
2. `credentials`: the credential can be read.
3. `list`: a one-object listing.
4. `write`: a 64 KiB test object under `.sonara-test/` (read-write locations).
5. `head`: its details; the size matches.
6. `range`: bytes 1000–1999 match.
7. `presign` (S3): a temporary link fetched with a `Range` header returns the right bytes.
8. `copy`: a server-side copy.
9. `delete`: both test objects are removed.
10. Detected without a step: versioning, CORS, multipart uploads, conditional writes, SHA-256 and Content-MD5 validation.

Read-only locations skip steps 4–9 (reported as skipped). A temporary link that doesn't work isn't a failure: it's a warning and `presigned_urls: false`, and streaming stays proxied.

Module locations add a step `module` after `credentials`: the module's own check of the settings (`POST /sonara/v1/storage/{key}/test`). A failed check stops the test with the module's message (secret values removed). A location on an adapter that can't write must be read-only.

### Allowances and usage protection (Phase 34)
Nothing here limits anything until an administrator sets it up: a server without allowances, protective actions, rate limits or detection streams exactly as before. Everything needs `storage.manage`; changes are refused to demo guests.

**How streams are authorized.** Each stream request (`/tracks/{id}/stream`, `/videos/{id}/stream`; `/stream-info` as a dry run) goes through these steps: the stream request rate limit of the `storage_protection` settings; a decision for each readable copy and how it would be delivered (allowances, protective actions, the budget suspension); when the first copy is refused because an allowance ran out, the allowances' **exhaustion actions** in their order (below); a **lease** for `purpose=stream` GET requests (one per device: `device_id`, else the sign-in; range requests and the next track on the same device refresh it); a **reservation** before bytes flow. Outage failover is unchanged: when the first copy is allowed, later copies are tried in order as before, each within its own allowances.
- **Strict** (exact): files this server sends (local copies, the cache, transcodes) and streams proxied through it reserve in steps (`reservation_step_kb`) from Redis, never per range request in Postgres, and stop exactly where the allowance runs out; concurrent requests can't pass a limit together (one Lua script reserves on every counter at once). When Redis can't be reached a strict limit **fails closed** (`503 quota_unavailable`).
- **Estimated** (direct streaming): before a link is signed, the size of what's linked (from the requested offset) is counted once per device and link lifetime, even past the limit, and the request counts once. A signed link works for anyone who has it until it expires; it can't be made single-use or revoked. When Redis can't be reached an estimated limit fails open. The exhaustion action `force_proxy` streams through Sonara instead once an allowance runs low, for an exact end.
- Counters live in Redis and are copied to `transfer_allowance_counters` every minute (`storage.enforcement`), so allowances survive restarts and the loss of Redis (at most the last minute is lost).

**Exhaustion actions**, tried in the allowance's order when it's used up: `prefer_local` (a copy on this server or in its cache plays), `other_location` (another location with `paid_fallback: true` plays; without that flag Sonara never switches to another paid provider), `emergency` (the allowance's `emergency_bytes`; administrators are notified once), `require_approval` (refuse with `approval_required` and notify administrators once per period; they grant more with `POST …/grant`), `block_cloud` (stop: refuse; later actions are ignored). `reduce_quality` and `force_proxy` apply earlier, while less than `low_percent` is left. Restrictions apply once it's used up, whatever is played: `disable_prefetch`, `block_offline`, `restrict_video`, `pause_background` (background work on the covered locations, or all of them for wider scopes, waits until the period ends). Without anything that plays the track, the stream is refused (`quota_exhausted`). Administrators are notified once per counter and period when an allowance runs out.

`GET /storage/allowances` → `{ "items": [Allowance] }`; `POST /storage/allowances` (`AllowanceIn`) → `201 Allowance`; `GET /storage/allowances/{id}`; `PATCH /storage/allowances/{id}` (any fields; the result is checked like a new one); `DELETE /storage/allowances/{id}` → `204` (its counters go with it, nothing else is touched).
```json
{ "id": "uuid", "name": "Family", "enabled": true, "scope": "role", "scope_id": "uuid", "scope_label": "Role: Listener",
  "media_type": null, "per_user": true, "traffic_class": "interactive", "deliveries": "cloud", "period": "month",
  "transfer_bytes": 53687091200, "emergency_bytes": null, "requests_per_minute": null, "requests_per_period": null,
  "max_streams": 2, "max_rate_kbps": null, "low_percent": 20, "reduced_quality": "data_saver",
  "actions": ["prefer_local", "require_approval"], "notes": null, "created_at": "…", "updated_at": "…",
  "usage": [CounterOut], "approvals_waiting": 1 }
```
- `scope` ∈ `installation` (no target), `role`, `user`, `device`, `provider`, `location`, `library` (`scope_id` names it; `422` when it doesn't exist), `media_type` (`media_type`: `audio` | `video`). `per_user` gives everyone covered by a shared scope their own counter instead of one pool. Roles are named by id (`GET /roles` lists `id` since Phase 34).
- `traffic_class`: `interactive` (playback and next-track prefetching), `offline` (offline downloads and sync), `all`. `deliveries`: `cloud` counts only cloud copies (direct links, proxied streams, the gateway, transcodes of cloud files); `all` counts music on this server and in its cache too.
- `period`: `day` (UTC), `week` (Monday to Monday), `month` (calendar), `billing` (the billing period of Cloud Usage; the calendar month until that's available).
- At least one limit: `transfer_bytes`, `requests_per_minute`, `requests_per_period`, `max_streams` (devices streaming at once), `max_rate_kbps` (≥ 64; streams through Sonara only). `emergency_bytes` needs `transfer_bytes`, and the `emergency` action needs both.

`GET /storage/allowances/{id}/usage?limit=` → `{ "items": [CounterOut] }` this period, approvals waiting first, then the busiest:
```json
{ "allowance_id": "uuid", "name": "Family", "scope": "role", "scope_id": "uuid", "subject": "user:uuid",
  "user": { "id": "uuid", "username": "alex", "display_name": "Alex" }, "period": "month", "period_start": "2026-12-01",
  "resets_at": "2027-01-01", "limit_bytes": 53687091200, "granted_bytes": 0, "used_bytes": 1234567,
  "remaining_bytes": 53685856633, "requests": 412, "request_limit": null, "emergency_bytes": null, "exhausted": false,
  "live": true, "approval_requested_at": null }
```
`subject` is `*` for a shared pool or `user:<id>`; `live` is false when Redis couldn't be reached and the values are the last copy in Postgres.

`POST /storage/allowances/{id}/grant` `{ "subject": "*" | "user:<id>", "bytes": 1073741824 }` → `CounterOut`: more for one counter until the period ends (an approval; audited).

`GET /storage/allowances/remaining?user_id=&location_id=&period=day|week|month|billing|all` → `{ "items": [CounterOut], "estimated_note": "…" }`: what the enabled allowances that apply to an account or a location (all of them without either) have left now.

`GET /storage/protection` → what usage protection does now:
```json
{ "active": true, "detection_enabled": false, "cloud_suspended": false, "budget_suspended": false,
  "locations": [ { "id": "uuid", "name": "R2", "local": false, "streaming_mode": "direct", "paid_fallback": false,
                   "enforcement": "estimated" } ],
  "active_streams": 3, "remote_streams": 1, "flagged": [ { "user_id": "uuid", "windows": 1 } ], "allowances": 2,
  "actions_in_force": 1 }
```
`enforcement` per location: `strict` (on this server, or proxied), `estimated` (direct), `mixed` (`auto`: direct when the player can play the file). `budget_suspended` reads Cloud Usage's emergency suspension.

**Protective actions.** `GET /storage/protection/actions?include_ended=` → `{ "items": [ProtectiveAction] }`; `POST /storage/protection/actions` `{ "user_id": "uuid" | null, "action": "…", "minutes": 60, "reason": "…", "value": null }` → `201`; `POST /storage/protection/actions/{id}/lift`; `POST /storage/protection/actions/{id}/extend` `{ "minutes": 30 }`. Every action ends by itself (`until`), and taking, lifting and extending are audited.
```json
{ "id": "uuid", "user": { "id": "uuid", "username": "alex", "display_name": "Alex" }, "action": "disable_prefetch",
  "label": "Turn off prefetching", "value": null, "until": "…", "reason": "Unusual streaming in 2 windows of 15 minutes in a row: requests, distinct tracks.",
  "source": "detector", "details": { "indicators": ["requests", "distinct_tracks"], "values": {}, "limits": {}, "devices": 1, "score": 2 },
  "created_at": "…", "lifted_at": null, "active": true }
```
- `action` ∈ `notify`, `reduce_concurrency` (`value`: streams allowed, default 1), `disable_prefetch`, `suspend_cloud` (cloud copies don't play; music on this server and in its cache does; `user_id: null` suspends cloud playback for everyone), `require_reauth` (every sign-in of the account ends now; `details.sessions_ended`), `force_proxy` (no direct links), `restrict_account` (no streaming). `source` ∈ `detector`, `admin`, `flow`, `budget`. Only `suspend_cloud` may leave out `user_id`.

`GET /storage/protection/streams?limit=` → `{ "active": 3, "remote": 1, "items": [ { "id", "user_id", "device_id", "track_id", "network", "delivery", "location_id", "started_at", "expires_at" } ] }`: the leases held now (one per device). A lease lasts `stream_lease_s` after its last stream request or playback report (`POST /playback/events` refreshes it; a final report ends it). `network` is `local`, `remote` or `unknown`.

**Abnormal usage detection** (`storage_protection.detection_enabled`, off by default): every stream request adds to the account's counters for the current window (requests, bytes, whole-file requests, seeks, signed links, distinct recordings, sessions, requests in flight at once); offline downloads and sync never count. `storage.enforcement` assesses each window once it's over: an account is flagged when `detection_score` indicators exceed their thresholds, which grow with the devices it used (up to `household_devices`), and the configured `responses` are taken only after `detection_persistence` flagged windows in a row (settings that would act on one event are refused). Administrators are notified; `storage.abnormal_usage_detected` is emitted (`user_id`, `indicators`, `score`, `actions`), and `storage.user_quota_exhausted` (`user_id`, `scope`, `period`, `limit_bytes`, `actions`) when a per-person counter runs out, once both events are registered (Phase 34 background builder).

**Settings group `storage_protection`** (`storage.manage`; every limit 0 = off):
```json
{ "stream_requests_per_minute": 0, "signed_urls_per_minute": 0, "stream_lease_s": 90,
  "proxy_open_range_cap_mb": 0, "proxy_min_read_kb": 0, "reservation_step_kb": 1024,
  "detection_enabled": false, "detection_window_minutes": 15, "detection_persistence": 2, "detection_score": 2,
  "household_devices": 4,
  "thresholds": { "transfer_mb": 4096, "distinct_tracks": 300, "full_downloads": 150, "parallel_streams": 6,
                  "signed_urls": 300, "requests": 5000, "sessions": 8, "seeks": 1500 },
  "responses": ["notify"], "response_minutes": 60, "reduced_streams": 1 }
```
- `stream_requests_per_minute` limits stream authorization requests (streams, range requests, `/stream-info`, videos) per account; `signed_urls_per_minute` the links made for direct streaming. Both fail open when Redis is down (they protect the server, they don't count money).
- `proxy_open_range_cap_mb` caps what an open-ended range (`bytes=N-`) of a proxied stream returns (a `206` for less; players ask for the rest). `proxy_min_read_kb` reads tiny ranges (Safari's `bytes=0-1` probe) as at least that much from the provider and keeps it for 30 seconds, so the next small read costs no request; identical small reads at the same time share one provider request.

**Locations**: `paid_fallback` (boolean, default false) on `GET/PATCH /storage/locations/{id}`: an exhausted allowance whose actions include `other_location` may switch playback here. Outage failover never needs it.

### Module storage adapters
Sonara modules can provide storage (the manifest's `storage` section, the module permission `storage:adapter` and the capability `storage_integration`; see [MODULES.md](https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md) and `docs/module-protocol-v1.json`, key `storage`). Each adapter is a flavor `<module id>:<key>` of kind `module` in `GET /storage/flavors`, while its module is enabled and granted `storage:adapter`.

- **Flavor fields** come from the adapter's `config_schema`: secret fields (`"secret": true`) have `type: "secret"` and `target: "credential"`; the others `target: "options"` (`string`, `number`, `boolean`, or `select` for enums; the default as `placeholder`). `capabilities` are the adapter's: `list`, `head`, `read`, `range_read`, `write`, `delete`, `server_side_copy`, `usage_report` (`usage` in the manifest). Modules never make temporary links: streaming is always proxied. `notes` name the module and the adapter's size limit (`max_object_mb`).
- **Creating a provider** (`kind: "module"`): non-secret settings go in `options.config`, secret ones in `credential: { "kind": "module", "values": { … } }`. Non-secret values sent in the credential are moved to `options.config`. A secret value in `options.config` is refused (`422`), because options appear in responses. Settings are checked against the schema (required, types, ranges, choices); unknown settings are refused. Field paths: `options.config.<key>`, `credential.values.<key>`. Secret values are stored encrypted with Sonara's secret key and never returned.
- `PATCH /storage/providers/{id}` changes `options.config` (non-secret settings only). Secret settings change with a new credential (`POST /storage/providers/{id}/credentials`, `{ "kind": "module", "values": { secret settings only } }`), tested and activated like any credential.
- The module's declared capabilities are stored as the provider's `declared` capability rows; connection tests detect the real ones.
- Every call is signed with the module's secret and carries the location's settings, credentials included. Object keys sent to the module include the location's prefix.
- **A module that can't be used** (switched off, paused after repeated failures, unregistered, not granted `storage:adapter`, or no longer declaring the adapter) makes its locations `unavailable` at once: `storage.provider_unavailable` fires and administrators are notified once. Files stored there stay in the library and show as unavailable, never missing. When the module is usable again, the next health check closes the circuit (`storage.provider_recovered`).
- A module whose adapters are used by providers can't be removed: `DELETE /modules/{id}` answers `409` with `details.storage_providers` (move the files and delete those providers first, or switch the module off).
- Uploads larger than the adapter's `max_object_mb` are refused before anything is sent (`409 storage_quota_exceeded`).

### Cloud Usage and estimated costs
`GET /storage/usage?period=&start=&end=&days=30&location_id=` → the Cloud Usage report. `period` ∈ `day` (today), `week` (the last 7 days), `month` (the last 30 days), `billing` (the installation's billing period so far), `custom` (`start` and `end`, ISO dates, at most 366 days; `422` otherwise); without `period`, the last `days` days (1–366). `404` for an unknown `location_id`.
```json
{ "currency": "EUR", "estimated": true, "days": 30, "notice": "Estimated from Sonara's own request and byte counts, …",
  "period": { "kind": "month", "start": "2026-11-02", "end": "2026-12-01" },
  "locations": [ {
    "location": { "id": "uuid", "name": "B2 archive", "tier": "cold", "provider_id": "uuid" }, "currency": "EUR",
    "days": [ { "day": "2026-11-30", "stored_bytes": 123456, "uploaded_bytes": 0, "downloaded_bytes": 4096,
                "requests_class_a": 3, "requests_class_b": 40, "cache_hits": 2, "cache_misses": 1,
                "replication_bytes": 0, "migration_bytes": 0, "requests_list": 1, "requests_restore": 0,
                "requests_background": 2, "early_delete_byte_days": 0, "direct_estimated_bytes": 0, "gateway_bytes": 0,
                "presigns": 0, "gateway_requests": 0, "estimated_cost": 0.0021 } ],
    "totals": { "stored_bytes": 123456, "downloaded_bytes": 4096, "…": 0, "estimated_cost": 0.06 },
    "breakdown": { "storage": 0.05, "egress": 0.01, "ingress": 0, "write": 0, "list": 0, "read": 0, "retrieval": 0,
                   "restore": 0, "early_deletion": 0, "gateway": 0 },
    "month_to_date_estimate": 0.06, "projected_month_estimate": 0.062,
    "billing_period": { "start": "2026-11-01", "end": "2026-11-30" }, "pricing_source": "provider",
    "thresholds": { "monthly_cost_warning": 5, "restrict_background": true },
    "background_restricted": false, "restricted_reason": null,
    "notes": ["The provider charges at least 90 days of storage for every object; the estimate adds the days left when Sonara deletes a file sooner."] } ],
  "cache_hit_ratio": 0.67,
  "measurements": { "exact": "…", "estimated": "…", "reported": "…", "billed": "…" },
  "transfer": { "totals": { "exact_bytes", "estimated_bytes", "requests", "presigns" },
                "cloud": { "exact_bytes", "estimated_bytes" },
                "by_provider": [TransferGroup], "by_location": […], "by_user": […], "by_device": […], "by_media_type": […],
                "by_delivery": […], "by_network": […], "by_traffic_class": […],
                "daily": [ { "day", "exact_bytes", "estimated_bytes" } ] },
  "cache": { "hits", "misses", "hit_ratio", "served_bytes", "estimated_bytes_saved", "measurement": {…} },
  "operations": { "write", "list", "read", "restore", "background", "signed_links", "measurement": "exact" },
  "replication": { "replication_bytes", "migration_bytes", "measurement": "exact" },
  "providers": [ProviderCosts], "budget": BudgetOverview,
  "allowances": { "available": true, "items": [ { "scope", "id", "name", "period", "resets_at", "limit_bytes", "used_bytes", "remaining_bytes", "exhausted" } ], "note" },
  "active_streams": { "available": true, "total": 0, "remote": 0 },
  "abnormal": { "available": true, "items": [ { "id", "summary", … } ] },
  "enforcement": [ { "location_id", "name", "provider", "kind", "mode", "effective", "capabilities": EnforcementMatrix } ] }
```
- **Location counters** are Sonara's own: every adapter call counts class A (PUT, COPY, POST, LIST; `requests_list` is the LIST part) or class B (GET, HEAD) requests and the bytes moved; `requests_restore` counts archive restores, `requests_background` requests made by background work (any class), and `early_delete_byte_days` bytes × days left of the minimum storage duration of objects Sonara deleted sooner. They're flushed from Redis every 5 minutes; today's and yesterday's unflushed counts are included. `stored_bytes` comes from usage refreshes and is carried forward. `direct_estimated_bytes`, `presigns`, `gateway_bytes` and `gateway_requests` come from transfer metering (below).
- **Transfer metering** (`transfer_usage_records`): bytes delivered to listeners, per day, location, user, device, media type (`audio`, `video`, `artwork`, `other`), traffic class (`interactive`, `prefetch`, `offline`, `sync`, `background`, from `purpose`), delivery (`local`, `cached`, `proxied`, `direct`, `gateway`, `transcoded`) and network (`local`, `remote`, or null when not detected). A **TransferGroup** is `{ "keys": { dimension: id or value }, "labels": { dimension: name }, "exact_bytes", "estimated_bytes", "requests", "presigns", "measurement": "exact"|"estimated"|"reported"|"mixed" }`, largest first. `estimated_bytes` are direct links (estimated when signed); `exact_bytes` were counted as sent, or reported by a gateway (`reported`). Recorded only on servers with an enabled remote location.
- **Measurements**: every figure says how it was measured: `exact`, `estimated`, `reported` (by a managed gateway) or `billed` (entered from a bill). `cache.estimated_bytes_saved` is the bytes served from the cache: what would otherwise have been downloaded again (estimated).
- **Estimates** follow each provider's billing period and pricing profile (see "Pricing profiles"): storage GB-months (stored GB ÷ days in the billing period, per day), downloads (Sonara's own, gateway-reported and direct links' estimates), uploads, write, list and read requests (a signed link counts as one read), retrieval fees, restore requests, early deletions and gateway requests; free allowances and tiers apply to the provider account's total in day order through the period, and each day's cost is shared among its locations by usage. `estimated_cost` is `null` for locations without prices (neither their own nor their provider's). `month_to_date_estimate` is the billing period so far; `projected_month_estimate` = that ÷ days so far × days in the period. `breakdown` splits the chosen days by kind. `pricing_source`: `location` (its own prices), `provider`, or null.
- **ProviderCosts**: `{ "id", "name", "kind", "flavor", "currency", "pricing_source": "manual"|"preset"|null, "preset", "preset_as_of", "locations": [uuid], "billing_period": { "start", "end" }, "estimated_to_date", "projected", "estimated_in_range", "breakdown", "billed_current_period", "billed": [BilledCharge], "comparison": [ { "period_start", "period_end", "estimated", "billed", "currency" } ] }`: the estimate next to what was billed, for the last six billed periods. Local providers without prices are left out.
- `allowances` lists every transfer allowance with what it has left this period (the quota enforcement's `remaining`; `remaining_bytes` null without a transfer limit; `note` says direct streaming is counted from estimates). `active_streams` counts the stream leases now (all, and those of remote clients). `abnormal` lists what the abnormal usage detector did (protective actions with source `detector`, newest first) and accounts flagged in the current run of windows with no response yet, each with a `summary`. A section that can't be read has `available: false`.
- `cache_hit_ratio`: cache hits ÷ (hits + misses) over the period, `null` without any.

**Thresholds** (`thresholds` on a location, checked hourly by `storage.costs`): `monthly_cost_warning` (compared with the billing period's estimate) and `daily_egress_gb_limit` (bytes downloaded today) notify administrators once per crossing (per billing period, per day; `data.kind`: `storage_costs`, `storage_egress`); crossing the daily limit also emits `storage.bandwidth_threshold_reached` (scope `location`, period `day`). Both count **exact bytes only** (Sonara's own downloads and gateway-reported traffic) unless `count_estimated: true` adds direct links' estimates. With `restrict_background: true` the location also gets `background_restricted: true` and a `restricted_reason`: prefetching, replication, migration, integrity sampling and downloads for analysis on it pause, playback never does. The restriction lifts when the location is back under its limits: on a new day (traffic), a new billing period (cost), or when the thresholds change. Changes are audited as `storage.location.update` (`changed: ["background_restricted"]`).

### Pricing profiles
A provider's `pricing` (and, as an override, a location's) holds any of these keys; all optional, null values dropped. No provider's prices are assumed: without a profile there's no estimate.
- `currency` (three letters), `source` (`manual`, `preset`), `preset`, `preset_as_of`; providers only: `billing_cycle_day` (1–31, overrides the installation's).
- `per_gb_month` (storage), `per_gb_egress` (downloads), `per_gb_ingress` (uploads).
- Requests per 1,000: `per_1k_write` (PUT, COPY, POST), `per_1k_list`, `per_1k_read` (GET, HEAD), `per_1k_restore` (archive restores, priced only here, not as writes). The older `per_1k_class_a` (write and list) and `per_1k_class_b` (read) are used when the newer keys aren't set.
- `retrieval_per_gb`: `{ "<storage class>": price }` for reading from classes that charge retrievals (the location's `storage_class` decides).
- `minimum_storage_days`: objects Sonara deletes sooner are charged for the days left.
- Free allowances per billing period (the account's, shared by its locations): `free_storage_gb` (GB-months), `free_egress_gb`, `free_class_a_requests` (write and list; writes use it first), `free_class_b_requests`, `free_egress_multiple_of_stored` (downloads free up to that multiple of the average stored volume).
- Tiers: `storage_tiers` / `egress_tiers`, `[ { "up_to": GB or null, "price": per GB } ]` going up, only the last unlimited; they apply to the period's total after the free allowance.
- Gateway: `gateway_per_1m_requests`, `gateway_compute_per_1m_requests` (Sonara can't see the gateway's CPU time: an average per request).
- A location that sets a price for a category (`per_gb_egress`, `per_1k_class_a`, …) prices that category flat, outside the account's free allowances and tiers; one with another currency (and prices of its own) is priced on its own.

`GET /storage/pricing-presets` → `{ "items": [ { "key", "label", "flavors", "as_of", "url", "notes", "notice", "pricing" } ], "notice" }`: dated copies of providers' published list prices (Cloudflare R2 Standard and Infrequent Access, Backblaze B2, Amazon S3 Standard in US East, Wasabi), to start a profile from. They're labelled "check your provider's current prices" and are never applied by themselves.

### Billing periods and billed charges
- Billing periods start on `storage_budget.billing_cycle_day` (default 1), or a provider's `pricing.billing_cycle_day`; 29–31 mean the month's last day in shorter months. `GET /storage/billing-periods?provider_id=&count=12` (1–24) → `{ "items": [ { "start", "end" } ] }`, newest first (`end` inclusive).
- **BilledCharge** = `{ "id", "provider_id", "period_start", "period_end" (inclusive), "amount", "currency", "note", "created_at", "measurement": "billed" }`: what a provider's bill said, entered by an administrator. Sonara never reads billing data itself.
- `GET /storage/billed-charges?provider_id=` → `{ "items": [BilledCharge] }`, newest period first.
- `POST /storage/billed-charges` body `{ "provider_id", "period_start": any day of the billing period, "amount" (≥ 0, up to 4 decimals), "currency", "note"? }` → `201 BilledCharge` for the provider's billing period containing that day (`storage.billed_charge.create`). `DELETE /storage/billed-charges/{id}` → `204` (`storage.billed_charge.delete`). Refused to demo guests.

### Budgets and usage alerts
**Settings group `storage_budget`** (`storage.manage` or `system.manage`; `GET` / `PUT /settings/storage_budget`). Everything is off until set:
`{ "billing_cycle_day": 1, "currency": null, "monthly_allowance": null, "provider_allowances": {}, "warning_percents": [50, 75, 90, 100], "emergency_suspend_percent": null, "max_replication_storage_gb": null, "max_background_requests": null, "transfer_alerts": [], "request_alerts": [], "cache_hit_rate_floor": null, "cache_hit_rate_days": 7, "cache_hit_rate_min_lookups": 100 }`
- `monthly_allowance` (in `currency`, for locations priced in it) and `provider_allowances` (`{ provider id: amount }`, in the provider's currency) are **estimated** cost allowances per billing period: an estimate, not a spending cap; a provider's bill can differ and arrive later. Crossing each of `warning_percents` (1–1,000) notifies administrators once per period (`data.kind: storage_budget`) and emits `storage.budget_threshold_reached`.
- `emergency_suspend_percent` (50–1,000): at that share of an allowance the scope is **suspended** until the period ends or the allowance is raised: the quota enforcement reads it (`costs.suspended`) to stop cloud playback (falling back to local copies where it can; nothing is marked missing or deleted), and background work pauses. Administrators are notified once.
- `max_replication_storage_gb`: stored copies (`media_asset_locations` present, archived, restoring or copying) at or over it pause replication. `max_background_requests`: requests background work made this billing period at or over it pause background work until the next period. Jobs that waited resume by themselves when a flag lifts.
- `transfer_alerts`: `[ { "scope": "installation"|"provider"|"location"|"user", "scope_id": uuid or null (user: null = each user separately), "period": "day"|"week"|"month"|"billing", "limit_gb", "count_estimated": false } ]`: report-only allowances; crossings of each warning percentage emit `storage.bandwidth_threshold_reached` and notify once. Bytes are exact (Sonara's own downloads and gateway-reported traffic; for users, the cloud deliveries `proxied`, `direct`, `gateway`); `count_estimated` adds direct links' estimates. `week` starts on Monday, `month` is the calendar month.
- `request_alerts`: `[ { "scope": "installation"|"provider"|"location", "scope_id", "period", "limit", "count_estimated": false } ]`: class A + class B requests (+ gateway requests; + one per signed link with `count_estimated`); emits `storage.request_threshold_reached`.
- `cache_hit_rate_floor` (percent): below it over `cache_hit_rate_days` (with at least `cache_hit_rate_min_lookups` lookups) emits `storage.cache_hit_rate_low` and notifies, at most once a day.
- Evaluated after every usage flush (5 minutes) and hourly (`storage.costs`); nothing is evaluated on a server without remote locations and without these settings. A new billing period emits `storage.billing_period_reset` and clears that scope's suspension and background pause.

`GET /storage/budget` → **BudgetOverview** `{ "settings": {…}, "notice": "An estimate, not a spending cap: …", "suspended": bool, "states": [ { "scope": "installation"|"provider", "provider_id", "name", "period_start", "period_end" (inclusive), "estimated_cost", "allowance", "currency", "percent", "suspended", "suspended_at", "background_paused", "replication_paused", "checked_at", "measurement": "estimated" } ] }`. `POST /storage/budget/check` evaluates now and returns the same (refused to demo guests).

### Quota enforcement capabilities
`GET /storage/enforcement` → `{ "items": [ { "location": { "id", "name", "provider", "kind" }, "mode", "effective", "capabilities": EnforcementMatrix } ], "notes": [str] }`.
- **EnforcementMatrix** = `{ "direct": DeliveryCapability, "proxied": DeliveryCapability, "gateway": DeliveryCapability | null, "mode": the location's streaming_mode, "effective": "strict"|"estimated"|"mixed" }`; `gateway` is set only for a location with a managed gateway option. `effective`: `strict` (proxied, gateway, or a local location), `estimated` (direct), `mixed` (`auto`: direct for files the client plays as they are).
- **DeliveryCapability** = `{ "available", "enforcement": "strict"|"estimated", "metering": "exact"|"estimated"|"reported", "revocable", "single_use": false, "uses_server_bandwidth", "active", "note" }`. Direct links are always `estimated` and never `revocable`: a signed link works for anyone who has it until it expires, and CORS isn't access control. Proxied streaming is `strict` and uses this server's bandwidth.

### Reports
- `POST /storage/reports` with an optional body `{ "period"?, "start"?, "end"?, "days"?: 30, "dimensions"?: ["provider", "user", "delivery"] }` (`period` as for `GET /storage/usage`; `dimensions` any of `day`, `provider`, `location`, `user`, `device`, `media_type`, `traffic_class`, `delivery`, `network`; `422` otherwise) → `201 { "id", "url": "/api/v1/storage/reports/{id}", "csv_url": "…?format=csv", "transfers_csv_url": "…?format=csv&table=transfers", "created_at", "period", "dimensions" }`. Writes `data_dir/exports/storage-reports/<id>.json`, `.csv` and `.transfers.csv`: every location (provider name and kind, bucket, prefix or folder, quota, prices and effective prices, thresholds, streaming mode, restriction) with a health summary since the period's start, the period's usage report (as `GET /storage/usage`), transfers grouped by the dimensions, a cache summary and, when there are any, the period's migration and replication jobs and integrity results. Never a credential. Audited as `storage.report.create` (with the period and dimensions). Refused to demo guests. Reports older than 30 days are removed when a new one is made.
- `GET /storage/reports/{id}?format=json|csv&table=usage|transfers` → the file (`Content-Disposition: attachment`). `id` is a random token; anything else is `404`, never a path.
- The usage CSV has one row per location and day: `location, location_id, day, stored_bytes, uploaded_bytes, downloaded_bytes, requests_class_a, requests_class_b, cache_hits, cache_misses, replication_bytes, migration_bytes, requests_list, requests_restore, requests_background, early_delete_byte_days, direct_estimated_bytes, gateway_bytes, presigns, gateway_requests, estimated_cost, currency`. The transfers CSV has the chosen dimensions (ids, or values such as `direct`), then `exact_bytes, estimated_bytes, requests, presigns, period_start, period_end`.
### Routing rules
Rules decide where content goes. **Rule** = `{ "id", "name", "enabled", "priority", "action": "place"|"replicate"|"migrate", "content_type", "conditions": tree|null, "location": { "id", "name", "tier" }, "role": "secondary"|"backup"|"replica"|null, "schedule": "on_import"|"hourly"|"daily"|"weekly"|null, "options": { "delete_source"?, "verify"? }, "last_run_at", "created_at" }`.

- `place` rules put **new** content on their location: audio and lossless files placed by acquisition, the Inbox and compilations (`audio`, `lossless`; lossless rules are tried before audio rules for lossless files), `archived` (the duplicates backup folder and archived compilation originals), `video`, `album_artwork` and `artist_artwork` (uploaded in the background and served through a local read cache, still cached as immutable), `backups`, `acquisition_temp` / `transcode_cache` (local locations only: they must be fast local disk; files go in an `acquisition-temp` or `transcode-cache` folder of the location), and `audio_backups` (Phase 36: where Sonara Quality puts the backups of replaced audio assets; a general-purpose location, never a library location, `422` otherwise; usually one with `playback_allowed: false`). No schedule.
- `replicate` rules copy `audio`, `lossless` or `video` files (music videos) to their location as extra copies with `role` (default `replica`): `on_import` (files that just entered the library, including files a library scan found and new video files; imports within a minute are copied by one job, and files arriving while it runs join it) or `hourly`, `daily`, `weekly`.
- `migrate` rules move `audio`, `lossless` or `video` files on a schedule (`hourly`, `daily`, `weekly`): tiering. `options.delete_source` (default false) deletes the originals after each copy is verified; `options.verify` is `checksum` (default) or `size`. `video` rules take no `conditions` (422).
- Rules are tried by `priority` (lower first). A rule's location is used only while it's enabled, healthy (circuit closed), read-write, takes the content type (`media_types`; empty takes everything) and has quota left; otherwise the next rule is tried, then Sonara's default. A location without a library gets a managed one when audio is first placed or moved there (a general location becomes a library location; the default organization template applies).
- Scheduled rules don't start a new job while their last one is still running; they take files least recently played first (videos: newest first) and, when the destination's free space is known (a quota, or a folder's disk), only as many as fit, at most 10,000 per run. When more match, the job's `estimate.more` is true and, once it finishes with files done, the rule's next batch starts at once (also after "Run now"), so a whole library is worked through without waiting for the next scheduled run.

**Conditions** use the tree of Flow conditions: `{ "all": [...] }`, `{ "any": [...] }`, `{ "not": {...} }` and leaves `{ "field", "op", "value" }`, at most 10 levels, 100 comparisons and 50 conditions per group. Operators are Flow's (`eq`, `ne`, `contains`, `not_contains`, `starts_with`, `ends_with`, `matches` (a `*`/`?` pattern), `gt`, `gte`, `lt`, `lte`, `between` (`[from, to]`), `exists`, `not_exists`, `empty`, `not_empty`, `in_last`, `not_in_last`) plus `in` / `not_in` (a list) on choice fields. Text ignores case. **Periods for `in_last` / `not_in_last` are seconds** (`2592000` = 30 days; text such as `30d` is accepted too); a file never played is never "in the last" anything. `null` or `{}` matches everything.

- `GET /storage/rules/fields` → `{ "items": [{ "id", "label", "type": "text"|"number"|"bytes"|"boolean"|"date"|"enum", "ops": [str], "help"?, "options"?: [{ "value", "label" }] }] }`. Fields: `format` (codec or container), `bitrate_kbps`, `size_bytes`, `lossless`, `genre` and `artist` (one of the track's), `album`, `library` (root id), `version_type` (not set: an original), `play_count` (everyone's plays), `last_played_at`, `favorite` (liked by anyone), `tags`, `age_days` (days since added), `added_at`, `location` (where the primary copy is now), `tier` (that location's tier) and `location_free_bytes` (the rule's location: quota left, or a folder's free disk space; unknown for remote locations without a quota). Phase 35 (Sonara Collections): `collection` (enum: the recording belongs to that collection; options are system and shared collections), `album_complete` (its album is complete as Collections counts it) and `monitored_artist` (someone monitors one of its artists).
- `GET /storage/rules` → `{ "items": [Rule] }`.
- `POST /storage/rules` body `{ "name", "enabled"?, "priority"?, "action", "content_type", "conditions"?, "location_id", "role"?, "schedule"?, "options"? }` → `201 Rule` (`storage.rule.create`). 422 names what's wrong: unknown fields or operators, values of the wrong kind, a schedule on a place rule, no schedule on a migrate rule, local-only content on a remote location, a read-only location.
- `PATCH /storage/rules/{id}` (same fields) → Rule (`storage.rule.update`). `DELETE /storage/rules/{id}` → `204` (`storage.rule.delete`; jobs it made keep their history).
- `POST /storage/rules/preview` body `{ "rule": RuleIn }` or `{ "rule_id" }` → `{ "matches", "bytes", "sample": [{ "track": { "id", "title", "artists" }, "from": { "id", "name" } }] }` (for `video` rules `track` is the video file with its title, and `from.id` is null for the videos folder): the existing files the rule matches now (for migrate and replicate rules, those not on its location yet; for place rules, which only apply to new files, the files that would have matched).
- `POST /storage/rules/{id}/run` → `{ "job_id", "kind": "migration"|"replication" }`: run a migrate or replicate rule now (its job is estimated, then starts by itself). `409` for place rules, turned-off rules, a rule whose last job is still running, or a disabled or read-only location.

### Migrations
A migration moves files to another location **without changing their identity**: tracks and files keep their ids, so playlists, likes and history are untouched. Per file:
1. **Copy**: server-side when both locations are on one provider that supports it, otherwise streamed through Sonara with a SHA-256 computed on the way. A verified copy already on the destination (a replica) is used instead.
2. **Verify**: the provider's SHA-256, else Content-MD5 on a single-part upload, else the copy is read back and hashed; only the size with `verify: "size"`. A multipart ETag is never a checksum.
3. **Switch** the file's library root (the destination's), path, ETag, version, modification time and size in one transaction.
4. **Record** the original as a `secondary` copy (a later scan of the old library doesn't index it as a new file).
5. **Confirm playback**: a head and a 1 KiB ranged read of the new copy; otherwise the switch is undone.
6. **Delete the original** only when `delete_source` is on and its location and library are writable (audited as `storage.object.delete`); read-only originals are kept and noted on the item.

A failure before the switch leaves the file where it was and removes only the copy Sonara just made; the original is never deleted before its copy is verified. Each file is tried up to three times with growing pauses. A destination that becomes unavailable or full pauses the job (administrators are told) instead of failing every file. Lyrics sidecars (`.lrc`) are copied along.

**MigrationJob**
{ "id": "uuid", "name": "Move to Archive", "state": "running",
  "selection": { "kind": "albums", "ids": ["uuid"], "filters": null, "all_files": false },
  "destination": { "id": "uuid", "name": "Archive", "tier": "cold" }, "delete_source": false, "verify": "checksum",
  "schedule_at": null, "trigger": "manual", "rule": null,
  "items_total": 1204, "items_done": 400, "items_failed": 0, "items_skipped": 0, "bytes_total": 9876543210, "bytes_done": 3210987654,
  "estimate": { "items": 1204, "bytes": 9876543210, "by_source": [{ "location": { "id", "name" }, "items": 1204, "bytes": 9876543210 }],
                "destination": { "free_bytes": null, "quota_left": 50000000000, "ok": true }, "already_there": 3, "identical": 0,
                "problems": [], "sample": [{ "track": { "id", "title", "artists" }, "from": { "id", "name" }, "to": { "id", "name" } }],
                "media": { "audio": 1204, "video": 0, "variant": 0 }, "more": false,
                "cost": { "currency": "EUR", "upload": 0.09, "download": 0, "requests": 0.01, "requests_class_a": 1204,
                          "requests_class_b": 2408, "one_time": 0.1, "storage_per_month": 0.18, "estimated": true,
                          "notice": "…", "notes": [] },
                "duration_s": 9877, "rate_mbps": 8 },
  "error": null, "created_by": { "id": "uuid", "display_name": "Admin" }, "rollbackable": 0,
  "started_at": "…", "finished_at": null, "created_at": "…" }
- States: `estimating` → `ready` (or `scheduled` with `schedule_at`) → `running` → `completed`, `completed_with_errors` or `failed`; `pausing` → `paused`; `cancelled`; `rolling_back` → `rolled_back`. Jobs made by rules (`trigger: "rule"`) and Flow start by themselves once estimated (or fail with the estimate's problems).
- **Selection** `{ "kind": "tracks"|"albums"|"artists"|"playlists"|"collections"|"library_roots"|"locations"|"all", "ids": [uuid] (not for all; at most 10,000), "filters": conditions|null, "all_files": false, "media"?: ["audio"]|["video"]|["audio", "video"], "variants"?: bool }`: tracks, albums, artists (primary or featured, and album artists), playlists and collections (Phase 35: their owned recordings, the tracks satisfying their eligible requirements) resolve to each track's primary file (every file of those tracks with `all_files`); libraries, locations (their library) and `all` to every present file. Missing files are never selected. `media` (default `["audio"]`) adds music video files: the confirmed videos of the selected tracks, albums, artists or playlists, the video files kept on the selected locations, or every video file for `all` (libraries hold none); with `filters`, the videos of the tracks whose audio matches. `variants` (replication only) adds the stored streaming variants of the selected audio files, when the server makes them. Both keys are left out of a job's `selection` while they have their default values.
- **Estimates** (Phase 34): `identical` counts audio a replication leaves out because a file with the same content (`content_hash`) is on the destination already, as a primary or as a verified copy (and the second of two identical files in one job). `cost` is the estimated cost from the destination's prices (`pricing`): uploading (`per_gb_ingress`), write requests including multipart parts (`per_1k_class_a`), two checks per file (`per_1k_class_b`), downloads from priced remote sources in the same currency (`per_gb_egress`; none for a server-side copy), and `storage_per_month` (`per_gb_month`); `null` without prices. Always an estimate, never the provider's bill. `duration_s` is how long the bytes take at the background transfer manager's bandwidth limit for the job's kind (`rate_mbps`); `null` without a limit. `media` counts items per asset type; `more` is set on a rule's run that stopped at its cap.
- `estimate.problems` lists what blocks or affects the job: the destination disabled, unavailable or read-only, not enough quota or free space (these set `destination.ok: false` and `start` answers 409), files on unavailable sources (tried while the job runs), read-only originals that won't be deleted, nothing to do. `rollbackable` counts done files whose original is still recorded.

Routes:
- `GET /storage/migrations?state=&cursor=` → `{ "items": [MigrationJob], "next_cursor" }`, newest first, 50 a page.
- `POST /storage/migrations` body `{ "name"?, "selection", "destination_location_id", "delete_source"?, "verify"?: "checksum"|"size", "schedule_at"?, "defer_to_next_billing_period"?: bool }` → `201 MigrationJob` (`estimating`; `storage.migration.create`). `defer_to_next_billing_period` schedules the job for the start of the next billing period (the metering billing cycle, else the first of next month, midnight UTC); `422` together with `schedule_at`. `409` when the destination is disabled or read-only; `422` for a selection that isn't valid.
- Music videos move like audio files: the video file's location and key switch after the copy is verified, the original stays as a `secondary` copy (unless `delete_source`), and a rollback puts it back. A video in the videos folder moves only with `delete_source` (a copy left in the folder would be catalogued again by the videos scan); otherwise its item is `skipped` with that reason.
- `GET /storage/migrations/{id}` → MigrationJob. `GET /storage/migrations/{id}/items?state=&cursor=` → `{ "items": [JobItem], "next_cursor" }`.
- `POST /storage/migrations/{id}/start` (ready or scheduled) · `/pause` (after the file in progress) · `/resume` (paused; or a failed or partly failed job, whose failed files are tried again) · `/cancel` (files not done are skipped) · `/rollback` (finished, paused or cancelled: done files whose original copy is still present go back, and the copies the migration made are deleted, never a replica it used) → MigrationJob; `409` when the state doesn't allow it. Audited as `storage.migration.start|pause|resume|cancel|rollback`.
- **JobItem** = `{ "id", "asset_type": "audio"|"video"|"variant", "track": { "id", "title", "artists" }|null, "video": { "id", "title" }|null (video items), "source": { "id", "name" }|null (null for the videos folder), "source_key", "dest": { "id", "name" }|null, "dest_key", "size_bytes", "state": "pending"|"copying"|"verifying"|"switching"|"done"|"skipped"|"failed"|"rolled_back", "attempts", "error", "started_at", "finished_at" }`. `error` also holds notes on done files (an original kept because it's read-only).
- When a migration finishes: event `storage.migration_completed` (`{ job: { id, name }, destination: { id, name }, state, items_done, items_failed, bytes }`) and a notification for administrators. Bytes copied count as `migration_bytes` in usage.

### Replication
Replication makes extra copies (`media_asset_locations`) with no switch: the file, its track and its id stay as they are, so a replica never shows up as another song. Copies are copied and verified like a migration's, from the best readable copy. Readers fail over to them when the primary can't be read; a preferred copy is streamed first. Replication isn't a backup strategy on its own: keep database backups and versioned or protected copies too.

- `GET /storage/replications?state=&cursor=`, `GET /storage/replications/{id}`, `GET /storage/replications/{id}/items` as for migrations. **ReplicationJob** = MigrationJob without `delete_source` and `rollbackable`, with `role`.
- `POST /storage/replications` body `{ "name"?, "selection", "destination_location_id", "role"?: "secondary"|"backup"|"replica", "verify"?, "schedule_at"?, "defer_to_next_billing_period"? }` → `201 ReplicationJob` (`storage.replication.create`). Files whose primary is on the destination or that have a copy there already count as `already_there`; a copy there that failed its integrity check (`verify_ok: false`) is replaced instead (the new copy is verified before the old object is deleted). Audio with the same content as a file already there counts as `identical`.
- Videos are copied from the videos folder or the location holding them and recorded as `video` copies of the video file; variants from a present copy of the variant (`variant` copies).
- `POST /storage/replications/{id}/start|pause|resume|cancel` → ReplicationJob.
- When it finishes: event `storage.replication_completed` (`{ job: { id, name }, location: { id, name }, items_done, items_failed, bytes, collection_id? }`, `collection_id` when it was asked for a collection); administrators are notified when files failed. Bytes copied count as `replication_bytes`.

### Background transfers
The background transfer manager (Phase 34) limits background work on remote storage per kind: `replication`, `migration`, `scanning` (listing remote libraries), `metadata` (tags read while scanning), `fingerprinting` (and recognition), `analysis` (and waveforms), `backups` (uploads to a location) and `cache_warming` (the cache's prefetching and cache-on-play downloads). Playback is never limited.

**Settings group `storage_background`** (`storage.manage` or `system.manage`): `GET` / `PUT /settings/storage_background`: `{ "enabled": false, "timezone": "UTC", "total_mbps": null, "kinds": { "<kind>": { "mbps": null, "max_jobs": null, "window_start": null, "window_end": null, "pause_during_remote_streams": false } } }`. Off by default: nothing changes until `enabled`. What applies to each kind (`options` in the status): `mbps` (all kinds: a token bucket in Redis shared by every worker; `total_mbps` caps all kinds together), `max_jobs` (replication and migration: jobs running at once, checked when a worker claims a job; the next waiting job starts when one finishes), `window` (`window_start`/`window_end`, HH:MM in `timezone`, both or neither, the end may be after midnight: outside it the kind doesn't start new work and jobs pause after the file in progress, resuming by themselves) and `pause_streams` (`pause_during_remote_streams`: the kind waits while someone streams from outside the home network; needs the active streams registry). With the manager on, per-location rate and concurrency limits of background calls are hard (they wait for their turn; after 15 minutes the job waits and tries again). `422` for an unknown time zone, kind or time, a window with one end, or a limit out of range.

- `GET /storage/background` → `{ "enabled", "timezone", "total_mbps", "kinds": [{ "kind", "label", "options": ["mbps", "max_jobs", "window", "pause_streams"], "limits": {…}, "blocked": str|null, "in_window": bool }], "pauses": [{ "kind": "<kind>"|"all", "until": iso|null, "reason", "at" }], "remote_streams": int|null (null: no streams registry), "waiting_jobs", "next_billing_period": iso }`. `blocked` says why the kind waits now (a pause, its window, remote streams).
- `POST /storage/background/pause` body `{ "kinds"?: [kind] (empty: all), "until"?: iso (in the future), "until_next_billing_period"?: bool, "reason"? }` → the status (`storage.background.pause`). Pauses work whether the manager is on or not; `422` with both `until` and `until_next_billing_period`, or a time that has passed. Refused to demo guests.
- `POST /storage/background/resume` body `{ "kinds"? }` → `{ "resumed" }` (`storage.background.resume`): ends the pauses and resumes jobs that waited only for them.
- Jobs held back carry an `error` starting with `Waiting: ` (paused, or still `running` without a worker while they wait for a slot); no notification is sent for these expected waits. `storage.jobs` (every minute) resumes them once they may run.
- Remote library scans also wait (an error on the scan, nothing read and nothing marked missing) while background work on their location is restricted by a cost or traffic limit (`restrict_background`) or scanning is held back. Single objects from provider events are still read.

### Copies and archive restores
- `PATCH /storage/copies/{id}` body `{ "preferred_for_streaming": bool }` → TrackStorage (`GET /tracks/{id}/storage`'s shape). At most one preferred copy per file; only a present copy can be preferred (`storage.copy.update`).
- `DELETE /storage/copies/{id}?confirm=true` → `204`: deletes an extra copy and its object (audited as `storage.copy.delete` and `storage.object.delete`). Without `confirm=true`: 422. A read-only location: 409. A library's primary file is never deleted this way (it isn't a copy row, and a row naming it is refused with 409).
- `POST /storage/copies/{id}/restore` body `{ "days": 1–365 }` → TrackStorage: asks the provider to restore an archived copy (`restoring`, or `present` when it's readable already). `409 not_supported` where the location has no archive storage (`storage.copy.restore`).
- `POST /tracks/{id}/storage/restore` body `{ "days" }` → TrackStorage: restores what the track needs, its archived primary file or else its first archived copy. `409` when nothing is archived.
- `storage.jobs` polls restores every minute: a finished restore makes the copy `present` until the provider's expiry (`restore.expires_at`), then it's `archived` again; administrators are told when a restore finishes. Restore status and expiry are shown only when the provider reports them.

### Integrity
Checks results go to `storage_integrity_checks`. The method follows what the location can do: `provider_checksum` (the provider's SHA-256 against the recorded one), `sha256` (read back and hashed) or `size` (nothing recorded yet, or the copy can't be read now). Results: `ok`, `mismatch`, `missing`, `error` (couldn't be checked now), `skipped` (archived, or the file changed since it was scanned). A failed copy gets `verify_ok: false` (readers try it last), the event `storage.integrity_failed` (`{ asset_type, asset_id, track_id, location: { id, name }, result, detail }`) and a notification for administrators; a missing copy becomes `missing`. Nothing is ever deleted, and a library file is never marked missing by a check.

- `POST /storage/integrity/verify` body `{ "selection"? | "location_id"?, "sample"?: 1–100000 }` → `{ "queued" }`: checks a selection's files (primary and stored copies) or everything on a location, in the background, a random `sample` of them when given (`storage.integrity.verify`).
- `GET /storage/integrity?result=&location_id=&cursor=` → `{ "items": [{ "id", "asset_type", "track": { "id", "title", "artists" }|null, "location": { "id", "name" }|null, "object_key", "method", "result", "detail", "checked_at" }], "next_cursor" }`, newest first.
- `GET /storage/integrity/summary` → `{ "checked_7d", "failed_7d", "last_checked_at" }`.
- `storage.integrity_sample` (daily) checks `storage.integrity_daily_sample` copies, least recently checked first: stored copies and primary files on remote locations (local-only servers have nothing to sample).
### Cache
Sonara keeps remote music on this server (`data_dir/cache/storage`) so it plays without another download and keeps playing while its provider is down. The cache is never a library: nothing scans it, and its files never become tracks. Files from local locations are never cached.

- `GET /storage/cache` → `{ "enabled", "used_bytes", "max_bytes", "free_bytes", "entries", "pinned", "downloading", "hit_ratio_7d" }`. `used_bytes` counts ready files; `free_bytes` is the free disk space of the cache's filesystem (null when unknown); `entries`, `pinned` and `downloading` count rows in any state; `hit_ratio_7d` is hits / (hits + misses) over the last seven days for every location (null without lookups). A file counts at most one hit or miss per ten minutes, so seeking isn't counted as plays.
- `GET /storage/cache/entries?pinned=&q=&cursor=&limit=` (1–200, default 50) → `{ "items": [Entry], "next_cursor" }`, most recently used first. `q` matches the track's title, artists or album.
  ```json
  { "id": "uuid", "asset_type": "audio", "asset_id": "uuid",
    "track": { "id": "uuid", "title": "Song", "artists": ["Band"], "album": "Record" },
    "size_bytes": 8123456, "state": "ready", "pinned": false, "reason": "played", "hits": 4,
    "last_access_at": "…", "created_at": "…", "expires_at": "…" }
  ```
  `state` ∈ `downloading` (queued or running), `ready`, `failed`. `reason` says why it was kept: `played`, `pinned`, `transcode`, `stream`, `analysis`, or `prefetch:<policy kind>`. `track` is null for artwork and videos. `expires_at` is the last use plus `expiration_days` (pinned files never expire).
- `POST /storage/cache/pin` body `{ "track_ids"?: [uuid], "album_id"?, "artist_id"?, "playlist_id"? }` (at least one; at most 5000 tracks) → `{ "pinned", "queued" }`. Pins the tracks' primary files: they're never removed by ordinary eviction. `pinned` counts files that were already cached (or already downloading); `queued` counts files that weren't, are now pinned and are queued for download. Local files, files larger than `max_item_mb`, and files whose location can't be read right now aren't counted. An artist means their own tracks and the tracks of albums credited to them. `404` for an unknown album, artist or playlist; `409 cache_disabled` while the cache is off. Audited as `storage.cache.pin`.
- `POST /storage/cache/unpin` (same body) → `{ "unpinned" }`. The files stay cached as ordinary entries (a pin that never downloaded is dropped). Audited as `storage.cache.unpin`.
- `POST /storage/cache/evict` body `{ "entry_ids"?: [uuid], "unpinned"?: bool }` → `{ "evicted", "freed_bytes" }`. With `entry_ids`, those entries are removed, pinned ones too (downloads in progress are left alone); with `unpinned: true`, every entry that isn't pinned; with neither, ordinary eviction: expired files, then down to the size and free-space limits. Audited as `storage.cache.evict`.
- `POST /storage/cache/prefetch` → `{ "queued" }`: runs the enabled policies now, even when scheduled prefetching is off. `409 cache_disabled` while the cache is off.
- `GET /storage/cache/policies` → `{ "items": [Policy] }`, by priority. `POST /storage/cache/policies` → `201 Policy`. `PATCH /storage/cache/policies/{id}` (any field; changing `kind` drops params that kind doesn't use) → Policy. `DELETE /storage/cache/policies/{id}` → `204` (its cached files stay as ordinary entries). Audited as `storage.cache.policy.create|update|delete`.
  ```json
  { "id": "uuid", "kind": "frequent", "enabled": true, "target": null,
    "params": { "min_plays": 5, "days": 30, "limit": 200 }, "location": null, "priority": 100, "created_at": "…" }
  ```
  Body: `{ "kind", "enabled"?, "target_id"?, "params"?, "location_id"?, "priority"? }` (`priority` 0–10000; lower runs first).
  - `frequent`: tracks played at least `min_plays` times (default 5) in the last `days` days (default 30), most played first.
  - `recent`: tracks played in the last `days` days, most recent first.
  - `favorites`: liked tracks of `params.user_id`, or (without it) liked by anyone, most liked first.
  - `playlist`, `artist`, `album`: every track of `target_id` (required; `target` is `{ "id", "name", "type" }`, or null once the target is gone).
  - `limit` (1–5000; default 200 for `frequent`, `recent` and `favorites`) applies to the policy's selection before local files are skipped. `user_id` is accepted by `frequent`, `recent` and `favorites`.
  - `location_id` limits a policy to one remote location (`422` for a local one).
  - Prefetching (`storage.cache_maintain`, every `prefetch_interval_minutes`) queues only remote files, highest priority first, within each location's daily background budget (`storage.background_fetch_daily_gb`) and not for locations whose cache policy is `never` or whose background work is restricted. It stops when the cache would be full of pinned files and higher-priority policy files. Files a policy keeps are evicted after files no policy wants (lowest priority first) and don't expire while a policy wants them.

**When files are cached.** A remote file is kept when it's played (`cache_on_play`, or the location's `cache_policy` is `always`; queued at most once per file per ten minutes), pinned, prefetched by a policy, or read for transcoding. Files read for analysis, fingerprints or recognition are kept only when the location's `cache_policy` is `always`. `never` stops automatic caching from that location (pins still work). A cached copy is used only while its ETag matches the library's; a changed object is downloaded again. Expired copies are still played while their location can't be reached. Downloads are checked (size, and SHA-256 when the provider, the copy or the library knows one) before they're used.

**Eviction.** When space is needed: expired files first, then the least recently used (`lru`) or least often used (`lfu`, ties by recency) files, files no policy keeps before policy files. Pinned files are never removed to make room; a download that would need that is refused. Both `max_size_gb` and `min_free_gb` (free space on the cache's disk) hold.

**Events.** `storage.cache_threshold_reached` `{ "used_bytes", "max_bytes", "percent", "free_bytes" }` when the cache crosses 90% of `max_size_gb` or free disk drops below `min_free_gb`, once per crossing (re-armed below 80% with enough free space); administrators (`storage.manage`) get a notification.

**Settings group `storage_cache`** (`storage.manage` or `system.manage`): `GET` / `PUT /settings/storage_cache`:
`{ "enabled": true, "max_size_gb": 20, "min_free_gb": 5, "expiration_days": 30, "eviction": "lru", "cache_on_play": true, "prefetch": true, "prefetch_interval_minutes": 60, "max_concurrent_downloads": 2, "auto_cleanup": true, "max_item_mb": 2048 }`.
- `max_size_gb` > 0 (fractions allowed), `min_free_gb` ≥ 0, `expiration_days` 0–3650 (0 keeps files until space is needed), `eviction` ∈ `lru`, `lfu`, `prefetch_interval_minutes` 5–10080, `max_concurrent_downloads` 1–32 (queued downloads; a download a person waits for doesn't wait for a slot), `max_item_mb` 1–1048576.
- `auto_cleanup` removes expired files and shrinks the cache to its limits on the maintenance schedule (every `prefetch_interval_minutes`, or hourly without prefetch).
- `enabled: false` stops new downloads, prefetching and pins; files already cached are still played until they're evicted.
