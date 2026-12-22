"""A machine-readable description of the module protocol, for the SDKs (Open-Sonara/Sonara-SDK).

``docs/module-protocol-v1.json`` is generated from this and checked by the tests, so it always matches what the
server accepts. The SDK repository keeps a copy and tests its own constants against it.

    uv run python -m sonara.services.modules.protocol > ../docs/module-protocol-v1.json
"""

from __future__ import annotations

import json
from typing import Any, get_args

from sonara.providers.catalog import module as catalog_module
from sonara.services import events
from sonara.services.flow.nodes import modules as module_nodes
from sonara.services.library.tags import SUPPORTED_EXTENSIONS
from sonara.services.modules import analysis, automation, client, uploads
from sonara.services.modules import extensions as ext
from sonara.services.modules import manifest as mf

VECTOR = {"secret": "k", "timestamp": "1", "method": "post", "path": "/p", "body": "b"}


def _literal(model: type[Any], field: str) -> list[str]:
    return [str(v) for v in get_args(model.model_fields[field].annotation)]


def _storage_calls() -> dict[str, Any]:
    path = client.STORAGE_PATH

    def json_call(operation: str, request: list[str], **extra: Any) -> dict[str, Any]:
        return {"method": "POST", "path": path.format(key="{key}", operation=operation), "request_fields": request,
                **extra}  # fmt: skip

    return {
        "test": json_call("test", ["config", "prefix"], response_fields=["ok", "detail", "capabilities"]),
        "list": json_call("list", ["config", "prefix", "cursor", "limit"], response_fields=["objects", "cursor"],
                          max_limit=client.STORAGE_MAX_LIST),
        "head": json_call("head", ["config", "key"], response="object"),
        "copy": json_call("copy", ["config", "source_key", "dest_key"], response="object"),
        "delete": json_call("delete", ["config", "key"], response_fields=[]),
        "usage": json_call("usage", ["config"], response_fields=["used_bytes", "object_count"]),
        "read": json_call("read", ["config", "key", "start", "end"], end="inclusive; null reads to the end",
                          statuses=[200, 206, 416], headers=["Content-Length", "Content-Range", "Accept-Ranges", "ETag"]),
        "write": {
            "method": "PUT",
            "path": path.format(key="{key}", operation="objects"),
            "header": client.STORAGE_REQUEST_HEADER,
            "header_fields": ["config", "key", "size", "sha256"],
            "header_encoding": "base64url(JSON)",
            "sha256": "lower-case hex",
            "signature": "sha256=<hex HMAC-SHA256(secret, '<timestamp>.PUT.<path>.<X-Sonara-Storage-Request value>')>",
            "verified": ["size", "sha256"],
            "response": "object",
        },
    }  # fmt: skip


