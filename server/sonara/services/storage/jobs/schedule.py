"""``storage.jobs`` (every minute): start due scheduled jobs and give dead workers' jobs to another worker
(:func:`common.reconcile`), run scheduled rules (:func:`tiering.run_due`), poll archive restores
(:func:`restore.poll`), and resume jobs the background transfer manager held back once they may run again (a pause
ended, their window opened, remote streams stopped: :func:`background.resume_waiting`). Each part runs in its own
transaction; one failing doesn't stop the others."""

from __future__ import annotations

import logging

from sonara.db.session import session_scope
from sonara.services.storage import background
from sonara.services.storage.jobs import common, restore, tiering

logger = logging.getLogger("sonara.storage.jobs")


def tick() -> dict[str, int]:
    counts = {"reconciled": 0, "rules": 0, "restores": 0, "resumed": 0}
    try:
        with session_scope() as db:
            counts["reconciled"] = common.reconcile(db)
    except Exception:
        logger.exception("storage job reconcile failed")
    try:
        counts["rules"] = tiering.run_due()
    except Exception:
        logger.exception("storage rule runs failed")
    try:
        with session_scope() as db:
            counts["restores"] = restore.poll(db)
    except Exception:
        logger.exception("storage restore polling failed")
    try:
        with session_scope() as db:
            background.prune(db)
            counts["resumed"] = background.resume_waiting(db)
    except Exception:
        logger.exception("resuming waiting storage jobs failed")
    return counts


__all__ = ["tick"]
