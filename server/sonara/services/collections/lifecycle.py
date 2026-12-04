"""B5 (experience): lifecycle and safe removal (§51.49). Archiving and deleting stop monitoring and cancel the
collection's pending jobs (download jobs shared with other requesters keep going); recordings, playlists, history and
favorites are always kept. Media cleanup is a separate, previewed action: a ``cleanup_preview`` job lists recordings
referenced by other collections, playlists, storage policies, verified replicas or backups, and the unreferenced ones
that could go; ``cleanup`` (explicit confirmation) moves those to quarantine (restorable), never deletes, and never
touches read-only libraries. Owns job kinds ``cleanup_preview``, ``cleanup`` and ``report``.

:func:`on_archived` and :func:`on_deleting` are called by the core and are documented no-ops until B5 builds them.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, CollectionJob, User
from sonara.services.collections.base import not_built


def on_archived(db: Session, collection: Collection) -> None:
    """After a collection is archived (inside that transaction): cancel its pending jobs. No-op until built."""
    return


def on_deleting(db: Session, collection: Collection) -> None:
    """Before a collection is deleted (inside that transaction). Its ``collection_jobs`` go with it (cascade);
    download jobs stay. No-op until built."""
    return


def cleanup_preview(db: Session, user: User, collection: Collection) -> CollectionJob:
    """``POST /collections/{id}/cleanup-preview``: a ``cleanup_preview`` job."""
    not_built("Collection cleanup")


def cleanup(db: Session, user: User, collection: Collection, *, preview_job_id: uuid.UUID,
            track_ids: list[uuid.UUID]) -> dict[str, Any]:  # fmt: skip
    """``POST /collections/{id}/cleanup``: move the confirmed unreferenced recordings to quarantine."""
    not_built("Collection cleanup")
