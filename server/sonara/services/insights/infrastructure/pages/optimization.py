"""Optimization (58.28): Quality's storage report. What it finds, what it would save and the actions with their previews all come
from ``services/quality/optimize.py``; here it is only kept for a while, because it goes over every stored variant."""

from __future__ import annotations

from typing import Any

from sonara.services.insights.infrastructure.sections import Page
from sonara.services.insights.query.context import Context
from sonara.services.quality import optimize

__all__ = ["page"]


def page(ctx: Context) -> dict[str, Any]:
    found = Page(ctx, "optimization")
    found.add("report", lambda: optimize.report(ctx.db, ctx.user), fresh_s=optimize.ESTIMATE_TTL_S)
    return found.out()
