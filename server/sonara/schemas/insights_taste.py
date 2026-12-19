"""Sonara Insights: taste, discovery and recommendations (Phase 43, spec §58.9, §58.10, §58.14 to §58.18, §58.33).

Every number is ``None`` while it isn't known or while there is too little to say it (``enough_data`` tells which); it is
never 0 then. ``drill`` is what ``POST /insights/items`` and ``/insights/query`` take to show what is behind a number, with the
page's own ``period``.
"""

from __future__ import annotations

from datetime import date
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
    """What every page here has. ``time_machine``: the period as Time Machine's pages and soundtracks write it, to open it there
    (None: Time Machine is off)."""

    period: InsightsSpan
    comparison: InsightsComparison | None
    time_machine: str | None
    coverage: list[InsightsCoverage]
    warnings: list[InsightsWarning]
    basis: Basis
    computed_at: str
    calculation_version: int
    cached: bool


# --- shared pieces ------------------------------------------------------------------------------------------------------------


class Step(Schema):
    """One step of a graph. ``enough_data`` false: its values are None (fewer than 20 plays)."""

    id: str
    label: str
    from_: str = Field(alias="from")
    to: str
    plays: int
    enough_data: bool


class Series(Schema):
    """One line: a value per step."""

    id: str
    name: str
    values: list[float | None]


class NotMeasured(Schema):
    """Something Sonara doesn't say, and why."""

    key: str
    label: str
    reason: str


# --- the taste profile (58.10) ------------------------------------------------------------------------------------------------


class Evidence(Schema):
    """What a trait rests on. ``key`` ``share``: a part of the plays, of the genre, artist, level of energy or type of version
    with this ``id`` (the others have none)."""

    key: str
    id: str | None = None
    label: str
    value: float | int | str | None
    unit: str
    drill: Drill | None = None


class Trait(Schema):
    """One trait of the music somebody plays. ``enough_data`` false: no value, and ``sentence`` says what is missing."""

    key: Literal["genre_diversity", "artist_diversity", "exploration", "consistency", "older_music", "repeats", "energy",
                 "tempo", "versions"]  # fmt: skip
    label: str
    unit: str
    definition: str = Field(description="A key of GET /insights/methodology")
    basis: Basis
    value: float | int | None
    sentence: str
    evidence: list[Evidence]
    enough_data: bool
    coverage: InsightsCoverage
    drill: Drill | None


class TasteOut(TastePage):
    """``since``: the profile was started over on this day and looks at nothing before it. ``from_day``: the first day it
    looked at."""

    since: str | None
    from_day: str
    plays: int
    recordings: int
    listened_ms: int
    traits: list[Trait]
    not_measured: list[NotMeasured]
    note: str


class TasteResetIn(Schema):
    """``since``: the first day the profile looks at again (default today). Your history stays as it is."""

    since: date | None = None


class TasteReset(Schema):
    since: str | None


# --- how taste changes (58.9) -------------------------------------------------------------------------------------------------


class JudgedMonth(Schema):
    """One of the last three months of the period. ``value`` None: too few plays to say it. ``holds``: the change shows here
    too."""

    id: str
    label: str
    value: float | None
    plays: int
    holds: bool


class Shift(Schema):
    """Something played more (``up``) or less. ``now`` and ``then`` are percent of the plays whose genre, language… is known;
    ``change`` is in points. ``holds``: ``lasting`` only when at least two of the last three months show it."""

    id: str
    name: str | None
    now: float
    then: float
    change: float
    plays: int
    direction: Literal["up", "down"]
    sentence: str
    holds: Literal["lasting", "recent"]
    holds_because: str
    months: list[JudgedMonth]
    drill: Drill


class ArtistShifts(Schema):
    emerging: list[Shift]
    declining: list[Shift]


class Shifts(Schema):
    genres: list[Shift]
    subgenres: list[Shift]
    decades: list[Shift]
    languages: list[Shift]
    version_types: list[Shift]


