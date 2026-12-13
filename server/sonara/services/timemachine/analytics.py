"""Taste analytics over one person's listening (decisions §9.2): the typed functions listening eras, taste comparisons,
nostalgia recommendations and a future Insights build on. **Owned by BE (eras).**

Everything is read through ``history`` (rollups for complete months, bounded raw reads for the rest), attribution
through ``statistics.credited_artists`` and the effective-genre logic (``statistics.effective_genres``), release
decades through ``metadata.eras.era_year``, version types through ``versions.service.active_types`` and moods through
``metadata.categories.effective_moods``. Library restrictions go through ``history.visible_rows``: hidden recordings
are counted (``hidden``), never named or described.

A :class:`PeriodProfile` describes local days ``first``…``last`` (days after the person's today aren't read):

* totals: plays, known listening time (``listened_ms``; plays without a known length count in
  ``unknown_duration``), active days, distinct recordings, plays of recordings not in the library;
* rates over the days some source covers (``covered_days``, from ``coverage.for_period``, so a period half outside
  the history isn't diluted): plays per day, listening minutes per day;
* repeat share (plays that repeated a recording already played in the period), first known listens and the
  discovery rate (first known listens / plays), intensity (plays per active day), artist diversity (normalized
  Shannon entropy of artist plays);
* :class:`Distribution` s of plays over ``artists``, ``genres``, ``albums``, ``decades`` (release decade),
  ``version_types`` (``none`` for recordings without one), ``release_types`` (only albums whose type was set, not
  the default), ``languages`` (known only, never inferred), ``moods`` (estimates) and ``quality`` (what was
  delivered: plays since 1.8.0, which recorded it);
* :class:`Features`: audio features averaged over the plays whose recording was analyzed (estimates).

Distributions are built from the visible **library** plays of the period (a play counts for each value its
recording has: a duet for both performers); ``coverage`` says which share of those plays had a known value.
Unmatched imported plays carry no catalog facts and count only in the totals.

``basis`` labels every value: ``measured`` (counts and shares of what was played), ``estimated`` (moods and audio
features come from analysis); comparisons label trends across three or more periods ``inferred``.
"""

from __future__ import annotations

import itertools
import math
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import Album, Artist, AudioFeatures, Genre, Mood, Track, TrackLanguage, User
from sonara.services import statistics
from sonara.services.timemachine import history, items
from sonara.services.timemachine.history import HistoryScope, RecordingRow
from sonara.services.timemachine.periods import Period

__all__ = [
    "BASIS",
    "DIMENSIONS",
    "DISTRIBUTIONS",
    "ESTIMATED",
    "FEATURE_NAMES",
    "NO_VERSION",
    "QUALITY_SINCE",
    "SCALARS",
    "Basis",
    "Catalog",
    "Change",
    "Comparison",
    "DimensionComparison",
    "Distribution",
    "Features",
    "PeriodProfile",
    "Rate",
    "SignalChange",
    "TrackFacts",
    "compare_profiles",
    "comparison",
    "discovery_rate",
    "distance",
    "distribution",
    "diversity",
    "jensen_shannon",
    "merge",
    "period_profile",
    "profile",
    "range_period",
]

Basis = Literal["measured", "estimated", "inferred"]

# What a comparison can show (decisions §9.2). ``frequency``, ``artist_diversity`` and ``discovery_rate`` are scalars;
# ``recordings`` are resolved items; ``audio_features`` are averages; the rest are distributions.
DIMENSIONS = ("artists", "genres", "albums", "recordings", "version_types", "frequency", "artist_diversity",
              "discovery_rate", "decades", "languages", "moods", "audio_features", "quality")  # fmt: skip
DISTRIBUTIONS = ("artists", "genres", "albums", "decades", "version_types", "release_types", "languages", "moods",
                 "quality")  # fmt: skip
SCALARS = ("frequency", "artist_diversity", "discovery_rate")
ESTIMATED = frozenset({"moods", "audio_features"})
BASIS: dict[str, Basis] = {
    d: ("estimated" if d in ESTIMATED else "measured") for d in (*DIMENSIONS, "release_types")
}
FEATURE_NAMES = ("bpm", "energy", "danceability", "loudness_lufs")
NO_VERSION = "none"  # the version-type value of recordings without one
# Sonara 1.8.0 (Phase 36) started recording what each play delivered (``listening_events.delivered``): earlier plays
# can't have it, so quality reads never look before this day (and stay bounded).
QUALITY_SINCE = date(2026, 12, 5)
_RELEASE_TYPE_LABELS = {"ep": "EP", "lp": "LP"}


# --- catalog facts --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TrackFacts:
    """What the catalog says about one library track. ``year`` is the release year as ``metadata.eras.era_year``
    gives it (the original year of a reissue first); ``release_date`` is a full date only when the album has one
    in that year (not a reissue's); ``features`` = (bpm, energy, danceability, loudness_lufs) of
    its primary file, analyzed (estimates)."""

    track_id: uuid.UUID
    artists: tuple[uuid.UUID, ...] = ()
    album_id: uuid.UUID | None = None
    genres: tuple[uuid.UUID, ...] = ()
    year: int | None = None
    release_date: date | None = None
    version_types: tuple[str, ...] = ()
    release_type: str | None = None
    languages: tuple[str, ...] = ()
    moods: tuple[uuid.UUID, ...] = ()
    features: tuple[float | None, ...] | None = None

    @property
    def decade(self) -> str | None:
        return f"{self.year // 10 * 10}s" if self.year else None

    def released_by(self) -> date | None:
        """The latest day it can have been released (a year alone means the year's last day); None when undated."""
        if self.release_date is not None:
            return self.release_date
        return date(self.year, 12, 31) if self.year else None

    def released_from(self) -> date | None:
        """The earliest day it can have been released (a year alone means the year's first day)."""
        if self.release_date is not None:
            return self.release_date
        return date(self.year, 1, 1) if self.year else None

    def values(self, dimension: str) -> list[str]:
        """Its values for a distribution dimension (empty when unknown)."""
        if dimension == "artists":
            return [str(a) for a in self.artists]
        if dimension == "genres":
            return [str(g) for g in self.genres]
        if dimension == "albums":
            return [str(self.album_id)] if self.album_id else []
        if dimension == "decades":
            return [self.decade] if self.decade else []
        if dimension == "version_types":
            return list(self.version_types) or [NO_VERSION]
        if dimension == "release_types":
            return [self.release_type] if self.release_type else []
        if dimension == "languages":
            return list(self.languages)
        if dimension == "moods":
            return [str(m) for m in self.moods]
        return []


