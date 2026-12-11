"""Recovery point creation (owner: engine builder, decisions §7): the ``backup`` job handler, the point manifest, the
database dump (format v2), files, configuration and catalog parts, copies to every destination of the policy.

Stub until the engine builder implements it; the signatures are the contract other modules call.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.models import VaultJob, VaultRecoveryPoint

__all__ = ["create_point", "create_point_sync"]


def create_point(
    db: Session,
    *,
    policy_id: uuid.UUID | None,
    kind: str,
    categories: list[str],
    destination_ids: list[uuid.UUID],
    origin: str,
    actor_id: uuid.UUID | None,
    operation_id: uuid.UUID | None = None,
    note: str | None = None,
) -> VaultJob:
    """Queue a ``backup`` job that creates a recovery point of ``kind`` (``POINT_KINDS``) holding ``categories``
    (registry ``CATEGORIES`` names) on ``destination_ids`` (empty: the policy's destinations, or this server's
    folder). ``origin`` is one of ``JOB_ORIGINS``. Returns the job (``job_key`` dedupes a policy's run); the point
    row is created when the job starts. Raises ``Conflict`` when a destination can't take the point."""
    raise NotImplementedError("engine builder: create_point")


def create_point_sync(
    db: Session,
    *,
    kind: str,
    categories: list[str],
    destination_ids: list[uuid.UUID],
    origin: str,
    actor_id: uuid.UUID | None,
    operation_id: uuid.UUID | None = None,
) -> VaultRecoveryPoint:
    """Create a recovery point in this process and return it once it is complete (pre-upgrade points, a protected
    operation's database point, the CLI). Commits as it goes; raises ``SonaraError`` subclasses with safe messages
    when it can't."""
    raise NotImplementedError("engine builder: create_point_sync")
