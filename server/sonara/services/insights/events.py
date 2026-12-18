"""Insights' events (decisions §9): realtime events (channel ``insights``) and hook events (``insights.*``), both made
from signals. Nothing else publishes them.

* **Realtime**: ids, counts and codes, after commit, to the person they are about; they say "fetch this again", what
  anyone gets to see is decided by the API. ``insights.updated`` comes at most once per person every five minutes.
  A limit of the server that was reached goes to the holders of the permission that guards its numbers.
* **Hook events**: user events reach the person's own workflows and event webhooks and, when they share their activity
  with modules, modules; system events whoever may see them (``hooks.EVENT_PERMISSIONS``). :func:`clean` refuses anything
  but ids, counts, short codes and days.

Limits are watched by the features they belong to (budgets, transfer, requests, the cache, the disks). ``hooks.emit``
hands their events to :func:`forward` (``hooks.OBSERVERS``); Insights only tells open pages.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import Permission, Role, RolePermission, User, UserRole
from sonara.services import events as realtime
from sonara.services import hooks
from sonara.services.insights import config, preferences, registry, signals

logger = logging.getLogger(__name__)

UPDATED_EVERY_S = 300
JOB_PROGRESS_EVERY_S = 2
MAX_LIST = 100
_CODE = re.compile(r"^[A-Za-z0-9_:.-]{1,64}$")

# the events of other features that say a limit was reached → (what it is a limit of, who may see its numbers)
THRESHOLDS: dict[str, tuple[str, str]] = {
    "storage.threshold_reached": ("disk", "storage.manage"),
    "storage.cache_threshold_reached": ("cache", "storage.manage"),
    "storage.bandwidth_threshold_reached": ("bandwidth", "storage.manage"),
    "storage.request_threshold_reached": ("requests", "storage.manage"),
    "storage.budget_threshold_reached": ("budget", "storage.manage"),
}
_GUARDED_BY = dict(THRESHOLDS.values())

__all__ = [
    "THRESHOLDS",
    "clean",
    "emit",
    "forward",
    "holders",
    "job_changed",
    "job_progress",
    "publish",
]


# --- what may leave the server ----------------------------------------------------------------------------------------


def _value(key: str, value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        raise ValueError(f"Insights event payloads carry days, never times ({key!r})")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and _CODE.fullmatch(value):
        return value
    if isinstance(value, list | tuple | set | frozenset) and not depth:
        return [_value(key, v, depth + 1) for v in list(value)[:MAX_LIST]]
    raise ValueError(f"Insights event payloads carry ids, codes, days and counts only ({key!r})")


def clean(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as it may leave the server. Raises ValueError for names, titles, times, text and nested objects."""
    return {str(k): _value(str(k), v) for k, v in payload.items()}


# --- realtime ---------------------------------------------------------------------------------------------------------


def holders(db: Session, permission: str) -> list[uuid.UUID]:
    """The active people who hold a permission."""
    return list(
        db.scalars(
            select(UserRole.user_id)
            .join(Role, Role.id == UserRole.role_id)
            .join(RolePermission, RolePermission.role_id == Role.id)
            .join(Permission, Permission.code == RolePermission.permission_code)
            .join(User, User.id == UserRole.user_id)
            .where(Permission.code == permission, User.is_active.is_(True), User.kind == "person")
            .distinct()
        )
    )


