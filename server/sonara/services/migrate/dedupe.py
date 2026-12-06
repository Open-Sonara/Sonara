"""History dedupe across sources (builder MH; decisions §10, spec §54.23): a new event is a probable duplicate only
from a different source (or native vs imported), same user and recording identity, start within the tolerance, and
one-to-one; ambiguous → separate or review; genuine repeats of one source are never merged.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.migrate.base import not_built


@dataclass(slots=True)
class DedupeMatch:
    index: int  # the incoming record's position in the batch
    event_id: uuid.UUID | None  # the existing event it merges into (None: ambiguous)
    ambiguous: bool = False


def find(db: Session, *, user_id: uuid.UUID, source_id: uuid.UUID, records: list[Any],
         tolerance_s: int) -> list[DedupeMatch]:  # fmt: skip
    """Probable duplicates of a batch of resolved listens among existing events (batched by time window)."""
    not_built("History dedupe")


__all__ = ["DedupeMatch", "find"]
