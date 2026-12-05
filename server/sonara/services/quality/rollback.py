"""QL: rollback and restoration (§52.23) as a ``rollback`` job (job key ``base.track_key(track_id)``): copy the
retired asset back from its backup, flip statuses (the replacement stays an asset unless the person asks to retire
it), restore the preferred pin, refresh variants (QS), history ``rollback_completed``/``rollback_failed`` and
``quality.rollback_completed``. A retired asset whose backup is unreachable is reported as such (never guessed).
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import QualityJob, User


def preview(db: Session, user: User, *, track_id: uuid.UUID | None = None, backup_id: uuid.UUID | None = None,
            audio_file_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """What a rollback would do: ``{"track_id", "restore_audio_file_id", "current_audio_file_id", "backup_id",
    "backup_state", "reachable", "before", "after"}`` (quality summaries, never paths)."""
    not_built("Quality rollback")


def start(db: Session, user: User | None, *, track_id: uuid.UUID | None = None, backup_id: uuid.UUID | None = None,
          audio_file_id: uuid.UUID | None = None, retire_current: bool = False,
          origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue a rollback (one of the ids: the track's last replacement, a backup or a retired asset). Raises
    ``QualityConflict`` (``track_busy``, ``backup_unreachable``)."""
    not_built("Quality rollback")


__all__ = ["preview", "start"]
