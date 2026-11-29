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
from sonara.services.library.tags import SUPPORTED_EXTENSIONS
from sonara.services.modules import analysis, client, uploads
from sonara.services.modules import extensions as ext
from sonara.services.modules import manifest as mf

VECTOR = {"secret": "k", "timestamp": "1", "method": "post", "path": "/p", "body": "b"}


def _literal(model: type[Any], field: str) -> list[str]:
    return [str(v) for v in get_args(model.model_fields[field].annotation)]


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


def render() -> str:
    return json.dumps(describe(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":  # pragma: no cover
    import sys

    sys.stdout.write(render())
