"""Sonara Blend (Phase 42), making playlists (builder BG): ``POST /blends/{id}/generate`` (``preview: true`` stores nothing as the
playlist), ``POST /blends/{id}/refresh``, ``GET /blends/{id}/tracks``, ``GET /blends/{id}/discoveries``,
``POST /blends/{id}/discoveries/{d}/(reject|save)``, ``/blends/{id}/snapshots...`` and ``PUT /blends/{id}/keep``.
``tracks`` and ``snapshots`` are open to API keys: without names (``WithNames``).
"""

from __future__ import annotations

from sonara.api.blend_common import blends_router

router = blends_router()
