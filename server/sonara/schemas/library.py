from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from pydantic import Field

from sonara.models import Album, Artist, Artwork, LibraryScan, Track
from sonara.schemas.common import Schema, UTCDateTime
from sonara.services.library.browse import AlbumSummary, ArtistSummary, LibraryStats
from sonara.services.library.media_key import media_key
from sonara.services.library.streaming import playability

API = "/api/v1"


def artwork_url(artwork_id: uuid.UUID | None) -> str | None:
    return f"{API}/artwork/{artwork_id}" if artwork_id else None


class ArtistRef(Schema):
    id: uuid.UUID
    name: str


class AlbumRef(Schema):
    id: uuid.UUID
    title: str


class GenreRef(Schema):
    id: uuid.UUID
    name: str
    slug: str


class AudioFormat(Schema):
    codec: str
    container: str
    bitrate_kbps: int | None
    sample_rate_hz: int | None
    bit_depth: int | None
    channels: int | None
    lossless: bool
    size_bytes: int
    playability: Literal["native", "some_browsers", "requires_transcoding"]


class Loudness(Schema):
    """Gain the player applies for loudness normalization (ReplayGain 2.0 reference: -18 LUFS)."""

    track_gain_db: float | None
    album_gain_db: float | None
    peak: float | None
    lufs: float | None
    source: Literal["replaygain", "analysis"] | None


def loudness_for(audio: Any, lufs: float | None) -> Loudness | None:
    if audio is None:
        return None
    if audio.replaygain_track_db is not None:
        return Loudness(track_gain_db=audio.replaygain_track_db, album_gain_db=audio.replaygain_album_db,
                        peak=audio.replaygain_track_peak, lufs=lufs, source="replaygain")  # fmt: skip
    if lufs is not None:
        return Loudness(track_gain_db=round(-18.0 - lufs, 2), album_gain_db=None, peak=None, lufs=lufs,
                        source="analysis")  # fmt: skip
    return None


class Segment(Schema):
    source_track_id: uuid.UUID
    source_title: str | None = None
    start_ms: int
    end_ms: int
    source_stream_url: str


class TrackOut(Schema):
    id: uuid.UUID
    title: str
    artists: list[ArtistRef]
    album: AlbumRef | None
    album_artist: ArtistRef | None
    duration_ms: int | None
    track_number: int | None
    disc_number: int | None
    year: int | None
    explicit: bool | None
    version_tags: list[str]
    artwork_url: str | None
    stream_url: str
    added_at: UTCDateTime
    format: AudioFormat | None
    liked: bool | None = None
    rating: int | None = None
    genres: list[GenreRef] = Field(default_factory=list)
    loudness: Loudness | None = None
    lyrics: str = "unknown"  # unknown | available | synced | none
    has_video: bool = False  # a confirmed music video is linked
    version_types: list[str] = Field(default_factory=list)  # cover, nightcore, live… (not rejected)
    composition_id: uuid.UUID | None = None  # the composition it performs, when known
    segment: Segment | None = None  # a part of a compilation: plays this span of another track's file
    # Phase 31: where the file can be read from (available | cached | unavailable | archived | missing). Left out on
    # servers without remote storage, so clients there behave exactly as before.
    availability: str | None = Field(default=None, exclude_if=lambda v: v is None)
    # Phase 33: the title where the file came from (a video title, say), when it differs from the title; left out
    # otherwise.
    source_title: str | None = Field(default=None, exclude_if=lambda v: v is None)
    # Phase 34: the original file's stable media key (file id, content version, "orig"); left out without a file.
    media_key: str | None = Field(default=None, exclude_if=lambda v: v is None)

    @classmethod
    def from_track(
        cls,
        track: Track,
        liked: bool | None = None,
        genres: list[GenreRef] | None = None,
        rating: int | None = None,
        lufs: float | None = None,
    ) -> TrackOut:
        audio = track.primary_audio_file
        album = track.album
        art = (audio.artwork_id if audio else None) or (album.artwork_id if album else None)
        return cls(
            id=track.id,
            title=track.title,
            artists=[ArtistRef(id=a.id, name=a.name) for a in track.display_artists],
            album=AlbumRef(id=album.id, title=album.title) if album else None,
            album_artist=ArtistRef(id=album.album_artist.id, name=album.album_artist.name) if album else None,
            duration_ms=track.duration_ms,
            track_number=track.track_number,
            disc_number=track.disc_number,
            year=track.release_year or (album.release_year if album else None),
            explicit=track.explicit,
            version_tags=list(track.version_tags or []),
            artwork_url=artwork_url(art),
            stream_url=f"{API}/tracks/{track.id}/stream",
            added_at=track.added_at,
            format=AudioFormat(
                codec=audio.codec,
                container=audio.container,
                bitrate_kbps=audio.bitrate_kbps,
                sample_rate_hz=audio.sample_rate_hz,
                bit_depth=audio.bit_depth,
                channels=audio.channels,
                lossless=audio.lossless,
                size_bytes=audio.size_bytes,
                playability=playability(audio.codec),
            )
            if audio
            else None,
            liked=liked,
            rating=rating,
            genres=genres or [],
            loudness=loudness_for(audio, lufs),
            lyrics=track.lyrics_status,
            source_title=track.source_title
            if track.source_title and track.source_title != track.title
            else None,
            media_key=media_key(audio) if audio else None,
        )


