"""WE: following and monitoring by catalog identity (§53.4; decisions 1, 2, 16). Following and monitoring are
independent on the same ``followed_artists`` row: ``followed`` (Discover, following lists, ``artist.followed``) and
``monitoring`` (the Collections mode; ``disabled`` = not monitored). A row exists while either is on; unfollowing
never stops monitoring and stopping monitoring never unfollows. An artist needs no library row: the identity is the
MusicBrainz artist (or provider + external id), ``artist_id`` is optional (WC5, WC6, WC29).

Personal following needs ``library.stream``; monitoring needs ``collections.use`` (checked here, not only in routes).
Caps: ``watch.max_followed_artists_per_user`` for follows, ``collections.max_monitored_artists_per_user`` /
``max_monitored_releases_per_user`` for monitoring (:func:`usage.check_cap`). Nothing here deletes music.

History (``watch/history.record``): ``followed``, ``unfollowed``, ``monitoring_paused``, ``monitoring_resumed`` (plus
Collections' ``artist_monitored``/``artist_unmonitored``). Events: ``artist.followed`` (user),
``artist.monitoring_enabled``/``_disabled`` (user), ``watch.monitoring_paused``/``_resumed`` (user). Real-time
``watch.monitoring_changed`` to the person.

The existing routes keep working on top of this: ``/me/following`` (Discover), ``/artists/{id}/monitor*``,
``/albums/{id}/monitor*``, ``/me/monitored-*``.
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import and_, func, literal, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Artist,
    Collection,
    CollectionJob,
    ExternalCatalogReference,
    FollowedArtist,
    ReleaseGroup,
    User,
)
from sonara.services.watch.base import NotSupported, Page

MonitoringState = Literal["off", "active", "paused"]


@dataclass(slots=True)
class ArtistIdentity:
    """Who to follow or monitor: a library artist, a MusicBrainz artist, or a provider's artist (at least one).
    ``name`` is required when there is no library artist."""

    artist_id: uuid.UUID | None = None
    musicbrainz_artist_id: uuid.UUID | None = None
    provider: str | None = None
    external_id: str | None = None
    name: str | None = None


@dataclass(slots=True)
class FollowView:
    """A person's ``followed_artists`` row as Watch shows it (``id`` is the row's id, the follow id in routes)."""

    id: uuid.UUID
    name: str
    artist_id: uuid.UUID | None
    musicbrainz_artist_id: uuid.UUID | None
    provider: str | None
    external_id: str | None
    artwork_url: str | None
    in_library: bool
    followed: bool
    followed_at: datetime | None
    notify: bool
    monitoring: str  # the Collections mode; "disabled" = not monitored
    monitoring_state: MonitoringState
    monitoring_paused_reason: str | None  # person, cap
    monitoring_started_at: datetime | None
    profile_id: uuid.UUID | None
    collection_id: uuid.UUID | None
    acquisition_mode: str
    last_checked_at: datetime | None  # the artist reference's checked_at (last successful check)
    next_check_at: datetime | None


# --- helpers -----------------------------------------------------------------------------------------------------


def _need(user: User, permission: str) -> None:
    if not user.has_permission(permission):
        raise Forbidden("You don't have permission to do this.", details={"missing": [permission]})


def _state(row: FollowedArtist) -> MonitoringState:
    if row.monitoring == "disabled":
        return "off"
    return "paused" if row.monitoring_paused_at is not None else "active"


def _ref_times(
    db: Session, rows: list[FollowedArtist]
) -> dict[uuid.UUID, tuple[datetime | None, datetime | None]]:
    """Each row's last successful check and next check, from its artist references (one query)."""
    from sonara.services.collections import monitoring

    clauses: list[Any] = []
    artist_ids = {r.artist_id for r in rows if r.artist_id is not None}
    if artist_ids:
        clauses.append(ExternalCatalogReference.artist_id.in_(artist_ids))
    pairs = {pair for r in rows for pair in monitoring._follow_wanted(r)}
    if pairs:
        clauses.append(
            tuple_(ExternalCatalogReference.provider, ExternalCatalogReference.external_id).in_(pairs)
        )
    if not clauses:
        return {}
    refs = list(db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.kind == "artist",
                                                                  or_(*clauses))))  # fmt: skip
    out: dict[uuid.UUID, tuple[datetime | None, datetime | None]] = {}
    for row in rows:
        wanted = set(monitoring._follow_wanted(row))
        mine = [ref for ref in refs if (row.artist_id is not None and ref.artist_id == row.artist_id)
                or (ref.provider, ref.external_id) in wanted]  # fmt: skip
        checked = [when for ref in mine if (when := ref.checked_at or ref.fetched_at) is not None]
        nexts = [ref.next_refresh_at for ref in mine if ref.next_refresh_at is not None]
        out[row.id] = (max(checked) if checked else None, min(nexts) if nexts else None)
    return out


