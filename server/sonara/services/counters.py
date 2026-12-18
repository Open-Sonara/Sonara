"""Day counters in Redis that are written to the database now and then (Phase 43).

A :class:`DayCounters` keeps one Redis hash per UTC day (a field per thing counted) and a set of the days that have
counts waiting. Its owner moves them into a table in a flush::

    for claim in COUNTERS.claim(db):
        ...upsert claim.values...      # in the caller's transaction

**Every count is written once.** A claimed hash is renamed first, so counts arriving meanwhile go to a fresh one, and
is deleted only after the transaction has committed. It carries the transaction's id, so a process that dies between
the commit and the delete doesn't leave counts that the next flush would add again: the next flush asks PostgreSQL
whether that transaction committed. One that rolled back is claimed again.

**Nothing waits for Redis in the event loop.** :func:`later` hands increments to one background thread per process,
which adds up what is waiting and writes it in one pipeline. Responses that meter their bytes when they end use it.
:func:`drain` waits for it (readers and flushes do, so they see what this process counted).
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import threading
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from queue import SimpleQueue
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow

logger = logging.getLogger("sonara.counters")

TTL_S = 7 * 86400
MAX_WAITING = 20_000  # increments waiting for the background thread; more are dropped (Redis is away)
_XID = "!xid"
_PARKED = "parked"


@dataclass(slots=True)
class Claim:
    """One day's counts taken out of Redis for a flush."""

    day: date
    values: dict[str, int]
    name: str
    failed: bool = False

    def put_back(self) -> None:
        """The caller couldn't write them (its savepoint rolled back): keep them for the next flush."""
        self.failed = True
        try:
            get_redis().hset(self.name, _XID, _PARKED)
        except Exception:
            logger.warning("counts not marked for the next flush", extra={"key": self.name}, exc_info=True)


class DayCounters:
    """Counters under ``<prefix>:<day>``."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.dirty = f"{prefix}:dirty"
        self.flushing = f"{prefix}:flushing"

    def key(self, day: date | None = None) -> str:
        return f"{self.prefix}:{(day or utcnow().date()).isoformat()}"

    def add_to(self, pipe: Any, increments: Mapping[str, int], *, day: date | None = None) -> None:
        """Add to a day's counters on a pipeline of the caller's."""
        key = self.key(day)
        for name, amount in increments.items():
            pipe.hincrby(key, name, int(amount))
        pipe.expire(key, TTL_S)
        pipe.sadd(self.dirty, key)

    def read(self, day: date) -> dict[str, int]:
        """A day's counts that aren't in the table yet (empty when Redis doesn't answer)."""
        drain()
        out: dict[str, int] = {}
        try:
            r = get_redis()
            raw = [dict(r.hgetall(self.key(day)))]
            waiting = [str(name) for name in r.smembers(self.flushing)]
            for name in waiting:
                if name.startswith(f"{self.key(day)}:") and r.hget(name, _XID) == _PARKED:
                    raw.append(dict(r.hgetall(name)))
        except Exception:
            logger.debug("counts not read", exc_info=True)
            return {}
        for values in raw:
            _merge(out, _numbers(values))
        return out

    def days(self) -> list[date]:
        """Days with counts that aren't in the table yet."""
        drain()
        try:
            r = get_redis()
            names = {*r.smembers(self.dirty), *r.smembers(self.flushing)}
        except Exception:
            return []
        return sorted({day for name in names if (day := self._day(str(name))) is not None})

    def claim(self, db: Session) -> Iterator[Claim]:
        """Take the waiting counts, one claim per hash. The caller writes each inside its own transaction; they're
        deleted once that commits. Yields nothing when Redis is away or another flush is running."""
        drain()
        r = get_redis()
        try:
            r.ping()
        except Exception:
            logger.warning("flush skipped: Redis unavailable", extra={"counters": self.prefix})
            return
        if not db.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:k))"), {"k": f"counters:{self.prefix}"}
        ):
            return
        xid = str(db.scalar(text("SELECT pg_current_xact_id()::text")))
        for name in [*self._left_over(db, r), *self._fresh(r)]:
            day = self._day(name)
            raw = dict(r.hgetall(name)) if day is not None else {}
            values = _numbers(raw)
            if day is None or not values:
                _forget(r, self.flushing, name)
                continue
            claim = Claim(day, values, name)
            r.hset(name, _XID, xid)
            yield claim
            if not claim.failed:
                _after_commit(db, self.flushing, name)

    def _day(self, name: str) -> date | None:
        rest = name[len(self.prefix) + 1 :] if name.startswith(f"{self.prefix}:") else ""
        try:
            return date.fromisoformat(rest.partition(":")[0])
        except ValueError:
            return None

    def _fresh(self, r: Any) -> Iterator[str]:
        for key in sorted(str(k) for k in r.smembers(self.dirty)):
            if self._day(key) is None:
                r.srem(self.dirty, key)
                continue
            name = f"{key}:{uuid.uuid4().hex}"
            r.srem(self.dirty, key)
            r.sadd(self.flushing, name)  # before the rename: a hash nobody knows of would be lost
            try:
                r.rename(key, name)
            except Exception:  # the hash is gone: nothing was counted since the last flush
                r.srem(self.flushing, name)
                continue
            yield name

    def _left_over(self, db: Session, r: Any) -> Iterator[str]:
        """Hashes an earlier flush took and didn't finish with (its transaction rolled back, or the process ended)."""
        for name in sorted(str(k) for k in r.smembers(self.flushing)):
            mark = r.hget(name, _XID)
            if mark and mark != _PARKED:
                state = _xact_status(db, str(mark))
                if state == "committed":
                    _forget(r, self.flushing, name)
                    continue
                if state == "in progress":
                    continue
            yield name


