"""What goes into the queue: finished plays and loved tracks of people who connected an account, at once and without
asking anyone outside.

:func:`enqueue` is called by ``playback`` when a play starts and when it's over and counts (its player said so, or it
went silent), **also when the person keeps no history in Sonara**. It costs one lookup for people without an account, never raises and never undoes
anything of the play (its own savepoint). What decides:

1. The server lets this service get plays, the account isn't paused, and the person isn't a demo guest.
2. With Sonara's history off, only when the person turned on ``insights.share_plays_with_services``.
3. A play Sonara counts (``counted``; without an event of its own it's worked out here) that also follows the service's
   rule (``registry.long_enough``).
4. Not during a private session, not from a Subsonic app and not an explicit track, as the account's switches say.
   Plays of Subsonic apps are off by default because most of these apps send plays to the same services themselves.
5. It started after the account was connected, and after the last time history was deleted (``plays_from``).

A play is queued once per account and event (``uq_scrobble_queue_account_event``). One that goes on on another device or
after a reload is several events with one start, and still one play: what is there with this start isn't queued again.
It's kept with its exact start and the names as
they are now, so whatever is sent again later is exactly the same. A play that can't be sent at all (no artist, too old)
is kept as refused or expired: the person sees it on the page instead of wondering.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, delete, literal, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import ScrobbleAccount, ScrobbleItem, Track, User
from sonara.services import demo, private_sessions
from sonara.services.insights import preferences as insights_preferences
from sonara.services.library.catalog import UNKNOWN_ARTIST
from sonara.services.scrobble import config, registry
from sonara.worker import dispatch

logger = logging.getLogger("sonara.scrobble")

__all__ = [
    "NOW_PLAYING_TASK",
    "SEND_TASK",
    "Play",
    "enqueue",
    "export",
    "history_deleted",
    "loved",
    "names",
    "tracks_forgotten",
    "wake",
]

SEND_TASK = "scrobble.send"
NOW_PLAYING_TASK = "scrobble.now_playing"
_FIRST = "scrobble:first:"
FUTURE_SLACK = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class Play:
    """A play that started or ended, as ``playback`` knows it after its own checks and corrections."""

    client_event_id: str
    track_id: uuid.UUID
    started_at: datetime  # corrected, exact; of its first part when it went on elsewhere
    played_ms: int  # of all its parts, and never more than the clock allows
    final: bool
    # Sonara's answer; None when there is no event (the person's history is off)
    counted: bool | None
    # the first report of this play; None when there is no event to tell
    first: bool | None = None
    subsonic: bool = False  # played by a Subsonic app


def enqueue(db: Session, user: User, play: Play) -> None:
    """Hand a report to the person's scrobbling accounts. Never raises; cheap when they have none."""
    if not play.final and play.first is False:
        return
    try:
        with db.begin_nested():
            _enqueue(db, user, play)
    except Exception as exc:  # the play itself goes on: no names or ids in the log, only what kind of error
        logger.warning("a play couldn't be handed to scrobbling", extra={"error": type(exc).__name__})


def _accounts(db: Session, user: User) -> list[ScrobbleAccount]:
    """The accounts that may get something now (on, not paused)."""
    if demo.is_guest(user):
        return []
    rows = db.scalars(select(ScrobbleAccount).where(ScrobbleAccount.user_id == user.id,
                                                    ScrobbleAccount.paused.is_(False))).all()  # fmt: skip
    if not rows:
        return []
    cfg = config.settings(db)
    return [a for a in rows if config.service_on(cfg, a)]


def _enqueue(db: Session, user: User, play: Play) -> None:
    accounts = _accounts(db, user)
    if not accounts:
        return
    if not user.history_enabled and not insights_preferences.get(db, user).share_plays_with_services:
        return
    now = utcnow()
    if play.started_at.tzinfo is None or play.started_at > now + FUTURE_SLACK:
        return
    if not 0 < len(play.client_event_id) <= 64:
        return
    if play.subsonic:
        accounts = [a for a in accounts if a.include_subsonic]
    if play.final and play.counted is False:
        return
    if not accounts:
        return
    track = db.get(Track, play.track_id)
    if track is None:
        return
    if track.explicit:
        accounts = [a for a in accounts if a.include_explicit]
    if accounts and _private(db, user.id, play.started_at):
        accounts = [a for a in accounts if a.include_private]
    if not play.final:
        _announce(db, accounts, track, play, now)
        return
    for account in accounts:
        _queue_play(db, account, track, play, now)


def _private(db: Session, user_id: uuid.UUID, started_at: datetime) -> bool:
    """Whether the play started in a private session."""
    return not db.scalar(
        select(private_sessions.exclude(literal(started_at, DateTime(timezone=True)), literal(user_id)))
    )


