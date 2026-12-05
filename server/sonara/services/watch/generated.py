"""WD: generated playlists (§53.25): the person's smart playlists Watch keeps (``smart_playlists.generator`` =
``preferences.GENERATED_PLAYLISTS`` key, ``generated_for_id`` the person, ``refresh_hours``). They're ordinary smart
playlists the person can customize; turning one off keeps or deletes it as the person chooses. New Music Videos
links to the videos view (videos aren't tracks).

Each is built from the smart-playlist rules (Phase 37's ``release_date``, ``artist_followed``, ``artist_monitored``
with the existing ``added``, ``version_type``, ``album_complete`` and ``play_count``) and lists a recording that's on
several releases once (``distinct_recordings``) unless the person asks for every copy. Without a refresh period of
its own one follows library changes like any smart playlist (and moves with the days, so "This Week" stays this
week); with one, ``watch.radar`` refreshes it on that period. The person's choice is
``preferences.watch.generated_playlists`` (Release Radar's is ``radar.enabled``); a playlist the person turned on is
found again by its key, and created again when it's gone. Release Radar's rules come from its settings
(:mod:`radar`); :func:`shape` applies its artist diversity and leaves out what the person rejected.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, SonaraError
from sonara.models import (
    Artist,
    DiscoveryFeedback,
    Playlist,
    RecommendationHide,
    SmartPlaylist,
    TrackArtist,
    User,
)
from sonara.services import playlists as playlist_service
from sonara.services.discovery import rules as rule_engine
from sonara.services.discovery import smart
from sonara.services.library.text import fold
from sonara.services.watch import events, preferences

RADAR = "release_radar"
LIMIT = 250  # tracks in each generated playlist (Release Radar: its size setting)
RECENT_DAYS, ADDED_DAYS = 90, 30
REJECTED_ARTIST = (
    "hide",
    "dislike",
    "not_interested",
)  # Discover feedback that leaves an artist out of the Radar


@dataclass(slots=True)
class GeneratedPlaylist:
    key: str  # GENERATED_PLAYLISTS
    label: str
    description: str
    enabled: bool
    playlist_id: uuid.UUID | None
    refresh_hours: int | None
    refreshed_at: datetime | None
    available: bool = True
    reason: str | None = None  # why it can't be generated (a rule field missing …)
    distinct_recordings: bool = True  # WD: a recording on several releases is listed once


@dataclass(frozen=True, slots=True)
class Definition:
    label: str
    description: str
    rules: dict[str, Any]
    sort: str = "release_date"
    direction: str = "desc"


def _c(field: str, op: str, value: Any = None) -> dict[str, Any]:
    return {"field": field, "op": op} if value is None else {"field": field, "op": op, "value": value}


def all_of(*rules: dict[str, Any]) -> dict[str, Any]:
    return {"match": "all", "rules": list(rules)}


def any_of(*rules: dict[str, Any]) -> dict[str, Any]:
    return {"match": "any", "rules": list(rules)}


def _added(*rules: dict[str, Any]) -> dict[str, Any]:
    return all_of(*rules, _c("added", "in_last", ADDED_DAYS))


DEFINITIONS: dict[str, Definition] = {
    "new_releases": Definition(
        "New Releases", f"Music in your library released in the last {RECENT_DAYS} days.",
        all_of(_c("release_date", "in_last", RECENT_DAYS))),
    "followed_artists": Definition(
        "New From Followed Artists", f"Released in the last {RECENT_DAYS} days by artists you follow.",
        all_of(_c("artist_followed", "eq", True), _c("release_date", "in_last", RECENT_DAYS))),
    "monitored_artists": Definition(
        "New From Monitored Artists", f"Released in the last {RECENT_DAYS} days by artists you monitor.",
        all_of(_c("artist_monitored", "eq", True), _c("release_date", "in_last", RECENT_DAYS))),
    "this_week": Definition("New This Week", "Released in the last 7 days.", all_of(_c("release_date", "in_last", 7))),
    "this_month": Definition(
        "New This Month", "Released in the last 30 days.", all_of(_c("release_date", "in_last", 30))),
    "recently_added_releases": Definition(
        "Recently Acquired Releases",
        f"Added to the library in the last {ADDED_DAYS} days, whatever brought it in.", _added(), sort="added"),
    "new_covers": Definition(
        "New Covers", f"Covers added in the last {ADDED_DAYS} days.", _added(_c("version_type", "eq", "cover")),
        sort="added"),
    "new_remixes": Definition(
        "New Remixes", f"Remixes added in the last {ADDED_DAYS} days.", _added(_c("version_type", "eq", "remix")),
        sort="added"),
    "new_nightcore": Definition(
        "New Nightcore", f"Nightcore versions added in the last {ADDED_DAYS} days.",
        _added(_c("version_type", "eq", "nightcore")), sort="added"),
    "newly_available_originals": Definition(
        "Newly Available Originals", f"Original recordings added in the last {ADDED_DAYS} days.",
        _added(_c("version_type", "eq", "original")), sort="added"),
    "newly_completed_albums": Definition(
        "Newly Completed Albums",
        f"Albums you now have completely, with a track added in the last {ADDED_DAYS} days.",
        _added(_c("album_complete", "eq", True)), sort="added"),
    "older_discoveries": Definition(
        "Recently Discovered Older Music",
        f"Added in the last {ADDED_DAYS} days, released more than a year ago.",
        _added(_c("release_date", "not_in_last", 365)), sort="added"),
    "unplayed_new_music": Definition(
        "Unplayed New Music",
        f"Released in the last {RECENT_DAYS} days or added in the last {ADDED_DAYS}, and not played yet.",
        all_of(any_of(_c("release_date", "in_last", RECENT_DAYS), _c("added", "in_last", ADDED_DAYS)),
               _c("play_count", "eq", 0)), sort="added"),
}  # fmt: skip
RADAR_LABEL = "Release Radar"
RADAR_DESCRIPTION = ("New music in your library from the artists and songs you follow and monitor (and, with "
                     "personalization on, the ones you play), refreshed on its own schedule.")  # fmt: skip


def row(db: Session, user_id: uuid.UUID, key: str) -> SmartPlaylist | None:
    """The person's generated playlist for ``key`` (one at most)."""
    return db.scalar(select(SmartPlaylist).where(SmartPlaylist.generated_for_id == user_id,
                                                 SmartPlaylist.generator == key))  # fmt: skip


