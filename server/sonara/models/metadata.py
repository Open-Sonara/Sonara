"""Genres, metadata provenance, field locks, change history and catalog aliases (Phase 6)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey


class Genre(UUIDPrimaryKey, Timestamps, Base):
    """A node of the genre taxonomy. System genres come from the seed; others are created by people or
    from genre tags found in files (``auto_created``, flagged for review)."""

    __tablename__ = "genres"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("genres.id", ondelete="RESTRICT"))
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    auto_created: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    description: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_genres_parent_id", "parent_id"),)


class GenreAlias(Base):
    """Maps a normalized genre spelling to a genre. ``genre_id`` NULL means "ignore this tag"."""

    __tablename__ = "genre_aliases"

    alias: Mapped[str] = mapped_column(String(120), primary_key=True)
    genre_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("genres.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_genre_aliases_genre_id", "genre_id"),)


class TrackGenre(Base):
    __tablename__ = "track_genres"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    genre_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("genres.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(24), primary_key=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_track_genres_genre_id", "genre_id"),)


class TrackSource(Base):
    """Metadata one source reported for a track (embedded tags, filename, providers), kept so the
    effective values can be re-resolved when precedence, locks or providers change."""

    __tablename__ = "track_sources"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    values: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    genre_keys: Mapped[list[str]] = mapped_column(
        ARRAY(String(120)), nullable=False, server_default=text("'{}'")
    )
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_track_sources_genre_keys", "genre_keys", postgresql_using="gin"),)


class MetadataLock(Base):
    """A field a person set by hand. Scans and enrichment never overwrite locked fields."""

    __tablename__ = "metadata_locks"

    entity_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    field: Mapped[str] = mapped_column(String(32), primary_key=True)
    locked_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    locked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class MetadataChangeSet(UUIDPrimaryKey, Base):
    """One edit (single, bulk, merge, undo…) grouping the field changes it made."""

    __tablename__ = "metadata_change_sets"

    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(32), nullable=False, server_default="user")
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    summary: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    undoable: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    reverts_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("metadata_change_sets.id", ondelete="SET NULL")
    )
    undone_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Phase 40 (Sonara Vault): the protected operation the edit belonged to (no foreign key: operations are history
    # of their own), and the change set a field-level restore brought back.
    operation_id: Mapped[uuid.UUID | None]
    restored_from_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("metadata_change_sets.id", ondelete="SET NULL")
    )

    __table_args__ = (
        Index("ix_metadata_change_sets_created_at", "created_at"),
        Index(
            "ix_metadata_change_sets_operation",
            "operation_id",
            postgresql_where=text("operation_id IS NOT NULL"),
        ),
        Index(
            "ix_metadata_change_sets_reverts", "reverts_id", postgresql_where=text("reverts_id IS NOT NULL")
        ),
        Index(
            "ix_metadata_change_sets_restored_from",
            "restored_from_id",
            postgresql_where=text("restored_from_id IS NOT NULL"),
        ),
    )


class MetadataHistory(UUIDPrimaryKey, Base):
    __tablename__ = "metadata_history"

    change_set_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("metadata_change_sets.id", ondelete="CASCADE"), nullable=False
    )
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    field: Mapped[str] = mapped_column(String(32), nullable=False)
    old_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    old_locked: Mapped[bool | None]
    new_locked: Mapped[bool | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_metadata_history_change_set_id", "change_set_id"),
        Index("ix_metadata_history_entity", "entity_type", "entity_id", "created_at"),
    )


class ArtistAlias(Base):
    """Another spelling of an artist (an old name after a rename or merge). Scans link it to the artist."""

    __tablename__ = "artist_aliases"

    name_normalized: Mapped[str] = mapped_column(String(500), primary_key=True)
    artist_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_artist_aliases_artist_id", "artist_id"),)


class AlbumAlias(Base):
    """An old (album artist, title) identity of an album after a rename or merge."""

    __tablename__ = "album_aliases"

    album_artist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True
    )
    title_normalized: Mapped[str] = mapped_column(String(500), primary_key=True)
    album_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_album_aliases_album_id", "album_id"),)


class TrackEnrichment(Base):
    """Where a track stands with a metadata provider (MusicBrainz): matched, waiting for review, not found…"""

    __tablename__ = "track_enrichment"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    method: Mapped[str | None] = mapped_column(String(16))
    score: Mapped[int | None] = mapped_column(SmallInteger)
    recording_id: Mapped[uuid.UUID | None]
    release_id: Mapped[uuid.UUID | None]
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    attempted_at: Mapped[datetime | None]
    next_attempt_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_track_enrichment_status", "provider", "status"),
        Index("ix_track_enrichment_next_attempt", "next_attempt_at"),
    )


class Mood(UUIDPrimaryKey, Timestamps, Base):
    """A mood (``kind='mood'``) or listening activity (``kind='activity'``) a track can belong to."""

    __tablename__ = "moods"

    name: Mapped[str] = mapped_column(String(60), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")


class MoodAlias(Base):
    """A tag spelling ("chill", "workout") that means a mood or activity."""

    __tablename__ = "mood_aliases"

    alias: Mapped[str] = mapped_column(String(80), primary_key=True)
    mood_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("moods.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="system")


class TrackMood(Base):
    __tablename__ = "track_moods"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    mood_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("moods.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(24), primary_key=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_track_moods_mood_id", "mood_id"),)


class TrackLanguage(Base):
    """A language sung or spoken on a track (BCP 47; ``zxx`` = instrumental, ``mul`` = mixed)."""

    __tablename__ = "track_languages"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    language: Mapped[str] = mapped_column(String(16), primary_key=True)
    source: Mapped[str] = mapped_column(String(24), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # known | inferred
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_track_languages_language", "language"),)


class AudioFeatures(Base):
    """Results of local audio analysis for one audio file (kept until the file changes)."""

    __tablename__ = "audio_features"

    audio_file_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("audio_files.id", ondelete="CASCADE"), primary_key=True
    )
    analyzer_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # ok | failed
    error: Mapped[str | None] = mapped_column(Text)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    file_mtime: Mapped[datetime] = mapped_column(nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    loudness_lufs: Mapped[float | None] = mapped_column(Float)
    loudness_range_lu: Mapped[float | None] = mapped_column(Float)
    peak_dbfs: Mapped[float | None] = mapped_column(Float)
    bpm: Mapped[float | None] = mapped_column(Float)
    bpm_confidence: Mapped[float | None] = mapped_column(Float)
    musical_key: Mapped[str | None] = mapped_column(String(4))
    mode: Mapped[str | None] = mapped_column(String(8))
    camelot: Mapped[str | None] = mapped_column(String(4))
    key_confidence: Mapped[float | None] = mapped_column(Float)
    energy: Mapped[float | None] = mapped_column(Float)
    danceability: Mapped[float | None] = mapped_column(Float)
    onset_rate: Mapped[float | None] = mapped_column(Float)
    brightness_hz: Mapped[float | None] = mapped_column(Float)
    waveform: Mapped[bytes | None] = mapped_column(LargeBinary)  # loudness bars 0-255 (analyzer version 2)
    leading_silence_ms: Mapped[int | None] = mapped_column(Integer)
    trailing_silence_ms: Mapped[int | None] = mapped_column(Integer)
    # Need optional machine-learning models that this build does not include; always empty for now.
    instrumentalness: Mapped[float | None] = mapped_column(Float)
    vocal_presence: Mapped[float | None] = mapped_column(Float)
    acousticness: Mapped[float | None] = mapped_column(Float)
    analyzed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class AudioFingerprint(Base):
    """Chromaprint fingerprint of an audio file (raw 32-bit values, first two minutes)."""

    __tablename__ = "audio_fingerprints"

    audio_file_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("audio_files.id", ondelete="CASCADE"), primary_key=True
    )
    algorithm: Mapped[str] = mapped_column(String(16), nullable=False, server_default="chromaprint")
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # ok | failed
    error: Mapped[str | None] = mapped_column(Text)
    duration_s: Mapped[float | None] = mapped_column(Float)
    fingerprint: Mapped[bytes | None] = mapped_column(LargeBinary)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    file_mtime: Mapped[datetime] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class RecordingFingerprint(UUIDPrimaryKey, Timestamps, Base):
    """The permanent local fingerprint database: one row per distinct audio file content (by checksum).

    Rows outlive the files they came from (unless an administrator deletes them), so a recording that comes back
    under another name or format is recognized locally. Only fingerprints Sonara generated itself are stored,
    never third-party recognition signatures.
    """

    __tablename__ = "recording_fingerprints"

    algorithm: Mapped[str] = mapped_column(String(16), nullable=False, server_default="chromaprint")
    algorithm_version: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    fingerprint: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    duration_s: Mapped[float | None] = mapped_column(Float)
    sample_rate_hz: Mapped[int | None] = mapped_column(Integer)
    channels: Mapped[int | None] = mapped_column(SmallInteger)
    codec: Mapped[str | None] = mapped_column(String(24))
    file_sha256: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    musicbrainz_recording_id: Mapped[uuid.UUID | None]
    isrc: Mapped[str | None] = mapped_column(String(15))
    # How sure the link to a recording is: 1.0 for tagged or verified files, lower for recognized ones.
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("1"))
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="local")

    __table_args__ = (
        Index("uq_recording_fingerprints_file", "file_sha256", "algorithm", "algorithm_version", unique=True),
        Index("ix_recording_fingerprints_duration", "duration_s"),
        Index("ix_recording_fingerprints_track", "track_id"),
    )


class TrackRecognition(UUIDPrimaryKey, Timestamps, Base):
    """A recognition job for a track whose identity is unknown or doubtful, and its result."""

    __tablename__ = "track_recognitions"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    # queued | matched | review | no_match | failed | applied | rejected
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    reason: Mapped[str] = mapped_column(String(32), nullable=False)  # why the track counts as unidentified
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    best_score: Mapped[float | None] = mapped_column(Float)
    applied_recording_id: Mapped[uuid.UUID | None]
    providers: Mapped[list[str]] = mapped_column(
        ARRAY(String(24)), nullable=False, server_default=text("'{}'")
    )
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None]
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_track_recognitions_track", "track_id", unique=True),
        Index("ix_track_recognitions_status", "status", "next_attempt_at"),
        CheckConstraint(
            "status IN ('queued', 'matched', 'review', 'no_match', 'failed', 'applied', 'rejected')",
            name="status",
        ),
    )


class DuplicateGroup(UUIDPrimaryKey, Timestamps, Base):
    """Tracks that are the same recording (or identical files), found by identifiers or fingerprints."""

    __tablename__ = "duplicate_groups"

    # Tier 1 exact (same file contents), 2 identical (same recording by fingerprint), 3 probable
    # (same_recording by fingerprint or identifiers, possible by metadata only), 4 related (other versions).
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # exact | identical | same_recording | possible | related
    tier: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="3")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="open")  # open | resolved
    resolution: Mapped[str | None] = mapped_column(String(16))  # merged | kept_both
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    signature: Mapped[str] = mapped_column(String(64), nullable=False)  # stable hash of the member set
    resolved_at: Mapped[datetime | None]
    resolved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Phase 33 (§48.8): which kind of duplicate or related recording this is; see ``DUPLICATE_CLASSES``.
    duplicate_class: Mapped[str | None] = mapped_column(String(24))

    __table_args__ = (
        Index("ix_duplicate_groups_status", "status"),
        Index("ix_duplicate_groups_signature", "signature"),
        CheckConstraint(
            "duplicate_class IS NULL OR duplicate_class IN ('identical_files', 're_encode', 'quality_variant', "
            "'mastering', 'modified_performance', 'independent_performance', 'other_version', "
            "'different_recording', 'similar_metadata')",
            name="duplicate_class",
        ),
    )


class DuplicateMember(Base):
    __tablename__ = "duplicate_members"

    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("duplicate_groups.id", ondelete="CASCADE"), primary_key=True
    )
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    reasons: Mapped[list[str]] = mapped_column(ARRAY(String(32)), nullable=False, server_default=text("'{}'"))
    similarity: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (Index("ix_duplicate_members_track_id", "track_id"),)


class DuplicateBackup(UUIDPrimaryKey, Base):
    """A duplicate's file moved out of its library by a merge that kept another copy, so it can be put back.

    It sits in the duplicates backup folder, which no library or inbox folder scans."""

    __tablename__ = "duplicate_backups"

    group_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("duplicate_groups.id", ondelete="SET NULL"))
    track_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tracks.id", ondelete="SET NULL")
    )  # the track kept by the merge
    library_root_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("library_roots.id", ondelete="SET NULL")
    )
    root_name: Mapped[str] = mapped_column(String(200), nullable=False)
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)  # where it was, inside its library
    backup_path: Mapped[str] = mapped_column(Text, nullable=False)  # where it is now
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artist: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="backed_up"
    )  # backed_up | restored
    moved_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )  # None: an automatic decision
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    restored_at: Mapped[datetime | None]
    restored_path: Mapped[str | None] = mapped_column(Text)
    # Phase 31: set when the backed-up file is on a storage location (backup_path then names the object).
    storage_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="RESTRICT")
    )
    object_key: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_duplicate_backups_status", "status", "created_at"),)


class DuplicateIgnore(Base):
    """A pair of tracks a person said are not duplicates (or should both be kept). ``track_a < track_b``."""

    __tablename__ = "duplicate_ignores"

    track_a: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    track_b: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
