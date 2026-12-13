"""Milestones and first known listens (decisions §7.2). **Owned by BR (rediscovery); stub until then.**"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from sqlalchemy.orm import Session

from sonara.models import TimeMachineMilestone, User

__all__ = ["list_milestones"]


def list_milestones(
    db: Session,
    user: User,
    *,
    first: date | None = None,
    last: date | None = None,
    kinds: Sequence[str] | None = None,
) -> list[TimeMachineMilestone]:
    """The person's stored milestones (verified only), oldest first, optionally those whose local day lies in
    ``first``…``last`` and of ``kinds``."""
    raise NotImplementedError("timemachine.milestones.list_milestones is built by BR (rediscovery)")
