"""Sonara's own data as normalized migration records (builder MP; decisions §14, spec §54.43-54.45): what exports and
migration bundles write, read in pages so nothing loads a whole library at once.

**Source ids are origin-qualified**: ``<instance id>:<row id>`` (``instance.instance_id``), so ids from two
installations never collide and a bundle that comes back to the server it started on is recognized (echo prevention,
MX49). A row this server imported from another Sonara bundle keeps the id it had at its origin (the mapping's source
entity id), so its origin stays the first installation however many times it moves.

Readers never return credentials, password hashes, signed URLs or absolute paths: a recording's file appears as its
path relative to its library root, and only when the caller asks (server bundles for administrators).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    Collection,
    Composition,
    FlowWorkflow,
    ImportedPlayStatistic,
    ListeningEvent,
    ListeningEventSource,
    MigrationSource,
    MigrationSourceMapping,
    MusicVideo,
    Playlist,
    PlaylistEntry,
    PlaylistFolder,
    QualityProfile,
    RecordingRelationship,
    SmartPlaylist,
    Tag,
    Track,
    TrackExternalId,
    TrackGenre,
    TrackLyrics,
    TrackTag,
    TrackVideoLink,
    User,
    UserPreferences,
    UserRating,
    UserTrackStatistics,
)
from sonara.models.external_discovery import FollowedArtist
from sonara.models.metadata import Genre
from sonara.models.playlists import Favorite
from sonara.services.migrate import records as rec

BUNDLE_ADAPTER = "sonara_bundle"
HISTORY_ADAPTER = "sonara_history"  # an Insights history file: its plays keep their ids too
CHUNK = 1000
TAG_CHUNK = 1000  # recordings per TagRecord (a tag on more is split into several records with the same id)
LYRICS_SOURCES = ("user", "lrclib")  # lyrics that may travel: entered by people or shared through LRCLIB
VIDEO_SERVICES = ("youtube", "vimeo", "dailymotion")  # embedded videos (local and uploaded files stay)
# settings groups a bundle may carry: no secrets, no paths, nothing tied to this installation's services
PORTABLE_SETTINGS = ("audio", "matching", "metadata", "analysis", "lyrics", "recognition", "duplicates", "videos",
                     "versions", "compilations", "discovery", "collections", "quality", "watch")  # fmt: skip
PREFERENCE_COLUMNS = ("theme", "accent_color", "streaming_quality", "custom_bitrate_kbps", "custom_codec",
                      "remote_streaming_quality", "remote_custom_bitrate_kbps", "remote_custom_codec", "timezone",
                      "muted_notifications")  # fmt: skip
_SECRETISH = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "private_key",
    "cookie",
    "session",
)


# --- bundle-only records (decisions §14; categories.BUNDLE_ONLY and music videos) --------------------------------


@dataclass(slots=True)
class LyricsRecord:
    """Lyrics people entered (``source`` ``user``) or shared through LRCLIB, for one recording."""

    source_id: str
    track: rec.TrackRecord
    source: str = "user"
    synced_lrc: str | None = None
    plain_text: str | None = None
    language: str | None = None
    offset_ms: int = 0


@dataclass(slots=True)
class VideoLinkRecord:
    track: rec.TrackRecord
    status: str = "confirmed"
    same_recording: bool = False
    sync_offset_ms: int = 0
    is_default: bool = False


@dataclass(slots=True)
class MusicVideoRecord:
    """A music video on an embedded service (``source_kind`` youtube, vimeo, dailymotion; ``source_ref`` the
    service's video id) and the recordings it's linked to."""

    source_id: str
    title: str
    source_kind: str
    source_ref: str
    artist: str | None = None
    kind: str = "official"
    channel: str | None = None
    channel_id: str | None = None
    official: bool = False
    duration_ms: int | None = None
    links: list[VideoLinkRecord] = field(default_factory=list)


@dataclass(slots=True)
class PreferencesRecord:
    """A person's supported preferences (``values``: columns of ``user_preferences`` and the free-form
    ``preferences`` map)."""

    source_id: str
    source_user_id: str = ""
    values: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SettingsRecord:
    """One server settings group (only :data:`PORTABLE_SETTINGS`, secret-looking fields removed)."""

    source_id: str
    group: str
    value: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class WorkflowRecord:
    """A Flow workflow as its portable file (``services/flow/portable.export``): imported turned off (MC)."""

    source_id: str
    name: str
    scope: str = "personal"
    portable: dict[str, Any] = field(default_factory=dict)
    source_user_id: str = ""


@dataclass(slots=True)
class RelationshipRecord:
    """A confirmed recording relationship (§48): ``derived_from`` another recording (``related``: remix, nightcore,
    edit…) or ``recording_of`` a composition (``composition``: its title, original artist, MusicBrainz work id and
    ISWC, so the importing server finds or creates it)."""

    source_id: str
    kind: str
    track: rec.TrackRecord
    related: rec.TrackRecord | None = None
    origin: str = "auto"
    composition: dict[str, str] | None = None


def qualify(instance: str, local_id: Any) -> str:
    """An origin-qualified source id (``<instance>:<id>``)."""
    return f"{instance}:{local_id}"[: rec.ID_MAX]


def origin_of(source_id: str) -> tuple[str, str] | None:
    """``(instance, rest)`` of an origin-qualified id (None when it isn't one)."""
    instance, sep, rest = source_id.partition(":")
    if not sep or not instance or not rest:
        return None
    return instance, rest


def secretish(key: str) -> bool:
    lowered = key.lower()
    return any(word in lowered for word in _SECRETISH)


def _absolute_path(value: str) -> bool:
    text = value.strip()
    return text.startswith(("/", "\\\\")) or (len(text) > 2 and text[1] == ":" and text[2] in "\\/")


def scrub(value: Any, depth: int = 0) -> Any:
    """A settings value without secret-looking keys, URLs with credentials or absolute paths (dropped, not
    masked)."""
    if depth > 8:
        return None
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if secretish(str(key)):
                continue
            cleaned = scrub(item, depth + 1)
            if cleaned is _DROP:
                continue
            out[str(key)] = cleaned
        return out
    if isinstance(value, list):
        return [v for v in (scrub(item, depth + 1) for item in value) if v is not _DROP]
    if isinstance(value, str) and (
        _absolute_path(value) or ("://" in value and "@" in value.split("://", 1)[1])
    ):
        return _DROP
    return value


class _Drop:
    pass


_DROP = _Drop()


def _chunks(values: list[Any], size: int = CHUNK) -> Iterator[list[Any]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


class Reader:
    """Reads Sonara rows as normalized records. ``with_paths``: recordings carry their path relative to their library
    root (server bundles only)."""

    def __init__(self, db: Session, *, instance: str, with_paths: bool = False) -> None:
        self.db, self.instance, self.with_paths = db, instance, with_paths

    # --- origins and recordings ---------------------------------------------------------------------------------

    def origins(self, entity_type: str, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
        """Origin ids of rows this server imported from Sonara bundles (their mappings' source entity ids)."""
        wanted = list(dict.fromkeys(ids))
        out: dict[uuid.UUID, str] = {}
        for chunk in _chunks(wanted):
            rows = self.db.execute(
                select(MigrationSourceMapping.dest_id, MigrationSourceMapping.source_entity_id)
                .join(MigrationSource, MigrationSource.id == MigrationSourceMapping.source_id)
                .where(MigrationSource.adapter == BUNDLE_ADAPTER, MigrationSourceMapping.entity_type == entity_type,
                       in_values(MigrationSourceMapping.dest_id, chunk))
                .order_by(MigrationSourceMapping.first_imported_at)
            ).all()  # fmt: skip
            for dest_id, source_entity_id in rows:
                if dest_id is not None and dest_id not in out and origin_of(str(source_entity_id)):
                    out[dest_id] = str(source_entity_id)
        return out

    def sid(self, entity_type: str, local_id: uuid.UUID, known: dict[uuid.UUID, str] | None = None) -> str:
        if known is not None and local_id in known:
            return known[local_id]
        return qualify(self.instance, local_id)

    def tracks(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, rec.TrackRecord]:
        """Track records for a batch of recordings (identifiers, a snapshot, provider ids, the file checksum)."""
        wanted = [i for i in dict.fromkeys(ids) if i is not None]
        out: dict[uuid.UUID, rec.TrackRecord] = {}
        for chunk in _chunks(wanted):
            origins = self.origins("track", chunk)
            providers: dict[uuid.UUID, dict[str, str]] = {}
            for provider, external_id, track_id in self.db.execute(
                select(TrackExternalId.provider, TrackExternalId.external_id, TrackExternalId.track_id)
                .where(in_values(TrackExternalId.track_id, chunk))
            ):  # fmt: skip
                providers.setdefault(track_id, {}).setdefault(str(provider), str(external_id))
            genres: dict[uuid.UUID, list[str]] = {}
            for track_id, name in self.db.execute(
                select(TrackGenre.track_id, Genre.name).join(Genre, Genre.id == TrackGenre.genre_id)
                .where(in_values(TrackGenre.track_id, chunk)).order_by(TrackGenre.track_id, Genre.name)
            ):  # fmt: skip
                names = genres.setdefault(track_id, [])
                if name not in names:
                    names.append(str(name))
            for track in self.db.scalars(select(Track).where(in_values(Track.id, chunk))):
                out[track.id] = self._track(
                    track, origins, providers.get(track.id, {}), genres.get(track.id, [])
                )
        return out

    def _track(self, track: Track, origins: dict[uuid.UUID, str], providers: dict[str, str],
               genres: list[str]) -> rec.TrackRecord:  # fmt: skip
        album = track.album
        audio = track.primary_audio_file
        primary = [link.artist for link in track.artist_links if link.role == "primary"]
        return rec.TrackRecord(
            source_id=self.sid("track", track.id, origins), title=track.title,
            artists=[a.name for a in track.display_artists], album=album.title if album else None,
            album_artist=album.album_artist.name if album and album.album_artist else None,
            track_number=track.track_number, disc_number=track.disc_number, duration_ms=track.duration_ms,
            year=track.release_year or (album.release_year if album else None), isrc=track.isrc,
            musicbrainz_recording_id=str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
            musicbrainz_release_id=str(album.musicbrainz_release_id) if album and album.musicbrainz_release_id
            else None,
            musicbrainz_artist_ids=[str(a.musicbrainz_id) for a in primary if a.musicbrainz_id],
            provider_ids=providers,
            path=audio.relative_path if self.with_paths and audio is not None else None,
            size_bytes=audio.size_bytes if audio is not None else None,
            checksum=f"sha256:{audio.content_hash.hex()}" if audio is not None and audio.content_hash else None,
            genres=genres[:20], explicit=track.explicit, added_at=track.added_at,
        )  # fmt: skip

    def snapshot(
        self, key: str, title: str | None, artist: str | None, album: str | None = None
    ) -> rec.TrackRecord:
        """A recording known only by the snapshot a slot kept (its file is gone or it was never in this library)."""
        return rec.TrackRecord(source_id=qualify(self.instance, key), title=title,
                               artists=[artist] if artist else [], album=album)  # fmt: skip

    # --- personal data ------------------------------------------------------------------------------------------

    def _folder_paths(self, owner_id: uuid.UUID) -> dict[uuid.UUID, list[str]]:
        folders = {
            f.id: f
            for f in self.db.scalars(select(PlaylistFolder).where(PlaylistFolder.owner_id == owner_id))
        }
        paths: dict[uuid.UUID, list[str]] = {}
        for folder_id in folders:
            chain: list[str] = []
            current = folders.get(folder_id)
            seen: set[uuid.UUID] = set()
            while current is not None and current.id not in seen and len(chain) < 8:
                seen.add(current.id)
                chain.insert(0, current.name)
                current = folders.get(current.parent_id) if current.parent_id else None
            paths[folder_id] = chain
        return paths

    def _items(self, playlist_id: uuid.UUID) -> list[rec.PlaylistItem]:
        entries = list(self.db.execute(
            select(PlaylistEntry.id, PlaylistEntry.track_id, PlaylistEntry.added_at, PlaylistEntry.title_snapshot,
                   PlaylistEntry.artist_snapshot)
            .where(PlaylistEntry.playlist_id == playlist_id).order_by(PlaylistEntry.position)
        ).all())  # fmt: skip
        tracks = self.tracks([e.track_id for e in entries if e.track_id is not None])
        items: list[rec.PlaylistItem] = []
        for index, entry in enumerate(entries):
            track = tracks.get(entry.track_id) if entry.track_id is not None else None
            if track is None:
                track = self.snapshot(f"entry:{entry.id}", entry.title_snapshot, entry.artist_snapshot)
            items.append(rec.PlaylistItem(track=track, position=index, added_at=entry.added_at))
        return items

    def playlists(self, user_id: uuid.UUID) -> Iterator[rec.PlaylistRecord]:
        """The person's own playlists (not smart ones), in their order, duplicates kept, with folders."""
        folders = self._folder_paths(user_id)
        rows = list(self.db.scalars(select(Playlist).where(Playlist.owner_id == user_id, Playlist.kind != "smart")
                                    .order_by(Playlist.position, Playlist.id)))  # fmt: skip
        origins = self.origins("playlist", [p.id for p in rows])
        for playlist in rows:
            visibility: Literal["private", "shared"] = (
                "private" if playlist.visibility == "private" else "shared"
            )
            yield rec.PlaylistRecord(
                source_id=self.sid("playlist", playlist.id, origins), name=playlist.name,
                description=playlist.description or None, items=self._items(playlist.id),
                folder_path=folders.get(playlist.folder_id, []) if playlist.folder_id else [],
                visibility=visibility, collaborative=playlist.collaborative, created_at=playlist.created_at,
                updated_at=playlist.updated_at, extra={"kind": playlist.kind, "visibility": playlist.visibility},
            )  # fmt: skip

    def smart_playlists(self, user_id: uuid.UUID) -> Iterator[rec.SmartPlaylistRecord]:
        """The person's smart playlists with their Sonara rules (generated ones regenerate and aren't included)."""
        rows = self.db.execute(
            select(Playlist, SmartPlaylist).join(SmartPlaylist, SmartPlaylist.playlist_id == Playlist.id)
            .where(Playlist.owner_id == user_id, SmartPlaylist.generator.is_(None))
            .order_by(Playlist.position, Playlist.id)
        ).all()  # fmt: skip
        origins = self.origins("smart_playlist", [p.id for p, _ in rows])
        for playlist, smart in rows:
            if (
                smart.question is not None
            ):  # what it asks Insights names things of this server: its tracks travel
                yield rec.SmartPlaylistRecord(source_id=self.sid("smart_playlist", playlist.id, origins),
                                              name=playlist.name, format="insights", items=self._items(playlist.id),
                                              created_at=playlist.created_at)  # fmt: skip
                continue
            rules = {"rules": self._labelled(smart.rules), "sort": smart.sort, "sort_direction": smart.sort_direction,
                     "limit_tracks": smart.limit_tracks, "limit_minutes": smart.limit_minutes,
                     "distinct_recordings": smart.distinct_recordings}  # fmt: skip
            yield rec.SmartPlaylistRecord(source_id=self.sid("smart_playlist", playlist.id, origins),
                                          name=playlist.name, format="sonara", rules=rules,
                                          items=self._items(playlist.id), created_at=playlist.created_at)  # fmt: skip

    def _labelled(self, tree: Any, depth: int = 0) -> Any:
        """The rule tree with a ``label`` (the genre, tag or mood name, the artist's name, the album's title) on each
        condition naming a row by id, so the importing server can look the row up by name (``smart._relink``)."""
        from sonara.services.migrate import smart

        if not isinstance(tree, dict) or depth > 16:
            return tree
        if isinstance(tree.get("rules"), list):
            return {**tree, "rules": [self._labelled(item, depth + 1) for item in tree["rules"]]}
        name = str(tree.get("field"))
        if name not in smart._ID_FIELDS:
            return tree
        try:
            ident = uuid.UUID(str(tree.get("value")))
        except ValueError:
            return tree
        row = self.db.get(smart._id_model(name), ident)
        label = (getattr(row, "name", None) or getattr(row, "title", None)) if row is not None else None
        return {**tree, "label": label} if isinstance(label, str) and label else tree

    def favorites(self, user_id: uuid.UUID) -> Iterator[rec.FavoriteRecord]:
        """Track, album and artist favorites (playlist favorites have no portable form and are left out)."""
        rows = list(self.db.execute(
            select(Favorite.entity_type, Favorite.entity_id, Favorite.created_at)
            .where(Favorite.user_id == user_id, Favorite.entity_type.in_(("track", "album", "artist")))
            .order_by(Favorite.created_at, Favorite.entity_id)
        ).all())  # fmt: skip
        for chunk in _chunks(rows):
            tracks = self.tracks([r.entity_id for r in chunk if r.entity_type == "track"])
            albums = {a.id: a for a in self.db.scalars(select(Album).where(
                in_values(Album.id, [r.entity_id for r in chunk if r.entity_type == "album"] or [uuid.uuid4()])))}  # fmt: skip
            artists = {a.id: a for a in self.db.scalars(select(Artist).where(
                in_values(Artist.id, [r.entity_id for r in chunk if r.entity_type == "artist"] or [uuid.uuid4()])))}  # fmt: skip
            for row in chunk:
                source_id = qualify(self.instance, f"{row.entity_type}:{row.entity_id}")
                if row.entity_type == "track":
                    track = tracks.get(row.entity_id)
                    if track is not None:
                        yield rec.FavoriteRecord(source_id=source_id, kind="track", track=track,
                                                 created_at=row.created_at)  # fmt: skip
                elif row.entity_type == "album" and row.entity_id in albums:
                    album = albums[row.entity_id]
                    yield rec.FavoriteRecord(
                        source_id=source_id, kind="album", name=album.title,
                        artist=album.album_artist.name if album.album_artist else None,
                        musicbrainz_id=str(album.musicbrainz_release_id) if album.musicbrainz_release_id else None,
                        created_at=row.created_at)  # fmt: skip
                elif row.entity_type == "artist" and row.entity_id in artists:
                    artist = artists[row.entity_id]
                    yield rec.FavoriteRecord(source_id=source_id, kind="artist", name=artist.name,
                                             musicbrainz_id=str(artist.musicbrainz_id) if artist.musicbrainz_id
                                             else None, created_at=row.created_at)  # fmt: skip

    def ratings(self, user_id: uuid.UUID) -> Iterator[rec.RatingRecord]:
        """Star ratings (1-5, on a 0-5 scale so they convert to themselves)."""
        rows = list(self.db.execute(select(UserRating.track_id, UserRating.rating, UserRating.updated_at)
                                    .where(UserRating.user_id == user_id).order_by(UserRating.track_id)).all())  # fmt: skip
        for chunk in _chunks(rows):
            tracks = self.tracks([r.track_id for r in chunk])
            for row in chunk:
                track = tracks.get(row.track_id)
                if track is not None:
                    yield rec.RatingRecord(source_id=qualify(self.instance, row.track_id), value=float(row.rating),
                                           scale_max=5.0, scale_min=0.0, track=track,
                                           created_at=row.updated_at)  # fmt: skip

    def follows(self, user_id: uuid.UUID) -> Iterator[rec.FollowRecord]:
        rows = list(self.db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user_id)
                                    .order_by(FollowedArtist.created_at, FollowedArtist.id)))  # fmt: skip
        origins = self.origins("follow", [r.id for r in rows])
        for row in rows:
            yield rec.FollowRecord(
                source_id=self.sid("follow", row.id, origins), name=row.name,
                musicbrainz_artist_id=str(row.musicbrainz_artist_id) if row.musicbrainz_artist_id else None,
                provider_ids={row.provider: row.external_id} if row.provider and row.external_id else {},
                followed_at=row.created_at)  # fmt: skip

    def monitoring(self, user_id: uuid.UUID) -> Iterator[rec.MonitorRecord]:
        """Followed artists with monitoring turned on (imported paused on the other side)."""
        rows = list(self.db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user_id,
                                                                 FollowedArtist.monitoring != "disabled")
                                    .order_by(FollowedArtist.created_at, FollowedArtist.id)))  # fmt: skip
        origins = self.origins("monitor", [r.id for r in rows])
        user = self.db.get(User, user_id)
        for row in rows:
            profile = None
            if row.profile_id is not None and user is not None:
                from sonara.services.collections import profiles

                try:
                    profile = profiles.export_portable(self.db, user, row.profile_id)
                except Exception:  # a profile the person can't see any more: monitoring travels without it
                    profile = None
            yield rec.MonitorRecord(
                source_id=self.sid("monitor", row.id, origins), kind="artist", name=row.name,
                musicbrainz_id=str(row.musicbrainz_artist_id) if row.musicbrainz_artist_id else None,
                provider_ids={row.provider: row.external_id} if row.provider and row.external_id else {},
                monitored=True,
                profile_source_id=qualify(self.instance, row.profile_id) if row.profile_id else None,
                options={"monitoring": row.monitoring, "notify": row.notify, "profile": profile})  # fmt: skip

    def collections(self, user: User) -> Iterator[rec.MonitorRecord]:
        """The person's Collections as their portable files (identity by MBIDs and provider ids, never row ids)."""
        from sonara.services.collections import portable

        rows = list(self.db.scalars(select(Collection).where(Collection.owner_id == user.id)
                                    .order_by(Collection.created_at, Collection.id)))  # fmt: skip
        origins = self.origins("collection", [c.id for c in rows])
        for collection in rows:
            document = portable.export(self.db, user, collection, public=True)
            yield rec.MonitorRecord(source_id=self.sid("collection", collection.id, origins), kind="collection",
                                    name=collection.name, monitored=False,
                                    options={"portable": document})  # fmt: skip

    def quality_profiles(self, owner_id: uuid.UUID | None) -> Iterator[rec.QualityProfileRecord]:
        """A person's own quality profiles, or (``None``) the server's system profiles, in their portable form."""
        from sonara.services.quality import profiles

        query = select(QualityProfile).order_by(QualityProfile.name, QualityProfile.id)
        query = query.where(
            QualityProfile.owner_id.is_(None) if owner_id is None else QualityProfile.owner_id == owner_id
        )
        rows = list(self.db.scalars(query))
        origins = self.origins("quality_profile", [p.id for p in rows])
        for profile in rows:
            yield rec.QualityProfileRecord(source_id=self.sid("quality_profile", profile.id, origins),
                                           name=profile.name, raw={"portable": profiles.export_portable(profile)})  # fmt: skip

    def listens(self, user_id: uuid.UUID) -> Iterator[rec.ListenRecord]:
        """Every play, oldest first, with its time precision (imported plays keep their origin's event id)."""
        for chunk in self._event_pages(user_id):
            ids = [e.id for e in chunk]
            origins: dict[uuid.UUID, str] = {}
            for event_id, source_event_id in self.db.execute(
                select(ListeningEventSource.event_id, ListeningEventSource.source_event_id)
                .join(MigrationSource, MigrationSource.id == ListeningEventSource.source_id)
                .where(MigrationSource.adapter.in_((BUNDLE_ADAPTER, HISTORY_ADAPTER)),
                       in_values(ListeningEventSource.event_id, ids))
            ):  # fmt: skip
                if origin_of(str(source_event_id)):
                    origins.setdefault(event_id, str(source_event_id))
            tracks = self.tracks([e.track_id for e in chunk if e.track_id is not None])
            for event in chunk:
                track = tracks.get(event.track_id) if event.track_id is not None else None
                if track is None:
                    track = self.snapshot(f"event:{event.id}", event.title_snapshot, event.artist_snapshot,
                                          event.album_snapshot)  # fmt: skip
                precision = (
                    event.time_precision if event.time_precision in ("second", "minute", "day") else "second"
                )
                yield rec.ListenRecord(
                    source_event_id=origins.get(event.id) or qualify(self.instance, event.id),
                    started_at=event.started_at, track=track, time_precision=precision,  # type: ignore[arg-type]
                    played_ms=event.played_ms, duration_ms=event.duration_ms, skipped=event.skipped,
                    counted=event.counted, device_label=event.device_label)  # fmt: skip

    def _event_pages(self, user_id: uuid.UUID) -> Iterator[list[ListeningEvent]]:
        after: tuple[datetime, uuid.UUID] | None = None
        while True:
            query = select(ListeningEvent).where(ListeningEvent.user_id == user_id)
            if after is not None:
                query = query.where((ListeningEvent.started_at > after[0])
                                    | ((ListeningEvent.started_at == after[0]) & (ListeningEvent.id > after[1])))  # fmt: skip
            chunk = list(
                self.db.scalars(query.order_by(ListeningEvent.started_at, ListeningEvent.id).limit(CHUNK))
            )
            if not chunk:
                return
            yield chunk
            after = (chunk[-1].started_at, chunk[-1].id)
            if len(chunk) < CHUNK:
                return

    def history_rows(self, user_id: uuid.UUID) -> Iterator[dict[str, Any]]:
        """Plays with their provenance, for JSON and CSV exports (where each came from, how exact its time is)."""
        sources = {
            s.id: s
            for s in self.db.scalars(select(MigrationSource).where(MigrationSource.owner_id == user_id))
        }
        for chunk in self._event_pages(user_id):
            tracks = self.tracks([e.track_id for e in chunk if e.track_id is not None])
            for event in chunk:
                track = tracks.get(event.track_id) if event.track_id is not None else None
                source = sources.get(event.migration_source_id) if event.migration_source_id else None
                yield {
                    "started_at": event.started_at, "ended_at": event.ended_at, "played_ms": event.played_ms,
                    "duration_ms": event.duration_ms, "counted": event.counted, "completed": event.completed,
                    "skipped": event.skipped,
                    "title": track.title if track else event.title_snapshot,
                    "artists": ", ".join(track.artists) if track else (event.artist_snapshot or None),
                    "album": track.album if track else event.album_snapshot,
                    "isrc": track.isrc if track else None,
                    "musicbrainz_recording_id": track.musicbrainz_recording_id if track else None,
                    "origin": event.origin or "sonara",
                    "imported_from": (source.name if source else "another app") if event.origin == "migration"
                    else None,
                    "imported_with": source.adapter if source else None,
                    "time_precision": event.time_precision or "second",
                    "duration_source": event.duration_source, "device": event.device_label,
                }  # fmt: skip

    def aggregates(self, user_id: uuid.UUID) -> Iterator[rec.AggregateRecord]:
        """Counts imported without the plays behind them (``imported_play_statistics``). Sonara's own statistics
        come from the plays themselves and travel as history, so nothing is counted twice."""
        rows = list(self.db.scalars(select(ImportedPlayStatistic).where(ImportedPlayStatistic.user_id == user_id)
                                    .order_by(ImportedPlayStatistic.created_at, ImportedPlayStatistic.id)))  # fmt: skip
        bundle_sources = set(
            self.db.scalars(select(MigrationSource.id).where(MigrationSource.adapter == BUNDLE_ADAPTER))
        )
        for chunk in _chunks(rows):
            tracks = self.tracks([r.track_id for r in chunk if r.track_id is not None])
            for row in chunk:
                track = tracks.get(row.track_id) if row.track_id is not None else None
                if track is None:
                    track = self.snapshot(f"aggregate:{row.id}", row.title_snapshot, row.artist_snapshot,
                                          row.album_snapshot)  # fmt: skip
                key = row.source_key if row.source_id in bundle_sources and origin_of(row.source_key) else (
                    qualify(self.instance, row.id))  # fmt: skip
                yield rec.AggregateRecord(source_key=key, track=track, as_of=row.as_of, play_count=row.play_count,
                                          skip_count=row.skip_count, first_played_at=row.first_played_at,
                                          last_played_at=row.last_played_at, listened_ms=row.listened_ms)  # fmt: skip

    def statistics(self, user_id: uuid.UUID) -> Iterator[dict[str, Any]]:
        """Sonara's own per-recording statistics (computed from the plays), for JSON and CSV exports."""
        rows = list(self.db.scalars(select(UserTrackStatistics).where(UserTrackStatistics.user_id == user_id)
                                    .order_by(UserTrackStatistics.track_id)))  # fmt: skip
        for chunk in _chunks(rows):
            tracks = self.tracks([r.track_id for r in chunk])
            for row in chunk:
                track = tracks.get(row.track_id)
                yield {"title": track.title if track else None,
                       "artists": ", ".join(track.artists) if track else None,
                       "album": track.album if track else None, "isrc": track.isrc if track else None,
                       "musicbrainz_recording_id": track.musicbrainz_recording_id if track else None,
                       "play_count": row.play_count, "complete_count": row.complete_count,
                       "skip_count": row.skip_count, "total_listened_ms": row.total_listened_ms,
                       "last_played_at": row.last_played_at, "kind": "sonara"}  # fmt: skip

    def preferences(self, user_id: uuid.UUID) -> Iterator[PreferencesRecord]:
        row = self.db.get(UserPreferences, user_id)
        if row is None:
            return
        values: dict[str, Any] = {name: getattr(row, name) for name in PREFERENCE_COLUMNS}
        values["preferences"] = scrub(dict(row.preferences or {}))
        if row.theme_id:
            values["theme_id"] = row.theme_id
        yield PreferencesRecord(source_id=qualify(self.instance, user_id), values=values)

    def workflows(self, owner_id: uuid.UUID | None) -> Iterator[WorkflowRecord]:
        """A person's workflows, or (``None``) the system workflows, as portable files (secrets stripped)."""
        from sonara.services.flow import portable

        query = select(FlowWorkflow).order_by(FlowWorkflow.created_at, FlowWorkflow.id)
        query = query.where(FlowWorkflow.scope == "system") if owner_id is None else query.where(
            FlowWorkflow.owner_id == owner_id, FlowWorkflow.scope != "system")  # fmt: skip
        for workflow in self.db.scalars(query):
            document = portable.export(self.db, workflow, dict(workflow.draft or {}))
            yield WorkflowRecord(source_id=qualify(self.instance, workflow.id), name=workflow.name,
                                 scope="system" if workflow.scope == "system" else "personal", portable=document)  # fmt: skip

    def tags(self, created_by: uuid.UUID | None = None) -> Iterator[rec.TagRecord]:
        """Custom tags and the recordings they're on (``created_by``: only the tags a person put on recordings)."""
        query = select(Tag).order_by(Tag.name, Tag.id)
        for tag in self.db.scalars(query).all():
            links = select(TrackTag.track_id).where(TrackTag.tag_id == tag.id)
            if created_by is not None:
                links = links.where(TrackTag.created_by_id == created_by)
            track_ids = list(self.db.scalars(links.order_by(TrackTag.created_at, TrackTag.track_id)))
            if created_by is not None and not track_ids and tag.created_by_id != created_by:
                continue
            if not track_ids:
                yield rec.TagRecord(source_id=qualify(self.instance, tag.id), name=tag.name)
                continue
            for chunk in _chunks(track_ids, TAG_CHUNK):
                tracks = self.tracks(chunk)
                yield rec.TagRecord(source_id=qualify(self.instance, tag.id), name=tag.name,
                                    tracks=[tracks[t] for t in chunk if t in tracks])  # fmt: skip

    def catalog(self) -> Iterator[rec.TrackRecord]:
        """Every recording of the library (identifiers and snapshot; paths only with ``with_paths``)."""
        after: uuid.UUID | None = None
        while True:
            query = select(Track.id).order_by(Track.id).limit(CHUNK)
            if after is not None:
                query = query.where(Track.id > after)
            ids = list(self.db.scalars(query))
            if not ids:
                return
            tracks = self.tracks(ids)
            for track_id in ids:
                if track_id in tracks:
                    yield tracks[track_id]
            after = ids[-1]
            if len(ids) < CHUNK:
                return

    def relationships(self) -> Iterator[RelationshipRecord]:
        rows = list(self.db.scalars(select(RecordingRelationship).where(RecordingRelationship.status == "confirmed")
                                    .order_by(RecordingRelationship.created_at, RecordingRelationship.id)))  # fmt: skip
        for chunk in _chunks(rows):
            tracks = self.tracks(
                [r.track_id for r in chunk] + [r.related_track_id for r in chunk if r.related_track_id]
            )
            works = {c.id: c for c in self.db.scalars(select(Composition).where(in_values(
                Composition.id, [r.composition_id for r in chunk if r.composition_id] or [uuid.uuid4()])))}  # fmt: skip
            for row in chunk:
                track = tracks.get(row.track_id)
                if track is None:
                    continue
                work = works.get(row.composition_id) if row.composition_id else None
                composition = {k: str(v) for k, v in (("title", work.title), ("original_artist", work.original_artist_name),
                                                       ("musicbrainz_work_id", work.musicbrainz_work_id),
                                                       ("iswc", work.iswc)) if v} if work is not None else None  # fmt: skip
                yield RelationshipRecord(source_id=qualify(self.instance, row.id), kind=row.kind, track=track,
                                         related=tracks.get(row.related_track_id) if row.related_track_id else None,
                                         origin=row.origin, composition=composition)  # fmt: skip

    def lyrics(self) -> Iterator[LyricsRecord]:
        """Lyrics people entered or shared through LRCLIB (embedded and sidecar lyrics stay with their files)."""
        rows = list(self.db.scalars(select(TrackLyrics).where(TrackLyrics.status == "found",
                                                              TrackLyrics.source.in_(LYRICS_SOURCES))
                                    .order_by(TrackLyrics.track_id)))  # fmt: skip
        for chunk in _chunks(rows):
            tracks = self.tracks([r.track_id for r in chunk])
            for row in chunk:
                track = tracks.get(row.track_id)
                if track is None or not (row.synced_lrc or row.plain_text):
                    continue
                yield LyricsRecord(source_id=qualify(self.instance, row.track_id), track=track,
                                   source=row.source or "user", synced_lrc=row.synced_lrc, plain_text=row.plain_text,
                                   language=row.language, offset_ms=row.offset_ms)  # fmt: skip

    def music_videos(self) -> Iterator[MusicVideoRecord]:
        """Videos on embedded services and their confirmed links (local and uploaded video files stay)."""
        rows = list(self.db.scalars(select(MusicVideo).where(MusicVideo.source_kind.in_(VIDEO_SERVICES))
                                    .order_by(MusicVideo.created_at, MusicVideo.id)))  # fmt: skip
        for chunk in _chunks(rows):
            links = list(self.db.scalars(select(TrackVideoLink).where(
                in_values(TrackVideoLink.video_id, [v.id for v in chunk]), TrackVideoLink.status == "confirmed")))  # fmt: skip
            tracks = self.tracks([link.track_id for link in links])
            by_video: dict[uuid.UUID, list[VideoLinkRecord]] = {}
            for link in links:
                track = tracks.get(link.track_id)
                if track is not None:
                    by_video.setdefault(link.video_id, []).append(VideoLinkRecord(
                        track=track, status=link.status, same_recording=link.same_recording,
                        sync_offset_ms=link.sync_offset_ms, is_default=link.is_default))  # fmt: skip
            for video in chunk:
                yield MusicVideoRecord(source_id=qualify(self.instance, video.id), title=video.title,
                                       source_kind=video.source_kind, source_ref=video.source_ref,
                                       artist=video.artist, kind=video.kind, channel=video.channel,
                                       channel_id=video.channel_id, official=video.official,
                                       duration_ms=video.duration_ms, links=by_video.get(video.id, []))  # fmt: skip

    def settings(self) -> Iterator[SettingsRecord]:
        """The portable settings groups (:data:`PORTABLE_SETTINGS`), secret-looking fields and paths removed."""
        from sonara.services import settings as settings_service

        for group in PORTABLE_SETTINGS:
            model = settings_service.GROUPS.get(group)
            if model is None:
                continue
            value = settings_service.get_group(self.db, group, model).model_dump(mode="json")
            yield SettingsRecord(source_id=qualify(self.instance, group), group=group, value=scrub(value))

    def users(self, user_ids: Iterable[uuid.UUID], *, emails: bool) -> Iterator[rec.UserRecord]:
        """Accounts as source accounts (never passwords; email only for server bundles an administrator makes)."""
        for chunk in _chunks(list(user_ids)):
            for user in self.db.scalars(
                select(User).where(in_values(User.id, chunk)).order_by(User.username)
            ):
                yield rec.UserRecord(source_user_id=str(user.id), name=user.username, display_name=user.display_name,
                                     email=user.email if emails else None,
                                     is_admin=user.has_permission("migration.manage"), created_at=user.created_at)  # fmt: skip


__all__ = ["BUNDLE_ADAPTER", "LYRICS_SOURCES", "PORTABLE_SETTINGS", "PREFERENCE_COLUMNS", "VIDEO_SERVICES",
           "LyricsRecord", "MusicVideoRecord", "PreferencesRecord", "Reader", "RelationshipRecord", "SettingsRecord",
           "VideoLinkRecord", "WorkflowRecord", "origin_of", "qualify", "scrub", "secretish"]  # fmt: skip
