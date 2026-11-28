# Building on Sonara

Sonara has a documented REST API, a real-time event stream and embeddable Now Playing widgets. This page
covers how to authenticate, what each API key scope allows, the event protocol, widgets and limits. The full
endpoint reference is [API.md](API.md); the interactive OpenAPI documentation is served by your server at
`/api/docs` (machine-readable at `/api/openapi.json`).

The [Python and TypeScript SDKs](SDK.md) wrap the API, the event stream and the module protocol, and include a mock
server for tests. Modules (extensions that run as their own services) are covered in [MODULES.md](MODULES.md).

## Authentication

| Method | Use it for | How |
|--------|-----------|-----|
| Session cookie | The web app | Sign in; writes need the `X-CSRF-Token` header |
| Session token | Apps that sign in as a user | `POST /api/v1/auth/login` with `"issue_token": true`, then `Authorization: Bearer <token>` |
| API key | Scripts, bots, home automation, overlays | Settings → Developer → API keys, then `Authorization: Bearer snr_…` |
| Widget token | Public widgets on websites and streams | Settings → Developer → Widgets; the token is part of the widget URL |

API keys act as you, limited to their scopes. They are shown once and stored only as a hash. You can give a
key an expiry date and revoke it at any time. Keys can never manage accounts, sessions, keys, widgets,
privacy or server settings.

| Scope | Allows |
|-------|--------|
| `playback:read` | `/me/now-playing`, `/me/recently-played`, `/me/playback`, devices and queue (read), the event stream |
| `playback:write` | Controlling devices and the queue |
| `library:read` / `library:write` | Tracks, albums, artists, search, artwork, lyrics, recommendations, favorites and ratings; writes need `library:write` and the matching permission |
| `playlists:read` / `playlists:write` | Playlists, folders and smart playlists |
| `statistics:read` | Statistics, Rewind and listening history |
| `downloads:read` / `downloads:write` | Acquisition jobs |

A request outside the key's scopes gets `403` with `error.details.missing_scope`. Your account's own
permissions still apply.

## Now Playing

`GET /api/v1/me/now-playing` returns what you are playing:

```json
{
  "playing": true,
  "status": "playing",
  "track": {
    "id": "…", "title": "Midnight Reverie",
    "artists": [{ "id": "…", "name": "Example Artist" }],
    "album": { "id": "…", "name": "After Hours", "release_year": 2026, "artwork_url": "https://…" },
    "duration_ms": 242000, "genres": ["Electronic"], "explicit": false, "url": "https://…"
  },
  "playback": { "position_ms": 84200, "started_at": "…", "updated_at": "…", "playback_rate": 1.0,
                "shuffle": false, "repeat": "off" },
  "music_video": { "available": false }
}
```

Positions are not pushed every second. To compute the current position, take `position_ms` and, while
`status` is `playing`, add the time since `updated_at`.

**Public sharing is off by default.** In Settings → Privacy, choose a public handle and switch on what to share:
Now Playing, listening history and 30-day statistics. You can also hide explicit tracks (hidden by default),
hide artists or playlists, and start a private listening session. Shared data is then available without
signing in:

- `GET /api/v1/public/users/{handle}/now-playing`
- `GET /api/v1/public/users/{handle}/recently-played`
- `GET /api/v1/public/users/{handle}/statistics`
- `GET /api/v1/public/users/{handle}/now-playing.svg`

Public responses never include devices, file paths, usernames or server details. Artwork links in them are
signed and only work for covers Sonara handed out.

## Real-time events

Connect to `wss://<your server>/api/v1/ws` with a session cookie (same origin), a bearer token or an API key
(`playback:read`), or with `?widget=wgt_…` for public Now Playing only.

1. The server sends `hello` `{ version, seq, heartbeat_s, reconnect: { min_ms, max_ms }, channels }`, then
   `snapshot` `{ now_playing }`.
2. You send `{"type": "subscribe", "channels": ["playback", "library", "playlist", "download"], "since": <seq>}`.
   The reply `subscribed` lists the granted and the `denied` channels. With `since`, events you missed are
   replayed in order; if too many were missed you get `resync`, so fetch the state again.
3. Events look like `{ id, type, version, ts, seq, session_id, payload }`. `seq` increases per user.
4. The server sends `ping` every 25 seconds when idle; you may send `ping` (answered with `pong`). Reconnect
   with a growing delay between `reconnect.min_ms` and `reconnect.max_ms` and pass the last `seq` you saw.

