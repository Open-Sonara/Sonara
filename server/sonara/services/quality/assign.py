"""QP: profile assignments (``quality_profile_assignments``): a profile assigned to the server (``target_id`` null),
a library root, a genre, an artist, an album, a track or a collection, with a ``priority`` (genres: higher first, then
genre name, QD22). One assignment per target. Shared assignments need ``quality.manage``. ``target_id`` has no foreign
key (it points into several tables): merges re-key it (:mod:`.merges`) and :func:`prune_dangling` (implemented, run
by ``quality.reconcile``) removes the ones whose target was deleted.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import Select, select, text, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.models.quality import ASSIGNMENT_TARGETS
from sonara.services.quality import history, status

if TYPE_CHECKING:
    from sonara.models import QualityProfileAssignment, User

# target kind → its table (``server`` has no target)
TARGET_TABLES = {"library_root": "library_roots", "genre": "genres", "artist": "artists", "album": "albums",
                 "track": "tracks", "collection": "collections"}  # fmt: skip
_PRUNE = (
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'library_root'"
    " AND NOT EXISTS (SELECT 1 FROM library_roots t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'genre'"
    " AND NOT EXISTS (SELECT 1 FROM genres t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'artist'"
    " AND NOT EXISTS (SELECT 1 FROM artists t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'album'"
    " AND NOT EXISTS (SELECT 1 FROM albums t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'track'"
    " AND NOT EXISTS (SELECT 1 FROM tracks t WHERE t.id = a.target_id)",
    "DELETE FROM quality_profile_assignments a WHERE a.target_kind = 'collection'"
    " AND NOT EXISTS (SELECT 1 FROM collections t WHERE t.id = a.target_id)",
)


def governed(db: Session, target_kind: str, target_id: uuid.UUID | None) -> Select[Any] | None:
    """The ids of the recordings an assignment at this target can govern (a superset: an album's or genre's recordings
    may still resolve to a closer level). None for collections (they never change the shared status rows)."""
    from sonara.models import AudioFile, Track, TrackArtist, TrackGenre
    from sonara.services.metadata.genres import GenreIndex

    if target_kind == "server":
        return select(Track.id)
    if target_kind == "track":
        return select(Track.id).where(Track.id == target_id)
    if target_kind == "album":
        return select(Track.id).where(Track.album_id == target_id)
    if target_kind == "artist":
        return select(TrackArtist.track_id).where(
            TrackArtist.artist_id == target_id, TrackArtist.role == "primary"
        )
    if target_kind == "genre" and target_id is not None:
        family = GenreIndex.load(db).descendants(target_id)
        return select(TrackGenre.track_id).where(TrackGenre.genre_id.in_(list(family))).distinct()
    if target_kind == "library_root":
        return select(AudioFile.track_id).where(AudioFile.library_root_id == target_id,
                                                AudioFile.track_id.isnot(None)).distinct()  # fmt: skip
    return None


def mark_governed(db: Session, target_kind: str, target_id: uuid.UUID | None) -> int:
    """Mark the status rows an assignment at this target governs dirty; returns how many."""
    from sonara.models import RecordingQualityStatus

    if target_kind == "server":
        return status.mark_all_dirty(db)
    ids = governed(db, target_kind, target_id)
    if ids is None:
        return 0
    result = db.execute(update(RecordingQualityStatus).where(RecordingQualityStatus.track_id.in_(ids),
                                                             RecordingQualityStatus.dirty.is_(False))
                        .values(dirty=True).execution_options(synchronize_session=False))  # fmt: skip
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def _target_name(db: Session, target_kind: str, target_id: uuid.UUID | None) -> str | None:
    if target_kind == "server" or target_id is None:
        return None
    from sonara.models import Album, Artist, Collection, Genre, LibraryRoot, Track

    model: Any = {"library_root": LibraryRoot, "genre": Genre, "artist": Artist, "album": Album, "track": Track,
                  "collection": Collection}[target_kind]  # fmt: skip
    column = {"library_root": "name", "genre": "name", "artist": "name", "album": "title", "track": "title",
              "collection": "name"}[target_kind]  # fmt: skip
    return db.scalar(select(getattr(model, column)).where(model.id == target_id))


def target_names(db: Session, rows: list[QualityProfileAssignment]) -> dict[uuid.UUID, str | None]:
    """The display name of each assignment's target (None for the server and for targets that are gone)."""
    return {row.id: _target_name(db, row.target_kind, row.target_id) for row in rows}


def _check_target(db: Session, target_kind: str, target_id: uuid.UUID | None) -> None:
    if target_kind not in ASSIGNMENT_TARGETS:
        raise ValidationFailed({"target_kind": [f"one of {', '.join(ASSIGNMENT_TARGETS)}"]})
    if target_kind == "server":
        if target_id is not None:
            raise ValidationFailed({"target_id": ["the server default has no target"]})
        return
    if target_id is None:
        raise ValidationFailed({"target_id": ["choose what the profile applies to"]})
    found = db.execute(text(f"SELECT 1 FROM {TARGET_TABLES[target_kind]} WHERE id = :id"), {"id": target_id})  # noqa: S608
    if found.first() is None:
        raise NotFound("The item to assign the profile to wasn't found.")


def _need_manager(user: User) -> None:
    if not user.has_permission("quality.manage"):
        raise Forbidden(
            "Only quality managers can assign shared profiles.", details={"missing": ["quality.manage"]}
        )