def _xact_status(db: Session, xid: str) -> str:
    """``committed``, ``aborted`` or ``in progress``. A transaction too old for PostgreSQL to remember counts as
    committed (a lost count is better than one counted twice); one this database never had, as aborted."""
    try:
        with db.begin_nested():
            state = db.scalar(text("SELECT pg_xact_status(CAST(:x AS text)::xid8)"), {"x": xid})
    except Exception:
        return "aborted"
    return str(state) if state else "committed"


def _forget(r: Any, waiting: str, name: str) -> None:
    pipe = r.pipeline()
    pipe.delete(name)
    pipe.srem(waiting, name)
    pipe.execute()


def _after_commit(db: Session, waiting: str, name: str) -> None:
    from sonara.worker import dispatch

    dispatch.after_commit(db, lambda: _forget(get_redis(), waiting, name))


def _numbers(raw: Mapping[Any, Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for name, value in raw.items():
        if str(name).startswith("!"):
            continue
        with contextlib.suppress(TypeError, ValueError):
            out[str(name)] = int(value)
    return out


def _merge(into: dict[str, int], values: Mapping[str, int]) -> None:
    for name, value in values.items():
        into[name] = max(into.get(name, 0), value) if name.endswith("|max") else into.get(name, 0) + value


# --- the background thread ----------------------------------------------------------------------------------------

Increment = tuple[DayCounters, dict[str, int]]


class _Writer:
    """One thread per process that writes increments to Redis."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: SimpleQueue[list[Increment] | threading.Event] = SimpleQueue()
        self._thread: threading.Thread | None = None
        self._pid = 0

    def put(self, increments: list[Increment]) -> None:
        if self._queue.qsize() >= MAX_WAITING:
            logger.debug("counts dropped: too many are waiting")
            return
        self._queue.put(increments)
        self._ensure()

    def _ensure(self) -> None:
        if self._thread is not None and self._thread.is_alive() and self._pid == os.getpid():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and self._pid == os.getpid():
                return
            self._pid = os.getpid()
            self._thread = threading.Thread(target=self._run, name="sonara-counters", daemon=True)
            self._thread.start()

    def drain(self, timeout: float) -> None:
        if self._thread is None or self._pid != os.getpid():
            return
        done = threading.Event()
        self._queue.put(done)
        self._ensure()
        done.wait(timeout)

    def _run(self) -> None:
        while True:
            waiting = [self._queue.get()]
            while len(waiting) < 500 and not self._queue.empty():
                waiting.append(self._queue.get())
            added: dict[tuple[DayCounters, date], dict[str, int]] = {}
            today = utcnow().date()
            for item in waiting:
                if isinstance(item, list):
                    for counters, increments in item:
                        _merge(added.setdefault((counters, today), {}), increments)
            try:
                if added:
                    pipe = get_redis().pipeline()
                    for (counters, day), increments in added.items():
                        counters.add_to(pipe, increments, day=day)
                    pipe.execute()
            except Exception:
                logger.debug("counts not written", exc_info=True)
            finally:
                for item in waiting:
                    if isinstance(item, threading.Event):
                        item.set()


_writer = _Writer()


def later(increments: Iterable[Increment]) -> None:
    """Add these to today's counters from the background thread. Never raises and never waits."""
    try:
        wanted = [(counters, values) for counters, values in increments if values]
        if wanted:
            _writer.put(wanted)
    except Exception:
        logger.debug("counts not queued", exc_info=True)


def drain(timeout: float = 2.0) -> None:
    """Wait until what this process handed to :func:`later` so far is written."""
    _writer.drain(timeout)


atexit.register(drain, 1.0)

__all__ = ["Claim", "DayCounters", "drain", "later"]