class NewSubgenre(Schema):
    id: str
    name: str | None
    plays: int
    first_day: str
    sentence: str
    drill: Drill


class SoundShift(Schema):
    """An average of the sound, now and before. ``direction`` None: about the same, or not enough is known."""

    id: Literal["bpm", "energy", "danceability", "loudness"]
    name: str
    unit: str
    now: float | None
    then: float | None
    known_plays: int
    plays: int
    enough_data: bool
    direction: Literal["up", "down"] | None
    sentence: str | None
    holds: Literal["lasting", "recent"] | None
    holds_because: str | None
    months: list[JudgedMonth]


class DiscoveryShift(Schema):
    """The share of the different songs that were new, in percent."""

    now: float | None
    then: float | None
    direction: Literal["up", "down"] | None
    sentence: str | None
    holds: Literal["lasting", "recent"] | None
    holds_because: str | None
    months: list[JudgedMonth]
    drill: Drill


class Rediscovered(Schema):
    """An artist played a lot once (``plays_before``), then not for ``months_without`` whole months, and now again."""

    id: str
    name: str | None
    plays: int
    plays_before: int
    months_without: int
    last_month: str
    back_on: str
    sentence: str
    drill: Drill


class GraphDimension(Schema):
    id: Literal["genres", "decades", "languages", "version_types"]
    name: str
    series: list[Series]


class EvolutionOverTime(Schema):
    """``new_share``: percent of the different songs of each step that were new."""

    grain: Literal["month", "quarter", "year"]
    steps: list[Step]
    dimensions: list[GraphDimension]
    sound: list[Series]
    new_share: list[float | None]


class Era(Schema):
    """One of your Time Machine eras. ``spec``: how its pages and soundtracks write it."""

    id: str
    spec: str
    title: str
    from_: str = Field(alias="from")
    to: str


class LastingNeeds(Schema):
    months: int
    of: int
    plays: int
    days: int


class EvolutionOut(TastePage):
    plays: Change
    artists: ArtistShifts
    shifts: Shifts
    new_subgenres: list[NewSubgenre]
    sound: list[SoundShift]
    discovery: DiscoveryShift | None
    rediscovered: list[Rediscovered]
    over_time: EvolutionOverTime
    eras: list[Era]
    lasting_needs: LastingNeeds
    note: str


# --- diversity (58.18) --------------------------------------------------------------------------------------------------------


class UniqueCounts(Schema):
    tracks: Change
    artists: Change
    albums: Change
    genres: Change
    subgenres: Change


class TopValue(Schema):
    id: str
    name: str | None
    share: float
    plays: int
    listened_ms: int
    drill: Drill


class DiversityDimension(Schema):
    """``effective``: how many played equally often would be as varied. ``top_share``: the ten most played, in percent."""

    id: Literal["artists", "genres"]
    enough_data: bool
    effective: Change
    sentence: str | None
    top_share: Change
    top: list[TopValue]


class CurvePart(Schema):
    """The most heard ``songs`` percent of your songs (``count`` of them) make up ``share`` percent of the time."""

    songs: int
    count: int | None
    share: float | None


class Curve(Schema):
    enough_data: bool
    songs: int
    parts: list[CurvePart]


class PlayedOnce(Schema):
    tracks: int
    share: float | None


class Repetition(Schema):
    replay_rate: Change
    plays_per_track: Change
    played_once: PlayedOnce


class NewMusic(Schema):
    """``share_of_songs``: new ones among the different songs. ``share_of_plays``: plays of them. ``new_artists_share``: plays of
    artists heard for the first time. None where nothing is known from before the period."""

    enough_data: bool
    new_tracks: int
    new_artists: int
    days_with_new: int
    share_of_songs: float | None
    share_of_plays: float | None
    new_artists_share: float | None
    drill: Drill


class DiversityScore(Schema):
    value: Change
    enough_data: bool
    sentence: str | None
    note: str
    over_time: list[float | None]


