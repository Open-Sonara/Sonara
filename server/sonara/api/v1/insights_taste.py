"""Sonara Insights (Phase 43, builder IB): the taste profile, diversity, discovery and how recommendations turned out. Who may call and what answers look like: ``api/insights_common.py``."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import Query

from sonara.api.deps import DB
from sonara.api.insights_common import Asking, InsightsUser, insights_router
from sonara.schemas.insights_taste import DiscoveryOut, RecommendationsOut, ShownIn, ShownOut
from sonara.services.insights.discovery import _pages, offers
from sonara.services.insights.discovery import pages as discovery_pages
from sonara.services.insights.query.schema import Compare

router = insights_router()

PeriodQuery = Annotated[
    str | None,
    Query(
        max_length=100, description="A preset (last_30) or a Time Machine period (year:2015); default: yours"
    ),
]
FromQuery = Annotated[date | None, Query(alias="from", description="First day, with `to`")]
ToQuery = Annotated[date | None, Query(alias="to", description="Last day, included")]
CompareQuery = Annotated[Compare | None, Query(description="Also give the earlier period")]


# --- discovery and recommendations ----------------------------------------------------------------------------------


@router.get("/discovery", response_model=DiscoveryOut)
def insights_discovery(
    ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None, compare: CompareQuery = None
) -> Any:  # fmt: skip
    """What you played for the first time: how much, where you found it, what came out lately and what was only new to
    you, and whether you came back to it."""
    return discovery_pages.discovery_page(ctx, _pages.asked(ctx, period, first, last), compare)


@router.get("/recommendations", response_model=RecommendationsOut)
def insights_recommendations(
    ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None, compare: CompareQuery = None
) -> Any:  # fmt: skip
    """What Sonara recommended to you and what became of it, by algorithm, place and service. A skip is a skip, never a
    dislike."""
    return discovery_pages.recommendations_page(ctx, _pages.asked(ctx, period, first, last), compare)


@router.post("/offers/shown", response_model=ShownOut)
def insights_offers_shown(body: ShownIn, db: DB, user: InsightsUser) -> ShownOut:
    """These lists of recommendations were on your screen. Nothing is kept while you turned that off, in a private session
    or while your history is off."""
    return ShownOut(recordings=offers.shown(db, user, [(item.surface, item.set) for item in body.lists]))