def _existing(db: Session, target_kind: str, target_id: uuid.UUID | None) -> QualityProfileAssignment | None:
    from sonara.models import QualityProfileAssignment

    query = select(QualityProfileAssignment).where(QualityProfileAssignment.target_kind == target_kind)
    query = query.where(QualityProfileAssignment.target_id.is_(None) if target_id is None
                        else QualityProfileAssignment.target_id == target_id)  # fmt: skip
    return db.scalar(query)


def assign(db: Session, user: User, profile_id: uuid.UUID | None, target_kind: str, target_id: uuid.UUID | None, *,
           priority: int = 0) -> QualityProfileAssignment | None:  # fmt: skip
    """Assign (or re-assign) a profile to a target (``profile_id`` None removes the target's assignment; returns
    None then); the governed recordings are marked dirty; history ``profile_assigned``. Shared levels need
    ``quality.manage``; a profile that needs review can't be assigned (409)."""
    from sonara.models import QualityProfile, QualityProfileAssignment

    _need_manager(user)
    _check_target(db, target_kind, target_id)
    if not -100 <= priority <= 100:
        raise ValidationFailed({"priority": ["-100 to 100"]})
    current = _existing(db, target_kind, target_id)
    target = {"target_kind": target_kind, "target_id": str(target_id) if target_id else None,
              "target_name": _target_name(db, target_kind, target_id)}  # fmt: skip
    before = {"profile_id": str(current.profile_id), "priority": current.priority} if current else None
    if profile_id is None:
        if current is None:
            return None
        mark_governed(db, target_kind, target_id)
        db.delete(current)
        db.flush()
        history.record(db, "profile_assigned", actor=user, before=before, after=None, details=target)
        status.schedule(db, user)
        _recount_collection(db, target_kind, target_id)
        return None
    profile = db.get(QualityProfile, profile_id)
    if profile is None or (profile.scope != "system" and profile.owner_id != user.id):
        raise NotFound("Quality profile not found.")
    if profile.scope != "system":
        raise Conflict("Only profiles everyone shares can be assigned. Copy it as a shared profile first.",
                       details={"reason": "personal_profile"})  # fmt: skip
    if profile.needs_review:
        raise Conflict("Review this profile before assigning it.", details={"reason": "needs_review"})
    if current is not None and current.profile_id == profile_id and current.priority == priority:
        return current
    if current is None:
        current = QualityProfileAssignment(profile_id=profile_id, target_kind=target_kind, target_id=target_id,
                                           priority=priority, assigned_by_id=user.id)  # fmt: skip
        db.add(current)
    else:
        current.profile_id, current.priority, current.assigned_by_id = profile_id, priority, user.id
    db.flush()
    mark_governed(db, target_kind, target_id)
    history.record(db, "profile_assigned", actor=user, before=before,
                   after={"profile_id": str(profile_id), "priority": priority, "profile_name": profile.name},
                   details=target)  # fmt: skip
    if target_kind != "collection":
        status.schedule(db, user)
    _recount_collection(db, target_kind, target_id)
    return current


def _recount_collection(db: Session, target_kind: str, target_id: uuid.UUID | None) -> None:
    """A collection's quality profile decides the quality wanted: its owned recordings are judged again at once (as
    when its collection profile is switched)."""
    if target_kind != "collection" or target_id is None:
        return
    from sonara.models import Collection
    from sonara.services.collections import completeness, requirements

    collection = db.get(Collection, target_id)
    if collection is not None:
        requirements.satisfy(db, collection)
        completeness.recompute(db, collection)


def unassign(db: Session, user: User, assignment_id: uuid.UUID) -> None:
    """Remove an assignment (governed recordings dirty)."""
    from sonara.models import QualityProfileAssignment

    _need_manager(user)
    row = db.get(QualityProfileAssignment, assignment_id)
    if row is None:
        raise NotFound("Assignment not found.")
    assign(db, user, None, row.target_kind, row.target_id)


def list_assignments(db: Session, *, target_kind: str | None = None, target_id: uuid.UUID | None = None,
                     profile_id: uuid.UUID | None = None) -> list[QualityProfileAssignment]:  # fmt: skip
    """Assignments, filtered (the server default first, then by level and priority)."""
    from sonara.models import QualityProfileAssignment

    query = select(QualityProfileAssignment)
    if target_kind is not None:
        query = query.where(QualityProfileAssignment.target_kind == target_kind)
    if target_id is not None:
        query = query.where(QualityProfileAssignment.target_id == target_id)
    if profile_id is not None:
        query = query.where(QualityProfileAssignment.profile_id == profile_id)
    rows = list(db.scalars(query))
    order = {kind: i for i, kind in enumerate(("server", "library_root", "genre", "artist", "album", "track",
                                                "collection"))}  # fmt: skip
    rows.sort(key=lambda r: (order.get(r.target_kind, 99), -r.priority, r.created_at, str(r.id)))
    return rows


def prune_dangling(db: Session) -> int:
    """Delete assignments whose target row no longer exists; returns how many went (implemented)."""
    removed = 0
    for statement in _PRUNE:
        result = db.execute(text(statement))
        removed += int(result.rowcount or 0)  # type: ignore[attr-defined]
    return removed


__all__ = ["TARGET_TABLES", "assign", "governed", "list_assignments", "mark_governed", "prune_dangling", "target_names",
           "unassign"]  # fmt: skip
