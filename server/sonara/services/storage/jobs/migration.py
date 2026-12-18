"""Migrations: move files to another location without changing their identity (contract §9, spec §50.10).

Per file:

1. **copy**: server-side when both locations are on one provider that supports it, otherwise streamed through Sonara
   with a SHA-256 computed on the way (``objects.copy``); a verified copy already on the destination (a replica)
   is used instead of copying again;
2. **verify**: provider SHA-256, then Content-MD5 on a single-part upload, then reading the copy back and hashing
   it; only the size when the person chose ``verify=size``. A multipart ETag is never a checksum;
3. **switch** the reference in one transaction: ``audio_files.library_root_id`` (the destination's library root,
   created when it has none), ``relative_path``, ``object_etag``, ``object_version``, ``mtime``, ``size_bytes``;
4. **record** the old copy as a ``secondary`` copy (unless it's deleted in step 6);
5. **confirm playback**: a head and a 1 KiB ranged read through the new copy (otherwise the switch is undone);
6. **delete the source** only when the job says so and the source is read-write (audited).

Track and file ids never change, so playlists, likes and history don't notice. Nothing deletes a source before the
destination is verified; a failure before the switch removes only the copy Sonara just made. Rollback puts back
done files whose original copy is still present and deletes the destination copy only when Sonara made it.

Music videos (Phase 34, selections with ``media`` including ``video``) move the same way: the switch changes the
video file's ``storage_location_id``, ``relative_path`` and ``object_etag``. A video in the videos folder moves only
when the job deletes sources (a copy left in the folder would be catalogued again by the videos scan); otherwise
it's skipped with that reason. Estimates (:func:`plan`) add the cost from the destination's prices
(:func:`estimate_cost`) and the duration at the background transfer manager's bandwidth limit.
"""

from __future__ import annotations

import contextlib
import logging
import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, Literal, cast

from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.ids import uuid7
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    StorageJobItem,
    StorageLocation,
    StorageMigrationJob,
    StorageReplicationJob,
    StorageRoutingRule,
    User,
    VideoFile,
)
from sonara.services.storage import background, objects, registry, routing, usage
from sonara.services.storage.base import (
    ChecksumMismatch,
    ObjectInfo,
    ObjectNotFound,
    StorageAdapter,
    StorageError,
)
from sonara.services.storage.jobs import common
from sonara.services.storage.jobs import selection as selections
from sonara.services.storage.jobs.common import MIGRATION, ItemSkipped, PauseJob

logger = logging.getLogger("sonara.storage.migration")

Verify = Literal["checksum", "size"]
SAMPLE = 10
PLAYBACK_PROBE_BYTES = 1024


# --- creating and planning ----------------------------------------------------------------------------------------


def _destination(db: Session, location_id: uuid.UUID | None) -> StorageLocation:
    location = db.get(StorageLocation, location_id) if location_id else None
    if location is None:
        raise ValidationFailed({"destination_location_id": ["no such storage location"]})
    if location.mode != "read_write":
        raise Conflict(f"The location “{location.name}” is read-only, so nothing can be copied there.")
    if not location.enabled:
        raise Conflict(f"The location “{location.name}” is disabled. Enable it first.")
    return location


def create(
    db: Session,
    *,
    selection: dict[str, Any],
    destination: StorageLocation,
    actor: User | None,
    name: str | None = None,
    delete_source: bool = False,
    verify: Verify = "checksum",
    schedule_at: datetime | None = None,
    trigger: Literal["manual", "rule", "flow", "on_import"] = "manual",
    rule: StorageRoutingRule | None = None,
    audio_ids: list[uuid.UUID] | None = None,
    ip: str | None = None,
    origin: dict[str, Any] | None = None,
    candidates: Candidates | None = None,
) -> StorageMigrationJob:
    """A migration job. It's estimated in the background (``estimating`` → ``ready``, or ``scheduled`` with
    ``schedule_at``); jobs not made by a person (rules, Flow) start by themselves once estimated. With ``audio_ids``
    or ``candidates`` (rule runs, which already resolved their files) it's estimated right away."""
    destination = _destination(db, destination.id)
    if verify not in ("checksum", "size"):
        raise ValidationFailed({"verify": ["must be checksum or size"]})
    if audio_ids is not None and candidates is None:
        candidates = Candidates(audio=audio_ids)
    normalized = selection if candidates is not None else selections.normalize(selection)
    job = StorageMigrationJob(name=(name or f"Move to {destination.name}")[:200], state="estimating",
                              selection=normalized, destination_location_id=destination.id, verify=verify,
                              schedule_at=schedule_at, rule_id=rule.id if rule else None, trigger=trigger,
                              delete_source=bool(delete_source), created_by_id=actor.id if actor else None,
                              origin=origin)  # fmt: skip
    db.add(job)
    db.flush()
    common._audit(db, job, "create", actor, ip, destination=destination.name, delete_source=job.delete_source,
                  trigger=trigger)  # fmt: skip
    if candidates is not None:
        plan(db, job, candidates.audio, video_ids=candidates.video, more=candidates.more)
    else:
        common.enqueue_estimate(db, job)
    return job


def estimate(job_id: uuid.UUID) -> str:
    """``storage.job_estimate`` for a migration: resolve the selection and plan the items."""
    with session_scope() as db:
        job = db.scalar(select(StorageMigrationJob).where(StorageMigrationJob.id == job_id).with_for_update())
        if job is None or job.state != "estimating":
            return "skipped"
        destination = (
            db.get(StorageLocation, job.destination_location_id) if job.destination_location_id else None
        )
        found = candidates_for(db, job, destination)
        plan(db, job, found.audio, video_ids=found.video, more=found.more)
        return str(job.state)


@dataclass
class Candidates:
    """What a job works on: audio files, video files, stored variants, and whether a rule's run left files for its
    next batch (``more``)."""

    audio: list[uuid.UUID] = field(default_factory=list)
    video: list[uuid.UUID] = field(default_factory=list)
    variant: list[uuid.UUID] = field(default_factory=list)
    more: bool = False


