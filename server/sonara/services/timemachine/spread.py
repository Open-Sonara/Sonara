"""A person's listening added up by several things at once: by what a play says about itself and by what is known about its
recording, narrowed by both (Phase 43; Sonara Insights' dataset ``listening`` reads through it).

``history.py`` adds up by day, by hour and by recording. This goes on from there, with the same plan (which months are
counted and which are read play by play), the same definitions (``counting.py``) and the same scope with its sources and
exclusions, so the numbers are the same as everywhere else.

* An :class:`Axis` is one thing to group by: a day, week, hour… (:func:`time_axis`), a column of what a play says about itself
  (:func:`column_axis`), a value looked up by recording or by device (:func:`lookup_axis`: an artist, a genre, a group of
  devices; one key can have several values, so a play can count in several rows), or the recording itself (:data:`RECORDING`).
* A :class:`Condition` narrows what is counted; conditions are put together with :func:`all_of`, :func:`any_of` and :func:`negated`.
* Axes and conditions say what they ``need``, and :func:`source_for` picks the cheapest place that has it: the days, the hours, the
  recordings by month, or the plays themselves. Months that aren't counted yet always come from the plays.

Plays that aren't kept one by one any more (``sealing.py``) are in sealed rows of the same tables, and count here as they do in
``history.py``: by day and by hour as they were, and for each recording by day (:func:`_summed`). What else a play said about itself
isn't known together with its recording: such plays are in the group None, and no condition on it finds them. :func:`not_kept`
says when a question is about that, so an answer can tell that it isn't about all plays.

Every function returns ``{(a value per axis): …}``; None is "not known". Nothing here knows names, permissions or restrictions:
callers leave out what somebody may not see.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.core.sql import uuid_array
from sonara.services.timemachine import counting, history, keys
from sonara.services.timemachine.history import ROW_COUNTS, HistoryScope

__all__ = [
    "COUNTS",
    "RECORDING",
    "Axis",
    "Condition",
    "Cost",
    "all_of",
    "any_of",
    "between_days",
    "by_recording",
    "called",
    "column_axis",
    "column_in",
    "cost",
    "counts",
    "day_of",
    "days_played",
    "different",
    "events_in",
    "first_with",
    "list_axis",
    "lookup_axis",
    "names_of",
    "negated",
    "newest",
    "not_kept",
    "origin_axis",
    "outcome_axis",
    "outcome_in",
    "pairs",
    "played_tracks",
    "recording_in",
    "source_for",
    "started_from",
    "starts_with",
    "time_axis",
    "time_in",
    "weeks_played",
]

COUNTS = ROW_COUNTS  # what can be added up here (the counters the recordings' months have)
# ``sums``: what each recording added up to on each day, of plays that aren't kept one by one
Source = Literal["days", "hours", "months", "plays", "sums"]
ListKind = Literal["playlist", "collection"]
Key = tuple[Any, ...]

_EPOCH = "DATE '1970-01-01'"
_DAY = f"(e.day - {_EPOCH})"
# days since 1970-01-01, a Thursday: cheaper than taking dates apart a million times
_TIME: dict[str, tuple[str, str]] = {
    "day": (_DAY, "day"),
    "week:monday": (f"({_DAY} - ({_DAY} + 3) % 7)", "day"),
    "week:sunday": (f"({_DAY} - ({_DAY} + 4) % 7)", "day"),
    "month": (f"(date_trunc('month', e.day::timestamp)::date - {_EPOCH})", "month"),
    "quarter": (f"(date_trunc('quarter', e.day::timestamp)::date - {_EPOCH})", "month"),
    "year": ("extract(year FROM e.day)::int", "month"),
    "month_of_year": ("extract(month FROM e.day)::int", "month"),
    "day_of_month": ("extract(day FROM e.day)::int", "day"),
    "weekday": (f"(({_DAY} + 3) % 7 + 1)", "day"),
    "hour": ("NULLIF(e.hour, -1)", "hour"),
}
_COLUMNS = ("source_key", *counting.DIMENSIONS)
# What each source has. Everything else is only in the plays.
_HAS: tuple[tuple[Source, frozenset[str]], ...] = (
    ("days", frozenset({"day", "month", "source_key"})),
    ("hours", frozenset({"day", "month", "hour", *_COLUMNS})),
    ("months", frozenset({"month", "recording", "source_key"})),
)
SUMMED = frozenset({"day", "month", "recording", "source_key"})  # what the sums know of a play
_BY_KEY = ("months", "sums")  # have the recording's key as a column
_ORDINAL = date(1970, 1, 1).toordinal()


def day_of(number: int) -> date:
    """The date of a ``day``, ``week``, ``month`` or ``quarter`` value."""
    return date.fromordinal(_ORDINAL + number)


# How it ended, in the words of ``session_detail.outcome``; NULL: not known
_ENDED = ("(CASE WHEN e.done THEN 'completed' WHEN e.skip THEN 'skipped' WHEN e.went_on THEN 'continued' "
          "WHEN e.play AND e.known THEN 'partial' END)")  # fmt: skip


# --- conditions -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Bound:
    """A value in a condition: always a parameter, never text."""

    value: Any
    kind: str


Pieces = tuple[str | Bound, ...]


@dataclass(frozen=True)
class Condition:
    """What a row ``e`` must be: SQL with its values in between, and what it ``needs`` (see the module). ``months``: how it's
    said of the recordings' months (and of their sums), where that differs."""

    pieces: Pieces
    needs: frozenset[str] = frozenset()
    months: Pieces | None = None

    def sql(self, source: Source) -> tuple[str, dict[str, Any]]:
        pieces = self.months if source in _BY_KEY and self.months is not None else self.pieces
        out: list[str] = []
        params: dict[str, Any] = {}
        for piece in pieces:
            if isinstance(piece, Bound):
                params[f"w{len(params)}"] = piece.value
                piece = f"CAST(:w{len(params) - 1} AS {piece.kind})"
            out.append(piece)
        return "".join(out), params


