"""Sonara Quality's events: hook events (modules, event webhooks and Sonara Flow; ``HOOK_EVENTS``) and real-time
events for the web app (channel ``quality``).

Every hook event is a ``system`` event about shared assets (event webhooks and the personal and shared workflows of
people with ``library.view`` and ``quality.use`` receive them, ``hooks.EVENT_PERMISSIONS``; modules need
``library:read``; actions that change shared assets declare ``quality.manage``, QD18). Payloads carry stable ids
(track, audio file, job, backup, candidate, profile) and plain quality values, never file paths, credentials or
signed URLs (:func:`emit` refuses keys that look like either). Bulk work (scans, cleanups) emits one event per run
with ``count`` plus at most :data:`MAX_IDS` ids. Byte checksums of storage copies stay ``storage.integrity_failed``; regenerated variants stay
``storage.variant_generated``; database backups stay ``backup.completed``.

Real-time events go to the people holding ``quality.use`` (channel permission; API keys also need the channel's
scope ``library:read``). Modules follow Quality through the hook events, not the real-time channel. They are snapshots: :func:`progress` sends at most one every :data:`PROGRESS_EVERY_S` seconds per job; clients that
reconnect refetch the REST state.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import QualityJob
from sonara.services import events as realtime
from sonara.services import hooks
from sonara.services.modules.manifest import HOOK_EVENTS

MAX_IDS = 100
PROGRESS_EVERY_S = 2
# Hook events (registered in HOOK_EVENTS, described for Flow in flow/nodes/triggers.py). Payload fields per event are
# listed in contracts.md and in the trigger descriptions.
HOOK = (
    "quality.analysis_completed",
    "quality.analysis_failed",
    "quality.integrity_failed",
    "quality.suspected_transcode",
    "quality.profile_violation",
    "quality.target_achieved",
    "quality.fallback_accepted",
    "quality.fallback_available",
    "quality.upgrade_available",
    "quality.approval_required",
    "quality.upgrade_started",
    "quality.upgrade_completed",
    "quality.upgrade_failed",
    "quality.preferred_changed",
    "quality.backup_created",
    "quality.backup_failed",
    "quality.backup_expiring",
    "quality.backup_expired",
    "quality.backup_quota_reached",
    "quality.rollback_completed",
)
REALTIME = (
    "quality.progress",  # {job_id, kind, state, step, progress, track_id}, throttled
    "quality.job_updated",  # {job_id, kind, state, step, waiting_for, track_id, candidate_id}
    "quality.status_changed",  # {track_ids, count}: recording_quality_status rows changed (batched)
    "quality.candidates_changed",  # {track_ids, count}: upgrade candidates found or decided
    "quality.review_changed",  # {count}: the review queue changed
    "quality.backup_updated",  # {backup_id, state, track_id}
)
_FORBIDDEN_KEYS = ("path", "relative_path", "url", "signed_url", "presigned_url", "token", "secret", "password",
                   "credential")  # fmt: skip
_ID_LISTS = ("track_ids", "audio_file_ids", "candidate_ids", "backup_ids", "job_ids")


def _clean(payload: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key, value in payload.items():
        lowered = key.lower()
        if any(lowered == bad or lowered.endswith(f"_{bad}") for bad in _FORBIDDEN_KEYS):
            raise ValueError(f"quality event payloads never carry {key!r}")
        if isinstance(value, uuid.UUID):
            value = str(value)
        if key in _ID_LISTS and isinstance(value, list | tuple):
            data.setdefault("count", len(value))
            value = [str(v) for v in list(value)[:MAX_IDS]]
        data[key] = value
    return data


def emit(db: Session, event_type: str, payload: dict[str, Any]) -> None:
    """Queue a quality hook event (delivered after commit). Ids may be UUIDs (sent as strings); id lists are capped
    at :data:`MAX_IDS` with ``count`` kept."""
    if event_type not in HOOK or event_type not in HOOK_EVENTS:
        raise ValueError(f"unknown quality hook event {event_type}")
    hooks.emit(db, event_type, _clean(payload), user_id=None)


def quality_users(db: Session) -> list[uuid.UUID]:
    """Everyone who holds ``quality.use`` (active people): the ``quality`` channel's audience."""
    from sonara.models import Permission, Role, RolePermission, User, UserRole

    return list(db.scalars(
        select(UserRole.user_id).join(Role, Role.id == UserRole.role_id)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.code == RolePermission.permission_code)
        .join(User, User.id == UserRole.user_id)
        .where(Permission.code == "quality.use", User.is_active.is_(True), User.kind == "person").distinct()
    ))  # fmt: skip


def publish(db: Session, event_type: str, payload: dict[str, Any], *,
            user_ids: list[uuid.UUID] | None = None) -> None:  # fmt: skip
    """A real-time event after commit, to ``user_ids`` or everyone who holds ``quality.use``."""
    if event_type not in REALTIME:
        raise ValueError(f"unknown quality real-time event {event_type}")
    targets = user_ids if user_ids is not None else quality_users(db)
    if targets:
        realtime.after_commit(db, targets, event_type, _clean(payload))


def _job_payload(job: QualityJob) -> dict[str, Any]:
    return {"job_id": str(job.id), "kind": job.kind, "state": job.state, "step": job.step,
            "waiting_for": job.waiting_for, "progress": job.progress,
            "track_id": str(job.track_id) if job.track_id else None,
            "candidate_id": str(job.candidate_id) if job.candidate_id else None}  # fmt: skip


def job_changed(db: Session, job: QualityJob) -> None:
    """``quality.job_updated`` for a job's state or step change (to its starter and the managers)."""
    publish(db, "quality.job_updated", _job_payload(job), user_ids=_job_audience(db, job))


def progress(db: Session, job: QualityJob, *, final: bool = False) -> bool:
    """A throttled ``quality.progress`` snapshot of a job (``final`` always sends). Returns whether it was sent."""
    if not final:
        try:
            if not get_redis().set(f"quality:progress:{job.id}", "1", nx=True, ex=PROGRESS_EVERY_S):
                return False
        except Exception:  # Redis down: progress is best-effort
            return False
    publish(db, "quality.progress", _job_payload(job), user_ids=_job_audience(db, job))
    return True


def _job_audience(db: Session, job: QualityJob) -> list[uuid.UUID]:
    """Who sees a job live: its starter and everyone who may manage Quality (jobs.can_see)."""
    from sonara.models import Permission, Role, RolePermission, User, UserRole

    managers = list(db.scalars(
        select(UserRole.user_id).join(Role, Role.id == UserRole.role_id)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.code == RolePermission.permission_code)
        .join(User, User.id == UserRole.user_id)
        .where(Permission.code == "quality.manage", User.is_active.is_(True), User.kind == "person").distinct()
    ))  # fmt: skip
    if job.created_by_id is not None:
        managers.append(job.created_by_id)
    return list(dict.fromkeys(managers))


def status_changed(db: Session, track_ids: list[uuid.UUID]) -> None:
    """``quality.status_changed`` for a batch of recordings whose status row changed (one event per batch)."""
    if track_ids:
        publish(db, "quality.status_changed", {"track_ids": list(dict.fromkeys(track_ids))})


__all__ = ["HOOK", "MAX_IDS", "REALTIME", "emit", "job_changed", "progress", "publish", "quality_users",
           "status_changed"]  # fmt: skip