def _check(key: str) -> None:
    if key not in preferences.GENERATED_PLAYLISTS:
        raise NotFound("There's no generated playlist by that name.", details={"key": key})


def _availability(db: Session, key: str) -> str | None:
    """Why ``key`` can't be generated on this server (a version type its rules need was removed), else None."""
    definition = DEFINITIONS.get(key)
    if definition is None:
        return None
    try:
        rule_engine.validate(definition.rules, db)
    except SonaraError as exc:
        return exc.message
    return None


def _enabled(prefs: preferences.WatchPreferences, key: str) -> bool:
    return prefs.radar.enabled if key == RADAR else bool(prefs.generated_playlists.get(key, False))


def _view(
    db: Session, key: str, sp: SmartPlaylist | None, prefs: preferences.WatchPreferences
) -> GeneratedPlaylist:
    from sonara.services.watch import radar

    if key == RADAR:
        label, description = RADAR_LABEL, RADAR_DESCRIPTION
        hours: int | None = sp.refresh_hours if sp is not None else radar.period(db, prefs)
    else:
        definition = DEFINITIONS[key]
        label, description = definition.label, definition.description
        hours = sp.refresh_hours if sp is not None else None
    reason = _availability(db, key)
    return GeneratedPlaylist(key=key, label=label, description=description, enabled=_enabled(prefs, key),
                             playlist_id=sp.playlist_id if sp is not None else None, refresh_hours=hours,
                             refreshed_at=sp.refreshed_at if sp is not None else None, available=reason is None,
                             reason=reason, distinct_recordings=sp.distinct_recordings if sp is not None else True)  # fmt: skip


def list_generated(db: Session, user: User) -> list[GeneratedPlaylist]:
    """``GET /watch/playlists/generated``: every generated playlist with the person's state."""
    reconcile(db, user)
    prefs = preferences.get(db, user)
    rows = {
        sp.generator: sp
        for sp in db.scalars(select(SmartPlaylist).where(SmartPlaylist.generated_for_id == user.id))
    }
    return [_view(db, key, rows.get(key), prefs) for key in preferences.GENERATED_PLAYLISTS]


