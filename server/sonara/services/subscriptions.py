"""Source subscriptions: monitored playlists/channels mirrored into source-managed playlists.

Each sync enumerates the source (metadata only), detects added / removed / reordered items, matches new
items against the library, optionally acquires missing ones from authorized sources, and rewrites the
source-managed playlist to mirror the source order. All state lives in PostgreSQL, so syncs survive
restarts and an item is never acquired twice (the acquisition manager deduplicates by source key).

Phase 37 (Sonara Watch, external playlist monitoring; :mod:`sonara.services.watch.playlists`): each sync also records
entries whose metadata changed, replaced entries, entries that became available again and a renamed playlist (the
run's counters and ``report["changes"]``), then hands the run to ``watch.playlists.after_sync`` (notifications,
``watch.playlist_changed``, the separate discovery playlist). Acquisition ``wishlist`` adds eligible entries to the
owner's wishlist instead of downloading them. Automatic acquisition chosen in Watch (``acquisition_origin`` ``watch``)
counts against the shared acquisition limiter and waits when it's reached; automatic subscriptions set up before keep
their behaviour. A subscription can sync into one of the owner's own playlists instead of its mirror: then entries
are only added (matched ones) and an entry that leaves the source takes out only the slot the sync added, and only
with ``removal_policy`` ``unlink``. Public Deezer playlists, and TIDAL's with the server's TIDAL app credentials, are
followed like Spotify's (metadata only; missing songs are looked for on YouTube).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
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
from sonara.providers import spotify
from sonara.providers.acquisition import registry
from sonara.providers.acquisition.base import AcquisitionError, InvalidSource, MediaInfo, SourceRef
from sonara.providers.acquisition.youtube import guess_artist_title, parse_source
from sonara.services import acquisition, matching
from sonara.services import playlists as playlist_service
from sonara.services import spotify as spotify_service
from sonara.services.imports import find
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
_SOURCE_UNAVAILABLE = "The source marks this item as unavailable."
# Sources Sonara reads metadata from only: missing songs are looked for on YouTube (authorized sources apply).
METADATA_SOURCES = ("spotify", "deezer", "tidal")
# Catalog providers whose public playlists can be followed (Phase 37).
CATALOG_PLAYLISTS = ("deezer", "tidal")
_LABELS = {"spotify": "Spotify", "feeds": "the feed", "deezer": "Deezer", "tidal": "TIDAL"}
MAX_CHANGE_ITEMS = 200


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
    if acquisition_mode not in ("none", "wishlist") and not user.has_permission("acquisition.request"):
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


def defaults(db: Session) -> tuple[str, str | None]:
    """The schedule new subscriptions start with (Settings → Subscriptions)."""
    from sonara.services.settings import SubscriptionSettings, get_group

    cfg = get_group(db, "subscriptions", SubscriptionSettings)
    return cfg.default_schedule, cfg.default_cron


def apply_schedule(db: Session, schedule: str, cron: str | None) -> int:
    """Give every subscription (everyone's) this schedule. Returns how many changed."""
    cron = _validate_schedule(schedule, cron)
    changed = 0
    for sub in db.scalars(select(SourceSubscription)):
        if sub.schedule == schedule and sub.cron == cron:
            continue
        sub.schedule, sub.cron = schedule, cron
        schedule_task(db, sub)
        changed += 1
    db.flush()
    return changed


def sync_all(db: Session, user: User) -> tuple[int, int]:
    """Check every one of the user's subscriptions now (turned-off ones and one-time snapshots excepted). Returns
    (queued, already running)."""
    queued = running = 0
    for sub in list_subscriptions(db, user):
        if not sub.enabled or sub.mode == "snapshot":
            continue
        _run, created = request_sync(db, sub, trigger="manual")
        if created:
            queued += 1
        else:
            running += 1
    return queued, running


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
    acquisition_mode: str | None,
    schedule: str,
    cron: str | None,
    removal_policy: str,
    min_duration_s: int | None,
    max_duration_s: int | None,
    max_entries: int,
    authorize_source: bool = False,
    ip_address: str | None = None,
    folder_id: uuid.UUID | None = None,
    folder_name: str | None = None,
    enabled: bool = True,
) -> SourceSubscription:
    """Subscribe to a source (a playlist, channel or feed) and sync it into a playlist. ``enabled`` False (Sonara
    Migration's imported subscriptions, MX32): created disabled, with no scheduled run and without the immediate first
    sync; the person turns it on after reviewing it."""
    ref = _parse_source(db, user, url)
    if authorize_source and ref.provider in METADATA_SOURCES:
        raise ValidationFailed(
            {"authorize_source": [f"{_label(ref.provider)} tracks are downloaded from matches found on YouTube; "
                                  "authorize YouTube channels (or all of YouTube) under Settings → Acquisition instead"]}
        )  # fmt: skip
    # Sonara Watch: a monitoring profile's playlist behaviours (none chosen: nothing changes). Left out, the
    # acquisition mode is the profile's (Watch's choice: automatic goes through the shared acquisition limiter).
    from sonara.services.watch import playlists as watch_playlists

    behaviours = watch_playlists.profile_behaviours(db, user)
    origin = "subscription"
    if acquisition_mode is None:
        acquisition_mode = watch_playlists.profile_acquisition(user, behaviours) or "none"
        origin = "watch" if acquisition_mode != "none" else "subscription"
    if mode == "metadata_only":
        acquisition_mode, origin = "none", "subscription"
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
    label = _label(ref.provider)
    display = (name or "").strip()[:200] or (
        _feed_title(ref) if ref.provider == "feeds" else f"{label} {ref.kind} {ref.id}"
    )
    folder = playlist_service.folder_for(db, user, folder_id=folder_id, folder_name=folder_name)
    playlist = playlist_service.create_playlist(
        db, user, name=display, description=f"Synchronized from {label}.", folder_id=folder
    )
    playlist.kind = "source_managed"
    sub = SourceSubscription(
        owner_id=user.id, name=display, provider=ref.provider, source_kind=ref.kind, source_id=ref.id,
        source_url=ref.canonical_url, mode=mode, acquisition_mode=acquisition_mode, schedule=schedule, cron=cron,
        playlist_id=playlist.id, removal_policy=removal_policy, min_duration_s=min_duration_s,
        max_duration_s=max_duration_s, max_entries=max_entries, enabled=enabled,
    )  # fmt: skip
    db.add(sub)
    db.flush()
    if origin == "watch":
        try:
            watch_playlists.check_cap(db, user, sub)
            sub.acquisition_origin = "watch"
        except Conflict:
            sub.acquisition_mode = (
                "none"  # at the cap of watched playlists: the profile's choice isn't applied
            )
    watch_playlists.apply_profile(db, user, sub, behaviours)
    if authorize_source:
        # One step for the common case: subscribe and allow downloads from this playlist/channel.
        acquisition.grant_source(
            db, user, url=ref.canonical_url, scope_type=ref.kind, label=display,
            notes="Authorized when subscribing.", ip=ip_address,
        )  # fmt: skip
    schedule_task(db, sub)
    if sub.enabled:
        request_sync(db, sub, trigger="created")
    return sub