def _join(word: str, conditions: Sequence[Condition]) -> Condition:
    if len(conditions) == 1:
        return conditions[0]

    def joined(of: Iterable[Pieces]) -> Pieces:
        out: list[str | Bound] = []
        for pieces in of:
            out += [f" {word} " if out else "(", *pieces]
        return (*out, ")")

    return Condition(joined(c.pieces for c in conditions), frozenset().union(*(c.needs for c in conditions)),
                     joined(c.months or c.pieces for c in conditions))  # fmt: skip


def all_of(*conditions: Condition | None) -> Condition | None:
    found = [c for c in conditions if c is not None]
    return _join("AND", found) if found else None


def any_of(*conditions: Condition) -> Condition:
    return _join("OR", conditions) if conditions else Condition(("false",))


def negated(condition: Condition) -> Condition:
    """What isn't so, or isn't known."""

    def opposite(pieces: Pieces) -> Pieces:
        return ("(NOT coalesce(", *pieces, ", false))")

    return Condition(
        opposite(condition.pieces), condition.needs, opposite(condition.months or condition.pieces)
    )


def column_in(column: str, values: Iterable[Any]) -> Condition:
    """What the play says about itself is one of these (``""``, or -1 for the hour: it wasn't recorded)."""
    assert column in (*_COLUMNS, "hour")
    kind = "int[]" if column == "hour" else "text[]"
    return Condition((f"(e.{column} = ANY(", Bound(list(values), kind), "))"), frozenset({column}))


def starts_with(column: str, prefix: str) -> Condition:
    """What the play says about itself begins with this (``d:``: a registered device)."""
    assert column in _COLUMNS
    return Condition((f"(starts_with(e.{column}, ", Bound(prefix, "text"), "))"), frozenset({column}))


def started_from(kind: ListKind, ids: Iterable[uuid.UUID] | None = None) -> Condition:
    """Started from one of these playlists or collections (None: any), while the recording is in it (:func:`list_axis`)."""
    some: Pieces = () if ids is None else (" AND e.context_id = ANY(", Bound(list(ids), "uuid[]"), ")")
    return Condition(
        (f"(e.context_type = '{kind}'", *some, f" AND EXISTS ({_INSIDE[kind]}))"), frozenset({"play"})
    )


def outcome_in(values: Iterable[str]) -> Condition:
    """It ended in one of these ways (:func:`outcome_axis`)."""
    return Condition((f"({_ENDED} = ANY(", Bound(list(values), "text[]"), "))"), frozenset({"play"}))


