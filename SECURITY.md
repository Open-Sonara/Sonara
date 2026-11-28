# Security Policy

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private vulnerability reporting on this repository ("Security" → "Report a vulnerability"). Include the affected version, a description, reproduction steps and the impact you expect. You will receive an acknowledgement within a few days; fixes are released as soon as practical and credited in the changelog unless you prefer otherwise.

## Supported versions

Only the latest 1.x release receives security fixes.

## Threat model (summary)

Sonara is a self-hosted service typically reachable on a home network and sometimes from the internet through a reverse proxy. It processes untrusted input from authenticated users (playlist files, URLs, metadata), from external services (playlist and metadata APIs, media sources) and from the filesystem (tags, artwork).

| Asset | Threats | Controls |
|-------|---------|----------|
| Accounts | Credential stuffing, session theft, CSRF | Argon2id; per-user and per-IP login rate limits; opaque 256-bit session tokens stored only as SHA-256 hashes; `HttpOnly`/`SameSite=Lax`/`Secure` cookies; per-session CSRF token required on unsafe cookie-authenticated requests; session revocation; password change revokes other sessions. |
| Second factor | Phishing of passwords, code replay, brute force of codes | Optional TOTP per user; setup needs the password and a confirming code; secrets encrypted at rest; recovery codes stored only as SHA-256 hashes and single-use; a used code can't be reused; challenges are single-use, expire in 5 minutes and close after 5 wrong codes, plus 10 attempts per user per 15 minutes; turning it on signs out other sessions; changes and recovery-code use notify the user and are audited. |
| Single sign-on (OpenID Connect) | Login CSRF, token substitution, account takeover by e-mail, open redirects | PKCE (S256), nonce, single-use state bound to the browser by an `HttpOnly` cookie; ID tokens must use asymmetric algorithms and pass signature, issuer, audience/azp, expiry and nonce checks; accounts matched by issuer + subject; e-mail linking only for verified addresses and only when enabled; automatic registration off by default; the client secret lives only in the environment; `next` limited to same-site paths. |
| First-run setup | Hijacking an unconfigured server | First admin can be created exactly once (advisory lock); optional `SONARA_SETUP_TOKEN`; documentation advises not exposing the server before setup. |
| Content restrictions | A restricted user reaching hidden music | Enforced in the database layer: the request's session adds loader criteria for tracks, albums and artists to every ORM query, so new endpoints inherit them; hidden items answer 404 everywhere, including streaming; only administrators (`users.manage`) can change them, and changes are audited. Tests cover browsing, search, playlists, the queue, streaming, lyrics, events, statistics and recommendations. |
| Authorization | Privilege escalation | Permissions enforced server-side via dependencies on every endpoint; tests exercise admin endpoints as a standard user; last active administrator cannot be removed or disabled. |
| Filesystem | Path traversal, symlink escape, writes to user libraries | All paths resolved with `realpath` and confined to configured library bases; directory browser cannot leave the bases; read-only roots are never written; Sonara never chowns music directories; deleting a library root never deletes files; resolving duplicates never deletes files — on explicit request (or by the automatic tier 1–2 rule an administrator chose) it moves files of writable libraries to the quarantine folder. |
| Server-side requests (Phase 4+) | SSRF via playlist/media URLs | Provider-specific URL allow-lists, scheme allow-list, DNS resolution checks rejecting loopback/private/link-local/multicast ranges, redirect re-validation, timeouts and size limits. |
| Media processing (Phase 2+) | Command injection, resource exhaustion | No shell execution; fixed argument lists for FFmpeg/yt-dlp; no user-supplied tool arguments; per-job temp directories; timeouts and resource limits; workers run unprivileged. |
| Third-party credentials | Disclosure | Encrypted at rest with Fernet using a key derived (HKDF) from the server secret; never returned by the API; redacted from logs and audit entries. |
| Lyrics provider (LRCLIB) | Privacy, abusive request rates, hostile responses, writes into the library | Only title, artist, album and duration are sent, never files, paths or user data; fixed host over HTTPS; requests spaced out across workers through Redis, `Retry-After` honored, failures backed off for a day; responses parsed defensively and lyrics capped at 100,000 characters; turned off with `lyrics.lrclib_enabled`; the optional `.lrc` copy is written only into managed (writable) roots through the path guard and never overwrites a file. |
| Metadata providers (MusicBrainz, Cover Art Archive, Last.fm) | Privacy, abusive request rates, hostile responses, key disclosure | Only track metadata (titles, artist names, ISRCs, MusicBrainz ids) is sent, never files, paths or user data; the Last.fm key lives only in the environment and is never stored in the database or returned by the API; can be turned off under the `library` enrichment settings; fixed hosts over HTTPS; one request per second shared across workers through Redis with back-off on 503/429; JSON parsed defensively; cover images capped at 20 MB and validated like any artwork. |
| Spotify connection | Login CSRF, code interception, account mix-ups | OAuth authorization code with PKCE (no client secret stored); single-use `state` kept 10 minutes in Redis and bound to the user who started the flow; read-only playlist scopes only; disconnect deletes the stored tokens. |
| Sonara Connect WebSocket | Cross-site WebSocket hijacking, controlling another listener's devices, floods | Authenticated with the session cookie or a bearer token; the `Origin` must match the host, `SONARA_PUBLIC_URL` or `SONARA_CORS_ORIGINS`; the device must belong to the user, and commands only reach that user's connected devices; the session is re-checked every minute; 16 KB message and 100-messages-per-10-seconds limits; presence and state live only in Redis. |
| Webhooks | SSRF into the server's network, token disclosure, mention spam | URLs validated on save (https only; Discord URLs must match Discord's webhook format) and again on every delivery: the host is resolved once, every address checked (loopback, link-local and cloud-metadata, multicast and reserved ranges always refused, private networks and plain `http` only when `notifications.allow_private_networks` is on, and then only for administrators), and the request sent to the checked address with the real host as `Host` and TLS server name; no redirects; 10 s timeout; URLs and signing secrets encrypted at rest and never returned; Discord messages disable mentions; generic deliveries are HMAC-signed with a timestamp. |
| Logs and notifications | Secret leakage | Logging filter redacts tokens, passwords, keys, cookies and URL credentials; HTTP client request logs (which would show webhook URLs with their path tokens) are off; notification payloads exclude credentials and server paths. |
| Exports | Formula and playlist-line injection, leaking hidden tracks | CSV values starting with `= + - @`, tab or carriage return are prefixed; control characters are stripped from playlist names and every M3U field; exports and copies made by a restricted user only include tracks they may see. |
| Backups | Crafted backup files | Restores accept only the tables and columns of this schema and the files a backup contains, checked before anything is changed; identifiers are quoted with psycopg's `sql.Identifier`; tar members are checked and extracted with the `data` filter. |
| Resource use | One user stalling the server | Transcodes are limited per process (`SONARA_MAX_TRANSCODES`, default 2; others get the original file) and custom bitrates snap to seven steps; image uploads are processed in the thread pool, not on the event loop. |
| API keys (1.x) | Over-broad access, key theft | Keys are scoped (playback, library, playlists, statistics, downloads; read/write), matched against each request's method and path; anything else (accounts, sessions, administration, settings, keys, widgets, privacy) is refused; shown once and stored only as SHA-256 hashes; optional expiry; revocation takes effect immediately; last use recorded. |
| Public sharing and widgets (1.x) | Unintended disclosure of listening activity, embedding abuse | Everything public is off by default and needs a self-chosen handle (never the login name); explicit tracks hidden by default; hidden artists and playlists and private sessions apply to every public view; public responses carry no devices, paths, usernames or server details; artwork links are HMAC-signed; widget tokens can only read the public view and are revocable; the HTML widget sends `frame-ancestors` for allowed domains and JSON/events answer CORS only for them; public endpoints are rate limited per address. |
| Real-time events (1.x) | Cross-site WebSocket hijacking, data leaks between users, floods | Cookie connections must come from Sonara's origin; channels need the matching permission (and scope for API keys); events are per user; widget connections only receive the public Now Playing view; sessions re-checked every minute; 10 connections per user per process, 60 messages per 10 s. |
| Inbox and recognition (1.x) | Losing files, writing outside libraries, sending audio to third parties | The inbox must not overlap any library; files are copied and verified (SHA-256) before an original is removed; temporary names until verified; a durable journal allows rollback; quarantine instead of deletion (deleting a quarantined file is an explicit action); recognition sends only compressed fingerprints and durations to AcoustID, with the operator's own key. |
| Web UI | XSS, clickjacking | React escaping; strict Content-Security-Policy, `frame-ancestors 'none'`, `nosniff`, referrer policy and permissions policy from the gateway. |