| Channel | Events | Needs |
|---------|--------|-------|
| `playback` | `playback.started`, `.paused`, `.resumed`, `.stopped`, `.seeked`, `.track_changed`, `.completed`, `.queue_updated`, `.device_changed` | `library.stream` (keys: `playback:read`) |
| `library` | `library.track_added`, `library.track_removed` (per import, or a count per scan) | `library.view` (keys: `library:read`) |
| `playlist` | `playlist.updated` (playlists you own or collaborate on) | `library.view` (keys: `playlists:read`) |
| `download` | `download.progress` (every few seconds while downloading), `.completed`, `.failed` | `acquisition.request` (keys: `downloads:read`) |
| `workspace` | `workspace.updated` (`{ what }`: your library sidebar, layout or panels changed on another device) | `library.view` (keys: `library:read`) |

Limits: 10 connections per user per server process; more than 60 messages in 10 seconds closes the socket
(code 1008). Close codes: 4401 not signed in, 4403 not allowed, 4429 too many connections.

**Server-sent events** are a listen-only alternative: `GET /api/v1/events?channels=playback,library&since=<seq>`
(or the `Last-Event-ID` header) returns `text/event-stream` with the same events (`id:` is the `seq`) and a
heartbeat comment every 25 seconds.

### JavaScript example

```js
const ws = new WebSocket("wss://music.example.com/api/v1/ws?widget=wgt_yourWidgetToken");
ws.onmessage = (message) => {
  const data = JSON.parse(message.data);
  if (data.type === "snapshot" || data.type === "now_playing") {
    const track = data.now_playing?.track;
    document.querySelector("#np").textContent = track ? `${track.title} — ${track.artists.map((a) => a.name).join(", ")}` : "";
  }
};
```

### Python example

```python
import asyncio, json, websockets  # pip install websockets

async def main() -> None:
    headers = {"Authorization": "Bearer snr_yourApiKey"}
    async with websockets.connect("wss://music.example.com/api/v1/ws", additional_headers=headers) as ws:
        await ws.send(json.dumps({"type": "subscribe", "channels": ["playback"]}))
        async for raw in ws:
            event = json.loads(raw)
            if event.get("type", "").startswith("playback."):
                print(event["type"], event["payload"].get("track_id"))

asyncio.run(main())
```

## Widgets

Create widgets in Settings → Developer → Widgets. Each one has its own token, appearance and list of allowed
domains. Each widget can be embedded in several ways:

| Format | URL (`/api/v1/public/widgets/<token>…`) | Notes |
|--------|------------------------------------------|-------|
| HTML (iframe, OBS browser source) | `.html` | Refreshes itself; transparent backgrounds work in OBS |
| JavaScript | `.js` | `<script src="…/widgets/<token>.js" data-width="480px" data-height="128px"></script>` inserts the iframe |
| SVG (Markdown, READMEs) | `.svg` | `![Now playing](https://…/widgets/<token>.svg)`; the cover is embedded |
| PNG snapshot | `.png` | For places that don't show SVG |
| JSON | `.json` | `{ now_playing, last_played, options }` |
| Events | `/events` | Server-sent events with fresh JSON whenever playback changes |

Options: light or dark theme, background color or transparent, accent color, corner radius, compact or
expanded layout, font (system, serif, mono, rounded), and whether to show artwork, progress, artist, album and
duration. When nothing is playing a widget can show the last played track, a message, or nothing. It can also
link back to Sonara.

Widgets show only what your public profile shares; turn public Now Playing off and every widget goes quiet.
With allowed domains set, the HTML widget can only be framed by those sites and the JSON and event endpoints
answer only their origins. Images (SVG, PNG) can't be limited by domain. Revoking a widget token breaks every
embed that uses it.

## Rate limits

Public endpoints: 240 requests per minute per address and endpoint group. Authenticated endpoints follow the
server's normal limits. When you go over a limit you get `429` with a `Retry-After` header. Please cache
Now Playing for a few seconds and use the event stream instead of polling quickly.

## Modules and event webhooks

- **Modules.** To extend Sonara with your own service (hooks, interface extensions, music services, recognition), write a module. See [MODULES.md](MODULES.md).
- **Event webhooks.** To receive Sonara events on your own server without writing a module, create an event webhook in Settings. See API.md, "Event webhooks".
- **API key scope `imports:write`.** It allows starting imports and subscriptions, and resolving or importing links.
