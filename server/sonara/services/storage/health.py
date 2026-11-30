"""Location health: a circuit breaker per location (Redis), health records, probes, and the events and
notifications of each transition.

The breaker
    Transient failures (:class:`ProviderUnavailable`: network, timeouts, 5xx, throttling) are counted; after
    ``failure_threshold`` in a row the circuit **opens** for ``circuit_base_s`` seconds, and every call fails fast
    with ``ProviderUnavailable`` instead of waiting on the provider (so one dead provider never slows anything else
    down). When the open time is over, one call (or a probe) is let through as a trial (**half-open**): success
    closes the circuit, failure re-opens it for twice as long, up to ``circuit_max_s``. ``ObjectNotFound``,
    ``AccessDenied`` and other non-transient errors never open it. An error with ``open_circuit = True`` (a module
    adapter whose module is switched off, paused or no longer allowed) opens it at the first failure.

Transitions
    Opening and closing are each claimed atomically in Redis (``SET NX`` / ``GETDEL``), so exactly one caller
    applies a transition: it updates the location's health columns, writes a health record, emits
    ``storage.provider_unavailable`` / ``storage.provider_recovered`` and notifies administrators. The database part
    runs in its own short transaction (or the probe's); if that can't happen right away it's queued in Redis and
    applied by the next ``storage.health`` run, never lost.

Probes
    ``storage.health`` (every minute) probes enabled locations whose ``next_probe_at`` is due: the cheapest request
    that proves the location answers (a one-object listing, or the folder being readable). A probe of an open
    circuit is its trial.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import StorageHealthRecord, StorageLocation, StorageProvider
from sonara.services.storage.base import ProviderUnavailable, StorageError

logger = logging.getLogger("sonara.storage.health")

RETENTION_DAYS = 30
FAILURE_WINDOW_S = 600  # failures older than this (with no new ones) are forgotten
PROBE_BATCH = 50
_PENDING = "storage:cb:pending"


@dataclass(frozen=True)
class Policy:
    threshold: int = 3
    base_s: int = 30
    max_s: int = 900
    interval_s: int = 300

    def open_for(self, level: int) -> int:
        return int(min(self.base_s * (2**level), self.max_s))


def policy(db: Session) -> Policy:
    from sonara.services.storage import config

    s = config.settings(db)
    return Policy(threshold=s.failure_threshold, base_s=s.circuit_base_s, max_s=s.circuit_max_s,
                  interval_s=s.health_check_interval_s)  # fmt: skip


def _keys(location_id: uuid.UUID | str) -> tuple[str, str, str]:
    base = f"storage:cb:{location_id}"
    return f"{base}:fail", f"{base}:open", f"{base}:trial"


def open_state(location_id: uuid.UUID | str) -> dict[str, Any] | None:
    """The open circuit's state (``level``, ``until``, ``since``, ``error``), or None while closed."""
    try:
        raw = get_redis().get(_keys(location_id)[1])
    except Exception:
        logger.debug("redis unavailable for the storage circuit", exc_info=True)
        return None
    if not raw:
        return None
    try:
        value = json.loads(str(raw))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def is_open(location_id: uuid.UUID | str) -> bool:
    """True while calls to the location fail fast (the circuit is open and its open time isn't over)."""
    state = open_state(location_id)
    return state is not None and time.time() < float(state.get("until", 0))


def _unavailable(location_id: uuid.UUID | str, state: dict[str, Any]) -> ProviderUnavailable:
    wait = max(1, int(float(state.get("until", 0)) - time.time()))
    return ProviderUnavailable(f"This storage location is unavailable right now; Sonara tries again in {wait} s.",
                               location_id=uuid.UUID(str(location_id)))  # fmt: skip


def check(location_id: uuid.UUID | str) -> None:
    """Raise :class:`ProviderUnavailable` at once while the circuit is open. When the open time is over, one caller
    at a time is let through as the half-open trial."""
    state = open_state(location_id)
    if state is None:
        return
    if time.time() < float(state.get("until", 0)):
        raise _unavailable(location_id, state)
    trial_key = _keys(location_id)[2]
    try:
        if get_redis().set(trial_key, "1", nx=True, ex=60):
            return
    except Exception:
        return
    raise _unavailable(location_id, {**state, "until": time.time() + 5})


