"""Plays and now playing from Subsonic apps (Phase 39): ``scrobble``, ``reportPlayback`` and ``getNowPlaying``.

**Sessions.** What an app plays lives in Redis, one session per person and app (``c``):
``subsonic:np:{user id}:{app}`` holds the track, the kind of session (``report`` from ``reportPlayback``, ``scrobble``
from ``scrobble`` with ``submission=false``), the last reported state, position and rate, when this play started and
how long it has been playing. A sorted set (``subsonic:np:index``, scored by expiry) lists the live sessions so
``getNowPlaying`` reads them without scanning Redis. Nothing here is durable: a session is now-playing information.

**The clock** (OpenSubsonic ``playbackReport``) is the server's: it runs only while the state is ``playing``, at the
reported rate, from one report to the next. ``starting`` begins a new play (also of the same song: repeat one),
``stopped`` or a report about another song ends the current one. A session is dropped 30 minutes after its planned
end; a play is never assumed complete before ``stopped`` (an app that disappears records nothing; apps that were
offline scrobble instead).

**Plays** go through ``playback.record_event`` (Sonara's own threshold, completion, history switch and idempotency):
a ``reportPlayback`` play with the measured playing time when it ends (unless ``ignoreScrobble``, and never one that
didn't play at all), a ``scrobble`` with the song's full duration. Each gets a deterministic ``client_event_id``, so
a retried scrobble or a repeated ``stopped`` counts once, and the app's name as the event's ``device_label`` and
``client`` (``subsonic:<app>``). An app that reports *and* scrobbles the same play doesn't count it twice: a play of the
same song by the same person at the same time (``play_reports.overlaps_counted``) that already counted means the new one
isn't recorded. A scrobble from an app that was offline keeps the date the app sends, however long ago.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import uuid
import zlib
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import redis
from sqlalchemy import select

from sonara.core.redis import get_redis
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import Device, PublicProfile, Track, User
from sonara.services import connect, play_reports, playback
from sonara.services import now_playing as sonara_now_playing
from sonara.services.insights import config as insights_config
from sonara.services.play_reports import PlayReport
from sonara.services.subsonic import mappers, visibility
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import generic, invalid

logger = logging.getLogger(__name__)

KEY_PREFIX = "subsonic:np:"
INDEX_KEY = "subsonic:np:index"
STATES = ("starting", "playing", "paused", "stopped")
REPORT_GRACE_S = 30 * 60  # a report session lasts until 30 minutes past its planned end
SCROBBLE_GRACE_S = 5 * 60  # a now-playing scrobble: the song's duration and 5 minutes
MAX_RATE = 10.0
MAX_SESSIONS = 1000  # getNowPlaying reads at most this many live sessions (newest expiry first)
EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)  # an app sending an older time has no idea when it was
SONARA_PLAYER = "Sonara"


# --- sessions -----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Session:
    user_id: str
    client: str
    track_id: str
    kind: str  # report | scrobble
    state: str | None  # starting | playing | paused (report sessions)
    position_ms: int  # the last reported position
    rate: float
    updated_ms: int  # server clock (epoch ms) of the last report
    started_ms: int  # when this play started (epoch ms)
    played_ms: int  # playing time measured up to updated_ms
    duration_ms: int | None
    ignore_scrobble: bool = False
    wall_ms: int = 0  # the same at the clock (the rate may change during the play)
    start_position_ms: int | None = None
    last_played_ms: int | None = None  # when it last played (epoch ms)

    def running(self, now_ms: int) -> int:
        """Media time played since the last report (the clock runs only while playing)."""
        if self.kind != "report" or self.state != "playing":
            return 0
        return max(0, int((now_ms - self.updated_ms) * self.rate))

    def position_at(self, now_ms: int) -> int:
        position = self.position_ms + self.running(now_ms)
        return min(position, self.duration_ms) if self.duration_ms else position

    def played_at(self, now_ms: int) -> int:
        return self.played_ms + self.running(now_ms)

    def advance(self, now_ms: int) -> None:
        """Bring the measured time up to now."""
        if self.kind == "report" and self.state == "playing":
            self.played_ms = self.played_at(now_ms)
            self.wall_ms += max(0, now_ms - self.updated_ms)
            self.position_ms = self.position_at(now_ms)
            self.last_played_ms = now_ms
        self.updated_ms = now_ms

    def dump(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def load(cls, raw: object) -> Session | None:
        if not raw or not isinstance(raw, str | bytes):
            return None
        try:
            return cls(**json.loads(raw))
        except (TypeError, ValueError):
            return None


def _now_ms() -> int:
    return int(utcnow().timestamp() * 1000)


def _at(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def session_key(user_id: uuid.UUID | str, client: str) -> str:
    return f"{KEY_PREFIX}{user_id}:{client}"


def _get(key: str) -> Session | None:
    return Session.load(get_redis().get(key))


def _save(session: Session, ttl_s: int) -> None:
    key = session_key(session.user_id, session.client)
    expires = int(utcnow().timestamp()) + ttl_s
    pipe = get_redis().pipeline()
    pipe.set(key, session.dump(), ex=ttl_s)
    pipe.zadd(INDEX_KEY, {key: expires})
    pipe.execute()


def _drop(key: str) -> None:
    pipe = get_redis().pipeline()
    pipe.delete(key)
    pipe.zrem(INDEX_KEY, key)
    pipe.execute()


def live_sessions() -> list[Session]:
    """Every live session (all people and apps), at most ``MAX_SESSIONS``. Expired index entries are cleaned up."""
    client = get_redis()
    client.zremrangebyscore(INDEX_KEY, "-inf", int(utcnow().timestamp()))
    keys = [str(k) for k in client.zrevrange(INDEX_KEY, 0, MAX_SESSIONS - 1)]
    if not keys:
        return []
    out, gone = [], []
    for key, raw in zip(keys, client.mget(keys), strict=True):
        session = Session.load(raw)
        if session is None:
            gone.append(key)
        else:
            out.append(session)
    if gone:
        client.zrem(INDEX_KEY, *gone)
    return out


def _unavailable() -> Exception:
    return generic("Now playing isn't available right now (Sonara can't reach Redis). Try again shortly.")


# --- plays --------------------------------------------------------------------------------------------------------


def _event_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha1(":".join(parts).encode(), usedforsecurity=False).hexdigest()[:40]
    return f"{prefix}:{digest}"


def _heartbeat(ctx: Ctx, track_id: uuid.UUID, *, final: bool) -> None:
    """Keep the stream lease of what the app plays alive, or end it with the play, as Sonara's own players' reports
    do (Phase 34 allowances; cheap, never raises)."""
    from sonara.services.storage import enforce

    enforce.heartbeat_playback(ctx.db, ctx.user, track_id, final=final)


def _record(
    ctx: Ctx, track: Track, *, event_id: str, started: datetime, played_ms: int, report: PlayReport
) -> None:
    """A finished play through ``record_event`` (which records nothing when history is off), unless a counted play
    of the same song overlaps it."""
    ended = report.ended_at or started + timedelta(milliseconds=played_ms)
    cfg = insights_config.settings(ctx.db)
    if ctx.user.history_enabled and play_reports.overlaps_counted(
        ctx.db, ctx.user.id, track.id, started_at=started, ended_at=ended,
        completed=play_reports.is_complete(played_ms, track.duration_ms, cfg), duration_ms=track.duration_ms,
        speed=report.speed, cfg=cfg):  # fmt: skip
        _heartbeat(ctx, track.id, final=True)
        return
    playback.record_event(ctx.db, ctx.user, client_event_id=event_id, track_id=track.id, started_at=started,
                          played_ms=played_ms, final=True, device_label=ctx.client, report=report, keep_date=True,
                          player=f"subsonic:{ctx.credential.id}:{ctx.client}")  # fmt: skip


def _client(ctx: Ctx) -> str:
    return f"subsonic:{ctx.client}"[:48]


def _close(ctx: Ctx, session: Session, *, ignore: bool) -> None:
    """End a session's play: a report session that played records its playing time (unless ignored)."""
    if session.kind != "report":
        return
    try:
        track_id = uuid.UUID(session.track_id)
    except ValueError:
        return
    track = ctx.db.scalar(select(Track).where(Track.id == track_id))  # restrictions apply: hidden → None
    if track is None or ignore or session.played_ms <= 0:
        _heartbeat(ctx, track_id, final=True)
        return
    event_id = _event_id("rp", str(ctx.user.id), session.track_id, str(session.started_ms), session.client)
    speed = round(session.played_ms / session.wall_ms, 3) if session.wall_ms else None
    report = PlayReport(client=_client(ctx), wall_ms=session.wall_ms or None, speed=speed,
                        start_position_ms=session.start_position_ms, end_position_ms=session.position_ms,
                        ended_at=_at(session.last_played_ms) if session.last_played_ms else None)  # fmt: skip
    _record(ctx, track, event_id=event_id, started=_at(session.started_ms), played_ms=session.played_ms,
            report=report)  # fmt: skip