def _create(db: Session, user: User, key: str, *, refresh_hours: int | None, distinct: bool) -> SmartPlaylist:
    definition = DEFINITIONS[key]
    config = smart.Config(rule_engine.validate(definition.rules, db), definition.sort, definition.direction, LIMIT,
                          None, distinct, key)  # fmt: skip
    playlist, sp = smart.create(db, user, name=definition.label, description=definition.description,
                                folder_id=None, visibility="private", config=config, generator=key,
                                refresh_hours=refresh_hours)  # fmt: skip
    events.publish(db, [user.id], "watch.radar_updated", {"playlist_id": playlist.id, "generator": key})
    return sp


def release(db: Session, sp: SmartPlaylist, *, keep: bool) -> None:
    """Stop generating ``sp``: keep it as an ordinary smart playlist of its owner (its rules and entries stay), or
    delete the playlist. Music is never touched."""
    if keep:
        sp.generator, sp.generated_for_id = None, None
        db.flush()
        return
    playlist = db.get(Playlist, sp.playlist_id)
    if playlist is not None:
        playlist_service.delete_playlist(db, playlist)


def set_enabled(db: Session, user: User, key: str, enabled: bool, *, keep: bool = True,
                refresh_hours: int | None = None, distinct_recordings: bool | None = None) -> GeneratedPlaylist:  # fmt: skip
    """``PUT /watch/playlists/generated/{key}``: turn one on (create the smart playlist) or off (``keep`` it as an
    ordinary smart playlist, or delete it). ``refresh_hours`` replaces its refresh period (None: it follows library
    changes; Release Radar: the server's default); ``distinct_recordings`` False lists every copy of a recording."""
    _check(key)
    if key == RADAR:
        from sonara.services.watch import radar

        radar.set_enabled(db, user, enabled, keep=keep, refresh_hours=refresh_hours,
                          distinct_recordings=distinct_recordings)  # fmt: skip
        return _view(db, key, row(db, user.id, key), preferences.get(db, user))
    prefs = preferences.get(db, user)
    sp = row(db, user.id, key)
    if enabled:
        reason = _availability(db, key)
        if reason is not None:
            raise Conflict(f"This playlist can't be generated on this server: {reason}", details={"key": key})
        if sp is None:
            sp = _create(db, user, key, refresh_hours=refresh_hours,
                         distinct=True if distinct_recordings is None else distinct_recordings)  # fmt: skip
        else:
            changed = sp.refresh_hours != refresh_hours
            sp.refresh_hours = refresh_hours
            if distinct_recordings is not None and distinct_recordings != sp.distinct_recordings:
                sp.distinct_recordings, changed = distinct_recordings, True
            db.flush()
            if changed:
                _refresh(db, user, sp)
    elif sp is not None:
        release(db, sp, keep=keep)
        sp = None
    if prefs.generated_playlists.get(key) != enabled:
        preferences.update(db, user, {"generated_playlists": {**prefs.generated_playlists, key: enabled}})
    return _view(db, key, sp, preferences.get(db, user))


def _refresh(db: Session, user: User, sp: SmartPlaylist) -> None:
    playlist = db.get(Playlist, sp.playlist_id)
    if playlist is None:
        return
    smart.refresh(db, playlist, sp)
    events.publish(
        db, [user.id], "watch.radar_updated", {"playlist_id": playlist.id, "generator": sp.generator}
    )


def refresh(db: Session, user: User, key: str) -> GeneratedPlaylist:
    """``POST /watch/playlists/generated/{key}/refresh``."""
    _check(key)
    if key == RADAR:
        from sonara.services.watch import radar

        radar.refresh(db, user)
        return _view(db, key, row(db, user.id, key), preferences.get(db, user))
    sp = row(db, user.id, key)
    if sp is None:
        raise Conflict("Turn this playlist on first.", details={"key": key})
    _refresh(db, user, sp)
    return _view(db, key, sp, preferences.get(db, user))