class DiversityOverTime(Schema):
    grain: Literal["month", "quarter", "year"]
    steps: list[Step]
    effective_artists: list[float | None]
    effective_genres: list[float | None]


class DiversityOut(TastePage):
    """``score`` is None while you haven't turned it on (``preferences.diversity_score``)."""

    weight: Literal["plays", "time"]
    unique: UniqueCounts
    dimensions: list[DiversityDimension]
    listening_time: Curve
    repetition: Repetition
    new_music: NewMusic
    score: DiversityScore | None
    over_time: DiversityOverTime
    note: str


# --- what it sounds like (58.17) ----------------------------------------------------------------------------------------------


class SoundBucket(Schema):
    id: str
    label: str
    low: float
    high: float
    plays: int
    listened_ms: int
    share: float | None
    drill: Drill | None


class SoundFeature(Schema):
    """One number of the analysis over what was played: the average, the middle and the two quarters, and how it is spread."""

    id: Literal["bpm", "energy", "danceability", "loudness", "loudness_range"]
    name: str
    unit: str
    enough_data: bool
    known_plays: int
    plays: int
    average: Change
    quarter: float | None
    median: float | None
    three_quarters: float | None
    buckets: list[SoundBucket]


class SoundKey(Schema):
    """``id``: the key as DJs write it (Camelot): 1A to 12A are minor, 1B to 12B major."""

    id: str
    plays: int
    listened_ms: int
    share: float | None
    drill: Drill


class SoundKeys(Schema):
    enough_data: bool
    known_plays: int
    plays: int
    minor_share: float | None
    items: list[SoundKey]


class SoundTag(Schema):
    id: str
    name: str | None
    plays: int
    listened_ms: int
    share: float | None
    drill: Drill


class SoundTags(Schema):
    enough_data: bool
    known_plays: int
    plays: int
    items: list[SoundTag]


class SoundOverTime(Schema):
    grain: Literal["month", "quarter", "year"]
    steps: list[Step]
    features: list[Series]


class SoundTrack(Schema):
    track_id: str
    title: str
    artist: str | None
    image: str | None
    plays: int
    listened_ms: int
    bpm: float | None
    energy: float | None
    danceability: float | None
    loudness: float | None
    key: str | None


class PlayedCount(Schema):
    tracks: int
    plays: int


class SoundCombination(Schema):
    """The songs played in the period that have all of what was ``asked``. ``unknown``: those it can't be said of, because their
    file wasn't analyzed or isn't in the library."""

    asked: dict[str, float | str]
    tracks: int
    plays: int
    listened_ms: int
    share: float | None
    unknown: PlayedCount
    items: list[SoundTrack]
    drill: Drill


class EnergyLevel(Schema):
    id: Literal["low", "medium", "high"]
    from_: float = Field(alias="from")
    to: float


class SoundOut(TastePage):
    """``combination`` is None unless something was asked for (``bpm_min``, ``energy_level``…)."""

    weight: Literal["plays", "time"]
    features: list[SoundFeature]
    keys: SoundKeys
    moods: SoundTags
    activities: SoundTags
    over_time: SoundOverTime
    combination: SoundCombination | None
    energy_levels: list[EnergyLevel]
    not_measured: list[NotMeasured]
    note: str


# --- versions (58.16) ---------------------------------------------------------------------------------------------------------


class VersionKind(Schema):
    """``none``: no version type. ``suggested_plays``: the part that rests on a type nobody confirmed."""

    id: str
    name: str
    plays: int
    listened_ms: int
    recordings: int
    suggested_plays: int
    share: Change
    drill: Drill


class Covers(Schema):
    plays: int
    listened_ms: int
    share_of_time: float | None
    enough_data: bool
    sentence: str | None
    drill: Drill


class Editions(Schema):
    explicit_plays: int
    clean_plays: int
    unknown_plays: int
    explicit_share: float | None
    drill: Drill


