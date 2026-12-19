"""Counting the library once a day, and reading what was counted (decisions §12).

The job ``snapshot`` counts every section of :data:`SECTIONS` over the whole library and stores it in the day's row of
``library_snapshots``, beside the ``totals`` and ``files`` the server's own numbers keep there. Each section has its own
``at``: pages say when it was counted. "Check again" starts the same job. Only the last ``utilization`` is kept, which is
about people.

:func:`read` gives a section to a page:

* **the stored one** to whoever sees the whole library;
* **counted while they wait** for people with library restrictions, over what they may see (kept for an hour), and for
  everybody on a small library that hasn't been counted yet;
* **counted by a job of their own** when the part they may see is large: kept in the cache under their restrictions, shown
  until the job has newer numbers, and counted again when the library was. What anybody uses is the exception: an older
  count is never shown, because plays somebody deleted since could be in it (:func:`plays_deleted`);
* **none** otherwise, with the reason: it is being counted, or it would take too long.

When the completeness score is ``insights.completeness_drop_points`` lower than on the last day before, the signal
``completeness_dropped`` goes out, once a day at most. Two scores are only compared when they were calculated alike: the
same version and the same parts (turning a service off isn't a drop).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import Float, Integer, func, select, update
from sqlalchemy.orm import Session

from sonara.core import cache
from sonara.core.errors import QueryTooHeavy
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import InsightsJob, LibrarySnapshot, Track, User
from sonara.services import restrictions
from sonara.services.insights import config, jobs, ledger, scope, signals, tick
from sonara.services.insights.library import health, quality, statistics, utilization
from sonara.services.insights.library.checks import Reader
from sonara.services.insights.query import engine
from sonara.services.insights.query.context import Context
from sonara.services.library import snapshots
from sonara.worker import dispatch

__all__ = [
    "JOB_KEY",
    "SECTIONS",
    "SMALL",
    "Section",
    "active",
    "generation",
    "history",
    "plays_deleted",
    "read",
    "restricted",
    "start",
]

JOB_KEY = "snapshot:library"
PERMISSION = "library.manage"  # who sees the job
SMALL = 20_000  # tracks a request may count when nothing is stored yet
LIVE_TTL_S = 3600  # what was counted for a person with restrictions
FIRST_TTL_S = 300  # what was counted because nothing was stored yet
PART_TTL_S = 7 * 86400  # what a job counted of a large part: shown until the next one is done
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
    if ctx.job.user_id is not None:
        return _count_part(ctx)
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


def _count_part(ctx: jobs.JobContext) -> dict[str, Any]:
    """The same for somebody with library restrictions: over what they may see, kept in the cache under the restrictions
    it was counted with."""
    names = [name for name in SECTIONS if name != "utilization" or PERMISSION in ctx.user.permission_codes]
    done = [name for name in ctx.progress.get("done", ()) if name in names]
    for n, name in enumerate(names):
        if name in done:
            continue
        ctx.step(name)

        def progress(percent: float, n: int = n) -> None:
            ctx.checkpoint(percent=round(100 * (n + percent / 100) / len(names)))

        with ctx.as_person():
            if not restricted(ctx.db):
                return {"sections": len(done)}  # they see everything now
            key, of = _part_key(name, ctx.user), generation()
            found = SECTIONS[name](Reader(ctx.db), progress)
        cache.put(key, {"generation": of, "data": {**found, "at": utc_iso(utcnow())}}, PART_TTL_S)
        done.append(name)
        ctx.checkpoint(percent=round(100 * (n + 1) / len(names)), done=list(done))
    return {"sections": len(done)}


def _forget_before_today(db: Session) -> None:
    """What anybody plays is kept for one day only: nobody who turned their history off since should still be in it."""
    _forget_utilization(db, LibrarySnapshot.day < utcnow().date())


def _forget_utilization(db: Session, *days: Any) -> None:
    row = LibrarySnapshot
    db.execute(update(row).where(row.root_id.is_(None), row.data.has_key("utilization"), *days)
               .values(data=row.data.op("-")("utilization")).execution_options(synchronize_session=False))  # fmt: skip


def plays_deleted(db: Session) -> None:
    """Somebody deleted listening history (called in their transaction): what anybody uses is counted again, by a job that
    may be reading the deleted plays now from its beginning. What was counted for people with restrictions isn't shown
    any more once the deletion is committed. While Insights is off no job counts, so the stored numbers go."""
    if not config.enabled(db):
        _forget_utilization(db)
    elif not start(db)[1]:
        jobs.start_over(db, None, ("snapshot",))
    dispatch.after_commit(db, lambda: cache.bump(CACHE))


def start(db: Session, *, origin: str = "system", actor_id: Any = None) -> tuple[InsightsJob, bool]:
    """Count the library now, or the job that is doing it."""
    return jobs.create_or_get(
        db, "snapshot", permission=PERMISSION, job_key=JOB_KEY, origin=origin, actor_id=actor_id
    )


def active(db: Session) -> InsightsJob | None:
    return jobs.active(db, JOB_KEY)


def _part_key(name: str, user: User) -> str:
    return cache.key(CACHE, "part", name, VERSIONS.get(name), scope.restriction_signature(user))


def _part_job_key(user: User) -> str:
    return f"snapshot:{user.id}:{cache.digest(scope.restriction_signature(user))[:16]}"


def _start_part(db: Session, user: User) -> InsightsJob:
    return jobs.create(
        db, "snapshot", user_id=user.id, job_key=_part_job_key(user), origin="user", actor_id=user.id
    )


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
    db, user = ctx.db, ctx.user
    partly = restricted(db)
    job = (jobs.active(db, _part_job_key(user)) if partly else None) or active(db)

    def section(state: str, found: dict[str, Any] | None = None) -> Section:
        return Section(state, found, found["at"] if found else None, live=partly, counting=job is not None,
                       percent=(job.progress or {}).get("percent") if job is not None else None)  # fmt: skip

    def count_by_job() -> None:
        nonlocal job
        if job is None and not inside:
            job = _start_part(db, user) if partly else start(db)[0]

    if partly:
        part = cache.get(_part_key(name, user))
        if part is not None:
            current = part["generation"] == generation()
            if not current:
                count_by_job()
            if current or name != "utilization":
                return section("ready", part["data"])
    else:
        row = snapshots.latest(db, section=name)
        found = row.data[name] if row is not None else None
        if found is not None and found.get("version") == VERSIONS.get(name):
            return section("ready", found)
    key = cache.key(CACHE, name, VERSIONS, generation(), scope.restriction_signature(user))
    kept = cache.get(key)
    if kept is None:
        size = db.scalar(select(func.count()).select_from(select(Track.id).limit(SMALL + 1).subquery())) or 0
        if size > SMALL and not (partly and inside):
            count_by_job()
            return replace(section("counting"), counting=True)
        try:
            with nullcontext() if inside else alone(ctx):
                kept = {**SECTIONS[name](Reader(db, now=ctx.now), None), "at": utc_iso(ctx.now)}
        except QueryTooHeavy:
            cache.put(key, {}, TOO_LARGE_TTL_S)
            return section("too_large")
        cache.put(key, kept, LIVE_TTL_S if partly else FIRST_TTL_S)
    return section("ready", kept) if kept else section("too_large")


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