def _label(provider: str) -> str:
    return _LABELS.get(provider) or registry.get(provider).name


def _catalog_playlist(db: Session, url: str) -> SourceRef | None:
    """A public Deezer or TIDAL playlist link (Phase 37), or None when ``url`` is neither."""
    from sonara.providers.catalog import registry as catalog_registry
    from sonara.services import providers

    for provider_id in CATALOG_PLAYLISTS:
        provider = catalog_registry.get(provider_id)
        ref = provider.parse_url(url) if provider is not None else None
        if provider is None or ref is None or ref.kind != "playlist":
            continue
        if provider_id in providers.disabled(db):
            raise ValidationFailed({"url": [f"{provider.name} is turned off on this server"]})
        if not provider.available():
            raise ValidationFailed({"url": [f"{provider.name} isn't set up on this server (it needs "
                                            f"{provider.requires})"]})  # fmt: skip
        canonical = (f"https://www.deezer.com/playlist/{ref.id}" if provider_id == "deezer"
                     else f"https://tidal.com/browse/playlist/{ref.id}")  # fmt: skip
        return SourceRef(provider_id, "playlist", ref.id, canonical)
    return None


def _feed_title(ref: SourceRef) -> str:
    from sonara.providers.catalog import feeds

    try:
        return feeds.fetch_feed(ref.canonical_url).title[:200]
    except Exception:
        return "Feed"


def parse_link(db: Session, user: User, url: str) -> SourceRef:
    """The source a subscription to ``url`` would follow (see ``_parse_source``)."""
    return _parse_source(db, user, url)


