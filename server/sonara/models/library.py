from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

if TYPE_CHECKING:
    from sonara.models.storage import StorageLocation

# audio_files.status. "retired" (Phase 36): an asset Sonara Quality replaced. Never primary, never scanned as
# present, never streamed; its bytes live in a backup copy (audio_backups).
AUDIO_FILE_STATUSES = ("present", "missing", "unreadable", "retired")
# Phase 36 vocabularies of audio_files (frozen copies in migration 0067; sonara.models.quality re-exports them)
LOSSLESS_BASES = ("codec", "header", "decoded")
INTEGRITY_STATUSES = ("unknown", "ok", "warnings", "failed", "unavailable")
INTEGRITY_LEVELS = ("metadata", "container", "partial_decode", "full_decode", "checksum", "comprehensive")
BITRATE_MODES = ("cbr", "vbr", "abr", "unknown")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class LibraryRoot(UUIDPrimaryKey, Timestamps, Base):
    """A directory tree Sonara indexes. Read-only roots are never written to."""

    __tablename__ = "library_roots"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    read_only: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    managed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    excluded_patterns: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    organization_template: Mapped[str | None] = mapped_column(Text)
    last_scan_started_at: Mapped[datetime | None]
    last_scan_completed_at: Mapped[datetime | None]
    # Phase 31: where the root's files are (a local location for a folder, or a remote one: path is then
    # "storage://<location id>"). One location backs at most one root.
    storage_location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="RESTRICT"), unique=True, nullable=False
    )

    # Loaded on access (not joined): audio files join their root on every load, and most code never needs this.
    storage_location: Mapped[StorageLocation] = relationship(lazy="select")

    __table_args__ = (CheckConstraint("NOT (read_only AND managed)", name="managed_requires_writable"),)


class Artwork(UUIDPrimaryKey, CreatedAt, Base):
    """Content-addressed image stored under the artwork directory, with pre-rendered thumbnails."""

    __tablename__ = "artwork"

    sha256: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(32), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    # Phase 31: NULL means the artwork folder; otherwise the storage location holding it (read through the cache).
    storage_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="RESTRICT")
    )
    thumbnail_sizes: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, server_default=text("'{}'::integer[]")
    )
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    dominant_colors: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    __table_args__ = (
        CheckConstraint(
            "source IN ('embedded', 'folder', 'cover_art_archive', 'user', 'generated', 'video', 'theme', 'migration')",
            name="source",
        ),
    )


class Artist(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "artists"

    name: Mapped[str] = mapped_column(String(500), nullable=False)
    sort_name: Mapped[str] = mapped_column(String(500), nullable=False)
    name_normalized: Mapped[str] = mapped_column(String(500), nullable=False)
    musicbrainz_id: Mapped[uuid.UUID | None] = mapped_column(unique=True)
    biography: Mapped[str | None] = mapped_column(Text)
    biography_source: Mapped[str | None] = mapped_column(String(64))
    artwork_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artwork.id", ondelete="SET NULL"))

    __table_args__ = (
        Index(
            "uq_artists_name_without_mbid",
            "name_normalized",
            unique=True,
            postgresql_where=text("musicbrainz_id IS NULL"),
        ),
        Index("ix_artists_sort_name", "sort_name", "id"),
        Index(
            "ix_artists_name_trgm",
            "name_normalized",
            postgresql_using="gin",
            postgresql_ops={"name_normalized": "gin_trgm_ops"},
        ),
    )


class Album(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "albums"

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    title_normalized: Mapped[str] = mapped_column(String(500), nullable=False)
    album_artist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artists.id", ondelete="RESTRICT"), nullable=False
    )
    release_date: Mapped[date | None] = mapped_column(Date)
    release_year: Mapped[int | None] = mapped_column(SmallInteger)
    original_year: Mapped[int | None] = mapped_column(SmallInteger)
    album_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default="album")
    total_discs: Mapped[int | None] = mapped_column(SmallInteger)
    total_tracks: Mapped[int | None] = mapped_column(SmallInteger)
    label: Mapped[str | None] = mapped_column(String(300))
    compilation: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    musicbrainz_release_id: Mapped[uuid.UUID | None]
    musicbrainz_release_group_id: Mapped[uuid.UUID | None]
    artwork_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artwork.id", ondelete="SET NULL"))
    # Phase 35 (Sonara Collections, migration 0060): the catalog release group this album is an edition of, and what
    # the catalog says about the edition (label such as "Deluxe Edition", MusicBrainz status, country, barcode).
    release_group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("release_groups.id", ondelete="SET NULL")
    )
    edition_label: Mapped[str | None] = mapped_column(String(200))
    release_status: Mapped[str | None] = mapped_column(String(16))
    release_country: Mapped[str | None] = mapped_column(String(8))
    barcode: Mapped[str | None] = mapped_column(String(32))

    album_artist: Mapped[Artist] = relationship(lazy="joined")

    __table_args__ = (
        Index(
            "uq_albums_artist_title_without_mbid",
            "album_artist_id",
            "title_normalized",
            unique=True,
            postgresql_where=text("musicbrainz_release_id IS NULL"),
        ),
        Index("uq_albums_mb_release", "musicbrainz_release_id", unique=True),
        Index("ix_albums_title", "title_normalized", "id"),
        Index("ix_albums_artist", "album_artist_id"),
        Index("ix_albums_mb_release_group", "musicbrainz_release_group_id"),
        Index("ix_albums_release_group", "release_group_id"),
        Index(
            "ix_albums_title_trgm",
            "title_normalized",
            postgresql_using="gin",
            postgresql_ops={"title_normalized": "gin_trgm_ops"},
        ),
        CheckConstraint(
            "album_type IN ('album', 'single', 'ep', 'compilation', 'live', 'soundtrack', 'remix', 'other')",
            name="album_type",
        ),
    )


