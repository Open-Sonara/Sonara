"""The OpenSubsonic response shapes, built in one query per kind of fact for a whole list (never per row).

Every endpoint that returns songs, albums, artists or playlists uses these:

- :func:`songs` / :func:`song` → ``Child`` (``song``, ``entry``) for loaded ``Track`` rows.
- :func:`albums` / :func:`album` → ``AlbumID3`` (``getAlbum``, ``getAlbumList2``, ``search3``, ``getStarred2``…).
- :func:`album_dirs` → an album as a folder ``Child`` with ``isDir: true`` (``getAlbumList``, ``getMusicDirectory``,
  ``getStarred``).
- :func:`artists` / :func:`artist` → ``ArtistID3``.
- :func:`playlists` / :func:`playlist` → ``Playlist`` (without entries; add ``entry: songs(...)``).

The person's own facts (favorites, ratings, play counts, last played, bookmarks) are the signed-in person's. Counts
and durations cover visible available tracks only (the session's restrictions apply to every query here). Dates are
ISO 8601 UTC strings, durations seconds, positions milliseconds. OpenSubsonic fields Sonara supports are always
present, empty when unknown (``""``, ``[]``, ``{}``, ``0`` for ``bpm``).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import aliased

from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    AudioFeatures,
    AudioFile,
    Favorite,
    Genre,
    Mood,
    Playlist,
    PlaylistEntry,
    PlaylistMember,
    SubsonicBookmark,
    Track,
    TrackArtist,
    TrackGenre,
    TrackMood,
    User,
    UserRating,
    UserTrackStatistics,
    VirtualTrack,
)
from sonara.services.subsonic import ids
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.envelope import iso
from sonara.services.subsonic.visibility import album_visible

Payload = dict[str, Any]

RELEASE_TYPES = {"album": "Album", "ep": "EP", "single": "Single", "compilation": "Compilation", "live": "Live",
                 "soundtrack": "Soundtrack", "remix": "Remix", "other": "Other"}  # fmt: skip
CONTRIBUTOR_ROLES = ("composer", "producer", "remixer")
ARTIST_ROLE_ORDER = ("albumartist", "artist", "composer", "producer", "remixer")
MAX_ALBUM_GENRES = 5
_USER_GENRE_SOURCE = "user"

# What a virtual track's segment is served as (services/compilations/service.py segment_file: lossless sources are cut
# to FLAC, known lossy codecs are copied, anything else becomes Opus).
_LOSSLESS = {"flac", "alac", "wav", "aiff", "pcm_s16le", "pcm_s24le", "ape", "wavpack", "pcm"}
_SEGMENT_FORMATS = {"mp3": ("mp3", "audio/mpeg"), "aac": ("m4a", "audio/mp4"), "opus": ("opus", "audio/ogg"),
                    "vorbis": ("ogg", "audio/ogg")}  # fmt: skip


def _ids(values: Sequence[Any]) -> list[uuid.UUID]:
    return list(dict.fromkeys(v.id for v in values))


def _starred(ctx: Ctx, entity_type: str, entity_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, datetime]:
    if not entity_ids:
        return {}
    rows = ctx.db.execute(
        select(Favorite.entity_id, Favorite.created_at).where(
            Favorite.user_id == ctx.user.id,
            Favorite.entity_type == entity_type,
            in_values(Favorite.entity_id, entity_ids),
        )
    )
    return dict(rows.all())


def _segment_name(value: str | None, fallback: str) -> str:
    text = (value or "").replace("/", "_").replace("\\", "_").strip()
    return text or fallback


def _comment(tags: dict[str, Any] | None) -> str:
    for key, values in (tags or {}).items():
        folded = str(key).lower()
        if "itun" in folded:
            continue
        if folded in ("comment", "description", "©cmt") or folded.startswith("comm:"):
            if isinstance(values, list) and values:
                return str(values[0])[:1000]
            if isinstance(values, str) and values:
                return values[:1000]
    return ""


def _people(artists: Sequence[Artist]) -> list[Payload]:
    return [{"id": str(a.id), "name": a.name} for a in artists]


# --- songs (Child) ------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class TrackFacts:
    """Everything a ``Child`` needs beyond the loaded ``Track`` (one query per kind)."""

    genres: dict[uuid.UUID, list[str]] = field(default_factory=dict)
    starred: dict[uuid.UUID, datetime] = field(default_factory=dict)
    ratings: dict[uuid.UUID, int] = field(default_factory=dict)
    plays: dict[uuid.UUID, tuple[int, datetime | None]] = field(default_factory=dict)
    bpm: dict[uuid.UUID, float] = field(default_factory=dict)  # by audio file id
    moods: dict[uuid.UUID, list[str]] = field(default_factory=dict)
    bookmarks: dict[uuid.UUID, int] = field(default_factory=dict)
    segments: dict[uuid.UUID, AudioFile] = field(default_factory=dict)  # virtual track id → its source's file


def track_facts(ctx: Ctx, tracks: Sequence[Track]) -> TrackFacts:
    from sonara.services.metadata.genres import track_genres

    facts = TrackFacts()
    track_ids = _ids(tracks)
    if not track_ids:
        return facts
    db, user = ctx.db, ctx.user
    facts.genres = {tid: [g.name for g, _, _ in items] for tid, items in track_genres(db, track_ids).items()}
    facts.starred = _starred(ctx, "track", track_ids)
    facts.ratings = {
        tid: int(r)
        for tid, r in db.execute(
            select(UserRating.track_id, UserRating.rating).where(
                UserRating.user_id == user.id, in_values(UserRating.track_id, track_ids)
            )
        )
    }
    facts.plays = {
        tid: (int(count or 0), last)
        for tid, count, last in db.execute(
            select(UserTrackStatistics.track_id, UserTrackStatistics.play_count, UserTrackStatistics.last_played_at)
            .where(UserTrackStatistics.user_id == user.id, in_values(UserTrackStatistics.track_id, track_ids))
        )
    }  # fmt: skip
    file_ids = [t.primary_audio_file_id for t in tracks if t.primary_audio_file_id is not None]
    if file_ids:
        facts.bpm = {
            fid: float(bpm)
            for fid, bpm in db.execute(
                select(AudioFeatures.audio_file_id, AudioFeatures.bpm).where(
                    in_values(AudioFeatures.audio_file_id, file_ids),
                    AudioFeatures.status == "ok",
                    AudioFeatures.bpm.isnot(None),
                )
            )
            if bpm is not None
        }
    moods: dict[uuid.UUID, list[str]] = defaultdict(list)
    for tid, name in db.execute(
        select(TrackMood.track_id, Mood.name)
        .join(Mood, Mood.id == TrackMood.mood_id)
        .where(in_values(TrackMood.track_id, track_ids), Mood.kind == "mood")
        .distinct()
        .order_by(TrackMood.track_id, Mood.name)
    ):
        moods[tid].append(name)
    facts.moods = dict(moods)
    facts.bookmarks = {
        tid: int(pos)
        for tid, pos in db.execute(
            select(SubsonicBookmark.track_id, SubsonicBookmark.position_ms).where(
                SubsonicBookmark.user_id == user.id, in_values(SubsonicBookmark.track_id, track_ids)
            )
        )
    }
    virtual = [t.id for t in tracks if t.primary_audio_file_id is None]
    if virtual:
        # Core alias: whether the source track itself is visible doesn't matter for its file's format
        source = Track.__table__.alias("segment_source")
        rows = db.execute(
            select(VirtualTrack.track_id, AudioFile)
            .join(source, source.c.id == VirtualTrack.source_track_id)
            .join(AudioFile, AudioFile.id == source.c.primary_audio_file_id)
            .where(in_values(VirtualTrack.track_id, virtual))
        )
        facts.segments = dict(rows.all())
    return facts


def _file_format(audio: AudioFile) -> tuple[str, str]:
    from sonara.services.library.streaming import media_type

    suffix = PurePosixPath(audio.relative_path).suffix.lstrip(".").lower() or audio.container.lower()
    return suffix, media_type(audio)


def _segment_format(source: AudioFile) -> tuple[str, str, int | None]:
    """(suffix, content type, bitrate) of a virtual track's segment cut from ``source``."""
    codec = (source.codec or "").lower()
    if codec in _LOSSLESS or source.lossless:
        return "flac", "audio/flac", source.bitrate_kbps
    known = _SEGMENT_FORMATS.get(codec)
    if known is None:
        return "opus", "audio/ogg", 192
    return known[0], known[1], source.bitrate_kbps


