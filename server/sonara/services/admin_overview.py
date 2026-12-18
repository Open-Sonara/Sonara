"""Figures for the administration dashboard: the library, people, playback and background work."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    AuthSession,
    Device,
    DownloadJob,
    ImportBatch,
    LibraryScan,
    Playlist,
    ScheduledTask,
    SourceSubscription,
    Track,
    User,
)
from sonara.services import service_keys
from sonara.services.library import browse


def _count(db: Session, stmt: Any) -> int:
    return int(db.scalar(stmt) or 0)


def library(db: Session) -> dict[str, Any]:
    """The library page's totals (``browse.library_stats``), so the two never say different things."""
    stats = browse.library_stats(db)
    return {
        "tracks": stats.tracks,
        "missing_tracks": _count(
            db, select(func.count()).select_from(Track).where(Track.available.is_(False))
        ),
        "albums": stats.albums,
        "artists": stats.artists,
        "playlists": _count(db, select(func.count()).select_from(Playlist)),
        "audio_bytes": stats.size_bytes,
        "audio_files": _count(
            db, select(func.count()).select_from(AudioFile).where(AudioFile.status == "present")
        ),
    }


def people(db: Session) -> dict[str, Any]:
    now = utcnow()
    live = (AuthSession.revoked_at.is_(None), AuthSession.expires_at > now)
    distinct_users = func.count(func.distinct(AuthSession.user_id))
    return {
        "users": _count(db, select(func.count()).select_from(User)),
        "active_users": _count(db, select(func.count()).select_from(User).where(User.is_active.is_(True))),
        "signed_in_last_24h": _count(
            db, select(distinct_users).where(*live, AuthSession.last_seen_at > now - timedelta(days=1))
        ),
        "with_sessions": _count(db, select(distinct_users).where(*live)),
    }


def playback(db: Session) -> dict[str, Any]:
    """Devices connected over Sonara Connect right now, and how many of them are playing."""
    from sonara.services import connect

    # a hidden device comes back the moment it connects
    devices = list(db.execute(select(Device.id, Device.user_id).where(Device.hidden_at.is_(None))).all())
    by_user: dict[Any, list[Any]] = {}
    for device_id, user_id in devices:
        by_user.setdefault(user_id, []).append(device_id)
    online = playing = listeners = 0
    for user_id, ids in by_user.items():
        here = connect.online_ids(user_id, ids)
        online += len(here)
        state = connect.get_state(user_id)
        if here and state and state.get("playing") and state.get("device_id") in {str(i) for i in here}:
            playing += 1
        if here:
            listeners += 1
    return {"devices_online": online, "users_online": listeners, "playing_now": playing}


def jobs(db: Session) -> dict[str, Any]:
    now = utcnow()
    week = now - timedelta(days=7)
    downloads = dict(db.execute(select(DownloadJob.state, func.count()).group_by(DownloadJob.state)).all())
    failed_recent = _count(db, select(func.count()).select_from(DownloadJob).where(
        DownloadJob.state == "failed", DownloadJob.finished_at > week))  # fmt: skip
    imports_active = _count(db, select(func.count()).select_from(ImportBatch)
                            .where(ImportBatch.state.in_(("queued", "matching"))))  # fmt: skip
    recent_imports = [
        {"id": str(b.id), "name": b.name, "state": b.state, "total": b.total, "matched": b.matched,
         "finished_at": b.finished_at}
        for b in db.scalars(select(ImportBatch).where(ImportBatch.finished_at > week)
                            .order_by(ImportBatch.finished_at.desc()).limit(5))
    ]  # fmt: skip
    last_scan = db.scalar(select(LibraryScan).order_by(LibraryScan.created_at.desc()).limit(1))
    failing_tasks = [
        {"task": t.task_name, "error": t.last_error, "last_run_at": t.last_run_at}
        for t in db.scalars(select(ScheduledTask).where(ScheduledTask.last_status == "failed",
                                                        ScheduledTask.entity_id.is_(None))
                            .order_by(ScheduledTask.task_name))
    ]  # fmt: skip
    failing_subscriptions = _count(db, select(func.count()).select_from(SourceSubscription)
                                   .where(SourceSubscription.last_error.isnot(None)))  # fmt: skip
    from sonara.services.acquisition import RUNNING_STATES

    return {
        "downloads": {
            "queued": int(downloads.get("queued", 0)),
            "running": sum(int(downloads.get(s, 0)) for s in RUNNING_STATES),
            "awaiting_approval": int(downloads.get("awaiting_approval", 0)),
            "failed_last_7_days": failed_recent,
        },
        "imports_active": imports_active,
        "recent_imports": recent_imports,
        "last_scan": {"state": last_scan.state, "kind": last_scan.kind, "created_at": last_scan.created_at,
                      "finished_at": last_scan.finished_at, "files_added": last_scan.files_added,
                      "files_missing": last_scan.files_missing, "errors": last_scan.errors} if last_scan else None,
        "failing_tasks": failing_tasks,
        "failing_subscriptions": failing_subscriptions,
    }  # fmt: skip


def overview(db: Session) -> dict[str, Any]:
    return {"version": __version__, "generated_at": utcnow(), "library": library(db), "people": people(db),
            "playback": playback(db), "jobs": jobs(db)}  # fmt: skip


def export_configuration(db: Session) -> dict[str, Any]:
    """Every settings group plus the non-secret deployment settings, for backups and support requests."""
    from sonara.core.config import get_settings
    from sonara.services.settings import all_public_groups

    s = get_settings()
    deployment = {
        "public_url": s.public_url,
        "library_bases": [str(p) for p in s.library_bases],
        "data_dir": str(s.data_dir),
        "downloads_dir": str(s.resolved_downloads_dir),
        "cookie_secure": s.cookie_secure,
        "cors_origins": s.cors_origins,
        "trusted_proxies": [str(n) for n in s.trusted_networks],
        "max_download_concurrency": s.max_download_concurrency,
        "worker_concurrency": s.worker_concurrency,
        "lastfm_api_key_set": service_keys.get("lastfm_api_key") is not None,
        "oidc_client_secret_set": service_keys.get("oidc_client_secret") is not None,
        "secret_key_from_environment": s.secret_key is not None,
        "setup_token_set": s.setup_token is not None,
    }
    return {
        "format": "sonara-configuration",
        "version": 1,
        "sonara_version": __version__,
        "exported_at": utcnow().isoformat(),
        "settings": {name: group.model_dump(mode="json") for name, group in all_public_groups(db).items()},
        "deployment": deployment,
    }