def called(words: str) -> Condition:
    """Something that isn't in the library, with these words in its title, artist or album."""
    like = Bound("%" + words.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", "text")
    pieces: list[str | Bound] = ["(e.track_id IS NULL AND ("]
    for name in ("title_s", "artist_s", "album_s"):
        pieces += [" OR " if len(pieces) > 1 else "", f"e.{name} ILIKE ", like]
    return Condition((*pieces, "))"), frozenset({"play"}))


def time_in(name: str, values: Iterable[int]) -> Condition:
    """The ``weekday``, ``month_of_year`` or ``day_of_month`` is one of these."""
    sql, needs = _TIME[name]
    return Condition((f"({sql} = ANY(", Bound(list(values), "int[]"), "))"), frozenset({needs}))


def between_days(first: date | None, last: date | None, *, months: bool = False) -> Condition:
    """The local day lies in ``first``…``last`` (None: open). ``months``: these are the ends of months, so what is counted by
    month can answer it."""
    pieces: list[str | Bound] = ["(true"]
    if first is not None:
        pieces += [" AND e.day >= ", Bound(first, "date")]
    if last is not None:
        pieces += [" AND e.day <= ", Bound(last, "date")]
    return Condition((*pieces, ")"), frozenset({"month" if months else "day"}))


def recording_in(tracks: Iterable[uuid.UUID], *, unmatched: bool = False, others: Iterable[str] = (),
                 names: Iterable[tuple[str, str]] = ()) -> Condition:  # fmt: skip
    """The recording is one of these library tracks, or any that isn't in the library (``unmatched``), or one of ``others``
    (their recording keys; ``names``: the titles and artists of plays with such a key that are known only by name, which no
    database can make a key of)."""
    need = frozenset({"recording"})
    parts = []
    if ids := list(tracks):
        parts.append(Condition(("e.track_id = ANY(", Bound(ids, "uuid[]"), ")"), need))
    if unmatched:
        parts.append(Condition(("e.track_id IS NULL",), need))
    elif found := list(others):
        refs = [r for k in found if (r := keys.external_id(k)) is not None]
        called = list(names)
        parts.append(Condition(
            ("(e.track_id IS NULL AND (e.ext_id = ANY(", Bound(refs, "uuid[]"), ") OR (e.ext_id IS NULL AND EXISTS (SELECT 1 "
             "FROM unnest(", Bound([t for t, _ in called], "text[]"), ", ", Bound([a for _, a in called], "text[]"), ") AS n(t, a) "
             "WHERE n.t = coalesce(e.title_s, '') AND n.a = coalesce(e.artist_s, '')))))"),
            need, ("(e.track_id IS NULL AND e.recording_key = ANY(", Bound(found, "text[]"), "))"),
        ))  # fmt: skip
    return _join("OR", parts) if parts else Condition(("false",), need)


# --- axes ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Axis:
    """One thing to group by (see the module). ``sql`` gives its value from a row ``e``. ``by`` and ``values``: what is looked
    up (``{x}`` is then the name of the joined values)."""

    sql: str
    needs: frozenset[str]
    kind: Literal["int", "text"] = "int"
    by: str | None = None
    values: tuple[list[Any], list[int]] = ([], [])
    calendar: bool = False  # no two months share a value


RECORDING = Axis("", frozenset({"recording"}), "text")


def time_axis(name: str) -> Axis:
    """``day``, ``week:monday``, ``week:sunday``, ``month``, ``quarter`` (days since 1970, of their first day: :func:`day_of`),
    ``year``, ``month_of_year``, ``day_of_month``, ``weekday`` (1 Monday) or ``hour``."""
    sql, needs = _TIME[name]
    return Axis(sql, frozenset({needs}), calendar=name in ("day", "month"))


def column_axis(column: str) -> Axis:
    assert column in _COLUMNS
    return Axis(f"NULLIF(e.{column}, '')", frozenset({column}), "text")


_INSIDE = {
    "playlist": "SELECT 1 FROM playlist_entries p WHERE p.playlist_id = e.context_id AND p.track_id = e.track_id",
    "collection": "SELECT 1 FROM collection_requirements p WHERE p.collection_id = e.context_id "
                  "AND p.satisfied_track_id = e.track_id",
}  # fmt: skip


def list_axis(kind: ListKind) -> Axis:
    """The playlist or collection a play was started from. The context belongs to the whole queue ("Play next" and what
    follows by itself carry it too), so it counts only when the recording is in the list today."""
    return Axis(f"(CASE WHEN e.context_type = '{kind}' AND EXISTS ({_INSIDE[kind]}) THEN e.context_id::text END)",
                frozenset({"play"}), "text")  # fmt: skip


def origin_axis() -> Axis:
    """``sonara`` or ``imported``: where it was played."""
    return Axis(
        "(CASE WHEN e.source_key = 'native' THEN 'sonara' ELSE 'imported' END)",
        frozenset({"source_key"}),
        "text",
    )


def outcome_axis() -> Axis:
    """How it ended: ``completed``, ``partial``, ``skipped`` or ``continued`` (it went on elsewhere)."""
    return Axis(_ENDED, frozenset({"play"}), "text")


def lookup_axis(values: Mapping[Any, Iterable[int]], *, by: str = "recording") -> Axis:
    """Values looked up by the library track (``by="recording"``) or by a column (``client_key``): ``{key: numbers}``. A key with
    several counts in each, one without any in None."""
    made: tuple[list[Any], list[int]] = ([], [])
    for key, found in values.items():
        for number in found:
            made[0].append(key)
            made[1].append(number)
    return Axis("{x}.v", frozenset({by}), by=by, values=made)


# --- where it is read ----------------------------------------------------------------------------------------------------


def source_for(needs: frozenset[str]) -> Source:
    return next((name for name, has in _HAS if needs <= has), "plays")


def _source(sc: HistoryScope, axes: Iterable[Axis], where: Condition | None, tracks: Sequence[uuid.UUID] | None,
            *more: str) -> Source:  # fmt: skip
    """The cheapest source for a question. Only the months and the plays can leave a recording out."""
    by_recording = ("recording",) if tracks is not None or sc.exclusions.recordings else ()
    return source_for(
        frozenset((*more, *by_recording)).union(*(a.needs for a in axes), where.needs if where else ())
    )


def not_kept(db: Session, sc: HistoryScope, first: date, last: date, axes: Iterable[Axis], where: Condition | None,
             tracks: Sequence[uuid.UUID] | None = None) -> bool:  # fmt: skip
    """Whether the question is about something that isn't kept of a part of the plays in ``first``…``last``, because their months
    were summarized: those are in the group "not known", or (with a condition on it) aren't counted."""
    if sc.sealed_before is None or first >= sc.sealed_before:
        return False
    axes = list(axes)
    source = _source(sc, axes, where, tracks)
    needs = frozenset().union(*(a.needs for a in axes), where.needs if where is not None else ())
    if needs <= SUMMED or (source == "hours" and not history._apart(sc)):
        return False
    bounds = history._sealed_bounds(db, sc)
    return bounds is not None and first <= bounds[1] and last >= bounds[0]


@dataclass(frozen=True)
class _Part:
    """One stretch of the answer: a FROM with its WHERE, over rows ``e``. ``beside``: plays that aren't kept one by one, of the
    same days as the part with single plays."""

    source: Source
    sql: str
    params: dict[str, Any]
    beside: bool = False


def _parts(db: Session, sc: HistoryScope, first: date, last: date, source: Source, where: Condition | None,
           tracks: Sequence[uuid.UUID] | None) -> list[_Part]:  # fmt: skip
    """The counted months or days (the first part, where there are any), and the rest of a period. ``tracks``: nothing but these
    can match (the plays are then found by recording)."""
    if last < first:
        return []
    if sc.left_out is not None and sc.sealed_before is not None and first < sc.sealed_before:
        # What other people see leaves out whole days of summarized months: not from the rollups
        edge = min(last, sc.sealed_before - timedelta(days=1))
        sc = replace(sc, dirty=sc.dirty | frozenset(history.months_between(first, edge)))
    plan = (history._Plan(raw=[(first, last)]) if source == "plays"
            else history._plan(sc, first, last, grain="month" if source == "months" else "day"))  # fmt: skip
    out = []
    rolled: tuple[str, dict[str, Any]] | None = None
    if source == "months" and plan.rollup_months:
        table = "(SELECT m.*, m.month AS day FROM timemachine_months m)"
        rolled = history._months_sql(plan.rollup_months)
    elif source in ("days", "hours") and plan.rollup_days:
        table = "timemachine_days" if source == "days" else "listening_hours"
        rolled = history._spans_sql(sc, plan.rollup_days)
    if rolled is not None:
        src, params = sc.sources.rollup_sql("e.source_key")
        only = ""
        if tracks is not None:
            only += " AND e.track_id = ANY(CAST(:only_tracks AS uuid[]))"
            params["only_tracks"] = uuid_array(tracks)
        if sc.exclusions.recording_keys:
            only += " AND NOT (e.recording_key = ANY(:ex_keys))"
            params["ex_keys"] = sorted(sc.exclusions.recording_keys)
        sql, more = where.sql(source) if where is not None else ("true", {})
        out.append(_Part(source, f"FROM {table} e{{joins}} WHERE e.user_id = :user_id{rolled[0]}{src}{only} AND {sql}",
                         {"user_id": sc.user_id, **rolled[1], **params, **more}))  # fmt: skip
    if plan.raw:
        if sc.exclusions.snapshot_keys:  # only Python can tell which plays these are
            left_out = sorted(sc.exclusions.snapshot_keys)
            called = names_of(db, sc)
            names = [n for key in left_out for n in called.get(key, ())]
            where = all_of(where, negated(recording_in((), others=left_out, names=names)))
        out += [_plays(sc, a, b, where, tracks) for a, b in plan.raw]
        summed = _summed(db, sc, plan.raw, source, where, tracks)
        if summed is not None:
            out.append(summed)
    return out


def _rolled(parts: Sequence[_Part]) -> _Part | None:
    """The counted months or days: no other part has plays of the same days."""
    return next((p for p in parts if p.source not in ("plays", "sums") and not p.beside), None)


def _summed(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]], source: Source, where: Condition | None,
            tracks: Sequence[uuid.UUID] | None) -> _Part | None:  # fmt: skip
    """The plays of days that are read play by play, as far as they aren't kept one by one (``history._sealed_grouped``)."""
    if sc.sealed_before is None:
        return None
    edge = sc.sealed_before - timedelta(days=1)
    spans = [(a, min(b, edge)) for a, b in spans if a <= edge]
    if spans and sc.left_out is not None:
        spans = history._without(spans, history._sealed_unknown(db, sc, edge))
    if not spans:
        return None
    days, bound = history._spans_sql(sc, spans)
    if source in ("days", "hours") and not history._apart(sc):
        table = "timemachine_days" if source == "days" else "listening_hours"
        src, params = sc.sources.rollup_sql("e.source_key")
        sql, more = where.sql(source) if where is not None else ("true", {})
        return _Part(source, f"FROM {table} e{{joins}} WHERE e.user_id = :user_id AND e.sealed{days}{src} AND {sql}",
                     {"user_id": sc.user_id, **bound, **params, **more}, beside=True)  # fmt: skip
    src, params = sc.sources.rollup_sql("m.source_key")
    only = src
    if sc.left_out is not None:
        only += " AND m.track_id IS NOT NULL"
    if tracks is not None:
        only += " AND m.track_id = ANY(CAST(:only_tracks AS uuid[]))"
        params["only_tracks"] = uuid_array(tracks)
    if sc.exclusions.recording_keys:
        only += " AND NOT (m.recording_key = ANY(:ex_keys))"
        params["ex_keys"] = sorted(sc.exclusions.recording_keys)
    inside, months = history._months_sql(m for a, b in spans for m in history.months_between(a, b))
    sql, more = where.sql("sums") if where is not None else ("true", {})
    return _Part("sums", f"FROM {_SUMS.format(where=inside + only)} e{{joins}} WHERE true{days} AND {sql}",
                 {"user_id": sc.user_id, **params, **bound, **months, **more}, beside=True)  # fmt: skip


