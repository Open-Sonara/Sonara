"""WM: external playlist monitoring (§53.21) over ``source_subscriptions``. Sync runs record additions, removals,
reorders, newly available recordings, metadata changes and replaced recordings (``source_sync_runs`` counters and
``subscription_entries`` fields from migration 0069); ``notify_changes`` sends ``watch.playlist_changed`` (user
scope). Behaviours (:data:`BEHAVIOURS`): notify, import new entries, wishlist eligible ones (acquisition mode
``wishlist``), authorized acquisition through the shared limiter, sync into an existing playlist, keep a separate
discovery playlist (``discovery_playlist_id``). Removals never delete owned media; destructive sync only with the
existing ``removal_policy``. Spotify stays per owner (own and collaborative playlists only).

How it fits the subscription engine (``services/subscriptions.py``, the one sync engine; schedules stay per
subscription):

* ``_sync`` detects the changes and keeps what changed in ``run.report["changes"]`` (at most 200 items: ``kind``,
  ``entry_id``, ``title``, ``artist``, ``position``; ``old_title`` for metadata changes and replacements; one
  ``reordered`` item with a count; a renamed playlist as ``field`` ``playlist_title``). A *metadata change* is an edit
  of an entry's title, artists or album (a hash, ``subscription_entries.metadata_hash``); *replaced* is an entry that
  left while the same song or another one came in at its place (``replaced_by_item_id``); *newly available* is an
  entry the source marked unavailable that it offers again (``available_at``). A run that fails because the source
  says the playlist is gone (deleted, private, or not one of your Spotify playlists) is an availability change.
* :func:`after_sync` runs after every run (also failed ones): it tells the owner (``watch.playlist_changed`` on every
  change; a ``playlist_changed`` notification and the Discovery Inbox only while ``notify_changes`` is on; history
  ``playlist_changed``) and keeps the separate discovery playlist (entries not in the library yet, appended after each
  sync and filled in once they are).
* Acquisition ``wishlist`` adds eligible entries (no library match, no probable local copy) to the owner's wishlist
  (origin ``playlist``, at most :data:`WISHLIST_PER_RUN` per sync). Automatic acquisition chosen here
  (``acquisition_origin`` ``watch``) goes through the shared acquisition limiter (``collections/limits.count_room``,
  ``acquisition.request(automatic=True)``) and waits, with one notice a day, when it is reached; automatic
  subscriptions set up on the Subscriptions page keep today's behaviour.
* Syncing into one of the owner's own playlists only adds songs that are in the library (once) and takes out only
  what the sync added, and only with ``removal_policy`` ``unlink`` (choosing a playlist here sets ``keep``).

Enumeration is never shared across owners: Spotify is read with each owner's own connection.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy import update as sql_update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.ordering import keys_after
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Playlist,
    PlaylistEntry,
    SourceSubscription,
    SourceSyncRun,
    SubscriptionEntry,
    User,
    WishlistItem,
)
from sonara.services.library.text import fold
from sonara.services.watch import clock, events, history, notify
from sonara.services.watch.base import NotSupported, Page
from sonara.services.watch.base import settings as watch_settings
from sonara.services.watch.types import InboxItem, InboxReason, item_key

logger = logging.getLogger(__name__)

BEHAVIOURS = ("notify", "import", "wishlist", "acquire", "sync", "discovery_playlist")
# What a monitoring profile's ``playlist_behaviour`` turns on when the person subscribes to a playlist (``import``
# is what every subscription does; ``sync`` needs a playlist chosen for it)
PROFILE_BEHAVIOURS = ("notify", "discovery_playlist", "wishlist", "acquire")
CAP_SETTING = "max_monitored_playlists_per_user"
CHANGE_KINDS = ("added", "removed", "reordered", "newly_available", "metadata_changed", "replaced")
WISHLIST_PER_RUN = 50
DISCOVERY_SEED = 200
INBOX_DAYS = 30
# Statuses of an entry that isn't in the library (yet) and could be: the discovery playlist and the Inbox show these.
_NOT_IN_LIBRARY = ("pending", "unmatched", "wishlisted", "acquiring", "awaiting_approval", "failed")
LIMITS = {
    "spotify": "Spotify lets Sonara read only playlists you own or collaborate on, with your own connected account. "
    "Metadata only: missing songs are looked for on YouTube.",
    "deezer": "Public Deezer playlists only. Metadata only: missing songs are looked for on YouTube.",
    "tidal": "Public TIDAL playlists, read with this server's TIDAL app credentials. Metadata only: missing songs are "
    "looked for on YouTube.",
    "youtube": "Downloads only from sources an administrator authorized.",
    "feeds": "A feed lists its latest items only.",
}


@dataclass(slots=True)
class WatchedPlaylist:
    """A person's external playlist subscription as Watch shows it."""

    subscription_id: uuid.UUID
    name: str
    provider: str
    entries: int
    notify_changes: bool
    acquisition_mode: str
    playlist_id: uuid.UUID | None
    discovery_playlist_id: uuid.UUID | None
    last_synced_at: datetime | None
    last_changes: dict[str, int] = field(default_factory=dict)  # CHANGE_KINDS -> count, the last sync
    limits: str | None = None  # plain words about what the provider allows (Spotify: own playlists only)
    source_url: str | None = None
    mode: str = "sync"
    removal_policy: str = "unlink"
    enabled: bool = True
    acquisition_origin: str = "subscription"
    playlist_name: str | None = None
    syncs_into_own_playlist: bool = (
        False  # True: one of the person's own playlists, not Sonara's synchronized copy
    )
    discovery_playlist_name: str | None = None
    last_error: str | None = None
    available: bool = True  # False: the last sync found the playlist gone (deleted, private, not yours)
    behaviours: list[str] = field(default_factory=list)  # BEHAVIOURS in effect


