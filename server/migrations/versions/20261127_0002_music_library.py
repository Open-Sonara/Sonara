"""music library

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-27 18:30:42.399043+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # pg_trgm is a trusted extension (PostgreSQL 13+): the database owner may create it.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_table(
        "artwork",
        sa.Column("sha256", sa.LargeBinary(length=32), nullable=False),
        sa.Column("mime_type", sa.String(length=32), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("storage_path", sa.Text(), nullable=False),
        sa.Column(
            "thumbnail_sizes",
            postgresql.ARRAY(sa.Integer()),
            server_default=sa.text("'{}'::integer[]"),
            nullable=False,
        ),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column(
            "dominant_colors",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "source IN ('embedded', 'folder', 'cover_art_archive', 'user', 'generated')",
            name=op.f("ck_artwork_source"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_artwork")),
        sa.UniqueConstraint("sha256", name=op.f("uq_artwork_sha256")),
    )
    op.create_table(
        "artists",
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("sort_name", sa.String(length=500), nullable=False),
        sa.Column("name_normalized", sa.String(length=500), nullable=False),
        sa.Column("musicbrainz_id", sa.UUID(), nullable=True),
        sa.Column("biography", sa.Text(), nullable=True),
        sa.Column("biography_source", sa.String(length=64), nullable=True),
        sa.Column("artwork_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["artwork_id"], ["artwork.id"], name=op.f("fk_artists_artwork_id_artwork"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_artists")),
        sa.UniqueConstraint("musicbrainz_id", name=op.f("uq_artists_musicbrainz_id")),
    )
    op.create_index(
        "ix_artists_name_trgm",
        "artists",
        ["name_normalized"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"name_normalized": "gin_trgm_ops"},
    )
    op.create_index("ix_artists_sort_name", "artists", ["sort_name"], unique=False)
    op.create_index(
        "uq_artists_name_without_mbid",
        "artists",
        ["name_normalized"],
        unique=True,
        postgresql_where=sa.text("musicbrainz_id IS NULL"),
    )
    op.create_table(
        "library_scans",
        sa.Column("library_root_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("trigger", sa.String(length=16), server_default="manual", nullable=False),
        sa.Column("requested_by_id", sa.UUID(), nullable=True),
        sa.Column("files_seen", sa.Integer(), server_default="0", nullable=False),
        sa.Column("files_added", sa.Integer(), server_default="0", nullable=False),
        sa.Column("files_updated", sa.Integer(), server_default="0", nullable=False),
        sa.Column("files_unchanged", sa.Integer(), server_default="0", nullable=False),
        sa.Column("files_missing", sa.Integer(), server_default="0", nullable=False),
        sa.Column("errors", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "error_samples",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint("kind IN ('full', 'incremental')", name=op.f("ck_library_scans_kind")),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name=op.f("ck_library_scans_state"),
        ),
        sa.CheckConstraint(
            "trigger IN ('manual', 'scheduled', 'setup', 'root_added', 'watch')",
            name=op.f("ck_library_scans_trigger"),
        ),
        sa.ForeignKeyConstraint(
            ["library_root_id"],
            ["library_roots.id"],
            name=op.f("fk_library_scans_library_root_id_library_roots"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_id"],
            ["users.id"],
            name=op.f("fk_library_scans_requested_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_library_scans")),
    )
    op.create_index("ix_library_scans_created", "library_scans", ["created_at"], unique=False)
    op.create_index(
        "uq_library_scans_active",
        "library_scans",
        [sa.literal_column("coalesce(library_root_id, '00000000-0000-0000-0000-000000000000'::uuid)")],
        unique=True,
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )
    op.create_table(
        "albums",
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("title_normalized", sa.String(length=500), nullable=False),
        sa.Column("album_artist_id", sa.UUID(), nullable=False),
        sa.Column("release_date", sa.Date(), nullable=True),
        sa.Column("release_year", sa.SmallInteger(), nullable=True),
        sa.Column("original_year", sa.SmallInteger(), nullable=True),
        sa.Column("album_type", sa.String(length=16), server_default="album", nullable=False),
        sa.Column("total_discs", sa.SmallInteger(), nullable=True),
        sa.Column("total_tracks", sa.SmallInteger(), nullable=True),
        sa.Column("label", sa.String(length=300), nullable=True),
        sa.Column("compilation", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("musicbrainz_release_id", sa.UUID(), nullable=True),
        sa.Column("musicbrainz_release_group_id", sa.UUID(), nullable=True),
        sa.Column("artwork_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "album_type IN ('album', 'single', 'ep', 'compilation', 'live', 'soundtrack', 'other')",
            name=op.f("ck_albums_album_type"),
        ),
        sa.ForeignKeyConstraint(
            ["album_artist_id"],
            ["artists.id"],
            name=op.f("fk_albums_album_artist_id_artists"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["artwork_id"], ["artwork.id"], name=op.f("fk_albums_artwork_id_artwork"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_albums")),
    )
    op.create_index(
        "ix_albums_title_trgm",
        "albums",
        ["title_normalized"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"title_normalized": "gin_trgm_ops"},
    )
    op.create_index(
        "uq_albums_artist_title_without_mbid",
        "albums",
        ["album_artist_id", "title_normalized"],
        unique=True,
        postgresql_where=sa.text("musicbrainz_release_id IS NULL"),
    )
    op.create_index("uq_albums_mb_release", "albums", ["musicbrainz_release_id"], unique=True)
    op.create_table(
        "tracks",
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("title_normalized", sa.String(length=500), nullable=False),
        sa.Column(
            "version_tags",
            postgresql.ARRAY(sa.String(length=32)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
        sa.Column("album_id", sa.UUID(), nullable=True),
        sa.Column("disc_number", sa.SmallInteger(), nullable=True),
        sa.Column("track_number", sa.SmallInteger(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("release_year", sa.SmallInteger(), nullable=True),
        sa.Column("explicit", sa.Boolean(), nullable=True),
        sa.Column("isrc", sa.String(length=15), nullable=True),
        sa.Column("musicbrainz_recording_id", sa.UUID(), nullable=True),
        sa.Column("composer", sa.String(length=500), nullable=True),
        sa.Column("primary_audio_file_id", sa.UUID(), nullable=True),
        sa.Column("available", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("lyrics_status", sa.String(length=16), server_default="unknown", nullable=False),
        sa.Column("search_text", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "search_vector",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple'::regconfig, search_text)", persisted=True),
            nullable=False,
        ),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "lyrics_status IN ('unknown', 'available', 'synced', 'none')",
            name=op.f("ck_tracks_lyrics_status"),
        ),
        sa.ForeignKeyConstraint(
            ["album_id"], ["albums.id"], name=op.f("fk_tracks_album_id_albums"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tracks")),
    )
    op.create_index("ix_tracks_added_at", "tracks", ["added_at"], unique=False)
    op.create_index("ix_tracks_album", "tracks", ["album_id", "disc_number", "track_number"], unique=False)
    op.create_index("ix_tracks_isrc", "tracks", ["isrc"], unique=False)
    op.create_index("ix_tracks_mb_recording", "tracks", ["musicbrainz_recording_id"], unique=False)
    op.create_index(
        "ix_tracks_search_trgm",
        "tracks",
        ["search_text"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"search_text": "gin_trgm_ops"},
    )
    op.create_index(
        "ix_tracks_search_vector", "tracks", ["search_vector"], unique=False, postgresql_using="gin"
    )
    op.create_index("ix_tracks_title", "tracks", ["title_normalized"], unique=False)
    op.create_table(
        "audio_files",
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("library_root_id", sa.UUID(), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("mtime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content_hash", sa.LargeBinary(length=32), nullable=True),
        sa.Column("codec", sa.String(length=24), nullable=False),
        sa.Column("container", sa.String(length=24), nullable=False),
        sa.Column("bitrate_kbps", sa.Integer(), nullable=True),
        sa.Column("sample_rate_hz", sa.Integer(), nullable=True),
        sa.Column("bit_depth", sa.SmallInteger(), nullable=True),
        sa.Column("channels", sa.SmallInteger(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("lossless", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("replaygain_track_db", sa.Float(), nullable=True),
        sa.Column("replaygain_album_db", sa.Float(), nullable=True),
        sa.Column("replaygain_track_peak", sa.Float(), nullable=True),
        sa.Column("has_embedded_lyrics", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="present", nullable=False),
        sa.Column("status_detail", sa.Text(), nullable=True),
        sa.Column("missing_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("artwork_id", sa.UUID(), nullable=True),
        sa.Column(
            "tags_raw",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scanned_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "status IN ('present', 'missing', 'unreadable')", name=op.f("ck_audio_files_status")
        ),
        sa.ForeignKeyConstraint(
            ["artwork_id"],
            ["artwork.id"],
            name=op.f("fk_audio_files_artwork_id_artwork"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["library_root_id"],
            ["library_roots.id"],
            name=op.f("fk_audio_files_library_root_id_library_roots"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_audio_files_track_id_tracks"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audio_files")),
    )
    op.create_index("ix_audio_files_content_hash", "audio_files", ["content_hash"], unique=False)
    op.create_index("ix_audio_files_track", "audio_files", ["track_id"], unique=False)
    op.create_index(
        "uq_audio_files_root_path", "audio_files", ["library_root_id", "relative_path"], unique=True
    )
    op.create_table(
        "track_artists",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("artist_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default="0", nullable=False),
        sa.CheckConstraint(
            "role IN ('primary', 'featured', 'remixer', 'composer', 'producer')",
            name=op.f("ck_track_artists_role"),
        ),
        sa.ForeignKeyConstraint(
            ["artist_id"],
            ["artists.id"],
            name=op.f("fk_track_artists_artist_id_artists"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_track_artists_track_id_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("track_id", "artist_id", "role", name=op.f("pk_track_artists")),
    )
    op.create_index("ix_track_artists_artist", "track_artists", ["artist_id", "role"], unique=False)
    # tracks <-> audio_files reference each other; add the cycle-closing key once both exist.
    op.create_foreign_key(
        op.f("fk_tracks_primary_audio_file_id_audio_files"),
        "tracks",
        "audio_files",
        ["primary_audio_file_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("fk_tracks_primary_audio_file_id_audio_files"), "tracks", type_="foreignkey")
    op.drop_index("ix_track_artists_artist", table_name="track_artists")
    op.drop_table("track_artists")
    op.drop_index("uq_audio_files_root_path", table_name="audio_files")
    op.drop_index("ix_audio_files_track", table_name="audio_files")
    op.drop_index("ix_audio_files_content_hash", table_name="audio_files")
    op.drop_table("audio_files")
    op.drop_index("ix_tracks_title", table_name="tracks")
    op.drop_index("ix_tracks_search_vector", table_name="tracks", postgresql_using="gin")
    op.drop_index(
        "ix_tracks_search_trgm",
        table_name="tracks",
        postgresql_using="gin",
        postgresql_ops={"search_text": "gin_trgm_ops"},
    )
    op.drop_index("ix_tracks_mb_recording", table_name="tracks")
    op.drop_index("ix_tracks_isrc", table_name="tracks")
    op.drop_index("ix_tracks_album", table_name="tracks")
    op.drop_index("ix_tracks_added_at", table_name="tracks")
    op.drop_table("tracks")
    op.drop_index("uq_albums_mb_release", table_name="albums")
    op.drop_index(
        "uq_albums_artist_title_without_mbid",
        table_name="albums",
        postgresql_where=sa.text("musicbrainz_release_id IS NULL"),
    )
    op.drop_index(
        "ix_albums_title_trgm",
        table_name="albums",
        postgresql_using="gin",
        postgresql_ops={"title_normalized": "gin_trgm_ops"},
    )
    op.drop_table("albums")
    op.drop_index(
        "uq_library_scans_active",
        table_name="library_scans",
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )
    op.drop_index("ix_library_scans_created", table_name="library_scans")
    op.drop_table("library_scans")
    op.drop_index(
        "uq_artists_name_without_mbid",
        table_name="artists",
        postgresql_where=sa.text("musicbrainz_id IS NULL"),
    )
    op.drop_index("ix_artists_sort_name", table_name="artists")
    op.drop_index(
        "ix_artists_name_trgm",
        table_name="artists",
        postgresql_using="gin",
        postgresql_ops={"name_normalized": "gin_trgm_ops"},
    )
    op.drop_table("artists")
    op.drop_table("artwork")
