"""Automation after a migration (builder MC; decisions §9, spec §54.47): the ``defer`` policy's storage, the follow-up
automation preview and its approval, and the direct gates' shared questions.

Contract: :func:`defer` is called by Flow intake for Flow-bound events under the ``defer`` policy: store the event in
``migration_deferred_events`` (≤ 50,000 per job, then only counted) and return True; until it is built it raises
``NotSupported`` and intake holds the event back like ``suppress`` (counted). :func:`followup_preview` /
:func:`followup_approve` replay deferred events into intake with origin ``migration`` (never via unprocessed
FlowEvents) and set ``followup_reviewed_at``. :func:`followup_pending` tells the daily passes (enrollment,
auto-acquire) to skip a person's imported favorites and follows until a person reviewed the follow-up.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, User
from sonara.services.flow.context import MigrationContext
from sonara.services.migrate.base import not_built


def defer(db: Session, ctx: MigrationContext, event_type: str, payload: dict[str, Any],
          user_id: uuid.UUID | None) -> bool:  # fmt: skip
    """Keep a Flow-bound event for the follow-up preview; True when kept (or counted past the cap)."""
    not_built("Deferring automation events")


def followup_preview(db: Session, job: MigrationJob, by: User) -> dict[str, Any]:
    """Which workflows would run on how many deferred events, and which acquisitions, replications or monitoring
    would start."""
    not_built("The follow-up automation preview")


def followup_approve(db: Session, job: MigrationJob, by: User, selection: dict[str, Any]) -> dict[str, Any]:
    """Replay the selected deferred events into Flow intake (origin ``migration``) and mark the follow-up reviewed."""
    not_built("The follow-up automation preview")


def followup_pending(db: Session, user_id: uuid.UUID) -> bool:
    """Whether a finished migration into this person's account still waits for its follow-up review."""
    not_built("The follow-up automation review")


__all__ = ["defer", "followup_approve", "followup_pending", "followup_preview"]
