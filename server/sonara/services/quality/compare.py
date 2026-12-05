"""QX: the comparison interface's data (§52.32): the fifteen dimensions (:data:`DIMENSIONS`) for two or more assets of a
track, or the assets of two tracks (masterings). Measurements never decide which version sounds better.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import User

DIMENSIONS = ("identity", "mastering", "codec", "bitrate", "sample_rate", "bit_depth", "channel_layout", "duration",
              "size", "provenance", "integrity", "loudness", "spectrogram", "tier", "storage")  # fmt: skip


def compare(db: Session, user: User, audio_file_ids: list[uuid.UUID]) -> dict[str, Any]:
    """``{"assets": [{"audio_file_id", "track_id", <dimension>: {...}}], "level_match_lufs": float|None}`` for 2-6
    non-retired assets the user may play (retired ones only with ``quality.manage``)."""
    not_built("Quality comparison")


__all__ = ["DIMENSIONS", "compare"]
