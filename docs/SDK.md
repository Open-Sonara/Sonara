# Sonara SDKs

Sonara has two official software development kits. Both cover the REST API, real-time events and the module protocol, and come with testing tools.

| | Python | TypeScript / JavaScript |
|-|--------|-------------------------|
| Location | [sdk/python](../sdk/python) (`sonara-sdk`) | [sdk/typescript](../sdk/typescript) (`sonara-sdk`) |
| Runtime | Python 3.11+, `httpx` | Node 20+ (the API client and events also work in browsers); no runtime dependencies |
| API client | `SonaraClient` | `SonaraClient` |
| Events | `events()` (server-sent events, resumes with `since`) | `events()` (async iterator, resumes with `since`) |
| Modules | `Module` (decorators) | `Module` (`sonara-sdk/module`) |
| UI blocks | `sonara_sdk.ui` | `ui` |
| Manifests | `Manifest` with `check()` | `Manifest` type with `checkManifest()` |
| Logging | `sonara_sdk.log.configure_logging()` | `sonara-sdk/log` `createLogger()` |
| Testing | `SonaraHarness`, `MockSonara` | `SonaraHarness`, `MockSonara` (`sonara-sdk/testing`) |
| Directory tools | `sonara-registry` (checksums, keys, signatures) | — |

[examples/sonara-example-module](../examples/sonara-example-module) is a complete module built with the Python SDK. It includes a manifest, interface extensions, hooks, a music service, tests and a Dockerfile.

## Authentication

- **Scripts and services** use an API key (Settings → API keys). A key reaches only what its scopes allow, and never the administration endpoints. See [DEVELOPERS.md](DEVELOPERS.md).
- **Modules** don't need you to create a key. Sonara creates a service account and a scoped key when an administrator enables the module, and sends them with `POST /sonara/v1/activate`. The SDKs keep them, and `module.client()` returns a client that uses that key.
- **Public pages** shouldn't contain keys at all. Use the public profile and widget endpoints instead.

Both clients:
- send `Authorization: Bearer <key>`;
- retry `429` and `503` answers (honoring `Retry-After`);
- raise `SonaraAPIError` with `status`, `code`, `message`, `details` and `fields`, which holds the field errors of a `validation_error`.

## Events

`events()` connects to `GET /api/v1/events?channels=&since=`. After a dropped connection it reconnects with the last `seq`, and the server replays what was missed (the last 200 events per user, for a day). `ping` and `hello` frames are skipped.

## Writing a module

A module is a web service that answers Sonara's signed requests (see [MODULES.md](MODULES.md)). With an SDK you register handlers, and the SDK does the rest:
- it checks every signature in constant time and refuses requests older than five minutes;
- it handles `activate`, `configure`, `deactivate`, `uninstall` and `health`;
- it dispatches hooks, UI pages, actions, provider operations and recognition;
- it answers `500` with the error when a handler fails, so Sonara logs it and retries hooks. Raising or throwing `NotFound` answers `404`, which providers use to mean "not found" rather than "unavailable".

With a manifest passed to `Module`, `GET /manifest.json` serves it, so administrators can register the module by its address (`http://my-module:8080/manifest.json`).

```python
module = Module("community.example.hello", manifest=manifest)

@module.on("playback.completed")
def played(event): ...

@module.ui("/cards/status")
def status(request): return ui.page("Status", ui.text(f"Hello {request.user_id}"))

@module.provider("search_tracks")
def search(request): return {"tracks": [...]}

@module.on_configure
def configured(config): ...

module.serve(port=8080)
```

```ts
const module = new Module("community.example.hello", { manifest });
module.on("playback.completed", (event) => { /* … */ });
module.ui("/cards/status", (request) => ui.page("Status", [ui.text(`Hello ${request.userId}`)]));
module.provider("search_tracks", async () => ({ tracks: [] }));
module.serve(8080);
```

## Testing

- **`SonaraHarness`** activates a module with a random secret and a fake key, then calls it the way Sonara does: signed hooks, UI pages, actions, provider operations and health. No network is involved.
- **`MockSonara`** is a real HTTP server on localhost. It serves an in-memory library (tracks, search, now playing, playlists) for code that uses the API client. It answers with the same error envelope as Sonara.

The signature algorithm is tested against the same vector in the server, the Python SDK and the TypeScript SDK, so all three always agree.

## Versioning and compatibility

- **The protocol** is versioned: `sonara_api_version: "1"` in manifests, and `/sonara/v1/...` for requests to modules. Sonara refuses manifests for an API version it doesn't speak.
- **Within a version,** changes are additive only:
  - new optional fields in requests, answers and events;
  - new events and new block types, which a module never receives unless it asks for them;
  - new endpoints.
  Modules must ignore fields they don't know.
- **Removing or changing** something needs a new API version. The old version keeps working for at least two minor Sonara releases, and for at least six months, after the new one ships. The deprecation is announced in the [CHANGELOG](../CHANGELOG.md), and responses to deprecated endpoints will carry a `Deprecation` header during that time.
- **The REST API** (`/api/v1`) follows the same rules; see [API.md](API.md).
- **The SDKs** follow semantic versioning. A major SDK version is tied to an API version.

## Publishing a module

1. Publish the container image and the manifest at a stable `https://` address, one manifest per release.
2. Compute the checksum with `sonara-registry release manifest.json <url>`, which also signs the manifest if you pass `--key`.
3. Open a pull request against a module directory, or run your own directory. See [MODULES.md](MODULES.md#community-module-directory).

Sonara never installs or updates a module by itself. An administrator chooses each release. It is registered switched off, and its permissions wait for review.
