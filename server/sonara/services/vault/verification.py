"""Recovery point verification (owner: recovery builder, decisions §9): ``verify`` jobs at the levels of
``VERIFICATION_LEVELS`` (quick listing, sampled or full reads with SHA-256), ``vault_verifications`` rows, point
verification states and the chain of incremental points.

Stub until the recovery builder implements it.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.models import VaultJob

__all__ = ["chain_valid", "start"]


def start(
    db: Session, *, point_id: uuid.UUID, level: str, origin: str, actor_id: uuid.UUID | None
) -> VaultJob:
    """Queue a ``verify`` job for a point at ``level`` (``VERIFICATION_LEVELS``); an active verification of the same
    point and level is returned instead of a second one."""
    raise NotImplementedError("recovery builder: verification.start")


def chain_valid(db: Session, point_id: uuid.UUID) -> bool:
    """Whether the point and every point it depends on (``parent_id``/``base_id``) are complete and not damaged."""
    raise NotImplementedError("recovery builder: chain_valid")