# A recording's day as a row ``e``, with the names a play has. NULL: not known any more
_SUMS = (f"""(SELECT m.user_id, m.source_key, m.recording_key, m.track_id, m.external_recording_id AS ext_id,
    m.title AS title_s, m.artist AS artist_s, m.album AS album_s, m.month + (d.key::int - 1) AS day, {history.NO_HOUR} AS hour,
    {", ".join(f"''::text AS {name}" for name in counting.DIMENSIONS)}, NULL::uuid AS context_id, NULL::boolean AS play,
    NULL::boolean AS known, NULL::boolean AS done, NULL::boolean AS skip, NULL::boolean AS went_on,
    {", ".join(f"coalesce((d.value->>'{name}')::bigint, 0) AS {name}" for name in history.COUNT_NAMES)}
  FROM timemachine_months m CROSS JOIN LATERAL jsonb_each(m.by_day) d
  WHERE m.user_id = :user_id AND m.sealed{{where}})""")  # noqa: S608 - fixed SQL  # fmt: skip


def _plays(sc: HistoryScope, first: date, last: date, where: Condition | None,
           tracks: Sequence[uuid.UUID] | None) -> _Part:  # fmt: skip
    filters, params = history.raw_filters(sc)
    if tracks is not None:
        chosen = "le.track_id = ANY(CAST(:only_tracks AS uuid[]))"
        # for that many PostgreSQL would go through the plays of all their years in the index of the tracks; IS TRUE keeps it to
        # the plays of these days
        filters += f" AND ({chosen}) IS TRUE" if len(tracks) > MANY_TRACKS else f" AND {chosen}"
        params["only_tracks"] = uuid_array(tracks)
    condition, more = where.sql("plays") if where is not None else ("true", {})
    lo, hi = history.event_bounds(first, last)
    sql = f"""FROM (SELECT {counting.EVENT_SQL}, le.context_id AS context_id,
    le.continued_by IS NOT NULL AS went_on FROM listening_events le
  WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi{filters}) e{{joins}}
WHERE e.day BETWEEN :first AND :last AND {condition}"""  # noqa: S608 - fixed SQL, values are bound
    return _Part("plays", sql, {"user_id": sc.user_id, "tz": sc.tz, "lo": lo, "hi": hi, "first": first, "last": last,
                                **params, **more})  # fmt: skip


MANY_TRACKS = 1000
_PLAY_COLUMNS = ("e.track_id", "e.ext_id", "e.title_s", "e.artist_s")


