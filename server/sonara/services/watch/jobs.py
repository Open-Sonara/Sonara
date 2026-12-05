"""Durable Watch jobs on ``collection_jobs`` (kinds ``watch_refresh``, ``watch_preview``, ``watch_report``): the
handlers are registered here once and delegate to their owners, so no builder edits ``collections/jobs.py``.

* ``watch_refresh`` (WS): one monitoring target's check now (``params.target_id``) → ``targets.run_job``;
* ``watch_preview`` (WE): an automatic enrollment preview (``params.user_id``, ``params.rules``) →
  ``schedule.run_preview_job``;
* ``watch_report`` (WP): a monitoring report (``params.user_id``, ``params.period``) → ``insights.run_report_job``.

Job keys: ``watch:target:<target id>``, ``watch:enroll-preview:<user id>``, ``watch:report:<user id>:<period>``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import CollectionJob
from sonara.services.collections import jobs


@jobs.handler("watch_refresh")
def _refresh(db: Session, job: CollectionJob) -> dict[str, Any]:
    from sonara.services.watch import targets

    return targets.run_job(db, job)


@jobs.handler("watch_preview")
def _preview(db: Session, job: CollectionJob) -> dict[str, Any]:
    from sonara.services.watch import schedule

    return schedule.run_preview_job(db, job)


@jobs.handler("watch_report")
def _report(db: Session, job: CollectionJob) -> dict[str, Any]:
    from sonara.services.watch import insights

    return insights.run_report_job(db, job)


__all__: list[str] = []  # handlers only (registered on import)
