"""Making one person's :class:`TasteProfile` (decisions §6.1, audit-taste §2.9). Only ``profile.py`` calls :func:`build`,
in a ``profile`` job and inside the person's own scope (``jobs.as_person``).

**What is read.** Plays through Time Machine's ``history`` readers: the imported history the person lets recommendations
use, without what they excluded from their Time Machine. Once Time Machine has counted their history, all of it is read;
otherwise (it's off, or still counting) the last 12 months, from raw events. ``now`` (the last 45 days) is always read event
by event, because only events say whether a play was finished or came twice in a row. Opinions: favorites, ratings, "not
for me", what they told Discover, their interests and version preferences. Nobody else's listening is read anywhere.

**What is left out.** Plays of private sessions (unless the variant has them): events by their time, counts by
``private_sessions.plays``. Artists hidden on the public profile, with their tracks. Tracks the person may not see.

**Comparable for a million plays and for sixty.** Shares are parts of one's own plays, one recording counts for at most a
tenth of a window, and how strongly a track was played is measured against what is usual for that person, with a floor: one
play in a nearly empty history isn't "a lot". How much a profile can say at all is its ``confidence``.
"""

from __future__ import annotations

import bisect
import gc
import math
import re
import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    AudioFeatures,
    DiscoveryFeedback,
    ExternalRecording,
    Favorite,
    ListeningEvent,
    Mood,
    PrivateSession,
    PublicProfile,
    RecommendationHide,
    Track,
    TrackArtist,
    User,
    UserDiscoveryPreferences,
    UserRating,
    UserTrackStatistics,
)
from sonara.services import imported_history, private_sessions, statistics
from sonara.services.blend.taste.document import (
    NOW_DAYS,
    YEAR_DAYS,
    Basis,
    Discovered,
    Forgotten,
    Habits,
    Said,
    Source,
    TasteProfile,
    TrackAffinity,
    VersionTaste,
    Window,
)
from sonara.services.library.text import fold, split_artists
from sonara.services.metadata.genres import GenreIndex, genre_key
from sonara.services.timemachine import analytics, forgotten, history, keys
from sonara.services.timemachine import config as tm_config
from sonara.services.timemachine import preferences as tm_preferences
from sonara.services.timemachine.history import HistoryScope, RecordingRow, SourceFilter

__all__ = [
    "Catalog",
    "Known",
    "Mix",
    "Reading",
    "artists_named",
    "build",
    "decade_of",
    "from_modules",
    "language_of",
    "reading",
]

Given = dict[str, dict[str, float]]  # {dimension: {value: share}}
GIVEN = 6.0  # what a module knows about someone's dimension counts as much as two interests they entered
TRACK_CAP = 0.1  # of a window's plays, for one recording
USUAL_AT_LEAST = {"now": 4.0, "year": 8.0, "earlier": 10.0}  # plays that count as "a lot" in a small history
MAX_READ = 6_000  # recordings per window whose genres and artists are looked up (the most played): the shares are of these
MAX_REFERENCES = 5_000  # recordings outside the library, all windows together
MAX_CONSIDERED = 2_000  # affinities looked at more closely (the document keeps 1,500)
MEASURED_PLAYS = 20  # for habits
TRACK_MEASURED = 3  # plays of one track before "finished" and "repeated" mean something
LATELY_DAYS = 90
KNOWN_BEFORE_DAYS = 30  # "new to them" needs some listening before it
DISCOVERED_PLAYS = 3
FORGOTTEN_PLAYS = 10
FORGOTTEN_NEEDS_PLAYS = 20  # plays in the last 12 months, or the person just didn't listen here
ORIGINAL = "original"
MAX_SAID_ENTITIES = 300  # liked artists and albums whose tracks tell genres
TRACKS_OF_ONE = 10
_PERIOD = re.compile(r"^(\d{4})(?:s|\s*[-\u2013]\s*(\d{4}))?$")


# --- what may be read -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """What one person's profile reads: their history scope with the sources recommendations may use, and the first day
    (``floor``, None: everything)."""

    sc: HistoryScope
    source: Source
    floor: date | None
    time_machine: bool  # on, for the server and for them
    warnings: tuple[str, ...] = ()

    @property
    def year_start(self) -> date:
        return self.sc.today - timedelta(days=YEAR_DAYS)

    @property
    def now_start(self) -> date:
        return self.sc.today - timedelta(days=NOW_DAYS - 1)


def reading(
    db: Session,
    user: User,
    *,
    since: date | None = None,
    with_private: bool = False,
    now: datetime | None = None,
) -> Reading:
    """Where and how far back the person's plays are read. Writes nothing."""
    sc = history.scope(db, user, ensure=False, now=now)
    imported = imported_history.get(db, user)
    sources = SourceFilter(
        imported=imported.includes("recommendations"),
        excluded=frozenset(str(i) for i in imported.excluded_source_ids),
    )
    sc = replace(sc, sources=sources)
    on = tm_config.enabled(db) and tm_preferences.enabled_for(db, user)
    if not on:
        sc = replace(sc, complete_through=None, dirty=frozenset())
    counted = on and sc.complete_through is not None
    limit = None if counted else sc.today - timedelta(days=YEAR_DAYS)
    warnings: list[str] = []
    if limit is not None and (since is None or since < limit):
        bounds = history.first_last(db, sc)
        if bounds is not None and bounds[0] < limit:
            warnings.append("history_counting" if on else "time_machine_off")
    if not user.history_enabled:
        warnings.append("history_paused")
    if not with_private and _unrecorded_private(db, user.id):
        warnings.append("private_plays_unknown")
    floor = limit if since is None else since if limit is None else max(since, limit)
    return Reading(sc, "time_machine" if counted else "recent_plays", floor, on, tuple(warnings))


