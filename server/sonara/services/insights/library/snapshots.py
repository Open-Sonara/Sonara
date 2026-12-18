"""Counting the library once a day, and reading what was counted (decisions §12).

The job ``snapshot`` counts every section of :data:`SECTIONS` over the whole library and stores it in the day's row of
``library_snapshots``, beside the ``totals`` and ``files`` the server's own numbers keep there. Each section has its own
``at``: pages say when it was counted. "Check again" starts the same job. Only the last ``utilization`` is kept, which is
about people.

:func:`read` gives a section to a page:

* **the stored one** to whoever sees the whole library;
* **counted while they wait** for people with library restrictions, over what they may see (kept for an hour), and for
  everybody on a small library that hasn't been counted yet;
* **none** otherwise, with the reason: it is being counted, or it would take too long.

When the completeness score is ``insights.completeness_drop_points`` lower than on the last day before, the signal
``completeness_dropped`` goes out, once a day at most. Two scores are only compared when they were calculated alike: the
same version and the same parts (turning a service off isn't a drop).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import Float, Integer, func, select, update
from sqlalchemy.orm import Session

from sonara.core import cache
from sonara.core.errors import QueryTooHeavy
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import InsightsJob, LibrarySnapshot, Track
from sonara.services import restrictions
from sonara.services.insights import config, jobs, ledger, scope, signals, tick
from sonara.services.insights.library import health, quality, statistics, utilization
from sonara.services.insights.library.checks import Reader
from sonara.services.insights.query import engine
from sonara.services.insights.query.context import Context
from sonara.services.library import snapshots

__all__ = [
    "JOB_KEY",
    "SECTIONS",
    "SMALL",
    "Section",
    "active",
    "generation",
    "history",
    "read",
    "restricted",
    "start",
]

JOB_KEY = "snapshot:library"
PERMISSION = "library.manage"  # who sees the job
SMALL = 20_000  # tracks a request may count when nothing is stored yet
LIVE_TTL_S = 3600  # what was counted for a person with restrictions
FIRST_TTL_S = 300  # what was counted because nothing was stored yet
TOO_LARGE_TTL_S = 900  # that it took too long: nobody should wait for it again with every page
CACHE = "insights.library"

Progress = Callable[[float], None]

SECTIONS: dict[str, Callable[[Reader, Progress | None], dict[str, Any]]] = {
    "statistics": lambda reader, _: statistics.count(reader),
    "health": lambda reader, progress: health.count(reader, progress=progress),
    "quality": lambda reader, progress: quality.count(reader, progress=progress),
    "utilization": lambda reader, _: utilization.everybody(reader),
}
VERSIONS = {"health": health.VERSION}


# --- counting -----------------------------------------------------------------------------------------------------------


@jobs.handler("snapshot")
def _count(ctx: jobs.JobContext) -> dict[str, Any]:
    """Counts what a run before this one hadn't finished."""
    done = [name for name in ctx.progress.get("done", ()) if name in SECTIONS]
    for n, (name, count) in enumerate(SECTIONS.items()):
        if name in done:
            continue
        ctx.step(name)

        def progress(percent: float, n: int = n) -> None:
            ctx.checkpoint(percent=round(100 * (n + percent / 100) / len(SECTIONS)))

        found = count(Reader(ctx.db), progress)
        if name == "health":
            _tell_drop(ctx.db, found)
        snapshots.store(ctx.db, {name: {**found, "at": utc_iso(utcnow())}})
        if name == "utilization":
            _forget_before_today(ctx.db)
        done.append(name)
        ctx.checkpoint(percent=round(100 * (n + 1) / len(SECTIONS)), done=list(done))
    cache.bump(CACHE)
    return {"sections": len(done)}


def _forget_before_today(db: Session) -> None:
    """What anybody plays is kept for one day only: nobody who turned their history off since should still be in it."""
    row = LibrarySnapshot
    db.execute(update(row).where(row.root_id.is_(None), row.day < utcnow().date(), row.data.has_key("utilization"))
               .values(data=row.data.op("-")("utilization")).execution_options(synchronize_session=False))  # fmt: skip


def start(db: Session, *, origin: str = "system", actor_id: Any = None) -> tuple[InsightsJob, bool]:
    """Count the library now, or the job that is doing it."""
    return jobs.create_or_get(
        db, "snapshot", permission=PERMISSION, job_key=JOB_KEY, origin=origin, actor_id=actor_id
    )


def active(db: Session) -> InsightsJob | None:
    return jobs.active(db, JOB_KEY)


@tick.step("library.snapshot", every=timedelta(hours=1))
def _daily(db: Session, now: datetime) -> int:
    today = select(LibrarySnapshot.data).where(
        LibrarySnapshot.root_id.is_(None), LibrarySnapshot.day == now.date()
    )
    if SECTIONS.keys() <= (db.scalar(today) or {}).keys():
        return 0
    return int(start(db, origin="schedule")[1])


