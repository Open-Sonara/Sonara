"""Scheduled rules (tiering and scheduled replication), rule previews and "run now" (contract §9, spec §50.9).

A ``migrate`` rule with a schedule (hourly, daily, weekly) moves the files that match its conditions to its location
(a migration job, ``trigger=rule``, ``delete_source`` from the rule's options, default false); a scheduled
``replicate`` rule copies them there. Files already there are left out. Candidates are taken least recently played
first and, when the destination's free space is known, only as many as fit. Moving between tiers never changes a
recording's id. A rule with a job still running doesn't start another.

A run takes at most :data:`MAX_RULE_ITEMS` files; when more match, the job's estimate says ``more`` and, once it has
finished with files done, the next batch starts at once (``common._next_batch``), so a large library is worked
through in one go instead of one batch per schedule. ``video`` rules (Phase 34) work on music video files (newest
first; they have no conditions).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    MusicVideo,
    StorageLocation,
    StorageMigrationJob,
    StorageReplicationJob,
    StorageRoutingRule,
    User,
    VideoFile,
)
from sonara.services.storage import routing
from sonara.services.storage.jobs import common

logger = logging.getLogger("sonara.storage.tiering")

MAX_RULE_ITEMS = 10_000
BATCH = 1000
SAMPLE = 10


def _base_ids(db: Session, rule: StorageRoutingRule, destination: StorageLocation | None) -> list[uuid.UUID]:
    """Present audio files of the rule's content type that aren't on its location yet."""
    if rule.content_type not in ("audio", "lossless"):
        return []
    stmt = select(AudioFile.id).where(AudioFile.status == "present")
    if rule.content_type == "lossless":
        stmt = stmt.where(AudioFile.lossless.is_(True))
    if destination is not None and rule.action != "place":
        on_destination = select(LibraryRoot.id).where(LibraryRoot.storage_location_id == destination.id)
        stmt = stmt.where(AudioFile.library_root_id.not_in(on_destination))
        if rule.action == "replicate":
            copies = select(MediaAssetLocation.asset_id).where(
                MediaAssetLocation.asset_type == "audio", MediaAssetLocation.location_id == destination.id,
                MediaAssetLocation.state.in_(("present", "archived", "restoring", "copying")))  # fmt: skip
            stmt = stmt.where(AudioFile.id.not_in(copies))
    return list(db.scalars(stmt.order_by(AudioFile.id)))


def matching_videos(db: Session, rule: StorageRoutingRule) -> list[VideoFile]:
    """Present video files not on a ``video`` rule's location yet (nor copied there, for replicate rules), newest
    first."""
    destination = db.get(StorageLocation, rule.location_id)
    stmt = select(VideoFile).where(VideoFile.status == "present")
    if destination is not None:
        stmt = stmt.where(VideoFile.storage_location_id.is_distinct_from(destination.id))
        if rule.action == "replicate":
            copies = select(MediaAssetLocation.asset_id).where(
                MediaAssetLocation.asset_type == "video", MediaAssetLocation.location_id == destination.id,
                MediaAssetLocation.state.in_(("present", "archived", "restoring", "copying")),
                MediaAssetLocation.verify_ok.is_not(False))  # fmt: skip
            stmt = stmt.where(VideoFile.id.not_in(copies))
    return list(db.scalars(stmt.order_by(VideoFile.created_at.desc(), VideoFile.id)))


def _video_place(
    places: dict[uuid.UUID, StorageLocation], location_id: uuid.UUID | None
) -> dict[str, Any] | None:
    if location_id is None:
        return {"id": None, "name": "Videos folder"}
    return common.location_brief(places.get(location_id))


def matching(db: Session, rule: StorageRoutingRule, *, limit: int | None = None
             ) -> list[tuple[AudioFile, routing.RouteContext]]:  # fmt: skip
    """Files a rule's conditions select (with their contexts), least recently played first."""
    destination = db.get(StorageLocation, rule.location_id)
    ids = _base_ids(db, rule, destination)
    wanted = routing.fields_in(rule.conditions) | {"last_played_at", "added_at"}
    evaluator = routing.Evaluator(db)
    found: list[tuple[AudioFile, routing.RouteContext]] = []
    for start in range(0, len(ids), BATCH):
        audios = list(db.scalars(select(AudioFile).where(AudioFile.id.in_(ids[start : start + BATCH]))))
        contexts = routing.contexts_for(db, audios, fields=wanted)
        for audio in audios:
            ctx = contexts[audio.id]
            if evaluator.matches(rule.conditions, ctx, destination=destination):
                found.append((audio, ctx))
    epoch = datetime.min.replace(tzinfo=utcnow().tzinfo)
    found.sort(key=lambda pair: (pair[1].last_played_at or epoch, pair[1].added_at or epoch, pair[0].id))
    return found[:limit] if limit is not None else found


