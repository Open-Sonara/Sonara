"""Sonara Insights: taste, discovery and recommendations (Phase 43, spec §58.9, §58.10, §58.14 to §58.18, §58.33).

Every number is ``None`` while it isn't known or while there is too little to say it (``enough_data`` tells which); it is
never 0 then. ``drill`` is what ``POST /insights/items`` and ``/insights/query`` take to show what is behind a number, with the
page's own ``period``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema
from sonara.schemas.insights import Basis, InsightsComparison, InsightsCoverage, InsightsSpan, InsightsWarning


class Drill(Schema):
    """``dataset`` and ``filters`` for ``POST /insights/items`` (the recordings) or ``/insights/query``."""

    dataset: str
    filters: dict[str, Any] | None = None


class Change(Schema):
    """A value and what it was in the earlier period. ``percent`` None for rates (their change is in points), with too
    little data and where it was 0 before (``new``)."""

    value: float | int | None
    previous: float | int | None = None
    change: float | int | None = None
    percent: float | None = None
    new: bool = False


class TastePage(Schema):
    """What every page here has."""

    period: InsightsSpan
    comparison: InsightsComparison | None
    coverage: list[InsightsCoverage]
    warnings: list[InsightsWarning]
    basis: Basis
    computed_at: str
    calculation_version: int
    cached: bool


# --- discovery (58.14) -------------------------------------------------------------------------------------------------------


class DiscoveryTotals(Schema):
    """``new_share``: new recordings among all the different ones played. ``days_with_new``: days with at least one."""

    new_tracks: Change
    new_artists: Change
    new_albums: Change
    new_share: Change
    days_with_new: Change
    plays: int
    recordings: int


class DiscoveryCount(Schema):
    tracks: int | None
    drill: Drill


class DiscoveryReleased(Schema):
    """``new``: released within the 12 months before the first play. ``older``: only new to you. ``unknown``: the release
    date doesn't say."""

    new: DiscoveryCount
    older: DiscoveryCount
    unknown: int
    new_share: float | None


class DiscoveryStep(Schema):
    id: str
    label: str
    new_tracks: int
    new_artists: int
    new_albums: int
    drill: Drill


class DiscoveryOverTime(Schema):
    grain: Literal["day", "week", "month", "quarter", "year"]
    items: list[DiscoveryStep]


class DiscoverySource(Schema):
    """``share`` is of the discoveries that say where they were started. ``enough_data``: at least 20 discoveries in Sonara,
    or ``played_again_rate`` is None."""

    id: str | None
    label: str
    new_tracks: int
    share: float | None
    played_again: int
    liked: int
    played_again_rate: float | None
    enough_data: bool
    drill: Drill


class DiscoveryBestSource(Schema):
    id: str
    label: str
    new_tracks: int
    played_again: int
    played_again_rate: float


class DiscoveryBest(Schema):
    enough_data: bool
    needs: int
    items: list[DiscoveryBestSource]


class DiscoveryPart(Schema):
    tracks: int
    rate: float | None


class DiscoveryAfter(Schema):
    """What became of the ``discovered`` recordings (first plays in Sonara; imported ones say nothing) within so many
    days."""

    discovered: int
    within_days: int
    enough_data: bool
    played_again: DiscoveryPart
    liked: DiscoveryPart
    added_to_playlists: DiscoveryPart


class DiscoveryWait(Schema):
    median_days: float | None
    tracks: int
    enough_data: bool


class DiscoveryWaits(Schema):
    """How long new music waited for its first play."""

    since_added: DiscoveryWait
    since_recommended: DiscoveryWait


class DiscoveryTrack(Schema):
    track_id: str
    title: str
    artist: str | None
    image: str | None
    day: str
    source: str | None
    source_label: str | None
    new_music: bool | None


class DiscoveryOut(TastePage):
    totals: DiscoveryTotals
    released: DiscoveryReleased
    over_time: DiscoveryOverTime
    sources: list[DiscoverySource]
    best_sources: DiscoveryBest
    after: DiscoveryAfter
    time_to_first_play: DiscoveryWaits
    newest: list[DiscoveryTrack]


# --- recommendations (58.15) ---------------------------------------------------------------------------------------------------


class RecommendationsRecording(Schema):
    """Whether recommendations are remembered for you (``on``) and by this server (``server``), whether what you chose steers
    later ones (``learning``), since when, and how long single recordings are kept before only sums per day stay."""

    on: bool
    server: bool
    learning: bool
    since: str | None
    kept_days: int


class RecommendationsGroup(Schema):
    """One algorithm, place or service. ``sample``: how many recordings the rates rest on. ``has_list`` false: its songs go
    straight into the queue, so nothing is ever "shown"."""

    id: str
    label: str
    offered: int
    shown: int | None
    selected: int
    not_chosen: int | None
    played: int
    completed: int
    skipped: int
    first_listens: int
    repeated: int
    liked: int
    hidden: int
    added: int
    acquired: int
    chosen_rate: float | None
    completed_rate: float | None
    liked_rate: float | None
    versions: list[int]
    sample: int
    enough_data: bool
    has_list: bool
    drill: Drill


class RecommendationsOut(TastePage):
    """``totals``: by the metrics of the dataset ``recommendations``. ``needs``: how often something must have been shown
    before a rate says anything. ``within_days``: how long after a recommendation what you did still counts for it.
    ``older_are_sums``: some of it is so old that the single recordings are gone."""

    recording: RecommendationsRecording
    totals: dict[str, Change]
    needs: int
    within_days: int
    algorithms: list[RecommendationsGroup]
    places: list[RecommendationsGroup]
    providers: list[RecommendationsGroup]
    unsuccessful: DiscoveryCount
    older_are_sums: bool


class ShownList(Schema):
    """A list that was on the screen: its place (``mix``, ``discover``, ``watch``, ``time_machine``) and its name (``daily-1``,
    ``because:Nena``)."""

    surface: Literal["mix", "related", "discover", "watch", "blend", "time_machine"]
    set: str = Field(min_length=1, max_length=400)


class ShownIn(Schema):
    lists: list[ShownList] = Field(min_length=1, max_length=100)


class ShownOut(Schema):
    """``recordings``: how many count as shown from now on (0 also while recommendations aren't remembered)."""

    recordings: int