def publish(
    db: Session,
    to: uuid.UUID | list[uuid.UUID] | None,
    event_type: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """A realtime event to one person or several, after commit (to nobody: nothing)."""
    if event_type not in registry.REALTIME_TYPES:
        raise ValueError(f"unknown Insights realtime event {event_type}")
    targets = to if isinstance(to, list) else [to] if to is not None else []
    if targets:
        realtime.after_commit(db, targets, event_type, clean(payload or {}))


def _first_in(key: str, seconds: int) -> bool:
    """Whether this is the first time in so many seconds (without Redis: no, realtime is best effort)."""
    try:
        return bool(get_redis().set(key, "1", nx=True, ex=seconds))
    except Exception:
        return False


def job_payload(job: Any) -> dict[str, Any]:
    """``{job_id, kind, status, step, waiting_for, percent}`` of an ``InsightsJob``: never its parameters or error."""
    percent = (job.progress or {}).get("percent")
    return {"job_id": job.id, "kind": job.kind, "status": job.status, "step": job.step,
            "waiting_for": job.waiting_for,
            "percent": percent if isinstance(percent, int | float) else None}  # fmt: skip


def job_changed(db: Session, job: Any) -> None:
    """``insights.job_updated`` to the person the job is for; a job about the server to whoever started it."""
    publish(db, job.user_id or job.requested_by_id, "insights.job_updated", job_payload(job))


def job_progress(db: Session, job: Any) -> bool:
    """:func:`job_changed`, at most once per job every 2 s. Returns whether it was sent."""
    if not _first_in(f"insights:progress:{job.id}", JOB_PROGRESS_EVERY_S):
        return False
    job_changed(db, job)
    return True


def _on(db: Session, user_id: uuid.UUID | None) -> bool:
    return config.enabled(db) and (user_id is None or preferences.get(db, user_id).enabled)


@signals.on("updated", order=500)
def _updated(db: Session, user_id: uuid.UUID | None, data: signals.Updated) -> None:
    """Pages that are open count again now and once more after ``again_in_s``, so what came in between isn't missed."""
    if user_id is not None and _on(db, user_id) and _first_in(f"insights:updated:{user_id}", UPDATED_EVERY_S):
        publish(
            db,
            user_id,
            "insights.updated",
            {"data_version": data.data_version, "again_in_s": UPDATED_EVERY_S},
        )


@signals.on("aggregated", order=500)
def _aggregated(db: Session, user_id: uuid.UUID | None, data: signals.Aggregated) -> None:
    if _on(db, user_id):
        publish(db, user_id, "insights.aggregation_completed", {"months": data.months})


@signals.on("milestone", order=500)
def _milestone(db: Session, user_id: uuid.UUID | None, data: signals.Milestone) -> None:
    if data.announce:
        payload = {"achievement_id": data.achievement_id, "key": data.key}
        publish(db, user_id, "insights.milestone_reached", payload)


@signals.on("dashboard_updated", order=500)
def _dashboard(db: Session, user_id: uuid.UUID | None, data: signals.DashboardUpdated) -> None:
    payload = {"dashboard_id": data.dashboard_id, "version": data.version, "deleted": data.deleted}
    publish(db, user_id, "insights.dashboard_updated", payload)


@signals.on("report_started", "report_finished", "report_failed", order=500)
def _report(db: Session, user_id: uuid.UUID | None, data: Any) -> None:
    ids = {"run_id": data.run_id, "report_id": data.report_id}
    match data:
        case signals.ReportStarted():
            publish(db, user_id, "insights.report_started", ids)
        case signals.ReportFinished():
            publish(db, user_id, "insights.report_completed", {**ids, "warnings": data.warnings})
        case signals.ReportFailed():
            publish(db, user_id, "insights.report_failed", {**ids, "code": data.code})


@signals.on("export_finished", "export_failed", order=500)
def _export(db: Session, user_id: uuid.UUID | None, data: Any) -> None:
    status = "ready" if isinstance(data, signals.ExportFinished) else "failed"
    publish(db, user_id, "insights.export_completed", {"export_id": data.export_id, "status": status})


# --- limits (decisions §9: forwarded, never watched twice) ------------------------------------------------------------


def forward(db: Session, event_type: str, payload: dict[str, Any], user_id: uuid.UUID | None = None) -> None:
    """``hooks.OBSERVERS``: another feature says one of the server's limits was reached."""
    source, _ = THRESHOLDS[event_type]
    percent = payload.get("percent")
    scope, scope_id = payload.get("scope"), payload.get("scope_id")
    try:
        known = uuid.UUID(str(scope_id)) if scope_id is not None else None
    except ValueError:
        known = None
    signals.send(
        db, "threshold", None, source=source, percent=percent if isinstance(percent, int | float) else None,
        scope=str(scope) if scope is not None else None, scope_id=known,
    )  # fmt: skip


@signals.on("threshold", order=500)
def _threshold(db: Session, user_id: uuid.UUID | None, data: signals.Threshold) -> None:
    permission = _GUARDED_BY.get(data.source)
    if permission is None or not config.enabled(db):
        return
    payload = {"source": data.source, "percent": data.percent, "scope": data.scope, "scope_id": data.scope_id}
    publish(db, holders(db, permission), "insights.threshold_reached", payload)


# --- hook events ------------------------------------------------------------------------------------------------------


def emit(db: Session, name: str, user_id: uuid.UUID | None, **payload: Any) -> None:
    """An ``insights.*`` hook event, delivered after commit. Only keys the registry declares; missing ones are null.
    Nothing is sent while Insights is off, for the server or for the person."""
    info = registry.event(name)
    unknown = sorted(set(payload) - set(info.payload))
    if unknown:
        raise ValueError(f"{name} doesn't declare {', '.join(unknown)}")
    if (info.audience == "user") != (user_id is not None):
        raise ValueError(f"{name} is about {'a person' if info.audience == 'user' else 'the server'}")
    if _on(db, user_id):
        hooks.emit(db, name, clean({**dict.fromkeys(info.payload), **payload}), user_id=user_id)


@signals.on("milestone", "streak", "favorite_artist", "genre_discovered", "report_finished", "report_failed",
            "export_finished", "completeness_dropped", order=550)  # fmt: skip
def _hooks(db: Session, user_id: uuid.UUID | None, data: Any) -> None:
    match data:
        case signals.Milestone():
            if data.announce:
                emit(db, "insights.milestone_reached", user_id, key=data.key, value=data.value,
                     achievement_id=data.achievement_id, date=data.day)  # fmt: skip
        case signals.Streak():
            emit(db, "insights.streak_reached", user_id, days=data.days, date=data.day)
        case signals.FavoriteArtist():
            emit(db, "insights.favorite_artist_changed", user_id, artist_id=data.artist_id,
                 previous_artist_id=data.previous_artist_id, plays=data.plays)  # fmt: skip
        case signals.GenreDiscovered():
            emit(db, "insights.genre_discovered", user_id, genre_id=data.genre_id, track_id=data.track_id,
                 date=data.day)  # fmt: skip
        case signals.ReportFinished():
            emit(db, "insights.report_ready", user_id, run_id=data.run_id, report_id=data.report_id,
                 scope=data.scope, warnings=data.warnings)  # fmt: skip
        case signals.ReportFailed():
            emit(db, "insights.report_failed", user_id, run_id=data.run_id, report_id=data.report_id,
                 scope=data.scope, code=data.code)  # fmt: skip
        case signals.ExportFinished():
            emit(db, "insights.export_ready", user_id, export_id=data.export_id, kind=data.kind,
                 format=data.format)  # fmt: skip
        case signals.CompletenessDropped():
            emit(db, "insights.completeness_dropped", None, check=data.check, before=data.before,
                 after=data.after, missing=data.missing)  # fmt: skip
