"""B4 (automation): the seam between Sonara Flow and Collections (§51.40-51.43).

* **Entities.** :func:`entity_values` is the ``collection`` entity Flow resolves from ``collection_id`` (payloads of the
  ``collection.*`` events, ``storage.replication_completed`` of a collection's replication, node outputs);
  :func:`requirement_values` and :func:`missing_values` are the ``requirement`` and ``missing_recording`` entities.
  Values come from stored statistics and rows (no catalog request, no recount). Stored aggregates bypass content
  restrictions, so a restricted person's workflows see them as unknown (``None``) instead (trap T9).
* **Nodes.** ``services/flow/nodes/actions_collections.py`` calls the Collections services as the workflow's owner (or
  the person a system workflow names), with the step's origin: collection jobs keep it (``jobs.create``), download
  jobs too (:func:`stamp_origin`, called by ``acquisition.request`` and ``retry``), so the events they cause later
  (``download.completed``, ``track.imported``, ``collection.requirement_satisfied`` …) stay inside Flow's chain and
  depth limits: a workflow can't start a loop of acquisitions.
* **Album completeness.** Flow's ``album.complete`` / ``track.album_complete`` and "Find missing album tracks" read
  Collections' counts (``release_edition_stats``, ``completeness.album_missing``) when Collections knows the album;
  otherwise they fall back to the album's track numbers against its tagged track count, and say so (``source``).
* **Reports.** :func:`summary` is the weekly report of the "Generate collection report" action: what happened to
  someone's collections (history), what's missing and what was acquired.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Collection,
    CollectionHistory,
    CollectionProfile,
    CollectionRequirement,
    DownloadJob,
    MissingRecording,
    RecordingMatch,
    ReleaseEdition,
    ReleaseEditionStats,
    Track,
    User,
)

# the keys of a Sonara Flow origin inside ``download_jobs.origin`` / ``collection_jobs.origin``
FLOW_KEYS = ("execution_id", "workflow_id", "correlation_id", "depth", "ancestry", "test")
OWNED = ("owned", "owned_quality_fail")
KIND_LABELS = {"artist": "Artist discography", "release": "Album", "release_group": "Monitored release",
               "recording_set": "Recording set", "version_set": "Versions", "video_set": "Music videos",
               "dynamic": "Rule-based", "custom": "Custom"}  # fmt: skip
REPORT_ACTIONS = ("release_discovered", "requirement_discovered", "completed", "incomplete", "recording_acquired",
                  "acquisition_requested", "acquisition_failed", "replication_completed")  # fmt: skip


# --- the Flow origin of download jobs -----------------------------------------------------------------------------


def stamp_origin(job: DownloadJob) -> None:
    """Keep the running Flow step's origin on a download job it requests or re-queues (``download_jobs.origin``), so
    the events the download causes when it finishes run inside it; a job requested outside a workflow loses an older
    workflow's origin. Other keys (``kind``, ``collection_id`` …) stay."""
    from sonara.services.collections.jobs import flow_origin

    current = flow_origin()
    kept = {k: v for k, v in (job.origin or {}).items() if k not in FLOW_KEYS}
    merged = {**kept, **(current or {})}
    if merged != (job.origin or {}):
        job.origin = merged or None


# --- the collection entity ----------------------------------------------------------------------------------------


def _restricted(viewer: User | None) -> bool:
    if viewer is None:
        return False
    from sonara.services import restrictions

    return bool(restrictions.of(viewer).active)


