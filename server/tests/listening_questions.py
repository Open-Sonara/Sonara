"""Random questions about a random history (``listening_worlds.py``), answered in plain Python from the definitions: what the
dataset ``listening`` is held against. Nothing here uses the code that answers them.

``about(db, w)`` says what is known about the world's music (:class:`Music`), ``question(rng, music)`` makes a question,
``answer(w, music, question)`` counts it: ``{ids: {metric: value}}``.
"""

from __future__ import annotations

import random
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import product
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from sonara.models import Album, Device, RecordingVersionAssignment, TrackGenre, UserRating
from tests.blend_helpers import genre, like
from tests.listening_worlds import FIRST, LAST, Counted, World
from tests.timemachine_helpers import make_artist

Values = tuple[str, ...]


@dataclass
class Music:
    """What is known about each track, as the test made it: ``{dimension: {track id: its values}}``."""

    said: dict[str, dict[uuid.UUID, Values]]
    ratings: dict[uuid.UUID, int]
    liked: set[uuid.UUID]
    years: dict[uuid.UUID, int]
    phones: dict[str, str | None]  # device id -> group

    def of(self, dimension: str, e: Counted) -> Values:
        track = e.play.track.id if e.play.track is not None else None  # type: ignore[union-attr]
        if dimension == "track":
            return (str(track) if track is not None else e.key,)
        return self.said[dimension].get(track, ()) if track is not None else ()


def about(db: Session, w: World) -> Music:
    """Give the world's library genres, years, labels, versions, ratings and likes."""
    rock, pop = genre(db, "World rock"), genre(db, "World pop")
    punk = genre(db, "World punk", rock)
    people = {name: str(make_artist(db, name).id) for name in (*(f"Artist {n}" for n in range(5)), "Guest")}
    said: dict[str, dict[uuid.UUID, Values]] = defaultdict(dict)
    ratings, years = {}, {}
    for n, track in enumerate(w.tracks):
        i = track.id
        guest = (people["Guest"],) if n % 6 == 0 else ()
        said["artist"][i] = (people[f"Artist {n % 5}"], *guest)
        said["featured_artist"][i] = guest
        said["album"][i] = (str(track.album_id),)
        genres = {0: [rock], 1: [punk, pop], 2: []}[n % 3]
        db.add_all([TrackGenre(track_id=i, genre_id=g.id, source="embedded") for g in genres])
        said["genre"][i] = {0: (str(rock.id),), 1: (str(rock.id), str(pop.id)), 2: ()}[n % 3]
        said["subgenre"][i] = (str(punk.id),) if n % 3 == 1 else ()
        year = 1980 + 7 * n if n % 4 else None
        label = {0: "Big Records", 1: "big records", 2: "Small"}.get(n % 5)
        db.execute(update(Album).where(Album.id == track.album_id).values(release_year=year, label=label))
        said["release_year"][i] = (str(year),) if year else ()
        said["decade"][i] = (f"{year // 10 * 10}s",) if year else ()
        said["label"][i] = ({"Small": "small"}.get(label, "big records"),) if label else ()
        if year:
            years[i] = year
        status = {0: "confirmed", 1: "suggested", 2: "rejected"}.get(n % 4)
        if status:
            db.add(
                RecordingVersionAssignment(
                    track_id=i, version_slug="live", status=status, origin="user", confidence=1.0
                )
            )
        said["version_type"][i] = ("live",) if status in ("confirmed", "suggested") else ()
        if n % 2 == 0:
            ratings[i] = 1 + n % 5
            db.add(UserRating(user_id=w.user.id, track_id=i, rating=ratings[i]))
    like(db, w.user, *w.tracks[:4])
    phones = list(db.query(Device).filter(Device.user_id == w.user.id).order_by(Device.name))
    phones[0].group_name = "Pockets"
    db.commit()
    return Music(dict(said), ratings, {t.id for t in w.tracks[:4]}, years,
                 {str(p.id): p.group_name for p in phones})  # fmt: skip


# --- what a play says ---------------------------------------------------------------------------------------------------


