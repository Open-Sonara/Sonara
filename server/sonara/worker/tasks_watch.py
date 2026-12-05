"""Sonara Watch's Celery tasks (Phase 37). Thin, like ``worker/tasks_collections.py``: ids only, the database is the
source of truth. Six system schedules, each one batched pass (never one task per artist or target).

Every pass returns at once when there's nothing to do (one indexed lookup), so a server that never uses Watch pays
almost nothing and makes no provider request. A pass whose builder hasn't built it yet is skipped
(``{"skipped": "not_built"}``), not counted as a failure. Watch jobs on ``collection_jobs`` (``watch_refresh``,
``watch_preview``, ``watch_report``) run through ``collections.job`` like Collections' own.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import exists, or_, select, text
from sqlalchemy.orm import Session

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks.watch")


def _record(task_name: str, entity_id: str | None, error: str | None) -> None:
    with session_scope() as db:
        scheduling.record_result(db, task_name, uuid.UUID(entity_id) if entity_id else None, error=error)


def _scheduled(task_name: str, entity_id: str | None, guard: Callable[[Session], bool],
               work: Callable[[Session], dict[str, Any]]) -> dict[str, Any]:  # fmt: skip
    """Run a scheduled pass: ``guard`` (cheap) decides whether there's anything to do, ``work`` does it in a
    savepoint; a part of Watch (or Collections) that isn't built is skipped."""
    from sonara.services.collections.base import NotSupported

    try:
        with session_scope() as db:
            if not guard(db):
                result: dict[str, Any] = {"skipped": "nothing_to_do"}
            else:
                try:
                    with db.begin_nested():
                        result = work(db)
                except NotSupported:  # watch.base.NotSupported is a subclass
                    result = {"skipped": "not_built"}
    except Exception as exc:
        _record(task_name, entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record(task_name, entity_id, None)
    return result


def _monitoring_on(db: Session) -> bool:
    from sonara.services.collections.base import settings

    cfg = settings(db)
    return bool(cfg.enabled and cfg.monitoring_enabled)


def _detect_wanted(db: Session) -> bool:
    """An automatic, unpaused monitor with a MusicBrainz artist exists (batched detection has something to find)."""
    from sonara.models import FollowedArtist

    if not _monitoring_on(db):
        return False
    return bool(db.scalar(select(exists().where(
        FollowedArtist.monitoring.notin_(("disabled", "manual")),
        FollowedArtist.monitoring_paused_at.is_(None),
        FollowedArtist.musicbrainz_artist_id.isnot(None),
    ))))  # fmt: skip


def _active_targets(db: Session) -> bool:
    from sonara.models import MonitoringTarget

    if not _monitoring_on(db):
        return False
    return bool(db.scalar(select(exists().where(MonitoringTarget.state == "active"))))


def _reminders_due(db: Session) -> bool:
    """A pending reminder is due today somewhere (time zones run up to a day ahead of UTC), or a notification's
    webhooks and module delivery wait for someone's quiet hours to end (the reminder pass sends them; it runs every
    ten minutes whether or not digests are on)."""
    from sonara.models import Notification, ReleaseReminder
    from sonara.services import notifications
    from sonara.services.watch import clock

    horizon = clock.today_utc() + timedelta(days=1)
    due = exists().where(ReleaseReminder.state == "pending", ReleaseReminder.due_on <= horizon)
    # the partial index's own predicate (ix_notifications_outbound_deferred), written literally so it's always used
    waiting = exists(select(Notification.id).where(
        text(f"(notifications.data ->> '{notifications.OUTBOUND}') = 'deferred'")))  # fmt: skip
    return bool(db.scalar(select(or_(due, waiting))))


def _anything_watched(db: Session) -> bool:
    """Someone follows or monitors an artist, keeps a target or a reminder (the digest has someone to write to)."""
    from sonara.models import FollowedArtist, MonitoringTarget, ReleaseReminder

    follows = select(exists().where(FollowedArtist.id.isnot(None))).scalar_subquery()
    targets = select(exists().where(MonitoringTarget.state == "active")).scalar_subquery()
    reminders = select(exists().where(ReleaseReminder.state == "pending")).scalar_subquery()
    return bool(db.scalar(select(follows | targets | reminders)))


def _generated_playlists(db: Session) -> bool:
    from sonara.models import SmartPlaylist

    return bool(db.scalar(select(exists().where(SmartPlaylist.generator.isnot(None)))))


def _always(db: Session) -> bool:
    return True


@celery_app.task(name="watch.detect", queue="default")
def detect(entity_id: str | None = None) -> dict[str, Any]:
    """Batched release detection (ListenBrainz fresh releases once a day; WE)."""
    from sonara.services.watch import detect as detection

    return _scheduled("watch.detect", entity_id, _detect_wanted, detection.run)


@celery_app.task(name="watch.targets", queue="default")
def targets(entity_id: str | None = None) -> dict[str, Any]:
    """Due monitoring targets within the request budget (WE's pass over WS's executors)."""
    from sonara.services.watch import schedule

    return _scheduled("watch.targets", entity_id, _active_targets, schedule.run_targets)


@celery_app.task(name="watch.reminders", queue="default")
def reminders(entity_id: str | None = None) -> dict[str, Any]:
    """Release reminders due today in each person's time zone (WN)."""
    from sonara.services.watch import reminders as release_reminders

    return _scheduled("watch.reminders", entity_id, _reminders_due, release_reminders.run_due)


@celery_app.task(name="watch.digest", queue="default")
def digest(entity_id: str | None = None) -> dict[str, Any]:
    """The Watch digest for people whose frequency is due (WN)."""
    from sonara.services.watch import notify

    return _scheduled("watch.digest", entity_id, _anything_watched, notify.run_digest)


@celery_app.task(name="watch.radar", queue="default")
def radar(entity_id: str | None = None) -> dict[str, Any]:
    """Generated playlists due a refresh, Radar snapshots (WD)."""
    from sonara.services.watch import radar as release_radar

    return _scheduled("watch.radar", entity_id, _generated_playlists, release_radar.run_due)


@celery_app.task(name="watch.cleanup", queue="default")
def cleanup(entity_id: str | None = None) -> dict[str, Any]:
    """Watch's retention (change events, ledger, inbox decisions, usage, Radar snapshots)."""
    from sonara.services.watch import cleanup as retention

    return _scheduled("watch.cleanup", entity_id, _always, retention.run)