def describe() -> dict[str, Any]:
    blocks = ext.BLOCK_TYPES
    return {
        "protocol_version": mf.API_VERSION,
        "request_prefix": "/sonara/v1",
        "permissions": {
            p: {"description": d, "sonara_permissions": list(perms), "scopes": list(scopes)}
            for p, (d, perms, scopes) in mf.PERMISSIONS.items()
        },
        "events": {e: {"scope": scope, "needs": needs} for e, (scope, needs) in mf.HOOK_EVENTS.items()},
        "capabilities": {
            c: {"interface": i, "supported": c not in mf.UNSUPPORTED_CAPABILITIES}
            for c, i in mf.CAPABILITIES.items()
        },
        "provider_capabilities": list(mf.PROVIDER_CAPABILITIES),
        "provider_operations": [
            "search_tracks",
            "search_albums",
            "search_artists",
            "get_track",
            "get_album",
            "get_artist",
            "get_playlist",
            "get_recommendations",
            "get_preview",
            "get_tracklist",
            "get_music_videos",
            "get_artist_discography",
            "get_release_group",
            "get_release",
            "get_upcoming_releases",
            "watch_check",
        ],
        "music_videos": {
            "operation": "get_music_videos",
            "capability": "music_videos",
            "request_fields": ["track", "limit"],
            "track_fields": ["title", "artists", "album", "duration_ms", "isrc", "musicbrainz_recording_id"],
            "video_fields": ["url", "title", "channel", "duration_ms", "official", "kind", "confidence"],
            "hosts": ["youtube", "vimeo", "dailymotion"],
            "kinds": list(catalog_module.VIDEO_KINDS),
            "max_videos": catalog_module.MAX_VIDEOS,
        },
        "sonara_permissions": list(mf.SONARA_PERMISSIONS),
        "frontend_keys": list(mf.Frontend.model_fields),
        "runtimes": _literal(mf.Manifest, "runtime"),
        # items in these groups show content: blocks (source) or an embed component; source-only groups take blocks
        "content_groups": list(mf.CONTENT_GROUPS),
        "source_only_groups": list(mf.SOURCE_ONLY_GROUPS),
        "refresh_s": {"minimum": mf.REFRESH_S[0], "maximum": mf.REFRESH_S[1], "default": mf.REFRESH_S[2]},
        "static": {
            "forbidden": list(mf.STATIC_FORBIDDEN),
            "no_source_items": True,
            "permissions": list(mf.STATIC_PERMISSIONS),
            "assets_base_url_required": True,
        },
        "slots": {slot: {"context": context, "needs": needs} for slot, (context, needs) in mf.SLOTS.items()},
        "markers": {
            "needs": "playback:read",
            "kinds": _literal(ext.Marker, "kind"),
            "max_markers": 100,
            "max_ranges": 50,
        },
        "components": {
            "needs": "ui:custom_code",
            "targets": list(mf.COMPONENT_TARGETS),
            "capabilities": list(mf.COMPONENT_CAPABILITIES),
            "listening_capabilities": sorted(mf.LISTENING_CAPABILITIES),
            # capabilities that only components of these targets may ask for
            "capability_targets": {c: sorted(t) for c, t in sorted(mf.CAPABILITY_TARGETS.items())},
            "analysis": _component_analysis(),
            "bridge_protocol": 1,
            "asset_types": sorted(mf.ASSET_TYPES),
            "asset_content_types": dict(sorted(mf.ASSET_TYPES.items())),
            "asset_path_pattern": mf.ASSET_PATH,
            "height": {
                "minimum": mf.COMPONENT_HEIGHT[0],
                "maximum": mf.COMPONENT_HEIGHT[1],
                "default": mf.COMPONENT_HEIGHT[2],
            },
            "max_files": mf.MAX_ASSET_FILES,
            "max_file_bytes": mf.MAX_ASSET_BYTES,
            "max_total_bytes": mf.MAX_ASSETS_TOTAL,
        },
        "config_field_types": _literal(mf.ConfigField, "type"),
        "config_schema": {
            "key_pattern": mf.CONFIG_KEY,
            "max_fields": mf.MAX_CONFIG_FIELDS,
            "fields": list(mf.ConfigField.model_fields),
            "required_fields": ["type", "title"],
            "title_max": 80,
            "description_max": 300,
            "enum_max": 50,
            "max_length": {"minimum": 1, "maximum": 10_000},
            "pattern_max": 200,
        },
        # settings panels: blocks from the module for each person (source), or without one the module's settings
        # form (config_schema) for administrators
        "settings_panels": {"source": "optional", "component": False, "without_source": "config_schema"},
        "module_only_scopes": list(mf.MODULE_ONLY_SCOPES),
        "activation": {
            "path": "/activate",
            "signed": True,
            "pre_shared_secret": "SONARA_MODULE_SECRET",
            "insecure_flag": "SONARA_INSECURE_ACTIVATION",
            "set_secret": "PUT /api/v1/modules/{id}/secret",
        },
        "inbox_upload": {
            "path": "/api/v1/inbox/uploads",
            "needs": "inbox:upload",
            "fields": ["file", "batch", "complete"],
            "max_bytes": uploads.MAX_BYTES,
            "extensions": sorted(SUPPORTED_EXTENSIONS),
        },
        "analysis": {
            "path": "/api/v1/tracks/{track_id}/analysis/module",
            "needs": "analysis:write",
            "fields": list(analysis.AnalysisValues.model_fields),
        },
        "realtime": {
            "websocket": "/api/v1/ws",
            "sse": "/api/v1/events",
            "channels": dict(events.CHANNEL_SCOPES),
            "module_channels": dict(events.MODULE_CHANNELS),
        },
        "action_kinds": ["context_action", "page_action", "import_provider"],
        "recognition": {
            "path": "/recognition/identify",
            "request_fields": ["source", "duration_s", "fingerprint", "checksum", "audio"],
            "sources": ["library", "microphone"],
            "audio": {
                "needs": "recognition:audio",
                "format": "mp3",
                "fields": ["format", "data", "duration_s"],
                "max_seconds": 20,
            },
            "candidate_fields": [
                "score",
                "recording_id",
                "title",
                "artist",
                "album",
                "duration_s",
                "isrc",
                "link",
            ],
        },
        # authorized tracklists for the compilation importer: POST /sonara/v1/provider/get_tracklist
        "tracklists": {
            "capability": "tracklists",
            "operation": "get_tracklist",
            "request_fields": ["url", "title", "duration_ms", "artist"],
            "chapter_fields": ["start_ms", "end_ms", "start", "end", "title", "artist"],
            "max_chapters": 1000,
        },
        # Sonara Collections (Phase 35): catalog work. Catalog answers never mean Sonara may download something.
        "catalog": {
            "operations": {
                "get_artist_discography": {
                    "capability": "artist_discography",
                    "request_fields": ["id", "release_types", "limit", "offset"],
                    "response": "collections",
                },
                "get_release_group": {
                    "capability": "release_groups",
                    "request_fields": ["id"],
                    "response": "collection",
                },
                "get_release": {
                    "capability": "release_tracklists",
                    "request_fields": ["id"],
                    "response": "collection",
                },
                "get_upcoming_releases": {
                    "capability": "upcoming_releases",
                    "request_fields": ["id", "limit"],
                    "response": "collections",
                },
            },
            "collection_fields": [
                "id",
                "kind",
                "name",
                "owner",
                "description",
                "url",
                "artwork_url",
                "tracks",
                "total",
                "release_date",
                "release_type",
                "secondary_types",
                "status",
                "country",
                "barcode",
                "release_group_id",
                "disc_count",
                "edition_label",
                "editions",
            ],
            "track_fields": [
                "id",
                "title",
                "artists",
                "album",
                "duration_ms",
                "isrc",
                "explicit",
                "release_year",
                "url",
                "artwork_url",
                "preview_url",
                "disc_number",
                "position",
                "musicbrainz_recording_id",
            ],
            "kinds": ["release_group", "album"],
            "release_types": list(catalog_module.RELEASE_TYPES),
            "statuses": list(catalog_module.RELEASE_STATUSES),
            "date_pattern": "YYYY, YYYY-MM or YYYY-MM-DD",
            "max_editions": catalog_module.MAX_EDITIONS,
            "max_collections": catalog_module.MAX_DISCOGRAPHY,
        },
        # Sonara Flow (Phase 29): workflow triggers modules fire and actions workflows call (manifest "automation")
        "automation": {
            "permissions": {"triggers": "automation:triggers", "actions": "automation:actions"},
            "node_types": {
                "action": "module.<module_id>.<action_id>",
                "trigger": "trigger.module.<module_id>.<trigger_id>",
            },
            "id_pattern": mf.AUTOMATION_ID,
            "trigger_keys": list(mf.AutomationTrigger.model_fields),
            "action_keys": list(mf.AutomationAction.model_fields),
            "field_keys": list(mf.AutomationField.model_fields),
            "field_types": list(mf.AUTOMATION_FIELD_TYPES),
            "field_key_pattern": mf.CONFIG_KEY,
            "reserved_field_keys": list(mf.AUTOMATION_RESERVED_KEYS),
            "value_types": list(mf.AUTOMATION_VALUE_TYPES),
            "produced_path_pattern": mf.AUTOMATION_PATH,
            "scopes": ["personal", "shared", "system"],
            "max_triggers": mf.MAX_AUTOMATION_TRIGGERS,
            "max_actions": mf.MAX_AUTOMATION_ACTIONS,
            "max_fields": mf.MAX_AUTOMATION_FIELDS,
            "timeout_ms": {
                "minimum": mf.AUTOMATION_TIMEOUT_MS[0],
                "maximum": mf.AUTOMATION_TIMEOUT_MS[1],
                "default": mf.AUTOMATION_TIMEOUT_MS[2],
            },
            "actions": {
                "path": module_nodes.ACTIONS_PATH,
                "signed": True,
                "request_fields": ["action", "config", "context"],
                "context_fields": [
                    "execution_id",
                    "workflow_id",
                    "node_id",
                    "step_id",
                    "attempt",
                    "test",
                    "dry_run",
                    "scope",
                    "user_id",
                ],
                "response_fields": ["outputs", "would", "error"],
                "error_fields": ["code", "message", "retry"],
                "max_response_bytes": module_nodes.MAX_RESPONSE,
                # retried by the node's retry policy; anything else fails the step at once
                "retried": ["timeout", "unreachable", "http_429", "http_5xx", "error_retry_true"],
                # dry_run false: Sonara skips the action in test runs; true: it's called with context.dry_run
                "dry_run": "declared",
            },
            "events": {
                "path": automation.EVENTS_PATH,
                "scope": "automation:events",
                "fields": ["trigger", "payload", "user_id", "execution_id"],
                "response_fields": ["accepted", "event_id", "listening", "trigger"],
                "event_type": "module.<module_id>.<trigger_id>",
                "max_payload_bytes": automation.MAX_PAYLOAD,
                "reserved_payload_keys": list(automation.RESERVED_KEYS),
                "rate": {"events": automation.FIRE_RATE[0], "window_s": automation.FIRE_RATE[1]},
                # events naming a person reach only their workflows, and only when they share activity with modules
                "user_events_need": "share_activity",
            },
        },
        # Sonara Storage (Phase 31): storage adapters (the manifest's storage section). Keys sent to the module are
        # full object keys (the location's prefix included); streaming always goes through Sonara.
        "storage": {
            "needs": mf.STORAGE_PERMISSION,
            "capability": mf.STORAGE_CAPABILITY,
            "flavor": "<module_id>:<key>",
            "flavor_max_length": mf.STORAGE_FLAVOR_MAX,
            "key_pattern": mf.STORAGE_KEY,
            "max_providers": mf.MAX_STORAGE_PROVIDERS,
            "provider_keys": list(mf.STORAGE_PROVIDER_KEYS),
            "name_max": mf.STORAGE_NAME_MAX,
            "description_max": mf.STORAGE_DESCRIPTION_MAX,
            "capabilities": list(mf.STORAGE_CAPABILITIES),
            "required_capabilities": list(mf.STORAGE_REQUIRED_CAPABILITIES),
            "max_object_mb": {"minimum": 0, "maximum": mf.MAX_OBJECT_MB, "unlimited": 0},
            "config": "config_schema fields (secret: true marks credentials), sent as config with every call",
            "object_keys": "full keys under the adapter's root (the location's prefix included): relative POSIX "
            "paths without ., .. or empty segments, at most 1024 bytes",
            "max_key_bytes": 1024,
            "calls": _storage_calls(),
            "object_fields": ["key", "size", "etag", "last_modified", "version"],
            "optional_object_fields": ["storage_class", "archived", "content_type"],
            "error_fields": ["error", "message"],
            "errors": dict(client.STORAGE_ERRORS),
            "max_json_response_bytes": client.MAX_BYTES,
            "presigned_urls": False,
            "streaming": "proxied",
        },
        # Recording versions (Phase 33): version types a module adds (manifest "version_types") and its suggestions of
        # version types for tracks; both need versions:write. A slug Sonara already has isn't taken over.
        "version_types": {
            "needs": mf.VERSIONS_PERMISSION,
            "keys": list(mf.VERSION_TYPE_KEYS),
            "slug_pattern": mf.VERSION_TYPE_SLUG,
            "categories": list(mf.VERSION_TYPE_CATEGORIES),
            "max_types": mf.MAX_VERSION_TYPES,
            "max_keywords": mf.MAX_VERSION_KEYWORDS,
            "keywords": "plain words or phrases (letters, digits, spaces and ' & + . -, up to 60 characters), matched "
            "as whole words in a title's decorations; never patterns",
            "inactive_when": ["disabled", "permission_revoked", "not_declared", "removed"],
            "assign": {
                "path": "/api/v1/tracks/{track_id}/version-types/module",
                "methods": ["PUT", "DELETE"],
                "scope": "versions:write",
                "fields": ["types"],
                "type_fields": ["slug", "confidence", "evidence"],
                "max_types": 10,
                "origin": "module",
                "confirmed_from": "the type_auto_confirm setting (0.8 by default); below it a suggestion",
            },
        },
        # Sonara Watch (Phase 37): monitoring target types a module adds (manifest "watch_targets"; permission
        # watch:targets, provider capability watch_targets). Sonara calls watch_check for due targets inside Watch's
        # request budget (one request of the module's provider each) and stores the items as plain text.
        "watch_targets": {
            "needs": mf.WATCH_TARGETS_PERMISSION,
            "capability": mf.WATCH_TARGETS_CAPABILITY,
            "operation": "watch_check",
            "keys": list(mf.WATCH_TARGET_KEYS),
            "key_pattern": mf.WATCH_TARGET_KEY,
            "field_types": _literal(mf.ConfigField, "type"),
            "max_types": mf.MAX_WATCH_TARGETS,
            "max_fields": mf.MAX_WATCH_TARGET_FIELDS,
            "interval_minutes": {
                "minimum": mf.WATCH_INTERVAL_MINUTES[0],
                "maximum": mf.WATCH_INTERVAL_MINUTES[1],
                "default": mf.WATCH_INTERVAL_MINUTES[2],
            },
            "request_fields": ["type", "filters", "since", "cursor"],
            "response_fields": ["items", "cursor"],
            "item_fields": list(mf.WATCH_ITEM_FIELDS),
            "item_kinds": list(mf.WATCH_ITEM_KINDS),
            "max_items": mf.MAX_WATCH_ITEMS,
            "target_kind": "module",
            "module_type": "<module id>:<key>",
            "text": "titles and names are kept as plain text (markup removed, lengths capped, addresses dropped); url, "
            "when given, must be https, and Sonara neither keeps nor shows it (never fetched or followed); nothing in "
            "an item is executed",
            "privacy": "requests carry the target's settings only, never who watches it",
        },
        # Sonara Migration (Phase 38): sources a module reads (manifest "migration_adapters"; permission
        # migration:adapter, capability migration_integration). Sonara calls POST /sonara/v1/migration/<key>/<operation>
        # with the source's settings and secret fields; records are turned into Sonara's normalized records (text
        # cleaned, unknown fields dropped); a record that doesn't fit is an item failure, never a job failure.
        "migration_adapters": _migration_adapters(),
        # Sonara Blend (Phase 42): what a module adds to Blends (manifest "blend_extensions"; permission blend:extend).
        # Sonara calls POST /sonara/v1/blend/<key>/<operation> from background jobs, with references instead of people
        # and recordings; an answer that doesn't fit is dropped whole and Sonara's own way is used.
        "blend_extensions": _blend_extensions(),
        # Sonara Insights (Phase 43): what a module adds to Insights (manifest "insights_extensions"; permission
        # insights:extend). Sonara calls POST /sonara/v1/insights/<key>/<operation> from background jobs and keeps the
        # answers; one that doesn't fit is dropped whole, and what was known before stays.
        "insights_extensions": _insights_extensions(),
        # Sonara Visualizer (Phase 44): presets a module brings along and files it reads (manifest
        # "visualizer_extensions"; permission visualizer:extend). A preset is data that Sonara checks; it holds no code
        # but shader text for the graphics driver.
        "visualizer_extensions": _visualizer_extensions(),
        "block_types": [_literal(b, "type")[0] for b in blocks],
        "badge_tones": _literal(ext.Badge, "tone"),
        "theme_colors": sorted(mf.THEME_COLORS),
        "signature": {
            "header": "X-Sonara-Signature",
            "format": "sha256=<hex HMAC-SHA256(secret, '<timestamp>.<METHOD>.<path>.<body>')>",
            # slot and marker requests carry their context as query parameters, and the signature covers them
            "path": "the request path including its query string, as sent (e.g. /sonara/v1/ui/slots/x?album_id=…)",
            "max_skew_s": 300,
            "vector": {
                **VECTOR,
                "signature": client.signature(
                    VECTOR["secret"],
                    VECTOR["timestamp"],
                    VECTOR["method"],
                    VECTOR["path"],
                    VECTOR["body"].encode(),
                ),
            },
        },
    }


