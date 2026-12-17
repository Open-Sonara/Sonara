"""Sonara Blend (Phase 42), people (builder BS): ``GET /blends/people``, ``/blends/invitations...``, and in a Blend ``/invitations``,
``/consent``, ``/join``, ``/leave``, ``/privacy``, ``/members`` and ``/transfer``. Joining always sends complete choices
(``schemas.blend.ChoicesIn``).
"""

from __future__ import annotations

from sonara.api.blend_common import blends_router

router = blends_router()
