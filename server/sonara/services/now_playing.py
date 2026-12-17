"""Now Playing, recently played and public listening information.

Private views (``/me/…``) show the user's own playback in full. Public views (``/public/…``, widgets) show only
what the user switched on in their public profile, never device details, file paths or server internals, and
leave out explicit tracks (unless allowed), hidden artists, music played from hidden playlists, and everything
during a private listening session. Clients compute the current position from ``position_ms``, ``updated_at``
and ``status``; positions are not streamed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import derive_key
from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Album, Artist, Device, ListeningEvent, PublicProfile, Track, User
from sonara.services import connect, imported_history, private_sessions
from sonara.services.library.catalog import role_ids

HANDLE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,31}$")
STALE_AFTER = timedelta(minutes=30)  # a paused state this old counts as stopped


# --- public profile ------------------------------------------------------------------------------------------------


def profile(db: Session, user_id: uuid.UUID) -> PublicProfile:
    row = db.get(PublicProfile, user_id)
    if row is None:
        row = PublicProfile(user_id=user_id, hidden_artist_ids=[], hidden_playlist_ids=[])
        db.add(row)
        db.flush()
    return row


def update_profile(db: Session, user: User, values: dict[str, Any]) -> PublicProfile:
    row = profile(db, user.id)
    if "handle" in values:
        handle = (values["handle"] or "").strip().lower() or None
        if handle is not None:
            if not HANDLE.match(handle):
                raise ValidationFailed(
                    {"handle": ["3-32 letters, digits, - or _, starting with a letter or digit"]}
                )
            taken = db.scalar(select(PublicProfile.user_id).where(func.lower(PublicProfile.handle) == handle,
                                                                  PublicProfile.user_id != user.id))  # fmt: skip
            if taken is not None:
                raise ValidationFailed({"handle": ["already taken"]})
        row.handle = handle
    for name in ("now_playing", "history", "statistics", "hide_explicit"):
        if name in values:
            setattr(row, name, bool(values[name]))
    for name in ("hidden_artist_ids", "hidden_playlist_ids"):
        if name in values:
            setattr(row, name, list(dict.fromkeys(values[name] or []))[:500])
    if "private_minutes" in values:
        minutes = values["private_minutes"]
        now = utcnow()
        row.private_until = now + timedelta(minutes=int(minutes)) if minutes else None
        private_sessions.changed(
            db, user.id, row.private_until, now=now
        )  # Phase 42: Blends leave these plays out
    row.updated_at = utcnow()
    db.flush()
    if {"hidden_artist_ids", "private_minutes"} & values.keys():
        from sonara.services.blend import taste

        taste.mark_stale(db, user.id)  # Phase 42: Blends leave out hidden artists and private plays
    return row


def by_handle(db: Session, handle: str) -> tuple[User, PublicProfile]:
    row = db.scalar(select(PublicProfile).where(func.lower(PublicProfile.handle) == handle.lower()))
    user = db.get(User, row.user_id) if row is not None else None
    if (
        row is None
        or user is None
        or not user.is_active
        or not (row.now_playing or row.history or row.statistics)
    ):
        raise NotFound("No public profile with that name.")
    return user, row


def private_session(row: PublicProfile, now: datetime | None = None) -> bool:
    return row.private_until is not None and row.private_until > (now or utcnow())


# --- artwork links that work without signing in ------------------------------------------------------------------


def _sign(artwork_id: uuid.UUID) -> str:
    digest = hmac.new(derive_key("public-artwork"), artwork_id.bytes, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def verify_artwork(artwork_id: uuid.UUID, signature: str) -> bool:
    return hmac.compare_digest(_sign(artwork_id), signature)


def _base() -> str:
    return (get_settings().public_url or "").rstrip("/")


def artwork_link(artwork_id: uuid.UUID | None, *, public: bool) -> str | None:
    if artwork_id is None:
        return None
    if public:
        return f"{_base()}/api/v1/public/artwork/{artwork_id}?sig={_sign(artwork_id)}"
    return f"{_base()}/api/v1/artwork/{artwork_id}"


# --- tracks -------------------------------------------------------------------------------------------------------


def track_json(db: Session, track: Track, *, public: bool) -> dict[str, Any]:
    from sonara.services.metadata.genres import track_genres

    ids = role_ids(track, "primary")
    names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all()) if ids else {}
    album = db.get(Album, track.album_id) if track.album_id else None
    genres = [genre.name for genre, _source, _confidence in track_genres(db, [track.id]).get(track.id, [])][
        :5
    ]
    base = _base()
    return {
        "id": str(track.id),
        "title": track.title,
        "artists": [{"id": str(i), "name": names[i]} for i in ids if i in names],
        "album": {"id": str(album.id), "name": album.title, "release_year": album.release_year,
                  "artwork_url": artwork_link(album.artwork_id, public=public)} if album else None,
        "duration_ms": track.duration_ms,
        "genres": genres,
        "explicit": bool(track.explicit),
        "url": f"{base}/albums/{album.id}" if album and base and not public else None,
    }  # fmt: skip


def _hidden(db: Session, track: Track, row: PublicProfile | None) -> bool:
    if row is None:
        return False
    if row.hide_explicit and track.explicit:
        return True
    hidden = set(row.hidden_artist_ids or [])
    return bool(hidden and (set(role_ids(track, "primary")) | set(role_ids(track, "featured"))) & hidden)


def hidden_publicly(db: Session, track: Track, row: PublicProfile | None) -> bool:
    """Whether public views leave ``track`` out for this profile (explicit tracks when it hides them, hidden
    artists). Subsonic's ``getNowPlaying`` applies it to other people's playback (Phase 39)."""
    return _hidden(db, track, row)


# --- now playing --------------------------------------------------------------------------------------------------


def now_playing(db: Session, user: User, *, public: bool, row: PublicProfile | None = None) -> dict[str, Any]:
    """The user's current playback. Public views return ``playing: false`` for anything hidden."""
    nothing: dict[str, Any] = {"playing": False, "status": "stopped", "track": None, "playback": None,
                               "music_video": {"available": False}}  # fmt: skip
    if public and (row is None or not row.now_playing or private_session(row)):
        return nothing
    state = connect.get_state(user.id)
    if not state or not state.get("track_id"):
        return nothing
    try:
        updated = datetime.fromisoformat(str(state.get("updated_at")))
    except ValueError:
        return nothing
    playing = bool(state.get("playing"))
    if not playing and utcnow() - updated > STALE_AFTER:
        return nothing
    track = db.get(Track, uuid.UUID(state["track_id"]))
    if track is None or (public and _hidden(db, track, row)):
        return nothing
    position = int(state.get("position_ms") or 0)
    playback: dict[str, Any] = {
        "position_ms": position,
        "started_at": (updated - timedelta(milliseconds=position)).isoformat() if playing else None,
        "updated_at": updated.isoformat(),
        "playback_rate": 1.0,
        "shuffle": bool(state.get("shuffle", False)),
        "repeat": state.get("repeat", "off"),
    }
    out: dict[str, Any] = {
        "playing": playing,
        "status": "playing" if playing else "paused",
        "track": track_json(db, track, public=public),
        "playback": playback,
        "music_video": {"available": _video_available(db, track.id)},
    }
    if not public:
        device = db.get(Device, uuid.UUID(state["device_id"])) if state.get("device_id") else None
        out["device"] = (
            {"id": str(device.id), "name": device.name, "type": device.device_type} if device else None
        )
        playback["volume"] = state.get("volume")
    return out