def _migration_adapters() -> dict[str, Any]:
    import dataclasses

    from sonara.services.migrate import categories, records
    from sonara.services.migrate.adapters import module as migrate_module

    return {
        "needs": mf.MIGRATION_PERMISSION,
        "capability": mf.MIGRATION_CAPABILITY,
        "keys": list(mf.MIGRATION_ADAPTER_KEYS),
        "key_pattern": mf.MIGRATION_ADAPTER_KEY,
        "adapter_id": "module:<module id>:<key>",
        "adapter_id_max": mf.MIGRATION_ADAPTER_MAX,
        "scopes": _literal(mf.MigrationAdapterSpec, "scope"),
        "field_types": _literal(mf.ConfigField, "type"),
        "max_adapters": mf.MAX_MIGRATION_ADAPTERS,
        "max_limitations": mf.MAX_MIGRATION_LIMITATIONS,
        "categories": list(categories.CATEGORIES),
        "category_keys": list(mf.MIGRATION_CATEGORY_KEYS),
        "declared_levels": _literal(mf.MigrationCategorySpec, "support"),
        "reported_levels": list(categories.SUPPORT_LEVELS),
        "areas": list(categories.AREAS),
        "path": "/sonara/v1" + migrate_module.PATH,
        "operations": {
            "test": {"request": ["config"],
                     "response": ["ok", "detail", "version", "installation_id", "account_ref"]},
            "capabilities": {"request": ["config"], "response": ["version", "categories", "areas", "notes"],
                             "category_fields": ["level", "reason", "incremental"],
                             "narrowed": "a category can't be reported above what the manifest declares"},
            "users": {"request": ["config"], "response": ["users"],
                      "user_fields": ["id", "name", "display_name", "is_admin"]},
            "records": {"request": ["config", "category", "cursor", "source_user_id", "limit"],
                        "response": ["records", "cursor", "total"], "limit": migrate_module.PAGE_LIMIT,
                        "end": "cursor null ends the category"},
        },
        "operation_names": list(mf.MIGRATION_OPERATIONS),
        "timeout_s": migrate_module.TIMEOUT_S,
        "max_json_response_bytes": client.MAX_BYTES,
        "record_types": {
            name: [f.name for f in dataclasses.fields(cls)] for name, cls in sorted(records.RECORD_TYPES.items())
        },
        "category_records": {key: info.record for key, info in categories.INFO.items() if info.record},
        "bundle_only_categories": list(categories.BUNDLE_ONLY),
        "bundle_only": "only Sonara bundles carry these categories: a module adapter declares them unsupported",
        "secrets": "config_schema fields with secret: true are kept encrypted with the source's credential and sent "
        "only in these calls; never logged, returned or exported",
        "privacy": "listening history and personal data are read only for the person who owns the source (or the "
        "people an administrator mapped); nothing is written back to the source",
    }  # fmt: skip