def _parse_source(db: Session, user: User, url: str) -> SourceRef:
    """A YouTube playlist/channel, a playlist or artist of another download source (Jamendo, the Internet Archive,
    SoundCloud), a Spotify playlist (needs the user's Spotify connection), a public Deezer or TIDAL playlist, or an
    RSS/podcast feed."""
    try:
        ref = parse_source(url, prefer="playlist")
    except InvalidSource as youtube_error:
        try:
            playlist_id = spotify.parse_playlist_id(url)
        except ValueError:
            from sonara.providers.acquisition.direct import FeedProvider

            catalog = _catalog_playlist(db, url)
            if catalog is not None:
                return catalog
            try:
                provider, other = registry.parse(url)
                if provider.id not in ("youtube", "feeds") and other.kind in ("playlist", "channel"):
                    return other
            except InvalidSource:
                pass
            try:
                return FeedProvider.channel(url)
            except InvalidSource:
                pass
            raise ValidationFailed(
                {
                    "url": [
                        str(youtube_error)
                        + " (or a Spotify, Deezer or TIDAL playlist or RSS/podcast feed link)"
                    ]
                }
            ) from youtube_error
        if spotify_service.account(db, user) is None:
            raise ValidationFailed(
                {
                    "url": [
                        "connect your Spotify account under Settings → Integrations to subscribe to Spotify playlists"
                    ]
                }
            ) from youtube_error
        return SourceRef(
            "spotify", "playlist", playlist_id, f"https://open.spotify.com/playlist/{playlist_id}"
        )
    if ref.kind not in ("playlist", "channel"):
        raise ValidationFailed({"url": ["subscribe to a playlist or channel, not a single video"]})
    return ref


@dataclass(slots=True)
class _Item:
    item_id: str
    url: str
    title: str
    artists: list[str]
    album: str | None
    duration_ms: int | None
    isrc: str | None = None
    explicit: bool | None = None
    unavailable: bool = False
    uploader: str | None = None
    channel_id: str | None = None


def _enumerate(db: Session, sub: SourceSubscription) -> tuple[str, list[_Item]]:
    if sub.provider == "spotify":
        client = spotify_service.client_for(db, sub.owner_id)
        playlist = client.playlist(sub.source_id, max_tracks=sub.max_entries)
        return playlist.name, [
            _Item(t.id, t.url, t.title, t.artists, t.album, t.duration_ms, t.isrc, t.explicit)
            for t in playlist.tracks
        ]
    if sub.provider in CATALOG_PLAYLISTS:
        return _enumerate_catalog(sub)
    provider = registry.get(sub.provider)
    ref = (
        parse_source(sub.source_url, prefer="playlist")
        if sub.provider == "youtube"
        else provider.parse(sub.source_url)
    )
    collection = provider.enumerate(ref, limit=sub.max_entries)
    items = []
    for media in collection.entries:
        title, artists = _metadata(media)
        items.append(
            _Item(media.ref.id, media.ref.canonical_url, title, artists, media.album,
                  media.duration_s * 1000 if media.duration_s else None, unavailable=_is_unavailable(media),
                  uploader=media.uploader, channel_id=media.channel_id)
        )  # fmt: skip
    return collection.title, items


def _enumerate_catalog(sub: SourceSubscription) -> tuple[str, list[_Item]]:
    """A public Deezer or TIDAL playlist (the server's credentials for TIDAL; nothing per person)."""
    from sonara.providers.catalog import registry as catalog_registry
    from sonara.providers.catalog.base import NotFoundError, ProviderError

    provider = catalog_registry.get(sub.provider)
    if provider is None:
        raise AcquisitionError(f"{_label(sub.provider)} isn't available on this server.", "unavailable")
    try:
        playlist = provider.get_playlist(sub.source_id)
    except NotFoundError as exc:
        raise AcquisitionError(f"{provider.name} has no public playlist with this link any more (it may be private "
                               "or deleted).", "unavailable") from exc  # fmt: skip
    except ProviderError as exc:
        raise AcquisitionError(f"{provider.name}: {exc}", "transient") from exc
    items = []
    for t in playlist.tracks[: sub.max_entries]:
        url = t.url or (f"https://www.deezer.com/track/{t.id}" if sub.provider == "deezer"
                        else f"https://tidal.com/browse/track/{t.id}")  # fmt: skip
        items.append(_Item(t.id, url, t.title, list(t.artists), t.album, t.duration_ms, t.isrc, t.explicit))
    return playlist.name, items


