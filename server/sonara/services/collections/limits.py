"""B3 (acquisition): budgets and resource limits (§51.20, §51.35). One automatic-acquisition limiter counts automatic
download jobs per server, person and collection over day and week windows (``download_jobs.automatic``,
``created_at``, ``origin``); Collections, discovery rules and Flow all check it, so workflows can't bypass collection
caps. Storage counts distinct present audio files of collection recordings (never replicas or variants). The catalog
request budget (Redis counters per day, next to the providers' throttles) caps catalog work. A limit that is reached
defers work until it allows it again (``next_retry_at``), with no retry loop. The acquisition queue's global pause is
never used for this.

What counts as an automatic acquisition: a download job an automation asked for (``download_jobs.automatic``: Sonara
Flow and Collections' automatic requests), one whose ``origin`` says ``automatic``, or one behind an automatic
wishlist entry (Discover's rules, automatic originals and reverse discovery). Jobs count when they were requested
(``created_at``; a revived job counts again, it's a new attempt).

The limiter applies to other automations (Flow, Discover's policies) only while an administrator has Collections'
automatic acquisition on (``collections.auto_acquire_enabled``): a server that doesn't use Collections keeps exactly
its previous limits (Flow's ``daily_acquisitions``, Discover's own caps and storage quota).

Phase 36 (QD12): automatic quality upgrades (download jobs whose ``origin`` kind is :data:`QUALITY_KIND` with
``automatic`` true) always count and are always checked, whatever Collections' switch says; their own switch is
``quality.auto_upgrade_enabled`` (off). Downloads in flight for Collections and for quality upgrades share the
concurrency limit (:data:`SHARED_KINDS`).
"""

from __future__ import annotations

import contextlib
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Uuid, exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    CollectionProfile,
    DownloadJob,
    LibraryRoot,
    MissingRecording,
    WishlistItem,
)
from sonara.services.collections.base import settings

GB = 1024**3
DAY = timedelta(days=1)
WEEK = timedelta(days=7)
# a limit that frees itself later (a running download finishes, disk space is freed): look again after this long
SHORT_WAIT = timedelta(minutes=15)
STORAGE_WAIT = timedelta(hours=6)
ACTIVE_STATES = ("queued", "resolving", "downloading", "verifying", "importing", "paused")
# Phase 36: download jobs of quality upgrades (``origin.kind``, the same as ``quality.upgrade.ORIGIN_KIND``)
QUALITY_KIND = "quality_upgrade"
# origin kinds whose downloads in flight share ``max_concurrent_acquisitions``
SHARED_KINDS = ("collection", QUALITY_KIND)
_CATALOG_KEY = "collections:catalog:{day}"


@dataclass(slots=True)
class Room:
    """What a limiter check allows now: how many more automatic acquisitions, and why not when none."""

    allowed: int
    # the limit that stopped it: daily_acquisitions, weekly_acquisitions, storage_gb …
    reason: str | None = None
    retry_at: str | None = None  # ISO time when it allows more
    # Phase 35 (B3): which scope's limit (server, user, collection), its current value and maximum, and a sentence
    scope: str | None = None
    value: int | None = None
    maximum: int | None = None
    message: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "reason": self.reason, "retry_at": self.retry_at, "scope": self.scope,
                "value": self.value, "maximum": self.maximum, "message": self.message}  # fmt: skip


@dataclass(slots=True)
class CatalogBudget:
    """Catalog requests left for this run and today (shared by every catalog pass)."""

    run_left: int
    day_left: int

    def take(self, n: int = 1) -> bool:
        """Spend ``n`` requests; False (spending nothing) when the budget can't cover them."""
        if n > self.run_left or n > self.day_left:
            return False
        self.run_left -= n
        self.day_left -= n
        return True


# --- counting automatic acquisitions -------------------------------------------------------------------------------


def automatic_clause() -> Any:
    """A WHERE clause for download jobs that count as automatic acquisitions (see the module docstring)."""
    wished = exists().where(WishlistItem.download_job_id == DownloadJob.id, WishlistItem.automatic.is_(True))
    return or_(DownloadJob.automatic.is_(True), DownloadJob.origin["automatic"].astext == "true", wished)