def _blend_extensions() -> dict[str, Any]:
    from sonara.services.blend import extensions as bx
    from sonara.services.blend import registry

    low, high, usual = mf.BLEND_TIMEOUT_MS
    smallest, largest = bx.IMAGE_SIZES
    kinds: dict[str, dict[str, Any]] = {
        "compatibility": {
            "request": ["participants"], "response": ["overall", "categories", "pairs"],
            "pair_fields": ["members", "overall", "categories"], "categories": list(registry.COMPATIBILITY_CATEGORIES),
            "scores": "0 to 100; null: not enough to say",
        },
        "strategy": {
            "request": ["participants", "recordings", "length"], "response": ["scores"],
            "scores": "recording ref: 0 to 1; a recording left out counts as 0",
        },
        "rule": {"request": ["recordings", "length"], "response": ["exclude"]},
        "voting": {
            "request": ["recordings", "voters"], "response": ["keep"], "recording_fields": ["ref", "counts"],
            "votes": list(bx.VOTES),
            "keep": "recording ref: true or false; recordings left out follow the Blend's own rule",
            "counted": "only votes of participants who allow extensions; the others' go through the Blend's own rule, and "
            "a track stays when both agree",
        },
        "statistics": {
            "request": ["participants"], "response": ["cards"], "card_fields": ["label", "value", "detail", "member"],
            "max_cards": bx.MAX_CARDS,
        },
        "challenge": {
            "request": ["participants", "recordings", "count"], "response": ["questions"],
            "question_fields": ["prompt", "options", "correct", "explanation"],
            "option": "one of text, member (a ref) and recording (a ref)", "max_options": bx.MAX_OPTIONS,
            "max_questions": bx.MAX_QUESTIONS,
        },
        "artwork": {
            "request": ["participants", "size", "colors"], "response": ["png"],
            "png": "base64 of a square PNG; Sonara draws it again and keeps the pixels only",
            "size": {"minimum": smallest, "maximum": largest}, "max_json_response_bytes": bx.MAX_IMAGE_ANSWER_BYTES,
        },
        "taste_profile": {
            "request": [], "response": ["artists", "genres", "decades", "languages", "moods"],
            "request_fields": ["version", "kind"],
            "item_fields": ["id", "musicbrainz_id", "name", "weight"], "personal": True,
            "header": "X-Sonara-User: the person's id, only of people who turned the module on for themselves",
            "fields": "none in the manifest: a person's settings belong in the module's own settings panel",
        },
    }  # fmt: skip
    return {
        "needs": mf.BLEND_PERMISSION,
        "version": bx.VERSION,
        "keys": list(mf.BLEND_EXTENSION_KEYS),
        "key_pattern": mf.BLEND_EXTENSION_KEY,
        "field_types": _literal(mf.ConfigField, "type"),
        "max_extensions": mf.MAX_BLEND_EXTENSIONS,
        "max_fields": mf.MAX_BLEND_EXTENSION_FIELDS,
        "timeout_ms": {"minimum": low, "maximum": high, "default": usual},
        "path": "/sonara/v1" + bx.PATH,
        "request_fields": ["version", "kind", "blend", "config"],
        "blend_fields": ["type", "mode"],
        "one_per_blend": list(bx.SINGLE),
        "kinds": {kind: {"operation": operation, **kinds[kind]} for kind, operation in mf.BLEND_KINDS.items()},
        "recordings": {
            "fields": ["ref", "artist", "genres", "decade", "language", "version_type", "in_library", "sound", "weights"],
            "max": bx.MAX_CANDIDATES,
        },
        "participants": {
            "fields": ["ref", "confidence", *bx.PARTS["compatibility"]],
            "parts": {kind: list(parts) for kind, parts in bx.PARTS.items()},
            "top": bx.TOP,
            "switches": {kind: ["modules", *sorted(bx.NEEDS.get(kind, ()))] for kind in bx.PARTS},
        },
        "max_json_response_bytes": bx.MAX_ANSWER_BYTES,
        "refs": "m1 (people), r1 (recordings), a1 (artists) and b1 (albums) mean something in one request only",
        "failure": "no answer in time, an error or an answer that doesn't fit: nothing of it is used, Sonara uses its own "
        "way and the Blend shows that the extension didn't answer",
        "privacy": "only participants who allow extensions are sent, and only what their other choices allow; no names, "
        "accounts, roles, titles or numbers of plays, and not which Blend it is",
    }  # fmt: skip