def _unrecorded_private(db: Session, user_id: uuid.UUID) -> bool:
    """Whether the person is known to have listened privately before Sonara kept the windows (1.14): their profile still
    tells when a session ended, and no window covers it."""
    until = db.scalar(select(PublicProfile.private_until).where(PublicProfile.user_id == user_id))
    if until is None:
        return False
    recorded = exists().where(
        PrivateSession.user_id == user_id, PrivateSession.started_at <= until, PrivateSession.ends_at >= until
    )
    played = exists().where(
        ListeningEvent.user_id == user_id,
        ListeningEvent.origin.is_(None),
        ListeningEvent.started_at < until,
    )
    return bool(db.scalar(select(~recorded & played)))


# --- plays ----------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Row:
    """One recording in one window."""

    plays: int = 0
    skipped: int = 0
    events: int = 0
    listened_ms: int = 0
    measured: int = 0  # plays whose length is known (an import without lengths can't say "finished")
    completed: int = 0
    repeated: int = 0  # plays right after another one of it
    first_on: date | None = None
    last_on: date | None = None
    imported: bool = False

    def seen(self, first: date | None, last: date | None) -> None:
        if first is not None and (self.first_on is None or first < self.first_on):
            self.first_on = first
        if last is not None and (self.last_on is None or last > self.last_on):
            self.last_on = last

    def plus(self, other: _Row) -> _Row:
        """Both together, as a new one."""
        out = _Row(
            self.plays + other.plays, self.skipped + other.skipped, self.events + other.events,
            self.listened_ms + other.listened_ms, self.measured + other.measured, self.completed + other.completed,
            self.repeated + other.repeated, self.first_on, self.last_on, self.imported or other.imported,
        )  # fmt: skip
        out.seen(other.first_on, other.last_on)
        return out

    @property
    def felt(self) -> float:
        """Plays, less for a recording that is skipped about as often as it is played."""
        return self.plays * self.plays / (self.plays + self.skipped) if self.plays > 0 else 0.0


Rows = dict[str, _Row]
_DAY = ("events", "plays", "completed", "skipped", "unknown_duration")


@dataclass
class _Plays:
    """The person's plays per window, private ones already taken out."""

    windows: dict[str, Rows] = field(default_factory=lambda: {"now": {}, "year": {}, "earlier": {}})
    artists: dict[str, str] = field(default_factory=dict)  # the artist text of unmatched plays (``s:`` keys)
    private_days: dict[str, set[date]] = field(default_factory=dict)
    days: dict[tuple[date, str], list[int]] = field(default_factory=dict)  # (day, source) → _DAY
    ids: dict[str, uuid.UUID] = field(default_factory=dict)  # key → track, as far as it was read along

    def track_id(self, key: str) -> uuid.UUID | None:
        return self.ids.get(key) or keys.track_id(key)

    def together(self, *names: str) -> Rows:
        """Several windows as one. Rows of a recording that is in one window only are that window's own: don't change
        them."""
        out: Rows = {}
        for name in names:
            for key, row in self.windows[name].items():
                have = out.get(key)
                out[key] = row if have is None else have.plus(row)
        return out


def _on(at: datetime | None, tz: str) -> date | None:
    """The local day of a first or last play. Plays known only by their day are stored at midnight UTC."""
    if at is None:
        return None
    only_day = not at.second and not at.microsecond and at.astimezone(UTC).time() == time(0)
    return history.local_day(at, "day" if only_day else None, tz)


def _read(db: Session, user: User, rd: Reading, *, with_private: bool) -> _Plays:
    out = _Plays()
    _read_now(db, user, rd, out, with_private=with_private)
    spans = (
        ("year", rd.year_start, rd.now_start - timedelta(days=1)),
        ("earlier", _first_day(db, rd), rd.year_start - timedelta(days=1)),
    )
    for name, first, last in spans:
        if first is not None and rd.floor is not None:
            first = max(first, rd.floor)
        if first is None or last < first:
            continue
        for r in history.recordings(db, rd.sc, first, last):
            out.windows[name][r.key] = _Row(
                r.plays, r.skipped, r.events, r.listened_ms, first_on=_on(r.first_at, rd.sc.tz),
                last_on=_on(r.last_at, rd.sc.tz), imported=bool(r.sources - {keys.NATIVE}),
            )  # fmt: skip
            if r.track_id is not None:
                out.ids[r.key] = r.track_id
            elif r.key.startswith("s:") and r.artist:
                out.artists[r.key] = r.artist
    first = rd.year_start if rd.floor is None else max(rd.year_start, rd.floor)
    for day in history.days(db, rd.sc, first, rd.sc.today):
        out.days[(day.day, day.source_key)] = [getattr(day, name) for name in _DAY]
    if not with_private and private_sessions.any_between(db, user.id, rd.floor, rd.sc.today):
        _take_out_private(db, user, rd, out)
    _library_keys(db, out)
    return out


def _first_day(db: Session, rd: Reading) -> date | None:
    """The first day there is any listening, or the start of its month when that is counted already."""
    bounds = history.first_last(db, rd.sc)
    if bounds is None:
        return None
    month = bounds[0].replace(day=1)
    return month if rd.sc.day_rollup(month) else bounds[0]


def _running_max(values: Iterable[datetime]) -> Iterator[datetime]:
    top: datetime | None = None
    for value in values:
        top = value if top is None or value > top else top
        yield top


def _read_now(db: Session, user: User, rd: Reading, out: _Plays, *, with_private: bool) -> None:
    first = rd.now_start if rd.floor is None else max(rd.now_start, rd.floor)
    starts: list[datetime] = []
    ends: list[datetime] = []  # the latest end of any session that started by then (sessions may overlap)
    if not with_private:
        sessions = db.execute(
            select(PrivateSession.started_at, PrivateSession.ends_at)
            .where(
                PrivateSession.user_id == user.id,
                PrivateSession.ends_at > history.event_bounds(first, first)[0],
            )
            .order_by(PrivateSession.started_at)
        ).all()
        starts, ends = [s[0] for s in sessions], list(_running_max(s[1] for s in sessions))
    rows = out.windows["now"]
    before: str | None = None
    for e in history.day_events(db, rd.sc, first, rd.sc.today):
        at = bisect.bisect_right(starts, e.started_at) - 1
        if at >= 0 and ends[at] > e.started_at:
            before = None
            continue
        row = rows.setdefault(e.key, _Row())
        row.events += 1
        row.listened_ms += e.played_ms
        row.skipped += e.skipped
        if e.counted:
            row.plays += 1
            row.repeated += before == e.key
            if e.duration_known:
                row.measured += 1
                row.completed += e.completed
            row.seen(e.local_day, e.local_day)
            row.imported = row.imported or e.source_key != keys.NATIVE
        if e.key.startswith("s:") and e.artist_snapshot:
            out.artists[e.key] = e.artist_snapshot
        before = e.key


