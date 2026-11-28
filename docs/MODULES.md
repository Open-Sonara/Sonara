# Writing Sonara modules

A module adds functionality to Sonara without changing Sonara's code. Examples:
- a NAS scanner;
- Discord notifications;
- an extra metadata source;
- a music service;
- a custom dashboard card.

A module is a small web service that you run next to Sonara, usually as its own container.

**What Sonara never does:**
- runs module code in its own process;
- gives a module the database, the Docker socket, host directories, user credentials, other modules or administrator keys;
- installs or updates a module by itself.

An administrator starts the module and registers it in Sonara. The module gets exactly the permissions the administrator grants. A module that fails never affects playback.

This guide covers the protocol, version 1 (`sonara_api_version: "1"`). The [Python and TypeScript SDKs](SDK.md) implement it, with a mock server and test harness, and [Listening Journal](https://github.com/Open-Sonara/Sonara-Modules/tree/main/listening-journal) in Sonara-Modules is a complete module to start from. For the general REST API and real-time events, see [DEVELOPERS.md](DEVELOPERS.md).

## The pieces

```
sonara-example-module/
  manifest.json      # what the module is and what it needs
  README.md
  LICENSE
  Dockerfile
  module/            # your code, any language
  tests/
```

**Sonara → module.** Sonara sends signed HTTP requests to `<entrypoint>/sonara/v1/...`:
- hooks (events);
- health checks;
- user-interface content;
- actions;
- provider and recognition calls;
- lifecycle calls.

**Module → Sonara.** The module calls the normal REST API (`/api/v1`) with its **service API key**, which is limited to the scopes behind its granted permissions.

## Manifest

```json
{
  "id": "community.example.scanner",
  "name": "Example Music Scanner",
  "version": "1.0.0",
  "description": "Adds an external music scanner to Sonara.",
  "author": "Community Developer",
  "license": "MIT",
  "homepage": "https://example.org",
  "repository": "https://github.com/example/sonara-example-module",
  "sonara_api_version": "1",
  "minimum_sonara_version": "1.0.0",
  "runtime": "container",
  "capabilities": ["library_scanner", "ui_extension"],
  "permissions": ["library:read", "imports:create", "events:subscribe"],
  "events": ["track.discovered", "library.scan_completed"],
  "network": { "required": true },
  "entrypoint": "http://example-module:8080",
  "hooks": { "timeout_ms": 5000, "retries": 3 },
  "config_schema": {
    "folder": { "type": "string", "title": "Folder to scan", "required": true },
    "token": { "type": "string", "title": "NAS token", "secret": true },
    "depth": { "type": "integer", "title": "Depth", "minimum": 1, "maximum": 5, "default": 2 }
  },
  "frontend": {
    "sidebar": [{ "id": "scanner", "title": "Scanner", "icon": "folder", "source": "/pages/scanner" }],
    "dashboard_cards": [{ "id": "status", "title": "Scanner status", "source": "/cards/status", "refresh_s": 300 }],
    "context_actions": [{ "id": "rescan", "title": "Rescan folder", "targets": ["album"], "action": "rescan" }]
  }
}
```

Validation is strict: unknown keys are refused and every list is bounded.

| Field | Rules |
|-------|-------|
| `id` | Reverse-DNS style, lower case, at least one dot. Unique per server. |
| `version`, `minimum_sonara_version`, `maximum_sonara_version` | `1.2.3` style. A module that needs a newer Sonara, or another API version, registers as `incompatible` and can't be enabled. |
| `runtime` | `container` or `remote`. Both are HTTP services. In-process code is not supported. |
| `capabilities` | Module categories (see below). |
| `permissions` | What the module asks for. An administrator grants or denies each one. |
| `events` | Hook events to receive. Needs `events:subscribe`. |
| `entrypoint` | `http(s)://host[:port][/path]`. Private and container-network addresses are fine. Loopback and link-local addresses are refused. |
| `hooks` | `timeout_ms`: 500–10 000. `retries`: 0–5. |
| `config_schema` | Up to 40 settings. Each has a `type` (string, integer, number, boolean), a `title`, and optionally `description`, `default`, `enum`, `minimum`, `maximum`, `max_length`, `pattern`, `secret` and `required`. |
| `provider` | Makes the module a music service (see [Providers](#providers)). |
| `frontend` | Declarative user-interface extensions (see [User interface](#user-interface)). |

### Capabilities

| Capability | How it plugs in |
|------------|-----------------|
| `discovery_provider`, `metadata_provider`, `external_service`, `music_video_provider`, `recommendation_engine` | The music-service provider interface (`provider` section) and events |
| `recognition_provider` | The recognition interface: Sonara sends fingerprints to be identified |
| `acquisition_provider`, `filesystem_integration` | Events plus the Sonara Inbox. Put authorized files in the inbox folder and Sonara sorts them in. No direct file transfer in this version. |
| `library_scanner`, `storage_integration`, `automation_integration`, `audio_analysis`, `export_provider` | Events, the REST API and context actions |
| `notification_integration` | Events |
| `ui_extension`, `theme` | Declarative interface extensions and theme colors |
| `authentication_integration` | Not available: modules can't sign people in |

### Permissions

| Permission | What it allows | Service account (Sonara permissions; API key scopes) |
|------------|----------------|-------------------------------------------------------|
| `library:read` | Read the library: tracks, albums, artists, artwork, lyrics, search | `library.view`, `library.stream`; `library:read` |
| `library:write` | Edit metadata, tags, ratings and favorites | `metadata.edit`; `library:read`, `library:write` |
| `playback:read` | See what is playing (only for people who share their activity with modules) | `library.stream`; `playback:read` |
| `playback:write` | Control playback on devices | `library.stream`; `playback:write` |
| `playlists:read` / `playlists:write` | Read, or create and edit, playlists | `playlists.create`; `playlists:read`/`write` |
| `statistics:read` | Read listening statistics | `library.stream`; `statistics:read` |
| `imports:create` | Start playlist imports | `imports.create`; `imports:write` |
| `downloads:read` / `downloads:request` | See downloads, or request them from authorized sources | `acquisition.request`; `downloads:read`/`write` |
| `events:subscribe` | Receive hooks | none |
| `users:read` | Receive `user.created` (user name only) | none |

**The service account:**
- Enabling a module creates a **service account** for it. The account can't sign in, isn't listed among users, and can't be shared with.
- The account gets a role holding only the Sonara permissions in the table above.
- It also gets an API key limited to the matching scopes.
- Changing the grants replaces the key. Disabling the module disables the account, so the key stops working at once.

**Personal activity:**
- Events about one person's activity reach modules only for people who turned on **Share my activity with modules** (`PUT /api/v1/me/module-sharing`). It is off by default.
- These events are: playback, playlists, Rewind and discovery.

## Requests from Sonara

Every request carries these headers:

```
X-Sonara-Module: community.example.scanner
X-Sonara-Timestamp: 1767225600
X-Sonara-Signature: sha256=<hex HMAC-SHA256(secret, "<timestamp>.<METHOD>.<path>.<body>")>
X-Sonara-Request-Id: <hex>
X-Sonara-User: <uuid>          # when a person caused the request (UI content, actions)
```

`<path>` is the full path, such as `/sonara/v1/hooks`. `<body>` is the raw request body (empty for GET).

**Verifying requests:**
- Check the signature in constant time.
- Refuse timestamps older than five minutes.

Example in Python:

```python
expected = "sha256=" + hmac.new(secret.encode(), f"{ts}.{method}.{path}.".encode() + body, "sha256").hexdigest()
if not hmac.compare_digest(expected, request.headers["X-Sonara-Signature"]) or abs(time.time() - int(ts)) > 300:
    reject()
```

**Answers:**
- Answers must be JSON objects of at most 1 MB.
- A module that fails five calls in a row is paused for a minute (calls fail fast) and marked unhealthy.

**Endpoints a module may implement:**

| Endpoint | When | Answer |
|----------|------|--------|
| `POST /sonara/v1/activate` | When the module is enabled or reloaded, when grants change, after an update | `{}`. The body has `module_id`, `api_url` (from `SONARA_PUBLIC_URL`, if set), `api_key`, `secret`, `granted`, `scopes`, `config` (secret settings included) and `events`. |
| `POST /sonara/v1/configure` | After an administrator saves settings | `{}`. The body is `{ config }`. |
| `POST /sonara/v1/deactivate` | When it is disabled | `{}` |
| `POST /sonara/v1/uninstall` | When it is removed | `{}`. The body is `{ remove_data }`. |
| `GET /sonara/v1/health` | Every five minutes, and on request | `{ status: "ok" \| "degraded" \| "error", message?, version? }` |
| `POST /sonara/v1/hooks` | For each subscribed event | Any 2xx. 5xx, 429 and timeouts are retried. |
| `GET /sonara/v1/ui/<source>` | When someone opens a page, card or panel | A [UI page](#user-interface) |
| `POST /sonara/v1/actions/<action>` | Context actions and import providers | `{ message, blocks? }` |
| `POST /sonara/v1/provider/<operation>` | Music-service calls | See [Providers](#providers) |
| `POST /sonara/v1/recognition/identify` | Recognition | See [Recognition](#recognition) |

**Connection details:**
- If the module couldn't be reached when it was enabled, an administrator can copy the connection details from the module page into its environment (`GET /api/v1/modules/{id}/connection`). Viewing them is recorded in the audit log.
- Or start the module and press **Reload**.

## Hooks

The hook body:

```json
{ "id": "3f2a…", "type": "track.discovered", "version": 1, "ts": "2026-11-30T12:00:00+00:00",
  "user_id": null, "payload": { "track_id": "…", "file": "Band/Album/01 Song.flac" } }
```

**Delivery:**
- Hooks are asynchronous: the action that caused them never waits for a module.
- Deliveries are kept with their outcome, so administrators see them on the module page.
- Failed deliveries are retried after 30 s, 2 min, 10 min and 1 h, up to the manifest's `retries`.

| Event | Scope | Needs | Payload |
|-------|-------|-------|---------|
| `track.discovered` | library | `library:read` | `track_id`, `file` |
| `track.imported` | library | `library:read` | `track_id`, `source` (`inbox`, `download`), `job_id?` |
| `track.identification_requested` | library | `library:read` | `track_id`, `reason` |
| `track.metadata_updated` | library | `library:read` | `track_id`, `fields?`, `source` |
| `track.analysis_completed` | library | `library:read` | `track_id`, `bpm`, `key` |
| `track.duplicate_detected` | library | `library:read` | `group_id`, `kind`, `tier`, `confidence`, `track_ids` |
| `library.scan_requested` / `library.scan_completed` | library | `library:read` | `scan_id`, `root_id`/`kind`, or `added`/`missing` |
| `download.requested` / `download.completed` | library | `downloads:read` | `job_id`, `provider`, `state`, `media`, `title`, `artist`, or `track_id` |
| `playlist.created` / `playlist.updated` / `playlist.sync_completed` | person | `playlists:read` | `playlist_id` with `name`/`version`/`entry_count`, or `subscription_id` with counts |
| `playback.started` / `playback.completed` | person | `playback:read` | `track_id`, `event_id`, `started_at`, or `played_ms`/`counted`/`skipped` |
| `discovery.requested` | person | `library:read` | `mixes` |
| `rewind.generated` | person | `statistics:read` | `period` |
| `user.created` | system | `users:read` | `user_id`, `username` |
| `system.started` | system | `events:subscribe` | `version` |

Person-scoped events carry `user_id`.

## User interface

Modules describe interface extensions as data, never code.

**Extension types:**

| `frontend` key | What it is |
|----------------|------------|
| `sidebar` | Destinations people can add to Your Library (`module:<id>:<item>`) |
| `settings_panels` | Panels for the module's settings, rendered from `config_schema` |
| `dashboard_cards` | Cards for Home and the management center |
| `context_actions` | Track, album, artist or playlist menu items |
| `page_actions` | Actions that `button` blocks on the module's own pages run (no targets; `confirm` and `destructive` like context actions) |
| `import_providers` | Entries in the import page; they send a URL or text to an action |
| `discovery_sections` | Shelves on Discover |
| `metadata_fields` | Custom fields on tracks, albums or artists. Sonara stores the values, and people with `metadata.edit` edit them. |
| `rewind_cards` | Extra Rewind cards |
| `right_panels` | Extra views of the right panel |
| `themes` | Named color sets (`background`, `surface`, `text`, `accent`… as `#rrggbb`) |

**Common fields:**
- Every item has `id`, `title`, an optional `description`, and an optional `permission` (a Sonara permission the viewer needs).
- Pages, cards, sections, panels and Rewind cards also have a `source`. Sonara fetches it from the module as `GET /sonara/v1/ui<source>`.

**Page content:**

```json
{ "title": "Scanner", "refresh_s": 300, "blocks": [
  { "type": "heading", "text": "Today" },
  { "type": "stats", "items": [{ "label": "Files", "value": "42", "hint": "since noon" }] },
  { "type": "list", "items": [{ "title": "Last scan", "subtitle": "a minute ago", "href": "/manage", "badge": "ok" }] },
  { "type": "tracks", "track_ids": ["…"] },
  { "type": "table", "columns": ["Folder", "Files"], "rows": [["/nas", "42"]] },
  { "type": "badge", "text": "Healthy", "tone": "good" },
  { "type": "link", "text": "Documentation", "href": "https://example.org" },
  { "type": "button", "text": "Rescan", "action": "rescan" },
  { "type": "divider" }
] }
```

**Limits on content:**
- There is no HTML and no script.
- Links must be `https://` addresses or Sonara paths.
- Track lists use Sonara track ids, and the app shows them with their artwork and play buttons.
- Content that doesn't follow the schema is refused and logged.

**Actions:**
- An action is sent as `POST /sonara/v1/actions/<action>` with `{ action, kind, user_id, target_type, target_ids, value }`. `kind` is `context_action`, `page_action` or `import_provider`.
- A `button` block runs a declared page action (or an import provider). Context actions always need targets, so a button can't run them.
- It answers `{ message, blocks? }`.

## Providers

A `provider` section makes the module a music service. The service appears in Settings → Integrations, in universal link import, and wherever catalog search or recommendations are used.

```json
"provider": {
  "name": "Example Music",
  "capabilities": ["track_search", "playlist_import"],
  "url_patterns": [{ "kind": "playlist", "pattern": "^https://music\\.example\\.com/p/(?P<id>[a-z0-9]+)$" }]
}
```

Patterns are anchored `https` regular expressions with a named `id` group.

Operations are `POST /sonara/v1/provider/<operation>`:

| Operation | Capability | Body | Answer |
|-----------|------------|------|--------|
| `search_tracks` | `track_search` | `{ query, limit }` | `{ tracks: [Track] }` |
| `search_albums` / `search_artists` | `album_search` / `artist_search` | `{ query, limit }` | `{ collections: [Collection] }` |
| `get_track` | `catalog_metadata` | `{ id }` | `{ track: Track }` |
| `get_album` / `get_artist` | `catalog_metadata` | `{ id }` | `{ collection: Collection }` |
| `get_playlist` | `playlist_import` | `{ id }` | `{ collection: Collection }` |
| `get_recommendations` | `recommendations` | `{ seed, limit }` | `{ tracks: [Track] }` |
| `get_preview` | `audio_previews` | `{ id }` | `{ url }` |

The data shapes:
- A Track is `{ id, title, artists, album?, duration_ms?, isrc?, explicit?, release_year?, url?, artwork_url?, preview_url? }`.
- A Collection is `{ id, name, kind?, owner?, description?, url?, artwork_url?, tracks?, total? }`.
- URLs must be `https://`.
- Malformed entries are dropped. A 404 means "not found", and other failures mean "unavailable".

## Recognition

With the `recognition_provider` capability, Sonara asks the module about tracks it can't identify itself. The request is `POST /sonara/v1/recognition/identify` with:

```json
{ "duration_s": 213.4, "fingerprint": "<base64 of little-endian uint32 Chromaprint values>", "checksum": "<sha256 hex>" }
```

It answers `{ "candidates": [{ "score": 0.93, "recording_id": "<MusicBrainz uuid>"?, "title"?, "artist"?, "album"?, "duration_s"? }] }`. A candidate needs a recording id, or a title and an artist. Modules never receive audio.

## Lifecycle (administrators)

All of these need `system.manage`:

1. `POST /api/v1/modules/validate { manifest | manifest_url }` checks the manifest: compatibility, warnings, permissions and capabilities.
2. `POST /api/v1/modules { manifest | manifest_url }` registers the module, which stays off.
3. `POST /api/v1/modules/{id}/permissions { grant, deny }` reviews every requested permission.
4. `POST /api/v1/modules/{id}/enable` creates the service account, pushes `activate` and checks health.
5. Other actions:
   - `PUT …/config` saves the settings;
   - `POST …/reload` pushes the connection details again, checks health and looks for a newer manifest at its address;
   - `POST …/health` checks health now;
   - `GET …/logs` and `GET …/deliveries` show the log and the hook deliveries;
   - `GET …/connection` shows the connection details.
6. `POST …/update { manifest | manifest_url }` moves to another version. New permissions wait for review; existing grants stay.
7. `POST …/disable` stops using the module at once, with no restart.
8. `DELETE …/{id}?remove_data=true` removes the module, its account, role and key, settings and log. With `remove_data`, the custom field values Sonara kept for it are removed too.

See [API.md](API.md#modules-) for every endpoint.

## Community module directory

A module directory is an optional catalog of modules that administrators can browse and install from. Sonara reads one directory, set with `SONARA_MODULE_REGISTRY_URL`. Without it there is no directory, and modules are registered by their manifest address as above.

The project's community directory is [Open-Sonara/Sonara-Registry](https://github.com/Open-Sonara/Sonara-Registry): set `SONARA_MODULE_REGISTRY_URL=https://raw.githubusercontent.com/Open-Sonara/Sonara-Registry/main/registry.json`. Its README explains how to submit a module and how reviews work. Official modules are maintained in [Open-Sonara/Sonara-Modules](https://github.com/Open-Sonara/Sonara-Modules).

**What Sonara never does with a directory:**
- installs or updates a module by itself;
- trusts an unsigned directory's claim that a module is official.

An administrator picks a release. Sonara then:
1. downloads its manifest (public `https://` addresses only);
2. compares the manifest's SHA-256 checksum with the directory, and checks the manifest's signature when the directory signs it;
3. registers the module like any other: switched off, with its permissions waiting for review.

A scheduled check every six hours (`modules.registry`) marks installed modules that have a newer compatible release. That release is shown as an available update and installs only when an administrator chooses it.

### The index

```json
{
  "registry_version": 1,
  "name": "Sonara community modules",
  "updated_at": "2026-11-28T00:00:00Z",
  "modules": [
    {
      "id": "community.example.journal",
      "name": "Listening Journal",
      "description": "A daily listening journal.",
      "author": "Zoey Hart",
      "license": "MIT",
      "official": false,
      "categories": ["ui_extension", "external_service"],
      "repository": "https://github.com/Open-Sonara/Sonara-Modules",
      "documentation": "https://github.com/Open-Sonara/Sonara-Modules/tree/main/listening-journal",
      "homepage": null,
      "security_review": { "status": "reviewed", "reviewed_at": "2026-11-20T00:00:00Z", "reviewer": "…", "notes": "…", "report_url": "https://…" },
      "releases": [
        {
          "version": "1.0.0",
          "released_at": "2026-11-28T00:00:00Z",
          "manifest_url": "https://example.org/journal/1.0.0/manifest.json",
          "manifest_sha256": "<sha256 of the manifest file's bytes>",
          "manifest_signature": "<base64 Ed25519 signature of the manifest bytes, optional>",
          "sonara_api_version": "1",
          "minimum_sonara_version": "1.0.0",
          "maximum_sonara_version": null,
          "notes": "First release.",
          "changelog_url": "https://…",
          "image": "ghcr.io/example/journal:1.0.0",
          "image_digest": "sha256:<digest>"
        }
      ]
    }
  ]
}
```

**Rules for entries:**
- `categories` are capability names (see [Capabilities](#capabilities)). Unknown categories are dropped.
- Links must be `https://`.
- `security_review.status` is `reviewed`, `unreviewed` or `flagged`.
- An entry that doesn't follow the format is skipped and reported (`skipped`), so one broken entry never hides the rest of the directory.
- The release's supported versions decide whether it's offered. The downloaded manifest must match the release's id and version, and must be compatible too.
- `image` and `image_digest` tell administrators what to run. Sonara never pulls or starts containers.

### Signing

Generate a key, then publish the index with its signature next to it (`registry.json.sig`, the base64 Ed25519 signature of the exact index bytes):

```bash
pip install "sonara-sdk[registry] @ git+https://github.com/Open-Sonara/Sonara-SDK#subdirectory=python"
sonara-registry keygen registry-key.pem                 # prints the public key
sonara-registry release manifest.json https://example.org/journal/1.0.0/manifest.json --key registry-key.pem
sonara-registry sign registry.json --key registry-key.pem
```

Servers that set `SONARA_MODULE_REGISTRY_PUBLIC_KEY` to that public key refuse the directory when the signature is missing or wrong. They also refuse a release whose manifest signature doesn't match. Only a signed directory can mark modules as official. Without a key, the directory is shown as unverified and every module counts as a community module.

### Endpoints

All need `system.manage`:
- `GET /api/v1/modules/registry` lists the directory (cached for six hours).
- `POST /api/v1/modules/registry/refresh` downloads it again and flags updates.
- `POST /api/v1/modules/registry/{id}/install { version? }` installs or updates the module. Without `version`, it uses the newest compatible release.

See [API.md](API.md#modules-) for the answers.

