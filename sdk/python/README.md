# Sonara SDK for Python

The Python SDK for [Sonara](../../README.md). It covers three jobs:

- **Calling the API.** `SonaraClient` works with an API key or a module's service key. Errors come back typed, and rate-limited calls are retried.
- **Receiving events.** `events()` reads server-sent events and resumes where it left off after a reconnect.
- **Writing modules.** `Module` handles signature checks, hooks, health, declarative UI pages, context actions, catalog provider and recognition operations, and a small HTTP server that needs nothing outside the standard library.

It also includes manifest helpers, JSON logging, a mock Sonara server and a test harness. The `sonara-registry` tool publishes modules in a module directory.

Requires Python 3.11+ and `httpx`.

```bash
pip install ./sdk/python                # or: pip install "sonara-sdk[registry]" for signing tools
```

## Calling the API

```python
from sonara_sdk import SonaraClient, SonaraAPIError

with SonaraClient("https://music.example.org", "snr_…") as sonara:
    for track in sonara.paginate("tracks"):
        print(track["title"])
    try:
        sonara.create_playlist("Road trip", ["<track id>"])
    except SonaraAPIError as error:
        print(error.status, error.code, error.fields)
```

Paths are relative to `/api/v1`. Use `get`, `post`, `put`, `patch` and `delete` for endpoints without a helper. An API key can only reach what its scopes allow; see [docs/DEVELOPERS.md](../../docs/DEVELOPERS.md).

## Events

```python
from sonara_sdk import events

for event in events("https://music.example.org", "snr_…", channels=["playback"]):
    print(event["type"], event["payload"])
```

## A module

```python
from sonara_sdk import Module, ui
from sonara_sdk.log import configure_logging

configure_logging()
module = Module("community.example.hello", manifest=MANIFEST)


@module.on("track.discovered")
def discovered(event):
    module.state.setdefault("seen", []).append(event.payload["track_id"])


@module.ui("/cards/status")
def status(request):
    return ui.page("Hello", ui.stats(("Tracks seen", str(len(module.state.get("seen", []))))))


module.serve(port=8080)
```

Sonara signs every request it sends. `Module.handle` refuses requests that are unsigned, older than five minutes or changed in transit. The module's secret, API key and configuration arrive on activation. With `manifest=` set, `GET /manifest.json` serves the manifest, so an administrator can register the module by its address. [examples/sonara-example-module](../../examples/sonara-example-module) is a complete module with tests and a Dockerfile.

## Testing

```python
from sonara_sdk.testing import SonaraHarness, MockSonara

harness = SonaraHarness(module, config={"greeting": "Hi"})  # signs requests like Sonara does
assert harness.hook("track.discovered", {"track_id": "t1"})[0] == 200
page = harness.ui("/cards/status")

with MockSonara() as sonara:  # a real HTTP server on localhost
    sonara.tracks.append({"id": "t1", "title": "Song", "artists": [{"name": "A"}]})
    client = SonaraClient(sonara.url, sonara.api_key)
```

## Publishing in a module directory

```bash
sonara-registry keygen registry-key.pem          # prints the public key for SONARA_MODULE_REGISTRY_PUBLIC_KEY
sonara-registry release manifest.json https://example.org/hello/1.0.0/manifest.json --key registry-key.pem
sonara-registry sign registry.json --key registry-key.pem
sonara-registry verify registry.json --public-key <base64 public key>
```

The index format is described in [docs/MODULES.md](../../docs/MODULES.md#community-module-directory).

## Development

```bash
cd sdk/python
python -m pytest            # tests
ruff check . && ruff format --check . && mypy src
```

Licensed under AGPL-3.0-or-later, like Sonara.