class _Grouped:
    """The axes as columns of a SELECT from one part, and the way back from its rows."""

    def __init__(self, axes: Sequence[Axis], part: _Part) -> None:
        self.axes, self.source = list(axes), part.source
        self.columns: list[str] = []
        self.joins = ""
        self.params: dict[str, Any] = {}
        for axis in axes:
            if axis is not RECORDING:
                self.columns.append(axis.sql)
            elif part.source in _BY_KEY:
                self.columns.append("e.recording_key")
            else:
                self.columns += _PLAY_COLUMNS
            if axis.by is not None:
                name = f"x{len(self.params) // 2}"
                column, kind = ("track_id", "uuid") if axis.by == "recording" else (axis.by, "text")
                self.columns[-1] = axis.sql.replace("{x}", name)
                found, value = f"CAST(:{name}k AS {kind}[])", f"CAST(:{name}v AS int[])"
                if part.source != "plays":
                    # PostgreSQL knows nothing of what is in a list. It takes one of thousands for so many like values that it
                    # would rather look up every counted row than the list; of a list from a SELECT it expects a few
                    found, value = f"(SELECT {found})", f"(SELECT {value})"
                self.joins += f" LEFT JOIN unnest({found}, {value}) AS {name}(k, v) ON {name}.k = e.{column}"
                looked_up = uuid_array(axis.values[0]) if kind == "uuid" else axis.values[0]
                self.params.update({f"{name}k": looked_up, f"{name}v": axis.values[1]})
        self._names: dict[tuple[str | None, str | None], str] = {}

    @property
    def width(self) -> int:
        return len(self.columns)

    @property
    def group_by(self) -> str:
        return f" GROUP BY {', '.join(str(n + 1) for n in range(self.width))}" if self.columns else ""

    def key(self, row: Sequence[Any]) -> Key:
        if self.source in _BY_KEY or RECORDING not in self.axes:
            return tuple(row[: self.width])
        out: list[Any] = []
        at = 0
        for axis in self.axes:
            if axis is RECORDING:
                out.append(self.recording(*row[at : at + 4]))
                at += 4
            else:
                out.append(row[at])
                at += 1
        return tuple(out)

    def recording(
        self, track_id: uuid.UUID | None, ext_id: uuid.UUID | None, title: str | None, artist: str | None
    ) -> str:
        if track_id is not None or ext_id is not None:
            return keys.recording_key(track_id, ext_id, None, None)
        if (title, artist) not in self._names:
            self._names[(title, artist)] = keys.snapshot_key(title, artist)
        return self._names[(title, artist)]


def _run(db: Session, sql: Any, params: dict[str, Any]) -> Any:
    """Run a statement whose arrays can be long. After a few runs PostgreSQL may keep one plan for every array, made for a
    handful of values: joining five thousand then takes ten times as long. For the rest of the transaction it plans anew."""
    db.execute(text("SET LOCAL plan_cache_mode = force_custom_plan"))
    return db.execute(sql, params)


def _read(db: Session, part: _Part, grouped: _Grouped, select: str, tail: str) -> Sequence[Any]:
    """The rows, all at once: fetched one by one, a hundred thousand take longer to arrive than to count."""
    sql = part.sql.replace("{joins}", grouped.joins, 1)
    rows: Sequence[Any] = _run(
        db, text(f"SELECT {select} {sql}{tail}"), {**part.params, **grouped.params}
    ).all()
    return rows


def _counters(part: _Part, names: tuple[str, ...]) -> str:
    if part.source == "plays":
        return counting.counts_sql(names)
    return ", ".join(f"sum(e.{name})::bigint" for name in names)  # (the sum of a bigint is a numeric)


# --- counting --------------------------------------------------------------------------------------------------------------


def counts(
    db: Session,
    sc: HistoryScope,
    first: date,
    last: date,
    axes: Sequence[Axis],
    *,
    where: Condition | None = None,
    tracks: Sequence[uuid.UUID] | None = None,
    names: Sequence[str] = COUNTS,
) -> dict[Key, dict[str, int]]:
    """The counters ``names`` (:data:`COUNTS`) of every group that has a play or a start."""
    names = tuple(dict.fromkeys(("events", *names)))
    out: dict[Key, dict[str, int]] = {}
    for part in _parts(db, sc, first, last, _source(sc, axes, where, tracks), where, tracks):
        grouped = _Grouped(axes, part)
        select = ", ".join([*grouped.columns, _counters(part, names)])
        for row in _read(db, part, grouped, select, grouped.group_by):
            found = [int(v or 0) for v in row[grouped.width :]]
            if not found[0]:
                continue
            key = grouped.key(row)
            have = out.get(key)
            if have is None:
                out[key] = dict(zip(names, found, strict=True))
            else:
                for name, value in zip(names, found, strict=True):
                    have[name] += value
    return out


def by_recording(
    db: Session, sc: HistoryScope, first: date, last: date, axis: Axis, names: Sequence[str]
) -> dict[Any, dict[str, tuple[int, ...]]]:
    """:func:`counts` of every recording in each group of one axis, without more around the numbers than needed (a lifetime
    by quarters has hundreds of thousands): ``{value: {recording key: the counters, in the order of names}}``."""
    asked, axes = tuple(names), [axis, RECORDING]
    out: dict[Any, dict[str, tuple[int, ...]]] = defaultdict(dict)
    for part in _parts(db, sc, first, last, _source(sc, axes, None, None), None, None):
        grouped = _Grouped(axes, part)
        width = grouped.width
        for row in _read(
            db, part, grouped, ", ".join([*grouped.columns, _counters(part, asked)]), grouped.group_by
        ):
            value, key = grouped.key(row)
            found = tuple(row[width:])
            group = out[value]
            if (have := group.get(key)) is not None:
                found = tuple(a + b for a, b in zip(have, found, strict=True))
            group[key] = found
    return dict(out)


def _played(part: _Part) -> str:
    return " AND e.play" if part.source == "plays" else " AND e.plays > 0"