def _window(db: Session, since: datetime, *, user_id: uuid.UUID | None = None,
            collection_id: uuid.UUID | None = None) -> tuple[int, datetime | None]:  # fmt: skip
    """(how many automatic acquisitions since ``since``, the oldest of them) for the server, a person or a
    collection."""
    stmt = select(func.count(), func.min(DownloadJob.created_at)).where(
        DownloadJob.created_at >= since, automatic_clause()
    )
    if user_id is not None:
        stmt = stmt.where(DownloadJob.requested_by_id == user_id)
    if collection_id is not None:
        stmt = stmt.where(DownloadJob.origin["collection_id"].astext == str(collection_id))
    count, oldest = db.execute(stmt).one()
    return int(count or 0), oldest


def automatic_counts(db: Session, *, user_id: uuid.UUID | None = None) -> dict[str, int]:
    """Automatic acquisitions in the last day and week, server-wide and for ``user_id``."""
    now = utcnow()
    out = {"server_day": _window(db, now - DAY)[0], "server_week": _window(db, now - WEEK)[0]}
    if user_id is not None:
        out["user_day"] = _window(db, now - DAY, user_id=user_id)[0]
        out["user_week"] = _window(db, now - WEEK, user_id=user_id)[0]
    return out


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _caps(db: Session, user_id: uuid.UUID | None, collection_id: uuid.UUID | None
          ) -> list[tuple[str, str, int, timedelta, uuid.UUID | None, uuid.UUID | None]]:  # fmt: skip
    """(reason, scope, maximum, window, user, collection) for every count limit that applies."""
    cfg = settings(db)
    caps: list[tuple[str, str, int, timedelta, uuid.UUID | None, uuid.UUID | None]] = [
            ("daily_acquisitions", "server", cfg.max_auto_acquisitions_per_day, DAY, None, None),
            ("weekly_acquisitions", "server", cfg.max_auto_acquisitions_per_week, WEEK, None, None)]  # fmt: skip
    if user_id is not None:
        caps += [("daily_acquisitions", "user", cfg.max_auto_acquisitions_per_user_day, DAY, user_id, None),
                 ("weekly_acquisitions", "user", cfg.max_auto_acquisitions_per_user_week, WEEK, user_id, None)]  # fmt: skip
    profile = _profile_settings(db, collection_id)
    per_collection = _positive_int(profile.get("max_acquisitions_per_week"))
    if per_collection is not None and collection_id is not None:
        caps.append(("weekly_acquisitions", "collection", per_collection, WEEK, None, collection_id))
    return caps


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if value > 0 else None


def _profile_settings(db: Session, collection_id: uuid.UUID | None) -> dict[str, Any]:
    """The collection's profile settings (``max_acquisitions_per_week``, ``max_storage_gb``)."""
    if collection_id is None:
        return {}
    from sonara.models import Collection

    profile_id = db.scalar(select(Collection.profile_id).where(Collection.id == collection_id))
    if profile_id is None:
        return {}
    values = db.scalar(select(CollectionProfile.settings).where(CollectionProfile.id == profile_id))
    return dict(values or {})


def count_room(db: Session, *, user_id: uuid.UUID | None, collection_id: uuid.UUID | None = None) -> Room:
    """The day and week count limits only (server, person, collection): what other automations check too."""
    now = utcnow()
    best: Room | None = None
    allowed: int | None = None
    for reason, scope, maximum, window, uid, cid in _caps(db, user_id, collection_id):
        used, oldest = _window(db, now - window, user_id=uid, collection_id=cid)
        left = max(0, maximum - used)
        if allowed is None or left < allowed:
            allowed = left
        if left <= 0 and best is None:
            retry = (oldest + window) if oldest is not None else now + window
            what = {"server": "this server", "user": "this person", "collection": "this collection"}[scope]
            period = "today" if window == DAY else "this week"
            best = Room(0, reason, _iso(retry), scope, used, maximum,
                        f"Automatic acquisition reached {what}'s limit for {period} ({maximum}).")  # fmt: skip
    return best or Room(allowed if allowed is not None else 0)


# --- storage and free space ----------------------------------------------------------------------------------------