def _announce(db: Session, accounts: list[ScrobbleAccount], track: Track, play: Play, now: datetime) -> None:
    """Tell the services what plays now (best effort: nothing is kept or tried again)."""
    accounts = [a for a in accounts if a.now_playing and a.status == "connected"
                and (a.retry_at is None or a.retry_at <= now)]  # fmt: skip
    length = timedelta(milliseconds=track.duration_ms or 600_000)
    if not accounts or play.started_at < now - length:
        return
    if play.first is None and not get_redis().set(
        f"{_FIRST}{accounts[0].user_id}:{play.client_event_id}", "1", nx=True, ex=6 * 3600
    ):
        return
    for account in accounts:
        dispatch.enqueue_after_commit(db, NOW_PLAYING_TASK, queue="interactive", account_id=str(account.id),
                                      track_id=str(track.id), started_at=play.started_at.isoformat())  # fmt: skip


def names(track: Track, service: str) -> dict[str, Any]:
    """A track as a service wants it named; unknown values are left out. Last.fm has one artist per track (the first
    credited one; several run together would make an artist nobody knows), ListenBrainz takes the whole credit."""
    artists = [a for a in track.primary_artists if a.name and a.name != UNKNOWN_ARTIST]
    album = track.album
    album_artist = album.album_artist.name if album is not None else None
    credit = artists[:1] if service == registry.LASTFM else artists
    mbids = [a.musicbrainz_id for a in credit]
    values = {
        "artist": ", ".join(a.name for a in credit) or None,
        "title": track.title,
        "album": album.title if album is not None else None,
        "album_artist": album_artist if album_artist != UNKNOWN_ARTIST else None,
        "duration_ms": track.duration_ms,
        "track_number": track.track_number,
        "recording_mbid": str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
        "release_mbid": str(album.musicbrainz_release_id)
        if album is not None and album.musicbrainz_release_id
        else None,
        "artist_mbids": [str(m) for m in mbids] if mbids and all(mbids) else None,
        "isrc": track.isrc,
    }
    return {k: v for k, v in values.items() if v is not None}


def _queue_play(db: Session, account: ScrobbleAccount, track: Track, play: Play, now: datetime) -> None:
    service = registry.SERVICES[account.service]
    if play.started_at < account.plays_from or not registry.long_enough(
        service, play.played_ms, track.duration_ms
    ):
        return
    if _queued_already(db, account, track, play):
        return
    payload = names(track, account.service)
    expires = now + registry.KEEP_WAITING
    if service.oldest is not None:
        expires = min(expires, play.started_at + service.oldest)
    status, reason = "waiting", None
    if expires <= now:
        status, reason = "expired", "too_old"
    elif not payload.get("artist"):
        status, reason = "refused", "no_artist"
    added = db.execute(
        insert(ScrobbleItem)
        .values(account_id=account.id, kind="play", event_id=play.client_event_id, track_id=track.id,
                started_at=play.started_at, payload=payload, status=status, reason=reason, expires_at=expires,
                finished_at=None if status == "waiting" else now)
        .on_conflict_do_nothing(index_elements=[ScrobbleItem.account_id, ScrobbleItem.event_id])
        .returning(ScrobbleItem.id)
    ).first()  # fmt: skip
    if added is not None and status == "waiting":
        wake(db, account)


def _queued_already(db: Session, account: ScrobbleAccount, track: Track, play: Play) -> bool:
    """Whether another event of this very play is in the queue: an earlier part of it has the same start. Without
    Sonara's history nothing else tells that two devices reported the same play either: then a play of the same track
    that would still have been running isn't another one."""
    window = timedelta(milliseconds=(track.duration_ms or 30_000) if play.counted is None else 1)
    return (
        db.scalar(
            select(ScrobbleItem.id)
            .where(ScrobbleItem.account_id == account.id, ScrobbleItem.kind == "play",
                   ScrobbleItem.track_id == track.id, ScrobbleItem.event_id != play.client_event_id,
                   ScrobbleItem.started_at > play.started_at - window,
                   ScrobbleItem.started_at < play.started_at + window)
            .limit(1)
        )
        is not None
    )  # fmt: skip


def wake(db: Session, account: ScrobbleAccount) -> None:
    """Send what waits for this account once the transaction is committed, unless it has to wait."""
    if account.status != "connected" or account.paused:
        return
    if account.retry_at is not None and account.retry_at > utcnow():
        return  # ``scrobble.tick`` starts it when it's time
    dispatch.enqueue_after_commit(db, SEND_TASK, queue="default", account_id=str(account.id))


