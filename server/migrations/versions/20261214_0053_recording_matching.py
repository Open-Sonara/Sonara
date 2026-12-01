"""recording matching (Phase 33): the unreleased type, keywords and module types, evidence lists, genre suggestions.

* ``recording_version_types``: the built-in ``unreleased`` type (a custom type an administrator already made with
  that slug becomes the built-in one in place, keeping its assignments), ``keywords`` (plain words and phrases that
  name a custom or module type in titles) and ``active`` (false while the module that registered a type can't be
  used; its assignments stay).
* ``recording_version_assignments``: ``sources`` (every source that agreed, best first; existing rows get their one
  source) and ``module_id`` (the module that assigned a type).
* ``tracks.source_description``: the start of a download's description, read again by detection.
* ``track_genre_suggestions``: genres suggested from relationships, waiting for someone to accept or dismiss them.

Revision ID: 0053
Revises: 0051
Create Date: 2026-12-14 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UNRELEASED = {
    "slug": "unreleased",
    "name": "Unreleased recording",
    "category": "performance",
    "description": "Never officially released: a leak, an outtake or an unreleased version.",
    "position": 305,  # after 8D audio (300), before Other (310)
}


def upgrade() -> None:
    op.add_column("recording_version_types", sa.Column("keywords", postgresql.ARRAY(sa.String(length=60)),
                                                       server_default="{}", nullable=False))  # fmt: skip
    op.add_column("recording_version_types", sa.Column("active", sa.Boolean(), server_default=sa.text("true"),
                                                       nullable=False))  # fmt: skip
    # The built-in "unreleased" type. A type someone already created with this slug is upgraded in place, so its
    # assignments (and smart playlist rules naming it) keep working; its own name and description are kept.
    bind = op.get_bind()
    existing = bind.execute(sa.text("SELECT slug FROM recording_version_types WHERE slug = :slug"),
                            {"slug": UNRELEASED["slug"]}).first()  # fmt: skip
    if existing is None:
        bind.execute(sa.text(
            "INSERT INTO recording_version_types (slug, name, description, category, same_performance, builtin, "
            "browsable, position) VALUES (:slug, :name, :description, :category, false, true, true, :position)"
        ), UNRELEASED)  # fmt: skip
    else:
        bind.execute(sa.text(
            "UPDATE recording_version_types SET builtin = true, category = :category, same_performance = false, "
            "position = :position, module_id = NULL, active = true, "
            "description = COALESCE(description, :description) WHERE slug = :slug"
        ), UNRELEASED)  # fmt: skip

    op.add_column("recording_version_assignments", sa.Column("sources", postgresql.JSONB(astext_type=sa.Text()),
                                                             server_default=sa.text("'[]'::jsonb"), nullable=False))  # fmt: skip
    op.add_column(
        "recording_version_assignments", sa.Column("module_id", sa.String(length=64), nullable=True)
    )
    op.create_index("ix_recording_version_assignments_module", "recording_version_assignments", ["module_id"],
                    unique=False, postgresql_where=sa.text("module_id IS NOT NULL"))  # fmt: skip
    # Existing automatic assignments get their one known source.
    op.execute(
        "UPDATE recording_version_assignments SET sources = jsonb_build_array(jsonb_strip_nulls(jsonb_build_object("
        "'origin', origin, 'confidence', confidence, 'evidence', evidence))) WHERE origin <> 'user'"
    )

    op.add_column("tracks", sa.Column("source_description", sa.Text(), nullable=True))

    op.create_table(
        "track_genre_suggestions",
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("genre_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="suggested", nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("0.4"), nullable=False),
        sa.Column("evidence", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('suggested', 'accepted', 'dismissed')", name=op.f("ck_track_genre_suggestions_status")
        ),  # fmt: skip
        sa.CheckConstraint(
            "reason IN ('original_recording', 'version_type')", name=op.f("ck_track_genre_suggestions_reason")
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            name=op.f("fk_track_genre_suggestions_track_id_tracks"),
            ondelete="CASCADE",
        ),  # fmt: skip
        sa.ForeignKeyConstraint(
            ["genre_id"],
            ["genres.id"],
            name=op.f("fk_track_genre_suggestions_genre_id_genres"),
            ondelete="CASCADE",
        ),  # fmt: skip
        sa.PrimaryKeyConstraint("track_id", "genre_id", name=op.f("pk_track_genre_suggestions")),
    )


def downgrade() -> None:
    op.drop_table("track_genre_suggestions")
    op.drop_column("tracks", "source_description")
    op.drop_index("ix_recording_version_assignments_module", table_name="recording_version_assignments",
                  postgresql_where=sa.text("module_id IS NOT NULL"))  # fmt: skip
    op.drop_column("recording_version_assignments", "module_id")
    op.drop_column("recording_version_assignments", "sources")
    # The unreleased type stays as an ordinary custom type when people used it; otherwise it goes.
    op.execute(
        "DELETE FROM recording_version_types WHERE slug = 'unreleased' AND NOT EXISTS "
        "(SELECT 1 FROM recording_version_assignments WHERE version_slug = 'unreleased')"
    )
    op.execute(
        "UPDATE recording_version_types SET builtin = false, position = 1000 WHERE slug = 'unreleased'"
    )
    op.drop_column("recording_version_types", "active")
    op.drop_column("recording_version_types", "keywords")
