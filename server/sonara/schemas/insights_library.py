"""The library's pages of Sonara Insights (Phase 43): what it holds, its metadata, its audio quality and how much of it is
used. What the numbers mean: ``services/insights/library``."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.insights import Basis, InsightsCoverage
from sonara.schemas.library import TrackOut


class LibraryFigure(Schema):
    """One number that explains itself. ``value`` None: not known (``note`` says why), never 0. ``of``: what it is part of.
    ``definition``: the term of ``GET /insights/methodology`` that explains it. ``check``: the list with its tracks (``GET
    /insights/library/items?check=``). ``page``: the page of Sonara that deals with it, when you may open it."""

    key: str
    label: str
    value: float | int | None
    unit: str
    basis: Basis
    definition: str | None
    of: int | None
    coverage: InsightsCoverage | None
    check: str | None
    page: str | None
    note: str | None


class _Counted(Schema):
    """``state``: ``ready``, ``counting`` (nothing stored yet; a job is at it) or ``too_large`` (nothing for you: you see a
    part of the library, and it takes too long to count while you wait). ``message`` says so in words. ``live``: counted for
    you just now, over the part of the library you may see. ``counting``, ``percent``: the library is being counted."""

    state: Literal["ready", "counting", "too_large"]
    computed_at: UTCDateTime | None
    live: bool
    counting: bool
    percent: float | None
    message: str | None


class LibraryStatisticsOut(_Counted):
    figures: list[LibraryFigure]


class LibraryRepair(Schema):
    """What can be done, with Sonara's existing routes. ``kind``: ``start`` (``POST path`` with ``body``), ``tracks`` (the same
    plus ``track_ids``, at most ``max_tracks``), ``track`` (``POST path`` for one track, its id in ``{track_id}``) or ``page``
    (``path`` is a page of the website). ``available`` false: it needs something this server has turned off."""

    key: str
    label: str
    sentence: str
    kind: Literal["start", "tracks", "track", "page"]
    path: str
    body: dict[str, Any]
    max_tracks: int | None
    available: bool


class LibraryCheck(Schema):
    key: str
    label: str
    sentence: str
    group: str


class LibraryCheckFound(LibraryCheck):
    """``repairs``: keys of the answer's ``repairs``, the ones you may start."""

    found: int
    repairs: list[str]


class LibraryCheckGroup(Schema):
    key: str
    label: str
    checks: list[LibraryCheckFound]


class LibraryScorePart(Schema):
    """One line of how the score is made. The score is the sum of ``weight x settled`` over the sum of ``weight x of``, of the
    ``counted`` parts. ``reason``: why one isn't counted."""

    key: str
    label: str
    weight: int
    counted: bool
    reason: str | None
    settled: int
    of: int
    missing: int
    share: float | None


class LibraryScoreDay(Schema):
    """``comparable`` false: that day's score was made of other parts, or calculated another way, than today's."""

    day: date
    score: float | None
    tracks: int
    complete: int
    comparable: bool


class LibraryHealthOut(_Counted):
    """``complete``: tracks where every counted part is settled. ``same_artists``, ``same_albums``: groups that may be one
    (``GET /insights/library/duplicates``). ``drop_points``: how far the score has to fall within a day for the event
    ``insights.completeness_dropped`` (0: it is never sent)."""

    score: float | None
    tracks: int | None
    complete: int | None
    parts: list[LibraryScorePart]
    groups: list[LibraryCheckGroup]
    history: list[LibraryScoreDay]
    repairs: list[LibraryRepair]
    same_artists: int | None
    same_albums: int | None
    drop_points: int


class LibraryRequest(Schema):
    """Put this into ``POST /insights/items`` (or an export, or a playlist) to get the tracks."""

    dataset: str
    filters: dict[str, Any] | None


class LibraryListItem(Schema):
    """``plays``, ``last_played_at``: yours. ``notes``: what is wrong, where the track alone doesn't show it."""

    track: TrackOut
    size_bytes: int | None
    plays: int | None
    last_played_at: UTCDateTime | None
    notes: list[str]


class LibrarySort(Schema):
    id: str
    label: str


class LibraryItemsOut(Schema):
    """``request`` None: these tracks can't be played, so there is nothing to make a playlist of."""

    check: LibraryCheck
    items: list[LibraryListItem]
    total: int
    next_offset: int | None
    sort: str
    sorts: list[LibrarySort]
    request: LibraryRequest | None
    repairs: list[LibraryRepair]


