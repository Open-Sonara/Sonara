"""Sonara Migration's events (decisions §16): hook events (modules, event webhooks and Sonara Flow; ``HOOK_EVENTS``),
real-time events for the web app (channel ``migration``) and notifications (category ``migration``).

Every hook event is a ``user`` event about the person who owns the job (event webhooks and that person's workflows
receive it; modules need ``library:read`` and the person's consent to share activity). One event per job step,
never one per record: ``migration.records_imported`` is sent once per batch with counts (MX58). Payloads carry ids,
names of categories and stages, states and counts — never credentials, URLs (with or without userinfo), file paths,
tokens or listening details: :func:`clean` refuses keys that look like them and values that look like a URL with
userinfo or an absolute path, so a builder's mistake fails loudly in tests instead of leaking.

Real-time events go to the job's owner and the people holding ``migration.manage``; progress is a throttled snapshot
(at most one per job every :data:`PROGRESS_EVERY_S` seconds, MX39); clients that reconnect refetch the REST state.
Notifications: one per job event (preview ready, completed, partly completed, failed, review needed, quota reached,
rollback finished), sent at once (``instant``), linking to the job (``data.job_id``). Exports (``export_bundle`` jobs)
import nothing: they send neither ``migration.completed`` nor ``migration.failed`` and have their own wording
(:func:`notify_export`: "Your export is ready" or "Export failed", ``data.kind`` ``migration_export``, ``data.event``
``export_ready``/``export_failed`` and ``data.export_id``, no ``job_id``), linking to the Exports page.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import MigrationJob, MigrationJobStage, MigrationSource, MigrationUpload
from sonara.services import events as realtime
from sonara.services import hooks
from sonara.services.modules.manifest import HOOK_EVENTS

MAX_IDS = 100
PROGRESS_EVERY_S = 2
HOOK = (
    "migration.created",
    "migration.preview_completed",
    "migration.approved",
    "migration.started",
    "migration.stage_completed",
    "migration.records_imported",
    "migration.match_required",
    "migration.paused",
    "migration.resumed",
    "migration.quota_reached",
    "migration.completed",
    "migration.partially_completed",
    "migration.failed",
    "migration.rollback_started",
    "migration.rollback_completed",
    "migration.sync_completed",
)
REALTIME = (
    "migration.progress",  # {job_id, state, step, waiting_for, category, stage, counters, progress}, throttled
    "migration.job_updated",  # {job_id, state, step, waiting_for, kind, source_id}
    "migration.stage_updated",  # {job_id, category, stage, state, counters}
    "migration.review_changed",  # {job_id, count}: the review queue changed
    "migration.upload_ready",  # {upload_id, state, detected_kind}
    "migration.source_updated",  # {source_id, state}
)
NOTIFICATIONS = ("preview_ready", "completed", "partially_completed", "failed", "review_needed", "quota_reached",
                 "rollback_completed", "export_ready", "export_failed")  # fmt: skip
_FORBIDDEN_KEYS = ("path", "relative_path", "url", "base_url", "signed_url", "presigned_url", "token", "secret",
                   "password", "credential", "credentials", "api_key", "apikey", "salt", "authorization",
                   "cookie", "key_hint", "ip_address", "user_agent")  # fmt: skip
_ID_LISTS = ("track_ids", "playlist_ids", "review_ids", "job_ids", "mapping_ids")
_USERINFO_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s@]*@", re.IGNORECASE)
_ABSOLUTE_PATH = re.compile(r"^(?:/[^/\s]|[a-z]:[\\/]|\\\\)", re.IGNORECASE)
_NOTIFY_TEXT = {
    "preview_ready": ("Migration preview ready", "{name}: the preview is ready. Nothing was imported yet; review and "
                      "approve it to start."),
    "completed": ("Migration completed", "{name}: everything selected was imported."),
    "partially_completed": ("Migration partly completed", "{name}: finished, but some items failed or wait for your "
                            "review."),
    "failed": ("Migration failed", "{name}: the migration stopped with an error. What it imported so far stays."),
    "review_needed": ("Migration needs your review", "{name}: some items wait for your decision in the review queue."),
    "quota_reached": ("Migration waiting for a limit", "{name}: a limit was reached; the rest waits."),
    "rollback_completed": ("Migration rolled back", "{name}: the rollback finished. Source files were not touched."),
    "export_ready": ("Your export is ready", "{name} is ready to download on the Exports page until it expires."),
    "export_failed": ("Export failed", "{name} couldn't be written. Try again from the Exports page."),
}  # fmt: skip
_EXPORT_FORMATS = {"bundle": "Your Sonara migration bundle", "json": "Your JSON export", "csv": "Your CSV export",
                   "m3u8": "Your M3U8 playlist export", "xspf": "Your XSPF playlist export"}  # fmt: skip


def _check_value(key: str, value: Any, depth: int = 0) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, str):
        if _USERINFO_URL.search(value):
            raise ValueError(f"migration event payloads never carry a URL with credentials ({key!r})")
        if _ABSOLUTE_PATH.search(value):
            raise ValueError(f"migration event payloads never carry file paths ({key!r})")
        return value
    if isinstance(value, dict):
        if depth > 3:
            raise ValueError("migration event payloads are shallow")
        return {k: _check_value(k, v, depth + 1) for k, v in _check_keys(value).items()}
    if isinstance(value, list | tuple):
        return [_check_value(key, v, depth + 1) for v in list(value)[:MAX_IDS]]
    return value


def _check_keys(payload: dict[str, Any]) -> dict[str, Any]:
    for key in payload:
        lowered = str(key).lower()
        if any(lowered == bad or lowered.endswith(f"_{bad}") for bad in _FORBIDDEN_KEYS):
            raise ValueError(f"migration event payloads never carry {key!r}")
    return payload


def clean(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as sent: UUIDs and dates as text, id lists capped with ``count`` kept; raises ValueError for keys
    or values that look like credentials, URLs with userinfo or paths."""
    data: dict[str, Any] = {}
    for key, value in _check_keys(payload).items():
        if key in _ID_LISTS and isinstance(value, list | tuple):
            data.setdefault("count", len(value))
        data[key] = _check_value(key, value)
    return data


