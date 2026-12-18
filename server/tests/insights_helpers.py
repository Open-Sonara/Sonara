"""Sonara Insights test helpers (Phase 43). Nothing here contacts the internet; rows are inserted directly and committed.

**People and music** (from ``blend_helpers`` and ``timemachine_helpers``, re-exported)

* ``make_user(db, "ana", role="user"|"restricted"|"admin", tz=…, hide_explicit=False)``, ``set_timezone``,
  ``private_session(db, user, start, end)``, ``deactivate``, ``like``, ``rate``.
* ``song(db, title, artist=…, album=…, genres=[…], year=…, versions=[…], moods=[…], bpm=…, energy=…, file=True)``,
  ``genre``, ``work``, ``make_source`` (an import), ``make_external`` (a recording that isn't in the library).
* ``small_library(db)``: twelve tracks of four artists with genres, years, features, versions and files (:class:`Library`).

**Plays**

* ``listen(db, user, Listen(track, at, …), …)``: plays with every column there is (device, client, source, positions, speed,
  offline…). ``at``: an aware datetime, a wall-clock time in the person's zone (naive), or a date (an import that only
  knows the day). ``imported(db, user, source, track, at, ms=None)`` makes one of an import.
* ``days(db, user, {date: plays}, track=…)``: so many plays at noon of each day. ``rebuild_now(db, user, now=…)`` builds
  the rollups, ``forget_rollups`` drops them, ``both_ways`` compares.

**Asking**

* ``ask(db, user, metrics, dimensions, period=…, **query)``: the answer of the query engine, never from the cache.
* ``tracks_behind(db, user, ItemsRequest(…))``: the recordings behind a filter.
* ``rows(answer, metric)``: ``{id: value}`` (several dimensions: tuples of ids); ``totals(answer)``.
* ``with facts(Fact(…), …) as ds:`` a dataset ``test_facts`` over facts in memory that has everything a dataset can have:
  metrics that add up and that don't, one with a permission of its own, overlapping, ordered, secret and personal
  dimensions, coverage, estimates and slowness (``ds.cost``, ``ds.sleep_s``, ``ds.big``).

**What happened**

* ``run_jobs_inline(dispatched)``: run the queued Insights jobs in-process until none are left; their statuses.
* ``with recorded_signals() as seen:`` … ``seen.names``, ``seen.of("report_finished")``, ``seen.sent`` [(name, user id, data)].
* ``with recorded_events(monkeypatch) as seen:`` realtime events ``seen.realtime`` and hook events ``seen.hooks``.
* ``foundation_only(monkeypatch)``: only the foundation's signal handlers and tick steps run.
* ``set_settings(db, …)`` (server group ``insights``), ``set_preferences(db, user, …)``.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import insert, text
from sqlalchemy.orm import Session

from sonara.models import Device, Genre, ListeningEvent, MigrationSource, Track, User, UserPreferences
from sonara.services.insights.query import (
    Context,
    Coverage,
    Dataset,
    Dimension,
    Field,
    InsightsQuery,
    Item,
    Items,
    ItemsRequest,
    Metric,
    Period,
    Plan,
    Row,
    Table,
    datasets,
    filters,
    periods,
)
from tests.blend_helpers import (
    Events,
    deactivate,
    genre,
    like,
    private_session,
    rate,
    recorded_events,
    song,
    work,
)
from tests.timemachine_helpers import (
    EAST,
    PASSWORD,
    WEST,
    both_ways,
    forget_rollups,
    make_album,
    make_artist,
    make_external,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    seed_aggregate,
    set_timezone,
)

__all__ = [
    "EAST",
    "PASSWORD",
    "WEST",
    "Events",
    "Fact",
    "Facts",
    "Library",
    "Listen",
    "Signals",
    "ask",
    "both_ways",
    "days",
    "deactivate",
    "facts",
    "forget_rollups",
    "foundation_only",
    "genre",
    "imported",
    "like",
    "listen",
    "make_album",
    "make_artist",
    "make_device",
    "make_external",
    "make_source",
    "make_track",
    "make_user",
    "private_session",
    "rate",
    "rebuild_now",
    "recorded_events",
    "recorded_signals",
    "rows",
    "run_jobs_inline",
    "seed_aggregate",
    "set_preferences",
    "set_settings",
    "set_timezone",
    "small_library",
    "song",
    "totals",
    "tracks_behind",
    "work",
]

NOW = datetime(2026, 3, 18, 12, 0, tzinfo=UTC)  # a Wednesday; what most tests take for "now"


# --- settings -------------------------------------------------------------------------------------------------------


def set_settings(db: Session, **values: Any) -> None:
    """Change the server's ``insights`` settings group (validated, committed, cache forgotten)."""
    from sonara.services import settings as settings_service
    from sonara.services.insights import config
    from sonara.services.settings import InsightsSettings

    current = settings_service.get_group(db, "insights", InsightsSettings).model_dump()
    settings_service.put_group(db, "insights", InsightsSettings.model_validate({**current, **values}))
    db.commit()
    config.invalidate()


