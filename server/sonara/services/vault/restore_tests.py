"""Restore tests (owner: recovery builder, decisions §9): ``restore_test`` jobs that restore a point into a
temporary database (``sonara_vault_test_<8 hex>``) and the drills folder, check it and clean up; the
``vault_restore_tests`` rows and when a policy's test is overdue.

Stub until the recovery builder implements it.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.models import VaultJob

__all__ = ["overdue", "start"]


def start(
    db: Session, *, point_id: uuid.UUID, scope: str, origin: str, actor_id: uuid.UUID | None
) -> VaultJob:
    """Queue a ``restore_test`` job for a point with ``scope`` (``RESTORE_TEST_SCOPES``)."""
    raise NotImplementedError("recovery builder: restore_tests.start")


def overdue(db: Session, policy_id: uuid.UUID) -> bool:
    """Whether the policy's last passing restore test is older than its interval (or there is none)."""
    raise NotImplementedError("recovery builder: overdue")