def _child(track: Track, facts: TrackFacts) -> Payload:
    album = track.album
    audio = track.primary_audio_file
    display = track.display_artists
    primary = track.primary_artists
    album_artist = album.album_artist if album is not None else None
    genres = facts.genres.get(track.id, [])
    plays, last_played = facts.plays.get(track.id, (0, None))
    starred = facts.starred.get(track.id)
    year = track.release_year or (album.release_year if album is not None else None)
    duration_ms = (
        track.duration_ms if track.duration_ms is not None else (audio.duration_ms if audio else None)
    )
    artist_name = ", ".join(a.name for a in display)
    album_artist_name = album_artist.name if album_artist is not None else ""
    out: Payload = {
        "id": str(track.id),
        "parent": str(album.id) if album is not None else None,
        "isDir": False,
        "title": track.title,
        "album": album.title if album is not None else None,
        "artist": artist_name or None,
        "track": track.track_number,
        "year": year,
        "genre": genres[0] if genres else None,
        "coverArt": ids.track_art(track),
    }
    folder = f"{_segment_name(album_artist_name or artist_name, 'Unknown artist')}/"
    if album is not None:
        folder += f"{_segment_name(album.title, 'Unknown album')}/"
    source = facts.segments.get(track.id) if audio is None else None
    if audio is not None:
        suffix, content_type = _file_format(audio)
        out |= {
            "size": audio.size_bytes,
            "contentType": content_type,
            "suffix": suffix,
            "bitRate": audio.bitrate_kbps,
            "bitDepth": audio.bit_depth,
            "samplingRate": audio.sample_rate_hz,
            "channelCount": audio.channels,
        }
        path = folder + _segment_name(PurePosixPath(audio.relative_path).name, f"{track.id}.{suffix}")
    elif source is not None:
        suffix, content_type, bitrate = _segment_format(source)
        out |= {
            "contentType": content_type,
            "suffix": suffix,
            "bitRate": bitrate,
            "bitDepth": source.bit_depth if suffix == "flac" else None,
            "samplingRate": source.sample_rate_hz,
            "channelCount": source.channels,
        }
        number = f"{track.track_number:02d} - " if track.track_number is not None else ""
        path = folder + _segment_name(f"{number}{track.title}.{suffix}", f"{track.id}.{suffix}")
    else:
        path = None
    rating = facts.ratings.get(track.id)
    bookmark = facts.bookmarks.get(track.id)
    bpm = facts.bpm.get(track.primary_audio_file_id) if track.primary_audio_file_id is not None else None
    replay_gain: Payload = {}
    if audio is not None:
        replay_gain = {"trackGain": audio.replaygain_track_db, "albumGain": audio.replaygain_album_db,
                       "trackPeak": audio.replaygain_track_peak}  # fmt: skip
    contributors = [
        {"role": link.role, "artist": {"id": str(link.artist.id), "name": link.artist.name}}
        for link in track.artist_links
        if link.role in CONTRIBUTOR_ROLES
    ]
    out |= {
        "duration": round(duration_ms / 1000) if duration_ms is not None else None,
        "path": path,
        "isVideo": False,
        "userRating": rating,
        "playCount": plays,
        "discNumber": track.disc_number,
        "created": iso(track.added_at),
        "starred": iso(starred) if starred is not None else None,
        "albumId": str(album.id) if album is not None else None,
        "artistId": str(primary[0].id) if primary else (str(display[0].id) if display else None),
        "type": "music",
        "mediaType": "song",
        "bookmarkPosition": bookmark,
        "played": iso(last_played) if last_played is not None else None,
        "bpm": round(bpm) if bpm is not None else 0,
        "comment": _comment(audio.tags_raw) if audio is not None else "",
        "sortName": "",
        "musicBrainzId": str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else "",
        "isrc": [track.isrc] if track.isrc else [],
        "genres": [{"name": g} for g in genres],
        "artists": _people(display),
        "displayArtist": artist_name,
        "albumArtists": _people([album_artist]) if album_artist is not None else [],
        "displayAlbumArtist": album_artist_name,
        "contributors": contributors,
        "displayComposer": track.composer or "",
        "moods": facts.moods.get(track.id, []),
        "replayGain": replay_gain,
        "explicitStatus": "explicit"
        if track.explicit is True
        else "clean"
        if track.explicit is False
        else "",
        "works": [],
        "movements": [],
        "groupings": [],
    }
    return out


