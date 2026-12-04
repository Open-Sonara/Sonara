"""B4 (cloud): Sonara Storage for collections (§51.32-51.35). Collections never get a storage system of their own:

* **Members.** A collection's recordings in storage terms are the owned tracks that satisfy its eligible requirements
  (``collection_requirements.satisfied_track_id`` with ``satisfaction`` owned or owned_quality_fail; video
  requirements aside). :func:`member_tracks` is that subquery; Sonara Storage's ``collections`` selection kind
  (``storage/jobs/selection.py``) and the ``collection`` routing rule field (``storage/routing.py``) use it.
* **Replication policies** are ``storage_routing_rules`` rows (``replicate``, ``on_import`` or on a schedule) with a
  ``collection`` condition: every safeguard of Sonara Storage applies (quotas, budgets, background windows and pauses,
  concurrency, the same object never copied twice). Storage rules can name system and shared collections; personal
  collections are private, so they're replicated one at a time (:func:`replicate`).
* **One-off replication** (:func:`replicate`, ``POST /collections/{id}/replicate``) is a Sonara Storage replication job
  with the selection ``{"kind": "collections", "ids": [id]}`` and ``origin.collection_id``, which needs
  ``storage.manage``. It's estimated first (items, size, estimated cost, destination room); a job a person asked for
  waits for them to start it (Settings → Storage → Replications), one a workflow asked for starts by itself when the
  estimate is fine. ``defer`` puts the start off until the next billing period or a time, and running jobs wait on
  their own while background transfers are paused, outside their window or over a budget. A recording that belongs
  to several collections is still copied once (replication skips files already there and identical content).
* **Replication completeness** (:func:`replication`) counts members with a present copy whose last check passed,
  kept apart from ownership: replicas never make anything owned, and an unreachable copy never makes it missing.
  ``collection_requirements.replicated`` follows the copies (:func:`refresh_replicated`, after storage jobs finish).
* **Playback preference** (§51.34) is :func:`prefer_location`: the members' copies on a location become the ones
  streamed first (``media_asset_locations.preferred_for_streaming``), a data change the existing network-aware routing
  reads; nothing in the stream handler looks collections up.

Collection job kind ``replicate`` isn't used: storage replication jobs already keep durable state, estimates, progress
and deferral, and a second job row per replication would only duplicate them.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import Select, and_, distinct, exists, func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    Collection,
    CollectionRequirement,
    LibraryRoot,
    MediaAssetLocation,
    StorageLocation,
    StorageProvider,
    StorageReplicationJob,
    Track,
    User,
)

logger = logging.getLogger("sonara.collections.storage")

OWNED = ("owned", "owned_quality_fail")
ROLES = ("replica", "backup", "secondary")
MEDIA = {"audio": ["audio"], "video": ["video"], "both": ["audio", "video"]}
MAX_RECOMPUTE = 50  # collections whose statistics are recounted right after one storage job


# --- members ------------------------------------------------------------------------------------------------------


def _ids(collection_ids: uuid.UUID | Iterable[uuid.UUID] | Any) -> Any:
    """A collection id, a list of them, or a subquery of them as a SQL ``IN`` operand."""
    if isinstance(collection_ids, uuid.UUID):
        return [collection_ids]
    if isinstance(collection_ids, Select):
        return collection_ids
    return list(collection_ids)


def member_tracks(collection_ids: uuid.UUID | Iterable[uuid.UUID] | Select[Any]) -> Select[Any]:
    """The owned tracks of these collections (a subquery of ``tracks.id``): those satisfying an eligible requirement.
    Unverified matches, missing and excluded requirements, and video requirements don't count."""
    return select(CollectionRequirement.satisfied_track_id).where(
        CollectionRequirement.collection_id.in_(_ids(collection_ids)),
        CollectionRequirement.state == "eligible",
        CollectionRequirement.satisfaction.in_(OWNED),
        CollectionRequirement.satisfied_track_id.is_not(None),
        CollectionRequirement.kind != "video",
    )