def entity_values(db: Session, collection: Collection, *, viewer: User | None = None) -> dict[str, Any]:
    """The ``collection`` entity's field values for Flow (``completion``, ``complete``, ``monitored``, ``missing``,
    ``profile``, ``kind``, ``state`` …). Counts are the stored statistics; for a viewer with content restrictions they
    are ``None`` (stored aggregates don't apply restrictions)."""
    from sonara.services.collections import service
    from sonara.services.flow.entities import LazyDict

    hide = _restricted(viewer)
    eligible = collection.eligible_count

    def count(value: int) -> int | None:
        return None if hide else int(value)

    owned = collection.owned_count
    base: dict[str, Any] = {
        "id": str(collection.id), "name": collection.name, "kind": collection.kind,
        "kind_label": KIND_LABELS.get(collection.kind, collection.kind), "scope": collection.scope,
        "state": collection.state, "owner_id": str(collection.owner_id) if collection.owner_id else None,
        "monitoring": collection.monitoring, "acquisition_mode": collection.acquisition_mode,
        "monitored": collection.monitoring != "disabled" and collection.state == "active",
        "origin": collection.origin, "needs_review": collection.needs_review,
        "profile_id": str(collection.profile_id) if collection.profile_id else None,
        "artist_id": str(collection.artist_id) if collection.artist_id else None,
        "album_id": str(collection.album_id) if collection.album_id else None,
        "release_group_id": str(collection.release_group_id) if collection.release_group_id else None,
        "edition_id": str(collection.edition_id) if collection.edition_id else None,
        "eligible": count(eligible), "satisfied": count(collection.satisfied_count), "owned": count(owned),
        "playable": count(collection.playable_count), "quality_ok": count(collection.quality_ok_count),
        "replicated": count(collection.replicated_count), "unverified": count(collection.unverified_count),
        "missing": count(collection.missing_count), "excluded": count(collection.excluded_count),
        "completion": None if hide else service.completion(collection),
        "complete": None if hide or eligible <= 0 else collection.satisfied_count >= eligible,
        "replication": None if hide or owned <= 0 else round(collection.replicated_count * 100.0 / owned, 2),
        "provisional": collection.provisional,
        "stats_at": collection.stats_at.isoformat() if collection.stats_at else None,
    }  # fmt: skip

    def profile() -> str | None:
        if collection.profile_id is None:
            return None
        found = db.get(CollectionProfile, collection.profile_id)
        return found.name if found is not None else None

    def room() -> int | None:
        if hide:
            return None
        return acquisition_room(db, collection.owner_id, collection.id)

    lazy: dict[str, Callable[[], Any]] = {
        "profile": profile,
        "preferred_edition_available": lambda: edition_available(db, collection.edition_id),
        "acquisition_room": room,
        "acquisition_allowed": lambda: None if (left := room()) is None else left > 0,
    }
    return LazyDict(base, lazy)


def edition_available(db: Session, edition_id: uuid.UUID | None) -> bool | None:
    """Whether a (preferred) edition is out: known, not withdrawn or cancelled, released today or earlier (or in the
    library). None without an edition."""
    if edition_id is None:
        return None
    edition = db.get(ReleaseEdition, edition_id)
    if edition is None:
        return None
    if edition.album_id is not None:
        return True
    if edition.status in ("withdrawn", "cancelled"):
        return False
    if not edition.release_date:
        return None
    return edition.release_date[:10] <= utcnow().date().isoformat()


def acquisition_room(db: Session, user_id: uuid.UUID | None, collection_id: uuid.UUID | None) -> int | None:
    """How many automatic acquisitions the Collections limits allow now (server, person, collection, storage, free
    space; ``limits.acquisition_room``), or None when that part isn't on this server."""
    from sonara.services.collections import limits
    from sonara.services.collections.base import NotSupported

    try:
        found = limits.acquisition_room(db, user_id=user_id, collection_id=collection_id)
    except NotSupported:
        return None
    return int(found.allowed)


def visible_collection(db: Session, viewer: User | None, collection_id: uuid.UUID) -> Collection | None:
    """A collection the viewer may see (system workflows see every one)."""
    from sonara.services.collections import access

    collection = db.get(Collection, collection_id)
    if collection is None:
        return None
    if viewer is not None and access.access(db, viewer, collection) is None:
        return None
    return collection


def collections_of_track(db: Session, track_id: uuid.UUID, viewer: User | None) -> list[str]:
    """Ids of the collections (that the viewer may see) the track satisfies a requirement of."""
    from sonara.services.collections import access

    query = select(CollectionRequirement.collection_id).where(
        CollectionRequirement.satisfied_track_id == track_id, CollectionRequirement.state == "eligible",
        CollectionRequirement.satisfaction.in_(OWNED)).distinct()  # fmt: skip
    if viewer is not None:
        query = query.join(Collection, Collection.id == CollectionRequirement.collection_id).where(
            access.visible(viewer)
        )
    return [str(c) for c in db.scalars(query.limit(500))]


# --- requirements and missing recordings --------------------------------------------------------------------------


