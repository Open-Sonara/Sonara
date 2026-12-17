"""Sonara Blend (Phase 42), guests (builder BQ): ``/blends/{id}/guests...`` for the people who run a Blend, and ``/public/blends/...``
(:data:`public_router`) for guests, who have no account: those routes check ``blend_common.check_enabled``, the guest's
own token and ``limit_guest`` themselves.
"""

from __future__ import annotations

from fastapi import APIRouter

from sonara.api.blend_common import blends_router

router = blends_router()
public_router = APIRouter(prefix="/public/blends", tags=["blends", "public"])