def member_audio(collection_ids: uuid.UUID | Iterable[uuid.UUID] | Select[Any]) -> Select[Any]:
    """The primary audio files of the members (a subquery of ``audio_files.id``)."""
    return select(Track.primary_audio_file_id).where(
        Track.id.in_(member_tracks(collection_ids)), Track.primary_audio_file_id.is_not(None)
    )


# --- replication completeness -------------------------------------------------------------------------------------


def replication(db: Session, collection: Collection) -> dict[str, Any]:
    """Replication completeness: ``{owned, replicated, cloud, percent, by_location, jobs}``. ``owned`` counts the
    collection's owned recordings (distinct tracks), ``replicated`` those with a present copy on another location
    whose last check passed, ``cloud`` those with such a copy on a remote (non-local) provider; ``percent`` is
    ``replicated / owned`` (None when nothing is owned: not applicable). Copies never change ownership.
    ``by_location`` counts per location; ``jobs`` are the latest storage replications asked for this collection."""
    members = member_tracks(collection.id)
    owned = int(db.scalar(select(func.count(distinct(Track.id))).where(Track.id.in_(members))) or 0)
    audio = select(Track.primary_audio_file_id).where(
        Track.id.in_(members), Track.primary_audio_file_id.is_not(None)
    )
    base = select(MediaAssetLocation.location_id, MediaAssetLocation.asset_id).where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_(audio),
        MediaAssetLocation.state == "present", MediaAssetLocation.verify_ok.is_(True)).subquery()  # fmt: skip
    replicated = int(db.scalar(select(func.count(distinct(base.c.asset_id)))) or 0)
    rows = db.execute(
        select(StorageLocation.id, StorageLocation.name, StorageLocation.tier, StorageProvider.kind,
               func.count(distinct(base.c.asset_id)))
        .join(base, base.c.location_id == StorageLocation.id)
        .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
        .group_by(StorageLocation.id, StorageLocation.name, StorageLocation.tier, StorageProvider.kind)
        .order_by(StorageLocation.name)
    ).all()  # fmt: skip
    remote = [r[0] for r in rows if r[3] != "local"]
    cloud = 0
    if remote:
        cloud = int(db.scalar(select(func.count(distinct(base.c.asset_id))).where(base.c.location_id.in_(remote)))
                    or 0)  # fmt: skip
    return {
        "owned": owned, "replicated": replicated, "cloud": cloud,
        "percent": round(replicated * 100.0 / owned, 2) if owned else None,
        "by_location": [{"location": {"id": str(lid), "name": name, "tier": tier, "remote": kind != "local"},
                         "replicated": int(count),
                         "percent": round(int(count) * 100.0 / owned, 2) if owned else None}
                        for lid, name, tier, kind, count in rows],
        "jobs": jobs_for(db, collection.id),
    }  # fmt: skip


def jobs_for(db: Session, collection_id: uuid.UUID, *, limit: int = 5) -> list[dict[str, Any]]:
    """The latest storage replication jobs asked for a collection (``origin.collection_id``), newest first."""
    rows = db.scalars(select(StorageReplicationJob)
                      .where(StorageReplicationJob.origin["collection_id"].astext == str(collection_id))
                      .order_by(StorageReplicationJob.created_at.desc()).limit(limit))  # fmt: skip
    return [_job_out(job) for job in rows]


def _job_out(job: StorageReplicationJob) -> dict[str, Any]:
    return {"job_id": str(job.id), "kind": "storage_replication", "name": job.name, "state": job.state,
            "items_total": job.items_total, "items_done": job.items_done, "bytes_total": job.bytes_total,
            "schedule_at": job.schedule_at.isoformat() if job.schedule_at else None,
            "created_at": job.created_at.isoformat() if job.created_at else None,
            "location_id": str(job.destination_location_id) if job.destination_location_id else None,
            "estimate": job.estimate or None}  # fmt: skip