def _acquisition_url(
    sub: SourceSubscription, entry: SubscriptionEntry, limits: matching.Thresholds
) -> str | None:
    """The URL to acquire for an entry, or None (with ``entry.message`` explaining why)."""
    if sub.provider not in METADATA_SOURCES:
        return entry.source_url
    if not entry.found_candidates:
        try:
            candidates = find.search_candidates(
                title=entry.title, artists=list(entry.artists or []), album=entry.album,
                duration_ms=entry.duration_ms, explicit=entry.explicit,
            )  # fmt: skip
        except AcquisitionError:
            candidates = []
        entry.found_candidates = candidates
        best = int(str(candidates[0]["score"])) if candidates else None
        entry.found_score = best
        entry.found_url = (
            str(candidates[0]["url"]) if candidates and best is not None and best >= limits.review else None
        )
    needed = limits.review if sub.acquisition_mode == "manual_approval" else limits.auto
    if not entry.found_url or entry.found_score is None or entry.found_score < needed:
        entry.message = (
            f"No confident YouTube match (best score {entry.found_score}); pick one manually."
            if entry.found_candidates
            else "No match found on YouTube."
        )
        return None
    return entry.found_url


def update_subscription(
    db: Session, user: User, sub: SourceSubscription, fields: dict[str, object]
) -> SourceSubscription:
    if "acquisition_mode" in fields and fields["acquisition_mode"] != sub.acquisition_mode:
        _check_acquisition_permission(user, str(fields["acquisition_mode"]))
        # changed here: the subscription's own behaviour (Watch sets ``watch`` after calling this). Sending the mode
        # it already has keeps a mode chosen in Watch, and with it the shared acquisition limiter.
        sub.acquisition_origin = "subscription"
    for key in ("name", "mode", "acquisition_mode", "schedule", "cron", "enabled", "removal_policy",
                "min_duration_s", "max_duration_s", "max_entries"):  # fmt: skip
        if key in fields:
            setattr(sub, key, fields[key])
    if sub.mode == "metadata_only":
        sub.acquisition_mode = "none"
    sub.cron = _validate_schedule(sub.schedule, sub.cron)
    if "name" in fields and sub.playlist_id:
        playlist = db.get(Playlist, sub.playlist_id)
        if (
            playlist is not None and playlist.kind == "source_managed"
        ):  # never rename the person's own playlist
            playlist.name = sub.name
    db.flush()
    schedule_task(db, sub)
    return sub


def delete_subscription(
    db: Session, sub: SourceSubscription, *, keep_playlist: bool, actor: User | None = None
) -> None:
    """Delete a subscription (its synced playlist too unless ``keep_playlist``). Phase 40: both go to the owner's
    recycle bin first, the playlist as part of the subscription's entry."""
    from sonara.services.vault import recycle

    actor_id = actor.id if actor else None
    entry = recycle.bin_delete(db, "source_subscription", sub, actor_id=actor_id)
    db.execute(
        delete(ScheduledTask).where(ScheduledTask.task_name == TASK_NAME, ScheduledTask.entity_id == sub.id)
    )
    playlist = db.get(Playlist, sub.playlist_id) if sub.playlist_id else None
    if playlist is not None:
        if keep_playlist:
            if playlist.kind == "source_managed":
                playlist.kind = "custom"  # becomes an ordinary, editable playlist
        elif playlist.kind == "source_managed":  # the person's own playlist it synced into always stays
            recycle.bin_delete(
                db, "playlist", playlist, actor_id=actor_id, group_id=entry.id if entry else None
            )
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
    artist, title = guess_artist_title(media.title, media.uploader, artist=media.artist)
    return title, [artist] if artist else []  # no artist named: unknown (never the uploader, §48.4)


