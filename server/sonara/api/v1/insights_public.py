"""Sonara Insights without an account (Phase 43, builder IF): public profiles, shared reports and cards behind a link
(``/public/insights``). Call ``check_enabled(db, owner)`` and ``limit_public(limiter, ip)`` in every route."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/public/insights", tags=["insights"])