def record_success(location_id: uuid.UUID | str, *, db: Session | None = None) -> bool:
    """A call succeeded: forget failures, and close an open circuit (True when this call closed it)."""
    fail_key, open_key, trial_key = _keys(location_id)
    try:
        r = get_redis()
        pipe = r.pipeline()
        pipe.delete(fail_key)
        pipe.getdel(open_key)
        _, raw = pipe.execute()
    except Exception:
        logger.debug("redis unavailable for the storage circuit", exc_info=True)
        return False
    if not raw:
        return False
    try:
        r.delete(trial_key)
        state = json.loads(str(raw))
    except Exception:
        state = {}
    _transition(location_id, "recovered", since=float(state.get("since") or time.time()), db=db)
    return True


def record_failure(
    location_id: uuid.UUID | str, error: StorageError | str, *, policy: Policy, db: Session | None = None
) -> bool:
    """A call failed. Transient failures count towards opening the circuit (True when this call opened it)."""
    if isinstance(error, StorageError) and not error.transient:
        return False
    message = error.message if isinstance(error, StorageError) else str(error)
    fail_key, open_key, trial_key = _keys(location_id)
    now = time.time()
    try:
        r = get_redis()
        raw = r.get(open_key)
        if raw:  # the half-open trial failed: stay open, twice as long
            state = json.loads(str(raw))
            level = int(state.get("level", 0)) + 1
            state.update(level=level, until=now + policy.open_for(level), error=message[:500])
            r.set(open_key, json.dumps(state))
            r.delete(trial_key)
            return False
        failures = int(r.incr(fail_key))
        r.expire(fail_key, FAILURE_WINDOW_S)
        # A provider known to be unusable (its module is switched off, paused or not allowed) opens at once.
        threshold = 1 if getattr(error, "open_circuit", False) else policy.threshold
        if failures < threshold:
            return False
        state = {"level": 0, "until": now + policy.open_for(0), "since": now, "error": message[:500]}
        if not r.set(open_key, json.dumps(state), nx=True):
            return False
    except Exception:
        logger.debug("redis unavailable for the storage circuit", exc_info=True)
        return False
    _transition(location_id, "unavailable", since=now, error=message[:500], until=state["until"], db=db)
    return True


def reset(location_id: uuid.UUID | str) -> None:
    """Forget the breaker's state (a location was disabled or deleted). No events."""
    try:
        get_redis().delete(*_keys(location_id))
        get_redis().hdel(_PENDING, str(location_id))
    except Exception:
        logger.debug("redis unavailable for the storage circuit", exc_info=True)


# --- transitions --------------------------------------------------------------------------------------------------


def _transition(
    location_id: uuid.UUID | str,
    kind: str,
    *,
    since: float,
    error: str | None = None,
    until: float | None = None,
    db: Session | None = None,
) -> None:
    pending = {"kind": kind, "since": since, "error": error, "until": until, "at": time.time()}
    if db is not None:
        apply_transition(db, uuid.UUID(str(location_id)), pending)
        return
    from sqlalchemy.exc import SQLAlchemyError

    from sonara.db.session import session_scope

    try:
        with session_scope() as own:
            # Never wait long on a row someone else holds (it may be this very thread's other session).
            own.execute(text("SET LOCAL lock_timeout = '3s'"))
            apply_transition(own, uuid.UUID(str(location_id)), pending)
    except SQLAlchemyError:
        logger.info(
            "storage health transition deferred", extra={"location_id": str(location_id), "kind": kind}
        )
        try:
            get_redis().hset(_PENDING, str(location_id), json.dumps(pending))
        except Exception:
            logger.warning(
                "storage health transition lost", extra={"location_id": str(location_id)}, exc_info=True
            )


