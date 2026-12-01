"""recording integrity (Phase 33): credit origins, reviewed links, duplicate classes, releases kept by merges.

- ``recording_artist_credits`` get ``confidence`` and ``evidence``. Automatic credits now keep their real origin
  (``title``, ``source_title``, ``tags``, ``musicbrainz``); before, every detected credit was stored as ``title``.
  Credits only MusicBrainz gives (composers, songwriters, producers, arrangers) and remixers of MusicBrainz-tagged
  recordings that their titles don't name are relabelled ``musicbrainz``. Tracks with a MusicBrainz recording id
  are marked for version detection again, so a pass with MusicBrainz restores credits a local re-detection deleted.
- ``recording_relationships.reviewed_at`` is filled where a reviewer is known: a link stays protected by its
  review when the reviewer's account is deleted (``reviewed_by_id`` is ``ON DELETE SET NULL``).
- ``recording_relationship_reviews.track_id`` is ``ON DELETE SET NULL`` (the audit trail outlives its recording).
- ``duplicate_groups.duplicate_class`` says which of the duplicate classes a group is (identical files, a
  re-encode, a quality variant, a different mastering, a modified or an independent performance, another version,
  a different recording, similar details only). Exact groups and metadata-only groups already resolved get theirs;
  open groups are rebuilt by the next detection.
- ``track_releases`` (new, empty): other releases a recording appears on, kept when a duplicate merge folds the copy
  from another album into a track (§48.2).

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-14 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CLASSES = ("identical_files", "re_encode", "quality_variant", "mastering", "modified_performance",
           "independent_performance", "other_version", "different_recording", "similar_metadata")  # fmt: skip


def upgrade() -> None:
    op.add_column(
        "recording_artist_credits",
        sa.Column("confidence", sa.Float(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("recording_artist_credits", sa.Column("evidence", sa.String(length=300), nullable=True))
    # Only MusicBrainz gives these roles automatically; a remixer of a MusicBrainz-tagged recording that neither its
    # title nor its source title names came from MusicBrainz or tags (a later pass sorts out which).
    op.execute("""
        UPDATE recording_artist_credits c SET origin = 'musicbrainz'
          FROM tracks t
         WHERE c.track_id = t.id AND c.origin = 'title'
           AND (c.role IN ('composer', 'songwriter', 'producer', 'arranger')
                OR (c.role = 'remixer' AND t.musicbrainz_recording_id IS NOT NULL
                    AND position(lower(c.name) IN lower(t.title)) = 0
                    AND position(lower(c.name) IN lower(coalesce(t.source_title, ''))) = 0))
    """)
    op.execute("""
        UPDATE recording_artist_credits SET confidence = CASE origin
            WHEN 'user' THEN 1.0 WHEN 'musicbrainz' THEN 0.95 WHEN 'tags' THEN 0.9 WHEN 'title' THEN 0.8
            WHEN 'source_title' THEN 0.75 WHEN 'source' THEN 0.75 WHEN 'derived' THEN 0.8 ELSE 0.5 END
    """)
    op.execute("""
        UPDATE tracks SET versions_checked_at = NULL
         WHERE musicbrainz_recording_id IS NOT NULL AND versions_checked_at IS NOT NULL
    """)
    op.execute("""
        UPDATE recording_relationships SET reviewed_at = updated_at
         WHERE reviewed_by_id IS NOT NULL AND reviewed_at IS NULL
    """)
    op.drop_constraint(
        "fk_recording_relationship_reviews_track_id_tracks", "recording_relationship_reviews", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_recording_relationship_reviews_track_id_tracks",
        "recording_relationship_reviews",
        "tracks",
        ["track_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("duplicate_groups", sa.Column("duplicate_class", sa.String(length=24), nullable=True))
    op.create_check_constraint(
        "ck_duplicate_groups_duplicate_class",
        "duplicate_groups",
        "duplicate_class IS NULL OR duplicate_class IN (" + ", ".join(f"'{c}'" for c in CLASSES) + ")",
    )
    op.execute("UPDATE duplicate_groups SET duplicate_class = 'identical_files' WHERE kind = 'exact'")
    op.execute("UPDATE duplicate_groups SET duplicate_class = 'similar_metadata' WHERE kind = 'possible'")
    op.create_table(
        "track_releases",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("album_id", sa.UUID(), nullable=False),
        sa.Column("disc_number", sa.SmallInteger(), nullable=True),
        sa.Column("track_number", sa.SmallInteger(), nullable=True),
        sa.Column("source", sa.String(length=16), server_default="merge", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source IN ('merge')", name=op.f("ck_track_releases_source")),
        sa.ForeignKeyConstraint(["album_id"], ["albums.id"], name=op.f("fk_track_releases_album_id_albums"),
                                ondelete="CASCADE"),  # fmt: skip
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], name=op.f("fk_track_releases_track_id_tracks"),
                                ondelete="CASCADE"),  # fmt: skip
        sa.PrimaryKeyConstraint("track_id", "album_id", name=op.f("pk_track_releases")),
    )
    op.create_index("ix_track_releases_album", "track_releases", ["album_id", "disc_number", "track_number"])


def downgrade() -> None:
    op.drop_index("ix_track_releases_album", table_name="track_releases")
    op.drop_table("track_releases")
    op.drop_constraint("ck_duplicate_groups_duplicate_class", "duplicate_groups", type_="check")
    op.drop_column("duplicate_groups", "duplicate_class")
    op.drop_constraint(
        "fk_recording_relationship_reviews_track_id_tracks", "recording_relationship_reviews", type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_recording_relationship_reviews_track_id_tracks",
        "recording_relationship_reviews",
        "tracks",
        ["track_id"],
        ["id"],
        ondelete="CASCADE",
    )
    # The earlier code prunes only "title" credits: give the automatic ones that origin back.
    op.execute(
        "UPDATE recording_artist_credits SET origin = 'title' WHERE origin IN ('source_title', 'tags', 'musicbrainz')"
    )
    op.drop_column("recording_artist_credits", "evidence")
    op.drop_column("recording_artist_credits", "confidence")