def requirement_values(db: Session, requirement: CollectionRequirement) -> dict[str, Any]:
    """The ``requirement`` entity: one thing a collection needs, its state and what satisfies it."""
    from sonara.services.flow.entities import LazyDict

    owned = requirement.satisfaction in OWNED
    constraint = requirement.version_constraint or {}
    base = {
        "id": str(requirement.id), "collection_id": str(requirement.collection_id), "kind": requirement.kind,
        "state": requirement.state, "satisfaction": requirement.satisfaction,
        "missing": requirement.state == "eligible" and requirement.satisfaction == "missing",
        "owned": owned,
        # Phase 36: preferred quality under the collection's profile (null: not owned, unknown or no profile)
        "quality_ok": (requirement.quality_state == "preferred")
        if owned and requirement.quality_state not in (None, "not_assessable", "not_applicable") else None,
        "quality_state": requirement.quality_state if owned else None,
        "title": requirement.title, "artist": requirement.artist_name, "release": requirement.release_title,
        "disc_number": requirement.disc_number, "position": requirement.position,
        "duration": round(requirement.length_ms / 1000) if requirement.length_ms else None,
        "track_id": str(requirement.satisfied_track_id) if requirement.satisfied_track_id else None,
        "missing_recording_id": str(requirement.missing_recording_id) if requirement.missing_recording_id else None,
        "allowed_versions": [str(v) for v in constraint.get("allowed") or []],
        "substitution": bool(constraint.get("substitution")), "playable": requirement.playable,
        "replicated": requirement.replicated, "source": requirement.source,
    }  # fmt: skip
    match = _once(lambda: db.get(RecordingMatch, requirement.match_id) if requirement.match_id else None)

    def confidence() -> int | None:
        found = match()
        return round(found.confidence * 100) if found is not None and found.confidence is not None else None

    return LazyDict(base, {"match_confidence": confidence,
                           "match_state": lambda: (found.state if (found := match()) is not None else None)})  # fmt: skip


def visible_requirement(
    db: Session, viewer: User | None, requirement_id: uuid.UUID
) -> CollectionRequirement | None:
    requirement = db.get(CollectionRequirement, requirement_id)
    if requirement is None or visible_collection(db, viewer, requirement.collection_id) is None:
        return None
    return requirement


def missing_values(db: Session, missing: MissingRecording) -> dict[str, Any]:
    """The ``missing_recording`` entity: an expected recording that isn't in the library and what's being done."""
    failure = missing.failure or {}
    return {
        "id": str(missing.id), "title": missing.title, "artist": missing.artist_name, "release": missing.release_title,
        "status": missing.status, "priority": missing.priority_override if missing.priority_override is not None
        else missing.priority_score, "required_version": missing.required_version, "isrc": missing.isrc,
        "musicbrainz_recording_id": str(missing.musicbrainz_recording_id) if missing.musicbrainz_recording_id else None,
        "duration": round(missing.length_ms / 1000) if missing.length_ms else None,
        "candidate_confidence": round(missing.candidate_confidence * 100)
        if missing.candidate_confidence is not None else None,
        "candidates": len(missing.source_candidates or []),
        "track_id": str(missing.resolved_track_id) if missing.resolved_track_id else None,
        "download_job_id": str(missing.download_job_id) if missing.download_job_id else None,
        "deferred_reason": missing.deferred_reason, "failure_kind": failure.get("kind"),
        "discovered_at": missing.discovered_at.isoformat() if missing.discovered_at else None,
        "last_searched_at": missing.last_searched_at.isoformat() if missing.last_searched_at else None,
    }  # fmt: skip


def visible_missing(db: Session, viewer: User | None, missing_id: uuid.UUID) -> MissingRecording | None:
    """A missing recording the viewer may see: one a collection they can see wants, or one of their wishlist entries
    points at (system workflows see every one)."""
    from sonara.models import WishlistItem
    from sonara.services.collections import access

    missing = db.get(MissingRecording, missing_id)
    if missing is None or viewer is None:
        return missing
    wanted = exists().where(CollectionRequirement.missing_recording_id == missing_id,
                            Collection.id == CollectionRequirement.collection_id, access.visible(viewer))  # fmt: skip
    wished = exists().where(
        WishlistItem.missing_recording_id == missing_id, WishlistItem.user_id == viewer.id
    )
    return missing if db.scalar(select(or_(wanted, wished))) else None


def _once(compute: Callable[[], Any]) -> Callable[[], Any]:
    box: list[Any] = []

    def run() -> Any:
        if not box:
            box.append(compute())
        return box[0]

    return run


# --- artists and releases ----------------------------------------------------------------------------------------


def artist_monitored(db: Session, artist_id: uuid.UUID, viewer: User | None) -> bool:
    """Whether the viewer monitors the artist (system workflows: anyone does)."""
    from sonara.models import FollowedArtist

    query = exists().where(FollowedArtist.artist_id == artist_id, FollowedArtist.monitoring != "disabled",
                           *((FollowedArtist.user_id == viewer.id,) if viewer is not None else ()))  # fmt: skip
    return bool(db.scalar(select(query)))


