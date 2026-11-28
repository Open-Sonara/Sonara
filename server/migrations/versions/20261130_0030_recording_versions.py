"""recording relationships: compositions, version types, assignments, credits, relationships, similarity,
reviews and version preferences; tracks.source_title, title_key, versions_checked_at

Revision ID: 0030
Revises: 0029
Create Date: 2026-11-30 12:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


BUILTIN = [
    # slug, name, category, same performance, description
    ("original", "Original recording", "original", False, "The first or reference recording of a song."),
    ("cover", "Cover", "performance", False, "Another artist performs the song."),
    ("nightcore", "Nightcore", "edit", True, "Sped up with raised pitch; keeps the original performance."),
    ("daycore", "Daycore", "edit", True, "Slowed down with lowered pitch; keeps the original performance."),
    ("sped_up", "Sped up", "edit", True, "A faster edit of the original recording."),
    ("slowed", "Slowed down", "edit", True, "A slower edit of the original recording."),
    ("slowed_reverb", "Slowed + reverb", "edit", True, "Slowed down with added reverb."),
    ("remix", "Remix", "derivative", False, "Reworked by a remixer from the original recording."),
    ("mashup", "Mashup", "derivative", False, "Combines two or more recordings."),
    ("acoustic", "Acoustic", "performance", False, "An acoustic performance."),
    ("instrumental", "Instrumental", "arrangement", False, "Without vocals."),
    ("karaoke", "Karaoke", "arrangement", False, "A backing track to sing along to."),
    ("live", "Live performance", "performance", False, "Recorded in concert."),
    ("orchestral", "Orchestral arrangement", "arrangement", False, None),
    ("piano", "Piano arrangement", "arrangement", False, None),
    ("vocal_arrangement", "Vocal arrangement", "arrangement", False, "A cappella or choral."),
    ("music_box", "Music box arrangement", "arrangement", False, None),
    ("lofi", "Lo-fi adaptation", "arrangement", False, None),
    ("chiptune", "8-bit / chiptune", "arrangement", False, None),
    ("extended_mix", "Extended mix", "edit", True, None),
    ("radio_edit", "Radio edit", "edit", True, None),
    ("remastered", "Remastered", "release", True, "The same performance, mastered again."),
    ("re_recorded", "Re-recorded", "performance", False, "The artist recorded the song again."),
    ("clean", "Clean version", "release", True, "Explicit lyrics removed or muted."),
    ("explicit", "Explicit version", "release", True, None),
    ("demo", "Demo", "performance", False, None),
    ("fan_edit", "Fan edit", "edit", True, None),
    ("translation", "Translation", "performance", False, "Sung in another language."),
    ("medley", "Medley", "derivative", False, "Several songs in one recording."),
    ("8d_audio", "8D audio", "edit", True, "Panned around the listener; keeps the original performance."),
    ("other", "Other", "other", False, None),
    ("unknown", "Unknown", "other", False, None),
]


def upgrade() -> None:
    op.create_table(
        "recording_version_types",
        sa.Column("slug", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("same_performance", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("builtin", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("browsable", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default="100", nullable=False),
        sa.Column("module_id", sa.String(length=64), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_recording_version_types_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("slug", name=op.f("pk_recording_version_types")),
    )
    op.create_table(
        "user_version_preferences",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("mode", sa.String(length=16), server_default="include_all", nullable=False),
        sa.Column(
            "preferred_types", postgresql.ARRAY(sa.String(length=32)), server_default="{}", nullable=False
        ),
        sa.Column(
            "excluded_types", postgresql.ARRAY(sa.String(length=32)), server_default="{}", nullable=False
        ),
        sa.Column("explicit", sa.String(length=8), server_default="any", nullable=False),
        sa.Column("separate_versions", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("substitute_in_imports", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_version_preferences_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_version_preferences")),
    )
    op.create_table(
        "compositions",
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("title_normalized", sa.String(length=500), nullable=False),
        sa.Column("musicbrainz_work_id", sa.UUID(), nullable=True),
        sa.Column("iswc", sa.String(length=15), nullable=True),
        sa.Column("language", sa.String(length=16), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("origin", sa.String(length=16), server_default="auto", nullable=False),
        sa.Column("verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("original_track_id", sa.UUID(), nullable=True),
        sa.Column("original_artist_name", sa.String(length=500), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["original_track_id"],
            ["tracks.id"],
            name=op.f("fk_compositions_original_track_id_tracks"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_compositions")),
        sa.UniqueConstraint("musicbrainz_work_id", name=op.f("uq_compositions_musicbrainz_work_id")),
    )
    op.create_index("ix_compositions_title_normalized", "compositions", ["title_normalized"], unique=False)
    op.create_table(
        "recording_artist_credits",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("artist_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("origin", sa.String(length=16), server_default="auto", nullable=False),
        sa.Column("verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "role IN ('original_artist', 'performer', 'cover_artist', 'remixer', 'editor', 'producer', 'featured', 'composer', 'songwriter', 'arranger', 'uploader', 'source_channel')",
            name=op.f("ck_recording_artist_credits_role"),
        ),
        sa.ForeignKeyConstraint(
            ["artist_id"],
            ["artists.id"],
            name=op.f("fk_recording_artist_credits_artist_id_artists"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            name=op.f("fk_recording_artist_credits_track_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recording_artist_credits")),
    )
    op.create_index(
        "ix_recording_artist_credits_artist", "recording_artist_credits", ["artist_id", "role"], unique=False
    )
    op.create_index(
        "uq_recording_artist_credits_role_name",
        "recording_artist_credits",
        ["track_id", "role", sa.literal_column("lower(name)")],
        unique=True,
    )
    op.create_table(
        "recording_similarity_scores",
        sa.Column("track_a_id", sa.UUID(), nullable=False),
        sa.Column("track_b_id", sa.UUID(), nullable=False),
        sa.Column("method", sa.String(length=16), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("computed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("track_a_id < track_b_id", name=op.f("ck_recording_similarity_scores_ordered")),
        sa.ForeignKeyConstraint(
            ["track_a_id"],
            ["tracks.id"],
            name=op.f("fk_recording_similarity_scores_track_a_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["track_b_id"],
            ["tracks.id"],
            name=op.f("fk_recording_similarity_scores_track_b_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "track_a_id", "track_b_id", "method", name=op.f("pk_recording_similarity_scores")
        ),
    )
    op.create_index(
        "ix_recording_similarity_scores_b", "recording_similarity_scores", ["track_b_id"], unique=False
    )
    op.create_table(
        "recording_version_assignments",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("version_slug", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="suggested", nullable=False),
        sa.Column("origin", sa.String(length=16), server_default="title", nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("0"), nullable=False),
        sa.Column("evidence", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('suggested', 'confirmed', 'rejected')",
            name=op.f("ck_recording_version_assignments_status"),
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            name=op.f("fk_recording_version_assignments_track_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["version_slug"],
            ["recording_version_types.slug"],
            name=op.f("fk_recording_version_assignments_version_slug_recording_version_types"),
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("track_id", "version_slug", name=op.f("pk_recording_version_assignments")),
    )
    op.create_index(
        "ix_recording_version_assignments_slug",
        "recording_version_assignments",
        ["version_slug", "status"],
        unique=False,
    )
    op.create_table(
        "composition_artists",
        sa.Column("composition_id", sa.UUID(), nullable=False),
        sa.Column("artist_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "role IN ('original_artist', 'composer', 'songwriter', 'lyricist', 'arranger')",
            name=op.f("ck_composition_artists_role"),
        ),
        sa.ForeignKeyConstraint(
            ["artist_id"],
            ["artists.id"],
            name=op.f("fk_composition_artists_artist_id_artists"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["composition_id"],
            ["compositions.id"],
            name=op.f("fk_composition_artists_composition_id_compositions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_composition_artists")),
    )
    op.create_index(
        "uq_composition_artists_role_name",
        "composition_artists",
        ["composition_id", "role", sa.literal_column("lower(name)")],
        unique=True,
    )
    op.create_table(
        "composition_genres",
        sa.Column("composition_id", sa.UUID(), nullable=False),
        sa.Column("genre_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=24), server_default="user", nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["composition_id"],
            ["compositions.id"],
            name=op.f("fk_composition_genres_composition_id_compositions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["genre_id"],
            ["genres.id"],
            name=op.f("fk_composition_genres_genre_id_genres"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("composition_id", "genre_id", name=op.f("pk_composition_genres")),
    )
    op.create_table(
        "recording_relationships",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("composition_id", sa.UUID(), nullable=True),
        sa.Column("related_track_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="suggested", nullable=False),
        sa.Column("origin", sa.String(length=16), server_default="auto", nullable=False),
        sa.Column("method", sa.String(length=32), nullable=True),
        sa.Column("confidence", sa.Float(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("reviewed_by_id", sa.UUID(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(kind = 'recording_of' AND composition_id IS NOT NULL AND related_track_id IS NULL) OR (kind = 'derived_from' AND related_track_id IS NOT NULL AND composition_id IS NULL)",
            name=op.f("ck_recording_relationships_target"),
        ),
        sa.CheckConstraint(
            "status IN ('suggested', 'confirmed', 'rejected')", name=op.f("ck_recording_relationships_status")
        ),
        sa.CheckConstraint(
            "related_track_id IS NULL OR related_track_id <> track_id",
            name=op.f("ck_recording_relationships_not_self"),
        ),
        sa.ForeignKeyConstraint(
            ["composition_id"],
            ["compositions.id"],
            name=op.f("fk_recording_relationships_composition_id_compositions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["related_track_id"],
            ["tracks.id"],
            name=op.f("fk_recording_relationships_related_track_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by_id"],
            ["users.id"],
            name=op.f("fk_recording_relationships_reviewed_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            name=op.f("fk_recording_relationships_track_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recording_relationships")),
    )
    op.create_index(
        "ix_recording_relationships_composition_id",
        "recording_relationships",
        ["composition_id"],
        unique=False,
    )
    op.create_index(
        "ix_recording_relationships_related_track_id",
        "recording_relationships",
        ["related_track_id"],
        unique=False,
    )
    op.create_index(
        "ix_recording_relationships_review", "recording_relationships", ["status", "confidence"], unique=False
    )
    op.create_index(
        "uq_recording_relationships_composition",
        "recording_relationships",
        ["track_id", "composition_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'recording_of'"),
    )
    op.create_index(
        "uq_recording_relationships_derived",
        "recording_relationships",
        ["track_id", "related_track_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'derived_from'"),
    )
    op.create_table(
        "recording_relationship_reviews",
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("relationship_id", sa.UUID(), nullable=True),
        sa.Column("composition_id", sa.UUID(), nullable=True),
        sa.Column("subject", sa.String(length=16), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["composition_id"],
            ["compositions.id"],
            name=op.f("fk_recording_relationship_reviews_composition_id_compositions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["relationship_id"],
            ["recording_relationships.id"],
            name=op.f("fk_recording_relationship_reviews_relationship_id_recording_relationships"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            name=op.f("fk_recording_relationship_reviews_track_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_recording_relationship_reviews_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recording_relationship_reviews")),
    )
    op.create_index(
        "ix_recording_relationship_reviews_track",
        "recording_relationship_reviews",
        ["track_id"],
        unique=False,
    )
    version_types = sa.table(
        "recording_version_types",
        sa.column("slug", sa.String), sa.column("name", sa.String), sa.column("category", sa.String),
        sa.column("same_performance", sa.Boolean), sa.column("description", sa.Text),
        sa.column("builtin", sa.Boolean), sa.column("position", sa.SmallInteger),
    )  # fmt: skip
    op.bulk_insert(version_types, [
        {"slug": s, "name": n, "category": c, "same_performance": sp, "description": d, "builtin": True,
         "position": i * 10}
        for i, (s, n, c, sp, d) in enumerate(BUILTIN, start=1)
    ])  # fmt: skip
    op.add_column("tracks", sa.Column("source_title", sa.String(length=500), nullable=True))
    op.add_column("tracks", sa.Column("title_key", sa.String(length=500), nullable=True))
    op.add_column("tracks", sa.Column("versions_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_tracks_title_key", "tracks", ["title_key"], unique=False)
    op.create_index(
        "ix_tracks_versions_unchecked",
        "tracks",
        ["id"],
        unique=False,
        postgresql_where=sa.text("versions_checked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_tracks_versions_unchecked",
        table_name="tracks",
        postgresql_where=sa.text("versions_checked_at IS NULL"),
    )
    op.drop_index("ix_tracks_title_key", table_name="tracks")
    op.drop_column("tracks", "versions_checked_at")
    op.drop_column("tracks", "title_key")
    op.drop_column("tracks", "source_title")
    op.drop_index("ix_recording_relationship_reviews_track", table_name="recording_relationship_reviews")
    op.drop_table("recording_relationship_reviews")
    op.drop_index(
        "uq_recording_relationships_derived",
        table_name="recording_relationships",
        postgresql_where=sa.text("kind = 'derived_from'"),
    )
    op.drop_index(
        "uq_recording_relationships_composition",
        table_name="recording_relationships",
        postgresql_where=sa.text("kind = 'recording_of'"),
    )
    op.drop_index("ix_recording_relationships_review", table_name="recording_relationships")
    op.drop_index("ix_recording_relationships_related_track_id", table_name="recording_relationships")
    op.drop_index("ix_recording_relationships_composition_id", table_name="recording_relationships")
    op.drop_table("recording_relationships")
    op.drop_table("composition_genres")
    op.drop_index("uq_composition_artists_role_name", table_name="composition_artists")
    op.drop_table("composition_artists")
    op.drop_index("ix_recording_version_assignments_slug", table_name="recording_version_assignments")
    op.drop_table("recording_version_assignments")
    op.drop_index("ix_recording_similarity_scores_b", table_name="recording_similarity_scores")
    op.drop_table("recording_similarity_scores")
    op.drop_index("uq_recording_artist_credits_role_name", table_name="recording_artist_credits")
    op.drop_index("ix_recording_artist_credits_artist", table_name="recording_artist_credits")
    op.drop_table("recording_artist_credits")
    op.drop_index("ix_compositions_title_normalized", table_name="compositions")
    op.drop_table("compositions")
    op.drop_table("user_version_preferences")
    op.drop_table("recording_version_types")