def collection_bytes(db: Session, collection_id: uuid.UUID | None = None) -> int:
    """Bytes of present audio files that Collections acquired (all of them, or one collection's): distinct files of
    the tracks its download jobs brought in. Replicas and stored variants are other tables and never count."""
    tracks = select(DownloadJob.result_track_id).where(
        DownloadJob.origin["kind"].astext == "collection", DownloadJob.state == "completed",
        DownloadJob.result_track_id.is_not(None))  # fmt: skip
    if collection_id is not None:
        tracks = tracks.where(DownloadJob.origin["collection_id"].astext == str(collection_id))
    total = db.scalar(select(func.coalesce(func.sum(AudioFile.size_bytes), 0)).where(
        AudioFile.track_id.in_(tracks), AudioFile.status == "present"))  # fmt: skip
    return int(total or 0)


def destination(db: Session) -> LibraryRoot | None:
    """The library acquisitions are stored in (None when acquisition has nowhere to store files)."""
    from sonara.core.errors import SonaraError
    from sonara.services import acquisition

    try:
        return acquisition.destination_root(db, acquisition.settings(db))
    except SonaraError:
        return None


def free_space(db: Session, root: LibraryRoot | None) -> int | None:
    """Free bytes where acquisitions go (a folder's free disk space, a remote library's quota left; None: unknown)."""
    if root is None:
        return None
    from sonara.services.storage import media as storage_media

    try:
        if storage_media.is_remote_root(root):
            return storage_media.free_bytes(db, root)
        return int(shutil.disk_usage(root.path).free)
    except Exception:  # an unreachable location: unknown, never a reason to acquire again
        return None


def storage_room(db: Session, *, collection_id: uuid.UUID | None = None) -> Room | None:
    """A storage limit that stops automatic acquisition now (None: storage allows it): Collections' storage cap (and
    the collection profile's), minimum free space where acquisitions go, a remote library's minimum quota left,
    Sonara Storage's budget, and Discover's storage quota for automatic acquisitions (they share it)."""
    cfg = settings(db)
    now = utcnow()
    later = _iso(now + STORAGE_WAIT)
    if cfg.max_storage_gb > 0:
        used = collection_bytes(db)
        if used >= cfg.max_storage_gb * GB:
            return Room(0, "storage_gb", later, "server", used // GB, cfg.max_storage_gb,
                        f"Collections reached its storage limit ({cfg.max_storage_gb} GB).")  # fmt: skip
    per_collection = _positive_int(_profile_settings(db, collection_id).get("max_storage_gb"))
    if per_collection is not None and collection_id is not None:
        used = collection_bytes(db, collection_id)
        if used >= per_collection * GB:
            return Room(0, "storage_gb", later, "collection", used // GB, per_collection,
                        f"This collection reached its profile's storage limit ({per_collection} GB).")  # fmt: skip
    root = destination(db)
    if root is not None:
        from sonara.services.storage import media as storage_media

        free = free_space(db, root)
        remote = storage_media.is_remote_root(root)
        floor = (cfg.min_cloud_free_gb if remote else cfg.min_free_space_gb) * GB
        if free is not None and floor and free < floor:
            reason = "cloud_free_space" if remote else "free_space"
            text = "the remote library's storage allowance" if remote else "the managed library's disk"
            return Room(0, reason, later, "server", free // GB, floor // GB,
                        f"Waiting: {text} has less than {floor // GB} GB free.")  # fmt: skip
        if remote:
            from sonara.services.storage import budgets

            location = storage_media.root_location(db, root)
            why = budgets.background_reason(db, provider_id=location.provider_id)
            if why:
                return Room(0, "storage_budget", later, "server", None, None, f"Waiting: {why}.")
    from sonara.services.external_discovery import quota

    problem = quota.problem(db)
    if problem:
        return Room(0, "discovery_quota", later, "server", None, None, problem)
    return None


def concurrency_room(db: Session, *, kinds: tuple[str, ...] = SHARED_KINDS) -> Room | None:
    """Downloads in progress for Collections and quality upgrades (``kinds``) at most ``max_concurrent_acquisitions``
    (None: room for one more)."""
    cfg = settings(db)
    running = int(db.scalar(select(func.count()).select_from(DownloadJob).where(
        DownloadJob.state.in_(ACTIVE_STATES), DownloadJob.origin["kind"].astext.in_(kinds))) or 0)  # fmt: skip
    if running >= cfg.max_concurrent_acquisitions:
        return Room(0, "concurrent_acquisitions", _iso(utcnow() + SHORT_WAIT), "server", running,
                    cfg.max_concurrent_acquisitions,
                    f"{running} automatic acquisitions are already on their way.")  # fmt: skip
    return Room(cfg.max_concurrent_acquisitions - running)


