"""Making a Blend's playlist (decisions §7; builder BG): job kind ``generate`` (started only by
``jobs.request_refresh``). :func:`current` is the one way to read the playlist as it stands."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendEntry
from sonara.services.blend.jobs import JobContext


def current(db: Session, blend: Blend) -> list[BlendEntry]:
    """The entries of the Blend's playlist now, in order (nothing before the first one; tracks taken out by hand since
    the last generation are left out). Show them through ``items.resolve``."""
    if blend.current_snapshot_id is None:
        return []
    return list(
        db.scalars(
            select(BlendEntry)
            .where(BlendEntry.snapshot_id == blend.current_snapshot_id, BlendEntry.removed_at.is_(None))
            .order_by(BlendEntry.position, BlendEntry.id)
        )
    )


def run(ctx: JobContext) -> dict[str, Any]:
    """The ``generate`` job (register it with ``jobs.handler("generate")``): tastes, pools, scores, filters, order; then
    ``ctx.lock_blend()``, the snapshot with its entries and ``service.record_generated``, all committed together."""
    raise NotImplementedError("BG (generation) builds blend.generate.run")
