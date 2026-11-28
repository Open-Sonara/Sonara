"""external discovery: external recordings and identifiers, candidates, feedback, wishlist, followed artists,
acquisition rules and discovery preferences

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-01 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "discovery_acquisition_rules",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_result",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('recommendations', 'followed_releases', 'genres', 'originals')",
            name=op.f("ck_discovery_acquisition_rules_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_discovery_acquisition_rules_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_acquisition_rules")),
    )
    op.create_table(
        "discovery_feedback",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("subject", sa.String(length=16), nullable=False),
        sa.Column("subject_key", sa.String(length=300), nullable=False),
        sa.Column("label", sa.String(length=300), nullable=True),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "subject IN ('recording', 'artist', 'genre')", name=op.f("ck_discovery_feedback_subject")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_discovery_feedback_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_feedback")),
    )
    op.create_index(
        "uq_discovery_feedback",
        "discovery_feedback",
        ["user_id", "subject", "subject_key", "action"],
        unique=True,
    )
    op.create_table(
        "user_discovery_preferences",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "interests",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("providers", postgresql.ARRAY(sa.String(length=24)), server_default="{}", nullable=False),
        sa.Column("exclude_owned", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("auto_acquire", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("original_mode", sa.String(length=16), server_default="suggest", nullable=False),
        sa.Column(
            "original_overrides",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("reverse_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "reverse_types", postgresql.ARRAY(sa.String(length=32)), server_default="{}", nullable=False
        ),
        sa.Column("reverse_max_per_composition", sa.SmallInteger(), server_default="3", nullable=False),
        sa.Column("auto_per_day", sa.SmallInteger(), server_default="5", nullable=False),
        sa.Column("min_confidence", sa.Float(), server_default=sa.text("0.8"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_discovery_preferences_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_discovery_preferences")),
    )
    op.create_table(
        "followed_artists",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("name_key", sa.String(length=300), nullable=False),
        sa.Column("artist_id", sa.UUID(), nullable=True),
        sa.Column("provider", sa.String(length=24), nullable=True),
        sa.Column("external_id", sa.String(length=200), nullable=True),
        sa.Column("artwork_url", sa.Text(), nullable=True),
        sa.Column("notify", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["artist_id"],
            ["artists.id"],
            name=op.f("fk_followed_artists_artist_id_artists"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_followed_artists_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_followed_artists")),
    )
    op.create_index("uq_followed_artists", "followed_artists", ["user_id", "name_key"], unique=True)
    op.create_table(
        "external_recordings",
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("artists", postgresql.ARRAY(sa.String(length=300)), server_default="{}", nullable=False),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("release_year", sa.SmallInteger(), nullable=True),
        sa.Column("release_date", sa.String(length=10), nullable=True),
        sa.Column("isrc", sa.String(length=15), nullable=True),
        sa.Column("explicit", sa.Boolean(), nullable=True),
        sa.Column("title_key", sa.String(length=500), nullable=False),
        sa.Column("artist_key", sa.String(length=300), nullable=False),
        sa.Column("artwork_url", sa.Text(), nullable=True),
        sa.Column("preview_url", sa.Text(), nullable=True),
        sa.Column("genres", postgresql.ARRAY(sa.String(length=100)), server_default="{}", nullable=False),
        sa.Column("local_track_id", sa.UUID(), nullable=True),
        sa.Column("matched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["local_track_id"],
            ["tracks.id"],
            name=op.f("fk_external_recordings_local_track_id_tracks"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_external_recordings")),
    )
    op.create_index("ix_external_recordings_isrc", "external_recordings", ["isrc"], unique=False)
    op.create_index(
        "ix_external_recordings_key", "external_recordings", ["artist_key", "title_key"], unique=False
    )
    op.create_table(
        "discovery_candidates",
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("recording_id", sa.UUID(), nullable=False),
        sa.Column("section", sa.String(length=32), nullable=False),
        sa.Column("score", sa.Float(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "reasons",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("providers", postgresql.ARRAY(sa.String(length=24)), server_default="{}", nullable=False),
        sa.Column("seed", sa.String(length=300), nullable=True),
        sa.Column("related_track_id", sa.UUID(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="new", nullable=False),
        sa.Column(
            "generated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["recording_id"],
            ["external_recordings.id"],
            name=op.f("fk_discovery_candidates_recording_id_external_recordings"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["related_track_id"],
            ["tracks.id"],
            name=op.f("fk_discovery_candidates_related_track_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_discovery_candidates_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_candidates")),
    )
    op.create_index(
        "ix_discovery_candidates_user", "discovery_candidates", ["user_id", "section", "score"], unique=False
    )
    op.create_index(
        "uq_discovery_candidates",
        "discovery_candidates",
        ["user_id", "section", "recording_id", "related_track_id"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_table(
        "external_recording_identifiers",
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("external_id", sa.String(length=200), nullable=False),
        sa.Column("recording_id", sa.UUID(), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["recording_id"],
            ["external_recordings.id"],
            name=op.f("fk_external_recording_identifiers_recording_id_external_recordings"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("provider", "external_id", name=op.f("pk_external_recording_identifiers")),
    )
    op.create_index(
        "ix_external_recording_identifiers_recording",
        "external_recording_identifiers",
        ["recording_id"],
        unique=False,
    )
    op.create_table(
        "discovery_wishlist",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("artists", postgresql.ARRAY(sa.String(length=300)), server_default="{}", nullable=False),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("isrc", sa.String(length=15), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="interested", nullable=False),
        sa.Column("origin", sa.String(length=16), server_default="discovery", nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("download_job_id", sa.UUID(), nullable=True),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("related_track_id", sa.UUID(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["download_job_id"],
            ["download_jobs.id"],
            name=op.f("fk_discovery_wishlist_download_job_id_download_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["recording_id"],
            ["external_recordings.id"],
            name=op.f("fk_discovery_wishlist_recording_id_external_recordings"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["related_track_id"],
            ["tracks.id"],
            name=op.f("fk_discovery_wishlist_related_track_id_tracks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            name=op.f("fk_discovery_wishlist_track_id_tracks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_discovery_wishlist_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_wishlist")),
    )
    op.create_index("ix_discovery_wishlist_user", "discovery_wishlist", ["user_id", "status"], unique=False)
    op.create_index(
        "uq_discovery_wishlist_recording",
        "discovery_wishlist",
        ["user_id", "recording_id"],
        unique=True,
        postgresql_where=sa.text("recording_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_discovery_wishlist_recording",
        table_name="discovery_wishlist",
        postgresql_where=sa.text("recording_id IS NOT NULL"),
    )
    op.drop_index("ix_discovery_wishlist_user", table_name="discovery_wishlist")
    op.drop_table("discovery_wishlist")
    op.drop_index("ix_external_recording_identifiers_recording", table_name="external_recording_identifiers")
    op.drop_table("external_recording_identifiers")
    op.drop_index(
        "uq_discovery_candidates", table_name="discovery_candidates", postgresql_nulls_not_distinct=True
    )
    op.drop_index("ix_discovery_candidates_user", table_name="discovery_candidates")
    op.drop_table("discovery_candidates")
    op.drop_index("ix_external_recordings_key", table_name="external_recordings")
    op.drop_index("ix_external_recordings_isrc", table_name="external_recordings")
    op.drop_table("external_recordings")
    op.drop_index("uq_followed_artists", table_name="followed_artists")
    op.drop_table("followed_artists")
    op.drop_table("user_discovery_preferences")
    op.drop_index("uq_discovery_feedback", table_name="discovery_feedback")
    op.drop_table("discovery_feedback")
    op.drop_table("discovery_acquisition_rules")