def _location_ref(loc: StorageLocation, provider: StorageProvider | None) -> dict[str, Any]:
    return {"id": str(loc.id), "name": loc.name, "kind": provider.kind if provider else None,
            "flavor": provider.flavor if provider else None}  # fmt: skip


def apply_transition(db: Session, location_id: uuid.UUID, pending: dict[str, Any]) -> None:
    """Update the location, write a health record, emit the event and notify administrators (one transaction)."""
    from sonara.services import hooks, notifications

    loc = db.get(StorageLocation, location_id)
    if loc is None:
        return
    provider = db.get(StorageProvider, loc.provider_id)
    now = utcnow()
    ref = _location_ref(loc, provider)
    if pending["kind"] == "unavailable":
        since = datetime.fromtimestamp(float(pending.get("since") or time.time()), UTC)
        error = pending.get("error") or "The provider didn't answer."
        loc.health_status, loc.health_error, loc.health_checked_at = "unavailable", error, now
        loc.unavailable_since = loc.unavailable_since or since
        if pending.get("until"):
            loc.next_probe_at = datetime.fromtimestamp(float(pending["until"]), UTC)
        db.add(
            StorageHealthRecord(location_id=loc.id, ok=False, error_kind="circuit_open", message=error[:2000])
        )
        hooks.emit(db, "storage.provider_unavailable",
                   {"location": ref, "error": error, "since": loc.unavailable_since.isoformat()})  # fmt: skip
        notifications.notify_permission(
            db, "storage.manage", "system", f"Storage location “{loc.name}” is unavailable",
            f"{error} Files stored only there can't be played until it's back; cached and local music keeps "
            "playing. Sonara keeps checking and tells you when it recovers.",
            data={"location_id": str(loc.id)}, group_key=f"storage-health:{loc.id}")  # fmt: skip
    else:
        started = loc.unavailable_since or datetime.fromtimestamp(
            float(pending.get("since") or time.time()), UTC
        )
        unavailable_for = max(0, int((now - started).total_seconds()))
        loc.health_status, loc.health_error, loc.health_checked_at = "healthy", None, now
        loc.unavailable_since, loc.consecutive_failures = None, 0
        db.add(StorageHealthRecord(location_id=loc.id, ok=True, error_kind=None, message="Recovered."))
        hooks.emit(db, "storage.provider_recovered", {"location": ref, "unavailable_for_s": unavailable_for})
        notifications.notify_permission(
            db, "storage.manage", "system", f"Storage location “{loc.name}” is available again",
            f"It was unavailable for {_duration(unavailable_for)}.", data={"location_id": str(loc.id)},
            group_key=f"storage-health:{loc.id}")  # fmt: skip
    db.flush()


def _duration(seconds: int) -> str:
    if seconds < 120:
        return f"{seconds} seconds"
    if seconds < 7200:
        return f"{seconds // 60} minutes"
    return f"{seconds // 3600} hours"


def sync_pending(db: Session) -> int:
    """Apply transitions whose database part was deferred."""
    try:
        r = get_redis()
        items = r.hgetall(_PENDING)
    except Exception:
        return 0
    applied = 0
    for location_id, raw in dict(items).items():
        try:
            pending = json.loads(str(raw))
            if r.hdel(_PENDING, location_id):
                apply_transition(db, uuid.UUID(str(location_id)), pending)
                applied += 1
        except Exception:
            logger.warning("couldn't apply a storage health transition", exc_info=True)
    return applied


# --- records and probes -------------------------------------------------------------------------------------------


def record(
    db: Session, location_id: uuid.UUID, *, ok: bool, latency_ms: int | None = None, error_kind: str | None = None,
    message: str | None = None,
) -> StorageHealthRecord:  # fmt: skip
    row = StorageHealthRecord(location_id=location_id, ok=ok, latency_ms=latency_ms, error_kind=error_kind,
                              message=(message or None) and message[:2000])  # fmt: skip
    db.add(row)
    return row