class Track(UUIDPrimaryKey, Timestamps, Base):
    """A recording as it appears in the library. One track may have several audio files."""

    __tablename__ = "tracks"

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    title_normalized: Mapped[str] = mapped_column(String(500), nullable=False)
    version_tags: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    album_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("albums.id", ondelete="SET NULL"))
    disc_number: Mapped[int | None] = mapped_column(SmallInteger)
    track_number: Mapped[int | None] = mapped_column(SmallInteger)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    release_year: Mapped[int | None] = mapped_column(SmallInteger)
    explicit: Mapped[bool | None]
    isrc: Mapped[str | None] = mapped_column(String(15))
    musicbrainz_recording_id: Mapped[uuid.UUID | None]
    composer: Mapped[str | None] = mapped_column(String(500))
    # Where each effective value came from (field -> "user" | "embedded" | "musicbrainz" | "filename" …).
    field_sources: Mapped[dict[str, str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    primary_audio_file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("audio_files.id", ondelete="SET NULL", use_alter=True)
    )
    # Phase 36: the asset someone chose (or Sonara Quality promoted). refresh_availability keeps it primary while it
    # is present, before any automatic ranking.
    preferred_audio_file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("audio_files.id", ondelete="SET NULL", use_alter=True)
    )
    available: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    lyrics_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unknown")
    search_text: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple'::regconfig, search_text)", persisted=True)
    )
    added_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Phase 18: the title where the file came from (a video title, say), kept apart from the display title, the
    # folded title without version decorations (to find other versions) and when versions were last detected.
    source_title: Mapped[str | None] = mapped_column(String(500))
    # Phase 33: the start of the source's description (a video description, at most 2000 characters), read again
    # by version detection for the credits an uploader wrote ("Original: Artist - Song").
    source_description: Mapped[str | None] = mapped_column(Text)
    title_key: Mapped[str | None] = mapped_column(String(500))
    versions_checked_at: Mapped[datetime | None]
    # Phase 35: null means Sonara Collections hasn't checked this track against expected recordings since it arrived
    # or its identity changed (the batched collections.reconcile pass picks these up).
    collections_checked_at: Mapped[datetime | None]

    album: Mapped[Album | None] = relationship(lazy="joined")
    artist_links: Mapped[list[TrackArtist]] = relationship(
        lazy="selectin",
        order_by="(TrackArtist.role, TrackArtist.position)",
        cascade="all, delete-orphan",
        back_populates="track",
    )
    primary_audio_file: Mapped[AudioFile | None] = relationship(
        foreign_keys=[primary_audio_file_id], lazy="joined", post_update=True
    )

    __table_args__ = (
        Index("ix_tracks_album", "album_id", "disc_number", "track_number"),
        Index("ix_tracks_added_at", "added_at"),
        Index("ix_tracks_title", "title_normalized"),
        Index("ix_tracks_isrc", "isrc"),
        Index("ix_tracks_mb_recording", "musicbrainz_recording_id"),
        Index("ix_tracks_title_key", "title_key"),
        Index("ix_tracks_versions_unchecked", "id", postgresql_where=text("versions_checked_at IS NULL")),
        Index(
            "ix_tracks_preferred_audio_file",
            "preferred_audio_file_id",
            postgresql_where=text("preferred_audio_file_id IS NOT NULL"),
        ),
        Index(
            "ix_tracks_collections_unchecked", "id", postgresql_where=text("collections_checked_at IS NULL")
        ),
        Index("ix_tracks_search_vector", "search_vector", postgresql_using="gin"),
        Index(
            "ix_tracks_search_trgm",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "gin_trgm_ops"},
        ),
        CheckConstraint("lyrics_status IN ('unknown', 'available', 'synced', 'none')", name="lyrics_status"),
    )

    def _artists_with_role(self, role: str) -> list[Artist]:
        links = sorted(
            (link for link in self.artist_links if link.role == role), key=lambda link: link.position
        )
        return [link.artist for link in links]

    @property
    def primary_artists(self) -> list[Artist]:
        return self._artists_with_role("primary")

    @property
    def display_artists(self) -> list[Artist]:
        """Primary artists in tag order, then featured artists."""
        return self._artists_with_role("primary") + self._artists_with_role("featured")


