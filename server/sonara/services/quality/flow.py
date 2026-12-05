"""QC: what Sonara Flow sees of Quality (§52.34-52.35). The hook events and their trigger descriptions are registered
by the foundation (``events.HOOK``, ``flow/nodes/triggers.py`` group "Quality"); QC adds entity fields, conditions
and the actions in ``flow/nodes/actions_quality.py`` (shared-asset actions declare ``permission="quality.manage"`` and
``scopes=("system",)``, QD18), delegating to the owning services. Quality jobs started by a step carry its origin
(``jobs.create`` takes it from ``flow_origin()``), so upgrades completing inside a workflow obey the recursion limits.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built


def entity(db: Session, track_id: uuid.UUID) -> dict[str, Any]:
    """The quality fields of a recording for Flow conditions: ``{"tier_key", "tier_kind", "compliance", "temporary",
    "integrity_status", "authenticity", "lossless", "verified_lossless", "codec", "bitrate_kbps", "sample_rate_hz",
    "bit_depth", "upgrade_available", "monitoring"}``."""
    not_built("Quality Flow fields")


__all__ = ["entity"]