def job_payload(job: MigrationJob, source: MigrationSource | None = None) -> dict[str, Any]:
    """The fields every job event starts with."""
    return {"migration_job_id": job.id, "migration_source_id": job.source_id,
            "adapter": source.adapter if source is not None else (job.params or {}).get("adapter"),
            "kind": job.kind}  # fmt: skip


def emit(db: Session, event_type: str, job: MigrationJob, payload: dict[str, Any] | None = None, *,
         source: MigrationSource | None = None) -> None:  # fmt: skip
    """Queue a migration hook event about ``job`` (delivered after commit, to the job's owner's audience)."""
    if event_type not in HOOK or event_type not in HOOK_EVENTS:
        raise ValueError(f"unknown migration hook event {event_type}")
    if source is None and job.source_id is not None:
        source = db.get(MigrationSource, job.source_id)
    data = {**job_payload(job, source), **(payload or {})}
    hooks.emit(db, event_type, clean(data), user_id=job.owner_id)


def managers(db: Session) -> list[uuid.UUID]:
    """Active people who hold ``migration.manage``."""
    from sonara.models import Permission, Role, RolePermission, User, UserRole

    return list(db.scalars(
        select(UserRole.user_id).join(Role, Role.id == UserRole.role_id)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.code == RolePermission.permission_code)
        .join(User, User.id == UserRole.user_id)
        .where(Permission.code == "migration.manage", User.is_active.is_(True), User.kind == "person").distinct()
    ))  # fmt: skip


def audience(db: Session, owner_id: uuid.UUID | None) -> list[uuid.UUID]:
    """Who sees a job, source or review live: its owner and the migration managers."""
    people = managers(db)
    if owner_id is not None:
        people.append(owner_id)
    return list(dict.fromkeys(people))


def publish(db: Session, event_type: str, payload: dict[str, Any], *, user_ids: list[uuid.UUID]) -> None:
    """A real-time event after commit to ``user_ids``."""
    if event_type not in REALTIME:
        raise ValueError(f"unknown migration real-time event {event_type}")
    if user_ids:
        realtime.after_commit(db, user_ids, event_type, clean(payload))


def _job_live(job: MigrationJob) -> dict[str, Any]:
    return {"job_id": job.id, "kind": job.kind, "state": job.state, "step": job.step,
            "waiting_for": job.waiting_for, "source_id": job.source_id}  # fmt: skip


def job_changed(db: Session, job: MigrationJob) -> None:
    """``migration.job_updated`` for a job's state, step or waiting reason."""
    publish(db, "migration.job_updated", _job_live(job), user_ids=audience(db, job.owner_id))


