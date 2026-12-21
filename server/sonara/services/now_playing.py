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
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core import cache
from sonara.core.config import get_settings
from sonara.core.crypto import derive_key
from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Album, Artist, Device, ListeningEvent, PublicProfile, Track, User
from sonara.services import connect, events, imported_history, private_sessions
from sonara.services.library.catalog import role_ids

if TYPE_CHECKING:
    from sonara.services.timemachine.history import HistoryScope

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
    if values.keys() - {"handle", "statistics"}:
        from sonara.services.visualizer import live

        # Whoever shows what this person plays asks again: their own pages, widgets on other websites, overlays
        events.after_commit(db, [user.id], "playback.visibility_changed", {"private": private_session(row)},
                            to_modules=False)  # fmt: skip
        live.recheck(db, user.id)
    if {"hidden_artist_ids", "private_minutes"} & values.keys():
        from sonara.services.blend import taste

        taste.mark_stale(db, user.id)  # Phase 42: Blends leave out hidden artists and private plays
    return row


def by_handle(db: Session, handle: str) -> tuple[User, PublicProfile]:
    """Who shares something under this name (a public Insights profile counts, Phase 43). The same NotFound for nobody and
    for nothing shared."""
    from sonara.services.insights import profile as insights_profile

    row = db.scalar(select(PublicProfile).where(func.lower(PublicProfile.handle) == handle.lower()))
    user = db.get(User, row.user_id) if row is not None else None
    if (
        row is None
        or user is None
        or not user.is_active
        or not (
            row.now_playing
            or row.history
            or row.statistics
            or insights_profile.at_handle(db, user) is not None
        )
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
    return bool(row.hide_explicit and track.explicit) or by_hidden_artist(db, track, row)


def by_hidden_artist(db: Session, track: Track, row: PublicProfile) -> bool:
    """The rule of the statistics others see (``insights.outside``): a hidden artist's own tracks, those they are a guest on
    or that count for them, and those on their albums."""
    from sonara.services import statistics

    hidden = set(row.hidden_artist_ids or [])
    if not hidden:
        return False
    if (set(role_ids(track, "primary")) | set(role_ids(track, "featured"))) & hidden:
        return True
    if (
        track.album_id
        and db.scalar(select(Album.album_artist_id).where(Album.id == track.album_id)) in hidden
    ):
        return True
    credited = statistics.credited_artists(select(Track.id).where(Track.id == track.id))
    return not hidden.isdisjoint(db.scalars(select(credited.c.artist_id)))


def from_hidden_playlist(
    state: dict[str, Any] | None, track_id: uuid.UUID, row: PublicProfile
) -> bool | None:
    """Whether what plays was started from a playlist this person hides. ``state``: what their player told Sonara Connect;
    None when that isn't about this track (yet)."""
    hidden = {str(p) for p in row.hidden_playlist_ids or []}
    if not hidden:
        return False
    if state is None or state.get("track_id") != str(track_id):
        return None
    return state.get("source_kind") == "playlist" and state.get("source_ref") in hidden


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
    if public and row is not None and from_hidden_playlist(state, track.id, row):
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


def _from_hidden(event: ListeningEvent, playlists: set[str]) -> bool:
    """Whether a play was started from one of these playlists, also when only the song was queued from it."""
    return (event.context_type == "playlist" and str(event.context_id) in playlists) or (
        event.source_kind == "playlist" and event.source_ref in playlists
    )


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
            # nor does what was played in a private session, also after it (Phase 43)
            *([imported_history.native_only(), private_sessions.exclude()] if public else []),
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
        if public and (_hidden(db, track, row) or _from_hidden(event, hidden_playlists)):
            continue
        out.append({"played_at": event.started_at.isoformat(), "track": track_json(db, track, public=public)})
        if len(out) >= limit:
            break
    return out


_STATISTICS = ("range", "minutes", "plays", "artists", "tracks", "top_tracks", "top_artists")


def shared_statistics(db: Session, user: User, row: PublicProfile) -> dict[str, Any]:
    """Everything somebody shares of their statistics: the last thirty days (null when only the other is on) and the page of
    their public Insights profile (``insights``, null when there is none)."""
    from sonara.services.insights import profile as insights_profile

    config = insights_profile.at_handle(db, user)
    if not row.statistics and config is None:
        raise NotFound("No public statistics.")
    found = public_statistics(db, user, row) if row.statistics else dict.fromkeys(_STATISTICS)
    return {**found, "insights": insights_profile.page(db, user, config) if config is not None else None}


def public_statistics(db: Session, user: User, row: PublicProfile) -> dict[str, Any]:
    """Thirty-day listening totals and top artists and tracks (what the user chose to share), counted without what others
    don't see (``insights.outside``, Phase 43): private sessions, hidden artists and playlists and explicit tracks are in no
    number either, or the totals would give away what the lists leave out. Counted once an hour: totals that move with every
    play say when each was."""
    from sonara.services.insights import cards, outside, scope

    if not row.statistics:
        raise NotFound("No public statistics.")
    hour = utcnow().strftime("%Y-%m-%dT%H")

    def count() -> dict[str, Any]:
        with scope.as_person(db, user):
            return _thirty_days(db, user, outside.scope_for(db, user))

    return cards.once(cache.key("public-statistics", outside.state(db, user), hour), cards.LIVE_TTL_S, count)


def _thirty_days(db: Session, user: User, seen: HistoryScope) -> dict[str, Any]:
    from sonara.services import statistics as stats

    read = stats.Reading(db, user, stats.period(db, user, range_="30d"), sc=seen)
    totals = read.totals()
    tracks = [t for s in read.top_tracks(limit=5) if (t := db.get(Track, s.track_id)) is not None]
    return {"range": "30d", "minutes": totals["listening_ms"] // 60_000, "plays": totals["plays"],
            "artists": totals["artists"], "tracks": totals["tracks"],
            "top_tracks": [track_json(db, t, public=True) for t in tracks],
            "top_artists": [{"id": str(a["artist"].id), "name": a["artist"].name, "plays": a["plays"]}
                            for a in read.top_artists(limit=5)]}  # fmt: skip


def _video_available(db: Session, track_id: uuid.UUID) -> bool:
    from sonara.services.videos import service as videos

    try:
        return videos.settings(db).enabled and videos.has_video(db, track_id)
    except Exception:  # videos must never break Now Playing
        return False