def scrobble(ctx: Ctx, track: Track, time_ms: int | None) -> None:
    """``scrobble`` with ``submission=true``: a full play of ``track``. ``time_ms`` (when the app sends ``time``) is
    when it was listened to; a play can't have started later than its duration before now, so a later time (apps that
    send the moment they scrobble) is moved back to that."""
    now = utcnow()
    duration = track.duration_ms or play_reports.play_threshold_ms(None, insights_config.settings(ctx.db))
    latest_start = now - timedelta(milliseconds=duration)
    if time_ms is not None:
        try:
            given = _at(time_ms)
        except (OverflowError, OSError, ValueError) as exc:
            raise invalid("time", "must be a time in milliseconds since 1970") from exc
        started = min(given, latest_start) if given >= EARLIEST else latest_start
        key = str(time_ms)
    else:
        started = latest_start
        key = str(int(started.timestamp() * 1000))
    event_id = _event_id("sub", str(ctx.user.id), str(track.id), key)
    _record(ctx, track, event_id=event_id, started=started, played_ms=duration,
            report=PlayReport(client=_client(ctx), assumed=True))  # fmt: skip


def announce(ctx: Ctx, track: Track) -> None:
    """``scrobble`` with ``submission=false``: the app plays ``track`` now (getNowPlaying shows it for its duration
    and five minutes). A playback report session of the same app about another song ends first."""
    key = session_key(ctx.user.id, ctx.client)
    now_ms = _now_ms()
    try:
        previous = _get(key)
        if previous is not None and previous.kind == "report":
            if previous.track_id == str(track.id):
                return  # the app's playback report already says so, with more detail
            previous.advance(now_ms)
            _close(ctx, previous, ignore=previous.ignore_scrobble)
        session = Session(user_id=str(ctx.user.id), client=ctx.client, track_id=str(track.id), kind="scrobble",
                          state=None, position_ms=0, rate=1.0, updated_ms=now_ms, started_ms=now_ms, played_ms=0,
                          duration_ms=track.duration_ms)  # fmt: skip
        _save(session, math.ceil((track.duration_ms or 0) / 1000) + SCROBBLE_GRACE_S)
    except redis.RedisError as exc:
        raise _unavailable() from exc


