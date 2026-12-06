"""Reference-only recordings and missing references (builder MI; decisions §7, spec §54.27).

Contract: :func:`reference_recording` creates (or finds) a version-aware ``external_recordings`` row for a track
record without a file — never a bare ``tracks`` row (prune_orphans deletes those) — so playlist slots, favorites and
history keep pointing at it until the recording arrives; :func:`reconcile` fills slots and wishlist entries through
the indexed resolver; :func:`wishlist_entries` creates optional wishlist entries (``origin='migration'``,
``automatic=false``, idempotent). Never ``missing_recordings``, never acquisition from history. MI registers
``wishlist`` and ``library``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import StageContext
from sonara.services.migrate.records import TrackRecord


def reference_recording(db: Session, record: TrackRecord) -> uuid.UUID:
    """The ``external_recordings`` id for a record without a file (version-aware; created when missing)."""
    not_built("Reference-only recordings")


def reconcile(db: Session, *, user_id: uuid.UUID | None = None, limit: int = 1000) -> int:
    """Resolve unresolved references against the library (filling playlist slots and wishlist entries)."""
    not_built("Resolving missing references")


def wishlist_entries(ctx: StageContext, items: list[tuple[TrackRecord, Any]]) -> int:
    """Optional wishlist entries for unmatched items when the plan asks (idempotent through mappings)."""
    not_built("Wishlist entries from migrations")


__all__ = ["reconcile", "reference_recording", "wishlist_entries"]