def _component_analysis() -> dict[str, Any]:
    """What a component with ``audio.analysis`` gets (Phase 44; the web app's ``lib/modules/analysis-feed.ts``)."""
    return {
        "needs": "audio.analysis", "message": "analysis", "max_per_second": 60, "transferred": True,
        "minimum_sonara_version": ".".join(str(part) for part in mf.VISUALIZER_SINCE),
        "sent": "while something plays and the frame can be seen, and for 0.6 seconds after a pause while the values fall to zero; "
        "while another device plays, from the song's stored analysis when there is one",
        "fields": ["seq", "track_id", "position_ms", "playing", "basis", "beat_basis", "reason", "bands", "waveform",
                   "left", "right", "levels", "beat"],
        "basis": ["measured", "estimated", "stored", "none"],
        "no_analysis": "basis none, with the reason as a sentence: once, and again when that changes; every other field is null",
        "arrays": {"bands": {"type": "Float32Array", "length": 32, "range": [0, 1], "scale": "log, 30 Hz to 16 kHz"},
                   **{k: {"type": "Float32Array", "length": 512, "range": [-1, 1]}
                      for k in ("waveform", "left", "right")}},
        "null_when_unknown": ["waveform", "left", "right", "levels.loudness", "levels.balance", "levels.width", "beat.bpm"],
        "waveform_only_when": "the person lets apps have the waveform (Visualizer settings, privacy.waveform_to_apps); "
        "otherwise waveform, left and right are null",
        "levels": ["bass", "mid", "treble", "energy", "rms", "peak", "flux", "centroid", "loudness", "balance", "width"],
        "beat": ["count", "onsets", "bpm", "confidence", "phase"],
    }  # fmt: skip