def refresh_acquisitions(db: Session, sub: SourceSubscription) -> bool:
    """Reflect download job outcomes on entries. Returns True when a playlist rebuild is needed."""
    changed = False
    rows = db.execute(
        select(SubscriptionEntry, DownloadJob)
        .outerjoin(DownloadJob, DownloadJob.id == SubscriptionEntry.download_job_id)
        .where(
            SubscriptionEntry.subscription_id == sub.id,
            SubscriptionEntry.status.in_(("acquiring", "awaiting_approval")),
        )
    ).all()
    for entry, job in rows:
        if job is None:  # the download was cleared from the list: ask again on this sync
            entry.status, entry.message, entry.download_job_id = "unmatched", "Download was cleared.", None
        elif job.state in ("completed", "skipped") and job.result_track_id:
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
        lost = False  # the source said the playlist isn't there (deleted, private, not yours on Spotify)
        try:
            _sync(db, sub, run)
            run.state, run.finished_at = "completed", utcnow()
            from sonara.services import hooks

            hooks.emit(db, "playlist.sync_completed", {"subscription_id": str(sub.id), "added": run.added,
                                                       "removed": run.removed, "matched": run.matched,
                                                       "queued": run.queued}, user_id=sub.owner_id)  # fmt: skip
            sub.last_sync_at = sub.last_success_at = utcnow()
            sub.last_error = None
            if sub.mode == "snapshot":
                sub.schedule = "manual"  # one-time import: no further automatic syncs
                schedule_task(db, sub)
            _after_sync(db, sub, run)
            if run.added and not sub.notify_changes:  # watched changes are told by Sonara Watch instead
                from sonara.services import notifications

                noun = "item" if run.added == 1 else "items"
                details = [f"{run.matched} matched in your library"] if run.matched else []
                if run.queued:
                    details.append(f"{run.queued} queued for download")
                notifications.notify(db, sub.owner_id, "subscriptions",
                                     f"\u201c{sub.name}\u201d has {run.added} new {noun}",
                                     ", ".join(details).capitalize() + ("." if details else ""),
                                     data={"subscription_id": str(sub.id)})  # fmt: skip
            db.commit()
            return "completed"
        except AcquisitionError as exc:
            db.rollback()
            message = str(exc)
            lost = exc.kind == "unavailable"
        except spotify.SpotifyAuthError as exc:
            db.rollback()
            message = str(exc)
            spotify_service.mark_broken(sub.owner_id, message)
        except spotify.SpotifyError as exc:
            db.rollback()
            message = str(exc)
            lost = exc.status in (403, 404)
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
        failed = db.get(SourceSubscription, claimed[0])
        if failed is not None:
            from sonara.services import notifications

            notifications.notify(db, failed.owner_id, "subscriptions", f"Syncing \u201c{failed.name}\u201d failed",
                                 message[:500], data={"subscription_id": str(failed.id)},
                                 group_key=f"sync-failed:{failed.id}")  # fmt: skip
            failed_run = db.get(SourceSyncRun, run_id)
            if failed_run is not None:
                if lost:
                    failed_run.report = {**(failed_run.report or {}), "availability": "unavailable"}
                _after_sync(db, failed, failed_run)
        db.commit()
        return "failed"


def _after_sync(db: Session, sub: SourceSubscription, run: SourceSyncRun) -> None:
    """Sonara Watch's part of a finished run (changes told, behaviours applied); its failure never fails the sync."""
    from sonara.services.watch import playlists as watch_playlists

    try:
        with db.begin_nested():
            watch_playlists.after_sync(db, sub, run)
    except Exception:
        logger.exception("watching a playlist's changes failed", extra={"run_id": str(run.id)})