@dataclass(slots=True)
class PlaylistChange:
    """One sync run's changes."""

    run_id: uuid.UUID
    at: datetime
    counts: dict[str, int]
    items: list[dict[str, Any]] = field(default_factory=list)  # [{kind, title, artist, position, entry_id}]
    state: str = "completed"
    trigger: str | None = None
    error: str | None = None
    availability: str | None = None  # unavailable, available_again


# --- helpers for the sync engine (services/subscriptions.py) ------------------------------------------------------


def metadata_hash(title: str, artists: list[str] | None, album: str | None) -> str:
    """What an entry's metadata is (title, artists, album), to notice edits between syncs."""
    raw = json.dumps(
        [title or "", list(artists or []), album or ""], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def same_song(a: SubscriptionEntry, b: SubscriptionEntry) -> bool:
    """Whether two entries name the same song (another upload or edition of it)."""
    if not a.title or fold(a.title) != fold(b.title):
        return False
    first = {fold(x) for x in a.artists or []}
    second = {fold(x) for x in b.artists or []}
    return not first or not second or bool(first & second)


def previous_title(db: Session, sub: SourceSubscription, run: SourceSyncRun) -> str | None:
    """The playlist's title at the source as the last completed sync saw it."""
    report = db.scalar(
        select(SourceSyncRun.report)
        .where(SourceSyncRun.subscription_id == sub.id, SourceSyncRun.state == "completed",
               SourceSyncRun.id != run.id)
        .order_by(SourceSyncRun.created_at.desc())
        .limit(1)
    )  # fmt: skip
    title = (report or {}).get("source_title") if isinstance(report, dict) else None
    return str(title) if title else None


def change_item(kind: str, entry: SubscriptionEntry, **extra: object) -> dict[str, Any]:
    """One item of a run's ``report["changes"]`` (names and ids only)."""
    item: dict[str, Any] = {"kind": kind, "entry_id": str(entry.id) if entry.id else None,
                            "title": (entry.title or "")[:500],
                            "artist": ", ".join(entry.artists or [])[:500] or None, "position": entry.position}  # fmt: skip
    item.update({k: v for k, v in extra.items() if v is not None})
    return item


def acquisition_room(db: Session, owner: User) -> Any:
    """How many more automatic acquisitions the shared limiter allows the owner now (``collections.limits.Room``)."""
    from sonara.services.collections import limits

    return limits.count_room(db, user_id=owner.id)


def acquisition_origin(sub: SourceSubscription, entry: SubscriptionEntry) -> dict[str, object]:
    """``download_jobs.origin`` of an automatic acquisition Watch asked for."""
    return {"kind": "watch_playlist", "subscription_id": str(sub.id), "subscription_entry_id": str(entry.id),
            "automatic": True}  # fmt: skip


def deferred_notice(db: Session, owner: User, sub: SourceSubscription, count: int) -> None:
    """One notice a day per subscription that its automatic downloads wait for the shared limit."""
    songs = "song waits" if count == 1 else "songs wait"
    with contextlib.suppress(NotSupported):
        notify.send(db, owner, "monitoring_problem", subject_key=f"playlist-deferred:{sub.id}",
                    variant=clock.today_utc().isoformat(), title=f"Downloads from “{sub.name}” are waiting",
                    body=f"{count} {songs} for the automatic acquisition limit. Sonara tries again at the next sync.",
                    link="/watch/playlists", data={"subscription_id": str(sub.id)})  # fmt: skip


def wishlist_entry(
    db: Session, owner: User, sub: SourceSubscription, entry: SubscriptionEntry, *, done: int
) -> int:
    """Add an eligible entry to the owner's wishlist (origin ``playlist``). Returns 1 when it went there."""
    from sonara.services.external_discovery import wishlist

    if done >= WISHLIST_PER_RUN:
        entry.message = (
            f"Waiting for the next sync: at most {WISHLIST_PER_RUN} songs go to the wishlist per sync."
        )
        return 0
    artists = [a for a in entry.artists or [] if a and a.strip()]
    if not artists:
        entry.message = "Not added to the wishlist: the source names no artist."
        return 0
    wanted = fold(entry.title)
    names = {fold(a) for a in artists}
    already = any(
        fold(title) == wanted and (not names or names & {fold(a) for a in item_artists or []})
        for title, item_artists in db.execute(
            select(WishlistItem.title, WishlistItem.artists).where(
                WishlistItem.user_id == owner.id, WishlistItem.status != "dismissed",
                func.lower(WishlistItem.title) == entry.title.strip().lower())
        ).all()
    )  # fmt: skip
    if not already:
        try:
            with db.begin_nested():
                wishlist.add(db, owner, title=entry.title, artists=artists, album=entry.album, origin="playlist",
                             note=f"From “{sub.name}”", duration_ms=entry.duration_ms, isrc=entry.isrc)  # fmt: skip
        except ValidationFailed:
            entry.message = "Not added to the wishlist: a title and an artist are needed."
            return 0
    entry.status, entry.message = "wishlisted", None
    return 1


def fill_discovery(db: Session, sub: SourceSubscription) -> int:
    """Fill the discovery playlist's slots whose entries are in the library now. Returns how many."""
    if sub.discovery_playlist_id is None:
        return 0
    rows = db.execute(
        select(SubscriptionEntry, PlaylistEntry)
        .join(PlaylistEntry, PlaylistEntry.id == SubscriptionEntry.discovery_entry_id)
        .where(SubscriptionEntry.subscription_id == sub.id, SubscriptionEntry.status == "matched",
               SubscriptionEntry.track_id.is_not(None), PlaylistEntry.playlist_id == sub.discovery_playlist_id,
               PlaylistEntry.track_id.is_(None))
    ).all()  # fmt: skip
    for entry, slot in rows:
        slot.track_id = entry.track_id
    if rows:
        _touch(db, sub.discovery_playlist_id)
    return len(rows)


def _touch(db: Session, playlist_id: uuid.UUID) -> None:
    from sonara.services import playlists as playlist_service

    db.flush()
    playlist = db.get(Playlist, playlist_id)
    if playlist is not None:
        playlist_service._touch(db, playlist)


def _append_discovery(db: Session, playlist: Playlist, sub: SourceSubscription,
                      entries: list[SubscriptionEntry]) -> int:  # fmt: skip
    """Append entries (not in the library yet) to the discovery playlist."""
    if not entries:
        return 0
    last = db.scalar(select(func.max(PlaylistEntry.position)).where(
        PlaylistEntry.playlist_id == playlist.id, ~PlaylistEntry.position.startswith("~")))  # fmt: skip
    for entry, key in zip(entries, keys_after(last, len(entries)), strict=True):
        slot = PlaylistEntry(playlist_id=playlist.id, position=key, added_by_id=sub.owner_id,
                             title_snapshot=entry.title[:500],
                             artist_snapshot=", ".join(entry.artists or [])[:500] or None)  # fmt: skip
        db.add(slot)
        db.flush()
        entry.discovery_entry_id = slot.id
    _touch(db, playlist.id)
    return len(entries)


def _not_in_library(db: Session, sub: SourceSubscription, ids: list[uuid.UUID] | None,
                    limit: int) -> list[SubscriptionEntry]:  # fmt: skip
    stmt = select(SubscriptionEntry).where(
        SubscriptionEntry.subscription_id == sub.id, SubscriptionEntry.removed_at.is_(None),
        SubscriptionEntry.status.in_(_NOT_IN_LIBRARY), SubscriptionEntry.discovery_entry_id.is_(None))  # fmt: skip
    if ids is not None:
        stmt = stmt.where(SubscriptionEntry.id.in_(ids))
    return list(db.scalars(stmt.order_by(SubscriptionEntry.position).limit(limit)))


# --- after each sync ------------------------------------------------------------------------------------------------


def _counts(run: SourceSyncRun) -> dict[str, int]:
    return {kind: int(getattr(run, kind) or 0) for kind in CHANGE_KINDS}


def _previous(db: Session, sub: SourceSubscription, run: SourceSyncRun) -> SourceSyncRun | None:
    return db.scalar(
        select(SourceSyncRun)
        .where(SourceSyncRun.subscription_id == sub.id, SourceSyncRun.id != run.id,
               SourceSyncRun.state.in_(("completed", "failed")), SourceSyncRun.created_at <= run.created_at)
        .order_by(SourceSyncRun.created_at.desc())
        .limit(1)
    )  # fmt: skip


def _gone(run: SourceSyncRun | None) -> bool:
    return (
        run is not None and run.state == "failed" and (run.report or {}).get("availability") == "unavailable"
    )


_PHRASES = {"added": "{n} added", "removed": "{n} removed", "reordered": "{n} moved", "replaced": "{n} replaced",
            "newly_available": "{n} available again", "metadata_changed": "{n} edited"}  # fmt: skip


def summary(counts: dict[str, int]) -> str:
    """ "3 added, 1 removed" (plain words for notifications)."""
    parts = [_PHRASES[k].format(n=counts[k]) for k in CHANGE_KINDS if counts.get(k)]
    return ", ".join(parts)


def after_sync(db: Session, subscription: SourceSubscription, run: SourceSyncRun) -> None:
    """Called by ``services/subscriptions.py`` after each sync run (WM wires it): classify, notify, apply
    behaviours."""
    sub = subscription
    owner = db.get(User, sub.owner_id)
    if owner is None:
        return
    previous = _previous(db, sub, run)
    if run.state == "failed":
        if _gone(run) and not _gone(previous):
            _tell(db, owner, sub, run, {}, available=False)
        return
    counts = _counts(run)
    back = _gone(previous)
    if back:
        run.report = {**(run.report or {}), "availability": "available_again"}
    if sub.discovery_playlist_id is not None:
        _maintain_discovery(db, sub, run)
    if any(counts.values()) or back:
        _tell(db, owner, sub, run, counts, available=True if back else None)


def _maintain_discovery(db: Session, sub: SourceSubscription, run: SourceSyncRun) -> None:
    playlist = db.get(Playlist, sub.discovery_playlist_id) if sub.discovery_playlist_id else None
    if playlist is None or playlist.owner_id != sub.owner_id:
        sub.discovery_playlist_id = None
        return
    ids: list[uuid.UUID] = []
    for item in (run.report or {}).get("changes") or []:
        if (
            isinstance(item, dict)
            and item.get("kind") in ("added", "replaced", "newly_available")
            and item.get("entry_id")
        ):
            try:
                ids.append(uuid.UUID(str(item["entry_id"])))
            except ValueError:
                continue
    if ids:
        _append_discovery(db, playlist, sub, _not_in_library(db, sub, ids, len(ids)))
    fill_discovery(db, sub)


def _tell(db: Session, owner: User, sub: SourceSubscription, run: SourceSyncRun, counts: dict[str, int], *,
          available: bool | None) -> None:  # fmt: skip
    payload: dict[str, Any] = {"subscription_id": sub.id, "playlist_id": sub.playlist_id, "sync_run_id": run.id,
                               **{k: counts.get(k, 0) for k in CHANGE_KINDS}}  # fmt: skip
    if available is not None:
        payload["available"] = available
    events.emit_user(db, "watch.playlist_changed", owner.id, payload)
    details: dict[str, Any] = {"subscription_id": str(sub.id), "name": sub.name, "sync_run_id": str(run.id),
                               **{k: v for k, v in counts.items() if v}}  # fmt: skip
    if available is not None:
        details["available"] = available
    history.record(db, "playlist_changed", user_id=owner.id, details=details)
    if not sub.notify_changes:
        return
    if available is False:
        title = f"“{sub.name}” isn't available any more"
        body = "The source no longer lists this playlist (it may be private or deleted). Nothing in your library changed."
    elif available is True and not any(counts.values()):
        title, body = f"“{sub.name}” is available again", None
    else:
        title, body = f"“{sub.name}” changed", summary(counts).capitalize() + "."
    with contextlib.suppress(NotSupported):
        notify.send(db, owner, "playlist_changed", subject_key=f"playlist:{sub.id}", variant=str(run.id), title=title,
                    body=body, link="/watch/playlists", data={"subscription_id": str(sub.id)})  # fmt: skip
    new = counts.get("added", 0) + counts.get("replaced", 0)
    if new:
        events.publish(
            db, [owner.id], "watch.discoveries_changed", {"count": new, "kinds": ["playlist_change"]}
        )


# --- reads and settings ---------------------------------------------------------------------------------------------


def _behaviours(sub: SourceSubscription, own_playlist: bool) -> list[str]:
    out = []
    if sub.notify_changes:
        out.append("notify")
    if sub.playlist_id is not None:
        out.append("sync" if own_playlist else "import")
    if sub.acquisition_mode == "wishlist":
        out.append("wishlist")
    elif sub.acquisition_mode in ("manual_approval", "automatic"):
        out.append("acquire")
    if sub.discovery_playlist_id is not None:
        out.append("discovery_playlist")
    return out


def _view(db: Session, sub: SourceSubscription) -> WatchedPlaylist:
    entries = int(db.scalar(select(func.count()).select_from(SubscriptionEntry).where(
        SubscriptionEntry.subscription_id == sub.id, SubscriptionEntry.removed_at.is_(None))) or 0)  # fmt: skip
    last = db.scalar(select(SourceSyncRun).where(SourceSyncRun.subscription_id == sub.id,
                                                  SourceSyncRun.state.in_(("completed", "failed")))
                     .order_by(SourceSyncRun.created_at.desc()).limit(1))  # fmt: skip
    completed = last if last is not None and last.state == "completed" else db.scalar(
        select(SourceSyncRun).where(SourceSyncRun.subscription_id == sub.id, SourceSyncRun.state == "completed")
        .order_by(SourceSyncRun.created_at.desc()).limit(1))  # fmt: skip
    playlist = db.get(Playlist, sub.playlist_id) if sub.playlist_id else None
    discovery = db.get(Playlist, sub.discovery_playlist_id) if sub.discovery_playlist_id else None
    own = playlist is not None and playlist.kind != "source_managed"
    return WatchedPlaylist(
        subscription_id=sub.id, name=sub.name, provider=sub.provider, entries=entries,
        notify_changes=sub.notify_changes, acquisition_mode=sub.acquisition_mode, playlist_id=sub.playlist_id,
        discovery_playlist_id=sub.discovery_playlist_id, last_synced_at=sub.last_sync_at,
        last_changes=_counts(completed) if completed is not None else {}, limits=LIMITS.get(sub.provider),
        source_url=sub.source_url, mode=sub.mode, removal_policy=sub.removal_policy, enabled=sub.enabled,
        acquisition_origin=sub.acquisition_origin, playlist_name=playlist.name if playlist else None,
        syncs_into_own_playlist=own, discovery_playlist_name=discovery.name if discovery else None,
        last_error=sub.last_error, available=not _gone(last), behaviours=_behaviours(sub, own),
    )  # fmt: skip


def list_watched(
    db: Session, user: User, *, limit: int = 50, cursor: str | None = None
) -> Page[WatchedPlaylist]:
    """``GET /watch/playlists/external``: the person's playlist subscriptions."""
    stmt = select(SourceSubscription).where(SourceSubscription.owner_id == user.id)
    if cursor:
        name, raw_id = decode_cursor(cursor, 2)
        try:
            after = uuid.UUID(str(raw_id))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["invalid cursor"]}) from exc
        stmt = stmt.where(or_(SourceSubscription.name > str(name),
                              and_(SourceSubscription.name == str(name), SourceSubscription.id > after)))  # fmt: skip
    rows = list(db.scalars(stmt.order_by(SourceSubscription.name, SourceSubscription.id).limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = encode_cursor([rows[-1].name, str(rows[-1].id)]) if more and rows else None
    return Page([_view(db, sub) for sub in rows], next_cursor)


# --- the cap and the profile's behaviours -------------------------------------------------------------------------


def monitored(sub: SourceSubscription) -> bool:
    """Whether Watch acts on a subscription (it counts against ``watch.max_monitored_playlists_per_user``): it tells
    about the playlist's changes, keeps a discovery playlist for it, or acquires (or wishlists) what Watch chose."""
    return bool(sub.notify_changes or sub.discovery_playlist_id is not None
                or (sub.acquisition_origin == "watch" and sub.acquisition_mode != "none"))  # fmt: skip


def _monitored_count(db: Session, user_id: uuid.UUID, *, besides: uuid.UUID | None = None) -> int:
    stmt = select(func.count()).select_from(SourceSubscription).where(
        SourceSubscription.owner_id == user_id,
        or_(SourceSubscription.notify_changes.is_(True), SourceSubscription.discovery_playlist_id.is_not(None),
            and_(SourceSubscription.acquisition_origin == "watch", SourceSubscription.acquisition_mode != "none")),
    )  # fmt: skip
    if besides is not None:
        stmt = stmt.where(SourceSubscription.id != besides)
    return int(db.scalar(stmt) or 0)


def usage(db: Session, user: User) -> dict[str, int]:
    """``{count, maximum}``: the person's playlists Watch acts on, and the server's cap."""
    return {
        "count": _monitored_count(db, user.id),
        "maximum": int(watch_settings(db).max_monitored_playlists_per_user),
    }


def check_cap(db: Session, user: User, sub: SourceSubscription) -> None:
    """Refuse (Conflict, ``details={"limit": "max_monitored_playlists_per_user", "maximum": n}``, like the other Watch
    caps) when turning Watch on for ``sub`` would pass the person's cap. Playlists already watched don't need room."""
    maximum = int(watch_settings(db).max_monitored_playlists_per_user)
    if _monitored_count(db, user.id, besides=sub.id) + 1 > maximum:
        raise Conflict(f"You can watch at most {maximum} external playlists.",
                       details={"limit": CAP_SETTING, "maximum": maximum})  # fmt: skip


def profile_behaviours(db: Session, user: User) -> list[str]:
    """The playlist behaviours the person's monitoring profile names (``playlist_behaviour`` through
    ``watch.profiles.resolve``: their default monitoring profile, or the library defaults), limited to
    :data:`PROFILE_BEHAVIOURS`. Empty when they chose none: the server's default changes nothing about subscribing."""
    from sonara.services.watch import profiles

    if not user.has_permission("collections.use"):
        return []
    setting = profiles.resolve(db, user, keys=["playlist_behaviour"]).get("playlist_behaviour")
    if setting is None or setting.source == "server" or not isinstance(setting.value, list):
        return []
    return [b for b in PROFILE_BEHAVIOURS if b in setting.value]


def profile_acquisition(user: User, behaviours: list[str]) -> str | None:
    """The acquisition mode a subscription gets from the profile's behaviours when the person didn't choose one:
    ``automatic`` (with ``acquisition.request``; through the shared limiter), else ``wishlist``; None when the profile
    names neither."""
    if "acquire" in behaviours and user.has_permission("acquisition.request"):
        return "automatic"
    if "acquire" in behaviours or "wishlist" in behaviours:
        return "wishlist"
    return None


def apply_profile(db: Session, user: User, sub: SourceSubscription, behaviours: list[str]) -> list[str]:
    """After subscribing: turn on what the profile's behaviours name (notifications about changes, the separate
    discovery playlist), within the person's cap; at the cap they stay off (the subscription itself is kept).
    Returns what was turned on."""
    wanted: list[str] = [b for b in ("notify", "discovery_playlist") if b in behaviours]
    if not wanted:
        return []
    if not monitored(sub):
        try:
            check_cap(db, user, sub)
        except Conflict:
            return []
    if "notify" in wanted:
        sub.notify_changes = True
    if "discovery_playlist" in wanted:
        _discovery(db, user, sub, True)
    db.flush()
    return wanted


def _subscription(db: Session, user: User, subscription_id: uuid.UUID) -> SourceSubscription:
    sub = db.get(SourceSubscription, subscription_id)
    if sub is None or sub.owner_id != user.id:
        raise NotFound("Subscription not found.")
    return sub


def update(db: Session, user: User, subscription_id: uuid.UUID, changes: dict[str, Any]) -> WatchedPlaylist:
    """``PATCH /watch/playlists/external/{id}``: ``notify_changes``, ``acquisition_mode``, ``discovery_playlist``
    (bool: create or stop the separate playlist), ``playlist_id``."""
    from sonara.services import subscriptions

    sub = _subscription(db, user, subscription_id)
    mode = changes.get("acquisition_mode")
    if not monitored(sub):
        acquires = mode is not None and mode != "none"
        if changes.get("notify_changes") or changes.get("discovery_playlist") or acquires:
            check_cap(db, user, sub)  # turning Watch on for this playlist needs room under the cap
    if changes.get("notify_changes") is not None:
        sub.notify_changes = bool(changes["notify_changes"])
    if mode is not None:
        if sub.mode == "metadata_only" and mode != "none":
            raise ValidationFailed({"acquisition_mode": ["this subscription only reads metadata; change its mode on "
                                                         "the Subscriptions page first"]})  # fmt: skip
        if mode == "wishlist":  # nothing is downloaded: no acquisition permission needed
            sub.acquisition_mode = mode
        else:
            subscriptions.update_subscription(db, user, sub, {"acquisition_mode": mode})
        sub.acquisition_origin = "watch"
    if "playlist_id" in changes:
        _sync_into(db, user, sub, changes["playlist_id"])
    if changes.get("discovery_playlist") is not None:
        _discovery(db, user, sub, bool(changes["discovery_playlist"]))
    db.flush()
    return _view(db, sub)


def _sync_into(db: Session, user: User, sub: SourceSubscription, playlist_id: uuid.UUID | None) -> None:
    """Sync into one of the person's own playlists (``playlist_id``), or into a new synchronized copy (None). The
    playlist it synced into before stays, as an ordinary playlist."""
    from sonara.services import playlists as playlist_service
    from sonara.services import subscriptions

    current = db.get(Playlist, sub.playlist_id) if sub.playlist_id else None
    if playlist_id is None:
        if current is not None and current.kind == "source_managed":
            return
        playlist = playlist_service.create_playlist(db, user, name=sub.name[:200],
                                                    description=f"Synchronized from {subscriptions._label(sub.provider)}.")  # fmt: skip
        playlist.kind = "source_managed"
    else:
        chosen = db.get(Playlist, playlist_id)
        if chosen is None or chosen.owner_id != user.id:
            raise NotFound("Playlist not found.")
        playlist = chosen
        if current is not None and current.id == playlist.id:
            return
        if playlist.kind not in ("custom", "imported"):
            raise ValidationFailed({"playlist_id": ["choose one of your own ordinary playlists (not a smart, "
                                                    "synchronized or generated one)"]})  # fmt: skip
        sub.removal_policy = (
            "keep"  # never take songs out of the person's playlist unless they choose it later
        )
    if current is not None and current.kind == "source_managed":
        current.kind = "custom"  # the earlier synchronized copy stays, as an ordinary playlist
    db.execute(sql_update(SubscriptionEntry).where(SubscriptionEntry.subscription_id == sub.id)
               .values(playlist_entry_id=None, synced_at=None))  # fmt: skip
    sub.playlist_id = playlist.id
    db.flush()
    subscriptions.rebuild_playlist(db, sub)


def _discovery(db: Session, user: User, sub: SourceSubscription, on: bool) -> None:
    """Start (a new playlist, seeded with the entries not in the library yet) or stop (the playlist stays, as an
    ordinary playlist) the separate discovery playlist."""
    from sonara.services import playlists as playlist_service

    if not on:
        sub.discovery_playlist_id = None
        return
    if sub.discovery_playlist_id is not None and db.get(Playlist, sub.discovery_playlist_id) is not None:
        return
    playlist = playlist_service.create_playlist(
        db, user, name=f"{sub.name}: new finds"[:200],
        description=f"Songs from “{sub.name}” that aren't in your library yet. Sonara Watch adds new ones "
        "after each sync and fills them in once they're in your library.",
    )  # fmt: skip
    sub.discovery_playlist_id = playlist.id
    db.execute(sql_update(SubscriptionEntry).where(SubscriptionEntry.subscription_id == sub.id)
               .values(discovery_entry_id=None))  # fmt: skip
    db.flush()
    _append_discovery(db, playlist, sub, _not_in_library(db, sub, None, DISCOVERY_SEED))


def changes(db: Session, user: User, subscription_id: uuid.UUID, *, limit: int = 20,
            cursor: str | None = None) -> Page[PlaylistChange]:  # fmt: skip
    """``GET /watch/playlists/external/{id}/changes``: change history, newest first."""
    sub = _subscription(db, user, subscription_id)
    stmt = select(SourceSyncRun).where(SourceSyncRun.subscription_id == sub.id,
                                       SourceSyncRun.state.in_(("completed", "failed")))  # fmt: skip
    if cursor:
        at, raw_id = decode_cursor(cursor, 2)
        try:
            moment, after = datetime.fromisoformat(str(at)), uuid.UUID(str(raw_id))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["invalid cursor"]}) from exc
        stmt = stmt.where(or_(SourceSyncRun.created_at < moment,
                              and_(SourceSyncRun.created_at == moment, SourceSyncRun.id < after)))  # fmt: skip
    rows = list(
        db.scalars(stmt.order_by(SourceSyncRun.created_at.desc(), SourceSyncRun.id.desc()).limit(limit + 1))
    )
    more = len(rows) > limit
    rows = rows[:limit]
    items = []
    for run in rows:
        report = run.report if isinstance(run.report, dict) else {}
        listed = [i for i in report.get("changes") or [] if isinstance(i, dict)]
        items.append(PlaylistChange(run_id=run.id, at=run.finished_at or run.created_at, counts=_counts(run),
                                    items=listed, state=run.state, trigger=run.trigger, error=run.error,
                                    availability=report.get("availability")))  # fmt: skip
    next_cursor = (
        encode_cursor([rows[-1].created_at.isoformat(), str(rows[-1].id)]) if more and rows else None
    )
    return Page(items, next_cursor)


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``playlists`` (kind ``playlist_change``, key ``entry:<id>``)."""
    floor = clock.now() - timedelta(days=INBOX_DAYS)
    after = max(since, floor) if since is not None else floor
    rows = db.execute(
        select(SubscriptionEntry, SourceSubscription)
        .join(SourceSubscription, SourceSubscription.id == SubscriptionEntry.subscription_id)
        .where(SourceSubscription.owner_id == user.id, SourceSubscription.notify_changes.is_(True),
               SubscriptionEntry.removed_at.is_(None), SubscriptionEntry.status.in_(_NOT_IN_LIBRARY),
               SubscriptionEntry.first_seen_at > after)
        .order_by(SubscriptionEntry.first_seen_at.desc(), SubscriptionEntry.id.desc())
        .limit(limit)
    ).all()  # fmt: skip
    out = []
    for entry, sub in rows:
        artist = ", ".join(entry.artists or []) or None
        subtitle = f"{artist} · new in “{sub.name}”" if artist else f"New in “{sub.name}”"
        out.append(InboxItem(
            item_key=item_key("entry", entry.id), kind="playlist_change", title=entry.title, subtitle=subtitle,
            source="playlists", observed_at=entry.first_seen_at,
            reasons=[InboxReason("watches_playlist", f"New in “{sub.name}”, a playlist you watch.")],
            actions=["view_source", "dismiss", "snooze"],
            details={"subscription_id": str(sub.id), "subscription_name": sub.name, "provider": sub.provider,
                     "status": entry.status},
        ))  # fmt: skip
    return out


__all__ = ["BEHAVIOURS", "CHANGE_KINDS", "PROFILE_BEHAVIOURS", "PlaylistChange", "WatchedPlaylist", "after_sync",
           "apply_profile", "changes", "check_cap", "inbox_items", "list_watched", "monitored", "profile_acquisition",
           "profile_behaviours", "update", "usage"]  # fmt: skip