def reconcile(db: Session, user: User) -> dict[str, int]:
    """Match the person's generated playlists to their choices: create the ones turned on that are gone (deleted from
    the playlists page, or turned on in the Watch preferences) and keep the ones turned off as ordinary smart
    playlists. Release Radar is :mod:`radar`'s. Returns counts."""
    prefs = preferences.get(db, user)
    rows = {
        sp.generator: sp
        for sp in db.scalars(select(SmartPlaylist).where(SmartPlaylist.generated_for_id == user.id))
    }
    out = {"created": 0, "released": 0}
    for key in preferences.GENERATED_PLAYLISTS:
        if key == RADAR:
            continue
        wanted, sp = _enabled(prefs, key), rows.get(key)
        if wanted and sp is None and _availability(db, key) is None:
            _create(db, user, key, refresh_hours=None, distinct=True)
            out["created"] += 1
        elif not wanted and sp is not None:
            release(db, sp, keep=True)
            out["released"] += 1
    return out


# --- shaping (called by smart.evaluate for generated playlists) ---------------------------------------------------


def rejected(db: Session, user_id: uuid.UUID) -> tuple[set[uuid.UUID], set[uuid.UUID], set[str]]:
    """What the person rejected as recommendations: tracks and artists they asked not to be recommended, and artists
    (folded names) they hid, disliked or weren't interested in on Discover."""
    tracks: set[uuid.UUID] = set()
    artists: set[uuid.UUID] = set()
    for kind, entity_id in db.execute(select(RecommendationHide.entity_type, RecommendationHide.entity_id)
                                      .where(RecommendationHide.user_id == user_id)):  # fmt: skip
        (tracks if kind == "track" else artists).add(entity_id)
    names = set(db.scalars(select(DiscoveryFeedback.subject_key).where(
        DiscoveryFeedback.user_id == user_id, DiscoveryFeedback.subject == "artist",
        DiscoveryFeedback.action.in_(REJECTED_ARTIST))))  # fmt: skip
    return tracks, artists, names


def lead_artists(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[tuple[uuid.UUID, str]]]:
    """Each track's primary artists (id, name), in credit order."""
    out: dict[uuid.UUID, list[tuple[uuid.UUID, str]]] = {}
    for start in range(0, len(track_ids), 1000):
        chunk = track_ids[start : start + 1000]
        for track_id, artist_id, name in db.execute(
            select(TrackArtist.track_id, Artist.id, Artist.name).join(Artist, Artist.id == TrackArtist.artist_id)
            .where(TrackArtist.track_id.in_(chunk), TrackArtist.role == "primary")
            .order_by(TrackArtist.track_id, TrackArtist.position)):  # fmt: skip
            out.setdefault(track_id, []).append((artist_id, name))
    return out


def shape(db: Session, owner_id: uuid.UUID, generator: str, track_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """A generated playlist's matches after its generator's own rules, in order. Release Radar: at most
    ``max_per_artist`` tracks per lead artist (artist diversity), and nothing the person rejected (recommendations
    they hid, artists they hid or disliked on Discover). Other generators: unchanged."""
    if generator != RADAR or not track_ids:
        return track_ids
    per_artist = preferences.get(db, owner_id).radar.max_per_artist
    hidden_tracks, hidden_artists, hidden_names = rejected(db, owner_id)
    credits = lead_artists(db, track_ids)
    seen: Counter[uuid.UUID] = Counter()
    out: list[uuid.UUID] = []
    for track_id in track_ids:
        artists = credits.get(track_id, [])
        if track_id in hidden_tracks or any(
            a in hidden_artists or fold(n) in hidden_names for a, n in artists
        ):
            continue
        lead = artists[0][0] if artists else None
        if lead is not None:
            if seen[lead] >= per_artist:
                continue
            seen[lead] += 1
        out.append(track_id)
    return out


__all__ = [
    "DEFINITIONS",
    "LIMIT",
    "RADAR",
    "Definition",
    "GeneratedPlaylist",
    "all_of",
    "any_of",
    "lead_artists",
    "list_generated",
    "reconcile",
    "refresh",
    "rejected",
    "release",
    "row",
    "set_enabled",
    "shape",
]