class Catalog:
    """Catalog facts and labels of library tracks, each loaded once: share one across the windows of an era analysis
    or the periods of a comparison. Facts aren't filtered (callers decide visibility with ``history.visible_rows``)."""

    CHUNK = 5000

    def __init__(self, db: Session) -> None:
        self.db = db
        self._facts: dict[uuid.UUID, TrackFacts] = {}
        self._labels: dict[tuple[str, str], str | None] = {}

    def facts(self, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, TrackFacts]:
        """Facts of these tracks (tracks that no longer exist are left out)."""
        wanted = list(dict.fromkeys(track_ids))
        missing = [t for t in wanted if t not in self._facts]
        for start in range(0, len(missing), self.CHUNK):
            self._load(missing[start : start + self.CHUNK])
        return {t: self._facts[t] for t in wanted if t in self._facts}

    def _load(self, ids: list[uuid.UUID]) -> None:
        from sonara.services.metadata import categories
        from sonara.services.metadata.eras import era_year
        from sonara.services.versions import service as versions

        db = self.db
        table = Track.__table__
        scope = select(table.c.id).where(in_values(table.c.id, ids))
        base = db.execute(
            select(Track.id, Track.album_id, era_year(Album), Album.release_date, Album.album_type,
                   Album.musicbrainz_release_group_id, Album.release_group_id,
                   Track.primary_audio_file_id)
            .select_from(Track).outerjoin(Album, Album.id == Track.album_id).where(in_values(Track.id, ids))
        ).all()  # fmt: skip
        if not base:
            return
        artists: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        credited = statistics.credited_artists(scope)
        for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()):
            artists[track_id].add(artist_id)
        genres: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        effective = statistics.effective_genres(scope)
        for track_id, genre_id in db.execute(select(effective.c.track_id, effective.c.genre_id)):
            genres[track_id].add(genre_id)
        languages: dict[uuid.UUID, set[str]] = defaultdict(set)
        for track_id, language in db.execute(select(TrackLanguage.track_id, TrackLanguage.language)
                                             .where(in_values(TrackLanguage.track_id, ids),
                                                    TrackLanguage.status == "known")):  # fmt: skip
            languages[track_id].add(language.lower())
        version_types = versions.active_types(db, ids)
        moods = categories.effective_moods(db, ids)
        files = [r[7] for r in base if r[7] is not None]
        features: dict[uuid.UUID, tuple[float | None, ...]] = {}
        if files:
            for audio_file_id, *values in db.execute(
                select(AudioFeatures.audio_file_id, AudioFeatures.bpm, AudioFeatures.energy,
                       AudioFeatures.danceability, AudioFeatures.loudness_lufs)
                .where(in_values(AudioFeatures.audio_file_id, files), AudioFeatures.status == "ok")
            ):  # fmt: skip
                if any(v is not None for v in values):
                    features[audio_file_id] = tuple(values)
        for track_id, album_id, year, release_date, album_type, mb_group, group_id, file_id in base:
            full = (
                release_date if release_date is not None and year and int(year) == release_date.year else None
            )
            typed = album_type if album_type and (album_type != "album" or mb_group or group_id) else None
            self._facts[track_id] = TrackFacts(
                track_id=track_id, artists=tuple(sorted(artists.get(track_id, ()), key=str)), album_id=album_id,
                genres=tuple(sorted(genres.get(track_id, ()), key=str)), year=int(year) if year else None,
                release_date=full, version_types=tuple(version_types.get(track_id, ())), release_type=typed,
                languages=tuple(sorted(languages.get(track_id, ()))),
                moods=tuple(sorted(moods.get(track_id, ()), key=str)),
                features=features.get(file_id) if file_id is not None else None,
            )  # fmt: skip

    def labels(self, dimension: str, keys: Iterable[str]) -> dict[str, str | None]:
        """Display names of distribution values (artist and genre names, album titles, …), loaded once."""
        wanted = [k for k in dict.fromkeys(keys) if (dimension, k) not in self._labels]
        if wanted:
            for key, label in _load_labels(self.db, dimension, wanted).items():
                self._labels[(dimension, key)] = label
        return {k: self._labels.get((dimension, k)) for k in keys}


def _uuids(keys: Sequence[str]) -> list[uuid.UUID]:
    out = []
    for k in keys:
        try:
            out.append(uuid.UUID(k))
        except ValueError:
            continue
    return out


