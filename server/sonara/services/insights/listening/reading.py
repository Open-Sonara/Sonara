"""What the answers about listening read: which plays a question is about, and those plays added up.

One :class:`Reading` per :class:`~sonara.services.insights.query.Context` (:func:`of`), so the parts of one answer, and the
answers of one page, read everything once.

**Narrowing** (:meth:`Reading.narrow`) turns a filter tree into three things that are cheap in different ways: the days it is
about, the recordings (found in memory from what the library says about the ones that were played, or straight from the catalog
for an artist, an album or a track), and what is left as a condition on the plays. So "nightcore on weekends this year" reads
only the plays of those recordings since January.

What a recording has several of counts when any of them fits: ``genre is Rock`` is also a song that is Rock and Pop, ``genre is
not Rock`` one where neither is Rock or nothing is known. A recording that isn't in the library has no artist, genre or tempo
here: it is "not known".
"""

from __future__ import annotations

import json
import uuid
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import cached_property
from typing import Any, cast
from weakref import WeakKeyDictionary, WeakMethod

from sqlalchemy import select

from sonara.core.sql import in_values
from sonara.models import Collection as CollectionModel
from sonara.models import Device, Playlist, Track
from sonara.services.analytics.columns import Columns
from sonara.services.insights.listening.facets import FACETS, RULES, Facet
from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Label
from sonara.services.insights.query.periods import Grain
from sonara.services.timemachine import history, keys, sessions, spread
from sonara.services.timemachine.sessions import PeriodSessions, SessionTotals
from sonara.services.timemachine.spread import Axis, Condition

__all__ = ["ALL", "DAILY", "NONE", "Chosen", "Narrowed", "Others", "Reading", "bucket_days", "of"]

Node = dict[str, Any]
DAY = spread.time_axis("day")
# What is read of every day at once (Reading.days)
OF_A_DAY = ("events", "plays", "listened_ms", "day_precision")
DAILY = ("weekday", "day_of_month", "month_of_year")  # besides the calendar: what a day is, whatever the hour


# --- sets of recordings -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Others:
    """Recordings that aren't in the library, by their keys: these, or (``but``) all but these."""

    keys: frozenset[str] = frozenset()
    but: bool = False

    def __invert__(self) -> Others:
        return Others(self.keys, not self.but)

    def __and__(self, other: Others) -> Others:
        if self.but and other.but:
            return Others(self.keys | other.keys, True)
        if not self.but and not other.but:
            return Others(self.keys & other.keys)
        these, rest = (other, self) if self.but else (self, other)
        return Others(these.keys - rest.keys)

    def __or__(self, other: Others) -> Others:
        return ~(~self & ~other)

    def __contains__(self, key: str) -> bool:
        return (key in self.keys) != self.but


NONE, ALL = Others(), Others(but=True)


@dataclass(frozen=True)
class Chosen:
    """Some recordings: library tracks, and others by their keys."""

    tracks: frozenset[uuid.UUID]
    others: Others = NONE

    def __contains__(self, key: str) -> bool:
        track = keys.track_id(key)
        return track in self.tracks if track is not None else key in self.others


@dataclass(frozen=True, eq=False)
class Narrowed:
    """Which plays are meant: those of the local days ``first``…``last`` that fit ``where``, of ``chosen`` (None: any
    recording). ``hidden``: how many recordings that would be meant the person may not see. ``since``: older plays don't say
    any more what ``where`` asks of them (``spread.not_kept``), so it's only about those from this day on."""

    first: date
    last: date
    where: Condition | None = None
    chosen: Chosen | None = None
    hidden: int = 0
    when: Node | None = None  # the conditions that only say which days: for how many days there were
    since: date | None = None

    @property
    def nothing(self) -> bool:
        chosen = self.chosen
        return self.last < self.first or (chosen is not None and not chosen.tracks and chosen.others == NONE)