def _sync(db: Session, sub: SourceSubscription, run: SourceSyncRun) -> None:
    from sonara.services.watch import playlists as watch_playlists

    source_title, items = _enumerate(db, sub)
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
    noted: list[
        tuple[str, SubscriptionEntry, dict[str, object]]
    ] = []  # Phase 37: what changed, for the report
    seen: list[str] = []
    added: list[SubscriptionEntry] = []
    for index, item in enumerate(items):
        if item.item_id in seen:
            continue  # a playlist may list the same item twice; keep the first occurrence
        seen.append(item.item_id)
        digest = watch_playlists.metadata_hash(item.title, item.artists, item.album)
        entry = existing.get(item.item_id)
        if entry is None:
            entry = SubscriptionEntry(subscription_id=sub.id, item_id=item.item_id, source_url=item.url,
                                      position=index, title=item.title[:500], artists=item.artists, status="pending",
                                      metadata_hash=digest)  # fmt: skip
            db.add(entry)
            existing[item.item_id] = entry
            run.added += 1
            added.append(entry)
        elif entry.removed_at is not None:
            entry.removed_at = None
            entry.status = "matched" if entry.track_id else "pending"
            entry.title, entry.artists, entry.metadata_hash = item.title[:500], item.artists, digest
            run.added += 1
            added.append(entry)
        elif entry.metadata_hash != digest:
            if entry.metadata_hash is not None:  # entries from before Phase 37 get their first hash quietly
                noted.append(("metadata_changed", entry, {"old_title": entry.title}))
                entry.title, entry.artists, entry.metadata_changed_at = item.title[:500], item.artists, now
                run.metadata_changed += 1
            entry.metadata_hash = digest
        entry.position = index
        entry.last_seen_at = now
        entry.album = item.album
        entry.duration_ms = item.duration_ms or entry.duration_ms
        entry.isrc = item.isrc or entry.isrc
        entry.explicit = item.explicit if item.explicit is not None else entry.explicit
        seconds = item.duration_ms // 1000 if item.duration_ms else None
        if item.unavailable:
            entry.status, entry.message = "unavailable", _SOURCE_UNAVAILABLE
            run.unavailable += 1
        elif seconds is not None and (
            (sub.min_duration_s and seconds < sub.min_duration_s)
            or (sub.max_duration_s and seconds > sub.max_duration_s)
        ):
            entry.status, entry.message = "filtered", "Outside the subscription's duration limits."
        elif entry.status in ("unavailable", "filtered"):
            if entry.status == "unavailable" and entry.message == _SOURCE_UNAVAILABLE:
                entry.available_at = now  # the source offers it again
                run.newly_available += 1
                noted.append(("newly_available", entry, {}))
            entry.status, entry.message = "pending", None
    db.flush()

    removed: list[SubscriptionEntry] = []
    for item_id, entry in existing.items():
        if item_id not in seen and entry.removed_at is None:
            entry.removed_at, entry.status = now, "removed"
            run.removed += 1
            removed.append(entry)
    new_order = [i for i in seen if i in existing]
    common = [i for i in new_order if i in previous_order]
    run.reordered = sum(
        1 for a, b in zip(common, [i for i in previous_order if i in new_order], strict=False) if a != b
    )
    # Replaced: an entry that left the source while another came in at its place, or the same song again
    taken: set[str] = set()
    for gone in removed:
        twin = next((a for a in added if a.item_id not in taken and watch_playlists.same_song(a, gone)), None)
        if twin is None:
            twin = next((a for a in added if a.item_id not in taken and a.position == gone.position), None)
        if twin is not None:
            taken.add(twin.item_id)
            gone.replaced_by_item_id = twin.item_id
            run.replaced += 1
            noted.append(("replaced", twin, {"old_title": gone.title, "old_entry_id": str(gone.id)}))
    previous_title = watch_playlists.previous_title(db, sub, run)
    if previous_title and source_title and previous_title != source_title:
        run.metadata_changed += 1  # the playlist itself was renamed at the source

    refresh_acquisitions(db, sub)
    via = sub.source_id if sub.source_kind == "playlist" else None
    from sonara.services.versions import prefs as version_prefs

    listener = version_prefs.load(db, sub.owner_id)
    watch_automatic = sub.acquisition_mode == "automatic" and sub.acquisition_origin == "watch"
    room_left: int | None = None  # automatic acquisitions the shared limiter allows in this run
    room_message: str | None = None
    deferred = wished = 0
    for entry in existing.values():
        if entry.removed_at is not None or entry.status not in ("pending", "unmatched", "wishlisted"):
            continue
        on_wishlist = entry.status == "wishlisted"
        result = matching.match(
            db,
            matching.TrackRef(
                title=entry.title, artists=tuple(entry.artists or ()), album=entry.album,
                duration_ms=entry.duration_ms, isrc=entry.isrc, explicit=entry.explicit,
            ),
            limits,
            listener,
            owned=True,  # Phase 40: a recording in the recycle bin is still owned (never acquired again)
        )  # fmt: skip
        entry.score = result.best[1].score if result.best else None
        if result.decision == "auto" and result.best is not None:
            entry.track_id, entry.status, entry.message = result.best[0], "matched", None
            run.matched += 1
            continue
        if on_wishlist:
            continue  # still on the owner's wishlist
        entry.status = "unmatched"
        if result.decision == "review":
            # A probable local copy exists: never download a duplicate automatically.
            entry.message = f"A similar track is in your library (score {entry.score}); not downloaded."
            continue
        if sub.acquisition_mode == "none" or sub.mode == "metadata_only":
            continue
        if sub.acquisition_mode == "wishlist":
            wished += watch_playlists.wishlist_entry(db, owner, sub, entry, done=wished)
            continue
        if watch_automatic:
            if room_left is None:
                room = watch_playlists.acquisition_room(db, owner)
                room_left, room_message = room.allowed, room.message
            if room_left <= 0:
                entry.message = room_message or "Waiting for the automatic acquisition limit."
                deferred += 1
                continue
        url = _acquisition_url(sub, entry, limits)
        if url is None:
            continue
        try:
            request = acquisition.request(
                db, owner, url, via_playlist_id=via,
                title_hint=entry.title, artist_hint=entry.artists[0] if entry.artists else None,
                force_approval=sub.acquisition_mode == "manual_approval", subscription_entry_id=entry.id,
                automatic=watch_automatic,
                origin=watch_playlists.acquisition_origin(sub, entry) if watch_automatic else None,
            )  # fmt: skip
        except Conflict as exc:
            if not watch_automatic:
                raise
            entry.message = getattr(exc, "message", str(exc))[:500]  # the shared limiter: try again next sync
            deferred += 1
            continue
        except (Forbidden, ValidationFailed) as exc:
            entry.message = getattr(exc, "message", str(exc))[:500]
            continue
        if room_left is not None:
            room_left -= 1
        if _link_job(entry, request.job) == "acquiring":
            run.queued += 1
    db.flush()
    videos = 0
    if sub.provider == "youtube":
        # Every sync (so syncing again catches up older entries): each entry's video becomes its track's video.
        from sonara.services.videos import sources as video_sources

        by_id = {i.item_id: i for i in items}
        videos = video_sources.link_subscription_videos(db, [
            (e.track_id, e.item_id, e.title, by_id[e.item_id].uploader if e.item_id in by_id else None,
             by_id[e.item_id].channel_id if e.item_id in by_id else None)
            for e in existing.values() if e.track_id is not None and e.removed_at is None
        ])  # fmt: skip
    rebuild_playlist(db, sub)
    changes = [watch_playlists.change_item("added", e) for e in added]
    changes += [watch_playlists.change_item("removed", e) for e in removed]
    changes += [watch_playlists.change_item(kind, e, **extra) for kind, e, extra in noted]
    if run.reordered:
        changes.append({"kind": "reordered", "count": run.reordered})
    if previous_title and source_title and previous_title != source_title:
        changes.append({"kind": "metadata_changed", "field": "playlist_title", "title": source_title[:500],
                        "old_title": previous_title[:500]})  # fmt: skip
    run.report = {"source_title": source_title, "entries": len(seen), "videos_linked": videos,
                  "changes": changes[:MAX_CHANGE_ITEMS], "wishlisted": wished, "deferred": deferred}  # fmt: skip
    if deferred:
        watch_playlists.deferred_notice(db, owner, sub, deferred)
    run.heartbeat_at = utcnow()
    from sonara.services import hooks

    for entry in added:
        hooks.emit(db, "subscription.entry_added", {
            "subscription_id": str(sub.id), "playlist_id": str(sub.playlist_id) if sub.playlist_id else None,
            "title": entry.title, "artists": list(entry.artists or []), "album": entry.album,
            "status": entry.status, "track_id": str(entry.track_id) if entry.track_id else None,
            "job_id": str(entry.download_job_id) if entry.download_job_id else None, "url": entry.source_url,
        }, user_id=sub.owner_id)  # fmt: skip