def _load_labels(db: Session, dimension: str, keys: list[str]) -> dict[str, str | None]:
    from sonara.services.videos.captions import label_for

    models: dict[str, tuple[Any, Any]] = {"artists": (Artist.id, Artist.name), "genres": (Genre.id, Genre.name),
                                          "albums": (Album.id, Album.title), "moods": (Mood.id, Mood.name)}  # fmt: skip
    if dimension in models:
        id_col, name_col = models[dimension]
        ids = _uuids(keys)
        found = (
            {str(i): n for i, n in db.execute(select(id_col, name_col).where(in_values(id_col, ids)))}
            if ids
            else {}
        )
        return {k: found.get(k) for k in keys}
    if dimension == "version_types":
        from sonara.services.versions import service as versions

        names = {slug: t.name for slug, t in versions.types_map(db).items()}
        return {k: "No version type" if k == NO_VERSION else names.get(k, k) for k in keys}
    if dimension == "languages":
        return {k: label_for(k) for k in keys}
    if dimension == "release_types":
        return {k: _RELEASE_TYPE_LABELS.get(k, k.replace("_", " ").capitalize()) for k in keys}
    if dimension == "quality":
        return {k: _quality_label(k) for k in keys}
    return {k: k for k in keys}  # decades


def _quality_label(key: str) -> str:
    if key == "original:lossless":
        return "Original file, lossless"
    if key == "original:lossy":
        return "Original file, lossy"
    if key.startswith("original"):
        return "Original file"
    return f"Converted ({key})"


# --- distributions, features, profiles ------------------------------------------------------------------------------


@dataclass
class Distribution:
    """Plays over the values of one dimension. ``counts``: plays per value (a play counts for each value of its
    recording); ``plays``: the plays this distribution is about (the period's visible library plays; for
    ``quality`` its counted plays since 1.8.0); ``known``: those with at least one known value; ``labels``: display
    names filled for the values shown."""

    dimension: str
    counts: dict[str, int] = field(default_factory=dict)
    plays: int = 0
    known: int = 0
    labels: dict[str, str | None] = field(default_factory=dict)

    @property
    def basis(self) -> Basis:
        return BASIS.get(self.dimension, "measured")

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def coverage(self) -> float | None:
        """The share of :attr:`plays` with a known value (None without plays)."""
        return round(self.known / self.plays, 4) if self.plays else None

    @property
    def diversity(self) -> float | None:
        return statistics.diversity(list(self.counts.values()))

    def shares(self) -> dict[str, float]:
        total = self.total
        return {k: v / total for k, v in self.counts.items()} if total else {}

    def top(self, n: int | None = None) -> list[tuple[str, int, float]]:
        """``(value, plays, share)`` by plays (ties by value)."""
        total = self.total
        ranked = sorted(self.counts.items(), key=lambda kv: (-kv[1], kv[0]))
        chosen = ranked if n is None else ranked[:n]
        return [(k, v, v / total if total else 0.0) for k, v in chosen]

    def add(self, other: Distribution) -> None:
        for k, v in other.counts.items():
            self.counts[k] = self.counts.get(k, 0) + v
        self.plays += other.plays
        self.known += other.known
        self.labels.update(other.labels)

    def out(self, *, top: int | None = 10, days: int | None = None) -> dict[str, Any]:
        """``{dimension, basis, plays, known, coverage, diversity, values, items: [{key, label, plays, share,
        per_day}]}`` (``per_day`` over ``days`` when given)."""
        return {"dimension": self.dimension, "basis": self.basis, "plays": self.plays, "known": self.known,
                "coverage": self.coverage, "diversity": self.diversity, "values": len(self.counts),
                "items": [{"key": k, "label": self.labels.get(k), "plays": v, "share": round(s, 4),
                           "per_day": round(v / days, 4) if days else None} for k, v, s in self.top(top)]}  # fmt: skip


@dataclass
class Features:
    """Audio features averaged over plays (estimates from analysis): per feature the play-weighted sum and the plays
    behind it; ``known`` plays had an analyzed recording out of ``plays``."""

    sums: dict[str, float] = field(default_factory=dict)
    weights: dict[str, int] = field(default_factory=dict)
    plays: int = 0
    known: int = 0

    def add_track(self, values: tuple[float | None, ...] | None, plays: int) -> None:
        self.plays += plays
        if not values:
            return
        self.known += plays
        for name, value in zip(FEATURE_NAMES, values, strict=False):
            if value is not None:
                self.sums[name] = self.sums.get(name, 0.0) + float(value) * plays
                self.weights[name] = self.weights.get(name, 0) + plays

    def add(self, other: Features) -> None:
        for name, value in other.sums.items():
            self.sums[name] = self.sums.get(name, 0.0) + value
            self.weights[name] = self.weights.get(name, 0) + other.weights.get(name, 0)
        self.plays += other.plays
        self.known += other.known

    def value(self, name: str) -> float | None:
        weight = self.weights.get(name, 0)
        return self.sums[name] / weight if weight else None

    @property
    def coverage(self) -> float | None:
        return round(self.known / self.plays, 4) if self.plays else None

    def out(self) -> dict[str, Any]:
        return {"basis": "estimated", **{n: (round(v, 3) if (v := self.value(n)) is not None else None)
                                         for n in FEATURE_NAMES},
                "plays": self.plays, "known": self.known, "coverage": self.coverage}  # fmt: skip


