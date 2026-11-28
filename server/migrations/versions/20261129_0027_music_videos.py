"""music videos: videos, track links with sync offsets, local files, preferences; video downloads

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-29 11:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "music_videos",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("kind", sa.String(length=16), server_default="official", nullable=False),
        sa.Column("source_kind", sa.String(length=16), nullable=False),
        sa.Column("source_ref", sa.String(length=500), nullable=False),
        sa.Column("channel", sa.String(length=200), nullable=True),
        sa.Column("channel_id", sa.String(length=64), nullable=True),
        sa.Column("official", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("thumbnail_artwork_id", sa.UUID(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('official', 'lyric', 'live', 'acoustic', 'visualizer', 'user', 'alternate')",
                           name=op.f("ck_music_videos_kind")),
        sa.CheckConstraint("source_kind IN ('youtube', 'local', 'upload')", name=op.f("ck_music_videos_source_kind")),
        sa.ForeignKeyConstraint(["thumbnail_artwork_id"], ["artwork.id"],
                                name=op.f("fk_music_videos_thumbnail_artwork_id_artwork"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_music_videos_created_by_id_users"),
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_music_videos")),
    )  # fmt: skip
    op.create_index("uq_music_videos_source", "music_videos", ["source_kind", "source_ref"], unique=True)

    op.create_table(
        "track_video_links",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("video_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="suggested", nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("same_recording", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("sync_offset_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("decided_by_id", sa.UUID(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('suggested', 'confirmed', 'rejected')", name=op.f("ck_track_video_links_status")),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], name=op.f("fk_track_video_links_track_id_tracks"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["video_id"], ["music_videos.id"], name=op.f("fk_track_video_links_video_id_music_videos"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["decided_by_id"], ["users.id"], name=op.f("fk_track_video_links_decided_by_id_users"),
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("track_id", "video_id", name=op.f("pk_track_video_links")),
    )  # fmt: skip
    op.create_index("ix_track_video_links_video", "track_video_links", ["video_id"], unique=False)

    op.create_table(
        "video_files",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("video_id", sa.UUID(), nullable=True),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("mtime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("container", sa.String(length=24), nullable=True),
        sa.Column("video_codec", sa.String(length=24), nullable=True),
        sa.Column("audio_codec", sa.String(length=24), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("bitrate_kbps", sa.Integer(), nullable=True),
        sa.Column("source_key", sa.String(length=200), nullable=True),
        sa.Column("uploaded_by_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="present", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('present', 'missing', 'unreadable')", name=op.f("ck_video_files_status")),
        sa.ForeignKeyConstraint(["video_id"], ["music_videos.id"], name=op.f("fk_video_files_video_id_music_videos"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["uploaded_by_id"], ["users.id"], name=op.f("fk_video_files_uploaded_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_video_files")),
    )  # fmt: skip
    op.create_index("uq_video_files_path", "video_files", ["relative_path"], unique=True)
    op.create_index("ix_video_files_video", "video_files", ["video_id"], unique=False)

    op.create_table(
        "video_preferences",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("prefer_video", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("auto_acquire", sa.String(length=16), server_default="requested", nullable=False),
        sa.Column("playlist_ids", postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("artist_ids", postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("quality", sa.String(length=16), server_default="auto", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("auto_acquire IN ('never', 'requested', 'liked', 'playlists', 'artists')",
                           name=op.f("ck_video_preferences_auto_acquire")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_video_preferences_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_video_preferences")),
    )  # fmt: skip

    op.add_column("download_jobs", sa.Column("media", sa.String(length=8), server_default="audio", nullable=False))
    op.add_column("download_jobs", sa.Column("result_video_id", sa.UUID(), nullable=True))
    op.create_foreign_key(op.f("fk_download_jobs_result_video_id_music_videos"), "download_jobs", "music_videos",
                          ["result_video_id"], ["id"], ondelete="SET NULL")  # fmt: skip


def downgrade() -> None:
    op.drop_constraint(op.f("fk_download_jobs_result_video_id_music_videos"), "download_jobs", type_="foreignkey")
    op.drop_column("download_jobs", "result_video_id")
    op.drop_column("download_jobs", "media")
    op.drop_table("video_preferences")
    op.drop_index("ix_video_files_video", table_name="video_files")
    op.drop_index("uq_video_files_path", table_name="video_files")
    op.drop_table("video_files")
    op.drop_index("ix_track_video_links_video", table_name="track_video_links")
    op.drop_table("track_video_links")
    op.drop_index("uq_music_videos_source", table_name="music_videos")
    op.drop_table("music_videos")
