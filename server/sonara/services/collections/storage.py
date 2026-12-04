"""B4 (cloud): Sonara Storage for collections (§51.32-51.35). A collection's replication policy is a
``storage_routing_rules`` row with a ``collection`` condition field; a one-off replication is a replication job
(``storage/jobs/replication.create`` with ``origin.collection_id``), which needs ``storage.manage`` (others can only
ask). Replicas never count toward ownership; replication completeness counts recordings with a present, verified
remote copy. Playback preferences use ``prefer_location`` (a data change), never a lookup in the stream handler.
Owns job kind ``replicate``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, User
from sonara.services.collections.base import not_built


def replicate(db: Session, user: User, collection: Collection, *, location_id: uuid.UUID,
              options: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """``POST /collections/{id}/replicate``: a replication job of the collection's owned recordings to a location
    (``storage.manage``), estimated first; returns ``{job_id, kind: "storage_replication"}``."""
    not_built("Collection replication")


def replication(db: Session, collection: Collection) -> dict[str, Any]:
    """Replication completeness: ``{owned, replicated, percent, by_location}``."""
    not_built("Collection replication")