@dataclass
class PeriodProfile:
    """One stretch of local days (see the module docstring). ``rows``: the played recordings by key (for top lists);
    ``discoveries``: first known listens (None when not computed)."""

    first: date
    last: date
    days: int = 0
    covered_days: int = 0
    events: int = 0
    plays: int = 0
    listened_ms: int = 0
    unknown_duration: int = 0
    active_days: int = 0
    unmatched_plays: int = 0
    hidden: int = 0
    library_plays: int = 0
    discoveries: int | None = None
    coverage_state: str | None = None
    distributions: dict[str, Distribution] = field(default_factory=dict)
    features: Features | None = None
    rows: dict[str, RecordingRow] = field(default_factory=dict, repr=False)

    @property
    def recordings(self) -> int:
        return sum(1 for r in self.rows.values() if r.plays > 0)

    @property
    def plays_per_day(self) -> float | None:
        return self.plays / self.covered_days if self.covered_days else None

    @property
    def minutes_per_day(self) -> float | None:
        return self.listened_ms / 60_000 / self.covered_days if self.covered_days else None

    @property
    def active_share(self) -> float | None:
        return self.active_days / self.covered_days if self.covered_days else None

    @property
    def repeat_share(self) -> float | None:
        """Plays that repeated a recording already played in the period, as a share of plays."""
        return (self.plays_counted_in_rows - self.recordings) / self.plays_counted_in_rows \
            if self.plays_counted_in_rows else None  # fmt: skip

    @property
    def plays_counted_in_rows(self) -> int:
        return sum(r.plays for r in self.rows.values())

    @property
    def discovery_rate(self) -> float | None:
        """First known listens per play (None when not computed or without plays)."""
        if self.discoveries is None or not self.plays:
            return None
        return self.discoveries / self.plays

    @property
    def intensity(self) -> float | None:
        """Plays per active day."""
        return self.plays / self.active_days if self.active_days else None

    @property
    def artist_diversity(self) -> float | None:
        dist = self.distributions.get("artists")
        return dist.diversity if dist is not None else None

    def top_rows(self, n: int) -> list[RecordingRow]:
        return sorted((r for r in self.rows.values() if r.plays > 0),
                      key=lambda r: (-r.plays, -r.listened_ms, r.key))[:n]  # fmt: skip

    def scalars(self) -> dict[str, float | None]:
        def rnd(v: float | None) -> float | None:
            return round(v, 4) if v is not None else None

        return {"plays_per_day": rnd(self.plays_per_day), "minutes_per_day": rnd(self.minutes_per_day),
                "active_share": rnd(self.active_share), "repeat_share": rnd(self.repeat_share),
                "discovery_rate": rnd(self.discovery_rate), "intensity": rnd(self.intensity),
                "artist_diversity": self.artist_diversity}  # fmt: skip

    def out(self, *, top: int | None = 10) -> dict[str, Any]:
        """JSON-ready (distributions with their top values; recordings by key, unresolved)."""
        return {
            "first": self.first.isoformat(), "last": self.last.isoformat(), "days": self.days,
            "covered_days": self.covered_days, "coverage_state": self.coverage_state,
            "totals": {"events": self.events, "plays": self.plays, "listened_ms": self.listened_ms,
                       "unknown_duration": self.unknown_duration, "active_days": self.active_days,
                       "recordings": self.recordings, "unmatched_plays": self.unmatched_plays, "hidden": self.hidden,
                       "library_plays": self.library_plays, "discoveries": self.discoveries},
            "scalars": self.scalars(),
            "distributions": {d: dist.out(top=top, days=self.covered_days or None)
                              for d, dist in self.distributions.items()},
            "audio_features": self.features.out() if self.features is not None else None,
        }  # fmt: skip


def range_period(first: date, last: date, label: str | None = None) -> Period:
    """A ``range:`` :class:`Period` for local days ``first``…``last`` (windows, era spans)."""
    spec = f"range:{first.isoformat()}..{last.isoformat()}"
    return Period(spec, "range", first, last, label or f"{first.isoformat()} to {last.isoformat()}", "range")


def profile(
    db: Session,
    user: User,
    sc: HistoryScope,
    first: date,
    last: date,
    *,
    dimensions: Iterable[str] | None = None,
    catalog: Catalog | None = None,
    seen: set[str] | None = None,
    cov: Mapping[str, Any] | None = None,
    discoveries: bool = True,
    top: int | None = 10,
) -> PeriodProfile:
    """The profile of local days ``first``…``last`` for the person of ``sc`` (``user``: the same person).

    ``dimensions``: the distributions to build (default all of :data:`DISTRIBUTIONS`; ``audio_features`` adds
    :class:`Features`). ``catalog``: share facts across calls. ``cov``: the range's ``coverage.for_period`` answer
    when the caller has it (else it's read). ``seen``: recording keys played before ``first`` (an analysis walking
    consecutive ranges); without it first known listens come from ``history.played_before``; ``discoveries=False``
    skips them. ``top``: labels are loaded for this many values of each distribution."""
    from sonara.services.timemachine import coverage

    wanted = set(DISTRIBUTIONS) | {"audio_features"} if dimensions is None else set(dimensions)
    cat = catalog or Catalog(db)
    read_last = min(last, sc.today)
    prof = PeriodProfile(first=first, last=last, days=max(0, (read_last - first).days + 1))
    if cov is None:
        cov = coverage.for_period(db, sc, range_period(first, last))
    counts = cov.get("counts") or {}
    prof.coverage_state = cov.get("state")
    prof.covered_days = int(cov.get("covered_days") or 0)
    for name in ("events", "plays", "listened_ms", "unknown_duration", "active_days"):
        setattr(prof, name, int(counts.get(name) or 0))
    dists = {d: Distribution(d) for d in DISTRIBUTIONS if d in wanted and d != "quality"}
    prof.distributions = dists
    if "audio_features" in wanted:
        prof.features = Features()
    if read_last < first:
        if "quality" in wanted:
            dists["quality"] = Distribution("quality")
        return prof
    rows = history.recordings(db, sc, first, read_last)
    prof.rows = {r.key: r for r in rows}
    prof.unmatched_plays = sum(r.plays for r in rows if r.track_id is None)
    split = history.visible_rows(db, sc, rows)
    prof.hidden = split.hidden
    facts = cat.facts(split.tracks) if (dists or prof.features is not None) else {}
    for track_id, row in split.tracks.items():
        if row.plays <= 0:
            continue
        prof.library_plays += row.plays
        info = facts.get(track_id) or TrackFacts(track_id)
        for dimension, dist in dists.items():
            values = info.values(dimension)
            dist.plays += row.plays
            if values:
                dist.known += row.plays
                for value in values:
                    dist.counts[value] = dist.counts.get(value, 0) + row.plays
        if prof.features is not None:
            prof.features.add_track(info.features, row.plays)
    if "quality" in wanted:
        dists["quality"] = _quality(db, sc, first, read_last)
    if discoveries:
        played = [r.key for r in rows if r.plays > 0]
        if seen is not None:
            prof.discoveries = sum(1 for k in played if k not in seen)
        else:
            prof.discoveries = (
                len(played) - len(history.played_before(db, sc, played, first)) if played else 0
            )
    label(prof, cat, top=top)
    return prof