def acquisition_room(
    db: Session, *, user_id: uuid.UUID | None, collection_id: uuid.UUID | None = None
) -> Room:
    """Automatic acquisitions allowed now for this person and collection (server, person and collection limits,
    concurrent jobs, storage, free space)."""
    counted = count_room(db, user_id=user_id, collection_id=collection_id)
    if counted.allowed <= 0:
        return counted
    running = concurrency_room(db)
    if running is not None and running.allowed <= 0:
        return running
    stored = storage_room(db, collection_id=collection_id)
    if stored is not None:
        return stored
    allowed = min(counted.allowed, running.allowed if running is not None else counted.allowed)
    return Room(allowed)


def version_room(db: Session, user_id: uuid.UUID, missing: MissingRecording) -> Room | None:
    """For an alternative version (``required_version``): the person's Discover limits for automatic acquisitions of
    other versions (Phase 33: per day and week, counted together with Discover's own) and Collections'
    ``max_versions_per_composition`` (owned versions of the composition). None: they allow it."""
    if not missing.required_version:
        return None
    from sqlalchemy import text

    from sonara.models import User
    from sonara.services.external_discovery import policy as discovery_policy

    user = db.get(User, user_id)
    if user is None:
        return None
    p = discovery_policy.policy(db, user)
    now = utcnow()
    mine = select(func.count()).select_from(DownloadJob).join(
        MissingRecording, MissingRecording.id == DownloadJob.origin["missing_recording_id"].astext.cast(Uuid)
    ).where(DownloadJob.requested_by_id == user_id, DownloadJob.origin["kind"].astext == "collection",
            automatic_clause(), MissingRecording.required_version.is_not(None))  # fmt: skip
    for window, maximum, reason in ((DAY, p.per_day, "daily_version_acquisitions"),
                                    (WEEK, p.per_week, "weekly_version_acquisitions")):  # fmt: skip
        used = int(db.scalar(mine.where(DownloadJob.created_at >= now - window)) or 0)
        used += discovery_policy.automatic_count(db, user_id, window.days)
        if used >= maximum:
            return Room(0, reason, _iso(now + window), "user", used, maximum,
                        "Automatic acquisition of other versions reached this person's limit.")  # fmt: skip
    if missing.composition_id is not None:
        owned = int(db.execute(text("""
            SELECT count(DISTINCT r.track_id) FROM recording_relationships r
             WHERE r.kind = 'recording_of' AND r.composition_id = :c AND r.status <> 'rejected'
               AND EXISTS (SELECT 1 FROM recording_version_assignments a
                             JOIN recording_version_types vt ON vt.slug = a.version_slug
                            WHERE a.track_id = r.track_id AND a.status <> 'rejected'
                              AND vt.category NOT IN ('original', 'release'))"""),
                               {"c": missing.composition_id}).scalar() or 0)  # fmt: skip
        maximum = settings(db).max_versions_per_composition
        if owned >= maximum:
            return Room(0, "versions_per_composition", _iso(now + WEEK), "collection", owned, maximum,
                        f"The library already has {owned} versions of this song (at most {maximum}).")  # fmt: skip
    return None


def automatic_problem(db: Session, user_id: uuid.UUID | None, *, kind: str | None = None) -> str | None:
    """For other automations (Sonara Flow, Discover's automatic acquisitions): why the shared limiter refuses one
    more automatic acquisition for this person now, or None. Only while Collections' automatic acquisition is on
    (otherwise the server keeps its earlier limits), except for automatic quality upgrades (``kind`` is
    :data:`QUALITY_KIND`), which are always checked (QD12)."""
    if kind != QUALITY_KIND:
        cfg = settings(db)
        if not (cfg.enabled and cfg.auto_acquire_enabled):
            return None
    room = count_room(db, user_id=user_id)
    return room.message if room.allowed <= 0 else None