class ArtworkColors(Schema):
    primary: str | None = None
    vivid: str | None = None
    palette: list[str] = Field(default_factory=list)

    @classmethod
    def from_artwork(cls, artwork: Artwork | None) -> ArtworkColors | None:
        if artwork is None or not artwork.dominant_colors:
            return None
        data: dict[str, Any] = artwork.dominant_colors
        return cls(
            primary=data.get("primary"), vivid=data.get("vivid"), palette=list(data.get("palette") or [])
        )


class AlbumOut(Schema):
    id: uuid.UUID
    title: str
    artist: ArtistRef
    year: int | None
    album_type: str
    compilation: bool
    track_count: int
    duration_ms: int
    artwork_url: str | None
    added_at: UTCDateTime

    @classmethod
    def from_summary(cls, s: AlbumSummary) -> AlbumOut:
        album: Album = s.album
        return cls(
            id=album.id,
            title=album.title,
            artist=ArtistRef(id=album.album_artist.id, name=album.album_artist.name),
            year=album.release_year,
            album_type=album.album_type,
            compilation=album.compilation,
            track_count=s.track_count,
            duration_ms=s.duration_ms,
            artwork_url=artwork_url(album.artwork_id),
            added_at=s.added_at,
        )


class AlbumAppearanceOut(Schema):
    """A recording on this album that is another album's track (Phase 33: a duplicate merge kept it here)."""

    track: TrackOut
    disc_number: int | None
    track_number: int | None
    source: str = Field(description="merge: a duplicate merge folded this album's copy into the track.")


class AlbumDetail(AlbumOut):
    release_date: date | None
    label: str | None
    total_discs: int | None
    artwork_colors: ArtworkColors | None
    tracks: list[TrackOut]
    appearances: list[AlbumAppearanceOut] = Field(
        default_factory=list,
        description="Recordings that appear on this album as other albums' tracks, in disc and track order.",
    )


class ArtistOut(Schema):
    id: uuid.UUID
    name: str
    album_count: int
    track_count: int
    artwork_url: str | None

    @classmethod
    def from_summary(cls, s: ArtistSummary) -> ArtistOut:
        artist: Artist = s.artist
        return cls(
            id=artist.id,
            name=artist.name,
            album_count=s.album_count,
            track_count=s.track_count,
            artwork_url=artwork_url(s.artwork_id),
        )


class ArtistDetail(ArtistOut):
    biography: str | None
    albums: list[AlbumOut]
    appears_on: list[AlbumOut]
    tracks: list[TrackOut]


class SearchTopOut(Schema):
    """The best result of any kind: its kind and id (it is also in its own list)."""

    kind: Literal["track", "album", "artist"]
    id: uuid.UUID


class SearchOut(Schema):
    query: str
    tracks: list[TrackOut]
    albums: list[AlbumOut]
    artists: list[ArtistOut]
    top: SearchTopOut | None = None


class LibraryStatsOut(Schema):
    tracks: int
    albums: int
    artists: int
    duration_ms: int
    size_bytes: int
    missing_files: int
    unreadable_files: int

    @classmethod
    def from_stats(cls, s: LibraryStats) -> LibraryStatsOut:
        return cls(
            tracks=s.tracks,
            albums=s.albums,
            artists=s.artists,
            duration_ms=s.duration_ms,
            size_bytes=s.size_bytes,
            missing_files=s.missing_files,
            unreadable_files=s.unreadable_files,
        )


class RootRef(Schema):
    id: uuid.UUID
    name: str


class ScanOut(Schema):
    id: uuid.UUID
    root: RootRef | None
    kind: Literal["full", "incremental"]
    state: Literal["queued", "running", "completed", "failed", "cancelled"]
    trigger: str
    sub_path: str | None = None
    files_seen: int
    files_added: int
    files_updated: int
    files_unchanged: int
    files_missing: int
    files_moved: int = 0  # Phase 38: found at a new path and kept (move and rename detection)
    errors: int
    error_samples: list[dict[str, str]]
    message: str | None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None

    @classmethod
    def from_scan(cls, scan: LibraryScan) -> ScanOut:
        return cls(
            id=scan.id,
            root=RootRef(id=scan.library_root.id, name=scan.library_root.name) if scan.library_root else None,
            kind=scan.kind,
            state=scan.state,
            trigger=scan.trigger,
            sub_path=scan.sub_path,
            files_seen=scan.files_seen,
            files_added=scan.files_added,
            files_updated=scan.files_updated,
            files_unchanged=scan.files_unchanged,
            files_missing=scan.files_missing,
            files_moved=scan.files_moved,
            errors=scan.errors,
            error_samples=list(scan.error_samples or []),
            message=scan.message,
            created_at=scan.created_at,
            started_at=scan.started_at,
            finished_at=scan.finished_at,
        )


class ScanRequest(Schema):
    root_id: uuid.UUID | None = None
    kind: Literal["incremental", "full"] = "incremental"
