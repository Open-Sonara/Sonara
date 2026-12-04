"""B3 (acquisition): missing recordings (§51.14). One ``missing_recordings`` row per expected recording identity,
shared by every collection and person, so acquisition is requested once; people's wishlist entries point at it
(``discovery_wishlist.missing_recording_id``). Statuses (16): missing, searching, candidate_found, review,
awaiting_approval, wishlisted, queued, acquiring, processing, verifying, completed, unavailable,
temporarily_unavailable, failed, ignored, excluded. A provider error means ``temporarily_unavailable`` with backoff,
never ``unavailable`` (that needs repeated successful searches finding nothing). Resolution is verified against the
requirement (identifier or verified match), never assumed from a finished download. ``missing_original_records``
stays the store of missing originals. Owns job kind ``reconcile`` (a large batch of imported tracks, off the import's
own transaction).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, MissingRecording, User
from sonara.services.collections.base import not_built

ACTIONS = ("search", "acquire", "approve", "reject", "ignore", "restore", "wishlist")


def ensure(db: Session, *, identity_key: str, title: str, artist_name: str | None = None,
           release_title: str | None = None, length_ms: int | None = None, isrc: str | None = None,
           musicbrainz_recording_id: uuid.UUID | None = None, external_recording_id: uuid.UUID | None = None,
           composition_id: uuid.UUID | None = None, artist_id: uuid.UUID | None = None,
           edition_id: uuid.UUID | None = None, edition_track_id: uuid.UUID | None = None,
           required_version: str | None = None, source: str = "catalog") -> MissingRecording:  # fmt: skip
    """The missing recording for this identity, created when there's none (also found by ``isrc`` /
    ``musicbrainz_recording_id`` when the identity key differs). Concurrency-safe (unique ``identity_key``)."""
    not_built("Missing recordings")


def page(db: Session, user: User, *, status: str | None = "open", collection_id: uuid.UUID | None = None,
         q: str | None = None, sort: str = "priority", limit: int = 50,
         cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /library/missing-recordings`` (and ``GET /collections/{id}/missing`` with ``collection_id``): missing
    recordings of collections the user can see. ``status``: ``open`` (default), ``all`` or one status; ``sort``
    ``priority``, ``discovered``, ``title``. Cursor pagination."""
    not_built("Missing recordings")


def counts(db: Session, user: User, *, collection_id: uuid.UUID | None = None) -> dict[str, int]:
    """``GET /library/missing-recordings/counts``: how many in each status."""
    not_built("Missing recordings")


def get(db: Session, user: User, missing_id: uuid.UUID) -> dict[str, Any]:
    """``GET /library/missing-recordings/{id}``: the record with its candidate sources, candidate library matches,
    collections that want it, the download job and the decision trail."""
    not_built("Missing recordings")


def act(db: Session, user: User, missing_id: uuid.UUID, action: str, **options: Any) -> dict[str, Any]:
    """``POST /library/missing-recordings/{id}/{action}`` (``ACTIONS``). ``acquire`` needs ``acquisition.request``
    (without it the person gets a wishlist entry), ``approve`` ``acquisition.approve``; ``search`` is budgeted.
    Returns ``{id, status, message, job_id}``."""
    not_built("Missing recording actions")


def bulk(db: Session, user: User, missing_ids: list[uuid.UUID], action: str) -> dict[str, Any]:
    """``POST /library/missing-recordings/actions``: ``{items: [{id, ok, status, message}]}`` (each on its own)."""
    not_built("Missing recording actions")


def set_priority(db: Session, user: User, missing_id: uuid.UUID, value: int | None) -> dict[str, Any]:
    """``PATCH /library/missing-recordings/{id}``: a manual priority override (-100..100, null clears)."""
    not_built("Acquisition priority")


def for_collection(db: Session, collection: Collection) -> int:
    """Create or link missing recordings for a collection's unsatisfied eligible requirements; returns how many."""
    not_built("Missing recordings")


def on_tracks_imported(db: Session, track_ids: list[uuid.UUID], *, job_id: uuid.UUID | None = None) -> int:
    """Hook from the acquisition engine and the Inbox (next to ``wishlist.on_track_imported``): mark these tracks due
    and resolve what they verifiably satisfy now. Indexed lookups only (trap T11)."""
    not_built("Resolving missing recordings")


def run_reconcile(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.reconcile``): tracks with ``collections_checked_at`` null are matched
    (``matching.match_tracks``), missing recordings they satisfy are resolved after verification, statistics are
    recomputed (``completeness.recompute``), dirty edition statistics refreshed. Batched; a no-op without
    collections."""
    not_built("Collection reconcile")