def refresh_replicated(db: Session, *, collection_ids: Iterable[uuid.UUID] | None = None,
                       audio_ids: Iterable[uuid.UUID] | None = None) -> set[uuid.UUID]:  # fmt: skip
    """Bring ``collection_requirements.replicated`` in line with the stored copies: true when the satisfying track's
    file has a present, verified copy elsewhere, false when it hasn't, null when nothing owned satisfies the
    requirement. Limited to some collections or to the requirements of tracks with these audio files. Returns the
    collections whose flags changed. Three indexed statements, never one per requirement."""
    where: list[Any] = []
    if collection_ids is not None:
        ids = list(collection_ids)
        if not ids:
            return set()
        where.append(CollectionRequirement.collection_id.in_(ids))
    if audio_ids is not None:
        audio = list(audio_ids)
        if not audio:
            return set()
        where.append(CollectionRequirement.satisfied_track_id.in_(
            select(AudioFile.track_id).where(AudioFile.id.in_(audio), AudioFile.track_id.is_not(None))))  # fmt: skip
    has_copy = (
        exists().where(Track.id == CollectionRequirement.satisfied_track_id,
                       MediaAssetLocation.asset_type == "audio",
                       MediaAssetLocation.asset_id == Track.primary_audio_file_id,
                       MediaAssetLocation.state == "present", MediaAssetLocation.verify_ok.is_(True))
        .correlate(CollectionRequirement)
    )  # fmt: skip
    owned = and_(
        CollectionRequirement.satisfied_track_id.is_not(None), CollectionRequirement.satisfaction.in_(OWNED)
    )
    changed: set[uuid.UUID] = set()
    for value, condition in ((True, and_(owned, has_copy)), (False, and_(owned, ~has_copy))):
        stmt = (update(CollectionRequirement)
                .where(condition, CollectionRequirement.replicated.is_distinct_from(value), *where)
                .values(replicated=value).returning(CollectionRequirement.collection_id)
                .execution_options(synchronize_session=False))  # fmt: skip
        changed.update(db.execute(stmt).scalars())
    stmt = (update(CollectionRequirement).where(~owned, CollectionRequirement.replicated.is_not(None), *where)
            .values(replicated=None).returning(CollectionRequirement.collection_id)
            .execution_options(synchronize_session=False))  # fmt: skip
    changed.update(db.execute(stmt).scalars())
    return changed


