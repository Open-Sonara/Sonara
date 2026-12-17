"""Sonara Blend (Phase 42), taste and compatibility (builder BT): ``GET /blends/taste`` (my own profile in words and numbers),
``POST /blends/taste/rebuild``, ``POST /blends/taste/export``, ``GET /blends/{id}/compatibility`` and
``GET /blends/{id}/analysis``. Other people's taste is only ever shown as ``compatibility`` and ``analysis`` allow
(``services/blend/taste``).
"""

from __future__ import annotations

from sonara.api.blend_common import blends_router

router = blends_router()