class TrackRelease(Base):
    """Phase 33 (§48.2): another release a recording appears on. A ``tracks`` row has one album (``album_id``); when a
    duplicate merge folds the copy from another album into it, that album keeps the recording as an appearance
    (``source`` ``merge``) instead of losing it. Albums list their appearances, marked as such."""

    __tablename__ = "track_releases"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    album_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), primary_key=True)
    disc_number: Mapped[int | None] = mapped_column(SmallInteger)
    track_number: Mapped[int | None] = mapped_column(SmallInteger)
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="merge")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_track_releases_album", "album_id", "disc_number", "track_number"),
        CheckConstraint("source IN ('merge')", name="source"),
    )


class TrackArtist(Base):
    __tablename__ = "track_artists"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    artist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artists.id", ondelete="RESTRICT"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(16), primary_key=True)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")

    track: Mapped[Track] = relationship(back_populates="artist_links")
    artist: Mapped[Artist] = relationship(lazy="joined")

    __table_args__ = (
        Index("ix_track_artists_artist", "artist_id", "role"),
        CheckConstraint("role IN ('primary', 'featured', 'remixer', 'composer', 'producer')", name="role"),
    )


class AudioFile(UUIDPrimaryKey, Base):
    __tablename__ = "audio_files"

    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    library_root_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("library_roots.id", ondelete="RESTRICT"), nullable=False
    )
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mtime: Mapped[datetime] = mapped_column(nullable=False)
    content_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    # Phase 31, remote roots: the object's ETag and version (opaque; an ETag is never a checksum). For remote files
    # mtime holds the object's LastModified.
    object_etag: Mapped[str | None] = mapped_column(String(200))
    object_version: Mapped[str | None] = mapped_column(String(200))
    codec: Mapped[str] = mapped_column(String(24), nullable=False)
    container: Mapped[str] = mapped_column(String(24), nullable=False)
    bitrate_kbps: Mapped[int | None] = mapped_column(Integer)
    sample_rate_hz: Mapped[int | None] = mapped_column(Integer)
    bit_depth: Mapped[int | None] = mapped_column(SmallInteger)
    channels: Mapped[int | None] = mapped_column(SmallInteger)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    lossless: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    replaygain_track_db: Mapped[float | None] = mapped_column(Float)
    replaygain_album_db: Mapped[float | None] = mapped_column(Float)
    replaygain_track_peak: Mapped[float | None] = mapped_column(Float)
    has_embedded_lyrics: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="present")
    status_detail: Mapped[str | None] = mapped_column(Text)
    missing_since: Mapped[datetime | None]
    artwork_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artwork.id", ondelete="SET NULL"))
    tags_raw: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    acquired_at: Mapped[datetime | None]
    # Provider identity of acquired files ("youtube:video:<id>"): prevents acquiring the same item twice.
    source_key: Mapped[str | None] = mapped_column(String(200))
    scanned_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # --- Phase 36, Sonara Quality -------------------------------------------------------------------------------
    # A retired asset (status "retired") was replaced by this one; its bytes live in a backup copy.
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("audio_files.id", ondelete="SET NULL")
    )
    # technical extras from the probe (null: not known yet): "lc", "he_aac", "he_aac_v2" …; cbr/vbr/abr/unknown;
    # the encoder string; the channel layout ("stereo", "5.1" …)
    codec_profile: Mapped[str | None] = mapped_column(String(32))
    bitrate_mode: Mapped[str | None] = mapped_column(String(8))
    encoder: Mapped[str | None] = mapped_column(String(100))
    channel_layout: Mapped[str | None] = mapped_column(String(32))
    # what ``lossless`` rests on: the codec name (scanner), the file's header (probe) or a decode (analysis)
    lossless_basis: Mapped[str | None] = mapped_column(String(16))
    # the latest content integrity verification (audio_integrity_checks holds every one)
    integrity_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unknown")
    integrity_level: Mapped[str | None] = mapped_column(String(16))
    integrity_checked_at: Mapped[datetime | None]
    # false for files Sonara Quality promoted: their tags never re-identify the track (apply_metadata)
    metadata_authority: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # the content version in media keys, frozen: set on insert and when the file's bytes change (size, mtime, ETag),
    # never by a later checksum (services/library/media_key.py)
    media_version: Mapped[str | None] = mapped_column(String(16))

    library_root: Mapped[LibraryRoot] = relationship(lazy="joined")

    __table_args__ = (
        Index("uq_audio_files_root_path", "library_root_id", "relative_path", unique=True),
        Index("ix_audio_files_track", "track_id"),
        Index("ix_audio_files_content_hash", "content_hash"),
        Index("ix_audio_files_source_key", "source_key", postgresql_where=text("source_key IS NOT NULL")),
        Index("ix_audio_files_superseded_by", "superseded_by_id", postgresql_where=text("superseded_by_id IS NOT NULL")),
        Index("ix_audio_files_integrity", "integrity_status", postgresql_where=text("integrity_status <> 'unknown'")),
        CheckConstraint(_in("status", AUDIO_FILE_STATUSES), name="status"),
        CheckConstraint(f"lossless_basis IS NULL OR {_in('lossless_basis', LOSSLESS_BASES)}", name="lossless_basis"),
        CheckConstraint(_in("integrity_status", INTEGRITY_STATUSES), name="integrity_status"),
        CheckConstraint(f"integrity_level IS NULL OR {_in('integrity_level', INTEGRITY_LEVELS)}",
                        name="integrity_level"),
        CheckConstraint(f"bitrate_mode IS NULL OR {_in('bitrate_mode', BITRATE_MODES)}", name="bitrate_mode"),
    )  # fmt: skip