def _link_job(entry: SubscriptionEntry, job: DownloadJob) -> str:
    """Point an entry at its download job and reflect the job's current state. Returns the new status."""
    entry.download_job_id = job.id
    if job.state == "skipped" and job.result_track_id:
        entry.status, entry.track_id, entry.message = "matched", job.result_track_id, None
    elif job.state == "awaiting_approval":
        entry.status, entry.message = "awaiting_approval", None
    else:
        entry.status, entry.message = "acquiring", None
    return entry.status


def acquire_entry(
    db: Session, user: User, sub: SourceSubscription, entry_id: uuid.UUID, url: str
) -> SubscriptionEntry:
    """Download a specific candidate for an entry, e.g. one of the YouTube results found for a Spotify track."""
    entry = db.get(SubscriptionEntry, entry_id)
    if entry is None or entry.subscription_id != sub.id:
        raise NotFound("Subscription entry not found.")
    if entry.removed_at is not None:
        raise ValidationFailed({"entry": ["this item is no longer in the source"]})
    if entry.status in ("matched", "acquiring", "awaiting_approval"):
        raise Conflict("This item is already in your library or being downloaded.")
    via = sub.source_id if sub.source_kind == "playlist" else None
    request = acquisition.request(
        db, user, url, via_playlist_id=via,
        title_hint=entry.title, artist_hint=entry.artists[0] if entry.artists else None,
        subscription_entry_id=entry.id,
    )  # fmt: skip
    if sub.provider != "youtube":
        entry.found_url = url
    _link_job(entry, request.job)
    db.flush()
    if entry.status == "matched":
        rebuild_playlist(db, sub)
    return entry