def songs(ctx: Ctx, tracks: Sequence[Track], facts: TrackFacts | None = None) -> list[Payload]:
    """``Child`` objects for ``tracks`` (in their order; repeats allowed). ``facts``: already loaded ones."""
    facts = facts if facts is not None else track_facts(ctx, tracks)
    return [_child(t, facts) for t in tracks]


def song(ctx: Ctx, track: Track) -> Payload:
    return songs(ctx, [track])[0]


# --- albums (AlbumID3 and folder children) ------------------------------------------------------------------------


@dataclass(slots=True)
class AlbumFacts:
    sizes: dict[uuid.UUID, tuple[int, int]] = field(default_factory=dict)  # song count, duration ms
    explicit: dict[uuid.UUID, str] = field(default_factory=dict)  # explicitStatus
    genres: dict[uuid.UUID, list[str]] = field(default_factory=dict)  # most frequent first, at most 5
    plays: dict[uuid.UUID, tuple[int, datetime | None]] = field(default_factory=dict)
    starred: dict[uuid.UUID, datetime] = field(default_factory=dict)


def album_facts(ctx: Ctx, albums: Sequence[Album]) -> AlbumFacts:
    facts = AlbumFacts()
    album_ids = _ids(albums)
    if not album_ids:
        return facts
    db = ctx.db
    for album_id, count, duration, any_explicit, any_clean in db.execute(
        select(Track.album_id, func.count(Track.id), func.coalesce(func.sum(Track.duration_ms), 0),
               func.bool_or(Track.explicit.is_(True)), func.bool_or(Track.explicit.is_(False)))
        .where(in_values(Track.album_id, album_ids), Track.available.is_(True))
        .group_by(Track.album_id)
    ):  # fmt: skip
        facts.sizes[album_id] = (int(count), int(duration or 0))
        facts.explicit[album_id] = "explicit" if any_explicit else "clean" if any_clean else ""
    chosen = aliased(TrackGenre, name="user_genre")
    counted: dict[uuid.UUID, list[tuple[int, str]]] = defaultdict(list)
    for album_id, name, count in db.execute(
        select(Track.album_id, Genre.name, func.count(func.distinct(Track.id)))
        .join(TrackGenre, TrackGenre.track_id == Track.id)
        .join(Genre, Genre.id == TrackGenre.genre_id)
        .where(
            in_values(Track.album_id, album_ids),
            Track.available.is_(True),
            # a person's own choice replaces every automatic genre of that track (genres.track_genres)
            or_(
                TrackGenre.source == _USER_GENRE_SOURCE,
                ~exists().where(chosen.track_id == Track.id, chosen.source == _USER_GENRE_SOURCE),
            ),
        )
        .group_by(Track.album_id, Genre.name)
    ):
        if album_id is not None:
            counted[album_id].append((int(count), name))
    facts.genres = {
        aid: [name for _, name in sorted(items, key=lambda i: (-i[0], i[1]))[:MAX_ALBUM_GENRES]]
        for aid, items in counted.items()
    }
    for album_id, count, last in db.execute(
        select(Track.album_id, func.sum(UserTrackStatistics.play_count), func.max(UserTrackStatistics.last_played_at))
        .join(Track, Track.id == UserTrackStatistics.track_id)
        .where(UserTrackStatistics.user_id == ctx.user.id, in_values(Track.album_id, album_ids),
               Track.available.is_(True))
        .group_by(Track.album_id)
    ):  # fmt: skip
        if album_id is not None:
            facts.plays[album_id] = (int(count or 0), last)
    facts.starred = _starred(ctx, "album", album_ids)
    return facts