def error_kind(exc: BaseException) -> str:
    return getattr(exc, "code", None) or type(exc).__name__


def history(db: Session, location_id: uuid.UUID, *, days: int = 7) -> list[StorageHealthRecord]:
    since = utcnow() - timedelta(days=max(1, min(days, RETENTION_DAYS)))
    return list(db.scalars(
        select(StorageHealthRecord)
        .where(StorageHealthRecord.location_id == location_id, StorageHealthRecord.checked_at >= since)
        .order_by(StorageHealthRecord.checked_at.desc()).limit(2000)))  # fmt: skip


def prune(db: Session, *, days: int = RETENTION_DAYS) -> int:
    """Delete health records older than ``days`` (daily maintenance)."""
    result = db.execute(
        delete(StorageHealthRecord).where(StorageHealthRecord.checked_at < utcnow() - timedelta(days=days))
    )
    return int(getattr(result, "rowcount", 0) or 0)


def probe_location(db: Session, loc: StorageLocation, *, pol: Policy | None = None) -> bool:
    """Probe one location now, record the result and update its health (and the breaker). Returns ok."""
    from sonara.services.storage import registry

    pol = pol or policy(db)
    now = utcnow()
    state = open_state(loc.id)
    if state is not None and time.time() < float(state.get("until", 0)):
        loc.next_probe_at = datetime.fromtimestamp(float(state["until"]), UTC)
        return False
    started = time.monotonic()
    failure: StorageError | None = None
    try:
        registry.raw_adapter(db, loc).probe()
    except StorageError as exc:
        failure = exc
    except Exception as exc:
        logger.warning("storage probe failed unexpectedly", extra={"location_id": str(loc.id)}, exc_info=True)
        failure = ProviderUnavailable(f"The check failed ({type(exc).__name__}).", location_id=loc.id)
    latency = int((time.monotonic() - started) * 1000)
    loc.health_checked_at = now
    if failure is None:
        record(db, loc.id, ok=True, latency_ms=latency)
        if not record_success(loc.id, db=db):
            loc.health_status, loc.health_error, loc.consecutive_failures = "healthy", None, 0
        loc.next_probe_at = now + timedelta(seconds=pol.interval_s)
        return True
    record(db, loc.id, ok=False, latency_ms=latency, error_kind=error_kind(failure), message=failure.message)
    loc.consecutive_failures += 1
    opened = record_failure(loc.id, failure, policy=pol, db=db)
    if loc.health_status != "unavailable" and not opened:
        loc.health_status, loc.health_error = "degraded", failure.message
    state = open_state(loc.id)
    if state is not None:
        loc.next_probe_at = datetime.fromtimestamp(float(state["until"]), UTC)
    else:
        loc.next_probe_at = now + timedelta(seconds=min(pol.interval_s, 60))
    return False


def probe_due(*, limit: int = PROBE_BATCH) -> int:
    """Probe enabled locations whose check is due (the ``storage.health`` task). Each in its own transaction."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        sync_pending(db)
        now = utcnow()
        ids = list(db.scalars(
            select(StorageLocation.id)
            .where(StorageLocation.enabled.is_(True),
                   (StorageLocation.next_probe_at.is_(None)) | (StorageLocation.next_probe_at <= now))
            .order_by(StorageLocation.next_probe_at.asc().nullsfirst()).limit(limit)))  # fmt: skip
        pol = policy(db)
    probed = 0
    for location_id in ids:
        with session_scope() as db:
            loc = db.get(StorageLocation, location_id)
            if loc is None or not loc.enabled:
                continue
            probe_location(db, loc, pol=pol)
            probed += 1
    return probed


def status(loc: StorageLocation) -> dict[str, Any]:
    """The ``health`` object of a location response; an open circuit shows as unavailable at once."""
    state = loc.health_status
    if state != "unavailable" and is_open(loc.id):
        state = "unavailable"
    return {"status": state, "checked_at": loc.health_checked_at, "error": loc.health_error,
            "unavailable_since": loc.unavailable_since}  # fmt: skip