def candidates_for(db: Session, job: StorageMigrationJob | StorageReplicationJob,
                   destination: StorageLocation | None) -> Candidates:  # fmt: skip
    rule = db.get(StorageRoutingRule, job.rule_id) if job.rule_id and job.trigger == "rule" else None
    if rule is not None:
        from sonara.services.storage.jobs import tiering

        return cast(Candidates, tiering.rule_candidates(db, rule))
    selection = job.selection
    media = selections.media_of(selection)
    replicating = isinstance(job, StorageReplicationJob)
    audio = selections.resolve(db, selection, destination=destination)
    matched = audio
    if (
        "video" in media
        and selection.get("filters")
        and "audio" not in media
        and not selection.get("variants")
    ):
        matched = selections.resolve(db, {**selection, "media": ["audio"]}, destination=destination)
    return Candidates(audio=audio if "audio" in media else [],
                      video=selections.video_ids(db, selection, matched_audio=matched),
                      variant=selections.variant_ids(db, selection, audio) if replicating else [])  # fmt: skip


def _identical_hashes(db: Session, destination: StorageLocation) -> set[bytes]:
    """Content hashes of audio already on ``destination``: primaries there and verified copies there."""
    on_root = select(AudioFile.content_hash).join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id).where(
        LibraryRoot.storage_location_id == destination.id, AudioFile.content_hash.is_not(None),
        AudioFile.status == "present")  # fmt: skip
    copied = select(AudioFile.content_hash).join(MediaAssetLocation, MediaAssetLocation.asset_id == AudioFile.id).where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.location_id == destination.id,
        MediaAssetLocation.state == "present", MediaAssetLocation.verify_ok.is_(True),
        AudioFile.content_hash.is_not(None))  # fmt: skip
    return {bytes(h) for h in db.scalars(on_root.union(copied)) if h}


def has_identical(
    db: Session, destination: StorageLocation, content_hash: bytes, *, exclude: uuid.UUID
) -> bool:
    """Whether audio with this content (another file than ``exclude``) is on ``destination`` already: as its primary,
    or as a verified copy."""
    others = select(AudioFile.id).where(AudioFile.content_hash == content_hash, AudioFile.id != exclude,
                                        AudioFile.status == "present")  # fmt: skip
    on_root = select(AudioFile.id).join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id).where(
        AudioFile.id.in_(others), LibraryRoot.storage_location_id == destination.id)  # fmt: skip
    copied = select(MediaAssetLocation.id).where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_(others),
        MediaAssetLocation.location_id == destination.id, MediaAssetLocation.state == "present",
        MediaAssetLocation.verify_ok.is_(True))  # fmt: skip
    return bool(db.scalar(select(on_root.exists())) or db.scalar(select(copied.exists())))


