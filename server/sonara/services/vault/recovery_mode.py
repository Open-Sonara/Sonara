"""Recovery mode (owner: recovery builder, decisions §11): after a full restore the server starts with schedules,
outgoing integrations and deletions paused until an admin works through the checklist
(``config.VaultRecoveryState``).

Stub until the recovery builder implements it.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

__all__ = ["is_active"]


def is_active(db: Session) -> bool:
    """Whether recovery mode is on (``vault_recovery`` state ``active``). Cheap: read through ``config.recovery``."""
    raise NotImplementedError("recovery builder: is_active")