def _week(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _ended(e: Counted) -> Values:
    if e.completed:
        return ("completed",)
    if e.skipped:
        return ("skipped",)
    if e.play.continued_by is not None:
        return ("continued",)
    return ("partial",) if e.is_play and e.known else ()


TIME: dict[str, Callable[[date], str]] = {
    "day": date.isoformat,
    "week": lambda d: _week(d).isoformat(),
    "month": lambda d: f"{d.year}-{d.month:02d}",
    "quarter": lambda d: f"{d.year}-Q{(d.month + 2) // 3}",
    "year": lambda d: str(d.year),
    "weekday": lambda d: str(d.isoweekday()),
    "day_of_month": lambda d: str(d.day),
    "month_of_year": lambda d: str(d.month),
}
SAID: dict[str, Callable[[Counted, Music], Values]] = {
    "hour": lambda e, _m: () if e.day_only else (str(e.hour),),
    "context_type": lambda e, _m: (e.play.context_type,) if e.play.context_type else (),
    "source_kind": lambda e, _m: (e.play.source_kind,) if e.play.source_kind else (),
    "client": lambda e, _m: (e.client,) if e.client else (),
    "device": lambda e, _m: (e.client[2:],) if e.client.startswith("d:") else (),
    "device_group": lambda e, m: (g,) if (g := m.phones.get(e.client[2:])) else (),
    "quality": lambda e, _m: (e.quality,) if e.quality else (),
    "network": lambda e, _m: (e.network,) if e.network else (),
    "outcome": lambda e, _m: _ended(e),
    "import_source": lambda e, _m: (e.source,) if e.source != "native" else (),
    "origin": lambda e, _m: ("sonara" if e.source == "native" else "imported",),
}
MUSIC = (
    "artist",
    "featured_artist",
    "album",
    "genre",
    "subgenre",
    "label",
    "release_year",
    "decade",
    "version_type",
    "track",
)
# where a play that says nothing has no row
SILENT = ("featured_artist", "subgenre", "device_group", "import_source")


def said_by(e: Counted, dimension: str, music: Music) -> Values:
    if dimension in TIME:
        return (TIME[dimension](e.day),)
    if dimension in SAID:
        return SAID[dimension](e, music)
    return music.of(dimension, e)


# --- questions ------------------------------------------------------------------------------------------------------------

METRICS = ("plays", "listened_ms", "starts", "completed", "partial", "skips", "wall_ms", "equivalent_plays", "unique_tracks",
           "unique_artists", "unique_albums", "unique_genres", "active_days", "average_per_day", "average_per_active_day",
           "plays_per_active_day", "completion_rate", "skip_rate", "replay_rate", "recent_plays", "consistency", "rating")  # fmt: skip
GRAINS = ("day", "week", "month", "quarter", "year")
Test = Callable[[Counted], bool]


@dataclass
class Question:
    metrics: list[str]
    dimensions: list[str]
    span: tuple[date, date]
    filters: dict[str, Any] | None = None
    fits: Test = field(default=lambda _e: True)
    on: Callable[[date], bool] = field(default=lambda _d: True)  # what its conditions say about the day alone


def _leaf(rng: random.Random, music: Music) -> tuple[dict[str, Any], Test]:
    """One condition and what it means."""
    kind = rng.random()
    if kind < 0.12:
        wanted = rng.random() < 0.5
        return {"field": "liked", "op": "eq", "value": wanted}, (
            lambda e: (e.play.track is not None and e.play.track.id in music.liked) == wanted)  # type: ignore[union-attr]  # fmt: skip
    if kind < 0.24:
        low, high = sorted((rng.randrange(1980, 2060), rng.randrange(1980, 2060)))
        op, value = rng.choice((("gte", low), ("lt", high), ("between", [low, high]), ("empty", None)))

        def year(e: Counted) -> bool:
            y = music.years.get(e.play.track.id) if e.play.track is not None else None  # type: ignore[union-attr]
            if op == "empty" or y is None:
                return op == "empty" and y is None
            return {"gte": y >= low, "lt": y < high, "between": low <= y <= high}[op]

        return {"field": "released", "op": op, **({} if value is None else {"value": value})}, year
    name = rng.choice((*MUSIC, *SAID, "weekday", "month_of_year", "day_of_month"))
    values: set[str] = set()
    if name == "track":
        values = {str(t) for t in music.said["artist"]} | {"x:" + str(uuid.uuid4())}
    elif name in MUSIC:
        values = {v for found in music.said[name].values() for v in found}
    elif name == "device":
        values = set(music.phones)
    else:
        values = {"hour": {"0", "1", "2", "22", "23", "14"}, "context_type": {"album", "playlist"}, "source_kind": {"mix", "radio"},
                  "client": {"c:web", "c:desktop", "l:Symfonium"}, "device_group": {"Pockets"}, "import_source": {"imported"},
                  "quality": {"lossless", "lossy", "transcoded"}, "network": {"local", "remote"}, "outcome": {"completed", "partial", "skipped", "continued"}, "origin": {"sonara", "imported"},
                  "weekday": {"1", "5", "6", "7"}, "month_of_year": {"3", "10", "11"},
                  "day_of_month": {"1", "9", "30", "31"}}[name]  # fmt: skip
    op = rng.choice(("eq", "ne", "in", "not_in", "empty", "not_empty"))
    if op in ("empty", "not_empty"):
        return {"field": name, "op": op}, lambda e: bool(said_by(e, name, music)) == (op == "not_empty")
    some = rng.sample(sorted(values), min(len(values), 1 if op in ("eq", "ne") else 3))

    def fits(e: Counted) -> bool:
        has = list(said_by(e, name, music)) + (list(said_by(e, "subgenre", music)) if name == "genre" else [])
        return bool(set(has) & set(some)) == (op in ("eq", "in"))

    return {"field": name, "op": op, "value": some if op in ("in", "not_in") else some[0]}, fits


Days = Callable[[date], bool]


def _any_day(_d: date) -> bool:
    return True


def _tree(rng: random.Random, music: Music, depth: int = 2) -> tuple[dict[str, Any], Test, Days | None, Days]:
    """Conditions with what they mean; what they say if they are about the day alone; and what they say of the day that always
    has to fit (``average_per_day`` counts only such days)."""
    if depth == 0 or rng.random() < 0.4:
        node, test = _leaf(rng, music)
        if node["field"] not in TIME:
            return node, test, None, _any_day
        name, op, value = TIME[node["field"]], node["op"], node.get("value")
        some = set(value) if isinstance(value, list) else {value}
        day = {"empty": lambda _d: False, "not_empty": _any_day}.get(
            op, lambda d: (name(d) in some) == (op in ("eq", "in"))
        )
        return node, test, day, day
    kind = rng.choice(("all", "any", "not"))
    parts = [_tree(rng, music, depth - 1) for _ in range(1 if kind == "not" else rng.randrange(2, 4))]
    tests = [part[1] for part in parts]
    days = [part[2] for part in parts if part[2] is not None]
    if kind == "not":
        only: Days | None = (lambda d: not days[0](d)) if days else None
        return {"not": parts[0][0]}, lambda e: not tests[0](e), only, only or _any_day
    whole = all if kind == "all" else any
    only = (lambda d: whole(day(d) for day in days)) if len(days) == len(parts) else None
    always = only or ((lambda d: all(part[3](d) for part in parts)) if kind == "all" else _any_day)
    return {kind: [part[0] for part in parts]}, lambda e: whole(test(e) for test in tests), only, always


def _calendar(rng: random.Random) -> tuple[dict[str, Any], Callable[[date], bool]]:
    """A condition on the calendar: one stretch, or several."""
    grain = rng.choice(GRAINS)
    a, b = sorted(FIRST + timedelta(days=rng.randrange((LAST - FIRST).days)) for _ in range(2))
    name = TIME[grain]
    low, high = name(a), name(b)
    op = rng.choice(("eq", "gte", "gt", "lte", "lt", "between", "in", "not_in", "ne"))
    value: Any = {"between": [low, high], "in": [low, high], "not_in": [low, high]}.get(op, low)
    test = {"eq": lambda v: v == low, "ne": lambda v: v != low, "gte": lambda v: v >= low, "gt": lambda v: v > low,
            "lte": lambda v: v <= low, "lt": lambda v: v < low, "between": lambda v: low <= v <= high,
            "in": lambda v: v in (low, high), "not_in": lambda v: v not in (low, high)}[op]  # fmt: skip
    return {"field": grain, "op": op, "value": value}, lambda d: test(name(d))


def question(rng: random.Random, music: Music) -> Question:
    dims = rng.sample((*MUSIC, *SAID, *TIME), rng.choice((0, 1, 1, 1, 2, 2, 3)))
    metrics = rng.sample(METRICS, rng.randrange(1, 6))
    if set(dims) & set(GRAINS):
        metrics = [m for m in metrics if m not in ("consistency", "recent_plays")] or ["plays"]
    a, b = sorted(
        FIRST - timedelta(days=20) + timedelta(days=rng.randrange((LAST - FIRST).days + 20)) for _ in range(2)
    )
    span = (FIRST, LAST) if rng.random() < 0.3 else (a.replace(day=1), b) if rng.random() < 0.3 else (a, b)
    if rng.random() < 0.35:
        return Question(metrics, dims, span)
    node, fits, _, always = _tree(rng, music)
    if rng.random() < 0.3:
        extra, on = _calendar(rng)
        return Question(metrics, dims, span, {"all": [node, extra]}, lambda e: fits(e) and on(e.day),
                        lambda d: always(d) and on(d))  # fmt: skip
    return Question(metrics, dims, span, node, fits, always)


# --- the plain answer --------------------------------------------------------------------------------------------------------


def _percent(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 2) if whole else None


def answer(w: World, music: Music, q: Question) -> dict[tuple[str | None, ...], dict[str, Any]]:
    inside = [e for e in w.events if q.span[0] <= e.day <= q.span[1] and q.fits(e)]
    groups: dict[tuple[str | None, ...], list[Counted]] = defaultdict(list)
    for e in inside:
        options = [said_by(e, d, music) or (() if d in SILENT else (None,)) for d in q.dimensions]
        for ids in product(*options):
            groups[ids].append(e)
    if not q.dimensions:
        groups.setdefault((), [])
    ordered = all(d in TIME or d == "hour" for d in q.dimensions)
    if not ordered and not {"starts", "skips", "skip_rate"} & set(q.metrics):
        groups = {ids: found for ids, found in groups.items() if any(e.is_play for e in found)}
    began = max(q.span[0], min(e.day for e in w.events))  # nothing was recorded before
    days = [began + timedelta(days=n) for n in range((q.span[1] - began).days + 1)]
    return {
        ids: {m: _measure(m, found, ids, q, days, music) for m in q.metrics} for ids, found in groups.items()
    }


def _measure(
    metric: str,
    found: list[Counted],
    ids: tuple[str | None, ...],
    q: Question,
    days: list[date],
    music: Music,
) -> Any:
    plays = [e for e in found if e.is_play]
    heard = sum(e.play.played_ms or 0 for e in found)
    active = {e.day for e in plays}
    known = [e for e in plays if e.known]

    def different(dimension: str) -> int:
        return len({v for e in plays for v in music.of(dimension, e)})

    def possible(d: date) -> bool:
        return q.on(d) and all(
            TIME[name](d) == i for name, i in zip(q.dimensions, ids, strict=True) if name in TIME
        )

    if metric == "plays":
        return len(plays)
    if metric == "listened_ms":
        return heard
    if metric == "starts":
        return len(found)
    if metric == "completed":
        return sum(e.completed for e in plays)
    if metric == "partial":
        return sum(not e.completed for e in known)
    if metric == "skips":
        return sum(e.skipped for e in found)
    if metric == "wall_ms":
        said = [e.play.wall_ms for e in found if e.play.wall_ms is not None]
        return sum(said) if said or not found else None
    if metric == "equivalent_plays":
        counts = [e.counts() for e in found]
        return round(sum(c["equivalent_milli"] for c in counts) / 1000, 2) if any(
            c["covered_events"] for c in counts) or not found else None  # fmt: skip
    if metric == "unique_tracks":
        return len({e.key for e in plays})
    if metric in ("unique_artists", "unique_albums", "unique_genres"):
        return different(metric.removeprefix("unique_").removesuffix("s"))
    if metric == "active_days":
        return len(active)
    if metric == "average_per_day":
        there = sum(possible(d) for d in days)
        return round(heard / there) if there else None
    if metric == "average_per_active_day":
        return round(heard / len(active)) if active else None
    if metric == "plays_per_active_day":
        return round(len(plays) / len(active), 2) if active else None
    if metric == "completion_rate":
        return _percent(sum(e.completed for e in known), len(known))
    if metric == "skip_rate":
        return _percent(sum(e.skipped for e in found), sum(e.known for e in found))
    if metric == "replay_rate":
        return _percent(len(plays) - len({e.key for e in plays}), len(plays))
    if metric == "recent_plays":
        return sum(e.day > q.span[1] - timedelta(days=30) for e in plays)
    if metric == "consistency":
        return _percent(len({_week(d) for d in active}), len({_week(d) for d in days if possible(d)}))
    assert metric == "rating"
    rated = {e.play.track.id: music.ratings[e.play.track.id] for e in plays  # type: ignore[union-attr]
             if e.play.track is not None and e.play.track.id in music.ratings}  # type: ignore[union-attr]  # fmt: skip
    return round(sum(rated.values()) / len(rated), 2) if rated else None
