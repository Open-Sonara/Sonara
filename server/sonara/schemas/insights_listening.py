"""The pages about listening of Sonara Insights (Phase 43): the overview, rankings, heatmaps, sessions, the history, one artist,
album and track, and periods beside each other. What the numbers mean: ``services/insights/listening``.

Where a page has a ``request``, it names the recordings behind its numbers: send it to ``POST /insights/items``, or make a
playlist or an export of it. A ``question`` goes to ``POST /insights/query``. Dates are days in the person's time zone,
``…_at`` moments in UTC."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema
from sonara.schemas.insights import (
    Basis,
    InsightsComparison,
    InsightsCoverage,
    InsightsKey,
    InsightsResult,
    InsightsRow,
    InsightsSpan,
    InsightsValue,
    InsightsWarning,
)
from sonara.schemas.library import TrackOut

Outcome = Literal["completed", "partial", "skipped", "continued"]
Request = dict[str, Any]


# --- what pages have in common ------------------------------------------------------------------------------------------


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


class ListeningChoice(Schema):
    id: str
    label: str


class RecordingName(Schema):
    """A recording as the library calls it today, else as it was called when it was played. ``key``: what filters (``track``)
    and ``GET /insights/tracks/{key}`` take. ``track_id`` None: it isn't in the library."""

    key: str
    track_id: str | None
    title: str
    artist: str | None
    image: str | None


class ListeningMoment(Schema):
    """A play as a date. ``time_precision`` ``day``: only the day is known."""

    day: str
    at: str
    time_precision: str
    days_ago: int
    recording: RecordingName


class ListeningPeak(Schema):
    """The quarter with the most plays; ``period`` goes into a question."""

    label: str
    from_: str = Field(alias="from")
    to: str
    plays: int
    listened_ms: int
    period: dict[str, Any]


class ListeningStreak(Schema):
    """The most days in a row. ``current``: the run that goes on (0: none), ``active_days``: days with a play, ever."""

    days: int
    from_: str = Field(alias="from")
    to: str
    current: int
    active_days: int


# --- overview, rankings, heatmaps ---------------------------------------------------------------------------------------


class OverviewOut(ListeningPage):
    """``figures``: in the order of the page. ``steps``: the steps a chart of this period is readable in (``day``, ``week``,
    ``month`` or ``year``)."""

    figures: list[ListeningFigure]
    steps: str


class RankingOrder(ListeningChoice):
    unit: str | None
    definition: str | None


class RankingOut(ListeningPage):
    """``answer``: an answer of the query engine, its rows in order, each with ``rank`` and ``rank_change`` (places gained since
    the earlier period) and the ``drill`` filter. ``kinds`` and ``orders``: what else there is."""

    kind: str
    label: str
    order: str
    kinds: list[ListeningChoice]
    orders: list[RankingOrder]
    answer: InsightsResult
    next_offset: int | None
    request: Request


class HeatmapDays(Schema):
    """How many days of the period a cell stands for, by its dimensions that are about the day."""

    keys: dict[str, str]
    days: int


class HeatmapOut(ListeningPage):
    """``answer``: a row per cell, ``keys`` by dimension. A cell that had days and no plays has 0 or isn't there; one the period
    doesn't have (31 February, next month) isn't there. Plays without a time of day have no hour (``id`` None). ``busiest``:
    the three cells with the most. ``days``: to divide by, so that five Mondays and four Sundays can be compared (not for the
    calendar). A cell's plays: ``GET /insights/history`` with the page's filter and the row's ``drill``."""

    kind: str
    label: str
    kinds: list[ListeningChoice]
    metric: str
    metrics: list[ListeningChoice]
    answer: InsightsResult
    busiest: list[InsightsRow]
    days: list[HeatmapDays]
    request: Request


# --- plays and sessions -------------------------------------------------------------------------------------------------


class PlayContext(Schema):
    """The list it was queued from. ``id`` None: it is gone, or the person can't see it."""

    type: str
    id: str | None
    label: str | None


class PlayOut(RecordingName):
    """One play, or a start that wasn't one (``counted`` false). What wasn't recorded is None: ``played_ms`` of an import without a
    length, ``quality`` and ``source_kind`` before Sonara 1.15, ``outcome`` where the end isn't known. ``wall_ms``: time at
    the clock with the pauses, ``heard_ms``: distinct parts of the track that were heard."""

    id: str
    started_at: str
    day: str
    time_precision: str
    album: str | None
    duration_ms: int | None
    played_ms: int | None
    wall_ms: int | None
    heard_ms: int | None
    counted: bool
    outcome: Outcome | None
    context: PlayContext | None
    source_kind: str | None
    client: InsightsKey | None
    quality: str | None
    network: str | None
    imported_from: ListeningChoice | None