def _album_year(album: Album) -> int | None:
    return album.release_year or (album.release_date.year if album.release_date else None)


def _album_common(album: Album, facts: AlbumFacts) -> Payload:
    count, duration_ms = facts.sizes.get(album.id, (0, 0))
    plays, last = facts.plays.get(album.id, (0, None))
    genres = facts.genres.get(album.id, [])
    starred = facts.starred.get(album.id)
    return {
        "id": str(album.id),
        "artist": album.album_artist.name,
        "year": _album_year(album),
        "genre": genres[0] if genres else None,
        "coverArt": ids.album_art(album.id) if album.artwork_id else None,
        "songCount": count,
        "duration": round(duration_ms / 1000),
        "playCount": plays,
        "created": iso(album.created_at),
        "starred": iso(starred) if starred is not None else None,
        "_played": iso(last) if last is not None else None,
        "_genres": genres,
    }


def _album_id3(album: Album, facts: AlbumFacts) -> Payload:
    common = _album_common(album, facts)
    played, genres = common.pop("_played"), common.pop("_genres")
    if album.release_date is not None:
        release: Payload = {"year": album.release_date.year, "month": album.release_date.month,
                            "day": album.release_date.day}  # fmt: skip
    elif album.release_year is not None:
        release = {"year": album.release_year}
    else:
        release = {}
    artist = album.album_artist
    return {
        "id": common["id"],
        "name": album.title,
        "version": album.edition_label or "",
        "artist": common["artist"],
        "artistId": str(artist.id),
        "coverArt": common["coverArt"],
        "songCount": common["songCount"],
        "duration": common["duration"],
        "playCount": common["playCount"],
        "created": common["created"],
        "starred": common["starred"],
        "year": common["year"],
        "genre": common["genre"],
        "played": played,
        "recordLabels": [{"name": album.label}] if album.label else [],
        "musicBrainzId": str(album.musicbrainz_release_id) if album.musicbrainz_release_id else "",
        "genres": [{"name": g} for g in genres],
        "artists": _people([artist]),
        "displayArtist": artist.name,
        "releaseTypes": [RELEASE_TYPES.get(album.album_type, "Other")],
        "moods": [],
        "sortName": "",
        "originalReleaseDate": {"year": album.original_year} if album.original_year else {},
        "releaseDate": release,
        "isCompilation": bool(album.compilation or album.album_type == "compilation"),
        "explicitStatus": facts.explicit.get(album.id, ""),
        "discTitles": [],
    }