def album_monitored(db: Session, album: Album, viewer: User | None) -> bool:
    """Whether an active, monitored release collection of the viewer's (system workflows: anyone's) covers the album:
    the album itself or its release group."""
    from sonara.services.collections import access

    subject = Collection.album_id == album.id
    if album.release_group_id is not None:
        subject = or_(subject, Collection.release_group_id == album.release_group_id)
    query = select(exists().where(subject, Collection.kind.in_(("release", "release_group")),
                                  Collection.monitoring != "disabled", Collection.state == "active",
                                  *((access.visible(viewer),) if viewer is not None else ())))  # fmt: skip
    return bool(db.scalar(query))


def _album_stats(db: Session, album_id: uuid.UUID) -> ReleaseEditionStats | None:
    """Collections' library-wide count of the album (or of the edition it is), when it has one."""
    row = db.scalar(select(ReleaseEditionStats).where(ReleaseEditionStats.album_id == album_id))
    if row is None:
        edition = select(ReleaseEdition.id).where(ReleaseEdition.album_id == album_id).scalar_subquery()
        row = db.scalar(select(ReleaseEditionStats).where(ReleaseEditionStats.edition_id == edition))
    return row if row is not None and row.expected > 0 else None


def album_complete(db: Session, album: Album | None) -> tuple[bool | None, str | None]:
    """(complete, source): Collections' count when it knows the album (source ``collections``: owned recordings
    against the edition's tracklist; files that are temporarily unreachable still count), otherwise the album's track
    numbers in the library against its tagged track count (``tags``; single disc numbering). (None, None) when
    neither is known."""
    if album is None:
        return None, None
    stats = _album_stats(db, album.id)
    if stats is not None:
        return stats.missing <= 0 and stats.owned >= stats.expected, "collections"
    if not album.total_tracks:
        return None, None
    present = db.scalar(select(func.count(func.distinct(func.coalesce(Track.disc_number, 1) * 1000 + Track.track_number)))
                        .where(Track.album_id == album.id, Track.available.is_(True), Track.track_number.isnot(None)))  # fmt: skip
    return int(present or 0) >= album.total_tracks, "tags"


def album_missing(db: Session, user: User | None, album: Album) -> list[dict[str, Any]] | None:
    """The album's missing positions as Collections knows them (``[{disc_number, position, title}]``), or None when
    Collections has no tracklist for it (or that part isn't on this server): callers then fall back."""
    from sonara.services.collections import completeness
    from sonara.services.collections.base import NotSupported

    if _album_stats(db, album.id) is None or user is None:
        return None
    try:
        found = completeness.album_missing(db, user, album.id)
    except NotSupported:
        return None
    out = []
    for item in found or []:
        if not isinstance(item, dict):
            continue
        disc = item.get("disc_number", item.get("disc"))
        position = item.get("position", item.get("track_number"))
        out.append({"disc_number": int(disc) if isinstance(disc, int) else 1,
                    "position": int(position) if isinstance(position, int) else None,
                    "title": item.get("title")})  # fmt: skip
    return out


# --- recordings of a collection ----------------------------------------------------------------------------------

LISTS = ("owned", "missing_originals", "missing_videos")


def collection_tracks(
    db: Session, collection: Collection, what: str, *, limit: int = 100
) -> tuple[list[dict[str, Any]], int]:
    """Owned recordings of a collection (``owned``), those that are versions whose original isn't in the library
    (``missing_originals``, Phase 33's records), or those without a confirmed music video (``missing_videos``).
    Returns (items, total), items ``{track_id, title, artist}`` in requirement order, at most ``limit``."""
    from sonara.models import MissingOriginalRecord, TrackVideoLink
    from sonara.services.collections.storage import member_tracks

    query = select(Track).where(Track.id.in_(member_tracks(collection.id)))
    if what == "missing_originals":
        query = query.where(exists().where(MissingOriginalRecord.track_id == Track.id,
                                           MissingOriginalRecord.status.in_(("missing", "candidate"))))  # fmt: skip
    elif what == "missing_videos":
        query = query.where(
            ~exists().where(TrackVideoLink.track_id == Track.id, TrackVideoLink.status == "confirmed")
        )
    elif what != "owned":
        raise ValueError(f"unknown list {what}")
    total = int(db.scalar(select(func.count()).select_from(query.subquery())) or 0)
    tracks = list(db.scalars(query.order_by(Track.title, Track.id).limit(limit)))
    items = [{"track_id": str(t.id), "title": t.title,
              "artist": ", ".join(a.name for a in t.primary_artists) or None} for t in tracks]  # fmt: skip
    return items, total


# --- reports -------------------------------------------------------------------------------------------------------


