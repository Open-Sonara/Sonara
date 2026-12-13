"""The Migration hand-off (decisions §11.2, TD1, TD2, TX7): one ``timemachine.history_import_completed`` per person
whose listening history a finished import or sync changed, with counts, instead of anything per item.

``migrate.engine._finalize`` calls :func:`import_completed` outside the import's migration context (its events are
the job's summary, not imported history). The import itself already marked the person's months dirty
(``migrate.history.after_history_change`` → ``aggregates.invalidate``); this makes sure the rebuild is queued (one
``aggregate`` job per person, deduplicated by its key) and tells Flow and modules once. People who never used Time
Machine get nothing queued (their first use builds from scratch) but still get the event, so a workflow on it can
start their first look. Nothing is sent while Time Machine is off for the server or the person.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.models import ImportedPlayStatistic, ListeningEvent, MigrationJob, TimeMachineState
from sonara.services.timemachine import aggregates, config, events, preferences
from sonara.services.timemachine.history import LOCAL_DAY_SQL

logger = logging.getLogger(__name__)

FINISHED = ("completed", "completed_with_errors")

__all__ = ["import_completed", "summary"]


def summary(db: Session, job: MigrationJob) -> dict[uuid.UUID, dict[str, Any]]:
    """Per person, what ``job`` added: ``{events, aggregates, first_day, last_day}`` (local days of the person's time
    zone; a day-precision play keeps its date). Bounded by the job's own rows (``migration_job_id``, ``job_id``)."""
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for user_id, count in db.execute(
        select(ListeningEvent.user_id, func.count())
        .where(ListeningEvent.migration_job_id == job.id)
        .group_by(ListeningEvent.user_id)
    ):
        tz = preferences.zone_name(db, user_id)
        first, last = db.execute(
            text(f"SELECT min({LOCAL_DAY_SQL}), max({LOCAL_DAY_SQL}) FROM listening_events le "  # noqa: S608
                 "WHERE le.migration_job_id = :job_id AND le.user_id = :user_id"),
            {"job_id": job.id, "user_id": user_id, "tz": tz},
        ).one()  # fmt: skip
        out[user_id] = {"events": int(count), "aggregates": 0, "first_day": first, "last_day": last}
    for user_id, count in db.execute(
        select(ImportedPlayStatistic.user_id, func.count())
        .where(ImportedPlayStatistic.job_id == job.id)
        .group_by(ImportedPlayStatistic.user_id)
    ):
        entry = out.setdefault(user_id, {"events": 0, "aggregates": 0, "first_day": None, "last_day": None})
        entry["aggregates"] = int(count)
    return out


def import_completed(db: Session, job: MigrationJob) -> int:
    """After an import or sync finished (completed, or completed with errors): queue each changed person's rollup
    rebuild and emit ``timemachine.history_import_completed`` once per person. Returns how many people were told.
    Never raises: a failure here is logged and doesn't change the migration's outcome."""
    if job.kind not in ("import", "sync") or job.state not in FINISHED:
        return 0
    try:
        with db.begin_nested():
            return _announce(db, job)
    except Exception:
        logger.exception("time machine import hand-off failed", extra={"job_id": str(job.id)})
        return 0


def _announce(db: Session, job: MigrationJob) -> int:
    if not config.enabled(db):
        return 0
    told = 0
    for user_id, counts in sorted(summary(db, job).items(), key=lambda item: str(item[0])):
        if not counts["events"] and not counts["aggregates"]:
            continue
        if not preferences.enabled_for(db, user_id):
            continue
        if db.get(TimeMachineState, user_id) is not None:
            aggregates.queue(db, user_id, origin="import")
        first: date | None = counts["first_day"]
        last: date | None = counts["last_day"]
        events.emit(db, user_id, "timemachine.history_import_completed", {
            "job_id": job.id, "source_ids": [job.source_id] if job.source_id else [],
            "events": counts["events"], "aggregates": counts["aggregates"], "first_day": first, "last_day": last,
        })  # fmt: skip
        told += 1
    return told