def set_preferences(db: Session, user: User, **changes: Any) -> None:
    """Change the person's Insights preferences (validated, committed)."""
    from sonara.services.insights import preferences

    preferences.update(db, user, changes)
    db.commit()


# --- music ----------------------------------------------------------------------------------------------------------


@dataclass
class Library:
    """``tracks`` by title ("Alpha 1" to "Delta 3"), ``artists`` by name, ``genres`` by name."""

    tracks: dict[str, Track]
    artists: dict[str, uuid.UUID]
    genres: dict[str, Genre]

    def __getitem__(self, title: str) -> Track:
        return self.tracks[title]


def small_library(db: Session) -> Library:
    """Four artists with three tracks each: Alpha (rock, 1990s), Beta (electronic, 2010s, one remix), Gamma (no genre, no
    year, no features: nothing is known about it), Delta (rock and electronic, featuring Alpha, one explicit)."""
    rock, electronic = genre(db, "Test rock"), genre(db, "Test electronic")
    found: dict[str, Track] = {}
    plain: dict[str, Any]
    for name, plain in (
        ("Alpha", {"genres": [rock], "year": 1994, "bpm": 120.0, "energy": 0.8, "danceability": 0.4}),
        ("Beta", {"genres": [electronic], "year": 2015, "bpm": 128.0, "energy": 0.6, "danceability": 0.9}),
        ("Gamma", {}),
        ("Delta", {"genres": [rock, electronic], "year": 2021, "bpm": 95.0, "energy": 0.3, "danceability": 0.5,
                   "featured": ["Alpha"]}),
    ):  # fmt: skip
        album = make_album(db, f"{name} album", name)
        for n in (1, 2, 3):
            title = f"{name} {n}"
            found[title] = song(
                db, title, artist=name, album=album, file=True, duration_ms=180_000 + n * 20_000,
                versions=["remix"] if title == "Beta 3" else (), explicit=title == "Delta 3", **plain,
            )  # fmt: skip
    artists = {t.artist_links[0].artist.name: t.artist_links[0].artist_id for t in found.values()}
    return Library(found, artists, {"rock": rock, "electronic": electronic})


# --- plays ----------------------------------------------------------------------------------------------------------


def make_device(db: Session, user: User, name: str = "Kitchen", kind: str = "browser") -> Device:
    row = Device(user_id=user.id, name=name, device_type=kind)
    db.add(row)
    db.commit()
    return row


@dataclass
class Listen:
    """One play. ``ms``: media time heard (None: the import doesn't know). ``counted``, ``completed`` and ``skipped``
    follow from ``ms`` and the track's length by Sonara's defaults unless given. ``more``: any other column
    (``client="web"``, ``device_id=…``, ``source_kind="mix"``, ``wall_ms=…``, ``speed=1.5``, ``offline=True``)."""

    track: Track | None
    at: datetime | date
    ms: int | None = 180_000
    duration_ms: int | None = None
    counted: bool | None = None
    completed: bool | None = None
    skipped: bool | None = None
    source: MigrationSource | None = None
    title: str | None = None
    artist: str | None = None
    more: Mapping[str, Any] = field(default_factory=dict)


def _started(at: datetime | date, zone: ZoneInfo) -> tuple[datetime, str | None]:
    if not isinstance(at, datetime):
        return datetime.combine(at, time.min, tzinfo=UTC), "day"
    return (at if at.tzinfo else at.replace(tzinfo=zone)).astimezone(UTC), None