def plan(db: Session, job: StorageMigrationJob | StorageReplicationJob, audio_ids: list[uuid.UUID], *,
         video_ids: list[uuid.UUID] | None = None, variant_ids: list[uuid.UUID] | None = None,
         more: bool = False) -> None:  # fmt: skip
    """Item rows and the estimate of a job (``{items, bytes, by_source, destination, already_there, identical,
    problems, sample, cost, duration_s, rate_mbps, media, more}``), then ``ready``/``scheduled`` (jobs not made by a
    person start by themselves).

    Replication leaves out files with a copy on the destination already (unless that copy failed its integrity
    check: it's replaced) and audio whose content (``audio_files.content_hash``) is there already: as a primary, or
    as a verified copy of another file. ``more``: a rule's run that stopped at its cap (the next batch follows)."""
    kind = common.kind_of(job)
    replicating = kind.name == "replication"
    destination = (
        db.get(StorageLocation, job.destination_location_id) if job.destination_location_id else None
    )
    locations = {loc.id: loc for loc in db.scalars(select(StorageLocation))}
    roots = {r.id: r for r in db.scalars(select(LibraryRoot))}
    by_source: dict[uuid.UUID | None, dict[str, int]] = {}
    sample: list[tuple[uuid.UUID | None, uuid.UUID | None]] = []
    rows: list[dict[str, Any]] = []
    sizes: list[int] = []
    already = identical = total = 0
    media_counts = {"audio": 0, "video": 0, "variant": 0}
    fk = "replication_job_id" if replicating else "migration_job_id"

    def on_destination(asset_type: str) -> set[uuid.UUID]:
        if not replicating or destination is None:
            return set()
        return set(db.scalars(select(MediaAssetLocation.asset_id).where(
            MediaAssetLocation.asset_type == asset_type, MediaAssetLocation.location_id == destination.id,
            MediaAssetLocation.state.in_(("present", "archived", "restoring", "copying")),
            MediaAssetLocation.verify_ok.is_not(False))))  # fmt: skip

    def add(asset_type: str, asset_id: uuid.UUID, source: uuid.UUID | None, key: str, size: int | None,
            track_id: uuid.UUID | None) -> None:  # fmt: skip
        nonlocal total
        rows.append({"id": uuid7(), fk: job.id, "asset_type": asset_type, "asset_id": asset_id,
                     "source_location_id": source, "source_key": key,
                     "dest_location_id": destination.id if destination else None, "size_bytes": int(size or 0),
                     "state": "pending", "attempts": 0})  # fmt: skip
        counts = by_source.setdefault(source, {"items": 0, "bytes": 0})
        counts["items"] += 1
        counts["bytes"] += int(size or 0)
        total += int(size or 0)
        sizes.append(int(size or 0))
        media_counts[asset_type] += 1
        if len(sample) < SAMPLE:
            sample.append((track_id, source))

    there = on_destination("audio")
    hashes = _identical_hashes(db, destination) if replicating and destination is not None else set()
    for start in range(0, len(audio_ids), 1000):
        found = db.execute(select(AudioFile.id, AudioFile.track_id, AudioFile.library_root_id, AudioFile.relative_path,
                                  AudioFile.size_bytes, AudioFile.content_hash)
                           .where(AudioFile.id.in_(audio_ids[start : start + 1000])).order_by(AudioFile.id))  # fmt: skip
        for audio_id, track_id, root_id, relative, size, content_hash in found:
            root = roots.get(root_id)
            if root is None:
                continue
            source = root.storage_location_id
            if destination is not None and (source == destination.id or audio_id in there):
                already += 1
                continue
            if content_hash is not None and bytes(content_hash) in hashes:
                identical += 1
                continue
            if replicating and content_hash is not None:
                hashes.add(
                    bytes(content_hash)
                )  # a second file with the same content in this job isn't copied
            add("audio", audio_id, source, relative, size, track_id)
    there = on_destination("video")
    for start in range(0, len(video_ids or []), 1000):
        video_rows = db.execute(select(VideoFile.id, VideoFile.storage_location_id, VideoFile.relative_path,
                                       VideoFile.size_bytes)
                                .where(VideoFile.id.in_((video_ids or [])[start : start + 1000])).order_by(VideoFile.id))  # fmt: skip
        for video_id, video_source, relative, size in video_rows:
            if destination is not None and (video_source == destination.id or video_id in there):
                already += 1
                continue
            add("video", video_id, video_source, relative, size, None)
    there = on_destination("variant")
    for variant_id in variant_ids or []:
        if variant_id in there:
            already += 1
            continue
        source_copy = db.scalar(select(MediaAssetLocation).where(
            MediaAssetLocation.asset_type == "variant", MediaAssetLocation.asset_id == variant_id,
            MediaAssetLocation.state == "present").order_by(MediaAssetLocation.verify_ok.desc().nulls_last()).limit(1))  # fmt: skip
        if source_copy is None:
            continue
        add(
            "variant",
            variant_id,
            source_copy.location_id,
            source_copy.object_key,
            source_copy.size_bytes,
            None,
        )
    for start in range(0, len(rows), 1000):
        db.execute(insert(StorageJobItem), rows[start : start + 1000])
    problems: list[str] = []
    ok = True
    free: int | None = None
    quota_left: int | None = None
    if destination is None:
        problems.append("The destination location was deleted.")
        ok = False
    else:
        free = routing.free_bytes(db, destination)
        if destination.quota_bytes:
            quota_left = max(0, int(destination.quota_bytes) - int(destination.used_bytes or 0))
        if not destination.enabled:
            problems.append(f"“{destination.name}” is disabled. Enable it before starting.")
            ok = False
        elif not routing.healthy(destination):
            problems.append(f"“{destination.name}” is unavailable right now.")
        if destination.mode != "read_write":
            problems.append(f"“{destination.name}” is read-only.")
            ok = False
        if quota_left is not None and total > quota_left:
            problems.append(f"“{destination.name}” has {common.size_text(quota_left)} left of its quota; "
                            f"{common.size_text(total)} are needed.")  # fmt: skip
            ok = False
        elif free is not None and total > free:
            problems.append(f"“{destination.name}” has {common.size_text(free)} free; {common.size_text(total)} "
                            "are needed.")  # fmt: skip
            ok = False
    for source_id, counts in by_source.items():
        src = locations.get(source_id) if source_id is not None else None
        if src is None:
            continue
        if not routing.healthy(src) and src.enabled:
            problems.append(f"{counts['items']} file(s) are on “{src.name}”, which is unavailable right now; "
                            "they're tried again while the job runs.")  # fmt: skip
        if not replicating and getattr(job, "delete_source", False) and src.mode != "read_write":
            problems.append(f"{counts['items']} file(s) are on “{src.name}”, which is read-only: they're copied "
                            "but not deleted there.")  # fmt: skip
    if not rows:
        verb = "copy" if replicating else "move"
        problems.append(f"Nothing to {verb}: every selected file is already on “{destination.name}”."
                        if destination is not None and (already or identical)
                        else f"Nothing to {verb}: no files were selected.")  # fmt: skip
    briefs = common.track_briefs(db, [t for t, _ in sample])
    transfer_kind = "replication" if replicating else "migration"

    def brief(location_id: uuid.UUID | None) -> dict[str, Any] | None:
        if location_id is None:
            return {"id": None, "name": "Videos folder"}
        return common.location_brief(locations.get(location_id))

    job.estimate = {
        "items": len(rows), "bytes": total,
        "by_source": [{"location": brief(sid), **counts} for sid, counts in by_source.items()],
        "destination": {"free_bytes": free, "quota_left": quota_left, "ok": ok},
        "already_there": already, "identical": identical, "problems": problems,
        "sample": [{"track": briefs.get(tid) if tid else None, "from": brief(sid),
                    "to": common.location_brief(destination)} for tid, sid in sample],
        "media": media_counts, "more": more,
        "cost": estimate_cost(db, destination, sizes, by_source, locations) if destination is not None else None,
        "duration_s": background.duration_s(db, transfer_kind, total),
        "rate_mbps": background.rate_mbps(db, transfer_kind),
    }  # fmt: skip
    job.items_total, job.bytes_total = len(rows), total
    if job.schedule_at is not None and job.schedule_at > utcnow():
        job.state = "scheduled" if ok else "ready"
    else:
        job.state = "ready"
    db.flush()
    if job.trigger != "manual" and job.state == "ready":
        if not ok:
            job.state, job.finished_at, job.error = "failed", utcnow(), " ".join(problems)[:2000]
            common.notify_admins(db, f"Storage {kind.name} not started", f"“{job.name}”: {job.error}",
                                 data={"job_id": str(job.id), "kind": kind.name}, group_key=f"storage-job:{job.id}")  # fmt: skip
        elif not rows:
            job.state, job.finished_at = "completed", utcnow()
        else:
            common.start(db, job, actor=None)
    db.flush()


COST_NOTICE = ("Estimated from the prices entered for the locations and this job's size; the provider's bill can "
               "differ.")  # fmt: skip


def _price(pricing: dict[str, Any], key: str) -> float:
    value = pricing.get(key)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def _upload_requests(location: StorageLocation, kind: str | None, size: int) -> int:
    """Write requests of one upload: one, or a multipart upload's parts plus starting and completing it."""
    if kind == "local":
        return 1
    from sonara.services.storage import s3

    options = location.provider.options if location.provider is not None else {}
    threshold = int((options or {}).get("multipart_threshold_bytes") or s3.MULTIPART_THRESHOLD)
    part = max(s3.MIN_PART_SIZE, int((options or {}).get("multipart_part_bytes") or s3.PART_SIZE))
    return math.ceil(size / part) + 2 if size > threshold else 1