class LibraryTwin(Schema):
    """``detail``: an album's artist."""

    id: uuid.UUID
    name: str
    detail: str | None
    musicbrainz_id: uuid.UUID | None
    artwork_url: str | None
    year: int | None
    tracks: int
    albums: int | None


class LibraryTwinGroup(Schema):
    """Entries that may be one, the one with the most tracks first. ``different_ids``: MusicBrainz knows two of them as
    different, so they probably aren't."""

    reason: str
    reason_label: str
    different_ids: bool
    entries: list[LibraryTwin]


class LibraryDuplicatesOut(Schema):
    kind: Literal["artists", "albums"]
    groups: list[LibraryTwinGroup]
    total: int
    next_offset: int | None


# --- how much of it is used ----------------------------------------------------------------------------------------------


class LibraryConversionStep(Schema):
    """Of ``of`` downloads that are at least ``days`` days old, ``played`` were played within that time."""

    days: int
    of: int
    played: int
    share: float | None


class LibraryConversion(Schema):
    """``median_wait_s``: half of the downloads that were played were played sooner than this after they arrived."""

    total: int
    played: int
    median_wait_s: int | None
    within: list[LibraryConversionStep]
    definition: str


class LibraryMissingItem(Schema):
    title: str | None
    artist: str | None
    plays: int
    reason: str
    reason_label: str


class LibraryMissing(Schema):
    """What you played and the library doesn't have, most played first; all of it is in ``/time-machine/missing``.
    ``pending``: the list is being made."""

    total: int
    pending: bool
    items: list[LibraryMissingItem]


class LibraryForgotten(Schema):
    tracks: int
    pending: bool


class LibrarySuggestion(LibraryCheck):
    """A list to play: ``GET /insights/library/items?check=<key>``, or ``request`` for a playlist."""

    tracks: int
    request: LibraryRequest


class LibraryUtilizationOut(Schema):
    """``recording`` false: your listening history is off. ``known_since``: the day of your first known play.
    ``missing``, ``forgotten`` None: Time Machine is off."""

    computed_at: UTCDateTime
    recording: bool
    known_since: date | None
    figures: list[LibraryFigure]
    downloads: LibraryConversion
    missing: LibraryMissing | None
    forgotten: LibraryForgotten | None
    suggestions: list[LibrarySuggestion]


class LibraryUtilizationServerOut(_Counted):
    """``enough`` false: fewer than ``minimum_people`` have plays that may be counted, so there is no number."""

    enough: bool
    people: int | None
    minimum_people: int
    rounding: str | None
    figures: list[LibraryFigure]
    downloads: LibraryConversion | None


# --- audio quality ----------------------------------------------------------------------------------------------------------


class QualityRow(Schema):
    """``id`` None: not known. ``share``: of 100. ``request``: its tracks (None for "Other")."""

    id: str | None
    label: str
    count: int
    share: float | None
    request: LibraryRequest | None


class QualityFormatRow(QualityRow):
    """``duration_ms``: of the files whose length is known; None when none is."""

    bytes: int
    duration_ms: int | None


class QualityDistribution(Schema):
    """``ordered``: the rows are steps from small to large; otherwise the most frequent comes first."""

    key: str
    label: str
    ordered: bool
    rows: list[QualityFormatRow]


class QualityCounted(Schema):
    count: int
    bytes: int
    duration_ms: int | None
    distributions: list[QualityDistribution]


class QualityAuthenticity(Schema):
    """``unknown``: the file's header doesn't say whether its format is lossless (only there when there are such files)."""

    kind: Literal["lossless", "lossy", "unknown"]
    label: str
    count: int
    rows: list[QualityRow]


class QualityAnalysis(Schema):
    """The deep analysis, over the files that play. ``scanning``: it runs by itself on this server (off by default)."""

    tracks: int
    analyzed: int
    not_analyzed: int
    failed: int
    scanning: bool


class LibraryQualityOut(_Counted):
    """``recordings``: the file that plays of each track. ``files``: all files that are there. They are two countings: never
    put them into one chart."""

    figures: list[LibraryFigure]
    recordings: QualityCounted | None
    files: QualityCounted | None
    authenticity: list[QualityAuthenticity]
    compliance: list[QualityRow]
    tiers: list[QualityRow]
    analysis: QualityAnalysis | None
    repairs: list[LibraryRepair] = Field(default_factory=list)
