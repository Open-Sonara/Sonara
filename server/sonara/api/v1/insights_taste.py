"""Sonara Insights (Phase 43, builder IB): the taste profile, diversity, discovery and how recommendations turned out. Who may call and what answers look like: ``api/insights_common.py``."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, Query

from sonara.api.deps import DB
from sonara.api.insights_common import Asking, InsightsUser, insights_router, refuse_demo
from sonara.core.errors import ValidationFailed
from sonara.schemas.insights_taste import (
    DiscoveryOut,
    DiversityOut,
    EvolutionOut,
    RecommendationsOut,
    ShownIn,
    ShownOut,
    SoundOut,
    TasteOut,
    TasteReset,
    TasteResetIn,
    TimeMachineLinks,
    VersionsOut,
)
from sonara.services.insights.discovery import _pages, offers
from sonara.services.insights.discovery import pages as discovery_pages
from sonara.services.insights.query.schema import Compare
from sonara.services.insights.taste import diversity, evolution, profile, sound, time_machine, versions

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
WeightQuery = Annotated[Literal["plays", "time"], Query(description="Count plays or listening time")]
Part = Annotated[float | None, Query(ge=0, le=1)]
Tempo = Annotated[float | None, Query(ge=0, le=400)]
Loudness = Annotated[float | None, Query(ge=-100, le=10)]


def _combination(
    bpm_min: Tempo = None, bpm_max: Tempo = None, energy_min: Part = None, energy_max: Part = None,
    energy_level: Annotated[Literal["low", "medium", "high"] | None, Query()] = None, danceability_min: Part = None,
    danceability_max: Part = None, loudness_min: Loudness = None, loudness_max: Loudness = None,
    key: Annotated[str | None, Query(max_length=3, description="Camelot: 8A is A minor, 8B C major")] = None,
    mood: uuid.UUID | None = None,
) -> sound.Combination:  # fmt: skip
    return sound.Combination(
        bpm_min=bpm_min, bpm_max=bpm_max, energy_min=energy_min, energy_max=energy_max, energy_level=energy_level,
        danceability_min=danceability_min, danceability_max=danceability_max, loudness_min=loudness_min,
        loudness_max=loudness_max, key=key, mood=mood,
    )  # fmt: skip


# --- taste -----------------------------------------------------------------------------------------------------------


@router.get("/taste", response_model=TasteOut)
def insights_taste(
    ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None
) -> Any:  # fmt: skip
    """What the music you play is like, trait by trait, each with what it rests on. Without a period: the last year."""
    return profile.taste_page(ctx, _pages.asked(ctx, period, first, last, profile.DEFAULT_PERIOD))


@router.post("/taste/reset", response_model=TasteReset)
def insights_taste_reset(ctx: Asking, body: TasteResetIn | None = None) -> TasteReset:
    """Start the profile over: it looks at nothing before this day. Your history and everything else stay."""
    refuse_demo(ctx.user)
    since = body.since if body is not None else None
    if since is not None and since > ctx.today:
        raise ValidationFailed({"since": ["a day that has begun"]})
    found = profile.reset(ctx.db, ctx.user, since, ctx.today)
    return TasteReset(since=found.isoformat() if found else None)


@router.delete("/taste/reset", response_model=TasteReset)
def insights_taste_reset_undo(ctx: Asking) -> TasteReset:
    """The profile looks at all of your history again."""
    refuse_demo(ctx.user)
    profile.undo_reset(ctx.db, ctx.user)
    return TasteReset(since=None)


@router.get("/taste/evolution", response_model=EvolutionOut)
def insights_taste_evolution(
    ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None, compare: CompareQuery = None
) -> Any:  # fmt: skip
    """What you play more and less than before, whether that lasts, and how it went over time. Without a period: the last
    90 days against the 90 before."""
    asked = _pages.asked(ctx, period, first, last, evolution.DEFAULT_PERIOD)
    return evolution.evolution_page(ctx, asked, compare)


@router.get("/taste/diversity", response_model=DiversityOut)
def insights_taste_diversity(
    ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None, compare: CompareQuery = None,
    weight: WeightQuery = "plays",
) -> Any:  # fmt: skip
    """How varied your listening is. The score is only there when you turned it on."""
    return diversity.diversity_page(ctx, _pages.asked(ctx, period, first, last), compare, weight)


@router.get("/taste/audio", response_model=SoundOut)
def insights_taste_audio(
    ctx: Asking, only: Annotated[sound.Combination, Depends(_combination)], period: PeriodQuery = None,
    first: FromQuery = None, last: ToQuery = None, compare: CompareQuery = None, weight: WeightQuery = "plays",
) -> Any:  # fmt: skip
    """What the music you play sounds like, as far as its files were analyzed, and the songs with a combination of tempo,
    energy, danceability, loudness, key and mood."""
    return sound.sound_page(ctx, _pages.asked(ctx, period, first, last), compare, weight=weight, only=only)


@router.get("/taste/versions", response_model=VersionsOut)
def insights_taste_versions(
    ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None, compare: CompareQuery = None,
    weight: WeightQuery = "time",
) -> Any:  # fmt: skip
    """Covers, nightcore, live recordings and other versions: how much of your listening they are, which version of a song
    you play most, and which originals aren't in the library."""
    return versions.versions_page(ctx, _pages.asked(ctx, period, first, last), compare, weight)


@router.get("/time-machine", response_model=TimeMachineLinks)
def insights_time_machine(
    ctx: Asking, period: PeriodQuery = None, first: FromQuery = None, last: ToQuery = None
) -> Any:  # fmt: skip
    """The soundtracks this period can become in Time Machine, and what is known about it: recorded, imported, incomplete."""
    return time_machine.experiences(ctx, _pages.asked(ctx, period, first, last))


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