def candidates(db: Session, rule: StorageRoutingRule) -> list[uuid.UUID]:
    """What a run of a ``migrate`` or ``replicate`` rule works on: matching files not on its location yet, least
    recently played first, as many as fit in the destination's known free space (at most :data:`MAX_RULE_ITEMS` per
    run). Audio file ids, or video file ids for a ``video`` rule."""
    found = rule_candidates(db, rule)
    return list(found.video if rule.content_type == "video" else found.audio)


def rule_candidates(db: Session, rule: StorageRoutingRule) -> Any:
    """:func:`candidates` as ``migration.Candidates``, with ``more`` when the run stopped at its cap."""
    from sonara.services.storage.jobs.migration import Candidates

    destination = db.get(StorageLocation, rule.location_id)
    room = routing.free_bytes(db, destination) if destination is not None else None
    found: list[tuple[uuid.UUID, int]]
    if rule.content_type == "video":
        found = [(v.id, int(v.size_bytes or 0)) for v in matching_videos(db, rule)]
    else:
        found = [(a.id, int(a.size_bytes or 0)) for a, _ctx in matching(db, rule)]
    out: list[uuid.UUID] = []
    used = 0
    more = False
    for asset_id, size in found:
        if room is not None and used + size > room:
            continue
        if len(out) >= MAX_RULE_ITEMS:
            more = True
            break
        out.append(asset_id)
        used += size
    if rule.content_type == "video":
        return Candidates(video=out, more=more)
    return Candidates(audio=out, more=more)


def preview(db: Session, rule: StorageRoutingRule) -> dict[str, Any]:
    """``POST /storage/rules/preview``: how many existing files a rule matches now, their size and a sample. For
    ``place`` rules (which only apply to new files) it shows which existing files would have matched."""
    if rule.content_type == "video" and rule.action != "place":
        videos = matching_videos(db, rule)
        titles: dict[uuid.UUID | None, str] = dict(db.execute(select(MusicVideo.id, MusicVideo.title).where(
            MusicVideo.id.in_([v.video_id for v in videos[:SAMPLE] if v.video_id]))).all())  # fmt: skip
        places = {loc.id: loc for loc in db.scalars(select(StorageLocation))}
        return {"matches": len(videos), "bytes": sum(int(v.size_bytes or 0) for v in videos),
                "sample": [{"track": {"id": str(v.id), "title": titles.get(v.video_id) or v.relative_path,
                                      "artists": []},
                            "from": _video_place(places, v.storage_location_id)}
                           for v in videos[:SAMPLE]]}  # fmt: skip
    found = matching(db, rule)
    roots = {r.id: r.storage_location_id for r in db.scalars(select(LibraryRoot))}
    locations = {loc.id: loc for loc in db.scalars(select(StorageLocation))}
    briefs = common.track_briefs(db, [a.track_id for a, _ in found[:SAMPLE]])
    return {
        "matches": len(found),
        "bytes": sum(int(a.size_bytes or 0) for a, _ in found),
        "sample": [{"track": briefs.get(a.track_id) if a.track_id else None,
                    "from": common.location_brief(locations.get(roots.get(a.library_root_id)))}  # type: ignore[arg-type]
                   for a, _ in found[:SAMPLE]],
    }  # fmt: skip