def _tell_drop(db: Session, found: dict[str, Any]) -> None:
    """Compares with the last day before today, so checking again the same day compares with the same."""
    points, score, today = config.settings(db).completeness_drop_points, found["score"], utcnow().date()
    if not points or score is None:
        return
    stored = LibrarySnapshot.data["health"]
    before = db.scalar(
        select(stored).where(LibrarySnapshot.root_id.is_(None), LibrarySnapshot.day < today,
                             LibrarySnapshot.data.has_key("health"))
        .order_by(LibrarySnapshot.day.desc()).limit(1)
    )  # fmt: skip
    if before is None or before["score"] is None or alike(before) != alike(found):
        return
    if before["score"] - score >= points and ledger.once(db, None, "completeness_dropped", "library", today):
        signals.send(db, "completeness_dropped", None, check="completeness", before=before["score"], after=score,
                     missing=found["tracks"] - found["complete"])  # fmt: skip


def alike(found: dict[str, Any]) -> tuple[Any, ...]:
    return (found["version"], *sorted(p["key"] for p in found["parts"] if p["counted"]))


# --- reading --------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Section:
    """``data`` None: there is nothing to show, ``state`` says why (``counting``, ``too_large``). ``live``: counted for
    this person, over what they may see. ``counting``: a job is counting the library right now, ``percent`` of it is done."""

    state: str
    data: dict[str, Any] | None = None
    computed_at: str | None = None
    live: bool = False
    counting: bool = False
    percent: float | None = None


def restricted(db: Session) -> bool:
    """Whether the session shows only part of the library (call it inside ``scope.as_person``)."""
    current = restrictions.current(db)
    return current is not None and current.active


def generation() -> int:
    """Goes up each time the library was counted: part of the key of every answer that rests on it."""
    return cache.generation(CACHE)


def read(ctx: Context, name: str, *, inside: bool = False) -> Section:
    """``inside``: a dataset asks while the engine counts. Then the time limit and the rate limit are the engine's, and
    nothing may be written: the job that counts the library is started by the page or by the schedule."""
    with scope.as_person(ctx.db, ctx.user):
        return _read(ctx, name, inside)


def _read(ctx: Context, name: str, inside: bool) -> Section:
    db = ctx.db
    partly = restricted(db)
    job = active(db)
    running: dict[str, Any] = {
        "counting": job is not None,
        "percent": (job.progress or {}).get("percent") if job is not None else None,
    }
    if not partly:
        row = snapshots.latest(db, section=name)
        found = row.data[name] if row is not None else None
        if found is not None and found.get("version") == VERSIONS.get(name):
            return Section("ready", found, found["at"], **running)
    key = cache.key(CACHE, name, VERSIONS, generation(), scope.restriction_signature(ctx.user))
    kept = cache.get(key)
    if kept is None:
        size = db.scalar(select(func.count()).select_from(select(Track.id).limit(SMALL + 1).subquery())) or 0
        if not partly and size > SMALL:
            if job is None and not inside:
                start(db)
            return Section("counting", **{**running, "counting": True})
        try:
            with nullcontext() if inside else alone(ctx):
                kept = {**SECTIONS[name](Reader(db, now=ctx.now), None), "at": utc_iso(ctx.now)}
        except QueryTooHeavy:
            cache.put(key, {}, TOO_LARGE_TTL_S)
            return Section("too_large", live=partly, **running)
        cache.put(key, kept, LIVE_TTL_S if partly else FIRST_TTL_S)
    if not kept:
        return Section("too_large", live=partly, **running)
    return Section("ready", kept, kept["at"], live=partly, **running)


@contextmanager
def alone(ctx: Context) -> Iterator[None]:
    """Counting for a page: it counts against the person's rate limit, writes nothing and ends in time."""
    if ctx.before_counting is not None:
        ctx.before_counting()
    with engine.read_only(ctx):
        yield


def history(db: Session, since: date, until: date) -> list[dict[str, Any]]:
    """The whole library's score per day, oldest first: ``{day, score, tracks, complete, version}``. Only these numbers
    are read from the days, not everything that is stored."""
    of = LibrarySnapshot.data["health"]
    rows = db.execute(
        select(LibrarySnapshot.day, of["score"].astext.cast(Float), of["tracks"].astext.cast(Integer),
               of["complete"].astext.cast(Integer), of["version"].astext.cast(Integer), of["parts"])
        .where(LibrarySnapshot.root_id.is_(None), LibrarySnapshot.day >= since, LibrarySnapshot.day <= until,
               LibrarySnapshot.data.has_key("health"))
        .order_by(LibrarySnapshot.day)
    )  # fmt: skip
    return [{"day": day, "score": score, "tracks": tracks, "complete": complete,
             "alike": alike({"version": version, "parts": parts})}
            for day, score, tracks, complete, version, parts in rows]  # fmt: skip