def automatic_upgrade_room(db: Session) -> Room:
    """Phase 36: whether Sonara may start one more automatic quality upgrade download now: the shared day and week
    count limits (server-wide; an automatic upgrade has no person) and the shared concurrency limit. Checked whatever
    Collections' switch says; ``quality.auto_upgrade_enabled`` is the upgrades' own switch."""
    counted = count_room(db, user_id=None)
    if counted.allowed <= 0:
        return counted
    running = concurrency_room(db)
    if running is not None and running.allowed <= 0:
        return running
    return Room(min(counted.allowed, running.allowed) if running is not None else counted.allowed)


def video_room(db: Session) -> Room | None:
    """Collections' music video storage cap (``max_video_storage_gb``; None: room left or no cap)."""
    cfg = settings(db)
    if cfg.max_video_storage_gb <= 0:
        return None
    from sonara.models import VideoFile

    jobs = select(DownloadJob.result_video_id).where(DownloadJob.origin["kind"].astext == "collection",
                                                     DownloadJob.result_video_id.is_not(None))  # fmt: skip
    used = int(db.scalar(select(func.coalesce(func.sum(VideoFile.size_bytes), 0)).where(
        VideoFile.id.in_(jobs), VideoFile.status == "present")) or 0)  # fmt: skip
    if used >= cfg.max_video_storage_gb * GB:
        return Room(0, "video_storage_gb", _iso(utcnow() + STORAGE_WAIT), "server", used // GB,
                    cfg.max_video_storage_gb, f"Collections reached its music video storage limit "
                    f"({cfg.max_video_storage_gb} GB).")  # fmt: skip
    return None


def download_rate_bps(db: Session) -> int | None:
    """The bandwidth cap for automatic downloads in bytes per second (settings ``max_download_mbps``; None: none)."""
    mbps = settings(db).max_download_mbps
    return int(mbps * 1_000_000 / 8) if mbps > 0 else None


def deferred_missing(db: Session) -> int:
    """How many missing recordings wait for a limit (for the overview and the preview)."""
    return int(db.scalar(select(func.count()).select_from(MissingRecording).where(
        MissingRecording.deferred_reason.is_not(None), MissingRecording.next_retry_at > utcnow())) or 0)  # fmt: skip


# --- catalog request budget ----------------------------------------------------------------------------------------


def _catalog_key() -> str:
    return _CATALOG_KEY.format(day=utcnow().date().isoformat())


def catalog_used(db: Session) -> int:
    """Catalog requests spent today (0 when Redis can't say)."""
    from sonara.core.redis import get_redis

    try:
        value = get_redis().get(_catalog_key())
    except Exception:
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def catalog_budget(db: Session) -> CatalogBudget:
    """The catalog request budget for one run (settings ``catalog_requests_per_run``, what's left of
    ``catalog_requests_per_day``)."""
    cfg = settings(db)
    return CatalogBudget(run_left=cfg.catalog_requests_per_run,
                         day_left=max(0, cfg.catalog_requests_per_day - catalog_used(db)))  # fmt: skip


def spend_catalog(db: Session, budget: Any, n: int = 1, *, provider: str | None = None) -> bool:
    """Spend catalog requests from the shared daily counter as well as ``budget``. Phase 37: a monitoring pass's
    budget (``services/watch/schedule.PassBudget``, which has ``spend``) spends through itself, so the request also
    counts against ``provider``'s daily cap and respects its 429 block (without ``provider`` only the total)."""
    if n <= 0:
        return True
    if not isinstance(budget, CatalogBudget) and callable(getattr(budget, "spend", None)):
        return bool(budget.spend(provider, n) if provider else budget.take(n))
    if not budget.take(n):
        return False
    from sonara.core.redis import get_redis

    limit = settings(db).catalog_requests_per_day
    key = _catalog_key()
    try:
        client = get_redis()
        total = int(client.incrby(key, n))
        client.expire(key, int(timedelta(days=2).total_seconds()))
    except Exception:  # Redis down: the run's own budget still caps the work
        return True
    if total > limit:
        with contextlib.suppress(Exception):  # the run's own budget still stops it
            client.decrby(key, n)
        budget.run_left += n
        budget.day_left = 0
        return False
    return True