def recently_played(db: Session, user: User, *, public: bool, row: PublicProfile | None = None,
                    limit: int = 20) -> list[dict[str, Any]]:  # fmt: skip
    if public and (row is None or not row.history or private_session(row)):
        return []
    query = (
        select(ListeningEvent)
        .where(
            ListeningEvent.user_id == user.id,
            ListeningEvent.counted.is_(True),
            ListeningEvent.track_id.is_not(None),
            # what others see is what was played here: imported history never shows publicly (Phase 38)
            *([imported_history.native_only()] if public else []),
        )
        .order_by(ListeningEvent.started_at.desc())
        .limit(limit * 3 if public else limit)
    )
    out = []
    hidden_playlists = {str(p) for p in (row.hidden_playlist_ids or [])} if row else set()
    for event in db.scalars(query):
        track = db.get(Track, event.track_id) if event.track_id else None
        if track is None:
            continue
        if public and (_hidden(db, track, row) or (event.context_type == "playlist"
                                                    and str(event.context_id) in hidden_playlists)):  # fmt: skip
            continue
        out.append({"played_at": event.started_at.isoformat(), "track": track_json(db, track, public=public)})
        if len(out) >= limit:
            break
    return out


def public_statistics(db: Session, user: User, row: PublicProfile) -> dict[str, Any]:
    """Thirty-day listening totals and top artists and tracks (what the user chose to share)."""
    from sonara.services import statistics as stats

    if not row.statistics:
        raise NotFound("No public statistics.")
    p = stats.period(db, user, range_="30d")
    totals = stats.totals(db, user, p)
    tracks = [t for t in (db.get(Track, s.track_id) for s in stats.top_tracks(db, user, p, limit=20)) if t]
    visible = [t for t in tracks if not _hidden(db, t, row)][:5]
    hidden_artists = set(row.hidden_artist_ids or [])
    artists = [a for a in stats.top_artists(db, user, p, limit=20) if a["artist"].id not in hidden_artists][
        :5
    ]
    return {"range": "30d", "minutes": totals["listening_ms"] // 60_000, "plays": totals["plays"],
            "artists": totals["artists"], "tracks": totals["tracks"],
            "top_tracks": [track_json(db, t, public=True) for t in visible],
            "top_artists": [{"id": str(a["artist"].id), "name": a["artist"].name, "plays": a["plays"]} for a in artists]}  # fmt: skip


def _video_available(db: Session, track_id: uuid.UUID) -> bool:
    from sonara.services.videos import service as videos

    try:
        return videos.settings(db).enabled and videos.has_video(db, track_id)
    except Exception:  # videos must never break Now Playing
        return False
