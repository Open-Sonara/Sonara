"""Events about recording relationships for Sonara Flow, modules and event webhooks (Phase 33).

* ``track.alternative_imported``: version detection found that a recording that just arrived (a download, the
  Inbox or a library scan, within the last two days) is an alternative version (cover, remix, nightcore…). It fires
  once, when the recording first gets a version type that isn't "original" (``track.imported`` fires earlier, before
  detection has run).
* ``track.relationship_established``: a relationship became confirmed: someone confirmed a suggestion
  (``how: confirmed``), linked recordings by hand or through a workflow (``linked``), or detection was sure enough to
  confirm it (``automatic``). Not for the link an original recording makes to the song it defines.
* ``track.relationship_review_requested``: something waits in the versions review queue: a new suggested
  relationship (``subject: relationship``) or a suggested version type (``subject: version_type``), or a workflow
  sent automatic results back for review.

Payloads are built only when something listens (:func:`sonara.services.hooks.wanted`), so detection costs nothing
extra otherwise.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.core.timeutil import utcnow

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import RecordingRelationship, Track

IMPORTED = "track.alternative_imported"
ESTABLISHED = "track.relationship_established"
REVIEW = "track.relationship_review_requested"
NEW_FOR = timedelta(days=2)  # how recently a recording must have arrived to count as "imported"


def _wanted(db: Session, event_type: str) -> bool:
    from sonara.services import hooks

    return hooks.wanted(db, event_type)


def _emit(db: Session, event_type: str, payload: dict[str, Any]) -> None:
    from sonara.services import hooks

    hooks.emit(db, event_type, payload)


@dataclass(frozen=True, slots=True)
class Snapshot:
    alternative: bool  # had a version type other than "original" (not rejected)
    suggested: frozenset[str]  # version types waiting for review


def _types(db: Session, track_id: uuid.UUID) -> list[tuple[str, str, str]]:
    from sonara.models import RecordingVersionAssignment, RecordingVersionType

    rows = db.execute(
        select(RecordingVersionAssignment.version_slug, RecordingVersionAssignment.status,
               RecordingVersionType.category)
        .join(RecordingVersionType, RecordingVersionType.slug == RecordingVersionAssignment.version_slug)
        .where(RecordingVersionAssignment.track_id == track_id)
    ).all()  # fmt: skip
    return [(slug, status, category) for slug, status, category in rows]


def snapshot(db: Session, track: Track) -> Snapshot | None:
    """What detection may change, taken before it runs (``None`` when nothing listens)."""
    if not (_wanted(db, IMPORTED) or _wanted(db, REVIEW)):
        return None
    rows = _types(db, track.id)
    return Snapshot(alternative=any(s != "rejected" and c != "original" for _, s, c in rows),
                    suggested=frozenset(slug for slug, s, _ in rows if s == "suggested"))  # fmt: skip


def _source(db: Session, track: Track) -> str:
    from sonara.models import AudioFile, InboxItem

    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is not None and audio.source_key:
        return "download"
    if db.scalar(select(InboxItem.id).where(InboxItem.track_id == track.id).limit(1)) is not None:
        return "inbox"
    return "scan"


def after_detection(db: Session, track: Track, before: Snapshot | None) -> None:
    """After version detection: ``track.alternative_imported`` for a recording that just arrived and just became a
    version, and ``track.relationship_review_requested`` for each version type now waiting for review."""
    if before is None:
        return
    rows = _types(db, track.id)
    active = sorted(slug for slug, s, c in rows if s != "rejected" and c != "original")
    new = track.added_at is not None and track.added_at >= utcnow() - NEW_FOR
    if active and not before.alternative and new and _wanted(db, IMPORTED):
        from sonara.services.versions import detect

        _emit(db, IMPORTED, {"track_id": str(track.id), "version_types": active,
                             "main_type": detect.main_type(active), "source": _source(db, track)})  # fmt: skip
    if _wanted(db, REVIEW):
        for slug, status, _ in rows:
            if status == "suggested" and slug not in before.suggested:
                review_requested(db, track.id, "version_type", version_type=slug)


def _original_of(db: Session, row: RecordingRelationship) -> uuid.UUID | None:
    from sonara.models import Composition

    if row.related_track_id is not None:
        return row.related_track_id
    composition = db.get(Composition, row.composition_id) if row.composition_id else None
    original = composition.original_track_id if composition is not None else None
    return original if original != row.track_id else None


def _relationship(db: Session, row: RecordingRelationship) -> dict[str, Any]:
    original = _original_of(db, row)
    return {"track_id": str(row.track_id), "relationship_id": str(row.id), "kind": row.kind,
            "composition_id": str(row.composition_id) if row.composition_id else None,
            "related_track_id": str(row.related_track_id) if row.related_track_id else None,
            "original_track_id": str(original) if original else None, "confidence": row.confidence,
            "origin": row.origin, "method": row.method}  # fmt: skip


def established(db: Session, row: RecordingRelationship, how: str) -> None:
    """``track.relationship_established`` for a relationship that is now confirmed (``how``: confirmed | linked |
    automatic)."""
    if row.status != "confirmed" or row.method == "defines" or not _wanted(db, ESTABLISHED):
        return
    _emit(db, ESTABLISHED, {**_relationship(db, row), "how": how})


def relationship_created(db: Session, row: RecordingRelationship) -> None:
    """A new relationship row (detection, MusicBrainz, a workflow): established when confirmed, waiting for review
    when suggested. Links a person makes are announced where they're made."""
    if row.origin == "user":
        return
    if row.status == "confirmed":
        established(db, row, "linked" if row.origin == "flow" else "automatic")
    elif row.status == "suggested" and _wanted(db, REVIEW):
        review_requested(db, row.track_id, "relationship", row=row)


def review_requested(db: Session, track_id: uuid.UUID, subject: str, *, row: RecordingRelationship | None = None,
                     version_type: str | None = None) -> None:  # fmt: skip
    """``track.relationship_review_requested``: a relationship (``row``) or a version type waits for review."""
    if not _wanted(db, REVIEW):
        return
    payload: dict[str, Any] = {"track_id": str(track_id), "subject": subject, "relationship_id": None, "kind": None,
                               "composition_id": None, "related_track_id": None, "original_track_id": None,
                               "confidence": None, "version_type": version_type}  # fmt: skip
    if row is not None:
        payload.update(_relationship(db, row))
        payload.pop("origin", None)
        payload.pop("method", None)
    _emit(db, REVIEW, payload)