def different(
    db: Session,
    sc: HistoryScope,
    first: date,
    last: date,
    axes: Sequence[Axis],
    what: Axis = RECORDING,
    *,
    where: Condition | None = None,
    tracks: Sequence[uuid.UUID] | None = None,
) -> dict[Key, int]:
    """How many different values of ``what`` were played in each group: recordings (:data:`RECORDING`), or the artists, albums…
    of a :func:`lookup_axis`."""
    parts = _parts(db, sc, first, last, _source(sc, [*axes, what], where, tracks), where, tracks)
    out: dict[Key, int] = defaultdict(int)
    if len(parts) <= 1 or (
        any(a.calendar for a in axes) and not any(p.beside for p in parts)
    ):  # no other part has the same
        for part in parts:
            for key, count in _different_in(db, part, axes, what).items():
                out[key] += count
        return dict(out)
    found: set[Key] = set()
    rolled = _rolled(parts)
    for part in parts:
        if part is not rolled:
            found |= _pairs_in(db, part, axes, what)
    if rolled is None:
        for pair in found:
            out[pair[:-1]] += 1
        return dict(out)
    # The rest is in tens of thousands of rows: what was found in the plays is sent there instead
    whole = [*axes, what]
    grouped = _Grouped(whole, rolled)
    columns = ", ".join(f"{sql}{'::text' if a.kind == 'text' else ''} AS c{n}"
                        for n, (sql, a) in enumerate(zip(grouped.columns, whole, strict=True)))  # fmt: skip
    pushed = {f"p{n}": [pair[n] for pair in found] for n in range(len(whole))}
    arrays = ", ".join(f"CAST(:p{n} AS {a.kind}[])" for n, a in enumerate(whole))
    groups = [f"c{n}" for n in range(len(axes))]
    inner = rolled.sql.replace("{joins}", grouped.joins, 1) + _played(rolled)
    last_column = f"c{len(axes)}"
    stmt = text(f"""SELECT {"".join(g + ", " for g in groups)}count(*) FROM (
  SELECT DISTINCT {columns} {inner} UNION SELECT * FROM unnest({arrays})) d WHERE {last_column} IS NOT NULL
{"GROUP BY " + ", ".join(groups) if groups else ""}""")  # noqa: S608 - fixed SQL, values are bound
    for row in _run(db, stmt, {**rolled.params, **grouped.params, **pushed}):
        out[tuple(row[:-1])] = int(row[-1])
    return dict(out)


def _different_in(db: Session, part: _Part, axes: Sequence[Axis], what: Axis) -> dict[Key, int]:
    if RECORDING in axes:  # a recording can have rows under several names
        return _count(_pairs_in(db, part, axes, what))
    grouped, both = _Grouped(axes, part), _Grouped([*axes, what], part)
    counted = both.columns[-1]
    if what is RECORDING:
        counted = "e.recording_key" if part.source in _BY_KEY else "e.track_id"
    out: dict[Key, int] = defaultdict(int)
    select = ", ".join([*grouped.columns, f"count(DISTINCT {counted})"])
    for row in _read(db, part, both, select, _played(part) + grouped.group_by):
        if row[-1]:
            out[grouped.key(row)] += int(row[-1])
    if what is RECORDING and part.source == "plays":
        # Those known only by name: two spellings can be one recording, which only Python can tell
        for key, count in _count(_pairs_in(db, part, axes, what, more=" AND e.track_id IS NULL")).items():
            out[key] += count
    return dict(out)


def _count(pairs_: Iterable[Key]) -> dict[Key, int]:
    out: dict[Key, int] = defaultdict(int)
    for pair in pairs_:
        out[pair[:-1]] += 1
    return dict(out)


def _pairs_in(db: Session, part: _Part, axes: Sequence[Axis], what: Axis, *, more: str = "") -> set[Key]:
    grouped = _Grouped([*axes, what], part)
    rows = _read(db, part, grouped, "DISTINCT " + ", ".join(grouped.columns), _played(part) + more)
    return {key for row in rows if (key := grouped.key(row))[-1] is not None}


def pairs(
    db: Session,
    sc: HistoryScope,
    first: date,
    last: date,
    axes: Sequence[Axis],
    *,
    where: Condition | None = None,
    tracks: Sequence[uuid.UUID] | None = None,
) -> set[Key]:
    """Every group with every recording played in it: ``(a value per axis…, recording key)``. For few recordings (``tracks``)."""
    out: set[Key] = set()
    for part in _parts(db, sc, first, last, _source(sc, [*axes, RECORDING], where, tracks), where, tracks):
        out |= _pairs_in(db, part, axes, RECORDING)
    return out


# --- days and weeks with a play ----------------------------------------------------------------------------------------------


def days_played(
    db: Session,
    sc: HistoryScope,
    first: date,
    last: date,
    axes: Sequence[Axis],
    *,
    where: Condition | None = None,
    tracks: Sequence[uuid.UUID] | None = None,
) -> dict[Key, int]:
    """On how many different days each group was played."""
    source = _source(sc, axes, where, tracks)
    if source != "months":  # (the months have the days of each recording, as bits)
        source = _source(sc, axes, where, tracks, "day")
    parts = _parts(db, sc, first, last, source, where, tracks)
    rolled = _rolled(parts)
    out: dict[Key, int] = defaultdict(int)
    several = any(p.beside for p in parts)  # then only the counted months have days that no other part has
    found: set[Key] = set()
    for part in parts:
        if several and part is not rolled:
            grouped = _Grouped([*axes, _DAYS], part)
            rows = _read(db, part, grouped, "DISTINCT " + ", ".join(grouped.columns), _played(part))
            found |= {grouped.key(row) for row in rows}
            continue
        counted = _masked(db, part, axes) if part.source == "months" else _days_in(db, part, axes)
        for key, days in counted.items():
            out[key] += days
    for key, days in _count(found).items():
        out[key] += days
    return dict(out)


