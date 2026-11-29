"""What a one-time import does once matching is done: nothing more, look for the missing tracks, or download them.

The choice is made when the import is created (``after_match``) and runs once, when matching first finishes:

* ``match``: only match against the library (the default).
* ``find``: search sources for the tracks that aren't matched (the entry's own source on services that offer the
  file, otherwise YouTube); candidates wait for review on the import page.
* ``download``: as ``find``, then request a download of every confident match. Imports of a YouTube playlist or
  channel download each missing entry's own video instead. Downloads go through the acquisition engine, so the
  administrator's authorized sources, approvals and limits still apply; refused ones are counted on the import.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, ValidationFailed
from sonara.models import DownloadJob, ImportBatch, ImportEntry, User

logger = logging.getLogger(__name__)

AfterMatch = Literal["match", "find", "download"]
MODES: tuple[AfterMatch, ...] = ("match", "find", "download")


def plan(db: Session, batch: ImportBatch, user: User, mode: AfterMatch) -> None:
    """Remember what to do after matching (checked now, so the choice can't fail silently later)."""
    if mode == "match":
        return
    from sonara.services import demo

    demo.refuse(user, "acquisition")
    if mode == "download" and not user.has_permission("acquisition.request"):
        raise Forbidden("You need permission to request downloads.")
    batch.options = {**(batch.options or {}), "after_match": mode}
    db.flush()


@dataclass(slots=True)
class AcquireResult:
    queued: int = 0
    already_present: int = 0
    not_authorized: int = 0
    jobs: list[DownloadJob] = field(default_factory=list)


def acquire_entries(
    db: Session,
    batch: ImportBatch,
    user: User,
    *,
    entry_ids: list[object] | None = None,
    all_unmatched: bool = False,
) -> AcquireResult:
    """Request downloads for entries with a found source or their own YouTube video."""
    from sonara.services import acquisition

    stmt = select(ImportEntry).where(
        ImportEntry.batch_id == batch.id,
        (ImportEntry.found_url.isnot(None)) | (ImportEntry.source_url.ilike("%youtu%")),
    )
    if all_unmatched:
        stmt = stmt.where(ImportEntry.status.in_(("unmatched", "review")))
    elif entry_ids:
        stmt = stmt.where(ImportEntry.id.in_(entry_ids))
    else:
        raise ValidationFailed({"entry_ids": ["choose entries or set all_unmatched"]})
    options = batch.options or {}
    via = options.get("id") if options.get("kind") == "playlist" else None
    out = AcquireResult()
    for entry in db.scalars(stmt.order_by(ImportEntry.position)):
        try:
            result = acquisition.request(db, user, entry.found_url or entry.source_url or "", import_entry_id=entry.id,
                                         via_playlist_id=via, title_hint=entry.title,
                                         artist_hint=entry.artists[0] if entry.artists else None)  # fmt: skip
        except (Forbidden, ValidationFailed):
            out.not_authorized += 1
            continue
        if result.job.state == "skipped":
            out.already_present += 1
        elif result.created:
            out.queued += 1
        out.jobs.append(result.job)
    return out


def run(db: Session, batch: ImportBatch) -> bool:
    """Start the planned step once matching has finished. True when a source search was started (it notifies)."""
    options = batch.options or {}
    mode = options.get("after_match")
    if mode not in ("find", "download") or options.get("after_match_started"):
        return False
    batch.options = {**options, "after_match_started": True}
    db.flush()
    if batch.unmatched + batch.review == 0:
        return False
    owner = db.get(User, batch.owner_id)
    if owner is None or not owner.is_active:
        return False
    try:
        if mode == "download" and batch.source_type == "youtube":
            # The entries are the playlist's own videos: download the missing ones directly.
            result = acquire_entries(db, batch, owner, all_unmatched=True)
            batch.options = {**(batch.options or {}), "after_match_result": {
                "queued": result.queued, "already_present": result.already_present,
                "not_authorized": result.not_authorized}}  # fmt: skip
            db.flush()
            return False
        from sonara.services.imports import find

        find.request_find(
            db, batch, owner, entry_ids=[], all_unmatched=True, download=mode == "download", auto=True
        )
        return True
    except (Conflict, Forbidden, ValidationFailed) as exc:
        # The owner lost the permission since, or there is nothing left to search for: matching still succeeded.
        logger.info("after-match step skipped", extra={"import": str(batch.id), "reason": str(exc)})
        return False
