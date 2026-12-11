"""Favorites, ratings, plays and now playing (B3): ``star``, ``unstar``, ``setRating``, ``scrobble``,
``reportPlayback`` (OpenSubsonic ``playbackReport``) and ``getNowPlaying``.

Each needs ``library.stream``, like Sonara's own favorites, ratings, listening events and now playing routes. Ids of
songs, albums and artists the person can't see answer 70 like unknown ones.
"""

from __future__ import annotations

import math
import uuid

from sqlalchemy import select

from sonara.api.subsonic.registry import Payload, method
from sonara.core.sql import in_values
from sonara.models import Album, Artist, Track
from sonara.services import playback
from sonara.services.subsonic import ids, nowplaying, visibility
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import generic, invalid, missing, not_found

PERMISSION = "library.stream"


def _visible(
    ctx: Ctx, model: type[Track] | type[Album] | type[Artist], values: list[uuid.UUID]
) -> set[uuid.UUID]:
    """Which of these ids are songs (available), albums or artists the person may see."""
    if not values:
        return set()
    if model is Track:
        stmt = select(Track.id).where(in_values(Track.id, values), Track.available.is_(True))
    elif model is Album:
        stmt = select(Album.id).where(in_values(Album.id, values), visibility.album_visible())
    else:
        stmt = select(Artist.id).where(in_values(Artist.id, values), visibility.artist_visible())
    return set(ctx.db.scalars(stmt))


def _star_targets(ctx: Ctx) -> list[tuple[str, uuid.UUID]]:
    """``(entity type, id)`` for ``id`` (a song, album or artist id: Subsonic's folder ids are albums and artists
    here), ``albumId`` and ``artistId``. Anything unknown or hidden → 70, before anything changes."""
    any_ids = ids.parse_many(ctx.params.list("id"), "Song, album or artist")
    album_ids = ids.parse_many(ctx.params.list("albumId"), "Album")
    artist_ids = ids.parse_many(ctx.params.list("artistId"), "Artist")
    if not (any_ids or album_ids or artist_ids):
        raise missing("id")
    songs = _visible(ctx, Track, any_ids)
    rest = [v for v in any_ids if v not in songs]
    albums = _visible(ctx, Album, rest + album_ids)
    rest = [v for v in rest if v not in albums]
    artists = _visible(ctx, Artist, rest + artist_ids)
    if any(v not in artists for v in rest):
        raise not_found("Song, album or artist")
    if any(v not in albums for v in album_ids):
        raise not_found("Album")
    if any(v not in artists for v in artist_ids):
        raise not_found("Artist")
    targets: list[tuple[str, uuid.UUID]] = []
    for value in any_ids:
        kind = "track" if value in songs else "album" if value in albums else "artist"
        targets.append((kind, value))
    targets += [("album", v) for v in album_ids] + [("artist", v) for v in artist_ids]
    return list(dict.fromkeys(targets))


def _set_favorites(ctx: Ctx, liked: bool) -> Payload:
    ctx.require(PERMISSION)
    for entity_type, entity_id in _star_targets(ctx):
        playback.set_favorite(ctx.db, ctx.user, entity_type, entity_id, liked)
    return {}


@method("star")
def star(ctx: Ctx) -> Payload:
    """Favorite songs, albums and artists (``id``, ``albumId``, ``artistId``, each repeatable)."""
    return _set_favorites(ctx, True)


@method("unstar")
def unstar(ctx: Ctx) -> Payload:
    return _set_favorites(ctx, False)


@method("setRating")
def set_rating(ctx: Ctx) -> Payload:
    """Rate a song 1 to 5; 0 removes the rating. Sonara rates songs only: an album or artist id → code 0."""
    ctx.require(PERMISSION)
    value = ctx.params.required("id")
    rating = ctx.params.required_int("rating")
    if not 0 <= rating <= 5:
        raise invalid("rating", "must be between 0 and 5")
    target = ids.parse(value, "Song")
    if not _visible(ctx, Track, [target]):
        if _visible(ctx, Album, [target]) or _visible(ctx, Artist, [target]):
            raise generic("Sonara rates songs only.")
        raise not_found("Song")
    playback.set_rating(ctx.db, ctx.user, target, rating or None)
    return {}


@method("scrobble")
def scrobble(ctx: Ctx) -> Payload:
    """``submission=true`` (the default): each ``id`` was played in full (at ``time``, milliseconds, one per id when
    sent). ``submission=false``: the app plays it now (``getNowPlaying``). With listening history turned off nothing
    is recorded and the answer is still ``ok``. In a batch (an app sending plays it kept offline), songs that are
    unknown, hidden or unavailable are skipped; when none of the ids can be used → 70."""
    ctx.require(PERMISSION)
    values = ctx.params.list("id")
    if not values:
        raise missing("id")
    times = ctx.params.int_list("time")
    if times and len(times) != len(values):
        raise invalid("time", "must be sent once for each id")
    submission = ctx.params.bool("submission", True)
    found = visibility.visible_tracks_by_position(ctx, values)
    plays = [
        (track, times[index] if times else None) for index, track in enumerate(found) if track is not None
    ]
    if not plays:
        raise not_found("Song")
    if not submission:
        nowplaying.announce(ctx, plays[-1][0])
        return {}
    for track, when in plays:
        nowplaying.scrobble(ctx, track, when)
    return {}


def _rate(ctx: Ctx) -> float:
    raw = (ctx.params.str("playbackRate") or "").strip()
    if not raw:
        return 1.0
    try:
        rate = float(raw)
    except ValueError as exc:
        raise invalid("playbackRate", "must be a number") from exc
    if not math.isfinite(rate) or not 0 < rate <= nowplaying.MAX_RATE:
        raise invalid("playbackRate", f"must be more than 0 and at most {nowplaying.MAX_RATE:g}")
    return rate


@method("reportPlayback")
def report_playback(ctx: Ctx) -> Payload:
    """OpenSubsonic ``playbackReport``: ``mediaId``, ``mediaType`` (``song``; Sonara has no podcasts), ``positionMs``,
    ``state`` (starting, playing, paused, stopped), ``playbackRate`` (1), ``ignoreScrobble`` (false)."""
    ctx.require(PERMISSION)
    media_id = ctx.params.required("mediaId")
    media_type = ctx.params.required("mediaType")
    position_ms = ctx.params.required_int("positionMs", min=0, max=24 * 3600 * 1000)
    state = ctx.params.required("state")
    if media_type == "podcast":
        raise generic("Sonara doesn't have podcasts.")
    if media_type != "song":
        raise invalid("mediaType", "must be song or podcast")
    if state not in nowplaying.STATES:
        raise invalid("state", "must be starting, playing, paused or stopped")
    rate = _rate(ctx)
    ignore = ctx.params.bool("ignoreScrobble", False)
    track = visibility.get_visible_track(ctx, media_id)
    nowplaying.report(ctx, track, state=state, position_ms=position_ms, rate=rate, ignore_scrobble=ignore)
    return {}


@method("getNowPlaying")
def get_now_playing(ctx: Ctx) -> Payload:
    """What the caller plays (in Subsonic apps and Sonara's own players), and what others play when their public
    profile shares it. Never counts a play."""
    ctx.require(PERMISSION)
    return {"nowPlaying": {"entry": nowplaying.entries(ctx)}}