def _days_in(db: Session, part: _Part, axes: Sequence[Axis]) -> dict[Key, int]:
    grouped = _Grouped(axes, part)
    select = ", ".join([*grouped.columns, "count(DISTINCT e.day)"])
    out: dict[Key, int] = defaultdict(int)
    if (
        part.source == "plays" and RECORDING in axes
    ):  # two spellings can be one recording, so days can't be added up
        found = _Grouped([*axes, _DAYS], part)
        rows = _read(db, part, found, "DISTINCT " + ", ".join(found.columns), _played(part))
        return _count({found.key(row) for row in rows})
    for row in _read(db, part, grouped, select, _played(part) + grouped.group_by):
        if row[-1]:
            out[grouped.key(row)] += int(row[-1])
    return dict(out)


_DAYS = time_axis("day")
_MONTHS = Axis("e.month", frozenset({"month"}))


def _masked(db: Session, part: _Part, axes: Sequence[Axis]) -> dict[Key, int]:
    grouped = _Grouped([*axes, _MONTHS], part)
    inner = part.sql.replace("{joins}", grouped.joins, 1) + " AND e.day_mask <> 0"
    columns = ", ".join(f"{sql} AS c{n}" for n, sql in enumerate(grouped.columns))
    groups = [f"c{n}" for n in range(len(axes))]
    stmt = text(f"""SELECT {"".join(g + ", " for g in groups)}sum(bit_count(days::bit(31))) FROM (
  SELECT {columns}, bit_or(e.day_mask) AS days {inner}{grouped.group_by}) d
{"GROUP BY " + ", ".join(groups) if groups else ""}""")  # noqa: S608 - fixed SQL, values are bound
    rows = _run(db, stmt, {**part.params, **grouped.params})
    return {tuple(row[:-1]): int(row[-1]) for row in rows if row[-1]}


def weeks_played(
    db: Session,
    sc: HistoryScope,
    first: date,
    last: date,
    axes: Sequence[Axis],
    *,
    week_starts: str = "monday",
    where: Condition | None = None,
    tracks: Sequence[uuid.UUID] | None = None,
) -> dict[Key, int]:
    """In how many different weeks each group was played. A week can lie in two months, and so in two parts of the answer."""
    week = time_axis(f"week:{week_starts}")
    source = _source(sc, axes, where, tracks)
    found: set[Key] = set()
    out: dict[Key, int] = defaultdict(int)
    parts = _parts(
        db,
        sc,
        first,
        last,
        source if source == "months" else _source(sc, [*axes, week], where, tracks),
        where,
        tracks,
    )
    rolled = next((p for p in parts if p.source == "months"), None)
    for part in parts:
        if part is not rolled:
            grouped = _Grouped([*axes, week], part)
            rows = _read(db, part, grouped, "DISTINCT " + ", ".join(grouped.columns), _played(part))
            found |= {grouped.key(row) for row in rows}
    if rolled is None:
        return _count(found)
    grouped = _Grouped([*axes, _MONTHS], rolled)
    inner = rolled.sql.replace("{joins}", grouped.joins, 1) + " AND e.day_mask <> 0"
    columns = ", ".join(f"{sql}{'::text' if a.kind == 'text' else ''} AS c{n}"
                        for n, (sql, a) in enumerate(zip(grouped.columns, [*axes, _MONTHS], strict=True))
                        if a is not _MONTHS)  # fmt: skip
    groups = [f"c{n}" for n in range(len(axes))]
    weeks = _weeks_of(history.months_between(first, last), week_starts)
    pushed = {f"p{n}": [pair[n] for pair in found] for n in range(len(axes) + 1)}
    arrays = ", ".join(f"CAST(:p{n} AS {a.kind}[])" for n, a in enumerate([*axes, week]))
    stmt = text(f"""WITH d AS (SELECT {columns}{", " if columns else ""}e.month AS month, bit_or(e.day_mask) AS days
  {inner}{grouped.group_by}),
w AS (SELECT * FROM unnest(CAST(:wm AS date[]), CAST(:ww AS int[]), CAST(:wd AS int[])) AS w(month, week, days))
SELECT {"".join(g + ", " for g in groups)}count(DISTINCT week) FROM (
  SELECT {"".join(f"d.{g}, " for g in groups)}w.week FROM d JOIN w ON w.month = d.month AND (w.days & d.days) <> 0
  UNION ALL SELECT * FROM unnest({arrays})) q
{"GROUP BY " + ", ".join(groups) if groups else ""}""")  # noqa: S608 - fixed SQL, values are bound
    bound = {"wm": [m for m, _, _ in weeks], "ww": [w for _, w, _ in weeks], "wd": [d for _, _, d in weeks]}
    for row in _run(db, stmt, {**rolled.params, **grouped.params, **pushed, **bound}):
        if row[-1]:
            out[tuple(row[:-1])] = int(row[-1])
    return dict(out)


def _weeks_of(months: Iterable[date], week_starts: str) -> list[tuple[date, int, int]]:
    """``(month, its week's first day since 1970, the days of the month in it as bits)``."""
    out: dict[tuple[date, int], int] = defaultdict(int)
    shift = 3 if week_starts == "monday" else 4
    for month in months:
        day = month
        while day.month == month.month:
            number = day.toordinal() - _ORDINAL
            out[(month, number - (number + shift) % 7)] |= 1 << (day.day - 1)
            day += timedelta(days=1)
    return [(month, week, bits) for (month, week), bits in out.items()]


# --- what was played at all ----------------------------------------------------------------------------------------------------


def played_tracks(db: Session, sc: HistoryScope, first: date, last: date) -> set[uuid.UUID]:
    """Every library track started in the period."""
    out: set[uuid.UUID] = set()
    for part in _parts(db, sc, first, last, "months", None, None):
        sql = part.sql.replace("{joins}", "", 1)
        rows = db.execute(text(f"SELECT DISTINCT e.track_id {sql} AND e.track_id IS NOT NULL"), part.params)
        out.update(row[0] for row in rows)
    return out