def bucket_days(grain: Grain, op: str, value: Any) -> tuple[date, date] | None:
    """The days a condition on a calendar dimension is about, when they are one stretch."""
    if op == "between":
        return periods.bucket_span(grain, value[0])[0], periods.bucket_span(grain, value[1])[1]
    if op not in ("eq", "gt", "gte", "lt", "lte"):
        return None
    first, last = periods.bucket_span(grain, value)
    if op == "eq":
        return first, last
    if (op == "gt" and last == date.max) or (op == "lt" and first == date.min):
        return date.max, date.min  # there is no such day
    if op in ("gt", "gte"):
        return (first if op == "gte" else last + timedelta(days=1)), date.max
    return date.min, (last if op == "lte" else first - timedelta(days=1))


# --- reading -------------------------------------------------------------------------------------------------------------

_readings: WeakKeyDictionary[Context, Reading] = WeakKeyDictionary()


def of(ctx: Context) -> Reading:
    """The readings of this context, kept as long as it is there."""
    found = _readings.get(ctx)
    if found is None:
        found = _readings[ctx] = Reading(ctx)
    return found


class Reading:
    def __init__(self, ctx: Context) -> None:
        self.db, self.sc, self.week_starts = ctx.db, ctx.history, ctx.week_starts
        self.user = ctx.user
        self._limit_statements = WeakMethod(ctx.limit_statements)  # (it is kept only as long as its context)
        self.first_day = ctx.first_day
        self.columns = Columns(ctx.db)
        self._looked_at: set[uuid.UUID] = set()  # whether they may be seen; ``_unseen``: those that mayn't
        self._unseen: set[uuid.UUID] = set()
        self._tracks: dict[str, uuid.UUID | None] = {}
        self._played: dict[tuple[date, date], frozenset[uuid.UUID]] = {}
        self._narrowed: dict[tuple[Any, ...], Narrowed] = {}
        self._rows: dict[tuple[Any, ...], tuple[frozenset[str], dict[str, dict[str, int]]]] = {}
        self._events: dict[tuple[date, date], int] = {}
        self._sessions: dict[tuple[date, date], PeriodSessions] = {}
        self._session_totals: dict[tuple[date, date], SessionTotals] = {}
        self._since: dict[str, date | None] = {}
        self._titles: dict[str, Label] = {}
        self._kept: list[Narrowed] = []
        self._days: dict[tuple[Any, ...], dict[tuple[str, ...], tuple[int, int]]] = {}
        self._each_day: dict[tuple[date, date], dict[tuple[Any, ...], dict[str, int]]] = {}

    # --- what there is ---

    def events(self, first: date, last: date) -> int:
        """About how many plays and starts these days have."""
        if (first, last) not in self._events:
            self._events[(first, last)] = spread.events_in(self.db, self.sc, first, last)
        return self._events[(first, last)]

    def played(self, first: date, last: date) -> frozenset[uuid.UUID]:
        """Every library track started in these days."""
        if (first, last) not in self._played:
            whole = self._rows.get((first, last, None, None))
            self._played[(first, last)] = frozenset(
                spread.played_tracks(self.db, self.sc, first, last) if whole is None
                else (t for key in whole[1] if (t := self.track(key)) is not None))  # fmt: skip
        return self._played[(first, last)]

    def visible(self, tracks: Iterable[uuid.UUID]) -> frozenset[uuid.UUID]:
        """Those that are in the library and that the person may see."""
        tracks = frozenset(tracks)  # (whole sets: the hash of every id is worked out once)
        missing = tracks - self._looked_at
        if missing:
            self._unseen |= missing - history.visible_tracks(self.db, self.sc, list(missing))
            self._looked_at |= missing
        return tracks - self._unseen

    def values(self, facet: Facet, tracks: Collection[uuid.UUID]) -> Mapping[uuid.UUID, tuple[str, ...]]:
        """What the library says about each of these recordings in a dimension (empty: not known). Others may be in it, too."""
        return self.columns.read(facet.column, tracks)

    def track(self, key: str) -> uuid.UUID | None:
        """The library track a recording's key stands for (None: it isn't in the library)."""
        if key not in self._tracks:
            self._tracks[key] = keys.track_id(key)
        return self._tracks[key]

    @cached_property
    def devices(self) -> dict[str, tuple[str, str | None]]:
        """The person's devices: ``{id: (name, group)}``."""
        rows = self.db.execute(
            select(Device.id, Device.name, Device.group_name).where(Device.user_id == self.user.id)
        )
        return {str(i): (name, group) for i, name, group in rows}

    @cached_property
    def groups_of_devices(self) -> dict[str, list[str]]:
        """``{group: the client keys of its devices}``."""
        found: dict[str, list[str]] = defaultdict(list)
        for device, (_, group) in self.devices.items():
            if group:
                found[group].append(f"d:{device}")
        return dict(found)

    @cached_property
    def names(self) -> dict[str, list[tuple[str, str]]]:
        return spread.names_of(self.db, self.sc)

    def visible_lists(self, kind: str, ids: Iterable[str]) -> list[uuid.UUID]:
        """Those playlists or collections the person may see."""
        from sonara.services import playlists
        from sonara.services.collections import access

        wanted = [uuid.UUID(i) for i in ids]
        if not wanted:
            return []
        if kind == "playlist":
            stmt = select(Playlist.id).where(
                in_values(Playlist.id, wanted), playlists.visible_clause(self.user)
            )
        else:
            stmt = select(CollectionModel.id).where(
                in_values(CollectionModel.id, wanted), access.visible(self.user)
            )
        return list(self.db.scalars(stmt))

    def titles(self, recordings: Iterable[str]) -> dict[str, Label]:
        """What recordings that aren't in the library were called when they were played."""
        wanted = list(recordings)
        missing = [k for k in wanted if k not in self._titles]
        if missing:
            found = history.recording_totals(self.db, self.sc, missing)
            self._titles.update(
                (k, Label(r.title or "Unknown track", None, r.artist)) for k, r in found.items()
            )
        return {k: self._titles[k] for k in wanted if k in self._titles}

    # --- which plays ---

    def narrow(self, first: date, last: date, node: Node | None, *, library: bool = False) -> Narrowed:
        """What the filter tree ``node`` leaves of these days. ``library``: the answer names music, so recordings the person
        may not see are left out of it (a plain number of plays counts them: it was their listening)."""
        key = (first, last, json.dumps(node, sort_keys=True), library and self.sc.restrictions.active)
        if key not in self._narrowed:
            self._narrowed[key] = self._narrow(first, last, node, library)
        return self._narrowed[key]

    def _narrow(self, first: date, last: date, node: Node | None, library: bool) -> Narrowed:
        parts = list(_conjuncts(node)) if node else []
        music, rest, when = [], [], []
        for part in parts:
            days = _stretch(part)
            if days is not None:
                first, last = max(first, days[0]), min(last, days[1])
            elif _about_music(part):
                music.append(part)
            else:
                rest.append(part)
                if filters.used_fields(part) <= {*DAILY, *periods.GRAINS}:
                    when.append(part)
        chosen: Chosen | None = None
        hidden = 0
        if last < first:
            return Narrowed(first, last)
        if music:
            found = self._choose({"all": music}, self._candidates(music, first, last))
            seen = self.visible(found.tracks)
            chosen = Chosen(seen, found.others)
            if len(seen) < len(found.tracks):
                hidden = len((found.tracks - seen) & self.played(first, last))
        elif library and self.sc.restrictions.active:
            played = self.played(first, last)
            seen = self.visible(played)
            if len(seen) < len(played):
                chosen, hidden = Chosen(seen, ALL), len(played) - len(seen)
        conditions = [self._condition(part, first, last) for part in rest]
        return self.told(
            Narrowed(first, last, spread.all_of(*conditions), chosen, hidden, filters.both(*when))
        )

    def told(self, n: Narrowed, axes: Iterable[Axis] = ()) -> Narrowed:
        """``n`` without the older plays, if those were summarized and don't say any more what its conditions ask together with
        ``axes`` (the app and the artist of a play, say). Counting them as if they didn't fit would be a wrong number."""
        edge = self.sc.sealed_before
        if edge is None or n.since is not None or n.where is None or n.where.needs <= spread.SUMMED:
            return n
        return replace(n, first=max(n.first, edge), since=edge) if self.not_kept(n, axes) else n

    def limited(self, n: Narrowed, tracks: Iterable[uuid.UUID], others: Iterable[str] = ()) -> Narrowed:
        """``n`` for some of its recordings only."""
        return replace(n, chosen=Chosen(frozenset(tracks), Others(frozenset(others))))

    def within(self, n: Narrowed, first: date, last: date) -> Narrowed:
        """``n`` for some of its days only."""
        return replace(n, first=max(n.first, first), last=min(n.last, last))

    def _candidates(self, music: Iterable[Node], first: date, last: date) -> frozenset[uuid.UUID]:
        """Recordings among which everything that can fit is: the tracks of the artist, album or track asked for, else
        everything that was played in these days."""
        from sonara.services import statistics

        for part in music:
            field, op = part.get("field"), part.get("op")
            if field not in ("track", "album", "artist") or op not in ("eq", "in"):
                continue
            wanted = part["value"] if op == "in" else [part["value"]]
            if field == "track":
                return frozenset(uuid.UUID(v) for v in wanted if v[:2] not in ("x:", "s:"))
            ids = [uuid.UUID(v) for v in wanted]
            if field == "artist":
                return frozenset(t for t, _ in statistics.tracks_of_artists(self.db, ids))
            table = Track.__table__
            return frozenset(
                self.db.scalars(select(table.c.id).where(in_values(table.c.album_id, ids)))
            )  # fmt: skip
        return self.played(first, last)

    def _choose(self, node: Node, among: frozenset[uuid.UUID]) -> Chosen:
        """The recordings of ``among``, and the others, that fit a tree about music."""
        if "field" in node:
            return self._fitting(node, among)
        if "not" in node:
            inner = self._choose(node["not"], among)
            return Chosen(among - inner.tracks, ~inner.others)
        found = [self._choose(child, among) for child in node.get("all") or node["any"]]
        tracks, others = found[0].tracks, found[0].others
        for more in found[1:]:
            if "all" in node:
                tracks, others = tracks & more.tracks, others & more.others
            else:
                tracks, others = tracks | more.tracks, others | more.others
        return Chosen(tracks, others)

    def _fitting(self, leaf: Node, among: frozenset[uuid.UUID]) -> Chosen:
        field, op = leaf["field"], leaf["op"]
        value: Any = leaf.get("value")
        unknown = ALL if op in ("ne", "not_in", "not_contains", "empty") else NONE
        if field in RULES:
            if value is False and field in (
                "liked",
                "artist_followed",
            ):  # what isn't in the library is neither
                unknown = ALL
            return Chosen(self._ruled(leaf, among), unknown)
        wanted = set(value) if op in ("in", "not_in") else {value}
        if field == "track":
            if op in ("empty", "not_empty"):
                return Chosen(among, ALL) if op == "not_empty" else Chosen(frozenset())
            tracks = {uuid.UUID(v) for v in wanted if v[:2] not in ("x:", "s:")}
            others = Others(frozenset(v for v in wanted if v[:2] in ("x:", "s:")))
            if op in ("eq", "in"):
                return Chosen(among & tracks, others)
            return Chosen(among - tracks, ~others)
        facet = FACETS[field]
        of_track = [self.values(facet, among)]
        if field == "genre":  # a subgenre works too
            of_track.append(self.values(FACETS["subgenre"], among))
        if op in ("empty", "not_empty"):
            known = frozenset(t for t in among if any(v[t] for v in of_track))
            return Chosen(known if op == "not_empty" else among - known, unknown)
        fits = frozenset(t for t in among if any(not wanted.isdisjoint(v[t]) for v in of_track))
        return Chosen(fits if op in ("eq", "in") else among - fits, unknown)

    def _ruled(self, leaf: Node, among: frozenset[uuid.UUID]) -> frozenset[uuid.UUID]:
        """Those of ``among`` a rule of a smart playlist finds (``discovery.rules``)."""
        from sonara.services.discovery import rules

        rule = RULES[leaf["field"]]
        op = leaf["op"]
        value: Any = leaf.get("value")

        def scaled(v: Any) -> Any:
            return v / rule.scale if rule.scale != 1 and v is not None else v  # "is known" has no value

        def one(operator: str, v: Any = None, v2: Any = None) -> Node:
            return {"field": rule.rule, "op": operator, "value": v, "value2": v2}

        match = "all"
        if op in ("in", "not_in"):
            match = "any" if op == "in" else "all"
            found = [one("eq" if op == "in" else "ne", scaled(v)) for v in value]
        elif op in ("gte", "lte"):
            match, found = (
                "any",
                [one("gt" if op == "gte" else "lt", scaled(value)), one("eq", scaled(value))],
            )
        elif op == "between":
            found = [one("between", scaled(value[0]), scaled(value[1]))]
        else:
            found = [one(op, scaled(value))]
        fits = rules.compile_rules(self.db, {"match": match, "rules": found}, self.user.id)
        if (limit := self._limit_statements()) is not None:
            limit()  # every condition is a statement of its own: together they have the time of one question
        return frozenset(self.db.scalars(select(Track.id).where(in_values(Track.id, list(among)), fits)))

    # --- conditions on the plays ---

    def _condition(self, node: Node, first: date, last: date) -> Condition:
        if _about_music(node):  # beside something about the play: "nightcore, or anything on a Sunday"
            chosen = self._choose(node, self.played(first, last))
            return self._among(Chosen(self.visible(chosen.tracks), chosen.others))
        if "not" in node:
            return spread.negated(self._condition(node["not"], first, last))
        if "all" in node:
            found = spread.all_of(*(self._condition(child, first, last) for child in node["all"]))
            assert found is not None
            return found
        if "any" in node:
            return spread.any_of(*(self._condition(child, first, last) for child in node["any"]))
        return self._said(node)

    def _among(self, chosen: Chosen) -> Condition:
        """The play is of one of these recordings."""
        others = chosen.others
        if others.but and not others.keys:
            return spread.recording_in(chosen.tracks, unmatched=True)
        names = (
            [n for key in others.keys for n in self.names.get(key, ()) if key[:2] == "s:"]
            if others.keys
            else []
        )
        some = spread.recording_in((), others=others.keys, names=names)
        if not others.but:
            return spread.recording_in(chosen.tracks, others=others.keys, names=names)
        rest = spread.all_of(spread.recording_in((), unmatched=True), spread.negated(some))
        assert rest is not None
        return spread.any_of(spread.recording_in(chosen.tracks), rest)

    def _said(self, leaf: Node) -> Condition:
        """One condition about when or how it was played."""
        field, op = str(leaf["field"]), leaf["op"]
        value: Any = leaf.get("value")
        facet = FACETS[field]
        opposite = op in ("ne", "not_in", "empty")
        listed = list(value) if op in ("in", "not_in") else [value]
        if facet.kind == "time":
            if facet.dimension.grain is not None:
                return self._on_days(facet.dimension.grain, op, value)
            if op in ("empty", "not_empty"):
                if field == "hour":
                    unknown = spread.column_in("hour", [-1])
                    return unknown if op == "empty" else spread.negated(unknown)
                return spread.any_of() if op == "empty" else spread.negated(spread.any_of())
            numbers = [int(v) for v in listed]
            found = spread.column_in("hour", numbers) if field == "hour" else spread.time_in(field, numbers)
            return spread.negated(found) if opposite else found
        if field in ("playlist", "collection"):
            some = (
                None if op in ("empty", "not_empty") else self.visible_lists(field, cast(list[str], listed))
            )
            found = spread.started_from(field, some)  # type: ignore[arg-type]
        elif field == "device":
            found = (spread.starts_with("client_key", "d:") if op in ("empty", "not_empty")
                     else spread.column_in("client_key", [f"d:{v}" for v in listed]))  # fmt: skip
        elif field == "device_group":
            groups = self.groups_of_devices
            of = groups if op in ("empty", "not_empty") else listed
            found = spread.column_in("client_key", [k for g in of for k in groups.get(str(g), ())])
        elif field == "import_source":
            found = (spread.negated(spread.column_in("source_key", [keys.NATIVE])) if op in ("empty", "not_empty")
                     else spread.column_in("source_key", listed))  # fmt: skip
        elif field == "origin":
            here = spread.column_in("source_key", [keys.NATIVE])
            if op in ("empty", "not_empty"):  # always known
                found = spread.negated(spread.any_of())
            else:
                either = [here if v == "sonara" else spread.negated(here) for v in listed]
                found = spread.any_of(*either)
        elif field == "outcome":
            every = [code for code, _ in facet.dimension.values]
            found = spread.outcome_in(every if op in ("empty", "not_empty") else listed)
        elif op in ("empty", "not_empty"):
            found = spread.negated(spread.column_in(facet.column, [""]))
        else:
            found = spread.column_in(facet.column, listed)
        return spread.negated(found) if opposite else found

    def _on_days(self, grain: Grain, op: str, value: Any) -> Condition:
        whole = grain in ("month", "quarter", "year")

        def lying(days: tuple[date, date]) -> Condition:
            first = days[0] if days[0] > date.min else None
            return spread.between_days(first, days[1] if days[1] < date.max else None, months=whole)

        stretch = bucket_days(grain, op, value)
        if stretch is not None:
            return lying(stretch)
        listed = value if op in ("in", "not_in") else [value]
        found = spread.any_of(*(lying(periods.bucket_span(grain, v)) for v in listed))
        return spread.negated(found) if op in ("ne", "not_in") else found

    # --- adding up ---

    def asked(self, n: Narrowed) -> dict[str, Any]:
        """``n`` as the ``where`` and ``tracks`` of :mod:`~sonara.services.timemachine.spread`."""
        if n.chosen is None:
            return {"where": n.where}
        if n.chosen.others == NONE:
            return {"where": n.where, "tracks": list(n.chosen.tracks)}
        return {"where": spread.all_of(n.where, self._among(n.chosen))}

    def counts(
        self, n: Narrowed, axes: Iterable[Axis], names: Iterable[str]
    ) -> dict[tuple[Any, ...], dict[str, int]]:
        if n.nothing:
            return {}
        axes, names = list(axes), tuple(names)
        if (days := self.days(n)) and set(names) <= set(OF_A_DAY) and axes in ([], [DAY]):
            if axes:
                return days
            return {(): {name: sum(day[name] for day in days.values()) for name in OF_A_DAY}}
        return spread.counts(self.db, self.sc, n.first, n.last, axes, names=names, **self.asked(n))

    def days(self, n: Narrowed, *, read: bool = False) -> dict[tuple[Any, ...], dict[str, int]] | None:
        """:data:`OF_A_DAY` of every day, when ``n`` is about all plays of its days and they were read before. ``read``: read
        them now. A page that needs the days reads them first, and what it asks about all of them is added up from that."""
        if n.where is not None or n.chosen is not None or n.nothing:
            return None
        if read and (n.first, n.last) not in self._each_day:
            self._each_day[(n.first, n.last)] = spread.counts(self.db, self.sc, n.first, n.last, [DAY],
                                                              names=OF_A_DAY)  # fmt: skip
        return self._each_day.get((n.first, n.last))

    def streaks(self) -> history.Streaks:
        """The streaks of all their listening. Days that were read already (:meth:`days`) aren't read again."""
        today, at = self.sc.today, self.first_day
        if at is None:
            return history.Streaks()
        played: set[date] = set()
        for (first, last), found in sorted(self._each_day.items(), key=lambda i: i[0]):
            played |= {spread.day_of(day) for (day,), counts in found.items() if counts["plays"] > 0}
            played |= history.played_on(self.db, self.sc, at, first - timedelta(days=1))
            at = max(at, last + timedelta(days=1))
        played |= history.played_on(self.db, self.sc, at, today)
        return history.streaks_of((d for d in played if self.first_day <= d <= today), today)  # type: ignore[operator]

    def active_days(self, n: Narrowed) -> int:
        """On how many days there was a play, as far as the days were read before (else 0)."""
        return sum(day["plays"] > 0 for day in (self.days(n) or {}).values())

    def not_kept(self, n: Narrowed, axes: Iterable[Axis] = ()) -> bool:
        """Whether a part of these plays was summarized without what is asked of them (``spread.not_kept``)."""
        if n.nothing or self.sc.sealed_before is None:
            return False
        return spread.not_kept(self.db, self.sc, n.first, n.last, axes, **self.asked(n))

    def recordings(self, n: Narrowed, names: Iterable[str]) -> dict[str, dict[str, int]]:
        """Every recording with a play or a start, by its key, with its counters (read once, also for a part of it). About the
        plays whose recording is known together with what the conditions ask (:meth:`told`)."""
        n = self.told(n, [spread.RECORDING])
        if n.nothing:
            return {}
        wanted = frozenset(("plays", "listened_ms", *names))
        where = id(n.where) if n.where is not None else None
        whole = self._rows.get((n.first, n.last, where, None))
        if whole is not None and wanted <= whole[0]:
            if n.chosen is None:
                return whole[1]
            return {key: row for key, row in whole[1].items() if key in n.chosen}
        at = (n.first, n.last, where, id(n.chosen) if n.chosen is not None else None)
        have = self._rows.get(at)
        if have is None or not wanted <= have[0]:
            if have is not None:
                wanted |= have[0]
            found = self.counts(n, [spread.RECORDING], sorted(wanted))
            have = self._rows[at] = (wanted, {key[0]: row for key, row in found.items()})
            self._kept.append(n)  # its parts are told apart by where they are in memory
        return have[1]

    def has_recordings(self, n: Narrowed, names: Iterable[str]) -> bool:
        """Whether :meth:`recordings` has them already."""
        n = self.told(n, [spread.RECORDING])
        where = id(n.where) if n.where is not None else None
        for chosen in {None, id(n.chosen) if n.chosen is not None else None}:
            have = self._rows.get((n.first, n.last, where, chosen))
            if have is not None and {"plays", "listened_ms", *names} <= have[0]:
                return True
        return False

    def sessions(self, first: date, last: date) -> PeriodSessions:
        """The sessions that began in these days."""
        if (first, last) not in self._sessions:
            self._sessions[(first, last)] = sessions.rows(self.db, self.sc, first, last)
        return self._sessions[(first, last)]

    def session_totals(self, first: date, last: date) -> SessionTotals:
        """Those sessions added up, without reading each."""
        if (first, last) not in self._session_totals:
            self._session_totals[(first, last)] = sessions.totals(self.db, self.sc, first, last)
        return self._session_totals[(first, last)]

    def since(self, column: str) -> date | None:
        """The first day something was recorded (``spread.first_with``)."""
        if column not in self._since:
            self._since[column] = spread.first_with(self.db, self.sc, column)
        return self._since[column]

    # --- how many days there were ---

    def calendar(self, n: Narrowed, dimensions: Iterable[str]) -> dict[tuple[str, ...], tuple[int, int]]:
        """``(days, weeks)`` of the period that could have had plays, by what ``dimensions`` (of :data:`DAILY` and the calendar)
        say of them: from the first known play on, and only those the conditions on the day leave."""
        dims = tuple(dimensions)
        key = (n.first, n.last, json.dumps(n.when, sort_keys=True), dims)
        if key in self._days:
            return self._days[key]
        days: Counter[tuple[str, ...]] = Counter()
        weeks: dict[tuple[str, ...], set[str]] = defaultdict(set)
        day = max(n.first, self.first_day) if self.first_day is not None else n.first
        while day <= n.last:
            if n.when is None or filters.matches(n.when, lambda field, d=day: self.day_value(field, d)):  # type: ignore[misc]
                at = tuple(self.day_value(d, day) for d in dims)
                days[at] += 1
                weeks[at].add(periods.bucket("week", day, self.week_starts))
            day += timedelta(days=1)
        self._days[key] = {at: (count, len(weeks[at])) for at, count in days.items()}
        return self._days[key]

    def day_value(self, dimension: str, day: date) -> str:
        """What a dimension that only depends on the day says of one."""
        if dimension == "weekday":
            return str(day.isoweekday())
        if dimension == "day_of_month":
            return str(day.day)
        if dimension == "month_of_year":
            return str(day.month)
        return periods.bucket(cast(Grain, dimension), day, self.week_starts)


def _conjuncts(node: Node) -> Iterator[Node]:
    """The conditions that all have to fit, however they are nested."""
    if "all" in node:
        for child in node["all"]:
            yield from _conjuncts(child)
    else:
        yield node


def _stretch(node: Node) -> tuple[date, date] | None:
    """The days of a condition that is about one stretch of the calendar."""
    facet = FACETS.get(str(node.get("field")))
    if facet is None or facet.dimension.grain is None or node["field"] in RULES:
        return None
    return bucket_days(facet.dimension.grain, node["op"], node.get("value"))


def _about_music(node: Node) -> bool:
    """Whether every condition is about the recording, so the recordings that fit can be found first."""
    return all(
        field in RULES or FACETS[field].kind in ("music", "recording") for field in filters.used_fields(node)
    )
