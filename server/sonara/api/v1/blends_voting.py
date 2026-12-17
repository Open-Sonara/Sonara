"""Sonara Blend (Phase 42), voting and curating (builder BV): ``/blends/{id}/feedback``, ``/votes``, ``/exclusions...``,
``/suggestions...``, ``/curated...``, ``/pins/{key}``, ``/notes/{key}`` and ``POST /blends/{id}/playlists``.
"""

from __future__ import annotations

from sonara.api.blend_common import blends_router

router = blends_router()