def summary(
    db: Session, user: User | None, *, days: int = 7, collection: Collection | None = None
) -> dict[str, Any]:
    """What happened to someone's collections in the last ``days`` (all collections for ``user`` None: a system
    workflow): newly discovered releases and requirements, collections completed, recordings acquired, acquisitions
    requested and failed, replications; what's still missing and the collections closest to complete. Counts come
    from the history and stored statistics; nothing is recounted."""
    since = utcnow() - timedelta(days=max(1, min(days, 366)))
    scope = select(Collection.id)
    if collection is not None:
        scope = scope.where(Collection.id == collection.id)
    elif user is not None:
        scope = scope.where(Collection.owner_id == user.id)
    counts = dict.fromkeys(REPORT_ACTIONS, 0)
    for action, total in db.execute(
        select(CollectionHistory.action, func.coalesce(func.sum(CollectionHistory.count), 0))
        .where(CollectionHistory.collection_id.in_(scope), CollectionHistory.created_at >= since,
               CollectionHistory.action.in_(REPORT_ACTIONS))
        .group_by(CollectionHistory.action)
    ):  # fmt: skip
        counts[action] = int(total)
    completed = list(db.scalars(
        select(Collection.name).join(CollectionHistory, CollectionHistory.collection_id == Collection.id)
        .where(Collection.id.in_(scope), CollectionHistory.action == "completed", CollectionHistory.created_at >= since)
        .group_by(Collection.name).order_by(func.max(CollectionHistory.created_at).desc()).limit(10)))  # fmt: skip
    hide = _restricted(user)
    rows = list(
        db.scalars(select(Collection).where(Collection.id.in_(scope), Collection.state != "archived"))
    )
    missing = None if hide else sum(c.missing_count for c in rows)
    near = [] if hide else sorted(
        (c for c in rows if c.eligible_count > 0 and c.missing_count > 0 and c.satisfied_count < c.eligible_count),
        key=lambda c: (c.missing_count, c.name.lower()))[:5]  # fmt: skip
    jobs = (
        select(DownloadJob.state, func.count())
        .where(DownloadJob.origin["kind"].astext == "collection", DownloadJob.created_at >= since)
        .group_by(DownloadJob.state)
    )
    if collection is not None:
        jobs = jobs.where(DownloadJob.origin["collection_id"].astext == str(collection.id))
    elif user is not None:
        jobs = jobs.where(DownloadJob.requested_by_id == user.id)
    downloads = {state: int(n) for state, n in db.execute(jobs)}
    acquired = downloads.get("completed", 0)
    failed = downloads.get("failed", 0)
    lines = [
        f"{len(rows)} collection{'s' if len(rows) != 1 else ''}"
        + (f", {missing} recording{'s' if missing != 1 else ''} missing" if missing is not None else ""),
        f"Releases discovered: {counts['release_discovered']}",
        f"Collections completed: {counts['completed']}" + (f" ({', '.join(completed)})" if completed else ""),
        f"Recordings acquired: {max(counts['recording_acquired'], acquired)}; downloads failed: "
        f"{max(counts['acquisition_failed'], failed)}",
    ]  # fmt: skip
    if near:
        lines.append(
            "Closest to complete: " + ", ".join(f"{c.name} ({c.missing_count} missing)" for c in near)
        )
    return {
        "days": days, "since": since.isoformat(), "collections": len(rows), "missing": missing,
        "releases_discovered": counts["release_discovered"], "requirements_discovered": counts["requirement_discovered"],
        "completed": counts["completed"], "completed_names": completed, "became_incomplete": counts["incomplete"],
        "acquired": max(counts["recording_acquired"], acquired), "requested": counts["acquisition_requested"],
        "failed": max(counts["acquisition_failed"], failed), "replications": counts["replication_completed"],
        "nearly_complete": [{"collection_id": str(c.id), "name": c.name, "missing": c.missing_count,
                             "completion": round(c.satisfied_count * 100.0 / c.eligible_count, 2)} for c in near],
        "text": "\n".join(lines),
    }  # fmt: skip


# --- collection jobs ----------------------------------------------------------------------------------------------


def handled(kind: str) -> bool:
    """Whether collection jobs of ``kind`` can run on this server (their builder's handler is registered)."""
    from sonara.services.collections import jobs

    jobs._load_handlers()
    return kind in jobs._HANDLERS


__all__ = [
    "FLOW_KEYS",
    "LISTS",
    "acquisition_room",
    "album_complete",
    "album_missing",
    "album_monitored",
    "artist_monitored",
    "collection_tracks",
    "collections_of_track",
    "edition_available",
    "entity_values",
    "handled",
    "missing_values",
    "requirement_values",
    "stamp_origin",
    "summary",
    "visible_collection",
    "visible_missing",
    "visible_requirement",
]