## Hardening recommendations for operators

- Put Sonara behind a TLS-terminating reverse proxy before exposing it to the internet, and keep `SONARA_COOKIE_SECURE=auto` (or `true`).
- Set `SONARA_SETUP_TOKEN` if the server is reachable before the setup wizard is finished.
- Keep public registration disabled unless you need it; prefer invitations.
- Mount existing music collections read-only (`:ro`) unless Sonara should manage them.
- Keep Sonara's backups (they include the secret key) somewhere other than the server, and treat them like passwords. See [docs/BACKUPS.md](docs/BACKUPS.md).
- If you put your own reverse proxy in front, set `SONARA_GATEWAY_TRUSTED_PROXIES` (and `SONARA_TRUSTED_PROXIES`) to its address rather than the default private ranges, so clients on your network can't claim another address in `X-Forwarded-For`.
- Keep images up to date (`docker compose pull && docker compose up -d`).

## Pre-release review (Phase 10)

Before the first release, an independent read-only review covered authentication, sessions and CSRF, authorization and ownership on every router, the playlist sharing model, content restrictions, the Connect WebSocket, outbound requests and webhooks, single sign-on and two-factor sign-in, backups, file paths, uploads, exports, logging, the gateway headers and the web UI. It found no critical or high-severity issues. These were fixed:

| Finding | Severity | Fix |
|---------|----------|-----|
| Single sign-on linking by e-mail could link a provider account to any Sonara user with that address, including administrators, users with two-factor sign-in, and addresses users typed in themselves ("pre-hijacking"). | Medium | E-mail linking only uses addresses an administrator set (or a verified invitation or provider set): `users.email_verified`. It never links administrators or accounts with two-factor sign-in, and it audits and notifies whenever it links. |
| One user could stall the API with many distinct transcodes or huge image uploads. | Medium | A per-process transcode limit with a fallback to the original file, custom bitrates snapped to steps, and upload handlers moved off the event loop. |
| `next=` after sign-in accepted control characters, which browsers strip, allowing an open redirect. | Low | Values with control characters or backslashes are refused on the server and in the web app, which also checks the resolved origin. |
| Sign-in limits counted in two steps (racy), and the per-account limit let anyone lock an account out. | Low | Atomic count-then-check. Limits are per account and address, per address, and per account overall at five times the strict limit. Two-factor codes also have a daily cap. |
| Webhook URLs (with path tokens) appeared in HTTP client logs. | Low | Those logs are off. |
| Restricted users could see the titles of hidden tracks through exports and copies, and viewing someone else's smart playlist refreshed it under the viewer's restrictions. | Low | Exports, copies, merges and adds go through the restricted session. Smart playlists refresh only for their owner, under the owner's restrictions, inline or in the scheduled job. |
| M3U line injection through playlist names, and missing CSV prefixes. | Low | Control characters are stripped and the CSV guard extended. |
| A crafted backup could inject SQL during `sonara restore`. | Low | Strict validation before any change, and quoted identifiers. |
| Private-network webhooks, once allowed, let every user probe the local network. | Low | Only administrators may target private networks. |

Accepted, with documentation: client addresses can be claimed through `X-Forwarded-For` by clients inside the trusted proxy ranges (the default trusts private networks so proxies on your LAN work out of the box; narrow it as described above). The API docs page loads scripts from jsDelivr without integrity hashes (only `/api/docs`).

## Known limitations

- The Next.js UI requires `'unsafe-inline'` for scripts in the CSP (no third-party script origins are allowed). Moving to nonce-based CSP is tracked for Phase 10.
- If Redis is unavailable, login rate limiting fails open (logged) so an outage does not lock everyone out.