def label(prof: PeriodProfile, catalog: Catalog, *, top: int | None = 10) -> None:
    """Fill the display names of each distribution's top values."""
    for dimension, dist in prof.distributions.items():
        dist.labels.update(catalog.labels(dimension, [k for k, _, _ in dist.top(top)]))


def _quality(db: Session, sc: HistoryScope, first: date, last: date) -> Distribution:
    """Counted native plays from ``first`` (not before :data:`QUALITY_SINCE`) to ``last`` by what was delivered
    (``original:lossless``/``original:lossy``/``original`` or the conversion's quality); plays without a record are
    ``plays`` but not ``known``. A bounded raw read (delivery isn't in the rollups)."""
    dist = Distribution("quality")
    start = max(first, QUALITY_SINCE)
    if last < start:
        return dist
    lo, hi = history.event_bounds(start, last)
    where, params = "", dict[str, Any]()
    if sc.exclusions.track_ids:
        where += " AND (le.track_id IS NULL OR NOT (le.track_id = ANY(:ex_tracks)))"
        params["ex_tracks"] = list(sc.exclusions.track_ids)
    for i, (a, b) in enumerate(sc.exclusions.ranges):
        where += f" AND NOT ({history.LOCAL_DAY_SQL} BETWEEN :qa{i} AND :qb{i})"
        params[f"qa{i}"], params[f"qb{i}"] = a, b
    stmt = text(f"""SELECT le.delivered ->> 'quality' AS quality, le.delivered ->> 'lossless' AS lossless,
  count(*) AS plays
FROM listening_events le
WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi AND le.counted AND le.origin IS NULL
  AND {history.LOCAL_DAY_SQL} BETWEEN :first AND :last{where}
GROUP BY 1, 2""")  # noqa: S608 - fixed SQL, values are bound
    for quality, lossless, plays in db.execute(stmt, {"user_id": sc.user_id, "tz": sc.tz, "lo": lo, "hi": hi,
                                                      "first": start, "last": last, **params}):  # fmt: skip
        n = int(plays)
        dist.plays += n
        if quality is None:
            continue
        dist.known += n
        key = str(quality)[:40]
        if key == "original":
            key = {"true": "original:lossless", "false": "original:lossy"}.get(
                str(lossless).lower(), "original"
            )
        dist.counts[key] = dist.counts.get(key, 0) + n
    dist.labels = {k: _quality_label(k) for k in dist.counts}
    return dist


def merge(profiles: Sequence[PeriodProfile]) -> PeriodProfile:
    """One profile for consecutive, non-overlapping profiles (an era from its windows): counts and distributions
    add up, recordings merge by key, rates are recomputed."""
    if not profiles:
        raise ValueError("nothing to merge")
    out = PeriodProfile(first=min(p.first for p in profiles), last=max(p.last for p in profiles))
    for p in profiles:
        for name in ("days", "covered_days", "events", "plays", "listened_ms", "unknown_duration", "active_days",
                     "unmatched_plays", "library_plays"):  # fmt: skip
            setattr(out, name, getattr(out, name) + getattr(p, name))
        out.hidden = max(out.hidden, p.hidden)
        if p.discoveries is not None:
            out.discoveries = (out.discoveries or 0) + p.discoveries
        for dimension, dist in p.distributions.items():
            out.distributions.setdefault(dimension, Distribution(dimension)).add(dist)
        if p.features is not None:
            if out.features is None:
                out.features = Features()
            out.features.add(p.features)
        for key, row in p.rows.items():
            if key in out.rows:
                merged = RecordingRow(row.key, row.track_id, row.external_recording_id)
                merged.merge(out.rows[key])
                merged.merge(row)
                out.rows[key] = merged
            else:
                out.rows[key] = row
    states = {p.coverage_state for p in profiles}
    out.coverage_state = states.pop() if len(states) == 1 else "partial"
    return out


# --- distances (listening eras) -------------------------------------------------------------------------------------


def jensen_shannon(p: Mapping[str, float], q: Mapping[str, float]) -> float:
    """Jensen-Shannon divergence (base 2, 0 = the same, 1 = nothing in common) of two distributions given as
    weights per value (normalized here)."""
    sp, sq = sum(p.values()), sum(q.values())
    if sp <= 0 or sq <= 0:
        return 0.0 if sp <= 0 and sq <= 0 else 1.0
    total = 0.0
    for key in set(p) | set(q):
        a, b = p.get(key, 0.0) / sp, q.get(key, 0.0) / sq
        m = (a + b) / 2
        if a > 0:
            total += 0.5 * a * math.log2(a / m)
        if b > 0:
            total += 0.5 * b * math.log2(b / m)
    return max(0.0, min(1.0, total))