def _visualizer_extensions() -> dict[str, Any]:
    from sonara.services.visualizer import documents, registry
    from sonara.services.visualizer import extensions as vx

    low, high, usual = mf.VISUALIZER_TIMEOUT_MS
    return {
        "needs": mf.VISUALIZER_PERMISSION,
        "minimum_sonara_version": ".".join(str(part) for part in mf.VISUALIZER_SINCE),
        "keys": list(mf.VISUALIZER_EXTENSION_KEYS),
        "key_pattern": mf.VISUALIZER_EXTENSION_KEY,
        "max_extensions": mf.MAX_VISUALIZER_EXTENSIONS,
        "document": {"format": documents.FORMAT, "version": documents.VERSION,
                     "schema": "docs/visualizer-preset-schema-v1.json in the Sonara repository"},
        "kinds": {
            "presets": {
                "files": "JSON files of the manifest's assets, one preset document each, pictures inside",
                "max_files": mf.MAX_VISUALIZER_PRESETS, "static_modules": True,
                "checked": "when the module is turned on or updated; one that doesn't fit is left out and said so",
            },
            "importer": {
                "operation": mf.VISUALIZER_KINDS["importer"], "path": "/sonara/v1/visualizer/{key}/import",
                "request": ["version", "name", "text"], "response": ["document", "notes", "error"], "version": vx.VERSION,
                "notes": "what the file has that a preset can't have, a sentence each",
                "max_notes": vx.MAX_NOTES, "max_note_characters": vx.NOTE_LENGTH,
                "error": "instead of a document: why this file can't be read, a sentence for the person",
                "suffix_pattern": mf.VISUALIZER_FILE_SUFFIX, "max_suffixes": mf.MAX_VISUALIZER_SUFFIXES,
                "max_text_bytes": registry.MAX_SOURCE_TEXT, "max_json_response_bytes": registry.BODY_IMPORT,
                "timeout_ms": {"minimum": low, "maximum": high, "default": usual},
                "asked": "once per file somebody chooses; the answer is checked like any import before it's shown",
            },
        },
    }  # fmt: skip


