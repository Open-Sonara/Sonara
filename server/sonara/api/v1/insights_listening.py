"""Sonara Insights (Phase 43, builder IA): the overview, tracks, artists, albums and genres, when somebody listens, their sessions
and history, and one track, artist or album in detail. Who may call and what answers look like: ``api/insights_common.py``."""

from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, Query

from sonara.api.insights_common import Asking, insights_router
from sonara.core.errors import ValidationFailed
from sonara.schemas.insights_listening import OverviewOut
from sonara.services.insights.listening import overview
from sonara.services.insights.listening.asking import Asked, period_of

router = insights_router()

PeriodQuery = Annotated[str | None, Query(
    max_length=100, description="A preset (last_30) or a Time Machine period (year:2015); default: the one your pages open with")]  # fmt: skip
FromQuery = Annotated[date | None, Query(alias="from", description="First day, with `to`")]
ToQuery = Annotated[date | None, Query(alias="to", description="Last day, included")]
CompareQuery = Annotated[Literal["previous", "year_before", "none"] | None, Query(
    description="What to compare with; default: the period before, where the page compares at all")]  # fmt: skip
FilterQuery = Annotated[str | None, Query(
    alias="filter", max_length=4000, description="A filter tree of the data `listening`, as JSON")]  # fmt: skip


def _tree(text: str | None) -> dict[str, Any] | None:
    if text is None:
        return None
    try:
        found = json.loads(text)
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        raise ValidationFailed(
            {"filter": ['needs a filter as JSON: {"field", "op", "value"}, or "all", "any" and "not"']}
        )
    return found


def _asked(ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None,
           compare: CompareQuery = None, tree: FilterQuery = None) -> Asked:  # fmt: skip
    """The period, comparison and filter of a page that compares unless it is told not to."""
    earlier = None if compare == "none" else compare or "previous"
    return Asked(period_of(ctx, period, first, last), earlier, _tree(tree), optional=compare is None)


AskedQuery = Annotated[Asked, Depends(_asked)]


@router.get("/overview", response_model=OverviewOut)
def insights_overview(ctx: Asking, asked: AskedQuery) -> Any:
    """Your listening in numbers, each with the earlier period, what it rests on and the question behind it."""
    return overview.overview(ctx, asked)