def listen(db: Session, user: User, *played: Listen) -> list[uuid.UUID]:
    """Insert plays (bulk, committed). Returns their ids in order."""
    prefs = db.get(UserPreferences, user.id)
    zone = ZoneInfo(prefs.timezone if prefs and prefs.timezone else "UTC")
    columns: list[dict[str, Any]] = []
    for item in played:
        started, precision = _started(item.at, zone)
        length = item.duration_ms or (item.track.duration_ms if item.track else None)
        known = item.ms is not None and length is not None
        counted = item.counted if item.counted is not None else (
            item.ms is None or item.ms >= min(30_000, (length or 60_000) // 2))  # fmt: skip
        completed = item.completed if item.completed is not None else (
            counted and known and (item.ms or 0) >= 0.9 * (length or 0))  # fmt: skip
        ended = (
            started + timedelta(milliseconds=item.ms) if item.ms is not None and precision is None else None
        )
        event_id = uuid.uuid4()
        columns.append({
            "id": event_id, "user_id": user.id, "track_id": item.track.id if item.track else None,
            "client_event_id": f"in-{event_id.hex}", "started_at": started, "ended_at": ended,
            "played_ms": item.ms or 0, "duration_ms": length, "counted": counted, "completed": completed,
            "skipped": item.skipped if item.skipped is not None else (not counted and known),
            "origin": "migration" if item.source else None,
            "migration_source_id": item.source.id if item.source else None, "time_precision": precision,
            "duration_source": None if item.source is None else "unknown" if item.ms is None else "source",
            "title_snapshot": item.title, "artist_snapshot": item.artist, **item.more,
        })  # fmt: skip
    for one in columns:  # each its own statement: rows may have different columns
        db.execute(insert(ListeningEvent).values(**one))
    db.commit()
    return [c["id"] for c in columns]


def imported(
    db: Session, user: User, source: MigrationSource, track: Track | None, at: datetime | date, ms: int | None = None,
    **more: Any,
) -> uuid.UUID:  # fmt: skip
    """One imported play; by default one whose length the source didn't know."""
    return listen(db, user, Listen(track, at, ms, source=source, **more))[0]


def days(
    db: Session, user: User, played: Mapping[date, int], track: Track | None = None, ms: int = 180_000
) -> Track:
    """So many plays on each day, from noon on (the person's time), four minutes apart."""
    track = track or make_track(db, f"Song {uuid.uuid4().hex[:6]}")
    listen(db, user, *(
        Listen(track, datetime.combine(day, time(12)) + timedelta(minutes=4 * n), ms)
        for day, count in played.items() for n in range(count)
    ))  # fmt: skip
    return track


# --- asking ---------------------------------------------------------------------------------------------------------


def ask(
    db: Session,
    user: User,
    metrics: Sequence[str] = ("plays",),
    dimensions: Sequence[str] = (),
    *,
    dataset: str = "history_days",
    period: str | tuple[date, date] | Mapping[str, Any] = "last_30",
    now: datetime | None = NOW,
    fresh: bool = True,
    via_key: bool = False,
    background: bool = False,
    **query: Any,
) -> dict[str, Any]:
    """Ask the engine. ``period``: a preset, two dates, or the period as JSON. ``**query``: the other fields of a
    query (``compare``, ``filters``, ``sort=[{"by": …}]``, ``limit``, ``offset``, ``other``)."""
    from sonara.services.insights import query as engine

    asked = InsightsQuery.model_validate(
        {"dataset": dataset, "metrics": list(metrics), "dimensions": list(dimensions), "period": _period(period),
         **query}
    )  # fmt: skip
    return engine.run(db, user, asked, via_key=via_key, background=background, fresh=fresh, now=now)


def _period(value: str | tuple[date, date] | Mapping[str, Any]) -> Any:
    if isinstance(value, str):
        return Period.model_validate({"preset": value})
    if isinstance(value, tuple):
        return Period.model_validate({"from": value[0], "to": value[1]})
    return Period.model_validate(dict(value))


def tracks_behind(
    db: Session, user: User, request: ItemsRequest, *, now: datetime | None = NOW
) -> dict[str, Any]:
    """The recordings behind a filter (``query.items``)."""
    from sonara.services.insights import query as engine

    return engine.items(engine.context(db, user, now=now), request)


def rows(answer: Mapping[str, Any], metric: str, what: str = "value") -> dict[Any, Any]:
    """``{id: value}``, in the order of the answer; with several dimensions the ids are tuples. ``what``: ``value``,
    ``previous``, ``change``, ``percent``."""
    out = {}
    for row in answer["rows"]:
        ids = tuple(key["id"] for key in row["keys"].values())
        out[ids[0] if len(ids) == 1 else ids] = row["values"][metric][what]
    return out


def totals(answer: Mapping[str, Any], what: str = "value") -> dict[str, Any]:
    return {key: value[what] for key, value in answer["totals"].items()}


# --- a dataset with everything ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Fact:
    """``n`` plays of ``ms`` each, by ``who``. ``color`` None: not known. ``tags``: it counts for each."""

    day: date
    color: str | None = "red"
    n: int = 1
    ms: int | None = 1_000
    tags: tuple[str, ...] = ()
    hour: int = 12
    size: str = "small"
    who: str = "ana"
    artist: str | None = None
    length: float | None = None


class Facts(Dataset):
    """``test_facts``: see the module. ``big``: it sorts and cuts itself and says how many rows there are, like a dataset
    with a hundred thousand of them."""

    key = "test_facts"
    label = "Test facts"
    evidence = "plays"
    tiebreak = "time"
    has_items = True
    metrics = (
        Metric("plays", "Plays"),
        Metric("time", "Time", "ms", definition="listened_ms"),
        Metric("people", "People", additive=False, zero=True),
        Metric("rate", "Long ones", "percent", additive=False, basis="estimated"),
        Metric("secret", "Secret", "bytes", permission="storage.manage"),
    )
    dimensions = (
        Dimension("color", "Color"),
        Dimension("tag", "Tag", overlaps=True),
        Dimension("day", "Day", "time", grain="day"),
        Dimension("week", "Week", "time", grain="week"),
        Dimension("month", "Month", "time", grain="month"),
        Dimension("hour", "Hour", "cyclic", values=tuple((f"{h:02d}", f"{h}:00") for h in range(24))),
        Dimension("size", "Size", "bucket", values=(("small", "Small"), ("large", "Large"))),
        Dimension("artist", "Artist", "entity", entity="artist", subject="music"),
        Dimension("listener", "Person", subject="person", permission="storage.manage"),
        Dimension("vault", "Vault", permission=("vault.manage", "storage.manage"), filterable=False),
    )
    fields = (
        Field("length", "Length", "number", minimum=0, maximum=100, unit="count"),
        Field("note", "Note", "text", permission="system.view"),
        Field("long", "Long", "bool"),
    )

    def __init__(self, found: Iterable[Fact]) -> None:
        self.facts = list(found)
        self.cost = 0
        self.sleep_s = 0.0
        self.big = False
        self.runs = 0

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return self.cost

    def version(self, ctx: Context) -> str:
        return str(hash(tuple(self.facts)))

    def first_day(self, ctx: Context) -> date | None:
        return min((f.day for f in self.facts), default=None)

    def _ids(self, ctx: Context, fact: Fact, key: str) -> tuple[str | None, ...]:
        if key == "tag":
            return fact.tags or (None,)
        if key in periods.GRAINS:
            return (periods.bucket(key, fact.day, ctx.week_starts),)
        if key == "hour":
            return (f"{fact.hour:02d}",)
        if key == "listener":
            return (fact.who,)
        if key == "vault":
            return ("here",)
        if key == "long":
            return (bool(fact.length and fact.length > 50),)  # type: ignore[return-value]
        return (getattr(fact, key, None),)

    def _matching(self, ctx: Context, plan: Plan) -> Iterator[Fact]:
        for fact in self.facts:
            if plan.span.first <= fact.day <= plan.span.last and filters.matches(
                plan.filters, lambda name, f=fact: self._ids(ctx, f, name)[0]  # type: ignore[misc]
            ):  # fmt: skip
                yield fact

    def run(self, ctx: Context, plan: Plan) -> Table:
        self.runs += 1
        if self.sleep_s:
            ctx.db.execute(text("SELECT pg_sleep(:s)"), {"s": self.sleep_s})
        groups: dict[tuple[str | None, ...], list[Fact]] = defaultdict(list)
        if not plan.dimensions:
            groups[()] = []
        known = total = 0
        for fact in self._matching(ctx, plan):
            total += fact.n
            known += fact.n if fact.color is not None else 0
            ids: list[tuple[str | None, ...]] = [()]
            for key in plan.dimensions:
                ids = [(*head, value) for head in ids for value in self._ids(ctx, fact, key)]
            for row in ids:
                if all(row[plan.dimension(key)] in only for key, only in plan.only.items()):
                    groups[row].append(fact)
        found = [Row(ids, self._values(facts, plan.metrics)) for ids, facts in groups.items()]
        coverage = [Coverage("color", known, total)] if "color" in plan.dimensions and known < total else []
        if not (self.big and plan.limit is not None and plan.dimensions):
            return Table(found, coverage=coverage)
        by, direction = plan.sort[0] if plan.sort else (plan.metrics[0], "desc")
        sign = -1 if direction == "desc" else 1
        found.sort(key=lambda r: (r.ids[0] is None, sign * (r.values[by] or 0), str(r.ids)))
        page = found[plan.offset : plan.offset + plan.limit]
        return Table(page, complete=False, total_rows=len(found), coverage=coverage)

    def _values(self, found: list[Fact], wanted: tuple[str, ...]) -> dict[str, Any]:
        plays = sum(f.n for f in found)
        times = [f.n * f.ms for f in found if f.ms is not None]
        values: dict[str, Any] = {
            "plays": plays, "time": sum(times) if times or not found else None, "secret": plays * 7,
            "people": len({f.who for f in found}),
            "rate": round(100 * sum(f.n for f in found if f.size == "large") / plays, 1) if plays else None,
        }  # fmt: skip
        return {key: values[key] for key in wanted}

    def items(self, ctx: Context, plan: Plan) -> Items:
        found = [Item(f"f:{i}", None, f"Fact {i}", values={"plays": f.n})
                 for i, f in enumerate(self._matching(ctx, plan))]  # fmt: skip
        return Items(found[plan.offset : plan.offset + (plan.limit or 50)], len(found))


class AdminFacts(Facts):
    key = "test_admin"
    label = "Test server"
    permission = "storage.manage"
    scope = "administrative"


@contextmanager
def facts(*found: Fact, admin: bool = False) -> Iterator[Facts]:
    """The dataset ``test_facts`` (``admin``: ``test_admin``, which needs ``storage.manage``) inside the block."""
    datasets.load()
    ds = (AdminFacts if admin else Facts)(found)
    datasets.register(ds)
    try:
        yield ds
    finally:
        datasets.unregister(ds.key)


# --- what happened --------------------------------------------------------------------------------------------------


def run_jobs_inline(dispatched: list[tuple[str, dict[str, Any]]], *, limit: int = 100) -> list[str]:
    """Run the captured ``insights.job`` messages in this process (new ones included); returns their statuses."""
    from sonara.services.insights import jobs

    statuses: list[str] = []
    for _ in range(limit):
        index = next((i for i, (name, _) in enumerate(dispatched) if name == jobs.TASK), None)
        if index is None:
            return statuses
        _, kwargs = dispatched.pop(index)
        statuses.append(jobs.run(uuid.UUID(kwargs["job_id"]), worker_id="test"))
    raise AssertionError(f"more than {limit} Insights job runs: is a job re-enqueueing itself forever?")


run_jobs_inline.__test__ = False  # type: ignore[attr-defined]


@dataclass
class Signals:
    sent: list[tuple[str, uuid.UUID | None, Any]] = field(default_factory=list)

    @property
    def names(self) -> list[str]:
        return [name for name, _, _ in self.sent]

    def of(self, name: str) -> list[Any]:
        return [data for sent, _, data in self.sent if sent == name]


@contextmanager
def recorded_signals() -> Iterator[Signals]:
    """Every Insights signal sent inside the block, in order, with whom it is about and its payload."""
    from sonara.services.insights import signals

    seen = Signals()
    recorders = []
    for name in signals.PAYLOADS:

        def record(db: Session, user_id: uuid.UUID | None, data: Any, *, _name: str = name) -> None:
            seen.sent.append((_name, user_id, data))

        record.__qualname__ = f"recorded_signals.{name}"
        recorders.append(signals.on(name, order=-1000)(record))
    try:
        yield seen
    finally:
        for recorder in recorders:
            signals.off(recorder)


def foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave out the signal handlers and tick steps of the other areas for this test (in an autouse fixture)."""
    from sonara.services.insights import jobs, signals, tick

    jobs.load_modules()
    mine = {f"sonara.services.insights.{name}" for name in ("events", "notify", "tick")}
    kept = {n: [r for r in found if r.fn.__module__ in mine] for n, found in signals._handlers.items()}
    monkeypatch.setattr(signals, "_handlers", kept)
    monkeypatch.setattr(tick, "_steps", {n: s for n, s in tick._steps.items() if s.fn.__module__ in mine})
