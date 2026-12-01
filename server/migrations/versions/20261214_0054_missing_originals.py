"""missing originals (Phase 33): stored missing-original state per alternative version, candidate rejections, and
the new discovery preferences (a weekly limit, automatic acquisition of other versions, chosen original modes)

Revision ID: 0054
Revises: 0051
Create Date: 2026-12-14 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0054"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = "status IN ('missing', 'candidate', 'wishlisted', 'acquiring', 'resolved', 'ignored', 'rejected')"

# Versions whose original isn't in the library, as views.track_versions decides it: a version type other than
# the "plain" ones (original, remastered, explicit, clean, radio edit) and release types; no original on the
# composition it performs (confirmed links first, then the most confident); no recording it derives from.
BACKFILL = """
INSERT INTO missing_original_records (track_id, status, original_title, original_artist, identity_source,
                                      composition_id, musicbrainz_work_id, evidence, created_at, updated_at)
SELECT t.id, 'missing', comp.title, COALESCE(comp.original_artist_name, cred.name),
       CASE WHEN COALESCE(comp.original_artist_name, cred.name) IS NOT NULL THEN 'credit' ELSE 'none' END,
       comp.id, comp.musicbrainz_work_id, '{"backfilled": true}'::jsonb, now(), now()
  FROM tracks t
  LEFT JOIN LATERAL (
        SELECT c.id, c.title, c.original_artist_name, c.musicbrainz_work_id, c.original_track_id
          FROM recording_relationships r JOIN compositions c ON c.id = r.composition_id
         WHERE r.track_id = t.id AND r.kind = 'recording_of' AND r.status <> 'rejected'
         ORDER BY (r.status <> 'confirmed'), r.confidence DESC
         LIMIT 1) comp ON true
  LEFT JOIN LATERAL (
        SELECT name FROM recording_artist_credits
         WHERE track_id = t.id AND role = 'original_artist' ORDER BY position LIMIT 1) cred ON true
 WHERE EXISTS (SELECT 1 FROM recording_version_assignments a
                 JOIN recording_version_types vt ON vt.slug = a.version_slug
                WHERE a.track_id = t.id AND a.status <> 'rejected' AND vt.category NOT IN ('original', 'release')
                  AND a.version_slug NOT IN ('original', 'remastered', 'explicit', 'clean', 'radio_edit'))
   AND comp.original_track_id IS NULL
   AND NOT EXISTS (SELECT 1 FROM recording_relationships d
                    WHERE d.track_id = t.id AND d.kind = 'derived_from' AND d.status <> 'rejected')
"""
# The best candidate an earlier search kept (library-wide), and open wishlist entries for it.
BACKFILL_CANDIDATES = """
UPDATE missing_original_records m
   SET status = 'candidate', candidate_recording_id = best.recording_id, confidence = best.confidence,
       candidate_provider = best.provider,
       candidate_external_id = (SELECT i.external_id FROM external_recording_identifiers i
                                 WHERE i.recording_id = best.recording_id AND i.provider = best.provider LIMIT 1)
  FROM (SELECT DISTINCT ON (dc.related_track_id) dc.related_track_id, dc.recording_id, dc.confidence,
               dc.providers[1] AS provider
          FROM discovery_candidates dc
         WHERE dc.user_id IS NULL AND dc.section = 'original_recordings' AND dc.related_track_id IS NOT NULL
         ORDER BY dc.related_track_id, dc.confidence DESC NULLS LAST) best
 WHERE best.related_track_id = m.track_id
"""
BACKFILL_WISHLIST = """
UPDATE missing_original_records m
   SET status = CASE WHEN EXISTS (SELECT 1 FROM discovery_wishlist w
                                   WHERE w.related_track_id = m.track_id AND w.origin IN ('original', 'rule')
                                     AND w.status IN ('awaiting_approval', 'queued', 'processing'))
                     THEN 'acquiring' ELSE 'wishlisted' END
 WHERE EXISTS (SELECT 1 FROM discovery_wishlist w
                WHERE w.related_track_id = m.track_id AND w.origin IN ('original', 'rule')
                  AND w.status NOT IN ('added', 'dismissed'))
