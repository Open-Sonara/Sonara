"""completing §36–39: video captions, Vimeo and Dailymotion videos, Jamendo / Internet Archive / feed imports,
single-track acquisition grants, and video thumbnails as artwork

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-02 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

IMPORTS_OLD = ("source_type IN ('spotify_export', 'spotify_api', 'csv', 'json', 'm3u', 'text', 'youtube', 'deezer', "
               "'apple_music', 'musicbrainz')")  # fmt: skip
IMPORTS_NEW = ("source_type IN ('spotify_export', 'spotify_api', 'csv', 'json', 'm3u', 'text', 'youtube', 'deezer', "
               "'apple_music', 'musicbrainz', 'jamendo', 'internet_archive', 'feed')")  # fmt: skip
VIDEOS_OLD = "source_kind IN ('youtube', 'local', 'upload')"
VIDEOS_NEW = "source_kind IN ('youtube', 'vimeo', 'dailymotion', 'local', 'upload')"
SCOPES_OLD = "scope_type IN ('video', 'playlist', 'channel', 'provider')"
SCOPES_NEW = "scope_type IN ('video', 'track', 'playlist', 'channel', 'provider')"
# Video thumbnails are stored as artwork with source 'video' (Phase 16 used it before the constraint allowed it).
ARTWORK_OLD = "source IN ('embedded', 'folder', 'cover_art_archive', 'user', 'generated')"
ARTWORK_NEW = "source IN ('embedded', 'folder', 'cover_art_archive', 'user', 'generated', 'video')"


def _check(name: str, table: str, condition: str) -> None:
    op.drop_constraint(op.f(name), table, type_="check")
    op.create_check_constraint(op.f(name), table, condition)


def upgrade() -> None:
    op.create_table(
        "video_captions",
        sa.Column("video_id", sa.UUID(), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=True),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("origin", sa.Text(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source IN ('sidecar', 'embedded', 'upload')", name=op.f("ck_video_captions_source")),
        sa.ForeignKeyConstraint(["video_id"], ["music_videos.id"], name=op.f("fk_video_captions_video_id_music_videos"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_video_captions_created_by_id_users"),
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_video_captions")),
    )  # fmt: skip
    op.create_index("ix_video_captions_video", "video_captions", ["video_id"], unique=False)
    op.create_index("uq_video_captions_origin", "video_captions", ["video_id", "source", "origin"], unique=True,
                    postgresql_where=sa.text("origin IS NOT NULL"))  # fmt: skip
    _check("ck_import_batches_source_type", "import_batches", IMPORTS_NEW)
    _check("ck_music_videos_source_kind", "music_videos", VIDEOS_NEW)
    _check("ck_acquisition_sources_scope_type", "acquisition_sources", SCOPES_NEW)
    _check("ck_artwork_source", "artwork", ARTWORK_NEW)


def downgrade() -> None:
    op.execute("UPDATE artwork SET source = 'generated' WHERE source = 'video'")
    _check("ck_artwork_source", "artwork", ARTWORK_OLD)
    op.execute("DELETE FROM acquisition_sources WHERE scope_type = 'track'")
    _check("ck_acquisition_sources_scope_type", "acquisition_sources", SCOPES_OLD)
    op.execute("DELETE FROM music_videos WHERE source_kind IN ('vimeo', 'dailymotion')")
    _check("ck_music_videos_source_kind", "music_videos", VIDEOS_OLD)
    op.execute("DELETE FROM import_batches WHERE source_type IN ('jamendo', 'internet_archive', 'feed')")
    _check("ck_import_batches_source_type", "import_batches", IMPORTS_OLD)
    op.drop_index("uq_video_captions_origin", table_name="video_captions")
    op.drop_index("ix_video_captions_video", table_name="video_captions")
    op.drop_table("video_captions")
