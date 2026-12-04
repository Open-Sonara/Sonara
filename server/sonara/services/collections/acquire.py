"""B3 (acquisition): the collection acquisition pipeline (§51.17, §51.18). Reuses the wishlist and the acquisition
engine, never a downloader of its own: mode ``wishlist`` is ``wishlist.add(origin="collection")``, ``ask`` is
``acquisition.request(force_approval=True)``, ``auto`` is ``wishlist.acquire(automatic=True, strict_sources=True)``.
Automatic acquisition is layered opt-in: the server switch (``collections.auto_acquire_enabled``), the person holds
``acquisition.request``, and the collection, profile or follow says ``auto``. Every request respects authorized
sources, approvals, quotas and the limiter (``limits``); download jobs carry ``origin`` ``{"kind": "collection",
"collection_id", "missing_recording_id"}`` (plus the Flow origin when a workflow asked). The result is verified
against the requirement before it counts. Owns job kind ``complete``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, CollectionJob, MissingRecording, User
from sonara.services.collections.base import not_built


def check_collection_mode(db: Session, user: User, collection: Collection, mode: str) -> None:
    """Called by the core before a collection's ``acquisition_mode`` changes to ``mode`` (not ``disabled``): ``ask``
    and ``auto`` need ``acquisition.request``; ``auto`` also the server switch."""
    not_built("Collection acquisition")


def complete(db: Session, user: User, collection: Collection, *, preview_job_id: uuid.UUID | None = None,
             requirement_ids: list[uuid.UUID] | None = None) -> CollectionJob:  # fmt: skip
    """``POST /collections/{id}/complete``: request the collection's missing recordings (or ``requirement_ids``)
    through its acquisition mode. Above the confirmation thresholds a confirmed preview job is required
    (``preview_job_id``)."""
    not_built("Completing collections")


def request(db: Session, user: User, missing: MissingRecording, *, automatic: bool = False,
            collection: Collection | None = None) -> dict[str, Any]:  # fmt: skip
    """Request one missing recording (wishlist entry, approval or download per permissions and mode)."""
    not_built("Collection acquisition")


def run_due(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.acquire``): eligible missing recordings in priority order (with aging)
    within the limits; deferred ones get ``next_retry_at`` and ``deferred_reason``. Off unless
    ``collections.auto_acquire_enabled``."""
    not_built("Automatic collection acquisition")
