"""The pages about listening of Sonara Insights (Phase 43): the overview, rankings, heatmaps, sessions, the history, one artist,
album and track, and periods beside each other. What the numbers mean: ``services/insights/listening``."""

from __future__ import annotations

from typing import Any

from sonara.schemas.common import Schema
from sonara.schemas.insights import (
    Basis,
    InsightsComparison,
    InsightsCoverage,
    InsightsKey,
    InsightsSpan,
    InsightsValue,
    InsightsWarning,
)


class ListeningFigure(InsightsValue):
    """One number that explains itself. ``value`` None: not known (``note`` says why), never 0. ``previous``, ``change``,
    ``percent`` and ``new`` as in the engine's answers, when the page compares.

    ``about``: who or what it is about (the favorite artist, the most active day, the longest session), ``entity``: what kind of
    thing that is, ``previous_about``: the same in the earlier period. ``definition``: the term of ``GET
    /insights/methodology`` that explains it. ``question``: put it into ``POST /insights/query`` to see what is behind the
    number."""

    key: str
    label: str
    unit: str
    basis: Basis
    definition: str | None
    about: InsightsKey | None
    previous_about: InsightsKey | None
    entity: str | None
    coverage: InsightsCoverage | None
    note: str | None
    question: dict[str, Any] | None


class ListeningPage(Schema):
    """What every page has: the days it is about, what they are compared with, the filter it was asked with (``labels``: names of
    the ids in it), what to know about the numbers, and when they were counted."""

    period: InsightsSpan
    comparison: InsightsComparison | None
    filters: dict[str, Any] | None
    labels: dict[str, str]
    warnings: list[InsightsWarning]
    computed_at: str
    calculation_version: int
    cached: bool


class OverviewOut(ListeningPage):
    """``figures``: in the order of the page. ``steps``: the steps a chart of this period is readable in (``day``, ``week``,
    ``month`` or ``year``)."""

    figures: list[ListeningFigure]
    steps: str