def _active_job(db: Session, rule: StorageRoutingRule) -> StorageMigrationJob | StorageReplicationJob | None:
    model: Any = StorageMigrationJob if rule.action == "migrate" else StorageReplicationJob
    found: StorageMigrationJob | StorageReplicationJob | None = db.scalar(
        select(model).where(model.rule_id == rule.id, model.state.in_(common.ACTIVE_STATES), model.trigger == "rule")
        .limit(1))  # fmt: skip
    return found


def _combined(rule: StorageRoutingRule) -> dict[str, Any] | None:
    parts: list[dict[str, Any]] = []
    if rule.content_type == "lossless":
        parts.append({"field": "lossless", "op": "eq", "value": True})
    if rule.conditions:
        parts.append(rule.conditions)
    return {"all": parts} if parts else None


def run_rule(db: Session, rule: StorageRoutingRule, *, actor: User | None = None, manual: bool = False,
             continuation: bool = False) -> StorageMigrationJob | StorageReplicationJob | None:  # fmt: skip
    """Start a rule's job. ``manual`` (``POST /storage/rules/{id}/run``): the job is estimated in the background and
    returned; scheduled runs (and ``continuation``, the next batch of a run that stopped at its cap) resolve their
    files first and make no job when nothing matches."""
    from sonara.services.storage.jobs import migration, replication

    if rule.action == "place":
        raise Conflict("Placement rules apply to new files as they arrive; there's nothing to run.")
    if not rule.enabled:
        raise Conflict("This rule is turned off.")
    if _active_job(db, rule) is not None:
        if manual:
            raise Conflict("This rule's last job is still running.")
        return None
    destination = db.get(StorageLocation, rule.location_id)
    if destination is None or not destination.enabled or destination.mode != "read_write":
        if manual:
            raise Conflict("The rule's location is disabled or read-only.")
        return None
    from sonara.services.storage import costs

    if not manual and not costs.background_allowed(db, destination):
        return None  # a cost or traffic limit restricts background work there; the next scheduled run tries again
    options = rule.options or {}
    verify: Literal["checksum", "size"] = (
        options["verify"] if options.get("verify") in ("checksum", "size") else "checksum"
    )
    selection: dict[str, Any] = {"kind": "all", "ids": [], "filters": _combined(rule), "all_files": False}
    if rule.content_type == "video":
        selection = {"kind": "all", "ids": [], "filters": None, "all_files": False, "media": ["video"]}
    found = None if manual else rule_candidates(db, rule)
    rule.last_run_at = utcnow()
    if found is not None and not found.audio and not found.video:
        db.flush()
        return None
    name = f"{rule.name}"[:200]
    job: StorageMigrationJob | StorageReplicationJob
    if rule.action == "migrate":
        job = migration.create(db, selection=selection, destination=destination, actor=actor, name=name,
                               delete_source=bool(options.get("delete_source")), verify=verify, trigger="rule",
                               rule=rule, candidates=found)  # fmt: skip
    else:
        job = replication.create(db, selection=selection, destination=destination, actor=actor,
                                 role=cast(Literal["secondary", "backup", "replica"], rule.role or "replica"), name=name, verify=verify, trigger="rule", rule=rule,
                                 candidates=found)  # fmt: skip
    db.flush()
    return job


def run_due() -> int:
    """Scheduled ``migrate`` and ``replicate`` rules whose time has come, each in its own transaction."""
    now = utcnow()
    with session_scope() as db:
        due = [r.id for r in db.scalars(select(StorageRoutingRule).where(
            StorageRoutingRule.enabled.is_(True), StorageRoutingRule.action.in_(("migrate", "replicate")),
            StorageRoutingRule.schedule.in_(("hourly", "daily", "weekly"))))
            if r.last_run_at is None or r.last_run_at + (routing.schedule_interval(r.schedule) or now - now) <= now]  # fmt: skip
    started = 0
    for rule_id in due:
        try:
            with session_scope() as db:
                rule = db.get(StorageRoutingRule, rule_id)
                if rule is not None and run_rule(db, rule) is not None:
                    started += 1
        except Exception:
            logger.exception("storage rule run failed", extra={"rule_id": str(rule_id)})
    return started


__all__ = ["candidates", "matching", "matching_videos", "preview", "rule_candidates", "run_due", "run_rule"]
