"""A machine-readable description of the module protocol, for the SDKs (Open-Sonara/Sonara-SDK).

``docs/module-protocol-v1.json`` is generated from this and checked by the tests, so it always matches what the
server accepts. The SDK repository keeps a copy and tests its own constants against it.

    uv run python -m sonara.services.modules.protocol > ../docs/module-protocol-v1.json
"""

from __future__ import annotations

import json
from typing import Any, get_args

from sonara.services.modules import client
from sonara.services.modules import extensions as ext
from sonara.services.modules import manifest as mf

VECTOR = {"secret": "k", "timestamp": "1", "method": "post", "path": "/p", "body": "b"}


def _literal(model: type[Any], field: str) -> list[str]:
    return [str(v) for v in get_args(model.model_fields[field].annotation)]


def describe() -> dict[str, Any]:
    blocks = [ext.Heading, ext.Text, ext.Stats, ext.ListBlock, ext.Table, ext.Tracks, ext.Badge, ext.Link, ext.Button,
              ext.Divider]  # fmt: skip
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
        ],
        "sonara_permissions": list(mf.SONARA_PERMISSIONS),
        "frontend_keys": list(mf.Frontend.model_fields),
        "config_field_types": _literal(mf.ConfigField, "type"),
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
        "block_types": [_literal(b, "type")[0] for b in blocks],
        "badge_tones": _literal(ext.Badge, "tone"),
        "theme_colors": sorted(mf.THEME_COLORS),
        "signature": {
            "header": "X-Sonara-Signature",
            "format": "sha256=<hex HMAC-SHA256(secret, '<timestamp>.<METHOD>.<path>.<body>')>",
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