class HistoryTotals(Schema):
    starts: int
    plays: int
    listened_ms: int


class HistoryOut(ListeningPage):
    """``items``: newest first. ``totals``: on the first page, unless words were asked for or nothing is known. ``tracks``: the
    library's tracks among them by id, ready to be played. ``kept_since``: the older plays of the period were summarized, so
    the list begins on this day; the totals count them, where the filter can be asked of them."""

    items: list[PlayOut]
    totals: HistoryTotals | None
    next_cursor: str | None
    kept_since: str | None
    tracks: dict[str, TrackOut]
    request: Request


class ListeningPlayed(InsightsKey):
    plays: int


class SessionOut(Schema):
    """One session. ``length_ms``: from the first note to the last, pauses included; ``listened_ms``: the music. ``starts``: plays
    and skips. ``artists`` and ``genres``: the three played most, of ``different_…``. ``approximate``: the length of some
    plays isn't known, so it was longer than it says; ``truncated``: it was cut after two days. ``tracks``: different ones
    that were started. ``summarized``: its single plays aren't kept, so it can't be opened and ``different_…`` is null."""

    id: str
    day: str
    started_at: str
    ended_at: str
    length_ms: int
    listened_ms: int
    starts: int
    plays: int
    completed: int
    skips: int
    completion_rate: float | None
    tracks: int
    client: InsightsKey | None
    imported_from: ListeningChoice | None
    approximate: bool
    truncated: bool
    gap_min: int
    artists: list[ListeningPlayed]
    genres: list[ListeningPlayed]
    different_artists: int | None
    different_genres: int | None
    summarized: bool


class SessionTotals(Schema):
    sessions: int | None
    average_length_ms: int | None
    longest_ms: int | None
    length_ms: int | None
    plays: int | None
    listened_ms: int | None


class SessionListOut(ListeningPage):
    """``totals``: on the first page. ``missing_days``: days whose sessions aren't put together yet, after the person chose another
    gap between sessions."""

    order: str
    orders: list[ListeningChoice]
    items: list[SessionOut]
    totals: SessionTotals | None
    next_cursor: str | None
    missing_days: int


class SessionShare(ListeningPlayed):
    """``share``: percent of the breakdown's ``part_of``."""

    listened_ms: int
    share: float | None


class SessionBreakdown(Schema):
    """The values of one dimension, the most played first. ``part_of``: the sum over all values, which ``share`` is a part of (a
    play with two genres counts for both)."""

    values: list[SessionShare]
    different: int
    part_of: int
    coverage: InsightsCoverage


class SessionBreakdowns(Schema):
    artists: SessionBreakdown
    genres: SessionBreakdown
    subgenres: SessionBreakdown
    version_types: SessionBreakdown
    decades: SessionBreakdown


class SessionEnergyPoint(Schema):
    started_at: str
    track_id: str | None
    energy: float | None


class SessionEnergy(Schema):
    """The energy (0 to 1, estimated from the sound) of one play after the other; None: that track isn't analyzed. ``trend``:
    ``rising``, ``falling`` or ``steady``, None with too little to tell."""

    points: list[SessionEnergyPoint]
    mean: float | None
    change: float | None
    trend: str | None
    coverage: InsightsCoverage


class SessionRepeated(RecordingName):
    plays: int
    listened_ms: int


class SessionOutcomes(Schema):
    """``pattern``: how every start ended, in order (None: not known)."""

    pattern: list[Outcome | None]
    completed: int
    partial: int
    skipped: int
    continued: int
    unknown: int


class SessionDetailPart(Schema):
    """One session in detail. ``repeated``: what was played more than once. ``hidden``: plays of music the person's account may not
    see; they are in its length and counts and nowhere else."""

    session: SessionOut
    breakdowns: SessionBreakdowns
    energy: SessionEnergy
    repeated: list[SessionRepeated]
    outcomes: SessionOutcomes
    hidden: int


class SessionDetailOut(SessionDetailPart):
    """``plays``: every start in order. ``track_ids``: what was played, in order, to play it again or make a playlist of it."""

    plays: list[PlayOut]
    track_ids: list[str]
    tracks: dict[str, TrackOut]
    computed_at: str
    calculation_version: int


class SessionsShared(Schema):
    total: int
    items: list[InsightsKey]


class SessionsCommon(Schema):
    tracks: SessionsShared
    artists: SessionsShared
    genres: SessionsShared