def rebuild_playlist(db: Session, sub: SourceSubscription) -> None:
    """Mirror the source order into the source-managed playlist (one slot per present item). Into one of the owner's
    own playlists (Phase 37), entries are only added instead (:func:`_merge_into`)."""
    playlist = db.get(Playlist, sub.playlist_id) if sub.playlist_id else None
    if playlist is None:
        return
    if playlist.kind != "source_managed":
        _merge_into(db, sub, playlist)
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


def _merge_into(db: Session, sub: SourceSubscription, playlist: Playlist) -> None:
    """Sync into one of the owner's own playlists without ever touching what the person put there: an entry in the
    library is appended once (``synced_at``; a song the person took out or moved stays that way), a slot the sync
    added fills in when its entry is matched again, and an entry that left the source takes out the slot the sync
    added only with ``removal_policy`` ``unlink`` (``keep`` leaves it). Audio is never deleted."""
    all_entries = list(
        db.scalars(select(SubscriptionEntry).where(SubscriptionEntry.subscription_id == sub.id))
    )
    slot_ids = [e.playlist_entry_id for e in all_entries if e.playlist_entry_id]
    slots: dict[uuid.UUID, PlaylistEntry] = {}
    if slot_ids:
        slots = {pe.id: pe for pe in db.scalars(select(PlaylistEntry).where(
            PlaylistEntry.id.in_(slot_ids), PlaylistEntry.playlist_id == playlist.id))}  # fmt: skip
    changed = False
    for entry in all_entries:
        slot = slots.get(entry.playlist_entry_id) if entry.playlist_entry_id else None
        if entry.removed_at is not None:
            if slot is not None and sub.removal_policy == "unlink":
                db.delete(slot)
                entry.playlist_entry_id, entry.synced_at = None, None  # added again if it comes back
                changed = True
        elif (
            slot is not None
            and entry.status == "matched"
            and entry.track_id
            and slot.track_id != entry.track_id
        ):
            slot.track_id = entry.track_id
            changed = True
    wanted = sorted((e for e in all_entries if e.removed_at is None and e.status == "matched" and e.track_id
                     and e.synced_at is None), key=lambda e: e.position)  # fmt: skip
    if wanted:  # a song already in the playlist isn't added twice (and the person's slot stays theirs)
        present = set(db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == playlist.id,
                                                                      PlaylistEntry.track_id.is_not(None))))  # fmt: skip
        now = utcnow()
        for entry in [e for e in wanted if e.track_id in present]:
            entry.synced_at = now
        wanted = [e for e in wanted if e.track_id not in present]
    if wanted:
        last = db.scalar(select(func.max(PlaylistEntry.position)).where(
            PlaylistEntry.playlist_id == playlist.id, ~PlaylistEntry.position.startswith("~")))  # fmt: skip
        for entry, key in zip(wanted, keys_after(last, len(wanted)), strict=True):
            slot = PlaylistEntry(playlist_id=playlist.id, position=key, added_by_id=sub.owner_id,
                                 track_id=entry.track_id, title_snapshot=entry.title,
                                 artist_snapshot=", ".join(entry.artists or [])[:500] or None)  # fmt: skip
            db.add(slot)
            db.flush()
            entry.playlist_entry_id, entry.synced_at = slot.id, now
        changed = True
    db.flush()
    if changed:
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
        if sub.discovery_playlist_id:
            from sonara.services.watch import playlists as watch_playlists

            watch_playlists.fill_discovery(db, sub)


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
