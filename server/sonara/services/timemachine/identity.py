"""Identity and substitution for historical lists (decisions §7.3). **Owned by BM (mixes); stub until then.**

Never runs version collapse or ``preferred_version`` on historical lists (TI11); every substitution carries its
reason.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.timemachine.items import Substitution

__all__ = ["resolve"]


def resolve(
    db: Session, user: User, keys: Sequence[str], *, mode: str | None = None
) -> dict[str, Substitution | None]:
    """For each recording key, what plays (``mode`` ``exact``/``equivalent``/``related_approved``; default the
    person's ``substitution.mode`` preference): a :class:`Substitution` (the played track, any file of it, or an
    approved related version from ``timemachine_substitutions``), or None when nothing plays (the item stays a
    reference or is skipped, per the ``substitution.unavailable`` preference)."""
    raise NotImplementedError("timemachine.identity.resolve is built by BM (mixes)")