@event.listens_for(AudioFile, "before_insert")
def _freeze_media_version(mapper: Any, connection: Any, target: AudioFile) -> None:
    """Every new audio file gets its frozen media key content version (Phase 36, QM13)."""
    del mapper, connection
    if target.media_version is None and target.size_bytes is not None and target.mtime is not None:
        from sonara.services.library.media_key import computed_version

        target.media_version = computed_version(target)


class LibraryScan(UUIDPrimaryKey, Base):
    """A durable scan job. The worker claims it; the scheduler requeues it if the worker dies."""

    __tablename__ = "library_scans"

    library_root_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("library_roots.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Phase 38 (migration 0077): the migration job this scan adopts media for (trigger 'migration'). The scanner reads
    # it to skip on-import replication and variants, defer duplicate detection and send one migration notification.
    migration_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("migration_jobs.id", ondelete="SET NULL")
    )
    # only this folder of the root (relative, "/"-separated); files elsewhere in the root are left alone
    sub_path: Mapped[str | None] = mapped_column(Text)
    files_seen: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    files_added: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    files_updated: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    files_unchanged: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    files_missing: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Phase 38 (migration 0078): files found at a new path and paired with the row of the file that disappeared
    # (move and rename detection), so their tracks kept favorites, history and playlists
    files_moved: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    errors: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_samples: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # Phase 36: audio files in formats Sonara doesn't catalogue, per library and extension ({root id: {ext: count}};
    # whole-library scans only), reported by Sonara Quality's Audio Health
    skipped_formats: Mapped[dict[str, dict[str, int]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    message: Mapped[str | None] = mapped_column(Text)
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    library_root: Mapped[LibraryRoot | None] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint("kind IN ('full', 'incremental')", name="kind"),
        CheckConstraint("state IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name="state"),
        CheckConstraint(
            "trigger IN ('manual', 'scheduled', 'setup', 'root_added', 'watch', 'automation', 'migration')",
            name="trigger",
        ),
        # At most one active scan per root (NULL root = all roots).
        Index(
            "uq_library_scans_active",
            text("coalesce(library_root_id, '00000000-0000-0000-0000-000000000000'::uuid)"),
            unique=True,
            postgresql_where=text("state IN ('queued', 'running')"),
        ),
        Index("ix_library_scans_created", "created_at"),
    )


class TrackExternalId(Base):
    """One recording's identifier at a music service (a Spotify track, a Deezer track, a YouTube video…).

    All of them point at the same local track, so a recording found on several services stays one track.
    """

    __tablename__ = "track_external_ids"

    provider: Mapped[str] = mapped_column(String(24), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    url: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(
        String(24), nullable=False
    )  # import | url_import | acquisition | manual
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_track_external_ids_track", "track_id"),)
