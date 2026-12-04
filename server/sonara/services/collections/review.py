"""B3 (acquisition): the review queue (§51.25 "Review Queue"). One list of what waits for the user: recording matches
to review (B1's ``recording_matches``, with ``metadata.edit`` or ``collections.manage`` for shared collections),
acquisition candidates to confirm, missing recordings awaiting approval (``acquisition.approve``), imported
definitions and profiles to review. Downloads awaiting approval, version review and Flow approvals are linked, not
copied.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.collections.base import not_built

KINDS = ("match", "candidate", "approval", "import")


def queue(db: Session, user: User, *, kind: str | None = None, limit: int = 50,
          cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /collections/review``: items ``{kind, id, collection_id, title, detail, created_at, actions}``."""
    not_built("Collection review queue")


def counts(db: Session, user: User) -> dict[str, int]:
    """``GET /collections/review/counts``: per kind."""
    not_built("Collection review queue")
