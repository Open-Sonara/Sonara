"""Historical soundtracks (decisions §6.2 to 6.4). **Owned by BM (mixes); stubs until then.**

Generation is deterministic (seeded ``random.Random``, stable sorts with recording-key tie-breaks): the same config,
seed and ``data_version`` give the same entries. Every entry goes through ``items.resolve``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import TimeMachineJob, TimeMachineMixSnapshot, User

__all__ = ["generate", "refresh_dynamic", "save_playlist"]


def generate(
    db: Session,
    user: User,
    config: dict[str, Any],
    *,
    mix_id: uuid.UUID | None = None,
    origin: str = "user",
) -> TimeMachineMixSnapshot | TimeMachineJob:
    """Validate ``config`` (§6.2 fields with defaults; ValidationFailed per field), then generate a new snapshot of
    the mix ``mix_id`` (the person's own, else NotFound) or of a new mix (``origin`` ``user``/``flow``/``preset``/
    ``on_this_day``). Small work (aggregated months, at most 2,000 entries) runs inline and returns the snapshot;
    larger work returns the queued ``mix`` job (its result names the snapshot)."""
    raise NotImplementedError("timemachine.mixes.generate is built by BM (mixes)")


def save_playlist(
    db: Session, user: User, snapshot_id: uuid.UUID, *, name: str | None = None
) -> dict[str, Any]:
    """Save a snapshot as a new playlist (``create_playlist`` + ``bulk_add_entries`` + ``_recount``; one
    ``playlist.created`` hook): order and duplicates kept, references with an external recording become unmatched
    slots, snapshot-only references are skipped. Returns ``{playlist_id, added, unmatched, skipped}``. NotFound for
    another person's snapshot."""
    raise NotImplementedError("timemachine.mixes.save_playlist is built by BM (mixes)")


def refresh_dynamic(db: Session, user: User, mix_id: uuid.UUID) -> TimeMachineMixSnapshot:
    """Regenerate a dynamic mix and replace its linked playlist's entries through the playlist service (a Vault
    revision is captured). Called by the daily job on the mix's cadence. NotFound for another person's mix."""
    raise NotImplementedError("timemachine.mixes.refresh_dynamic is built by BM (mixes)")