class SessionsComparedOut(Schema):
    """``common``: what all of them had."""

    items: list[SessionDetailPart]
    common: SessionsCommon
    computed_at: str
    calculation_version: int


# --- artists ------------------------------------------------------------------------------------------------------------


class AlbumHeard(Schema):
    """How much of an album in the library was ever heard. ``state``: ``full`` (every track to the end at least once), ``partly``,
    ``unknown`` (perhaps all: some plays don't say how they ended) or ``untouched``. ``share_heard``: percent of ``tracks``."""

    tracks: int
    tracks_played: int
    tracks_heard: int
    tracks_not_known: int
    share_heard: float | None
    state: Literal["full", "partly", "unknown", "untouched"]
    plays: int


class AlbumHeardOut(AlbumHeard, InsightsKey):
    pass


class ArtistLibrary(Schema):
    """How much of what the library has of them was ever played (``tracks_played``) and heard to the end (``tracks_heard``). It is
    not their whole discography: Sonara counts what it has. ``albums_list``: by year, at most 100 (not when artists are
    compared)."""

    tracks: int
    tracks_played: int
    tracks_heard: int
    albums: int
    albums_heard: int
    albums_started: int
    albums_untouched: int
    albums_list: list[AlbumHeardOut] | None = None


class FoundAfter(ListeningPlayed):
    """An artist like this one that was first heard after them. It says what came after, not that one led to the other."""

    first_day: str
    reasons: list[Literal["same_genres", "same_recordings"]]


class ArtistNumbers(Schema):
    """``figures`` and ``activity`` are about the period; ``first_listen``, ``last_listen``, ``peak``, ``streak`` and ``plays_ever``
    about everything that is known. ``figures`` has ``share_plays`` and ``share_listened_ms``: the part of all listening."""

    artist: InsightsKey
    figures: list[ListeningFigure]
    first_listen: ListeningMoment | None
    last_listen: ListeningMoment | None
    peak: ListeningPeak | None
    streak: ListeningStreak | None
    plays_ever: int
    activity: InsightsResult
    library: ArtistLibrary


class ArtistPageOut(ArtistNumbers, ListeningPage):
    """``tracks`` and ``albums``: the ten played most in the period."""

    tracks: InsightsResult
    albums: InsightsResult
    found_after: list[FoundAfter]
    steps: str
    request: Request


class ArtistsComparedOut(ListeningPage):
    """In the order they were asked for. ``tracks_together``: tracks in the library all of them are on."""

    items: list[ArtistNumbers]
    tracks_together: int
    steps: str


# --- albums -------------------------------------------------------------------------------------------------------------


class AlbumTrack(RecordingName):
    """``heard``: to the end, ever (None: no play says how it ended). The counts are about the period. ``filed_elsewhere``: the same
    recording is filed under another album, which is where its plays count in lists of albums."""

    disc: int
    number: int | None
    duration_ms: int | None
    plays: int
    starts: int
    listened_ms: int
    completed: int
    skips: int
    completion_rate: float | None
    skip_rate: float | None
    heard: bool | None
    filed_elsewhere: bool


class AlbumRun(Schema):
    tracks: int
    day: str


class AlbumInOrder(Schema):
    """Times at least ``least`` tracks were played one after another in the album's order; ``full``: the whole album, the last time
    on ``last_full``. ``untimed_plays``: plays only known to the day, and summarized ones, which can't tell."""

    runs: int
    least: int
    full: int
    last_full: str | None
    longest: AlbumRun | None
    untimed_plays: int


class AlbumMissingTrack(Schema):
    """``unverified``: the library may have it, nobody confirmed it."""

    disc: int | None
    number: int | None
    title: str | None
    duration_ms: int | None
    bonus: bool
    unverified: bool


class AlbumMissing(Schema):
    """Tracks of the album the library doesn't have. ``expected`` None: its tracklist isn't known. ``provisional``: it rests on
    the numbers in the files' tags."""

    expected: int | None
    owned: int
    provisional: bool
    tracks: list[AlbumMissingTrack]


class AlbumRequests(Schema):
    """What can become a playlist: what was ``played`` in the period, the tracks never played, the ones skipped in the period.
    ``unplayed`` asks the library's own count of plays, which has private sessions and totals without dates in it, too."""

    played: Request
    unplayed: Request
    skipped: Request