def _views(db: Session, rows: list[FollowedArtist]) -> list[FollowView]:
    times = _ref_times(db, rows)
    views = []
    for row in rows:
        state = _state(row)
        checked, nxt = times.get(row.id, (None, None))
        views.append(FollowView(
            id=row.id, name=row.name, artist_id=row.artist_id, musicbrainz_artist_id=row.musicbrainz_artist_id,
            provider=row.provider, external_id=row.external_id, artwork_url=row.artwork_url,
            in_library=row.artist_id is not None, followed=bool(row.followed), followed_at=row.followed_at,
            notify=bool(row.notify), monitoring=row.monitoring, monitoring_state=state,
            monitoring_paused_reason=row.monitoring_paused_reason if state == "paused" else None,
            monitoring_started_at=row.monitoring_started_at if state != "off" else None, profile_id=row.profile_id,
            collection_id=row.collection_id, acquisition_mode=row.acquisition_mode, last_checked_at=checked,
            next_check_at=nxt if state == "active" else None))  # fmt: skip
    return views


def _view(db: Session, row: FollowedArtist) -> FollowView:
    return _views(db, [row])[0]


def _row(db: Session, user: User, follow_id: uuid.UUID) -> FollowedArtist:
    from sonara.services.external_discovery import following

    return following.get_row(db, user, follow_id)


def _changed(db: Session, user: User, row: FollowedArtist | None, follow_id: uuid.UUID) -> None:
    from sonara.services.watch import events

    state = _state(row) if row is not None else "off"
    events.publish(
        db, [user.id], "watch.monitoring_changed", {"followed_artist_id": follow_id, "state": state}
    )


def _reminders(db: Session, user: User, row: FollowedArtist) -> None:
    """Ask for reminders of the artist's upcoming releases (WN; nothing when that part isn't built)."""
    from sonara.services.watch import reminders

    with contextlib.suppress(NotSupported):
        reminders.ensure_for_follow(db, user, artist_id=row.artist_id,
                                    musicbrainz_artist_id=row.musicbrainz_artist_id)  # fmt: skip


def _own_collection(db: Session, user: User, row: FollowedArtist) -> Collection | None:
    collection = db.get(Collection, row.collection_id) if row.collection_id else None
    return collection if collection is not None and collection.owner_id == user.id else None