def report(
    ctx: Ctx, track: Track, *, state: str, position_ms: int, rate: float, ignore_scrobble: bool
) -> None:
    """``reportPlayback`` (OpenSubsonic ``playbackReport``) for ``track``."""
    key = session_key(ctx.user.id, ctx.client)
    now_ms = _now_ms()
    try:
        previous = _get(key)
        if previous is not None and previous.kind == "report":
            previous.advance(now_ms)
        same = previous is not None and previous.track_id == str(track.id)
        if previous is not None and (not same or state == "starting"):
            _close(ctx, previous, ignore=previous.ignore_scrobble)  # another song, or this one again
            previous = None
        if state == "stopped":
            if previous is not None:
                _close(ctx, previous, ignore=ignore_scrobble)
            else:
                _heartbeat(ctx, track.id, final=True)
            _drop(key)
            return
        if previous is None or previous.kind != "report":
            session = Session(user_id=str(ctx.user.id), client=ctx.client, track_id=str(track.id), kind="report",
                              state=state, position_ms=position_ms, rate=rate, updated_ms=now_ms,
                              started_ms=now_ms, played_ms=0, duration_ms=track.duration_ms,
                              start_position_ms=position_ms)  # fmt: skip
        else:
            session = previous
        session.state, session.position_ms, session.rate = state, position_ms, rate
        session.updated_ms = now_ms
        session.duration_ms = track.duration_ms
        session.ignore_scrobble = ignore_scrobble
        remaining_ms = max(0, (track.duration_ms or 0) - position_ms)
        _save(session, math.ceil(remaining_ms / rate / 1000) + REPORT_GRACE_S)
        _heartbeat(ctx, track.id, final=False)
    except redis.RedisError as exc:
        raise _unavailable() from exc


# --- getNowPlaying ------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Entry:
    user: User
    profile: PublicProfile | None  # None: the caller's own
    track_id: uuid.UUID
    started: datetime
    player_id: int
    player_name: str | None
    state: str | None = None
    position_ms: int | None = None
    rate: float | None = None


def _player_id(user_id: uuid.UUID | str, player: str) -> int:
    return zlib.crc32(f"{user_id}:{player}".encode()) & 0x7FFFFFFF