class PlayedVersion(Schema):
    track_id: str
    title: str | None
    artist: str | None
    image: str | None
    types: list[str]
    plays: int
    listened_ms: int


class PlayedWork(Schema):
    """A song of which several recordings were played. ``most_played``: a ``track_id``, None when two are level."""

    work_id: str
    title: str | None
    plays: int
    listened_ms: int
    recordings: int
    versions: list[PlayedVersion]
    most_played: str | None
    sentence: str | None
    drill: Drill


class PlayedWorks(Schema):
    total: int
    items: list[PlayedWork]


class CoverOverOriginal(Schema):
    work_id: str
    title: str | None
    cover: PlayedVersion
    original: PlayedVersion
    sentence: str


class Remixer(Schema):
    """``artist_id`` None: somebody who is credited but isn't an artist of the library."""

    id: str
    name: str | None
    artist_id: str | None
    plays: int
    listened_ms: int
    recordings: int
    drill: Drill


class Nightcore(Schema):
    """``values``: percent of the plays in each step of ``over_time``. ``direction``: the later half of them against the
    earlier one."""

    plays: int
    share: float | None
    direction: Literal["up", "down", "steady"] | None
    sentence: str | None
    values: list[float | None]
    enough_data: bool
    drill: Drill


class MissingOriginal(PlayedVersion):
    original_title: str | None
    original_artist: str | None
    status: str


class MissingOriginals(Schema):
    """Versions you played whose original isn't in the library. ``actions``: what you may ask for with
    ``POST /library/missing-originals/actions``; nothing is asked for by itself."""

    total: int
    items: list[MissingOriginal]
    actions: list[str]
    drill: Drill | None


class VersionsOverTime(Schema):
    grain: Literal["month", "quarter", "year"]
    steps: list[Step]
    series: list[Series]


class VersionsOut(TastePage):
    weight: Literal["plays", "time"]
    types: list[VersionKind]
    covers: Covers
    editions: Editions
    works: PlayedWorks
    covers_over_originals: list[CoverOverOriginal]
    remixers: list[Remixer]
    nightcore: Nightcore
    missing_originals: MissingOriginals
    over_time: VersionsOverTime


# --- Time Machine (58.33) -----------------------------------------------------------------------------------------------------


class PeriodBasis(Schema):
    """What is known about the period: ``recorded_plays`` in Sonara, ``imported_plays`` from other services (``day_only_plays`` of
    them without a time of day). ``state``: ``sufficient``, ``partial``, ``aggregate_only`` (only imported totals without
    dates), ``none`` or ``excluded``."""

    state: str
    recorded_plays: int
    imported_plays: int
    day_only_plays: int
    covered_days: int
    days: int
    warnings: list[dict[str, Any]]


class Experience(Schema):
    """A soundtrack this period can become. ``config``: the body for ``POST /timemachine/mixes/generate``."""

    key: Literal["best_tracks", "top_artists", "stopped", "albums", "genres", "active_month"]
    label: str
    period: str
    spec: str
    config: dict[str, Any]


class TimeMachineLinks(Schema):
    """``reason`` while it isn't ``available``: ``server_off`` or ``off`` (your own switch)."""

    period: InsightsSpan
    spec: str
    available: bool
    reason: Literal["server_off", "off"] | None
    basis: PeriodBasis | None
    experiences: list[Experience]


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


class DiscoveryArtist(Schema):
    """An artist played for the first time, on ``day``."""

    id: str
    name: str
    image: str | None
    day: str


class DiscoveryOut(TastePage):
    totals: DiscoveryTotals
    released: DiscoveryReleased
    over_time: DiscoveryOverTime
    sources: list[DiscoverySource]
    best_sources: DiscoveryBest
    after: DiscoveryAfter
    time_to_first_play: DiscoveryWaits
    newest: list[DiscoveryTrack]
    newest_artists: list[DiscoveryArtist]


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
