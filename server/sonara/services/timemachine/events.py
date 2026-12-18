"""Time Machine's events (decisions §11): hook events, realtime events (channel ``timemachine``) and the notification
category ``timemachine``.

* **Hook events** — the 10 ``timemachine.*`` events of ``registry.EVENTS`` (user scope; modules need
  ``statistics:read``; Sonara Flow triggers under "Time Machine"). :func:`emit` refuses events and payload keys the
  registry doesn't declare, and :func:`clean` refuses values that aren't ids, short codes, recording keys, day dates,
  numbers or booleans (TX8): no titles, notes, chapter names, devices, timestamps of plays or free text, so nothing
  personal leaves the server through modules, webhooks or Flow. A builder's mistake fails loudly in tests.
* **Realtime** — :func:`publish` sends a ``registry.REALTIME_TYPES`` event to the owner only, after commit
  (:func:`job_changed`, throttled :func:`job_progress`: one per job every 2 s, :func:`coverage_updated`).
* **Notifications** — category ``timemachine`` (``services/notifications.py``; rules in ``notify.py``): opt-in
  through the person's ``preferences.timemachine.notifications``.

Imported history is never treated as live: nothing here emits ``playback.*`` or ``listening.milestone``.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.services import events as realtime
from sonara.services import hooks
from sonara.services.timemachine import registry

MAX_LIST = 100
PROGRESS_EVERY_S = 2
_CODE = re.compile(r"^[a-z0-9_:.-]{1,64}$")
_RECORDING_KEY = re.compile(r"^(?:[tx]:[0-9a-f-]{36}|s:[0-9a-f]{32})$")

__all__ = [
    "clean",
    "coverage_updated",
    "emit",
    "job_changed",
    "job_payload",
    "job_progress",
    "publish",
]


def _value(key: str, value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        raise ValueError(f"Time Machine event payloads carry dates, never times ({key!r})")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return str(uuid.UUID(value))
        except ValueError:
            pass
        if _RECORDING_KEY.fullmatch(value) or _CODE.fullmatch(value):
            return value
        try:
            return date.fromisoformat(value).isoformat() if len(value) == 10 else _refuse(key)
        except ValueError:
            return _refuse(key)
    if isinstance(value, list | tuple | set | frozenset):
        if depth > 0:
            raise ValueError("Time Machine event payloads are flat")
        return [_value(key, v, depth + 1) for v in list(value)[:MAX_LIST]]
    raise ValueError(f"Time Machine event payloads never carry {type(value).__name__} values ({key!r})")


def _refuse(key: str) -> Any:
    raise ValueError(f"Time Machine event payloads carry ids, codes, day dates and counts only ({key!r})")


def clean(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as it may leave the server: ids and dates as text, lists capped at 100. Raises ValueError for
    anything else (titles, notes, timestamps, nested objects)."""
    return {str(k): _value(str(k), v) for k, v in payload.items()}


def emit(db: Session, user_id: uuid.UUID, name: str, payload: dict[str, Any]) -> None:
    """Queue a ``timemachine.*`` hook event about ``user_id`` (delivered after commit; Flow triggers receive it).
    Only the keys the registry declares are allowed; missing ones are sent as null."""
    info = registry.event(name)
    unknown = sorted(set(payload) - set(info.payload))
    if unknown:
        raise ValueError(f"{name} doesn't declare {', '.join(unknown)}")
    hooks.emit(db, name, clean({key: payload.get(key) for key in info.payload}), user_id=user_id)


# --- realtime -------------------------------------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_jsonable(v) for v in value]
    return value


def publish(db: Session, user_id: uuid.UUID | None, event_type: str, payload: dict[str, Any]) -> None:
    """A realtime event on channel ``timemachine`` to its owner only, after commit (nothing for system jobs)."""
    if event_type not in registry.REALTIME_TYPES:
        raise ValueError(f"unknown Time Machine realtime event {event_type}")
    if user_id is None:
        return
    realtime.after_commit(db, [user_id], event_type, _jsonable(payload))


def job_payload(job: Any) -> dict[str, Any]:
    """``{job_id, kind, status, step, waiting_for, progress (numbers only), error}`` of a ``TimeMachineJob``."""
    progress = {
        k: v
        for k, v in (job.progress or {}).items()
        if isinstance(v, int | float) and not isinstance(v, bool)
    }
    return {"job_id": job.id, "kind": job.kind, "status": job.status, "step": job.step,
            "waiting_for": job.waiting_for, "progress": progress,
            "error": job.error if job.status == "failed" else None}  # fmt: skip


def job_changed(db: Session, job: Any) -> None:
    """``timemachine.job.updated`` for a job's state change (always sent)."""
    publish(db, job.user_id, "timemachine.job.updated", job_payload(job))


def job_progress(db: Session, job: Any, *, final: bool = False) -> bool:
    """A throttled ``timemachine.job.progress`` snapshot (at most one per job every 2 s; ``final`` always sends).
    Returns whether it was sent."""
    if not final:
        try:
            if not get_redis().set(f"timemachine:progress:{job.id}", "1", nx=True, ex=PROGRESS_EVERY_S):
                return False
        except Exception:  # Redis down: progress is best-effort
            return False
    publish(db, job.user_id, "timemachine.job.progress", job_payload(job))
    return True


def coverage_updated(db: Session, user_id: uuid.UUID, *, data_version: int, status: str) -> None:
    """``timemachine.coverage.updated``: the person's rollups or coverage changed (refetch what you show)."""
    publish(db, user_id, "timemachine.coverage.updated", {"data_version": data_version, "status": status})
    from sonara.services.insights import signals  # Phase 43: Insights reads the same rollups

    signals.send(db, "updated", user_id, data_version=data_version)