def progress(
    db: Session, job: MigrationJob, stage: MigrationJobStage | None = None, *, final: bool = False
) -> bool:
    """A throttled ``migration.progress`` snapshot (``final`` always sends). Returns whether it was sent."""
    if not final:
        try:
            if not get_redis().set(f"migration:progress:{job.id}", "1", nx=True, ex=PROGRESS_EVERY_S):
                return False
        except Exception:  # Redis down: progress is best-effort
            return False
    payload = {**_job_live(job), "counters": _counts(job.counters)}
    if stage is not None:
        payload.update(
            {"category": stage.category, "stage": stage.stage, "stage_counters": _counts(stage.counters)}
        )
    publish(db, "migration.progress", payload, user_ids=audience(db, job.owner_id))
    return True


def _counts(counters: dict[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (counters or {}).items() if isinstance(v, int | float)}


def stage_changed(db: Session, job: MigrationJob, stage: MigrationJobStage) -> None:
    """``migration.stage_updated`` when a stage starts or ends."""
    publish(db, "migration.stage_updated", {"job_id": job.id, "category": stage.category, "stage": stage.stage,
                                            "state": stage.state, "counters": _counts(stage.counters)},
            user_ids=audience(db, job.owner_id))  # fmt: skip


def review_changed(
    db: Session, owner_id: uuid.UUID, *, job_id: uuid.UUID | None = None, count: int | None = None
) -> None:
    """``migration.review_changed`` when review items were added or decided (one per batch)."""
    publish(
        db, "migration.review_changed", {"job_id": job_id, "count": count}, user_ids=audience(db, owner_id)
    )


def upload_ready(db: Session, upload: MigrationUpload) -> None:
    publish(db, "migration.upload_ready", {"upload_id": upload.id, "state": upload.state,
                                           "detected_kind": upload.detected_kind}, user_ids=[upload.owner_id])  # fmt: skip


def source_updated(db: Session, source: MigrationSource) -> None:
    publish(db, "migration.source_updated", {"source_id": source.id, "state": source.state},
            user_ids=audience(db, source.owner_id))  # fmt: skip


def notify_export(db: Session, job: MigrationJob, state: str) -> None:
    """An export job finished: "Your export is ready" (``state`` completed) or "Export failed", to its owner, with
    ``data = {kind: "migration_export", event: export_ready | export_failed, export_id, format}`` and no ``job_id``:
    it opens the Exports page, not a migration job. Cancelled or paused exports send nothing."""
    from sonara.models import MigrationExport
    from sonara.services.notifications import notify as send

    if job.owner_id is None or state not in ("completed", "failed"):
        return
    what = "export_ready" if state == "completed" else "export_failed"
    raw = (job.params or {}).get("export_id")
    try:
        export = db.get(MigrationExport, uuid.UUID(str(raw))) if raw else None
    except ValueError:
        export = None
    if export is None or (what == "export_ready" and export.state != "ready"):
        return
    title, body = _NOTIFY_TEXT[what]
    name = _EXPORT_FORMATS.get(export.format, "Your export")
    data = clean({"kind": "migration_export", "export_id": export.id, "event": what, "format": export.format})
    send(db, job.owner_id, "migration", title, body.format(name=name), data=data,
         group_key=f"migration:export:{export.id}:{what}", instant=True)  # fmt: skip


def notify(db: Session, job: MigrationJob, what: str, *, name: str | None = None,
           extra: dict[str, Any] | None = None) -> None:  # fmt: skip
    """One notification about a job to its owner (category ``migration``, sent at once). ``name`` is the plan's or
    source's name (plain text)."""
    from sonara.services.notifications import notify as send

    if what not in NOTIFICATIONS:
        raise ValueError(f"unknown migration notification {what!r}")
    if job.owner_id is None:
        return
    if name is None:
        source = db.get(MigrationSource, job.source_id) if job.source_id else None
        name = source.name if source is not None else "Migration"
    title, body = _NOTIFY_TEXT[what]
    data = clean({"job_id": job.id, "source_id": job.source_id, "event": what, **(extra or {})})
    send(db, job.owner_id, "migration", title, body.format(name=name), data=data,
         group_key=f"migration:{job.id}:{what}", instant=True)  # fmt: skip


__all__ = ["HOOK", "MAX_IDS", "NOTIFICATIONS", "PROGRESS_EVERY_S", "REALTIME", "audience", "clean", "emit",
           "job_changed", "job_payload", "managers", "notify", "notify_export", "progress", "publish",
           "review_changed", "source_updated", "stage_changed", "upload_ready"]  # fmt: skip
