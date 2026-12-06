"""Listening history (builder MH; decisions §10, spec §54.22-54.25): streaming pages of ``ListenRecord`` → identity
→ dedupe → bulk insert into ``listening_events`` with the provenance columns and ``listening_event_sources``
(``on_conflict_do_nothing``), never ``playback.record_event``, no hooks per event, durations never fabricated.
MH registers ``history``.

:func:`client_event_id` is the shared rule for imported events' ``client_event_id`` (decisions §10), implemented here
so every builder (bundles too) computes the same value.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob
from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import BatchResult, StageContext


def client_event_id(source_id: uuid.UUID, source_event_id: str) -> str:
    """``mig:`` + the first 40 hex characters of sha256(source id + source event id): the idempotency key of an
    imported listening event (``listening_events.client_event_id``)."""
    digest = hashlib.sha256(f"{source_id}{source_event_id}".encode()).hexdigest()
    return f"mig:{digest[:40]}"


def write_listens(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Insert a batch of ``ListenRecord`` s for ``ctx.scope.user_id`` (see the module docstring)."""
    not_built("Migrating listening history")


def remove_job_events(db: Session, job: MigrationJob) -> int:
    """Rollback: delete the events a job inserted (``migration_job_id``) and its provenance rows on merged events."""
    not_built("Rolling back imported history")


__all__ = ["client_event_id", "remove_job_events", "write_listens"]