def albums(ctx: Ctx, items: Sequence[Album], facts: AlbumFacts | None = None) -> list[Payload]:
    """``AlbumID3`` objects (no ``song``: add ``"song": songs(...)`` for ``getAlbum``)."""
    facts = facts if facts is not None else album_facts(ctx, items)
    return [_album_id3(a, facts) for a in items]


def album(ctx: Ctx, item: Album) -> Payload:
    return albums(ctx, [item])[0]


def album_dirs(ctx: Ctx, items: Sequence[Album], facts: AlbumFacts | None = None) -> list[Payload]:
    """Albums as folder children (``isDir: true``, ``parent`` = the album artist's id)."""
    facts = facts if facts is not None else album_facts(ctx, items)
    out = []
    for item in items:
        common = _album_common(item, facts)
        common.pop("_played")
        common.pop("_genres")
        out.append({
            "id": common["id"],
            "parent": str(item.album_artist_id),
            "isDir": True,
            "title": item.title,
            "album": item.title,
            "artist": common["artist"],
            "year": common["year"],
            "genre": common["genre"],
            "coverArt": common["coverArt"],
            "created": common["created"],
            "starred": common["starred"],
            "playCount": common["playCount"],
            "duration": common["duration"],
            "songCount": common["songCount"],
        })  # fmt: skip
    return out


# --- artists (ArtistID3) ------------------------------------------------------------------------------------------


@dataclass(slots=True)
class ArtistFacts:
    album_counts: dict[uuid.UUID, int] = field(default_factory=dict)
    album_art: set[uuid.UUID] = field(default_factory=set)  # artists with an album that has art
    roles: dict[uuid.UUID, set[str]] = field(default_factory=dict)
    starred: dict[uuid.UUID, datetime] = field(default_factory=dict)


def artist_facts(ctx: Ctx, items: Sequence[Artist]) -> ArtistFacts:
    facts = ArtistFacts()
    artist_ids = _ids(items)
    if not artist_ids:
        return facts
    db = ctx.db
    for artist_id, count, with_art in db.execute(
        select(Album.album_artist_id, func.count(Album.id), func.bool_or(Album.artwork_id.isnot(None)))
        .where(in_values(Album.album_artist_id, artist_ids), album_visible())
        .group_by(Album.album_artist_id)
    ):
        facts.album_counts[artist_id] = int(count)
        if with_art:
            facts.album_art.add(artist_id)
    roles: dict[uuid.UUID, set[str]] = defaultdict(set)
    for artist_id, role in db.execute(
        select(TrackArtist.artist_id, TrackArtist.role)
        .join(Track, Track.id == TrackArtist.track_id)
        .where(in_values(TrackArtist.artist_id, artist_ids), Track.available.is_(True))
        .distinct()
    ):
        roles[artist_id].add("artist" if role in ("primary", "featured") else role)
    for artist_id in facts.album_counts:
        roles[artist_id].add("albumartist")
    facts.roles = dict(roles)
    facts.starred = _starred(ctx, "artist", artist_ids)
    return facts