def newest(
    db: Session,
    sc: HistoryScope,
    first: date,
    last: date,
    *,
    where: Condition | None = None,
    tracks: Sequence[uuid.UUID] | None = None,
    before: tuple[datetime, uuid.UUID] | None = None,
    limit: int = 50,
) -> list[tuple[datetime, uuid.UUID]]:
    """The latest plays and starts of a period, newest first: ``(when it started, its id)``. ``before``: go on after this one.
    Those that aren't kept one by one can't be listed: there are none before ``sc.sealed_before``, or few."""
    out: list[tuple[datetime, uuid.UUID]] = []
    for part in _parts(db, sc, first, last, "plays", where, tracks):
        if part.source != "plays":
            continue
        older = " AND (e.started_at, e.id) < (:before_at, :before_id)" if before is not None else ""
        sql = part.sql.replace("{joins}", "", 1)
        stmt = text(
            f"SELECT e.started_at, e.id {sql}{older} ORDER BY e.started_at DESC, e.id DESC LIMIT :rows"
        )
        bound = {"before_at": before[0], "before_id": before[1]} if before is not None else {}
        out += [(row[0], row[1]) for row in _run(db, stmt, {**part.params, **bound, "rows": limit})]
    return out


def first_with(db: Session, sc: HistoryScope, column: str) -> date | None:
    """The first day this was recorded, of the plays and starts that count here (one that's left out would give itself away):
    a column of what plays say about themselves, or the counter ``wall_events`` or ``covered_events``. None: never."""
    assert column in (*counting.DIMENSIONS, "wall_events", "covered_events")
    counter = column.endswith("_events")
    if sc.complete_through is None:
        bounds = history.first_last(db, sc)
        if bounds is None:
            return None
        start = bounds[0]
    else:  # nothing has it before the first rollup that does, whatever is left out, or the months that have to be read again
        src, params = sc.sources.rollup_sql()
        table, there = (
            ("timemachine_days", f"{column} > 0") if counter else ("listening_hours", f"{column} <> ''")
        )
        found = db.scalar(text(f"SELECT min(day) FROM {table} WHERE user_id = :u AND day < :until AND {there}{src}"),  # noqa: S608
                          {"u": sc.user_id, "until": sc.complete_through, **params})  # fmt: skip
        start = min(d for d in (found, *sc.dirty, sc.complete_through) if d is not None)
    counted = {"wall_events": "e.wall_ms", "covered_events": "e.covered_ms"}
    where = (Condition((f"({counted[column]} IS NOT NULL)",), frozenset({"play"}), (f"(e.{column} > 0)",)) if counter
             else negated(column_in(column, [""])))  # fmt: skip
    source, end, width = _source(sc, (), where, None), sc.today + timedelta(days=1), 31
    while start <= end:  # nearly always in the first stretch
        stop = min(end, start + timedelta(days=width))
        found = [db.scalar(text(f"SELECT min(e.day) {part.sql.replace('{joins}', '', 1)}"), part.params)
                 for part in _parts(db, sc, start, stop, source, where, None)]  # fmt: skip
        days: list[date] = [d for d in found if d is not None]
        if days:
            return min(days)
        start, width = stop + timedelta(days=1), width * 4
    return None


def names_of(db: Session, sc: HistoryScope) -> dict[str, list[tuple[str, str]]]:
    """Plays known only by their names: ``{recording key: the titles and artists it was played under}``."""
    src, params = history.raw_filters(sc, recordings=False)
    rows = db.execute(text(f"""SELECT DISTINCT coalesce(le.title_snapshot, ''), coalesce(le.artist_snapshot, '')
FROM listening_events le WHERE le.user_id = :user_id AND le.track_id IS NULL AND le.external_recording_id IS NULL{src}"""),  # noqa: S608
                      {"user_id": sc.user_id, "tz": sc.tz, **params})  # fmt: skip
    out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for title, artist in rows:
        out[keys.snapshot_key(title, artist)].append((title, artist))
    return dict(out)


@dataclass(frozen=True)
class Cost:
    """About how many rows a read goes through (:func:`cost`)."""

    rows: int
    source: Source


def cost(sc: HistoryScope, first: date, last: date, axes: Sequence[Axis], where: Condition | None,
         tracks: Sequence[uuid.UUID] | None, events: int) -> Cost:  # fmt: skip
    """What this takes, when the period has about ``events`` plays and starts (:func:`events_in`)."""
    source = _source(sc, axes, where, tracks)
    days = (last - first).days + 1
    if source == "days":
        return Cost(days, source)
    if source == "plays":
        return Cost(events, source)
    plan = history._plan(sc, first, last, grain="month" if source == "months" else "day")
    share = sum((b - a).days + 1 for a, b in plan.raw) / days  # how much of it isn't counted yet
    return Cost(round(events * share + events * (1 - share) / (4 if source == "months" else 6)), source)


def events_in(db: Session, sc: HistoryScope, first: date, last: date) -> int:
    """About how many plays and starts a period has: from what is counted, and of the days since then as they are."""
    total, after = 0, first
    if sc.complete_through is not None:
        total = int(db.scalar(text("SELECT sum(events) FROM timemachine_days WHERE user_id = :u AND day BETWEEN :a AND :b"),
                              {"u": sc.user_id, "a": first, "b": last}) or 0)  # fmt: skip
        after = max(first, sc.complete_through)
    elif sc.sealed_before is not None and first < sc.sealed_before:  # (beside the plays that came since)
        total = int(db.scalar(text("SELECT sum(events) FROM timemachine_days WHERE user_id = :u AND day BETWEEN :a AND :b "
                                   "AND sealed"), {"u": sc.user_id, "a": first, "b": last}) or 0)  # fmt: skip
    if after <= last:
        lo, hi = history.event_bounds(after, last)
        total += int(db.scalar(text("SELECT count(*) FROM listening_events WHERE user_id = :u AND started_at >= :lo "
                                    "AND started_at < :hi"), {"u": sc.user_id, "lo": lo, "hi": hi}) or 0)  # fmt: skip
    return total
