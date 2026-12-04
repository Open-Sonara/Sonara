"""B5 (experience): milestones (§51.37), derived only from verified history rows (``collection_history.verified``),
stored once per person and code (``collection_milestones``): first completed album, first completed discography,
tenth completed album, hundredth acquired missing recording, first completed soundtrack collection, largest completed
collection, longest monitored artist, first fully replicated collection. Wording says "completed collecting", never
listening (Rewind's "completed albums" are about listening).

:func:`evaluate` runs inside :func:`history.record` for verified rows of the actions in :data:`ACTIONS` (a few indexed
queries). "Largest completed collection" is a personal best: its row is updated when a bigger collection completes.
"Longest monitored artist" is read from the follow that has been monitored longest (``followed_artists``), so it
grows by itself and isn't stored.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Collection,
    CollectionHistory,
    CollectionMilestone,
    FollowedArtist,
    ReleaseGroup,
    User,
)

ACTIONS = ("completed", "recording_acquired", "replication_completed")
ALBUM_KINDS = ("release", "release_group")
TENTH = 10
HUNDREDTH = 100

# code -> (title, description); wording: collecting, never listening
CODES: dict[str, tuple[str, str]] = {
    "first_completed_album": ("First album completed", "The first album you completed collecting."),
    "first_completed_discography": ("First discography completed",
                                    "The first artist discography you completed collecting."),
    "tenth_completed_album": ("Ten albums completed", "You completed collecting ten albums."),
    "hundredth_acquired_recording": ("A hundred missing recordings found",
                                     "A hundred missing recordings were acquired and verified for your collections."),
    "first_completed_soundtrack": ("First soundtrack completed", "The first soundtrack you completed collecting."),
    "largest_completed_collection": ("Largest completed collection",
                                     "The biggest collection you completed collecting so far."),
    "longest_monitored_artist": ("Longest monitored artist", "The artist you have been monitoring the longest."),
    "first_fully_replicated_collection": ("First fully replicated collection",
                                          "The first collection whose recordings all have a verified cloud copy."),
}  # fmt: skip


def _reach(db: Session, row: CollectionHistory, code: str, collection: Collection | None,
           details: dict[str, Any] | None = None) -> bool:  # fmt: skip
    """Store a milestone once per person (concurrency: the unique index; a lost race just doesn't store twice)."""
    assert row.user_id is not None
    exists = db.scalar(select(CollectionMilestone.id).where(CollectionMilestone.user_id == row.user_id,
                                                            CollectionMilestone.code == code))  # fmt: skip
    if exists is not None:
        return False
    with db.begin_nested():
        db.add(CollectionMilestone(user_id=row.user_id, code=code, collection_id=collection.id if collection else None,
                                   history_id=row.id, details={"name": collection.name if collection else
                                                               row.details.get("name"), **(details or {})}))  # fmt: skip
        db.flush()
    _notify(db, row.user_id, code, collection)
    return True


def _notify(db: Session, user_id: uuid.UUID, code: str, collection: Collection | None) -> None:
    from sonara.services import notifications

    title, description = CODES[code]
    notifications.notify(db, user_id, "collections", f"Milestone: {title.lower()}", description,
                         data={"kind": "collection_milestone", "code": code,
                               **({"collection_id": str(collection.id)} if collection else {})},
                         group_key=f"collections-milestone:{code}", instant=True)  # fmt: skip


def _soundtrack(db: Session, collection: Collection) -> bool:
    if collection.kind == "release" and collection.album_id is not None:
        album = db.get(Album, collection.album_id)
        if album is not None and album.album_type == "soundtrack":
            return True
    group_id = collection.release_group_id
    if group_id is None and collection.album_id is not None:
        group_id = db.scalar(select(Album.release_group_id).where(Album.id == collection.album_id))
    if group_id is not None:
        group = db.get(ReleaseGroup, group_id)
        if group is not None and "soundtrack" in (group.secondary_types or []):
            return True
    types = (collection.definition or {}).get("release_types")
    return collection.kind == "artist" and isinstance(types, list) and types == ["soundtrack"]


def _completed(db: Session, row: CollectionHistory, collection: Collection | None) -> list[str]:
    reached: list[str] = []
    kind = collection.kind if collection is not None else row.details.get("kind")
    size = collection.eligible_count if collection is not None else int(row.details.get("eligible") or 0)
    if (
        kind and row.details.get("kind") != kind
    ):  # remembered so the row still counts after the collection goes
        row.details = {**row.details, "kind": kind, "eligible": size}
        db.flush()
    if kind in ALBUM_KINDS:
        if _reach(db, row, "first_completed_album", collection):
            reached.append("first_completed_album")
        albums = db.scalar(select(func.count(func.distinct(func.coalesce(CollectionHistory.collection_id,
                                                                         CollectionHistory.id)))).where(
            CollectionHistory.user_id == row.user_id, CollectionHistory.action == "completed",
            CollectionHistory.verified.is_(True), CollectionHistory.details["kind"].astext.in_(ALBUM_KINDS))) or 0  # fmt: skip
        if albums >= TENTH and _reach(db, row, "tenth_completed_album", collection, {"albums": int(albums)}):
            reached.append("tenth_completed_album")
    if kind == "artist" and _reach(db, row, "first_completed_discography", collection):
        reached.append("first_completed_discography")
    if collection is not None and _soundtrack(db, collection) and _reach(db, row, "first_completed_soundtrack",
                                                                          collection):  # fmt: skip
        reached.append("first_completed_soundtrack")
    if size > 0:
        best = db.scalar(select(CollectionMilestone).where(CollectionMilestone.user_id == row.user_id,
                                                           CollectionMilestone.code == "largest_completed_collection"))  # fmt: skip
        if best is None:
            if _reach(db, row, "largest_completed_collection", collection, {"size": size}):
                reached.append("largest_completed_collection")
        elif size > int((best.details or {}).get("size") or 0):
            best.collection_id = collection.id if collection else None
            best.history_id = row.id
            best.details = {"name": collection.name if collection else row.details.get("name"), "size": size}
            best.achieved_at = utcnow()
            db.flush()
            reached.append("largest_completed_collection")
    return reached


def evaluate(db: Session, row: CollectionHistory) -> list[str]:
    """Record the milestones a verified history row reaches; returns their codes."""
    if not row.verified or row.user_id is None or row.action not in ACTIONS:
        return []
    collection = db.get(Collection, row.collection_id) if row.collection_id else None
    if row.action == "completed":
        return _completed(db, row, collection)
    if row.action == "recording_acquired":
        acquired = db.scalar(select(func.coalesce(func.sum(CollectionHistory.count), 0)).where(
            CollectionHistory.user_id == row.user_id, CollectionHistory.action == "recording_acquired",
            CollectionHistory.verified.is_(True))) or 0  # fmt: skip
        if acquired >= HUNDREDTH and _reach(db, row, "hundredth_acquired_recording", collection,
                                            {"recordings": int(acquired)}):  # fmt: skip
            return ["hundredth_acquired_recording"]
        return []
    # replication_completed: every eligible requirement has a verified replica
    full = collection is not None and 0 < collection.eligible_count <= collection.replicated_count
    if full and _reach(db, row, "first_fully_replicated_collection", collection):
        return ["first_fully_replicated_collection"]
    return []


def _longest_monitored(db: Session, user: User) -> dict[str, Any] | None:
    row = db.execute(select(FollowedArtist.id, FollowedArtist.name, FollowedArtist.artist_id,
                            FollowedArtist.monitoring_started_at).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring != "disabled",
        FollowedArtist.monitoring_started_at.isnot(None)).order_by(FollowedArtist.monitoring_started_at)
        .limit(1)).first()  # fmt: skip
    started = row[3] if row is not None else None
    if row is None or started is None:
        return None
    name, artist_id = row[1], row[2]
    days = max(0, (utcnow() - started).days)
    title, description = CODES["longest_monitored_artist"]
    return {"code": "longest_monitored_artist", "title": title, "description": description,
            "achieved_at": started.isoformat(), "collection_id": None, "name": name,
            "details": {"artist_id": str(artist_id) if artist_id else None, "artist": name, "days": days},
            "ongoing": True}  # fmt: skip


def list_for(db: Session, user: User) -> list[dict[str, Any]]:
    """``GET /collections/milestones``: the user's milestones, newest first."""
    rows = db.scalars(select(CollectionMilestone).where(CollectionMilestone.user_id == user.id)
                      .order_by(CollectionMilestone.achieved_at.desc()))  # fmt: skip
    out: list[dict[str, Any]] = []
    for m in rows:
        title, description = CODES.get(m.code, (m.code.replace("_", " ").capitalize(), ""))
        out.append({"code": m.code, "title": title, "description": description, "achieved_at": m.achieved_at.isoformat(),
                    "collection_id": str(m.collection_id) if m.collection_id else None,
                    "name": (m.details or {}).get("name"), "details": dict(m.details or {}), "ongoing": False})  # fmt: skip
    longest = _longest_monitored(db, user)
    if longest is not None:
        out.append(longest)
        out.sort(key=lambda item: item["achieved_at"], reverse=True)
    return out