"""


def upgrade() -> None:
    op.create_table(
        "missing_original_records",
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="missing", nullable=False),
        sa.Column("original_title", sa.String(length=500), nullable=True),
        sa.Column("original_artist", sa.String(length=500), nullable=True),
        sa.Column("identity_source", sa.String(length=16), nullable=True),
        sa.Column("musicbrainz_recording_id", sa.Uuid(), nullable=True),
        sa.Column("musicbrainz_work_id", sa.Uuid(), nullable=True),
        sa.Column("composition_id", sa.Uuid(), nullable=True),
        sa.Column("candidate_recording_id", sa.Uuid(), nullable=True),
        sa.Column("candidate_provider", sa.String(length=24), nullable=True),
        sa.Column("candidate_external_id", sa.String(length=200), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),  # fmt: skip
        sa.Column("earliest", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("best_known", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("direct_source", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("original_track_id", sa.Uuid(), nullable=True),
        sa.Column("confirmed_by_id", sa.Uuid(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ignored_by_id", sa.Uuid(), nullable=True),
        sa.Column("ignored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_searched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(STATUSES, name=op.f("ck_missing_original_records_status")),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], name=op.f("fk_missing_original_records_track_id_tracks"),
                                ondelete="CASCADE"),  # fmt: skip
        sa.ForeignKeyConstraint(["composition_id"], ["compositions.id"],
                                name=op.f("fk_missing_original_records_composition_id_compositions"),
                                ondelete="SET NULL"),  # fmt: skip
        sa.ForeignKeyConstraint(["candidate_recording_id"], ["external_recordings.id"],
                                name=op.f("fk_missing_original_records_candidate_recording_id_external_recordings"),
                                ondelete="SET NULL"),  # fmt: skip
        sa.ForeignKeyConstraint(["original_track_id"], ["tracks.id"],
                                name=op.f("fk_missing_original_records_original_track_id_tracks"),
                                ondelete="SET NULL"),  # fmt: skip
        sa.ForeignKeyConstraint(["confirmed_by_id"], ["users.id"],
                                name=op.f("fk_missing_original_records_confirmed_by_id_users"),
                                ondelete="SET NULL"),  # fmt: skip
        sa.ForeignKeyConstraint(["ignored_by_id"], ["users.id"],
                                name=op.f("fk_missing_original_records_ignored_by_id_users"),
                                ondelete="SET NULL"),  # fmt: skip
        sa.PrimaryKeyConstraint("track_id", name=op.f("pk_missing_original_records")),
    )
    op.create_index(
        "ix_missing_original_records_search", "missing_original_records", ["status", "last_searched_at"]
    )

    op.create_table(
        "original_candidate_rejections",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("recording_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("decided_by_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"],
                                name=op.f("fk_original_candidate_rejections_track_id_tracks"), ondelete="CASCADE"),  # fmt: skip
        sa.ForeignKeyConstraint(["recording_id"], ["external_recordings.id"],
                                name=op.f("fk_original_candidate_rejections_recording_id_external_recordings"),
                                ondelete="CASCADE"),  # fmt: skip
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                name=op.f("fk_original_candidate_rejections_user_id_users"), ondelete="CASCADE"),  # fmt: skip
        sa.ForeignKeyConstraint(["decided_by_id"], ["users.id"],
                                name=op.f("fk_original_candidate_rejections_decided_by_id_users"),
                                ondelete="SET NULL"),  # fmt: skip
        sa.PrimaryKeyConstraint("id", name=op.f("pk_original_candidate_rejections")),
    )
    op.create_index(
        "uq_original_candidate_rejections",
        "original_candidate_rejections",
        ["track_id", "recording_id", "user_id"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )

    op.add_column(
        "user_discovery_preferences",
        sa.Column("auto_per_week", sa.SmallInteger(), server_default="20", nullable=False),
    )
    op.add_column(
        "user_discovery_preferences",
        sa.Column("reverse_acquire", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "user_discovery_preferences",
        sa.Column("original_chosen", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    # People who changed their original modes chose them; everyone else follows the administrator's defaults.
    op.execute(
        "UPDATE user_discovery_preferences SET original_chosen = true "
        "WHERE original_mode <> 'suggest' OR original_overrides <> '{}'::jsonb"
    )
    # Existing weekly limits stay at least what a week of the daily limit allowed (capped at the column's range).
    op.execute("UPDATE user_discovery_preferences SET auto_per_week = LEAST(GREATEST(auto_per_day * 7, 20), 350)")

    op.execute(BACKFILL)
    op.execute(BACKFILL_CANDIDATES)
    op.execute(BACKFILL_WISHLIST)


def downgrade() -> None:
    op.drop_column("user_discovery_preferences", "original_chosen")
    op.drop_column("user_discovery_preferences", "reverse_acquire")
    op.drop_column("user_discovery_preferences", "auto_per_week")
    op.drop_index("uq_original_candidate_rejections", table_name="original_candidate_rejections")
    op.drop_table("original_candidate_rejections")
    op.drop_index("ix_missing_original_records_search", table_name="missing_original_records")
    op.drop_table("missing_original_records")
