"""Ready-made widgets and sections of the comparison about discovery and recommendations."""

from __future__ import annotations

from typing import Any

from sonara.services.insights import compare as comparisons
from sonara.services.insights import widgets
from sonara.services.insights.query import engine
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import CompareRequest, InsightsQuery

widgets.preset(
    "new_music_found", "New to you", "stat",
    {"dataset": "discovery", "metrics": ["new_tracks", "new_artists", "new_albums"]},
    group="taste", description="Tracks, artists and albums you played for the first time.",
)  # fmt: skip
widgets.preset(
    "discoveries_over_time", "New tracks over time", "bar",
    {"dataset": "discovery", "metrics": ["new_tracks"], "dimensions": ["month"]},
    group="taste", description="How many tracks you played for the first time each month.",
)  # fmt: skip
widgets.preset(
    "discovery_sources", "Where you found new music", "bar",
    {"dataset": "discovery", "metrics": ["new_tracks"], "dimensions": ["source"], "limit": 10},
    group="taste", description="New tracks by what you started them from.",
)  # fmt: skip
widgets.preset(
    "discovery_genres", "New music by genre", "bar",
    {"dataset": "discovery", "metrics": ["new_tracks"], "dimensions": ["genre"], "limit": 10},
    group="taste", description="The genres of the tracks you played for the first time.",
)  # fmt: skip
widgets.preset(
    "discoveries_kept", "New music you came back to", "stat",
    {"dataset": "discovery", "metrics": ["played_again_rate", "liked_rate"]},
    group="taste", description="How much of the music you found was played again or liked within 30 days.", size=(1, 1),
)  # fmt: skip
widgets.preset(
    "recommendations_outcome", "What became of recommendations", "stat",
    {"dataset": "recommendations", "metrics": ["shown", "selected", "completed", "liked"]},
    group="taste", description="Recommended tracks that were shown, chosen, played to the end and liked.",
)  # fmt: skip
widgets.preset(
    "recommendations_by_algorithm", "Recommendations you chose", "table",
    {"dataset": "recommendations", "metrics": ["offered", "shown", "selected", "chosen_rate"], "dimensions": ["algorithm"],
     "limit": 15},
    group="taste", description="How often you chose what each kind of recommendation showed you.", size=(2, 2),
)  # fmt: skip


@comparisons.section("discoveries", "Discovery", order=60)
def _discovery(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    return engine.answer(ctx, InsightsQuery(
        dataset="discovery", metrics=["new_tracks", "new_artists", "new_albums", "new_music", "played_again"],
        period=request.period, compare=request.to))  # fmt: skip


@comparisons.section("recommendations", "Recommendations", order=70)
def _recommendations(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    """Nothing while there weren't any in either period."""
    found = engine.answer(ctx, InsightsQuery(
        dataset="recommendations", metrics=["offered", "shown", "selected", "played", "liked"], period=request.period,
        compare=request.to))  # fmt: skip
    offered = found["totals"].get("offered") or {}
    return found if offered.get("value") or offered.get("previous") else None