def _monitor_settings(settings: dict[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (settings or {}).items() if v is not None}


# --- artists -----------------------------------------------------------------------------------------------------


def list_follows(db: Session, user: User, *, followed: bool | None = None, monitored: bool | None = None,
                 paused: bool | None = None, q: str | None = None, limit: int = 50, cursor: str | None = None,
                 artist_id: uuid.UUID | None = None,
                 musicbrainz_artist_id: uuid.UUID | None = None) -> Page[FollowView]:  # fmt: skip
    """The person's follows and monitored artists (filters combine), by name. Only their own rows. ``artist_id`` /
    ``musicbrainz_artist_id``: the row of one artist (an artist page)."""
    from sonara.services.library.text import fold

    _need(user, "library.stream")
    fa = FollowedArtist
    stmt = select(fa).where(fa.user_id == user.id)
    if followed is not None:
        stmt = stmt.where(fa.followed.is_(followed))
    if monitored is not None:
        stmt = stmt.where(fa.monitoring != "disabled" if monitored else fa.monitoring == "disabled")
    is_paused = and_(fa.monitoring != "disabled", fa.monitoring_paused_at.isnot(None))
    if paused is not None:
        stmt = stmt.where(is_paused if paused else ~is_paused)
    if artist_id is not None or musicbrainz_artist_id is not None:
        same = []
        if artist_id is not None:
            same.append(fa.artist_id == artist_id)
            known = db.scalar(select(Artist.musicbrainz_id).where(Artist.id == artist_id))
            musicbrainz_artist_id = musicbrainz_artist_id or known
        if musicbrainz_artist_id is not None:
            same.append(fa.musicbrainz_artist_id == musicbrainz_artist_id)
        stmt = stmt.where(or_(*same))
    if q and fold(q).strip():
        stmt = stmt.where(fa.name_key.contains(fold(q).strip()[:200], autoescape=True))
    if cursor:
        key, ident = decode_cursor(cursor, 2)
        try:
            stmt = stmt.where(
                tuple_(fa.name_key, fa.id) > tuple_(literal(str(key)), literal(uuid.UUID(str(ident))))
            )
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(db.scalars(stmt.order_by(fa.name_key, fa.id).limit(limit + 1)))
    nxt = encode_cursor([rows[limit - 1].name_key, str(rows[limit - 1].id)]) if len(rows) > limit else None
    return Page(_views(db, rows[:limit]), nxt)


def get_follow(db: Session, user: User, follow_id: uuid.UUID) -> FollowView:
    """One of the person's rows (NotFound for anyone else's)."""
    _need(user, "library.stream")
    return _view(db, _row(db, user, follow_id))


def follow(db: Session, user: User, identity: ArtistIdentity, *, monitor: bool = False,
           settings: dict[str, Any] | None = None) -> FollowView:  # fmt: skip
    """Follow an artist (``followed`` true, ``followed_at`` now); with ``monitor`` also start monitoring with
    ``settings`` (the ``MonitorIn`` keys; needs ``collections.use``). Idempotent per identity. Emits
    ``artist.followed``; records ``followed``; asks WN for reminders of upcoming releases
    (``reminders.ensure_for_follow``, NotSupported tolerated)."""
    from sonara.services.collections import monitoring
    from sonara.services.external_discovery import following

    _need(user, "library.stream")
    if monitor:
        _need(user, "collections.use")
    row = following.follow(db, user, name=identity.name, artist_id=identity.artist_id, provider=identity.provider,
                           external_id=identity.external_id,
                           musicbrainz_artist_id=identity.musicbrainz_artist_id)  # fmt: skip
    if monitor:
        monitoring.monitor_follow(db, user, row, _monitor_settings(settings))
    _reminders(db, user, row)
    _changed(db, user, row, row.id)
    return _view(db, row)


def monitor(db: Session, user: User, identity: ArtistIdentity, settings: dict[str, Any]) -> FollowView:
    """Monitor an artist without following (a new row has ``followed`` false; an existing follow stays followed).
    Needs ``collections.use``; within the monitoring cap."""
    from sonara.services.collections import monitoring
    from sonara.services.external_discovery import following

    _need(user, "collections.use")
    row = following.monitor_row(db, user, artist_id=identity.artist_id,
                                musicbrainz_artist_id=identity.musicbrainz_artist_id, provider=identity.provider,
                                external_id=identity.external_id, name=identity.name)  # fmt: skip
    monitoring.monitor_follow(db, user, row, _monitor_settings(settings))
    _reminders(db, user, row)
    _changed(db, user, row, row.id)
    return _view(db, row)


def update(db: Session, user: User, follow_id: uuid.UUID, changes: dict[str, Any]) -> FollowView:
    """Change ``followed``, ``notify``, ``profile_id`` or the monitoring settings (``MonitorPatch`` keys). Turning
    both following and monitoring off deletes the row (returns the last state)."""
    from sonara.services.collections import monitoring
    from sonara.services.external_discovery import following

    _need(user, "library.stream")
    row = _row(db, user, follow_id)
    settings = dict(changes.get("monitoring") or {})
    if "profile_id" in changes:
        settings["profile_id"] = changes["profile_id"]
    notify = changes.get("notify")
    if settings:
        if settings.get("mode") == "disabled":
            if row.monitoring != "disabled":
                monitoring.stop(db, user, row, actor_id=user.id)
        else:
            _need(user, "collections.use")
            if row.monitoring == "disabled":
                monitoring.monitor_follow(db, user, row, _monitor_settings(settings))
            else:
                monitoring.update_follow(db, user, row, settings)
    if notify is not None:
        if row.monitoring != "disabled":
            monitoring.update_follow(db, user, row, {"notify": notify})
        else:
            row.notify = bool(notify)
            db.flush()
    followed = changes.get("followed")
    if followed is True and not row.followed:
        following.start_following(db, user, row)
        _reminders(db, user, row)
    elif followed is False and row.followed:
        following.stop_following(db, user, row, release=False)
    view = _view(db, row)
    gone = monitoring.release_row(db, row)
    _changed(db, user, None if gone else row, follow_id)
    return view


def unfollow(db: Session, user: User, follow_id: uuid.UUID) -> FollowView | None:
    """Stop following; monitoring continues. None when the row went away (it wasn't monitored)."""
    from sonara.services.external_discovery import following

    _need(user, "library.stream")
    row = _row(db, user, follow_id)
    gone = following.stop_following(db, user, row)
    _changed(db, user, None if gone else row, follow_id)
    return None if gone else _view(db, row)


def stop_monitoring(db: Session, user: User, follow_id: uuid.UUID) -> FollowView | None:
    """Stop monitoring; the follow stays. None when the row went away (it wasn't followed)."""
    from sonara.services.collections import monitoring

    _need(user, "library.stream")
    row = _row(db, user, follow_id)
    if row.monitoring != "disabled":
        monitoring.stop(db, user, row, actor_id=user.id)
    view = _view(db, row)
    gone = monitoring.release_row(db, row)
    _changed(db, user, None if gone else row, follow_id)
    return None if gone else view


def _pause_record(db: Session, user: User, row: FollowedArtist, action: str, reason: str) -> None:
    from sonara.services.watch import events, history

    details = {"artist_id": str(row.artist_id) if row.artist_id else None, "artist": row.name,
               "followed_artist_id": str(row.id), "reason": reason}  # fmt: skip
    history.record(db, action, user_id=user.id, actor_id=user.id, details=details)
    events.emit_user(db, f"watch.{action}", user.id, {
        "followed_artist_id": row.id, "target_id": None, "artist_id": row.artist_id,
        "musicbrainz_artist_id": row.musicbrainz_artist_id, "name": row.name, "reason": reason})  # fmt: skip


def pause(db: Session, user: User, follow_id: uuid.UUID) -> FollowView:
    """Pause monitoring (``monitoring_paused_reason`` person): no refreshes, no notifications, nothing removed.
    Emits ``watch.monitoring_paused``."""
    from sonara.services.collections import service
    from sonara.services.watch import clock

    _need(user, "collections.use")
    row = _row(db, user, follow_id)
    if row.monitoring == "disabled":
        raise Conflict("Monitor this artist first.", details={"reason": "not_monitored"})
    if row.monitoring_paused_at is not None and row.monitoring_paused_reason == "person":
        return _view(db, row)
    if row.monitoring_paused_at is None:
        row.monitoring_paused_at = clock.now()
    row.monitoring_paused_reason = (
        "person"  # a pause the limit made is now the person's: it stays when room frees
    )
    collection = _own_collection(db, user, row)
    if collection is not None and collection.state == "active":
        service.pause(db, user, collection)
    db.flush()
    _pause_record(db, user, row, "monitoring_paused", "person")
    _changed(db, user, row, row.id)
    return _view(db, row)


def resume(db: Session, user: User, follow_id: uuid.UUID) -> FollowView:
    """Resume monitoring the person paused (a cap pause resumes only when there's room). Emits
    ``watch.monitoring_resumed``."""
    from sonara.services.collections import monitoring, service
    from sonara.services.collections.base import require_enabled

    _need(user, "collections.use")
    row = _row(db, user, follow_id)
    if row.monitoring == "disabled":
        raise Conflict("Monitor this artist first.", details={"reason": "not_monitored"})
    if row.monitoring_paused_at is None:
        return _view(db, row)
    cfg = require_enabled(db)
    monitoring._require_monitoring(cfg)
    active = db.scalar(select(func.count()).select_from(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring != "disabled",
        FollowedArtist.monitoring_paused_at.is_(None))) or 0  # fmt: skip
    if active >= cfg.max_monitored_artists_per_user:
        raise Conflict(f"You can monitor at most {cfg.max_monitored_artists_per_user} artists at a time: stop or "
                       "pause another one first.",
                       details={"limit": "max_monitored_artists_per_user",
                                "maximum": cfg.max_monitored_artists_per_user})  # fmt: skip
    reason = row.monitoring_paused_reason or "cap"
    row.monitoring_paused_at, row.monitoring_paused_reason = None, None
    collection = _own_collection(db, user, row)
    if collection is not None and collection.state == "paused":
        service.resume(db, user, collection)
    db.flush()
    monitoring.ensure_follow_refs(db, row)
    _pause_record(db, user, row, "monitoring_resumed", reason)
    _changed(db, user, row, row.id)
    return _view(db, row)


def remove(db: Session, user: User, follow_id: uuid.UUID) -> None:
    """Stop following and monitoring (the row goes; nothing acquired is removed)."""
    from sonara.services.collections import monitoring
    from sonara.services.external_discovery import following

    _need(user, "library.stream")
    row = _row(db, user, follow_id)
    if row.monitoring != "disabled":
        monitoring.stop(db, user, row, actor_id=user.id)
    following.stop_following(db, user, row, release=False)
    monitoring.release_row(db, row)
    _changed(db, user, None, follow_id)


def refresh(db: Session, user: User, follow_id: uuid.UUID) -> CollectionJob | dict[str, Any]:
    """Refresh this artist's catalog soon (rate limited like ``/artists/{id}/refresh-discography``): a ``refresh``
    collection job (``params.follow_id``), or ``{"refreshed_at": …}`` when it was just refreshed. Answers 202."""
    from sonara.services.collections import refresh as collection_refresh

    _need(user, "collections.use")
    return collection_refresh.refresh_follow(db, user, _row(db, user, follow_id))


# --- releases ----------------------------------------------------------------------------------------------------


def monitor_release(db: Session, user: User, release_group_id: uuid.UUID,
                    settings: dict[str, Any]) -> Collection:  # fmt: skip
    """Monitor any release group (owned or not): its ``release_group`` collection (``ReleaseMonitorIn`` keys).
    Needs ``collections.use``; within ``max_monitored_releases_per_user``."""
    from sonara.services.collections import monitoring

    _need(user, "collections.use")
    return monitoring.monitor_release_group(db, user, release_group_id, settings)


def unmonitor_release(db: Session, user: User, release_group_id: uuid.UUID) -> None:
    """Stop monitoring a release group (the collection is archived; nothing acquired is removed)."""
    from sonara.services.collections import monitoring

    _need(user, "collections.use")
    monitoring.unmonitor_release_group(db, user, release_group_id)


def pause_release(db: Session, user: User, release_group_id: uuid.UUID) -> Collection:
    """Pause a monitored release (its collection's state ``paused``)."""
    from sonara.services.collections import monitoring, service

    _need(user, "collections.use")
    return service.pause(db, user, monitoring.monitored_group_collection(db, user, release_group_id))


def resume_release(db: Session, user: User, release_group_id: uuid.UUID) -> Collection:
    """Resume a paused monitored release."""
    from sonara.services.collections import monitoring, service

    _need(user, "collections.use")
    return service.resume(db, user, monitoring.monitored_group_collection(db, user, release_group_id))


def refresh_release(db: Session, user: User, release_group_id: uuid.UUID) -> CollectionJob | dict[str, Any]:
    """Refresh one release group's catalog references soon (202 + a ``refresh`` job of its collection, or
    ``{"refreshed_at": …}``). Needs ``collections.use``."""
    from sonara.services.collections import monitoring
    from sonara.services.collections import refresh as collection_refresh

    _need(user, "collections.use")
    return collection_refresh.refresh_group(db, user,
                                            monitoring.monitored_group_collection(db, user, release_group_id))  # fmt: skip


def release_monitoring(db: Session, user: User, release_group_id: uuid.UUID) -> dict[str, Any]:
    """``GET /watch/releases/{id}/monitoring``: whether the person monitors this release group on its own (its
    collection's mode and state), whether an artist they monitor covers it, and its last and next check."""
    from sonara.services.collections import monitoring
    from sonara.services.collections.base import settings as collection_settings

    _need(user, "collections.use")
    group = db.get(ReleaseGroup, release_group_id)
    if group is None:
        raise NotFound("Release not found.")
    cfg = collection_settings(db)
    collection = monitoring.group_collection(db, user, group.id)
    monitored = (
        collection is not None and collection.monitoring != "disabled" and collection.state != "archived"
    )
    covering = None
    clauses = []
    if group.artist_id is not None:
        clauses.append(FollowedArtist.artist_id == group.artist_id)
    if group.musicbrainz_artist_id is not None:
        clauses.append(FollowedArtist.musicbrainz_artist_id == group.musicbrainz_artist_id)
    if clauses:
        covering = db.scalar(select(FollowedArtist).where(
            FollowedArtist.user_id == user.id, FollowedArtist.monitoring.notin_(("disabled", "selected")),
            or_(*clauses)).limit(1))  # fmt: skip
    refs = list(db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.kind == "release_group", ExternalCatalogReference.release_group_id == group.id)))  # fmt: skip
    checked = [when for ref in refs if (when := ref.checked_at or ref.fetched_at) is not None]
    nexts = [ref.next_refresh_at for ref in refs if ref.next_refresh_at is not None]
    errors = [ref.last_error for ref in refs if ref.failures and ref.last_error]
    return {
        "release_group_id": group.id, "title": group.title, "monitored": monitored,
        "collection_id": collection.id if collection is not None else None,
        "mode": collection.monitoring if monitored and collection is not None else None,
        "state": collection.state if collection is not None else None,
        "acquisition_mode": collection.acquisition_mode if collection is not None else None,
        "preferred_edition_id": collection.edition_id if collection is not None else None,
        "covered_by": {"followed_artist_id": covering.id, "name": covering.name,
                       "paused": covering.monitoring_paused_at is not None} if covering is not None else None,
        "has_catalog_identity": bool(refs) or group.musicbrainz_release_group_id is not None,
        "last_checked_at": max(checked) if checked else None,
        "next_check_at": min(nexts) if nexts and monitored and collection is not None and collection.state == "active" else None,
        "last_error": errors[0] if errors else None,
        "server": {"monitoring_enabled": cfg.monitoring_enabled,
                   "max_monitored_releases_per_user": cfg.max_monitored_releases_per_user,
                   "monitored_releases": monitoring.monitored_release_count(db, user.id)},
    }  # fmt: skip


def enrollment_candidates(db: Session, user: User, *, rules: dict[str, Any] | None = None,
                          limit: int = 50) -> list[dict[str, Any]]:  # fmt: skip
    """Preview automatic enrollment for the person (``collections/enroll.candidates``, extended rules: listening
    duration, statistics favourite, artist followed, recommendation approved, Flow): ``[{artist_id,
    musicbrainz_artist_id, name, rule, reason, action: enroll|propose|over_limit}]``. Nothing is enrolled."""
    from sonara.services.collections import enroll

    _need(user, "collections.use")
    return enroll.preview(db, user, rules=rules, limit=limit)


__all__ = [
    "ArtistIdentity",
    "FollowView",
    "enrollment_candidates",
    "follow",
    "get_follow",
    "list_follows",
    "monitor",
    "monitor_release",
    "pause",
    "pause_release",
    "refresh",
    "refresh_release",
    "release_monitoring",
    "remove",
    "resume",
    "resume_release",
    "stop_monitoring",
    "unfollow",
    "unmonitor_release",
    "update",
]