def _people(ctx: Ctx) -> dict[uuid.UUID, tuple[User, PublicProfile | None]]:
    """The caller, and the people whose public profile shares what they play (not during a private session)."""
    now = utcnow()
    people: dict[uuid.UUID, tuple[User, PublicProfile | None]] = {ctx.user.id: (ctx.user, None)}
    rows = ctx.db.execute(
        select(PublicProfile, User)
        .join(User, User.id == PublicProfile.user_id)
        .where(
            PublicProfile.now_playing.is_(True),
            User.id != ctx.user.id,
            User.is_active.is_(True),
            User.kind == "person",
        )
    ).all()
    for row, user in rows:
        if not sonara_now_playing.private_session(row, now):
            people[user.id] = (user, row)
    return people


def _from_sessions(ctx: Ctx, people: dict[uuid.UUID, tuple[User, PublicProfile | None]]) -> list[_Entry]:
    try:
        sessions = live_sessions()
    except redis.RedisError:
        logger.warning("could not read Subsonic now-playing sessions", exc_info=True)
        return []
    now_ms = _now_ms()
    out = []
    for session in sessions:
        try:
            user_id, track_id = uuid.UUID(session.user_id), uuid.UUID(session.track_id)
        except ValueError:
            continue
        person = people.get(user_id)
        if person is None:
            continue
        user, row = person
        entry = _Entry(user=user, profile=row, track_id=track_id, started=_at(session.started_ms),
                       player_id=_player_id(user_id, session.client),
                       player_name=session.client if row is None else None)  # fmt: skip
        if session.kind == "report":
            entry.state = session.state
            entry.position_ms = session.position_at(now_ms)
            entry.rate = session.rate
        out.append(entry)
    return out


def _device_name(ctx: Ctx, user_id: uuid.UUID, device_id: str) -> str:
    try:
        device = ctx.db.get(Device, uuid.UUID(device_id)) if device_id else None
    except ValueError:
        device = None
    return device.name if device is not None and device.user_id == user_id else SONARA_PLAYER


def _from_sonara_players(
    ctx: Ctx, people: dict[uuid.UUID, tuple[User, PublicProfile | None]]
) -> list[_Entry]:
    """Sonara's own players (the Connect state), with the rules of ``now_playing.now_playing``: a paused state older
    than 30 minutes counts as stopped."""
    now = utcnow()
    out = []
    for user_id, (user, row) in people.items():
        state = connect.get_state(user_id)
        if not state or not state.get("track_id"):
            continue
        try:
            updated = datetime.fromisoformat(str(state.get("updated_at")))
            track_id = uuid.UUID(str(state["track_id"]))
        except ValueError:
            continue
        playing = bool(state.get("playing"))
        if not playing and now - updated > sonara_now_playing.STALE_AFTER:
            continue
        reported = int(state.get("position_ms") or 0)
        position = reported + (max(0, int((now - updated).total_seconds() * 1000)) if playing else 0)
        duration = state.get("duration_ms")
        if isinstance(duration, int) and duration > 0:
            position = min(position, duration)
        device_id = str(state.get("device_id") or "")
        # device names stay private: only the caller sees their own
        name = _device_name(ctx, user_id, device_id) if row is None else None
        out.append(_Entry(user=user, profile=row, track_id=track_id,
                          started=updated - timedelta(milliseconds=reported),
                          player_id=_player_id(user_id, f"sonara:{device_id}"), player_name=name,
                          state="playing" if playing else "paused", position_ms=position, rate=1.0))  # fmt: skip
    return out


def entries(ctx: Ctx) -> list[dict[str, Any]]:
    """``nowPlaying.entry``: what the caller plays (Subsonic apps and Sonara's own players), and what other people
    play when their public profile shares it — without explicit tracks they hide, hidden artists, anything during a
    private session, or anything the caller can't see. Newest first."""
    people = _people(ctx)
    found = _from_sessions(ctx, people) + _from_sonara_players(ctx, people)
    if not found:
        return []
    track_ids = list({e.track_id for e in found})
    tracks = {
        t.id: t
        for t in ctx.db.scalars(visibility.visible_tracks_query(ctx).where(in_values(Track.id, track_ids)))
    }
    kept = [
        e
        for e in found
        if e.track_id in tracks
        and (
            e.profile is None or not sonara_now_playing.hidden_publicly(ctx.db, tracks[e.track_id], e.profile)
        )
    ]
    kept.sort(key=lambda e: e.started, reverse=True)
    now = utcnow()
    out = []
    for entry, child in zip(kept, mappers.songs(ctx, [tracks[e.track_id] for e in kept]), strict=True):
        child |= {
            "username": entry.user.username,
            "minutesAgo": max(0, int((now - entry.started).total_seconds() // 60)),
            "playerId": entry.player_id,
            "playerName": entry.player_name,
            "state": entry.state,
            "positionMs": entry.position_ms,
            "playbackRate": entry.rate,
        }
        out.append(child)
    return out