def _take_out_private(db: Session, user: User, rd: Reading, out: _Plays) -> None:
    """Counts hold plays from private sessions too: subtract them, and find the first and last day again of every
    recording that was also played privately."""
    sc = rd.sc
    touched: set[tuple[str, str]] = set()
    for p in private_sessions.plays(db, user.id, sc.tz, rd.floor, sc.today):
        if (
            not sc.sources.allows(p.source)
            or sc.exclusions.excludes_key(p.key)
            or sc.exclusions.excludes_day(p.day)
        ):
            continue  # wasn't counted
        day = out.days.get((p.day, p.source))
        if day is not None:
            for n, name in enumerate(_DAY[:-1]):
                day[n] = max(0, day[n] - getattr(p, name))
        if p.day >= rd.now_start:
            continue  # ``now`` was read without them
        window = "year" if p.day >= rd.year_start else "earlier"
        row = out.windows[window].get(p.key)
        if row is None:
            continue
        for name in ("plays", "skipped", "events", "listened_ms"):
            setattr(row, name, max(0, getattr(row, name) - getattr(p, name)))
        touched.add((window, p.key))
        out.private_days.setdefault(p.key, set()).add(p.day)
    for window, key in touched:
        if out.windows[window][key].plays <= 0:
            del out.windows[window][key]
    left = {(window, key) for window, key in touched if key in out.windows[window]}
    edges = _edges(db, user, rd, {key for _, key in left})
    now, year, earlier = (out.windows[w] for w in ("now", "year", "earlier"))
    for window, key in left:
        row, private = out.windows[window][key], out.private_days[key]
        first, last = edges.get(key, (None, None))
        if row.first_on in private:  # (None here is fine: an earlier window knows it)
            row.first_on = first if window == "earlier" or key not in earlier else None
        if row.last_on in private:
            row.last_on = None if key in now or (window == "earlier" and key in year) else last


def _edges(
    db: Session, user: User, rd: Reading, wanted: set[str]
) -> dict[str, tuple[date | None, date | None]]:
    """First and last counted play outside private sessions (library tracks only; for others it stays unknown)."""
    ids = [t for key in wanted if (t := keys.track_id(key)) is not None]
    if not ids:
        return {}
    e = ListeningEvent
    where = [
        *imported_history.mine(db, user, "recommendations"),
        e.counted.is_(True),
        in_values(e.track_id, ids),
        private_sessions.exclude(),
    ]
    if rd.floor is not None:
        where.append(e.started_at >= history.event_bounds(rd.floor, rd.floor)[0])

    def day(at: datetime) -> date | None:
        found = _on(at, rd.sc.tz)
        return None if found is None or rd.sc.exclusions.excludes_day(found) else found

    return {
        f"t:{track_id}": (day(first), day(last))
        for track_id, first, last in db.execute(
            select(e.track_id, func.min(e.started_at), func.max(e.started_at))
            .where(*where)
            .group_by(e.track_id)
        )
    }


def _library_keys(db: Session, out: _Plays) -> None:
    """Plays of a recording from outside the library that has arrived since count for the library's track."""
    refs = {x for rows in out.windows.values() for k in rows if (x := keys.external_id(k)) is not None}
    if not refs:
        return
    e = ExternalRecording
    for ref, track_id in db.execute(
        select(e.id, e.local_track_id).where(in_values(e.id, list(refs)), e.local_track_id.is_not(None))
    ).all():
        for rows in out.windows.values():
            row = rows.pop(f"x:{ref}", None)
            if row is not None:
                have = rows.get(f"t:{track_id}")
                rows[f"t:{track_id}"] = row if have is None else have.plus(row)


# --- what is known about recordings ---------------------------------------------------------------------------------


@dataclass(slots=True)
class Known:
    """What the library says about one recording, as values of the document's dimensions."""

    artists: list[str] = field(default_factory=list)
    albums: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    subgenres: list[str] = field(default_factory=list)
    decades: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    moods: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    version_types: list[str] = field(default_factory=list)
    sound: dict[str, float] = field(default_factory=dict)

    def of(self, dimension: str) -> list[str]:
        value: list[str] = getattr(self, dimension)
        return value


DIMENSIONS = (
    "artists",
    "albums",
    "genres",
    "subgenres",
    "decades",
    "languages",
    "moods",
    "keys",
    "version_types",
)
_ABOUT = ("genres", "subgenres", "decades", "languages", "moods", "keys")
_FROM_MODULES = ("artists", "genres", "decades", "languages", "moods")
_SOUND = ("bpm", "energy", "danceability", "loudness")


