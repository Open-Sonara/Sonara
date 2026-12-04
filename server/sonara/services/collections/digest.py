"""B2 (monitoring): notification digests (§51.39). Notifications use the existing system (category
``collections``); people choose a frequency (``instant``, ``daily``, ``weekly``; server default
``collections.digest_frequency``). The ``collections.digest`` pass writes one notification per person and period
with counts (``group_key`` ``collections-digest:<date>``); instant notifications of categories set to a digest are
held for it. Bulk discovery never notifies per requirement.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.services.collections.base import not_built


def run(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.digest``). Returns counts."""
    not_built("Collection digests")