# The era signals (registry.ERA_SIGNALS) and how much each weighs in a change score.
SIGNAL_DIMENSIONS = {"top_artists": "artists", "genres": "genres", "release_decades": "decades",
                     "version_types": "version_types", "release_types": "release_types", "languages": "languages",
                     "moods": "moods"}  # fmt: skip
WEIGHTS: dict[str, float] = {"top_artists": 0.2, "genres": 0.3, "release_decades": 0.1, "version_types": 0.1,
                             "release_types": 0.05, "languages": 0.05, "repeat_share": 0.04, "discovery_rate": 0.04,
                             "intensity": 0.02, "artist_diversity": 0.04, "moods": 0.03, "audio_features": 0.03}  # fmt: skip
MIN_KNOWN_SHARE = 0.2  # a distribution known for fewer of the plays than this isn't compared


@dataclass(frozen=True)
class SignalChange:
    """How far one signal moved between two profiles (0 to 1) and whether it rests on measured or estimated data."""

    signal: str
    distance: float
    basis: Basis

    def out(self) -> dict[str, Any]:
        return {"signal": self.signal, "distance": round(self.distance, 4), "basis": self.basis}


@dataclass(frozen=True)
class Change:
    """A weighted change score (0 to 1) over the signals both profiles have, with each signal's distance."""

    score: float
    signals: tuple[SignalChange, ...]

    def out(self, *, top: int | None = None) -> dict[str, Any]:
        ranked = sorted(self.signals, key=lambda s: (-s.distance * WEIGHTS.get(s.signal, 0), s.signal))
        return {"score": round(self.score, 4), "signals": [s.out() for s in ranked[:top]]}