def decade_of(year: int | None) -> str | None:
    return str(year // 10 * 10) if year and 1000 <= year <= 9999 else None


def language_of(value: str) -> str | None:
    """A language's code in small letters (``en``), whatever was typed ("English")."""
    from sonara.services.metadata.categories import normalize_language

    code = normalize_language(value)
    return code.lower() if code is not None else None


def artists_named(db: Session, names: Iterable[str]) -> dict[str, uuid.UUID]:
    """``{folded name: artist id}`` of the library's artists with exactly these names (none when two share it)."""
    table = Artist.__table__
    wanted = [n for n in dict.fromkeys(fold(name) for name in names) if n]
    found: dict[str, list[uuid.UUID]] = defaultdict(list)
    if wanted:
        for name, artist_id in db.execute(
            select(table.c.name_normalized, table.c.id).where(in_values(table.c.name_normalized, wanted))
        ):
            found[name].append(artist_id)
    return {name: ids[0] for name, ids in found.items() if len(ids) == 1}


def _found(artists: Mapping[str, uuid.UUID], names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(str(a) for n in names if (a := artists.get(fold(n))) is not None))


class Catalog:
    """Facts about recordings as :class:`Known`, each read once. Genres are split into top-level ones and the subgenres
    below them."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.index = GenreIndex.load(db)
        self._facts = analytics.Catalog(db)
        self._known: dict[uuid.UUID, Known] = {}
        self._roots: dict[uuid.UUID, uuid.UUID] = {}
        self._split: dict[frozenset[uuid.UUID], tuple[list[str], list[str]]] = {}
        self._moods: dict[uuid.UUID, str] | None = None

    def root(self, genre_id: uuid.UUID) -> uuid.UUID:
        """The top-level genre above this one (itself when it is one)."""
        if genre_id not in self._roots:
            top, seen = genre_id, {genre_id}
            while (parent := self.index.parents.get(top)) is not None and parent not in seen:
                seen.add(parent)
                top = parent
            self._roots[genre_id] = top
        return self._roots[genre_id]

    def genres(self, ids: Iterable[uuid.UUID]) -> tuple[list[str], list[str]]:
        """``(top-level genres, subgenres)`` of a recording's genres."""
        found = frozenset(ids)
        if found not in self._split:  # (many recordings have the same)
            self._split[found] = (
                sorted({str(self.root(g)) for g in found}),
                sorted({str(g) for g in found if self.root(g) != g}),
            )
        return self._split[found]

    def mood(self, mood_id: uuid.UUID) -> str | None:
        """The slug of a mood (None for listening activities, such as "driving")."""
        if self._moods is None:
            rows = self.db.execute(select(Mood.id, Mood.slug).where(Mood.kind == "mood"))
            self._moods = dict(rows.all())
        return self._moods.get(mood_id)

    def genre_named(self, name: str) -> uuid.UUID | None:
        return self.index.keys.get(genre_key(name))

    def tracks(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Known]:
        """Library tracks (ones that no longer exist are left out)."""
        wanted = list(dict.fromkeys(ids))
        missing = [t for t in wanted if t not in self._known]
        if missing:
            facts = self._facts.facts(missing)
            camelot = self._camelot(list(facts))
            for track_id, f in facts.items():
                tops, subs = self.genres(f.genres)
                decade = decade_of(f.year)
                self._known[track_id] = Known(
                    artists=[str(a) for a in f.artists], albums=[str(f.album_id)] if f.album_id else [], genres=tops,
                    subgenres=subs, decades=[decade] if decade else [], languages=list(f.languages),
                    moods=[m for i in f.moods if (m := self.mood(i)) is not None], keys=camelot.get(track_id, []),
                    version_types=list(f.version_types) or [ORIGINAL],
                    sound={name: float(value) for name, value in zip(_SOUND, f.features or (), strict=False)
                           if value is not None and not (name == "bpm" and value <= 0)},
                )  # fmt: skip
        return {t: self._known[t] for t in wanted if t in self._known}

    def _camelot(self, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
        table = Track.__table__
        out: dict[uuid.UUID, list[str]] = {}
        for start in range(0, len(ids), 5000):
            for track_id, key in self.db.execute(
                select(table.c.id, AudioFeatures.camelot)
                .join(AudioFeatures, AudioFeatures.audio_file_id == table.c.primary_audio_file_id)
                .where(
                    in_values(table.c.id, ids[start : start + 5000]),
                    AudioFeatures.status == "ok",
                    AudioFeatures.camelot.is_not(None),
                )
            ):
                out[track_id] = [key]
        return out

    def references(self, ids: Sequence[uuid.UUID], named: Mapping[str, str]) -> dict[str, Known]:
        """Recordings from outside the library, as far as their names lead to artists and genres of the library: ``ids``
        of reference recordings, ``named``: the keys of unmatched plays with their artist text."""
        e = ExternalRecording
        rows = (
            self.db.execute(
                select(e.id, e.artists, e.genres, e.release_year).where(in_values(e.id, list(ids)))
            ).all()
            if ids
            else []
        )
        split = {key: split_artists(text) for key, text in named.items()}
        names = [n for row in rows for n in row.artists or []] + [n for v in split.values() for n in v]
        artists = artists_named(self.db, names)
        out: dict[str, Known] = {}
        for row in rows:
            tops, subs = self.genres(g for n in row.genres or [] if (g := self.genre_named(n)) is not None)
            decade = decade_of(row.release_year)
            out[f"x:{row.id}"] = Known(
                artists=_found(artists, row.artists or []), genres=tops, subgenres=subs,
                decades=[decade] if decade else [],
            )  # fmt: skip
        for key, values in split.items():
            out[key] = Known(artists=_found(artists, values))
        return out


# --- what was said --------------------------------------------------------------------------------------------------


@dataclass
class _Opinions:
    likes: Said = field(default_factory=Said)
    dislikes: Said = field(default_factory=Said)
    liked: set[str] = field(default_factory=set)  # recordings with a like (a good rating is one of its own)
    ratings: dict[str, int] = field(default_factory=dict)  # 3 to 5
    artists: list[uuid.UUID] = field(default_factory=list)  # interests
    genres: list[uuid.UUID] = field(default_factory=list)
    decades: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)


_LIKING = ("like", "more")
_DISLIKING = ("dislike", "not_interested", "hide", "less")
_Ordered = dict[str, dict[str, None]]


def _opinions(db: Session, user: User, catalog: Catalog) -> _Opinions:
    """Everything the person said about music, the latest first. What they dislike is never among the likes."""
    out = _Opinions()
    likes: _Ordered = {kind: {} for kind in Said.KINDS}
    dislikes: _Ordered = {kind: {} for kind in Said.KINDS}
    for kind, entity_id in db.execute(
        select(Favorite.entity_type, Favorite.entity_id)
        .where(Favorite.user_id == user.id, Favorite.entity_type.in_(("track", "album", "artist")))
        .order_by(Favorite.created_at.desc(), Favorite.entity_id)
    ):
        if kind == "track":
            out.liked.add(f"t:{entity_id}")
            likes["tracks"][f"t:{entity_id}"] = None
        else:
            likes[f"{kind}s"][str(entity_id)] = None
    for track_id, rating in db.execute(
        select(UserRating.track_id, UserRating.rating)
        .where(UserRating.user_id == user.id)
        .order_by(UserRating.updated_at.desc(), UserRating.track_id)
    ):
        key = f"t:{track_id}"
        if rating <= 2:
            dislikes["tracks"][key] = None
            continue
        out.ratings[key] = int(rating)
        if rating >= 4:
            likes["tracks"][key] = None
    for kind, entity_id in db.execute(
        select(RecommendationHide.entity_type, RecommendationHide.entity_id).where(
            RecommendationHide.user_id == user.id
        )
    ):
        if kind == "track":
            dislikes["tracks"][f"t:{entity_id}"] = None
        elif kind == "artist":
            dislikes["artists"][str(entity_id)] = None
    _discover(db, user, catalog, out, likes, dislikes)
    for kind in Said.KINDS:
        setattr(out.dislikes, kind, list(dislikes[kind]))
        setattr(out.likes, kind, [v for v in likes[kind] if v not in dislikes[kind]])
    out.liked -= dislikes["tracks"].keys()
    return out


def _discover(
    db: Session, user: User, catalog: Catalog, out: _Opinions, likes: _Ordered, dislikes: _Ordered
) -> None:
    """What they told Discover, and the interests they entered there."""
    f, e = DiscoveryFeedback, ExternalRecording
    rows = db.execute(
        select(f.subject, f.subject_key, f.action)
        .where(f.user_id == user.id, f.action.in_((*_LIKING, *_DISLIKING)))
        .order_by(f.created_at.desc())
    ).all()
    prefs = db.get(UserDiscoveryPreferences, user.id)
    interests: Mapping[str, Any] = (prefs.interests if prefs is not None else None) or {}

    def typed(name: str) -> list[str]:
        return [v for v in interests.get(name) or [] if isinstance(v, str) and v.strip()]

    names = [key for subject, key, _ in rows if subject == "artist"]
    artists = artists_named(db, [*names, *typed("artists")])
    recordings: dict[str, str] = {}
    asked = [uuid.UUID(key) for subject, key, _ in rows if subject == "recording" and _is_uuid(key)]
    if asked:
        for ref, track_id in db.execute(select(e.id, e.local_track_id).where(in_values(e.id, asked))):
            recordings[str(ref)] = f"t:{track_id}" if track_id is not None else f"x:{ref}"
    for subject, key, action in rows:
        target = likes if action in _LIKING else dislikes
        if subject == "recording":
            found = recordings.get(key)
            if found is not None:
                target["tracks"][found] = None
                if target is likes:
                    out.liked.add(found)
        elif subject == "artist":
            artist = artists.get(fold(key))
            if artist is not None:
                target["artists"][str(artist)] = None
        else:
            genre = catalog.genre_named(key)
            if genre is not None:
                target["genres"][str(genre)] = None
    out.artists = list(dict.fromkeys(a for n in typed("artists") if (a := artists.get(fold(n))) is not None))
    out.genres = list(dict.fromkeys(g for n in typed("genres") if (g := catalog.genre_named(n)) is not None))
    out.languages = list(dict.fromkeys(t for v in typed("languages") if (t := language_of(v)) is not None))
    decades: dict[str, None] = {}
    for period in typed("periods"):
        match = _PERIOD.match(period.strip())
        if match is not None:
            first = int(match[1])
            last = min(int(match[2] or first), first + 200)
            decades.update((str(d), None) for d in range(first // 10 * 10, last + 1, 10))
    out.decades = list(decades)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


# --- putting it together --------------------------------------------------------------------------------------------


@contextmanager
def _no_garbage_collection() -> Iterator[None]:
    """A hundred thousand recordings are a million small objects without cycles; looking for cycles among them again and
    again took a third of the time. What isn't needed anymore is still freed at once."""
    on = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if on:
            gc.enable()


def build(
    db: Session,
    user: User,
    *,
    since: date | None = None,
    with_private: bool = False,
    now: datetime | None = None,
    given: Mapping[str, Mapping[str, float]] | None = None,
) -> TasteProfile:
    """The person's profile. The caller is in their scope (``jobs.as_person``). ``given``: what modules know about them
    (:func:`from_modules`); it counts with what they said, never as plays, and adds no confidence."""
    with _no_garbage_collection():
        return _build(db, user, since=since, with_private=with_private, now=now, given=given or {})


def from_modules(answers: Iterable[Any]) -> Given:
    """The answers of ``extensions.for_person`` as one: each module counts the same, one that failed doesn't count."""
    out: Given = {}
    for answer in answers:
        for dimension, values in (answer.data or {}).items():
            if dimension in _FROM_MODULES:
                into = out.setdefault(dimension, {})
                for value, share in values.items():
                    into[value] = into.get(value, 0.0) + float(share)
    return out


def _build(
    db: Session, user: User, *, since: date | None, with_private: bool, now: datetime | None,
    given: Mapping[str, Mapping[str, float]],
) -> TasteProfile:  # fmt: skip
    rd = reading(db, user, since=since, with_private=with_private, now=now)
    catalog = Catalog(db)
    hidden = {
        str(i)
        for i in db.scalar(select(PublicProfile.hidden_artist_ids).where(PublicProfile.user_id == user.id))
        or ()
    }
    plays = _read(db, user, rd, with_private=with_private)
    opinions = _opinions(db, user, catalog)
    known, looked = _look_up(db, rd, catalog, plays, opinions, hidden)

    total, recent = plays.together("now", "year", "earlier"), plays.together("now", "year")
    first_on = min((r.first_on for r in total.values() if r.first_on is not None), default=None)
    last_on = max((r.last_on for r in total.values() if r.last_on is not None), default=None)
    counted = {name: sum(r.plays for r in rows.values()) for name, rows in plays.windows.items()}
    profile = TasteProfile(
        windows={name: _window(rows, known, looked) for name, rows in plays.windows.items()},
        chosen=_chosen(db, catalog, opinions, known, hidden, given),
        affinities=_affinities(db, plays, total, recent, opinions, known),
        likes=opinions.likes,
        dislikes=opinions.dislikes,
        versions=_versions(db, user),
        habits=_habits(rd, plays, recent, known, first_on),
        discovered=_discovered(db, user, rd, plays, total, first_on, set(opinions.dislikes.tracks)),
        forgotten=_forgotten(db, user, rd, plays, total, recent, set(opinions.dislikes.tracks)),
        basis=Basis(
            source=rd.source, plays=sum(counted.values()), plays_year=counted["now"] + counted["year"],
            likes=opinions.likes.count, first_on=first_on, last_on=last_on,
            imported=any(r.imported for r in total.values()), warnings=list(rd.warnings),
        ),
        since=since,
        with_private=with_private,
    )  # fmt: skip
    return profile.capped()


def _look_up(
    db: Session, rd: Reading, catalog: Catalog, plays: _Plays, opinions: _Opinions, hidden: set[str]
) -> tuple[dict[str, Known], set[str]]:
    """What the library knows about the recordings that count most in each window and about every liked one, and which
    recordings that is about: one that wasn't looked at says nothing, one that nothing is known about does. On the way
    everything that must not count is dropped from ``plays`` and ``opinions``: tracks that are gone or the person may not
    see, and everything by artists they hide on their public profile."""
    said = [*opinions.likes.tracks, *opinions.ratings]
    played = {k for rows in plays.windows.values() for k in rows}
    ids = {k: t for k in {*played, *said} if (t := plays.track_id(k)) is not None}
    visible = set(history.visible_rows(db, rd.sc, [RecordingRow(k, t, None) for k, t in ids.items()]).tracks)
    if hidden and visible:
        visible -= _credited_to(db, visible, hidden)

    strongest: set[str] = set()
    for rows in plays.windows.values():
        strongest.update(sorted(rows, key=lambda k: (-rows[k].plays, k))[:MAX_READ])
    wanted = {k: t for k in {*strongest, *said} if (t := ids.get(k)) is not None and t in visible}
    found = catalog.tracks(wanted.values())
    known = {k: found[t] for k, t in wanted.items() if t in found}
    outside = sorted(
        (k for k in {*strongest, *said} if k not in ids),
        key=lambda k: (-sum(rows[k].plays for rows in plays.windows.values() if k in rows), k),
    )[:MAX_REFERENCES]
    references = [x for k in outside if (x := keys.external_id(k)) is not None]
    named = {k: plays.artists[k] for k in outside if k in plays.artists}
    for key, facts in catalog.references(references, named).items():
        if hidden.isdisjoint(facts.artists):
            known[key] = facts
        else:
            for rows in plays.windows.values():
                rows.pop(key, None)

    for rows in plays.windows.values():
        for key in [k for k in rows if k in ids and ids[k] not in visible]:
            del rows[key]
    opinions.likes.tracks = [k for k in opinions.likes.tracks if k in known]
    opinions.liked &= set(opinions.likes.tracks)
    opinions.ratings = {k: r for k, r in opinions.ratings.items() if k in known}
    opinions.artists = [a for a in opinions.artists if str(a) not in hidden]
    for opinion in (opinions.likes, opinions.dislikes):
        opinion.artists = _existing(db, Artist.id, [a for a in opinion.artists if a not in hidden])
        opinion.albums = _existing(db, Album.id, opinion.albums)
    if hidden and opinions.likes.albums:
        theirs = db.scalars(
            select(Album.id).where(
                in_values(Album.id, [uuid.UUID(a) for a in opinions.likes.albums]),
                Album.album_artist_id.in_([uuid.UUID(a) for a in hidden]),
            )
        )
        gone = {str(i) for i in theirs}
        opinions.likes.albums = [a for a in opinions.likes.albums if a not in gone]
    return known, {*wanted, *outside}


def _credited_to(db: Session, track_ids: set[uuid.UUID], artists: set[str]) -> set[uuid.UUID]:
    """Which of these tracks are credited to one of these artists."""
    table = Track.__table__
    credited = statistics.credited_artists(
        select(table.c.id).where(in_values(table.c.id, sorted(track_ids, key=str)))
    )
    return set(
        db.scalars(
            select(credited.c.track_id).where(credited.c.artist_id.in_([uuid.UUID(a) for a in artists]))
        )
    )


def _existing(db: Session, column: Any, ids: list[str]) -> list[str]:
    """These ids in their order, without ones that are gone or the person may not see."""
    if not ids:
        return []
    found = {str(i) for i in db.scalars(select(column).where(in_values(column, [uuid.UUID(i) for i in ids])))}
    return [i for i in ids if i in found]


class Mix:
    """Weights per dimension and value, and how much of the weight has a value at all."""

    def __init__(self) -> None:
        self.weights: dict[str, dict[str, float]] = {d: defaultdict(float) for d in DIMENSIONS}
        self.known: dict[str, float] = dict.fromkeys(DIMENSIONS, 0.0)
        self.asked: dict[str, float] = dict.fromkeys(DIMENSIONS, 0.0)
        self.sound: dict[str, float] = defaultdict(float)
        self.sound_weight: dict[str, float] = defaultdict(float)
        self.analyzed = self.heard = 0.0

    def value(self, dimension: str, values: Sequence[str], weight: float) -> None:
        self.asked[dimension] += weight
        if values:
            self.known[dimension] += weight
            for value in values:
                self.weights[dimension][value] += weight / len(values)

    def add(self, facts: Known | None, weight: float, *, only: Sequence[str] = DIMENSIONS) -> None:
        for dimension in only:
            self.value(dimension, facts.of(dimension) if facts is not None else (), weight)
        self.heard += weight
        if facts is not None and facts.sound:
            self.analyzed += weight
            for name, value in facts.sound.items():
                self.sound[name] += value * weight
                self.sound_weight[name] += weight

    def into(self, window: Window) -> Window:
        for dimension, asked in self.asked.items():
            if asked > 0:
                window.put(dimension, self.weights[dimension], self.known[dimension] / asked)
        window.sound = {n: round(v / self.sound_weight[n], 4) for n, v in self.sound.items()}
        window.sound_known = round(self.analyzed / self.heard, 4) if self.heard > 0 else 0.0
        return window


def _window(rows: Rows, known: Mapping[str, Known], looked: Collection[str]) -> Window:
    plays = sum(r.plays for r in rows.values())
    window = Window(plays, sum(r.listened_ms for r in rows.values()), len(rows))
    if not plays:
        return window
    cap = max(1.0, plays * TRACK_CAP)
    mix = Mix()
    for key, row in rows.items():
        if key in looked:
            mix.add(known.get(key), min(float(row.plays), cap))
    return mix.into(window)


def _chosen(
    db: Session, catalog: Catalog, opinions: _Opinions, known: Mapping[str, Known], hidden: set[str],
    given: Mapping[str, Mapping[str, float]],
) -> Window:  # fmt: skip
    """Shares over what they said: liked and well-rated tracks, liked albums and artists (with the genres of some of
    their tracks), and interests."""
    mix = Mix()
    for key in opinions.likes.tracks:
        mix.add(known.get(key), 1.5 if opinions.ratings.get(key) == 5 else 1.0)
    albums = [uuid.UUID(a) for a in opinions.likes.albums]
    artists = [uuid.UUID(a) for a in opinions.likes.artists]
    table, credit = Track.__table__, TrackArtist.__table__
    of_album = _some_tracks(db, table.c.album_id, table.c.id, albums[:MAX_SAID_ENTITIES])
    of_artist = _some_tracks(db, credit.c.artist_id, credit.c.track_id, artists[:MAX_SAID_ENTITIES])
    facts = catalog.tracks([t for found in (of_album, of_artist) for ids in found.values() for t in ids])
    for album in albums:
        mix.value("albums", [str(album)], 2.0)
        tracks = [facts[t] for t in of_album.get(album, []) if t in facts]
        for one in tracks:
            mix.add(one, 2.0 / len(tracks), only=("artists", *_ABOUT))
    for artist in artists:
        mix.value("artists", [str(artist)], 3.0)
        tracks = [facts[t] for t in of_artist.get(artist, []) if t in facts]
        for one in tracks:
            mix.add(one, 1.5 / len(tracks), only=_ABOUT)
    for artist in opinions.artists:
        mix.value("artists", [str(artist)], 3.0)
    for genre in dict.fromkeys([*opinions.genres, *(uuid.UUID(g) for g in opinions.likes.genres)]):
        tops, subs = catalog.genres([genre])
        mix.value("genres", tops, 3.0)
        if subs:
            mix.value("subgenres", subs, 3.0)
    for decade in opinions.decades:
        mix.value("decades", [decade], 3.0)
    for language in opinions.languages:
        mix.value("languages", [language], 3.0)
    for dimension, shares in given.items():
        for value, share in shares.items():
            if dimension != "genres":
                mix.value(dimension, [value.lower() if dimension == "languages" else value], GIVEN * share)
            elif _is_uuid(value):
                tops, subs = catalog.genres([uuid.UUID(value)])
                mix.value("genres", tops, GIVEN * share)
                if subs:
                    mix.value("subgenres", subs, GIVEN * share)
    for a in hidden:  # (a liked album may hold tracks of an artist they hide)
        mix.weights["artists"].pop(a, None)
    return mix.into(Window())


def _some_tracks(
    db: Session, owner: Any, track: Any, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """A few tracks of each album or artist."""
    out: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    if ids:
        place = func.row_number().over(partition_by=owner, order_by=track).label("place")
        ranked = (
            select(owner.label("owner"), track.label("track"), place)
            .where(in_values(owner, list(ids)))
            .subquery()
        )
        for owner_id, track_id in db.execute(
            select(ranked.c.owner, ranked.c.track).where(ranked.c.place <= TRACKS_OF_ONE)
        ):
            out[owner_id].append(track_id)
    return out


def _usual(values: Iterable[float], at_least: float) -> float:
    """What "played a lot" means for this person: their 95th percentile, and never less than ``at_least``."""
    ordered = sorted(values)
    return max(at_least, ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]) if ordered else at_least


def _strengths(rows: Rows, at_least: float) -> dict[str, float]:
    """How strongly each recording was played, 0 to 1 against what is usual for the person."""
    usual = math.log1p(_usual((r.felt for r in rows.values()), at_least))
    return {k: min(1.0, math.log1p(r.felt) / usual) for k, r in rows.items()}


def _affinities(
    db: Session, plays: _Plays, total: Rows, recent: Rows, opinions: _Opinions, known: Mapping[str, Known]
) -> list[TrackAffinity]:
    strengths = {name: _strengths(rows, USUAL_AT_LEAST[name]) for name, rows in plays.windows.items()}
    not_for_me, disliked = set(opinions.dislikes.artists), set(opinions.dislikes.tracks)
    out: list[TrackAffinity] = []
    for key in {**total, **dict.fromkeys(opinions.liked), **opinions.ratings}:
        facts = known.get(key)
        if (
            facts is None
            or key.startswith("s:")
            or key in disliked
            or not not_for_me.isdisjoint(facts.artists)
        ):
            continue
        row, now = total.get(key) or _Row(), plays.windows["now"].get(key) or _Row()
        affinity = TrackAffinity(
            key=key, now=strengths["now"].get(key, 0.0), year=strengths["year"].get(key, 0.0),
            earlier=strengths["earlier"].get(key, 0.0), plays=row.plays,
            plays_year=recent[key].plays if key in recent else 0,
            completion=min(1.0, now.completed / now.measured) if now.measured >= TRACK_MEASURED else None,
            repeats=now.repeated / now.plays if now.plays >= TRACK_MEASURED else None,
            liked=key in opinions.liked, rating=opinions.ratings.get(key), first_on=row.first_on, last_on=row.last_on,
        )  # fmt: skip
        if affinity.score > 0:
            out.append(affinity)
    out = sorted(out, key=lambda a: (-a.score, a.key))[:MAX_CONSIDERED]
    works = statistics.confirmed_compositions(db, [t for a in out if (t := a.track_id) is not None])
    for affinity in out:
        found = works.get(affinity.track_id) if affinity.track_id is not None else None
        affinity.work_id = found[0] if found else None
    return out


def _versions(db: Session, user: User) -> VersionTaste:
    from sonara.services.versions import prefs

    found = prefs.load(db, user)
    return VersionTaste(found.mode, list(found.preferred_types), list(found.excluded_types), found.explicit)


def _habits(
    rd: Reading, plays: _Plays, year: Rows, known: Mapping[str, Known], first_on: date | None
) -> Habits:
    """Over the last 12 months. Finished plays and skips only from sources that know how long something was played (an
    import of bare plays would read as "never finishes anything"); what was new or played again only when earlier
    listening is known."""
    by_source: dict[str, list[int]] = defaultdict(lambda: [0] * len(_DAY))
    per_day: dict[date, int] = defaultdict(int)
    for (day, source), counts in plays.days.items():
        for n, value in enumerate(counts):
            by_source[source][n] += value
        per_day[day] += counts[1]
    events = counted = completed = skipped = 0
    for all_events, some, done, skips, unknown in by_source.values():
        if unknown * 2 < all_events:
            events, counted = events + all_events, counted + some
            completed, skipped = completed + done, skipped + skips
    out = Habits()
    if counted >= MEASURED_PLAYS:
        out.completion = round(min(1.0, completed / counted), 4)
        out.skips = round(min(1.0, skipped / events), 4)
    active = sum(1 for n in per_day.values() if n > 0)
    if active:
        out.plays_per_day = round(sum(per_day.values()) / active, 2)
    total = sum(r.plays for r in year.values())
    if total < MEASURED_PLAYS:
        return out
    if rd.floor is None:
        new = [k for k in year if k not in plays.windows["earlier"]]
        out.repeats = round(1 - len(new) / total, 4)
        if first_on is not None and first_on < rd.year_start - timedelta(days=KNOWN_BEFORE_DAYS):
            out.discovery = round(sum(year[k].plays for k in new) / total, 4)
    artists: dict[str, float] = defaultdict(float)
    for key, row in year.items():
        facts = known.get(key)
        for artist in facts.artists if facts is not None else ():
            artists[artist] += row.plays
    if artists:
        out.diversity = statistics.diversity([max(1, round(v)) for v in artists.values()])
    return out


def _discovered(
    db: Session,
    user: User,
    rd: Reading,
    plays: _Plays,
    total: Rows,
    first_on: date | None,
    disliked: set[str],
) -> list[Discovered]:
    """Played for the first time in the last 90 days, and again on another day. Only when there is listening before
    that: otherwise everything would be new."""
    if first_on is None:
        return []
    start = max(rd.sc.today - timedelta(days=LATELY_DAYS - 1), first_on + timedelta(days=KNOWN_BEFORE_DAYS))
    found: dict[str, tuple[date, _Row]] = {}
    for key, row in total.items():
        if key.startswith("s:") or key in disliked or key in plays.private_days:
            continue
        if row.plays >= DISCOVERED_PLAYS and row.first_on is not None and row.last_on is not None \
                and start <= row.first_on < row.last_on:  # fmt: skip
            found[key] = (row.first_on, row)
    if rd.floor is not None:  # older plays weren't read, but the track's totals tell whether there are any
        ids = [t for k in found if (t := keys.track_id(k)) is not None]
        counts: dict[uuid.UUID, int] = {}
        if ids:
            u = UserTrackStatistics
            counts = dict(
                db.execute(
                    select(u.track_id, u.play_count).where(u.user_id == user.id, in_values(u.track_id, ids))
                ).all()
            )
        found = {
            k: v
            for k, v in found.items()
            if (t := keys.track_id(k)) is not None and counts.get(t, 0) <= v[1].plays
        }
    usual = math.log1p(_usual((r.felt for r in total.values()), USUAL_AT_LEAST["year"]))
    return [
        Discovered(key, day, round(min(1.0, math.log1p(row.felt) / usual), 4))
        for key, (day, row) in found.items()
    ]


def _forgotten(
    db: Session, user: User, rd: Reading, plays: _Plays, total: Rows, recent: Rows, disliked: set[str]
) -> list[Forgotten]:
    """What they used to play a lot and haven't played for a year: Time Machine's own list when it has one (it knows what
    they dismissed, and where recent listening may be missing), else from the windows."""
    old = {
        k: total[k]
        for k in plays.windows["earlier"]
        if k not in recent and k not in disliked and not k.startswith("s:") and total[k].plays >= FORGOTTEN_PLAYS
    }  # fmt: skip
    if not old or not user.history_enabled:
        return []
    listed = forgotten.candidates(db, user, limit=500) if rd.time_machine else []
    if listed:
        top = max(r.score for r in listed) or 1.0
        out: list[Forgotten] = []
        for item in listed:
            key = item.recording_key
            row = old.get(key)
            if row is None or item.uncertain:
                continue
            peak = str(((item.evidence or {}).get("peak") or {}).get("start") or "")[:4]
            year = int(peak) if peak.isdigit() and key not in plays.private_days else None
            if year is not None and rd.floor is not None and year < rd.floor.year:
                year = None
            out.append(Forgotten(key, row.last_on, row.plays, round(item.score / top, 4), year))
        return out
    if sum(r.plays for r in recent.values()) < FORGOTTEN_NEEDS_PLAYS:
        return []
    usual = math.log1p(_usual((r.felt for r in plays.windows["earlier"].values()), FORGOTTEN_PLAYS))
    return [
        Forgotten(key, row.last_on, row.plays, round(min(1.0, math.log1p(row.felt) / usual), 4))
        for key, row in old.items()
    ]