def replicated_counts(db: Session, collection_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
    """(owned, replicated) per collection from the requirement flags (distinct owned tracks)."""
    ids = list(collection_ids)
    if not ids:
        return {}
    track = CollectionRequirement.satisfied_track_id
    rows = db.execute(
        select(CollectionRequirement.collection_id, func.count(distinct(track)),
               func.count(distinct(track)).filter(CollectionRequirement.replicated.is_(True)))
        .where(CollectionRequirement.collection_id.in_(ids), CollectionRequirement.state == "eligible",
               CollectionRequirement.satisfaction.in_(OWNED), track.is_not(None),
               CollectionRequirement.kind != "video")
        .group_by(CollectionRequirement.collection_id)
    ).all()  # fmt: skip
    return {cid: (int(owned), int(done)) for cid, owned, done in rows}


def _full(counts: tuple[int, int] | None) -> bool:
    return counts is not None and counts[0] > 0 and counts[1] >= counts[0]


def after_storage_job(db: Session, job: Any, kind: str) -> None:
    """Called when a storage replication or migration job finishes (``storage/jobs/common.finish``, inside the job's
    Flow origin): refresh the replication flags of the requirements its files satisfy, recount the affected
    collections' statistics, record ``replication_completed`` in the history of the collection that asked for it,
    and announce collections that became fully replicated (``collection.threshold_reached``, measure
    ``replication``, once per transition). Cheap when the server has no collections."""
    from sonara.models import StorageJobItem
    from sonara.services.collections import base, events, history

    if not base.any_collections(db):
        return
    column = StorageJobItem.replication_job_id if kind == "replication" else StorageJobItem.migration_job_id
    audio = list(db.scalars(select(StorageJobItem.asset_id).where(column == job.id, StorageJobItem.state == "done",
                                                                  StorageJobItem.asset_type == "audio")))  # fmt: skip
    asked = _origin_collection(db, job)
    if not audio and asked is None:
        return
    tracks = select(AudioFile.track_id).where(AudioFile.id.in_(audio), AudioFile.track_id.is_not(None))
    candidates = set(db.scalars(select(CollectionRequirement.collection_id).distinct()
                                .where(CollectionRequirement.satisfied_track_id.in_(tracks)))) if audio else set()  # fmt: skip
    if asked is not None:
        candidates.add(asked.id)
    before = replicated_counts(db, candidates)
    # the whole of each affected collection, so its flags agree with each other (three statements in all)
    changed = refresh_replicated(db, collection_ids=candidates)
    after = replicated_counts(db, candidates)
    for cid in sorted(changed, key=str)[:MAX_RECOMPUTE]:
        _recompute(db, cid)
    for cid, counts in after.items():
        if _full(counts) and not _full(before.get(cid)):
            collection = db.get(Collection, cid)
            if collection is not None:
                events.emit(db, "collection.threshold_reached", collection, {
                    "name": collection.name, "measure": "replication", "value": 100.0, "threshold": 100})  # fmt: skip
    if asked is not None and kind == "replication":
        owned, done = after.get(asked.id, (0, 0))
        history.record(db, asked, "replication_completed", verified=job.state == "completed", merge=True,
                       details={"job_id": str(job.id), "state": job.state, "copied": int(job.items_done or 0),
                                "failed": int(job.items_failed or 0), "owned": owned, "replicated": done,
                                "location_id": str(job.destination_location_id) if job.destination_location_id
                                else None})  # fmt: skip


def _origin_collection(db: Session, job: Any) -> Collection | None:
    raw = (getattr(job, "origin", None) or {}).get("collection_id")
    try:
        cid = uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None
    return db.get(Collection, cid) if cid is not None else None


def _recompute(db: Session, collection_id: uuid.UUID) -> None:
    """Recount a collection's cached statistics (B1's completeness) when that part is on this server."""
    from sonara.services.collections import completeness
    from sonara.services.collections.base import NotSupported

    collection = db.get(Collection, collection_id)
    if collection is None:
        return
    try:
        with db.begin_nested():
            completeness.recompute(db, collection)
    except NotSupported:
        return
    except Exception:
        logger.warning("collection statistics not recounted after a storage job",
                       extra={"collection_id": str(collection_id)}, exc_info=True)  # fmt: skip


# --- one-off replication ------------------------------------------------------------------------------------------


def _option(options: dict[str, Any], key: str, allowed: tuple[str, ...], default: str) -> str:
    value = options.get(key, default)
    if value is None:
        return default
    if value not in allowed:
        raise ValidationFailed({f"options.{key}": [f"one of {', '.join(allowed)}"]})
    return str(value)


def defer_until(db: Session, value: Any) -> datetime | None:
    """When a deferred replication may start: ``billing_period`` (the next one), an ISO time, or now (None)."""
    if value in (None, "", "now"):
        return None
    if value == "billing_period":
        from sonara.services.storage import background

        return background.next_period_start(db)
    from sonara.services.flow.expr import parse_date

    when = parse_date(value) if isinstance(value, str) else None
    if when is None:
        raise ValidationFailed({"options.defer": ["now, billing_period or a date and time"]})
    if when.tzinfo is None:
        from datetime import UTC

        when = when.replace(tzinfo=UTC)
    return when if when > utcnow() else None


def replicate(db: Session, user: User, collection: Collection, *, location_id: uuid.UUID,
              options: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """``POST /collections/{id}/replicate``: a Sonara Storage replication job of the collection's owned recordings to
    a location (``storage.manage``), estimated first; returns ``{job_id, kind: "storage_replication", …}``.

    ``options``: ``role`` (replica, backup, secondary; default replica), ``media`` (audio, video, both),
    ``variants`` (the stored streaming variants too), ``lossless_only``, ``defer`` (``now``, ``billing_period`` or an
    ISO time: when it may start). The person who asks reviews the estimate and starts it; storage limits apply."""
    if not user.has_permission("storage.manage"):
        raise Forbidden("Only storage managers can replicate collections. Ask an administrator to add a storage rule "
                        "for it.", details={"missing": ["storage.manage"]})  # fmt: skip
    return start_replication(db, user, collection, location_id=location_id, options=options, trigger="manual")


def start_replication(db: Session, actor: User | None, collection: Collection, *, location_id: uuid.UUID,
                      options: dict[str, Any] | None = None, trigger: str = "manual") -> dict[str, Any]:  # fmt: skip
    """:func:`replicate` for people (``trigger="manual"``: it waits for them to start it) and workflows (``"flow"``:
    it starts by itself once estimated, inside the step's origin). ``actor`` None: the system (system workflows)."""
    from sonara.services.collections import base, jobs
    from sonara.services.storage.jobs import replication as replications

    base.require_enabled(db)
    opts = dict(options or {})
    if collection.state == "archived":
        from sonara.core.errors import Conflict

        raise Conflict("Restore the collection before replicating it.", details={"state": "archived"})
    location = db.get(StorageLocation, location_id)
    if location is None:
        raise NotFound("Storage location not found.", details={"field": "location_id"})
    role = _option(opts, "role", ROLES, "replica")
    media = _option(opts, "media", tuple(MEDIA), "audio")
    selection: dict[str, Any] = {"kind": "collections", "ids": [str(collection.id)], "media": MEDIA[media]}
    if opts.get("variants"):
        selection["variants"] = True
    if opts.get("lossless_only"):
        selection["filters"] = {"field": "lossless", "op": "eq", "value": True}
    when = defer_until(db, opts.get("defer"))
    origin = {"kind": "collection", "collection_id": str(collection.id), **(jobs.flow_origin() or {})}
    job = replications.create(db, selection=selection, destination=location, actor=actor, role=role,  # type: ignore[arg-type]
                              name=f"{collection.name} → {location.name}"[:200], schedule_at=when,
                              trigger=trigger, origin=origin)  # type: ignore[arg-type]  # fmt: skip
    return {**_job_out(job), "url": f"/settings/storage/replications/{job.id}",
            "starts": "by_itself" if trigger != "manual" else "after_review"}  # fmt: skip


# --- playback preference ------------------------------------------------------------------------------------------


def prefer_location(db: Session, collection: Collection, location: StorageLocation, *,
                    stop: bool = False) -> dict[str, int]:  # fmt: skip
    """Make the members' copies on ``location`` the ones streamed first (or stop preferring them): the same data
    change as Sonara Storage's "Switch storage provider" for the collection's recordings. Members without a copy
    there are left as they are. Returns ``{changed, without_copy}``."""
    audio = list(db.scalars(member_audio(collection.id)))
    changed = 0
    with_copy = 0
    for start in range(0, len(audio), 1000):
        batch = audio[start : start + 1000]
        rows = list(db.scalars(select(MediaAssetLocation).where(
            MediaAssetLocation.location_id == location.id, MediaAssetLocation.state == "present",
            MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_(batch))))  # fmt: skip
        with_copy += len(rows)
        if not rows:
            continue
        assets = [r.asset_id for r in rows]
        if not stop:
            db.execute(update(MediaAssetLocation).where(
                MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_(assets),
                MediaAssetLocation.location_id != location.id).values(preferred_for_streaming=False)
                .execution_options(synchronize_session="fetch"))  # fmt: skip
        for row in rows:
            if row.preferred_for_streaming != (not stop):
                row.preferred_for_streaming = not stop
                changed += 1
    db.flush()
    return {"changed": changed, "without_copy": max(0, len(audio) - with_copy)}


def primary_locations(db: Session, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID | None]:
    """The storage location of each track's primary file (for tests and reports)."""
    rows = db.execute(select(Track.id, LibraryRoot.storage_location_id)
                      .join(AudioFile, AudioFile.id == Track.primary_audio_file_id)
                      .join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
                      .where(Track.id.in_(list(track_ids))))  # fmt: skip
    out: dict[uuid.UUID, uuid.UUID | None] = {}
    for track_id, location_id in rows:
        out[track_id] = location_id
    return out


__all__ = [
    "OWNED",
    "after_storage_job",
    "defer_until",
    "jobs_for",
    "member_audio",
    "member_tracks",
    "prefer_location",
    "primary_locations",
    "refresh_replicated",
    "replicate",
    "replicated_counts",
    "replication",
    "start_replication",
]
