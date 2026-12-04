"""B5 (experience): sharing collection definitions (§51.30). Like Flow's workflow shares: a personal collection shared
with people or roles becomes ``shared``; ``view`` is read-only, ``edit`` collaborative; system collections aren't
shared (managers manage them). Sharing never transfers media, the owner's listening data, priorities or decisions.
Demo guests are refused (``public_sharing``).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, User
from sonara.services.collections.base import not_built


def shares(db: Session, user: User, collection: Collection) -> list[dict[str, Any]]:
    """``GET /collections/{id}/shares``: ``[{user_id | role, name, access}]``."""
    not_built("Collection sharing")


def set_shares(
    db: Session, user: User, collection: Collection, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """``PUT /collections/{id}/shares``: replace the shares (``[{user_id | role, access}]``, at most 100)."""
    not_built("Collection sharing")