def _insights_extensions() -> dict[str, Any]:
    from sonara.services.insights import extension_contracts as ic
    from sonara.services.insights import extensions as ix
    from sonara.services.insights import registry

    def span(values: tuple[int, int, int]) -> dict[str, int]:
        return dict(zip(("minimum", "maximum", "default"), values, strict=True))

    content = {
        "request": ["from", "to", "inputs", "withheld"], "response": ["title", "blocks"], "blocks": list(ic.BLOCKS),
        "asked": "when somebody opens it and the last answer is older than refresh_hours; shown as waiting until then",
    }  # fmt: skip
    kinds: dict[str, dict[str, Any]] = {
        "metric": {
            "request": ["from", "to", "inputs", "withheld"], "response": ["values", "currency"],
            "value_fields": ["day", "value"], "units": list(mf.INSIGHTS_UNITS), "combine": list(mf.INSIGHTS_COMBINE),
            "first_days": span(mf.INSIGHTS_FIRST_DAYS), "again_days": ix.AGAIN_DAYS,
            "unknown": "a day that is left out, or whose value is null, isn't known; it is never shown as 0",
            "currency": "ISO 4217, needed for the unit money",
            "asked": "every refresh_hours: the first time for first_days, afterwards for the last again_days",
        },
        "dimension": {
            "request": ["recordings"], "response": ["values", "labels"], "value_fields": ["id", "label"],
            "recording_fields": ["ref", "title", "artists", "album", "year", "duration_ms", "isrc",
                                 "musicbrainz_recording_id"],
            "labels": "recording ref: ids of labels; a recording left out has none",
            "label_id_pattern": ic.LABEL_ID, "max_labels": ic.MAX_LABELS,
            "max_labels_per_recording": {"usual": 1, "multiple": ic.MAX_LABELS_EACH},
            "max_recordings": ix.LABEL_BATCH,
            "asked": "new recordings within an hour, all of them again every refresh_hours; values need only be sent once "
            "a round",
        },
        "widget": {**content, "max_blocks": ic.MAX_BLOCKS["widget"], "max_charts": ic.MAX_CHARTS["widget"]},
        "report": {**content, "max_blocks": ic.MAX_BLOCKS["report"], "max_charts": ic.MAX_CHARTS["report"]},
        "billing": {
            "request": ["from", "to", "providers"], "provider_fields": ["ref", "kind", "flavor"],
            "response": ["charges"],
            "charge_fields": ["provider", "from", "to", "amount", "currency", "final"], "max_charges": ic.MAX_CHARGES,
            "days": ix.BILLING_DAYS,
            "shown": "as reported by the module, beside Sonara's own estimates and never added to them",
        },
        "export": {
            "request": ["title", "period", "columns", "rows", "totals", "currency"], "response": ["text", "base64"],
            "column_fields": ["key", "label", "kind", "unit", "basis"], "files": dict(mf.INSIGHTS_FILES),
            "one_of": "exactly one of text and base64", "max_file_bytes": ic.MAX_FILE_BYTES,
            "max_rows": ix.MAX_EXPORT_ROWS,
            "asked": "when somebody who turned the format on makes a file; answers that name other people are never sent",
        },
    }  # fmt: skip
    return {
        "needs": mf.INSIGHTS_PERMISSION,
        "minimum_sonara_version": ".".join(str(part) for part in mf.INSIGHTS_SINCE),
        "version": ix.VERSION,
        "keys": list(mf.INSIGHTS_EXTENSION_KEYS),
        "key_pattern": mf.INSIGHTS_EXTENSION_KEY,
        "field_types": _literal(mf.ConfigField, "type"),
        "max_extensions": mf.MAX_INSIGHTS_EXTENSIONS,
        "max_fields": mf.MAX_INSIGHTS_EXTENSION_FIELDS,
        "refresh_hours": span(mf.INSIGHTS_REFRESH_HOURS),
        "timeout_ms": span(mf.INSIGHTS_TIMEOUT_MS),
        "path": "/sonara/v1" + ix.PATH,
        "request_fields": ["version", "kind", "scope", "config"],
        "name": "module:<module id>:<key> in queries, dashboards and reports",
        "scopes": {"kinds": list(mf.INSIGHTS_SCOPED), "values": ["personal", "server"],
                   "server_permissions": list(mf.INSIGHTS_READERS), "server_default": mf.INSIGHTS_READERS[0]},
        "inputs": {
            scope: {name: {"needs": needs, "max": ix.TOP.get(name)} for name, needs in inputs.items()}
            for scope, inputs in mf.INSIGHTS_INPUTS.items()
        },
        "input_fields": {
            "listening_days": ["day", "plays", "listened_ms"],
            "top_artists": ["name", "musicbrainz_id", "plays", "listened_ms"],
            "top_tracks": ["title", "artists", "album", "year", "duration_ms", "isrc", "musicbrainz_recording_id", "plays",
                           "listened_ms"],
            "top_genres": ["name", "plays", "listened_ms"],
            "library_totals": ["tracks", "albums", "artists", "duration_ms"],
        },
        "withheld": "the inputs the manifest asks for and the person didn't allow",
        "dimension_needs": mf.INSIGHTS_LABELS_NEED,
        "kinds": {kind: {"operation": operation, **kinds[kind]} for kind, operation in mf.INSIGHTS_KINDS.items()},
        "chart": {
            "fields": list(ic.Chart.model_fields),
            "charts": {name: {"series": [1, ic.most_series(name)],
                              "time_only": registry.WIDGET_TYPES[name].time} for name in _literal(ic.Chart, "chart")},
            "along": _literal(ic.Chart, "along"), "units": list(mf.INSIGHTS_UNITS),
            "points": "2026-12-18 (day; week: its first day), 2026-12, 2026-Q4 or 2026, in their order; names otherwise",
            "max_points": dict(ic.MAX_POINTS), "values": "one per point and series; null: not known",
        },
        "max_json_response_bytes": {"usual": ix.MAX_ANSWER_BYTES, "export": client.MAX_BYTES},
        "header": "X-Sonara-User: the person's id, only for personal extensions and export formats of people who turned "
        "them on",
        "failure": "no answer in time, an error or an answer that doesn't fit: nothing of it is used, the last good answer "
        "stays with a note, and Sonara waits longer before each new try",
        "privacy": "personal extensions are asked only about people who turned them on, with the totals they ticked; what "
        "their account may not see isn't in them; single plays, times, names of people and accounts are never sent",
    }  # fmt: skip


def render() -> str:
    return json.dumps(describe(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":  # pragma: no cover
    import sys

    sys.stdout.write(render())