def estimate_cost(db: Session, destination: StorageLocation, sizes: list[int],
                  by_source: dict[uuid.UUID | None, dict[str, int]],
                  locations: dict[uuid.UUID, StorageLocation]) -> dict[str, Any] | None:  # fmt: skip
    """The estimated cost of a job from the destination's prices (``pricing``): uploading (``per_gb_ingress``),
    write requests including multipart parts (``per_1k_class_a``), checks (two reads per file, ``per_1k_class_b``),
    and what storing the files costs per month (``per_gb_month``); downloads from priced remote sources in the same
    currency (``per_gb_egress``; none for a server-side copy within one provider). None when the destination has no
    prices. Always an estimate."""
    from sonara.services.storage import costs
    from sonara.services.storage.pricing import unit_bytes

    pricing = dict(destination.pricing or {})
    if not costs.priced(pricing):
        return None
    gb = unit_bytes(destination.provider.pricing if destination.provider is not None else None)
    kind = destination.provider.kind if destination.provider is not None else None
    total = sum(sizes)
    class_a = sum(_upload_requests(destination, kind, size) for size in sizes)
    class_b = 2 * len(sizes)
    currency = pricing.get("currency")
    upload = total / gb * _price(pricing, "per_gb_ingress")
    requests = class_a / 1000 * _price(pricing, "per_1k_class_a") + class_b / 1000 * _price(
        pricing, "per_1k_class_b"
    )
    download = 0.0
    notes: list[str] = []
    for source_id, counts in by_source.items():
        source = locations.get(source_id) if source_id is not None else None
        if (
            source is None
            or source.provider_id == destination.provider_id
            or not costs.priced(source.pricing)
        ):
            continue
        source_currency = (source.pricing or {}).get("currency")
        if source_currency and currency and source_currency != currency:
            notes.append(
                f"Downloads from “{source.name}” are priced in {source_currency} and aren't included."
            )
            continue
        source_gb = unit_bytes(source.provider.pricing if source.provider is not None else None)
        download += counts["bytes"] / source_gb * _price(dict(source.pricing or {}), "per_gb_egress")
    days = pricing.get("minimum_storage_days")
    if isinstance(days, int) and days > 0:
        notes.append(f"Copies deleted within {days} days are charged as if kept that long.")
    return {"currency": currency, "upload": round(upload, 6), "download": round(download, 6),
            "requests": round(requests, 6), "requests_class_a": class_a, "requests_class_b": class_b,
            "one_time": round(upload + download + requests, 6),
            "storage_per_month": round(total / gb * _price(pricing, "per_gb_month"), 6),
            "estimated": True, "notice": COST_NOTICE, "notes": notes}  # fmt: skip


# --- running ------------------------------------------------------------------------------------------------------


def run(job_id: uuid.UUID, worker_id: str | None = None) -> str:
    """``storage.migration_run``."""
    return common.run(MIGRATION, job_id, process_item, worker_id=worker_id)


def _before_switch(db: Session, job: StorageMigrationJob, item: StorageJobItem) -> None:
    """A seam right before the reference switch (tests inject failures here)."""


def _dest_key(db: Session, adapter: StorageAdapter, root_id: uuid.UUID | None, wanted: str) -> str:
    """A key free on the destination: no object there and no library file using it."""
    taken: set[str] = set()
    if root_id is not None:
        stem = str(PurePosixPath(wanted).with_suffix(""))
        taken = set(db.scalars(select(AudioFile.relative_path).where(AudioFile.library_root_id == root_id,
                                                                     AudioFile.relative_path.startswith(stem, autoescape=True))))  # fmt: skip
    candidate = wanted
    for counter in range(2, 102):
        if candidate not in taken:
            try:
                adapter.head(candidate)
            except ObjectNotFound:
                return candidate
        candidate = common.numbered_key(wanted, counter)
    raise Conflict("No free name was found for this file on the destination.")