def artists(ctx: Ctx, items: Sequence[Artist], facts: ArtistFacts | None = None) -> list[Payload]:
    """``ArtistID3`` objects (no ``album``: add ``"album": albums(...)`` for ``getArtist``). No ``artistImageUrl``."""
    facts = facts if facts is not None else artist_facts(ctx, items)
    out = []
    for item in items:
        starred = facts.starred.get(item.id)
        has_art = item.artwork_id is not None or item.id in facts.album_art
        roles = facts.roles.get(item.id, set())
        out.append({
            "id": str(item.id),
            "name": item.name,
            "coverArt": ids.artist_art(item.id) if has_art else None,
            "albumCount": facts.album_counts.get(item.id, 0),
            "starred": iso(starred) if starred is not None else None,
            "musicBrainzId": str(item.musicbrainz_id) if item.musicbrainz_id else "",
            "sortName": item.sort_name or "",
            "disambiguation": "",
            "roles": [r for r in ARTIST_ROLE_ORDER if r in roles],
        })  # fmt: skip
    return out


def artist(ctx: Ctx, item: Artist) -> Payload:
    return artists(ctx, [item])[0]


# --- playlists ----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class PlaylistFacts:
    sizes: dict[uuid.UUID, tuple[int, int]] = field(
        default_factory=dict
    )  # visible available entries, duration ms
    covers: set[uuid.UUID] = field(default_factory=set)  # playlists with album covers for a mosaic
    editable: set[uuid.UUID] = field(default_factory=set)  # the caller may add and remove entries
    members: dict[uuid.UUID, list[str]] = field(default_factory=dict)  # usernames, for the owner's playlists


def playlist_facts(ctx: Ctx, items: Sequence[Playlist]) -> PlaylistFacts:
    from sonara.services import playlists as playlist_service

    facts = PlaylistFacts()
    playlist_ids = _ids(items)
    if not playlist_ids:
        return facts
    db = ctx.db
    for playlist_id, count, duration in db.execute(
        select(PlaylistEntry.playlist_id, func.count(PlaylistEntry.id), func.coalesce(func.sum(Track.duration_ms), 0))
        .join(Track, Track.id == PlaylistEntry.track_id)
        .where(in_values(PlaylistEntry.playlist_id, playlist_ids), Track.available.is_(True))
        .group_by(PlaylistEntry.playlist_id)
    ):  # fmt: skip
        facts.sizes[playlist_id] = (int(count), int(duration or 0))
    without_art = [p.id for p in items if p.artwork_id is None]
    if without_art:
        facts.covers = {
            pid for pid, covers in playlist_service.cover_artwork_ids(db, without_art).items() if covers
        }
    access = playlist_service.access_map(db, items, ctx.user)
    facts.editable = {
        pid for pid, rights in access.items() if rights.add and (rights.remove_any or rights.remove_own)
    }
    owned = [p.id for p in items if p.owner_id == ctx.user.id]
    if owned:
        members: dict[uuid.UUID, list[str]] = defaultdict(list)
        for playlist_id, username in db.execute(
            select(PlaylistMember.playlist_id, User.username)
            .join(User, User.id == PlaylistMember.user_id)
            .where(PlaylistMember.playlist_id.in_(owned))
            .order_by(PlaylistMember.playlist_id, User.username)
        ):
            members[playlist_id].append(username)
        facts.members = dict(members)
    return facts


def playlists(ctx: Ctx, items: Sequence[Playlist], facts: PlaylistFacts | None = None) -> list[Payload]:
    """``Playlist`` objects (no ``entry``: add ``"entry": songs(...)`` for ``getPlaylist``). ``readonly`` is true when
    the caller can't change the entries (smart, source-managed and snapshot playlists, or not the owner or a
    collaborator)."""
    facts = facts if facts is not None else playlist_facts(ctx, items)
    out = []
    for item in items:
        count, duration_ms = facts.sizes.get(item.id, (0, 0))
        has_art = item.artwork_id is not None or item.id in facts.covers
        out.append({
            "id": str(item.id),
            "name": item.name,
            "comment": item.description or "",
            "owner": item.owner.username,
            "public": item.visibility != "private",
            "songCount": count,
            "duration": round(duration_ms / 1000),
            "created": iso(item.created_at),
            "changed": iso(item.updated_at),
            "coverArt": ids.playlist_art(item.id) if has_art else None,
            "readonly": item.id not in facts.editable,
            "allowedUser": facts.members.get(item.id, []) if item.owner_id == ctx.user.id else [],
        })  # fmt: skip
    return out


def playlist(ctx: Ctx, item: Playlist) -> Payload:
    return playlists(ctx, [item])[0]