def loved(db: Session, user: User, track_id: uuid.UUID, liked: bool) -> None:
    """A track was liked or no longer is: tell the accounts that keep loved tracks in step. Never raises."""
    try:
        with db.begin_nested():
            _loved(db, user, track_id, liked)
    except Exception as exc:
        logger.warning("a loved track couldn't be handed to scrobbling", extra={"error": type(exc).__name__})


def _loved(db: Session, user: User, track_id: uuid.UUID, liked: bool) -> None:
    accounts = [a for a in _accounts(db, user) if a.sync_loved]
    track = db.get(Track, track_id) if accounts else None
    if track is None:
        return
    now = utcnow()
    if track.explicit:
        accounts = [a for a in accounts if a.include_explicit]
    if accounts and _private(db, user.id, now):
        accounts = [a for a in accounts if a.include_private]
    for account in accounts:
        payload = {**names(track, account.service), "loved": liked}
        fields = {"payload": payload, "status": "waiting" if payload.get("artist") else "refused",
                  "reason": None if payload.get("artist") else "no_artist", "attempts": 0, "started_at": now,
                  "expires_at": now + registry.KEEP_WAITING, "sending_at": None,
                  "finished_at": None if payload.get("artist") else now}  # fmt: skip
        # one row per track: liking and unliking again before it was sent only sends what is true now
        db.execute(
            insert(ScrobbleItem)
            .values(account_id=account.id, kind="love", event_id=f"love:{track.id}", track_id=track.id, **fields)
            .on_conflict_do_update(index_elements=[ScrobbleItem.account_id, ScrobbleItem.event_id], set_=fields)
        )  # fmt: skip
        wake(db, account)


# --- what goes again ----------------------------------------------------------------------------------------------


def _mine(user_id: uuid.UUID) -> Any:
    return ScrobbleItem.account_id.in_(select(ScrobbleAccount.id).where(ScrobbleAccount.user_id == user_id))


def history_deleted(db: Session, user_id: uuid.UUID, *, since: datetime | None = None) -> int:
    """The person deleted their listening history (``since`` None: all of it): what was queued of it goes, sent or
    not, and reports of those plays that come in later are never sent. Plays a service already has stay there."""
    plays = [_mine(user_id), ScrobbleItem.kind == "play"]
    if since is not None:
        plays.append(ScrobbleItem.started_at >= since)
    removed = db.execute(delete(ScrobbleItem).where(*plays))
    for account in db.scalars(select(ScrobbleAccount).where(ScrobbleAccount.user_id == user_id)):
        account.plays_from = utcnow()
    db.flush()
    return int(getattr(removed, "rowcount", 0) or 0)


def tracks_forgotten(
    db: Session, user_id: uuid.UUID, *, event_ids: Iterable[str] = (), track_ids: Iterable[uuid.UUID] = ()
) -> int:
    """Single plays were deleted (by their ``client_event_id``, or every play of some tracks): what was queued of them
    goes too."""
    events, tracks = list(event_ids), list(track_ids)
    if not events and not tracks:
        return 0
    which = []
    if events:
        which.append(in_values(ScrobbleItem.event_id, events))
    if tracks:
        which.append(in_values(ScrobbleItem.track_id, tracks))
    removed = db.execute(delete(ScrobbleItem).where(_mine(user_id), ScrobbleItem.kind == "play", or_(*which)))
    return int(getattr(removed, "rowcount", 0) or 0)


def export(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    """The person's part of their data export: accounts without tokens, and what is in the queue."""
    accounts = list(db.scalars(select(ScrobbleAccount).where(ScrobbleAccount.user_id == user_id)
                               .order_by(ScrobbleAccount.created_at)))  # fmt: skip
    out = []
    for account in accounts:
        items = db.scalars(select(ScrobbleItem).where(ScrobbleItem.account_id == account.id)
                           .order_by(ScrobbleItem.started_at))  # fmt: skip
        out.append({
            "service": account.service, "server": account.base_url, "account": account.external_user,
            "status": account.status, "connected_at": utc_iso(account.created_at), "paused": account.paused,
            "now_playing": account.now_playing, "private_sessions": account.include_private,
            "subsonic_apps": account.include_subsonic, "explicit_tracks": account.include_explicit,
            "loved_tracks": account.sync_loved, "plays_sent": account.sent_count,
            "last_sent_at": utc_iso(account.last_sent_at),
            "queue": [{"kind": i.kind, "started_at": utc_iso(i.started_at), "status": i.status, "reason": i.reason,
                       "title": i.payload.get("title"), "artist": i.payload.get("artist")} for i in items],
        })  # fmt: skip
    return {"accounts": out}