def process_item(db: Session, job: StorageMigrationJob, item: StorageJobItem) -> int:
    """Move one file (see the module docstring). Returns its size."""
    if item.asset_type == "video":
        return _move_video(db, job, item)
    audio = db.get(AudioFile, item.asset_id)
    if audio is None:
        raise ItemSkipped("The file was removed from the library.")
    root = db.get(LibraryRoot, audio.library_root_id)
    if (
        root is None
        or root.storage_location_id != item.source_location_id
        or audio.relative_path != item.source_key
    ):
        raise ItemSkipped("The file moved since the job was planned.")
    if audio.status != "present":
        raise ItemSkipped("The file is missing.")
    source = db.get(StorageLocation, item.source_location_id)
    if source is None:
        raise ItemSkipped("The file's location was deleted.")
    try:
        destination = common.check_destination(db, job)
    except Conflict as exc:
        raise PauseJob(exc.message) from None
    dest_adapter = registry.adapter_for(db, destination)
    dest_root = db.scalar(select(LibraryRoot).where(LibraryRoot.storage_location_id == destination.id))
    creator = db.get(User, job.created_by_id) if job.created_by_id else None

    promoted: MediaAssetLocation | None = None
    info: ObjectInfo
    digest: bytes | None
    replica = common.copy_row(db, "audio", audio.id, destination.id)
    if common.is_backup_copy(replica) or common.protection_holds(replica):
        # Phase 36: a backup (or another protected copy) there is never promoted, replaced or deleted by a move
        raise ItemSkipped(f"It has a protected backup copy on “{destination.name}”.")
    if replica is not None and replica.state == "present" and replica.verify_ok is not False:
        try:
            found = dest_adapter.head(replica.object_key)
        except ObjectNotFound:
            replica.state = "missing"
            db.commit()
        else:
            if found.size == audio.size_bytes:
                promoted, info, digest = replica, found, replica.checksum_sha256
    if promoted is None:
        dest_key = _dest_key(db, dest_adapter, dest_root.id if dest_root else None, item.source_key)
        item.dest_key = dest_key
        db.commit()
        result = objects.copy(db, source, item.source_key, destination, dest_key, verify_mode=cast(Verify, job.verify),
                              if_none_match=True)  # fmt: skip
        info, digest = result.info, result.sha256
        usage.count(destination.id, migration=info.size)
        db.commit()
    else:
        dest_key = promoted.object_key
    size = int(info.size)
    item.checksum_sha256 = digest
    item.state = "switching"
    old = {"root_id": audio.library_root_id, "key": audio.relative_path, "etag": audio.object_etag,
           "version": audio.object_version, "mtime": audio.mtime, "size": audio.size_bytes,
           "hash": audio.content_hash}  # fmt: skip
    try:
        _before_switch(db, job, item)
        new_root = routing.ensure_root(db, destination, actor=creator)
        stale = None if promoted is not None else common.copy_row(db, "audio", audio.id, destination.id)
        if stale is not None:
            db.delete(stale)
            db.flush()
        audio.library_root_id, audio.relative_path = new_root.id, dest_key
        audio.object_etag, audio.object_version = info.etag, info.version
        audio.mtime, audio.size_bytes = info.last_modified, size
        if digest is not None:
            audio.content_hash = digest
        if promoted is not None:
            promoted.state, promoted.job_item_id, promoted.preferred_for_streaming = "deleted", item.id, False
        old_copy = common.upsert_copy(
            db, "audio", audio.id, source.id, object_key=old["key"], role="secondary", state="present",
            preferred_for_streaming=False, size_bytes=old["size"], checksum_sha256=digest if digest else old["hash"],
            etag=old["etag"], object_version=old["version"], storage_class=None, verified_at=None, verify_ok=None,
            last_seen_at=utcnow(), job_item_id=item.id)  # fmt: skip
        item.dest_key = dest_key
        db.commit()
    except BaseException:
        db.rollback()
        if promoted is None:
            _remove_copy(db, destination, dest_key, size, reason="a migration step failed before the switch")
        raise
    _invalidate_cache(db, audio)
    try:
        _confirm_playback(db, destination, dest_key, size)
    except Exception as exc:
        _undo_switch(db, audio, old, old_copy, promoted, item)
        if promoted is None:
            _remove_copy(db, destination, dest_key, size, reason="the copy couldn't be read back")
        message = exc.message if isinstance(exc, StorageError) else type(exc).__name__
        raise ChecksumMismatch(f"The copy couldn't be read back for playback ({message}); the file stays where it "
                               "was.", location_id=destination.id) from None  # fmt: skip
    _copy_sidecar(db, source, str(old["key"]), destination, dest_key, delete=job.delete_source)
    if job.delete_source:
        _delete_source(db, job, source, str(old["key"]), old_copy, size, creator, item)
    db.commit()
    return size


# --- music videos (Phase 34) ----------------------------------------------------------------------------------------


def video_content_type(video: VideoFile) -> str:
    return f"video/{'webm' if video.container == 'webm' else 'mp4'}"


def copy_video(db: Session, video: VideoFile, destination: StorageLocation, key: str, *,
               verify: Verify = "checksum") -> objects.CopyResult:  # fmt: skip
    """Copy a video's file to ``destination`` under ``key`` and verify it: an upload from the videos folder, or a
    copy from the storage location holding it. The original is never touched."""
    if video.storage_location_id is None:
        from sonara.core.paths import safe_join
        from sonara.services.videos.service import videos_dir

        path = safe_join(videos_dir(), video.relative_path)
        if not path.is_file():
            raise ItemSkipped("The video file is missing from the videos folder.")
        return objects.put_file(db, destination, key, path, content_type=video_content_type(video),
                                if_none_match=True)  # fmt: skip
    source = db.get(StorageLocation, video.storage_location_id)
    if source is None:
        raise ItemSkipped("The video's storage location was deleted.")
    return objects.copy(
        db, source, video.relative_path, destination, key, verify_mode=verify, if_none_match=True
    )


def _move_video(db: Session, job: StorageMigrationJob, item: StorageJobItem) -> int:
    """Move a music video's file: copy and verify, switch the video file's location and key in one transaction,
    keep the old copy as a secondary copy (or delete it when the job deletes sources), and confirm it plays. A video
    in the videos folder moves only with “delete the old copies”: a second copy left in the folder would be added
    again by the videos folder scan."""
    video = db.get(VideoFile, item.asset_id)
    if video is None:
        raise ItemSkipped("The video file was removed.")
    if video.storage_location_id != item.source_location_id or video.relative_path != item.source_key:
        raise ItemSkipped("The video file moved since the job was planned.")
    if video.status != "present":
        raise ItemSkipped("The video file is missing.")
    if video.storage_location_id is None and not job.delete_source:
        raise ItemSkipped("It's in the videos folder: moving it would leave a second copy there that the videos scan "
                          "adds again. Copy it with a replication, or move it with “Delete the old copies”.")  # fmt: skip
    try:
        destination = common.check_destination(db, job)
    except Conflict as exc:
        raise PauseJob(exc.message) from None
    source = db.get(StorageLocation, video.storage_location_id) if video.storage_location_id else None
    dest_adapter = registry.adapter_for(db, destination)
    promoted: MediaAssetLocation | None = None
    replica = common.copy_row(db, "video", video.id, destination.id)
    info: ObjectInfo
    if replica is not None and replica.state == "present" and replica.verify_ok is not False:
        try:
            found = dest_adapter.head(replica.object_key)
        except ObjectNotFound:
            replica.state = "missing"
            db.commit()
        else:
            if found.size == video.size_bytes:
                promoted, info = replica, found
    if promoted is None:
        dest_key = common.free_key(dest_adapter, video.relative_path)
        item.dest_key = dest_key
        db.commit()
        result = copy_video(db, video, destination, dest_key, verify=cast(Verify, job.verify))
        info = result.info
        item.checksum_sha256 = result.sha256
        usage.count(destination.id, migration=info.size)
        db.commit()
    else:
        dest_key = promoted.object_key
    size = int(info.size)
    item.state = "switching"
    old_location, old_key, old_etag = video.storage_location_id, video.relative_path, video.object_etag
    old_copy: MediaAssetLocation | None = None
    try:
        _before_switch(db, job, item)
        video.storage_location_id, video.relative_path, video.object_etag = (
            destination.id,
            dest_key,
            info.etag,
        )
        if promoted is not None:
            promoted.state, promoted.job_item_id, promoted.preferred_for_streaming = "deleted", item.id, False
        if source is not None:
            old_copy = common.upsert_copy(
                db, "video", video.id, source.id, object_key=old_key, role="secondary", state="present",
                preferred_for_streaming=False, size_bytes=size, checksum_sha256=item.checksum_sha256,
                etag=old_etag, object_version=None, storage_class=None, verified_at=None, verify_ok=None,
                last_seen_at=utcnow(), job_item_id=item.id)  # fmt: skip
        item.dest_key = dest_key
        db.commit()
    except BaseException:
        db.rollback()
        if promoted is None:
            _remove_copy(db, destination, dest_key, size, reason="a migration step failed before the switch")
        raise
    _forget_video_cache(db, video)
    try:
        _confirm_playback(db, destination, dest_key, size)
    except Exception as exc:
        video.storage_location_id, video.relative_path, video.object_etag = old_location, old_key, old_etag
        if old_copy is not None:
            db.delete(old_copy)
        if promoted is not None:
            promoted.state, promoted.job_item_id = "present", None
        db.commit()
        if promoted is None:
            _remove_copy(db, destination, dest_key, size, reason="the copy couldn't be read back")
        message = exc.message if isinstance(exc, StorageError) else type(exc).__name__
        raise ChecksumMismatch(f"The copy couldn't be read back for playback ({message}); the video stays where it "
                               "was.", location_id=destination.id) from None  # fmt: skip
    if job.delete_source:
        creator = db.get(User, job.created_by_id) if job.created_by_id else None
        _delete_video_source(db, job, source, old_key, old_copy, size, creator, item)
    db.commit()
    return size


