"""Source subscriptions: monitored playlists/channels mirrored into source-managed playlists.

Each sync enumerates the source (metadata only), detects added / removed / reordered items, matches new
items against the library, optionally acquires missing ones from authorized sources, and rewrites the
source-managed playlist to mirror the source order. All state lives in PostgreSQL, so syncs survive
restarts and an item is never acquired twice (the acquisition manager deduplicates by source key).
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.ids import uuid7
from sonara.core.ordering import keys_after
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import (
    DownloadJob,
    Playlist,
    PlaylistEntry,
    ScheduledTask,
    SourceSubscription,
    SourceSyncRun,
    SubscriptionEntry,
    User,
)
from sonara.providers.acquisition import registry
from sonara.providers.acquisition.base import AcquisitionError, InvalidSource, MediaInfo
from sonara.providers.acquisition.youtube import guess_artist_title, parse_source
from sonara.services import acquisition, matching
from sonara.services import playlists as playlist_service
from sonara.services.imports.service import thresholds
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

TASK_NAME = "subscriptions.sync"
INTERVALS = {
    "hourly": 3600,
    "every_6_hours": 6 * 3600,
    "every_12_hours": 12 * 3600,
    "daily": 24 * 3600,
    "weekly": 7 * 24 * 3600,
}
STALE_AFTER = timedelta(minutes=15)
_UNAVAILABLE_TITLES = {"[private video]", "[deleted video]", "[unavailable video]"}
_PARKED = "~sub"


# --- CRUD ------------------------------------------------------------------------------------------------------


def _validate_schedule(schedule: str, cron: str | None) -> str | None:
    if schedule == "custom":
        from croniter import croniter

        if not cron or not croniter.is_valid(cron):
            raise ValidationFailed({"cron": ["enter a valid cron expression, e.g. '0 */6 * * *'"]})
        return cron.strip()
    if schedule not in INTERVALS and schedule != "manual":
        raise ValidationFailed({"schedule": ["unknown schedule"]})
    return None


def _check_acquisition_permission(user: User, acquisition_mode: str) -> None:
    if acquisition_mode != "none" and not user.has_permission("acquisition.request"):
        raise Forbidden("You need permission to request acquisitions to enable automatic downloads.")


def schedule_task(db: Session, sub: SourceSubscription) -> None:
    """Create/update/remove the durable scheduled task that triggers this subscription."""
    task = db.scalar(
        select(ScheduledTask).where(ScheduledTask.task_name == TASK_NAME, ScheduledTask.entity_id == sub.id)
    )
    active = sub.enabled and sub.mode == "sync" and sub.schedule != "manual"
    if not active:
        if task is not None:
            db.delete(task)
            db.flush()
        return
    interval = INTERVALS.get(sub.schedule)
    if task is None:
        task = ScheduledTask(task_name=TASK_NAME, entity_id=sub.id, next_run_at=utcnow())
        db.add(task)
    task.interval_seconds = interval
    task.cron = sub.cron if sub.schedule == "custom" else None
    task.enabled = True
    from sonara.services.scheduling import next_run

    task.next_run_at = next_run(task, utcnow())
    db.flush()


def next_run_at(db: Session, sub: SourceSubscription) -> object:
    return db.scalar(
        select(ScheduledTask.next_run_at).where(
            ScheduledTask.task_name == TASK_NAME, ScheduledTask.entity_id == sub.id
        )
    )


def list_subscriptions(db: Session, user: User) -> list[SourceSubscription]:
    return list(
        db.scalars(
            select(SourceSubscription)
            .where(SourceSubscription.owner_id == user.id)
            .order_by(SourceSubscription.name)
        )
    )


def get(db: Session, user: User, sub_id: uuid.UUID) -> SourceSubscription:
    sub = db.get(SourceSubscription, sub_id)
    if sub is None or sub.owner_id != user.id:
        raise NotFound("Subscription not found.")
    return sub


def create(
    db: Session,
    user: User,
    *,
    url: str,
    name: str | None,
    mode: str,
    acquisition_mode: str,
    schedule: str,
    cron: str | None,
    removal_policy: str,
    min_duration_s: int | None,
    max_duration_s: int | None,
    max_entries: int,
    authorize_source: bool = False,
    ip_address: str | None = None,
) -> SourceSubscription:
    try:
        ref = parse_source(url, prefer="playlist")
    except InvalidSource as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    if ref.kind not in ("playlist", "channel"):
        raise ValidationFailed({"url": ["subscribe to a playlist or channel, not a single video"]})
    if mode == "metadata_only":
        acquisition_mode = "none"
    _check_acquisition_permission(user, acquisition_mode)
    if authorize_source and not user.has_permission("acquisition.manage"):
        raise Forbidden("Only administrators can authorize sources for downloads.")
    cron = _validate_schedule(schedule, cron)
    if min_duration_s and max_duration_s and min_duration_s >= max_duration_s:
        raise ValidationFailed({"max_duration_s": ["must be greater than the minimum duration"]})
    existing = db.scalar(
        select(SourceSubscription.id).where(
            SourceSubscription.owner_id == user.id,
            SourceSubscription.provider == ref.provider,
            SourceSubscription.source_kind == ref.kind,
            SourceSubscription.source_id == ref.id,
        )
    )
    if existing:
        raise Conflict(
            "You are already subscribed to this source.", details={"subscription_id": str(existing)}
        )
    display = (name or "").strip()[:200] or f"YouTube {ref.kind} {ref.id}"
    playlist = playlist_service.create_playlist(
        db, user, name=display, description="Synchronized from a YouTube source."
    )
    playlist.kind = "source_managed"
    sub = SourceSubscription(
        owner_id=user.id, name=display, provider=ref.provider, source_kind=ref.kind, source_id=ref.id,
        source_url=ref.canonical_url, mode=mode, acquisition_mode=acquisition_mode, schedule=schedule, cron=cron,
        playlist_id=playlist.id, removal_policy=removal_policy, min_duration_s=min_duration_s,
        max_duration_s=max_duration_s, max_entries=max_entries,
    )  # fmt: skip
    db.add(sub)
    db.flush()
    if authorize_source:
        # One step for the common case: subscribe and allow downloads from this playlist/channel.
        acquisition.grant_source(
            db, user, url=ref.canonical_url, scope_type=ref.kind, label=display,
            notes="Authorized when subscribing.", ip=ip_address,
        )  # fmt: skip
    schedule_task(db, sub)
    request_sync(db, sub, trigger="created")
    return sub


def update_subscription(
    db: Session, user: User, sub: SourceSubscription, fields: dict[str, object]
) -> SourceSubscription:
    if "acquisition_mode" in fields:
        _check_acquisition_permission(user, str(fields["acquisition_mode"]))
    for key in ("name", "mode", "acquisition_mode", "schedule", "cron", "enabled", "removal_policy",
                "min_duration_s", "max_duration_s", "max_entries"):  # fmt: skip
        if key in fields:
            setattr(sub, key, fields[key])
    if sub.mode == "metadata_only":
        sub.acquisition_mode = "none"
    sub.cron = _validate_schedule(sub.schedule, sub.cron)
    if "name" in fields and sub.playlist_id:
        playlist = db.get(Playlist, sub.playlist_id)
        if playlist is not None:
            playlist.name = sub.name
    db.flush()
    schedule_task(db, sub)
    return sub


def delete_subscription(db: Session, sub: SourceSubscription, *, keep_playlist: bool) -> None:
    db.execute(
        delete(ScheduledTask).where(ScheduledTask.task_name == TASK_NAME, ScheduledTask.entity_id == sub.id)
    )
    playlist = db.get(Playlist, sub.playlist_id) if sub.playlist_id else None
    if playlist is not None:
        if keep_playlist:
            playlist.kind = "custom"  # becomes an ordinary, editable playlist
        else:
            db.delete(playlist)
    db.delete(sub)
    db.flush()


# --- sync runs --------------------------------------------------------------------------------------------------


def request_sync(
    db: Session, sub: SourceSubscription, *, trigger: str, enqueue: bool = True
) -> tuple[SourceSyncRun, bool]:
    active = db.scalar(
        select(SourceSyncRun).where(
            SourceSyncRun.subscription_id == sub.id, SourceSyncRun.state.in_(("queued", "running"))
        )
    )
    if active is not None:
        return active, False
    run_id = uuid7()
    db.execute(
        insert(SourceSyncRun)
        .values(id=run_id, subscription_id=sub.id, trigger=trigger, heartbeat_at=utcnow())
        .on_conflict_do_nothing()
    )
    run = db.get(SourceSyncRun, run_id)
    if run is None:
        run = db.scalar(
            select(SourceSyncRun).where(
                SourceSyncRun.subscription_id == sub.id, SourceSyncRun.state.in_(("queued", "running"))
            )
        )
        assert run is not None
        return run, False
    if enqueue:
        dispatch.enqueue_after_commit(db, "subscriptions.sync", queue="default", run_id=str(run.id))
    return run, True


def history(db: Session, sub: SourceSubscription, *, limit: int = 50) -> list[SourceSyncRun]:
    return list(
        db.scalars(
            select(SourceSyncRun)
            .where(SourceSyncRun.subscription_id == sub.id)
            .order_by(SourceSyncRun.created_at.desc())
            .limit(limit)
        )
    )


def entries(db: Session, sub: SourceSubscription, *, status: str | None) -> list[SubscriptionEntry]:
    refresh_acquisitions(db, sub)
    stmt = select(SubscriptionEntry).where(SubscriptionEntry.subscription_id == sub.id)
    if status:
        stmt = stmt.where(SubscriptionEntry.status == status)
    return list(
        db.scalars(stmt.order_by(SubscriptionEntry.removed_at.is_not(None), SubscriptionEntry.position))
    )


def status_counts(db: Session, sub: SourceSubscription) -> dict[str, int]:
    return {
        s: int(n)
        for s, n in db.execute(
            select(SubscriptionEntry.status, func.count())
            .where(SubscriptionEntry.subscription_id == sub.id)
            .group_by(SubscriptionEntry.status)
        )
    }


def _is_unavailable(media: MediaInfo) -> bool:
    return media.availability in ("private", "needs_auth", "subscriber_only", "premium_only") or (
        media.title.strip().lower() in _UNAVAILABLE_TITLES
    )


def _metadata(media: MediaInfo) -> tuple[str, list[str]]:
    if media.track and media.artist:
        return media.track, [media.artist.split(",")[0].strip()]
    artist, title = guess_artist_title(media.title, media.uploader)
    return title, [artist] if artist else []


def refresh_acquisitions(db: Session, sub: SourceSubscription) -> bool:
    """Reflect download job outcomes on entries. Returns True when a playlist rebuild is needed."""
    changed = False
    rows = db.execute(
        select(SubscriptionEntry, DownloadJob)
        .join(DownloadJob, DownloadJob.id == SubscriptionEntry.download_job_id)
        .where(
            SubscriptionEntry.subscription_id == sub.id,
            SubscriptionEntry.status.in_(("acquiring", "awaiting_approval")),
        )
    ).all()
    for entry, job in rows:
        if job.state in ("completed", "skipped") and job.result_track_id:
            entry.status, entry.track_id, entry.message = "matched", job.result_track_id, None
            changed = True
        elif job.state == "failed":
            entry.status = "unavailable" if job.failure_kind == "unavailable" else "failed"
            entry.message = job.message
        elif job.state == "cancelled":
            entry.status, entry.message = "unmatched", "Download was cancelled."
        elif job.state == "awaiting_approval":
            entry.status = "awaiting_approval"
        elif job.state in ("queued", "resolving", "downloading", "verifying", "importing"):
            entry.status = "acquiring"
    db.flush()
    return changed


def run_sync(run_id: uuid.UUID) -> str:
    session_factory = get_sessionmaker()
    with session_factory() as db:
        claimed = db.execute(
            update(SourceSyncRun)
            .where(SourceSyncRun.id == run_id, SourceSyncRun.state == "queued")
            .values(state="running", started_at=utcnow(), heartbeat_at=utcnow())
            .returning(SourceSyncRun.subscription_id)
        ).first()
        db.commit()
        if claimed is None:
            return "skipped"
        sub = db.get(SourceSubscription, claimed[0])
        run = db.get(SourceSyncRun, run_id)
        assert sub is not None
        assert run is not None
        try:
            _sync(db, sub, run)
            run.state, run.finished_at = "completed", utcnow()
            sub.last_sync_at = sub.last_success_at = utcnow()
            sub.last_error = None
            if sub.mode == "snapshot":
                sub.schedule = "manual"  # one-time import: no further automatic syncs
                schedule_task(db, sub)
            db.commit()
            return "completed"
        except AcquisitionError as exc:
            db.rollback()
            message = str(exc)
        except Exception as exc:
            logger.exception("subscription sync failed", extra={"run_id": str(run_id)})
            db.rollback()
            message = f"Unexpected error: {type(exc).__name__}"
        db.execute(
            update(SourceSyncRun)
            .where(SourceSyncRun.id == run_id)
            .values(state="failed", error=message[:2000], finished_at=utcnow())
        )
        db.execute(
            update(SourceSubscription)
            .where(SourceSubscription.id == claimed[0])
            .values(last_sync_at=utcnow(), last_error=message[:2000])
        )
        db.commit()
        return "failed"


def _sync(db: Session, sub: SourceSubscription, run: SourceSyncRun) -> None:
    provider = registry.get(sub.provider)
    ref = parse_source(sub.source_url, prefer="playlist")
    collection = provider.enumerate(ref, limit=sub.max_entries)
    owner = db.get(User, sub.owner_id)
    assert owner is not None
    now = utcnow()
    limits = thresholds(db)

    existing = {
        e.item_id: e
        for e in db.scalars(select(SubscriptionEntry).where(SubscriptionEntry.subscription_id == sub.id))
    }
    previous_order = [
        e.item_id for e in sorted(existing.values(), key=lambda e: e.position) if e.removed_at is None
    ]
    seen: list[str] = []
    for index, media in enumerate(collection.entries):
        item_id = media.ref.id
        if item_id in seen:
            continue  # a playlist may list the same video twice; keep the first occurrence
        seen.append(item_id)
        title, artists = _metadata(media)
        entry = existing.get(item_id)
        if entry is None:
            entry = SubscriptionEntry(subscription_id=sub.id, item_id=item_id, source_url=media.ref.canonical_url,
                                      position=index, title=title[:500], artists=artists, status="pending")  # fmt: skip
            db.add(entry)
            existing[item_id] = entry
            run.added += 1
        elif entry.removed_at is not None:
            entry.removed_at = None
            entry.status = "matched" if entry.track_id else "pending"
            run.added += 1
        entry.position = index
        entry.last_seen_at = now
        entry.album = media.album
        entry.duration_ms = media.duration_s * 1000 if media.duration_s else entry.duration_ms
        if _is_unavailable(media):
            entry.status, entry.message = "unavailable", "The source marks this item as unavailable."
            run.unavailable += 1
        elif media.duration_s is not None and (
            (sub.min_duration_s and media.duration_s < sub.min_duration_s)
            or (sub.max_duration_s and media.duration_s > sub.max_duration_s)
        ):
            entry.status, entry.message = "filtered", "Outside the subscription's duration limits."
        elif entry.status in ("unavailable", "filtered"):
            entry.status, entry.message = "pending", None
    db.flush()

    for item_id, entry in existing.items():
        if item_id not in seen and entry.removed_at is None:
            entry.removed_at, entry.status = now, "removed"
            run.removed += 1
    new_order = [i for i in seen if i in existing]
    common = [i for i in new_order if i in previous_order]
    run.reordered = sum(
        1 for a, b in zip(common, [i for i in previous_order if i in new_order], strict=False) if a != b
    )

    refresh_acquisitions(db, sub)
    for entry in existing.values():
        if entry.removed_at is not None or entry.status not in ("pending", "unmatched"):
            continue
        result = matching.match(
            db,
            matching.TrackRef(
                title=entry.title,
                artists=tuple(entry.artists or ()),
                album=entry.album,
                duration_ms=entry.duration_ms,
            ),
            limits,
        )
        entry.score = result.best[1].score if result.best else None
        if result.decision == "auto" and result.best is not None:
            entry.track_id, entry.status, entry.message = result.best[0], "matched", None
            run.matched += 1
            continue
        entry.status = "unmatched"
        if result.decision == "review":
            # A probable local copy exists: never download a duplicate automatically.
            entry.message = f"A similar track is in your library (score {entry.score}); not downloaded."
            continue
        if sub.acquisition_mode == "none" or sub.mode == "metadata_only":
            continue
        try:
            request = acquisition.request(
                db, owner, entry.source_url, via_playlist_id=sub.source_id if sub.source_kind == "playlist" else None,
                title_hint=entry.title, artist_hint=entry.artists[0] if entry.artists else None,
                force_approval=sub.acquisition_mode == "manual_approval", subscription_entry_id=entry.id,
            )  # fmt: skip
        except (Forbidden, ValidationFailed) as exc:
            entry.message = getattr(exc, "message", str(exc))[:500]
            continue
        entry.download_job_id = request.job.id
        if request.job.state == "skipped" and request.job.result_track_id:
            entry.status, entry.track_id = "matched", request.job.result_track_id
        elif request.job.state == "awaiting_approval":
            entry.status = "awaiting_approval"
        else:
            entry.status = "acquiring"
            run.queued += 1
    db.flush()
    rebuild_playlist(db, sub)
    run.report = {"source_title": collection.title, "entries": len(seen)}
    run.heartbeat_at = utcnow()


def rebuild_playlist(db: Session, sub: SourceSubscription) -> None:
    """Mirror the source order into the source-managed playlist (one slot per present item)."""
    playlist = db.get(Playlist, sub.playlist_id) if sub.playlist_id else None
    if playlist is None:
        return
    all_entries = list(
        db.scalars(select(SubscriptionEntry).where(SubscriptionEntry.subscription_id == sub.id))
    )
    present = sorted(
        (e for e in all_entries if e.removed_at is None and e.status != "filtered"), key=lambda e: e.position
    )
    kept_removed = sorted((e for e in all_entries if e.removed_at is not None and sub.removal_policy == "keep"),
                          key=lambda e: e.position)  # fmt: skip
    ordered = present + kept_removed
    wanted_ids = {e.playlist_entry_id for e in ordered if e.playlist_entry_id}
    # Unlink slots of items that left the source (audio is never deleted).
    for entry in all_entries:
        if entry.playlist_entry_id and entry.playlist_entry_id not in wanted_ids:
            db.execute(delete(PlaylistEntry).where(PlaylistEntry.id == entry.playlist_entry_id))
            entry.playlist_entry_id = None
    slots: dict[uuid.UUID, PlaylistEntry] = {
        pe.id: pe for pe in db.scalars(select(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id))
    }
    for index, parked in enumerate(slots.values()):
        parked.position = f"{_PARKED}{index:06d}"  # park every slot so final keys never collide
    db.flush()
    for entry, key in zip(ordered, keys_after(None, len(ordered)), strict=True):
        track_id = entry.track_id if entry.status == "matched" else None
        found = slots.get(entry.playlist_entry_id) if entry.playlist_entry_id else None
        if found is not None:
            slot = found
        else:
            slot = PlaylistEntry(playlist_id=playlist.id, position=key, added_by_id=sub.owner_id,
                                 title_snapshot=entry.title, artist_snapshot=", ".join(entry.artists or [])[:500] or None)  # fmt: skip
            db.add(slot)
            db.flush()
            entry.playlist_entry_id = slot.id
        slot.position = key
        slot.track_id = track_id
    # Any stray slot not owned by an entry (e.g. created before this logic) is removed.
    owned = {e.playlist_entry_id for e in ordered}
    for slot_id in list(slots):
        if slot_id not in owned:
            db.execute(delete(PlaylistEntry).where(PlaylistEntry.id == slot_id))
    db.flush()
    playlist_service._touch(db, playlist)


def link_acquired(db: Session, entry_id: uuid.UUID, track_id: uuid.UUID) -> None:
    """Called when a download for a subscription entry completes."""
    entry = db.get(SubscriptionEntry, entry_id)
    if entry is None:
        return
    entry.track_id, entry.status, entry.message = track_id, "matched", None
    sub = db.get(SourceSubscription, entry.subscription_id)
    if sub is not None:
        rebuild_playlist(db, sub)


def reconcile(db: Session) -> int:
    now = utcnow()
    count = 0
    for run in db.scalars(
        select(SourceSyncRun)
        .where(SourceSyncRun.state.in_(("queued", "running")), SourceSyncRun.heartbeat_at < now - STALE_AFTER)
        .with_for_update(skip_locked=True)
    ):
        count += 1
        if run.state == "running":
            run.state, run.error, run.finished_at = "failed", "The worker stopped responding.", now
        else:
            run.heartbeat_at = now
            dispatch.enqueue_after_commit(db, "subscriptions.sync", queue="default", run_id=str(run.id))
    return count


def run_scheduled(subscription_id: uuid.UUID) -> str:
    with get_sessionmaker()() as db:
        sub = db.get(SourceSubscription, subscription_id)
        if sub is None or not sub.enabled:
            return "skipped"
        run, created = request_sync(db, sub, trigger="scheduled", enqueue=False)
        run_id = run.id
        db.commit()
    return run_sync(run_id) if created else "skipped"