class AlbumPageOut(ListeningPage):
    """``heard``, ``unplayed``, ``unfinished``, ``in_order``, the first and last listen and the peak are about everything that is
    known, the rest about the period. ``editions``: other editions of the same release in the library, each with its own
    numbers. Lists of tracks are ids: ``most_skipped`` and ``most_repeated`` at most five."""

    album: InsightsKey
    figures: list[ListeningFigure]
    heard: AlbumHeard
    tracks: list[AlbumTrack]
    first_listen: ListeningMoment | None
    last_listen: ListeningMoment | None
    peak: ListeningPeak | None
    in_order: AlbumInOrder
    activity: InsightsResult
    most_skipped: list[str]
    most_repeated: list[str]
    unplayed: list[str]
    unfinished: list[str]
    missing: AlbumMissing
    editions: list[AlbumHeardOut]
    steps: str
    requests: AlbumRequests


class UnfinishedAlbum(AlbumHeardOut):
    """``unfinished``: ids of its tracks that were never heard to the end."""

    unfinished: list[str]


class UnfinishedAlbumsOut(ListeningPage):
    """Albums that were played, and never heard in full. ``not_known``: how many aren't listed because some plays don't say how they
    ended; ``heard_in_full``: how many are finished."""

    order: str
    orders: list[ListeningChoice]
    items: list[UnfinishedAlbum]
    total: int
    next_offset: int | None
    heard_in_full: int
    not_known: int


# --- tracks -------------------------------------------------------------------------------------------------------------


class TrackAbout(RecordingName):
    album: InsightsKey | None
    artists: list[InsightsKey]
    duration_ms: int | None
    in_library: bool
    added_at: str | None


class TrackBestDay(Schema):
    day: str
    plays: int


class TrackLately(Schema):
    """Plays in the last ``days`` days and in as many before. ``less``: fewer than half as many (None: it can't be told, because
    plays may be missing or the history is too short)."""

    days: int
    from_: str = Field(alias="from")
    plays: int
    before: int
    less: bool | None


class TrackSwitch(Schema):
    from_: RecordingName = Field(alias="from")
    to: RecordingName


class TrackEvent(Schema):
    """One thing that happened. ``to``: the last day of something that went on (``peak``, ``on_repeat``, ``less_often``).
    ``date_known`` false: the day is the one it was imported on. ``plays``: in that time. ``days``: how long it hadn't been
    played (``came_back``). ``old`` and ``new``: ratings. ``versions``: the recordings of a ``version_switch``."""

    kind: Literal["added", "first_listen", "first_completed", "liked", "unliked", "rated", "unrated", "playlist_added",
                  "playlist_removed", "hidden", "unhidden", "peak", "on_repeat", "came_back", "less_often",
                  "version_switch"]  # fmt: skip
    label: str
    day: str
    to: str | None
    at: str | None
    date_known: bool
    imported: bool
    plays: int | None
    days: int | None
    old: int | None
    new: int | None
    playlist: InsightsKey | None
    versions: TrackSwitch | None


class TrackVersionPlays(RecordingName):
    """``plays`` and ``listened_ms``: in the period. ``this``: the track the page is about."""

    types: list[ListeningChoice]
    this: bool
    plays: int
    listened_ms: int
    plays_ever: int
    first_day: str | None
    last_day: str | None


class TrackPageOut(ListeningPage):
    """``figures``, ``activity`` and the plays of ``versions`` are about the period, the rest about everything that is known.
    ``timeline``: oldest first. ``changes_since``: the day from which likes, ratings and playlist changes of this person were
    written down as they happened; what ended before isn't known (None: nothing was yet)."""

    track: TrackAbout
    figures: list[ListeningFigure]
    first_listen: ListeningMoment | None
    last_listen: ListeningMoment | None
    peak: ListeningPeak | None
    streak: ListeningStreak | None
    plays_ever: int
    best_day: TrackBestDay | None
    lately: TrackLately
    activity: InsightsResult
    steps: str
    timeline: list[TrackEvent]
    changes_since: str | None
    versions: list[TrackVersionPlays]
    request: Request


class UnplayedFavorite(RecordingName):
    """``liked_at`` None although ``liked``: an import didn't say when."""

    plays: int
    listened_ms: int
    last_day: str | None
    days_ago: int | None
    liked: bool
    liked_at: str | None
    rating: int | None


class UnplayedUncertain(Schema):
    reason: str
    message: str


class UnplayedFavoritesOut(ListeningPage):
    """Tracks the person likes, or rated 4 or 5, without a play in the last ``days`` days. ``total`` of ``favorites``;
    ``never_played`` of them have no known play at all. ``track_ids``: the first 500 in order, to make a playlist of.
    ``uncertain``: why recent plays may be missing."""

    days: int
    order: str
    orders: list[ListeningChoice]
    items: list[UnplayedFavorite]
    total: int
    never_played: int
    favorites: int
    next_offset: int | None
    track_ids: list[str]
    uncertain: UnplayedUncertain | None