def _delete_video_source(db: Session, job: StorageMigrationJob, source: StorageLocation | None, key: str,
                         old_copy: MediaAssetLocation | None, size: int, actor: User | None,
                         item: StorageJobItem) -> None:  # fmt: skip
    """Delete a moved video's original (only with ``delete_source``, after the new copy is verified and plays)."""
    from sonara.services.vault import protection

    if source is None:
        from sonara.core.paths import safe_join
        from sonara.services import audit
        from sonara.services.videos.service import videos_dir

        path = safe_join(videos_dir(), key)
        operation = None
        if path.is_file():
            operation = _protect_source(db, job, item, actor, protection.file_media(path, type="video",
                                                                                     asset_id=str(item.asset_id)))  # fmt: skip
            if operation is None:
                return
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            item.error = (
                f"Moved, but the original in the videos folder couldn't be deleted ({type(exc).__name__})."
            )
            if operation is not None:
                protection.finish(db, operation.id, status="failed", error=type(exc).__name__)
            return
        audit.record(db, "storage.object.delete", actor=actor, target_type="video_file", target_id=item.asset_id,
                     details={"location": "videos folder", "key": key, "reason": f"Moved by the migration “{job.name}”"})  # fmt: skip
        if operation is not None:
            protection.finish(db, operation.id, status="completed")
        return
    if source.mode != "read_write":
        item.error = f"The original was kept: “{source.name}” is read-only."
        return
    operation = _protect_source(db, job, item, actor, protection.location_media(
        source.id, key, type="video", asset_id=item.asset_id, size=size,
        sha256=old_copy.checksum_sha256 if old_copy is not None else None,
        etag=old_copy.etag if old_copy is not None else None, relative_path=key, journal=_journal_of(job)))  # fmt: skip
    if operation is None:
        return
    try:
        objects.delete(db, source, key, actor=actor, reason=f"Moved by the migration “{job.name}”", allow_primary=True,
                       size=size)  # fmt: skip
    except ObjectNotFound:
        pass
    except StorageError as exc:
        item.error = f"Moved, but the original couldn't be deleted: {exc.message}"
        protection.finish(db, operation.id, status="failed", error=exc.message)
        return
    if old_copy is not None:
        db.delete(old_copy)
        db.flush()
    protection.finish(db, operation.id, status="completed")


def _forget_video_cache(db: Session, video: VideoFile) -> None:
    from sonara.services.storage import cache

    with contextlib.suppress(Exception):
        cache.invalidate(db, "video", video.id)


def _rollback_video(db: Session, job: StorageMigrationJob, item: StorageJobItem) -> None:
    """Put a moved video back on its original location (its old copy must still be recorded there)."""
    video = db.get(VideoFile, item.asset_id)
    old = db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.job_item_id == item.id,
                                                     MediaAssetLocation.location_id == item.source_location_id,
                                                     MediaAssetLocation.state == "present"))  # fmt: skip
    if video is None or old is None:
        item.error = "Not rolled back: the original copy is gone."
        return
    if video.storage_location_id != item.dest_location_id or video.relative_path != item.dest_key:
        item.error = "Not rolled back: the video moved again since."
        return
    source = db.get(StorageLocation, old.location_id)
    if source is None:
        item.error = "Not rolled back: the original location was removed."
        return
    try:
        info = registry.adapter_for(db, source).head(old.object_key)
    except StorageError as exc:
        item.error = f"Not rolled back: the original copy can't be read ({exc.message})."
        return
    marker = db.scalar(select(MediaAssetLocation).where(
        MediaAssetLocation.asset_type == "video", MediaAssetLocation.asset_id == video.id,
        MediaAssetLocation.location_id == item.dest_location_id, MediaAssetLocation.state == "deleted",
        MediaAssetLocation.job_item_id == item.id))  # fmt: skip
    dest_key, size = video.relative_path, video.size_bytes
    destination = db.get(StorageLocation, item.dest_location_id) if item.dest_location_id else None
    video.storage_location_id, video.relative_path, video.object_etag = (
        source.id,
        old.object_key,
        old.etag or info.etag,
    )
    db.delete(old)
    if marker is not None:
        marker.state, marker.job_item_id = "present", None
    item.state, item.finished_at = "rolled_back", utcnow()
    db.commit()
    _forget_video_cache(db, video)
    if marker is None and destination is not None:
        creator = db.get(User, job.created_by_id) if job.created_by_id else None
        try:
            objects.delete(db, destination, dest_key, actor=creator, reason=f"Rollback of the migration “{job.name}”",
                           size=size)  # fmt: skip
        except ObjectNotFound:
            pass
        except StorageError as exc:
            item.error = f"Rolled back; the copy on “{destination.name}” couldn't be deleted ({exc.message})."


