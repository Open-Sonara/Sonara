"""QS: the streaming variant lifecycle around a promotion (§52.27). QL calls :func:`on_promotion` in its
``refreshing`` step: request the variant profiles for the new asset (``audio_variants.origin`` "upgrade"), optionally
keep serving the previous asset's variants until the new ones are ready, retire the old ones after a grace period and
delete their objects through the existing paths; replication never copies outdated variants; reuse
``storage.variant_generated``; history ``variant_regenerated``.

Job kind registered here: ``variant_refresh`` (``params``: ``{"old_audio_file_id", "new_audio_file_id"}``).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built


def on_promotion(db: Session, old_file_id: uuid.UUID | None, new_file_id: uuid.UUID, *,
                 origin: dict[str, Any] | None = None) -> None:  # fmt: skip
    """Called by QL after a new asset became preferred (``old_file_id`` None: there was none). Must not raise for a
    storage outage (variants are regenerated later); raises ``NotSupported`` until built, which QL treats as "no
    variant work" and goes on."""
    not_built("Quality variant refresh")


__all__ = ["on_promotion"]
