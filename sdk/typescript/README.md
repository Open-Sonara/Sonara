# Sonara SDK for TypeScript and JavaScript

The TypeScript and JavaScript SDK for [Sonara](../../README.md). It has no runtime dependencies.

| Import | Runs in | What it is for |
|--------|---------|----------------|
| `sonara-sdk` | Node 20+ and browsers | `SonaraClient` (REST API, typed errors, retries), `events()` (server-sent events with resume), `ui` blocks, manifest types and `checkManifest` |
| `sonara-sdk/module` | Node | `Module`: signature checks, hooks, health, declarative UI pages, context actions, provider and recognition operations, and an HTTP server |
| `sonara-sdk/testing` | Node | `SonaraHarness`, which calls a module the way Sonara does, and `MockSonara`, an in-memory API server on localhost |
| `sonara-sdk/log` | Node | JSON logging |

## Calling the API

```ts
import { SonaraClient, SonaraAPIError } from "sonara-sdk";

const sonara = new SonaraClient("https://music.example.org", { apiKey: "snr_…" });
for await (const track of sonara.paginate("tracks")) console.log(track.title);
try {
  await sonara.createPlaylist("Road trip", ["<track id>"]);
} catch (error) {
  if (error instanceof SonaraAPIError) console.log(error.status, error.code, error.fields);
}
```

Paths are relative to `/api/v1`. Use `get`, `post`, `put`, `patch` and `delete` for endpoints without a helper. An API key can only reach what its scopes allow; see [docs/DEVELOPERS.md](../../docs/DEVELOPERS.md). Don't put API keys in public web pages. For public pages, use the public profile and widget endpoints.

## Events

```ts
import { events } from "sonara-sdk";

const stop = new AbortController();
for await (const event of events("https://music.example.org", "snr_…", { channels: ["playback"], signal: stop.signal })) {
  console.log(event.type, event.payload);
}
```

## A module

```ts
import { ui } from "sonara-sdk";
import { Module } from "sonara-sdk/module";
import { createLogger } from "sonara-sdk/log";

const log = createLogger("hello");
const module = new Module("community.example.hello", { manifest });
let seen = 0;

module.on("track.discovered", () => void seen++);
module.ui("/cards/status", () => ui.page("Hello", [ui.stats(["Tracks seen", String(seen)])]));
module.action("count", (request) => ui.result(`${(request.body.target_ids as string[]).length} selected`));
module.serve(8080);
log.info("listening", { port: 8080 });
```

Sonara signs every request it sends: `X-Sonara-Signature: sha256=HMAC(secret, "<ts>.<METHOD>.<path>.<body>")`. `handle()` refuses requests that are unsigned, older than five minutes or changed in transit. The module's secret, service key and configuration arrive on activation. With `manifest` set, `GET /manifest.json` serves it, so an administrator can register the module by its address.

## Testing

```ts
import { MockSonara, SonaraHarness } from "sonara-sdk/testing";

const harness = await SonaraHarness.create(module, { greeting: "Hi" });
await harness.hook("track.discovered", { track_id: "t1" });
const page = await harness.ui("/cards/status");

const sonara = await MockSonara.start();
sonara.tracks.push({ id: "t1", title: "Song", artists: [{ name: "A" }] });
const client = new SonaraClient(sonara.url, { apiKey: sonara.apiKey });
await sonara.stop();
```

## Development

```bash
cd sdk/typescript
npm install
npm test          # compiles to dist/ and runs node --test
```

The protocol and manifest are documented in [docs/MODULES.md](../../docs/MODULES.md) and [docs/SDK.md](../../docs/SDK.md). Licensed under AGPL-3.0-or-later, like Sonara.