def _confirm_playback(db: Session, destination: StorageLocation, key: str, size: int) -> None:
    reader = registry.adapter_for(db, destination, foreground=True)
    info = reader.head(key)
    if info.size != size:
        raise ChecksumMismatch("The size changed.", location_id=destination.id)
    if size:
        data = reader.read_range(key, 0, min(PLAYBACK_PROBE_BYTES, size) - 1)
        if len(data) != min(PLAYBACK_PROBE_BYTES, size):
            raise ChecksumMismatch("A ranged read returned the wrong length.", location_id=destination.id)


def _undo_switch(db: Session, audio: AudioFile, old: dict[str, Any], old_copy: MediaAssetLocation,
                 promoted: MediaAssetLocation | None, item: StorageJobItem) -> None:  # fmt: skip
    audio.library_root_id, audio.relative_path = old["root_id"], old["key"]
    audio.object_etag, audio.object_version = old["etag"], old["version"]
    audio.mtime, audio.size_bytes, audio.content_hash = old["mtime"], old["size"], old["hash"]
    db.delete(old_copy)
    if promoted is not None:
        promoted.state, promoted.job_item_id = "present", None
    db.commit()
    _invalidate_cache(db, audio)


def _remove_copy(db: Session, location: StorageLocation, key: str, size: int, *, reason: str) -> None:
    """Delete a copy Sonara just made that nothing refers to (never a primary)."""
    try:
        objects.delete(
            db, location, key, actor=None, reason=f"Removed a copy nothing uses: {reason}.", size=size
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("an unused migration copy couldn't be removed",
                       extra={"location_id": str(location.id), "key": key}, exc_info=True)  # fmt: skip


def _delete_source(db: Session, job: StorageMigrationJob, source: StorageLocation, key: str,
                   old_copy: MediaAssetLocation, size: int, actor: User | None, item: StorageJobItem) -> None:  # fmt: skip
    """Step 6: only when the job deletes sources, the destination is verified (it is, by now) and the source is
    read-write. Failures leave the file where it was (noted on the item)."""
    root = db.scalar(select(LibraryRoot).where(LibraryRoot.storage_location_id == source.id))
    if source.mode != "read_write" or (root is not None and root.read_only):
        item.error = f"The original was kept: “{source.name}” is read-only."
        return
    from sonara.services.vault import protection

    operation = _protect_source(db, job, item, actor, protection.location_media(
        source.id, key, type="audio", asset_id=item.asset_id, size=size, sha256=old_copy.checksum_sha256,
        etag=old_copy.etag, root_id=root.id if root is not None else None, relative_path=key,
        journal=_journal_of(job)))  # fmt: skip
    if operation is None:
        return
    try:
        objects.delete(db, source, key, actor=actor, reason=f"Moved by the migration “{job.name}”", allow_primary=True,
                       size=size)  # fmt: skip
    except ObjectNotFound:
        pass
    except StorageError as exc:
        item.error = f"Moved, but the original couldn't be deleted: {exc.message}"
        protection.finish(db, operation.id, status="failed", error=exc.message)
        return
    db.delete(old_copy)
    db.flush()
    protection.finish(db, operation.id, status="completed")


def _journal_of(job: StorageMigrationJob) -> dict[str, Any] | None:
    """A Sonara Migration's move: where the protected original is journaled (rollback brings it back from Vault)."""
    origin = job.origin or {}
    if not origin.get("migration_job_id"):
        return None
    return {"migration_job_id": str(origin["migration_job_id"]), "storage_job_id": str(job.id)}


def _protect_source(db: Session, job: StorageMigrationJob, item: StorageJobItem, actor: User | None,
                    media: dict[str, Any]) -> Any:  # fmt: skip
    """Sonara Vault keeps the original's bytes before it is deleted (``storage.delete_source``). None: it couldn't,
    so the original stays (noted on the item)."""
    from sonara.core.errors import ProtectionBlocked
    from sonara.services.vault import protection

    try:
        return protection.guard(db, "storage.delete_source", actor_id=actor.id if actor else None,
                                origin=protection.current_origin(), media=[media],
                                summary=f"Deleting an original moved by “{job.name}”")  # fmt: skip
    except ProtectionBlocked as exc:
        item.error = (
            f"Moved, but the original was kept: Sonara Vault couldn't protect it first ({exc.message})"
        )
        return None


def _copy_sidecar(db: Session, source: StorageLocation, key: str, destination: StorageLocation, dest_key: str,
                  *, delete: bool) -> None:  # fmt: skip
    """Lyrics sidecars travel with their audio (best effort; lyrics are in the database too)."""
    src_key = str(PurePosixPath(key).with_suffix(".lrc"))
    target = str(PurePosixPath(dest_key).with_suffix(".lrc"))
    if src_key == key:
        return
    with common.suppress_storage_errors("sidecar", key=src_key):
        src = registry.adapter_for(db, source)
        try:
            src.head(src_key)
        except ObjectNotFound:
            return
        try:
            registry.adapter_for(db, destination).head(target)
        except ObjectNotFound:
            objects.copy(db, source, src_key, destination, target, if_none_match=True)
        else:
            return
        if delete and source.mode == "read_write":
            src.delete(src_key)
        db.commit()


def _invalidate_cache(db: Session, audio: AudioFile) -> None:
    """The primary moved with the same bytes: a cached copy follows it (``cache.repoint``), so it keeps playing and
    the old location can be deleted; it's dropped when the new primary is on this server."""
    from sonara.services.storage import cache

    try:
        cache.repoint(db, audio)
    except Exception:
        logger.warning(
            "cached copy not repointed; dropping it", extra={"audio_file_id": str(audio.id)}, exc_info=True
        )
        with contextlib.suppress(Exception):
            cache.invalidate(db, "audio", audio.id)


# --- rollback -----------------------------------------------------------------------------------------------------


def rollbackable(db: Session, job: StorageMigrationJob) -> int:
    """Done files whose original copy is still recorded as present."""
    return len(list(db.scalars(select(StorageJobItem.id).join(
        MediaAssetLocation, MediaAssetLocation.job_item_id == StorageJobItem.id).where(
        StorageJobItem.migration_job_id == job.id, StorageJobItem.state == "done",
        MediaAssetLocation.state == "present", MediaAssetLocation.location_id == StorageJobItem.source_location_id))))  # fmt: skip


def rollback(
    db: Session, job: StorageMigrationJob, *, actor: User | None, ip: str | None = None
) -> StorageMigrationJob:
    """Put done files back where they were, for those whose original copy is still there."""
    if job.state not in ("completed", "completed_with_errors", "failed", "cancelled", "paused"):
        raise Conflict(f"A migration can be rolled back once it's finished, paused or cancelled (it's "
                       f"{job.state.replace('_', ' ')}).")  # fmt: skip
    if not rollbackable(db, job):
        raise Conflict(
            "Nothing can be rolled back: the original copies were deleted or the files moved again."
        )
    db.execute(update(StorageJobItem).where(StorageJobItem.migration_job_id == job.id,
                                            StorageJobItem.state == "pending")
               .values(state="skipped", error="Not done: the migration was rolled back."))  # fmt: skip
    job.state, job.worker_id, job.heartbeat_at, job.finished_at = "rolling_back", None, None, None
    db.flush()
    common._audit(db, job, "rollback", actor, ip)
    common._enqueue_run(db, job)
    return job


def run_rollback(job_id: uuid.UUID, worker_id: str | None = None) -> str:
    """``storage.migration_rollback``: each done item in its own transaction."""
    worker = worker_id or common.worker_name()
    with session_scope() as db:
        if not common.claim(db, MIGRATION, job_id, worker, state="rolling_back"):
            return "skipped"
        item_ids = list(db.scalars(select(StorageJobItem.id).where(StorageJobItem.migration_job_id == job_id,
                                                                   StorageJobItem.state == "done")
                                   .order_by(StorageJobItem.id)))  # fmt: skip
    for item_id in item_ids:
        with common.Heartbeat(MIGRATION, job_id, worker):
            try:
                _rollback_item(job_id, item_id)
            except Exception:
                logger.exception(
                    "rollback of a file failed", extra={"job_id": str(job_id), "item_id": str(item_id)}
                )
                with session_scope() as db:
                    item = db.get(StorageJobItem, item_id)
                    if item is not None:
                        item.error = "Couldn't be rolled back (unexpected error)."
    with session_scope() as db:
        job = db.scalar(select(StorageMigrationJob).where(StorageMigrationJob.id == job_id).with_for_update())
        if job is None or job.state != "rolling_back":
            return "gone" if job is None else str(job.state)
        common.finish(db, job)
        return str(job.state)


def _rollback_item(job_id: uuid.UUID, item_id: uuid.UUID) -> None:
    with session_scope() as db:
        job = db.get(StorageMigrationJob, job_id)
        item = db.get(StorageJobItem, item_id)
        if job is None or item is None or item.state != "done":
            return
        if item.asset_type == "video":
            _rollback_video(db, job, item)
            return
        audio = db.get(AudioFile, item.asset_id)
        old = db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.job_item_id == item.id,
                                                         MediaAssetLocation.location_id == item.source_location_id,
                                                         MediaAssetLocation.state == "present"))  # fmt: skip
        if audio is None or old is None:
            item.error = "Not rolled back: the original copy is gone."
            return
        root = db.get(LibraryRoot, audio.library_root_id)
        if (
            root is None
            or root.storage_location_id != item.dest_location_id
            or audio.relative_path != item.dest_key
        ):
            item.error = "Not rolled back: the file moved again since."
            return
        source = db.get(StorageLocation, old.location_id)
        source_root = db.scalar(select(LibraryRoot).where(LibraryRoot.storage_location_id == old.location_id))
        if source is None or source_root is None:
            item.error = "Not rolled back: the original library was removed."
            return
        try:
            info = registry.adapter_for(db, source).head(old.object_key)
        except StorageError as exc:
            item.error = f"Not rolled back: the original copy can't be read ({exc.message})."
            return
        if old.size_bytes is not None and info.size != old.size_bytes:
            item.error = "Not rolled back: the original copy changed."
            return
        destination = db.get(StorageLocation, item.dest_location_id) if item.dest_location_id else None
        marker = db.scalar(select(MediaAssetLocation).where(
            MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
            MediaAssetLocation.location_id == item.dest_location_id, MediaAssetLocation.state == "deleted",
            MediaAssetLocation.job_item_id == item.id))  # fmt: skip
        dest_key, size = audio.relative_path, audio.size_bytes
        audio.library_root_id, audio.relative_path = source_root.id, old.object_key
        audio.object_etag, audio.object_version = old.etag or info.etag, old.object_version or info.version
        audio.mtime, audio.size_bytes = info.last_modified, info.size
        db.delete(old)
        if marker is not None:
            marker.state, marker.job_item_id = (
                "present",
                None,
            )  # it was a replica before the migration used it
        item.state, item.finished_at = "rolled_back", utcnow()
        db.commit()
        _invalidate_cache(db, audio)
        if marker is None and destination is not None:
            creator = db.get(User, job.created_by_id) if job.created_by_id else None
            try:
                objects.delete(db, destination, dest_key, actor=creator, reason=f"Rollback of the migration “{job.name}”",
                               size=size)  # fmt: skip
            except ObjectNotFound:
                pass
            except StorageError as exc:
                item.error = (
                    f"Rolled back; the copy on “{destination.name}” couldn't be deleted ({exc.message})."
                )


__all__ = [
    "Candidates",
    "candidates_for",
    "copy_video",
    "create",
    "estimate",
    "estimate_cost",
    "has_identical",
    "plan",
    "process_item",
    "rollback",
    "run",
    "run_rollback",
]