def _relative(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    high = max(abs(a), abs(b))
    return abs(a - b) / high if high else 0.0


def _features_distance(a: Features | None, b: Features | None) -> float | None:
    if a is None or b is None or not a.known or not b.known:
        return None
    if (a.coverage or 0) < MIN_KNOWN_SHARE or (b.coverage or 0) < MIN_KNOWN_SHARE:
        return None
    parts = []
    for name in FEATURE_NAMES:
        va, vb = a.value(name), b.value(name)
        if va is None or vb is None:
            continue
        if name in ("energy", "danceability"):
            parts.append(min(1.0, abs(va - vb)))
        elif name == "loudness_lufs":
            parts.append(min(1.0, abs(va - vb) / 12.0))
        else:
            parts.append(min(1.0, _relative(va, vb) or 0.0))
    return sum(parts) / len(parts) if parts else None


def distance(a: PeriodProfile, b: PeriodProfile, *, weights: Mapping[str, float] | None = None) -> Change:
    """How different two profiles are: Jensen-Shannon for distributions (only where both know enough of their
    plays), relative or absolute differences for rates, the play-weighted feature averages for audio features; the
    score is the weighted mean over the signals both have (weights renormalized)."""
    w = WEIGHTS if weights is None else weights
    found: list[SignalChange] = []
    for signal, dimension in SIGNAL_DIMENSIONS.items():
        da, db_ = a.distributions.get(dimension), b.distributions.get(dimension)
        if da is None or db_ is None or not da.total or not db_.total:
            continue
        if (da.coverage or 0) < MIN_KNOWN_SHARE or (db_.coverage or 0) < MIN_KNOWN_SHARE:
            continue
        found.append(SignalChange(signal, jensen_shannon(da.counts, db_.counts), da.basis))
    scalars = {"repeat_share": (a.repeat_share, b.repeat_share, False),
               "discovery_rate": (a.discovery_rate, b.discovery_rate, False),
               "intensity": (a.intensity, b.intensity, True),
               "artist_diversity": (a.artist_diversity, b.artist_diversity, False)}  # fmt: skip
    for signal, (va, vb, relative) in scalars.items():
        if va is None or vb is None:
            continue
        found.append(SignalChange(signal, min(1.0, (_relative(va, vb) or 0.0) if relative else abs(va - vb)),
                                  "measured"))  # fmt: skip
    feature = _features_distance(a.features, b.features)
    if feature is not None:
        found.append(SignalChange("audio_features", feature, "estimated"))
    total = sum(w.get(s.signal, 0.0) for s in found)
    score = sum(w.get(s.signal, 0.0) * s.distance for s in found) / total if total else 0.0
    return Change(score, tuple(found))


# --- comparisons (taste evolution) ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class DimensionComparison:
    """One dimension over the compared periods: ``values`` per period, ``items`` (distributions: the union of each
    period's top values with their plays, shares and plays per covered day in every period), ``differences``
    between consecutive periods (labeled ``measured`` or ``estimated``) and ``trends`` across three or more periods
    (``inferred``)."""

    dimension: str
    kind: Literal["distribution", "scalar", "features", "recordings"]
    basis: Basis
    values: list[dict[str, Any]]
    items: list[dict[str, Any]] = field(default_factory=list)
    differences: list[dict[str, Any]] = field(default_factory=list)
    trends: list[dict[str, Any]] = field(default_factory=list)

    def out(self) -> dict[str, Any]:
        return {"dimension": self.dimension, "kind": self.kind, "basis": self.basis, "values": self.values,
                "items": self.items, "differences": self.differences, "trends": self.trends}  # fmt: skip


@dataclass(frozen=True)
class Comparison:
    """Profiles of 2 to 6 periods, each period's ``coverage.for_period`` answer and their comparison per dimension."""

    profiles: list[PeriodProfile]
    dimensions: dict[str, DimensionComparison]
    coverage: list[dict[str, Any]] = field(default_factory=list)


def _direction(values: Sequence[float | None], *, tolerance: float = 0.0) -> str | None:
    """``rising``/``falling`` when every step moves the same way (beyond ``tolerance``), ``steady`` when none moves;
    None when values are missing or mixed."""
    known = [v for v in values if v is not None]
    if len(values) < 3 or len(known) != len(values):
        return None
    steps = [b - a for a, b in itertools.pairwise(known)]
    if all(s > tolerance for s in steps):
        return "rising"
    if all(s < -tolerance for s in steps):
        return "falling"
    if all(abs(s) <= tolerance for s in steps):
        return "steady"
    return None


def _difference(a: float | None, b: float | None, basis: Basis) -> dict[str, Any]:
    change = (b - a) if a is not None and b is not None else None
    ratio = (b / a) if a and b is not None else None
    return {"change": round(change, 4) if change is not None else None,
            "ratio": round(ratio, 4) if ratio is not None else None, "basis": basis}  # fmt: skip


def _compare_distribution(dimension: str, profiles: Sequence[PeriodProfile], top: int) -> DimensionComparison:
    dists = [p.distributions.get(dimension) or Distribution(dimension) for p in profiles]
    basis = BASIS.get(dimension, "measured")
    chosen: list[str] = []
    for dist in dists:
        for key, _, _ in dist.top(top):
            if key not in chosen:
                chosen.append(key)
    shares = [d.shares() for d in dists]
    labels: dict[str, str | None] = {}
    for dist in dists:
        labels.update({k: v for k, v in dist.labels.items() if v is not None})
    entries: list[dict[str, Any]] = []
    for key in chosen:
        per = []
        for p, dist, share in zip(profiles, dists, shares, strict=True):
            plays = dist.counts.get(key, 0)
            per.append({"plays": plays, "share": round(share.get(key, 0.0), 4),
                        "per_day": round(plays / p.covered_days, 4) if p.covered_days else None})  # fmt: skip
        entries.append({"key": key, "label": labels.get(key), "values": per})
    entries.sort(key=lambda e: (-max(v["share"] for v in e["values"]), e["key"]))
    differences = []
    for i in range(len(dists) - 1):
        a, b = shares[i], shares[i + 1]
        moved = sorted(((k, b.get(k, 0.0) - a.get(k, 0.0)) for k in chosen), key=lambda kv: (-kv[1], kv[0]))
        both = bool(dists[i].total and dists[i + 1].total)
        differences.append({
            "from": i, "to": i + 1, "basis": basis,
            "distance": round(jensen_shannon(dists[i].counts, dists[i + 1].counts), 4) if both else None,
            "rising": [{"key": k, "change": round(c, 4)} for k, c in moved if c > 0][:3],
            "falling": [{"key": k, "change": round(c, 4)} for k, c in reversed(moved) if c < 0][:3],
        })  # fmt: skip
    trends = []
    if len(profiles) >= 3:
        for key in chosen:
            direction = _direction([s.get(key, 0.0) for s in shares], tolerance=0.01)
            if direction in ("rising", "falling"):
                trends.append({"key": key, "direction": direction, "basis": "inferred"})
    values = [{"plays": d.plays, "known": d.known, "coverage": d.coverage, "diversity": d.diversity,
               "values": len(d.counts)} for d in dists]  # fmt: skip
    return DimensionComparison(dimension, "distribution", basis, values, entries, differences, trends)


def _scalar_values(dimension: str, p: PeriodProfile) -> dict[str, float | None]:
    s = p.scalars()
    if dimension == "frequency":
        return {"plays_per_day": s["plays_per_day"], "minutes_per_day": s["minutes_per_day"],
                "active_share": s["active_share"], "unknown_duration": float(p.unknown_duration)}  # fmt: skip
    if dimension == "artist_diversity":
        return {"artist_diversity": s["artist_diversity"]}
    return {"discovery_rate": s["discovery_rate"], "discoveries": float(p.discoveries)
            if p.discoveries is not None else None}  # fmt: skip


def _compare_scalar(dimension: str, profiles: Sequence[PeriodProfile]) -> DimensionComparison:
    values = [_scalar_values(dimension, p) for p in profiles]
    main = {"frequency": "plays_per_day", "artist_diversity": "artist_diversity",
            "discovery_rate": "discovery_rate"}[dimension]  # fmt: skip
    differences = [{"from": i, "to": i + 1, **_difference(values[i][main], values[i + 1][main], "measured")}
                   for i in range(len(values) - 1)]  # fmt: skip
    trends = []
    direction = _direction([v[main] for v in values], tolerance=0.0)
    if direction is not None:
        trends.append({"key": main, "direction": direction, "basis": "inferred"})
    return DimensionComparison(dimension, "scalar", "measured", values, [], differences, trends)


def _compare_features(profiles: Sequence[PeriodProfile]) -> DimensionComparison:
    values = [(p.features or Features()).out() for p in profiles]
    differences = []
    for i in range(len(values) - 1):
        differences.append({"from": i, "to": i + 1, "basis": "estimated",
                            **{n: _difference(values[i][n], values[i + 1][n], "estimated")["change"]
                               for n in FEATURE_NAMES}})  # fmt: skip
    trends = []
    if len(profiles) >= 3:
        for name in FEATURE_NAMES:
            direction = _direction([v[name] for v in values], tolerance=0.0)
            if direction in ("rising", "falling"):
                trends.append({"key": name, "direction": direction, "basis": "inferred"})
    return DimensionComparison("audio_features", "features", "estimated", values, [], differences, trends)


def _compare_recordings(db: Session, user: User, profiles: Sequence[PeriodProfile], top: int
                        ) -> DimensionComparison:  # fmt: skip
    chosen: list[RecordingRow] = []
    seen: set[str] = set()
    for p in profiles:
        for row in p.top_rows(top + 10):  # spare rows for hidden ones
            if row.key not in seen:
                seen.add(row.key)
                chosen.append(row)
    resolved = items.resolve(db, user, [
        items.Row(r.key, evidence={"kinds": ["played"]}, title=r.title, artist=r.artist, album=r.album)
        for r in chosen
    ])  # fmt: skip
    entries = []
    for item in resolved.items:
        per = []
        for p in profiles:
            played = p.rows.get(item.key)
            total = p.plays_counted_in_rows
            plays = played.plays if played is not None else 0
            per.append({"plays": plays, "share": round(plays / total, 4) if total else 0.0,
                        "per_day": round(plays / p.covered_days, 4) if p.covered_days else None})  # fmt: skip
        entries.append({**item.out(), "values": per})
    entries.sort(key=lambda e: (-max(v["share"] for v in e["values"]), e["key"]))
    entries = entries[: top * len(profiles)]
    trends = []
    if len(profiles) >= 3:
        for e in entries:
            direction = _direction([v["share"] for v in e["values"]], tolerance=0.001)
            if direction in ("rising", "falling"):
                trends.append({"key": e["key"], "direction": direction, "basis": "inferred"})
    values = [
        {"plays": p.plays_counted_in_rows, "recordings": p.recordings, "hidden": p.hidden} for p in profiles
    ]
    return DimensionComparison("recordings", "recordings", "measured", values, entries, [], trends)


def compare_profiles(db: Session, user: User, profiles: Sequence[PeriodProfile],
                     dimensions: Sequence[str] | None = None, *, top: int = 10) -> dict[str, DimensionComparison]:  # fmt: skip
    """Compare profiles (in the given order) on ``dimensions`` (default :data:`DIMENSIONS`)."""
    out: dict[str, DimensionComparison] = {}
    for dimension in dimensions or DIMENSIONS:
        if dimension in SCALARS:
            out[dimension] = _compare_scalar(dimension, profiles)
        elif dimension == "audio_features":
            out[dimension] = _compare_features(profiles)
        elif dimension == "recordings":
            out[dimension] = _compare_recordings(db, user, profiles, top)
        elif dimension in DISTRIBUTIONS:
            out[dimension] = _compare_distribution(dimension, profiles, top)
        else:
            raise ValueError(f"unknown comparison dimension {dimension!r}")
    return out


def _needs(dimensions: Sequence[str]) -> set[str]:
    """The profile parts a comparison on ``dimensions`` needs."""
    wanted = {d for d in dimensions if d in DISTRIBUTIONS}
    if "artist_diversity" in dimensions:
        wanted.add("artists")
    if "audio_features" in dimensions:
        wanted.add("audio_features")
    return wanted


def comparison(db: Session, user: User, periods: Sequence[Period], dimensions: Sequence[str] | None = None, *,
               top: int = 10, sc: HistoryScope | None = None) -> Comparison:  # fmt: skip
    """Profiles of ``periods`` and their comparison (uncached; ``compare.compare`` caches it as JSON)."""
    from sonara.services.timemachine import coverage

    sc = sc or history.scope(db, user)
    dims = list(dimensions or DIMENSIONS)
    catalog = Catalog(db)
    needs = _needs(dims)
    covs = [coverage.for_period(db, sc, p) for p in periods]
    profiles = [profile(db, user, sc, p.start_day, p.end_day, dimensions=needs, catalog=catalog, cov=cov,
                        discoveries="discovery_rate" in dims, top=top)
                for p, cov in zip(periods, covs, strict=True)]  # fmt: skip
    return Comparison(profiles, compare_profiles(db, user, profiles, dims, top=top), covs)


# --- small typed reads for a future Insights ------------------------------------------------------------------------


@dataclass(frozen=True)
class Rate:
    """``count`` out of ``plays`` (``rate`` None without plays)."""

    count: int
    plays: int

    @property
    def rate(self) -> float | None:
        return self.count / self.plays if self.plays else None


def period_profile(db: Session, user: User, period: Period, *, dimensions: Iterable[str] | None = None,
                   top: int | None = 10) -> PeriodProfile:  # fmt: skip
    """:func:`profile` of a resolved period for ``user`` (their own scope and the period's coverage)."""
    from sonara.services.timemachine import coverage

    sc = history.scope(db, user)
    return profile(db, user, sc, period.start_day, period.end_day, dimensions=dimensions,
                   cov=coverage.for_period(db, sc, period), top=top)  # fmt: skip


def distribution(
    db: Session, user: User, period: Period, dimension: str, *, limit: int | None = 20
) -> Distribution:
    """One distribution of a period (labels for the top ``limit`` values)."""
    if dimension not in DISTRIBUTIONS:
        raise ValueError(f"unknown distribution {dimension!r}")
    return period_profile(db, user, period, dimensions=[dimension], top=limit).distributions[dimension]


def diversity(db: Session, user: User, period: Period) -> float | None:
    """Artist diversity of a period (normalized Shannon entropy of artist plays; None without library plays)."""
    return period_profile(db, user, period, dimensions=["artists"], top=0).artist_diversity


def discovery_rate(db: Session, user: User, period: Period) -> Rate:
    """First known listens in a period out of its plays."""
    prof = period_profile(db, user, period, dimensions=[], top=0)
    return Rate(prof.discoveries or 0, prof.plays)
