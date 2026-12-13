"""timemachine (Phase 41, Sonara Time Machine): rollups of listening history (``timemachine_days``,
``timemachine_months``) with their state and dirty months, Time Machine jobs, results of analysis (listening eras and
their analyses, milestones, forgotten favorites, comparison caches), historical mixes with snapshots and entries,
approved substitutions, life chapters, memories with their references and images, exclusions, in-instance shares and
the notification ledger. ``rewind_reports`` gains the kind ``custom`` and a ``label`` for saved historical Rewinds;
``favorites`` gains ``date_known``.

Backfill: a favorite a Migration job created (journal ``target_table='favorites'``, ``op='created'``, ``target_id``
``<user id>:<entity type>:<entity id>``) whose ``created_at`` falls inside that job's run (from its start, or creation
when it never started, minus a minute, to its end, or now while it runs, plus a minute) got the import's clock because
the source gave no date: ``date_known`` becomes false. Dated imports carry an older source date and stay true.

The downgrade drops the new tables and columns and deletes ``custom`` Rewind reports first so the old CHECK holds.

Revision ID: 0089
Revises: 0088
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0089"
down_revision: str | None = "0088"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "timemachine_comparisons",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column(
            "result",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_timemachine_comparisons_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_comparisons")),
        sa.UniqueConstraint("user_id", "cache_key", name="uq_timemachine_comparisons_user_key"),
    )
    op.create_index(
        "ix_timemachine_comparisons_expires", "timemachine_comparisons", ["expires_at"], unique=False
    )
    op.create_table(
        "timemachine_days",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("source_key", sa.String(length=40), nullable=False),
        sa.Column("events", sa.Integer(), server_default="0", nullable=False),
        sa.Column("plays", sa.Integer(), server_default="0", nullable=False),
        sa.Column("listened_ms", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("unknown_duration", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped", sa.Integer(), server_default="0", nullable=False),
        sa.Column("day_precision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("minute_precision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("unmatched", sa.Integer(), server_default="0", nullable=False),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_days_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "day", "source_key", name=op.f("pk_timemachine_days")),
    )
    op.create_table(
        "timemachine_dirty",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("marked_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_dirty_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "month", name=op.f("pk_timemachine_dirty")),
    )
    op.create_table(
        "timemachine_era_analyses",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("algorithm_version", sa.Integer(), nullable=False),
        sa.Column("data_version", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "result",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_timemachine_era_analyses_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_era_analyses")),
    )
    op.create_index(
        "ix_timemachine_era_analyses_user",
        "timemachine_era_analyses",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "timemachine_exclusions",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("ref_id", sa.UUID(), nullable=True),
        sa.Column("ref_key", sa.String(length=120), nullable=True),
        sa.Column("range_start", sa.Date(), nullable=True),
        sa.Column("range_end", sa.Date(), nullable=True),
        sa.Column("reason", sa.String(length=40), server_default="excluded", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(kind = 'range' AND range_start IS NOT NULL AND range_end IS NOT NULL AND range_end >= range_start) OR (kind <> 'range' AND (ref_id IS NOT NULL OR ref_key IS NOT NULL))",
            name=op.f("ck_timemachine_exclusions_target"),
        ),
        sa.CheckConstraint(
            "kind IN ('track', 'artist', 'album', 'recording', 'range')",
            name=op.f("ck_timemachine_exclusions_kind"),
        ),
        sa.CheckConstraint(
            "reason IN ('hidden', 'excluded', 'missing_ignored')",
            name=op.f("ck_timemachine_exclusions_reason"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_timemachine_exclusions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_exclusions")),
    )
    op.create_index(
        "ix_timemachine_exclusions_user", "timemachine_exclusions", ["user_id", "kind"], unique=False
    )
    op.create_table(
        "timemachine_forgotten",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("score", sa.REAL(), server_default="0", nullable=False),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("uncertain", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("uncertain_reason", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=16), server_default="candidate", nullable=False),
        sa.Column("surfaced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rediscovered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("computed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "state IN ('candidate', 'surfaced', 'rediscovered', 'dismissed')",
            name=op.f("ck_timemachine_forgotten_state"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_forgotten_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_forgotten")),
        sa.UniqueConstraint("user_id", "recording_key", name="uq_timemachine_forgotten_user_recording"),
    )
    op.create_index(
        "ix_timemachine_forgotten_user_state",
        "timemachine_forgotten",
        ["user_id", "state", "score"],
        unique=False,
    )
    op.create_table(
        "timemachine_images",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("rel_path", sa.String(length=500), nullable=False),
        sa.Column("mime", sa.String(length=64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_images_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_images")),
    )
    op.create_index(
        "ix_timemachine_images_user", "timemachine_images", ["user_id", "created_at"], unique=False
    )
    op.create_table(
        "timemachine_jobs",
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("job_key", sa.String(length=200), nullable=True),
        sa.Column("origin", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("priority", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("step", sa.String(length=32), nullable=True),
        sa.Column(
            "progress",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "result",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("waiting_for", sa.String(length=32), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('aggregate', 'eras', 'mix', 'forgotten', 'milestones', 'missing', 'rewind', 'daily', 'delete_data')",
            name=op.f("ck_timemachine_jobs_kind"),
        ),
        sa.CheckConstraint(
            "origin IN ('user', 'system', 'flow', 'import')", name=op.f("ck_timemachine_jobs_origin")
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting', 'completed', 'failed', 'cancelled')",
            name=op.f("ck_timemachine_jobs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_timemachine_jobs_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_jobs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_jobs")),
    )
    op.create_index("ix_timemachine_jobs_created", "timemachine_jobs", ["created_at"], unique=False)
    op.create_index(
        "ix_timemachine_jobs_status", "timemachine_jobs", ["status", "next_attempt_at"], unique=False
    )
    op.create_index("ix_timemachine_jobs_user", "timemachine_jobs", ["user_id", "created_at"], unique=False)
    op.create_index(
        "uq_timemachine_jobs_active_key",
        "timemachine_jobs",
        ["job_key"],
        unique=True,
        postgresql_where=sa.text("job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting')"),
    )
    op.create_table(
        "timemachine_ledger",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("subject_key", sa.String(length=120), nullable=False),
        sa.Column("period_key", sa.String(length=32), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_ledger_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_ledger")),
        sa.UniqueConstraint(
            "user_id",
            "kind",
            "subject_key",
            "period_key",
            name="uq_timemachine_ledger_user_kind_subject_period",
        ),
    )
    op.create_index(
        "ix_timemachine_ledger_due",
        "timemachine_ledger",
        ["due_at"],
        unique=False,
        postgresql_where=sa.text("sent_at IS NULL AND due_at IS NOT NULL"),
    )
    op.create_table(
        "timemachine_milestones",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("subject_kind", sa.String(length=16), nullable=False),
        sa.Column("subject_key", sa.String(length=120), nullable=False),
        sa.Column("subject_id", sa.UUID(), nullable=True),
        sa.Column("label", sa.String(length=500), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("precision", sa.String(length=8), server_default="second", nullable=False),
        sa.Column("source_key", sa.String(length=40), nullable=True),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('first_event', 'plays_100', 'plays_1000', 'plays_10000', 'plays_100000', 'first_favorite', 'first_playlist', 'first_artist', 'first_genre', 'top_day', 'longest_session')",
            name=op.f("ck_timemachine_milestones_kind"),
        ),
        sa.CheckConstraint(
            "precision IN ('second', 'minute', 'day')", name=op.f("ck_timemachine_milestones_precision")
        ),
        sa.CheckConstraint(
            "subject_kind IN ('track', 'artist', 'album', 'genre', 'playlist', 'favorite', 'day', 'session', 'total')",
            name=op.f("ck_timemachine_milestones_subject_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_timemachine_milestones_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_milestones")),
        sa.UniqueConstraint(
            "user_id", "kind", "subject_key", name="uq_timemachine_milestones_user_kind_subject"
        ),
    )
    op.create_index(
        "ix_timemachine_milestones_user_occurred",
        "timemachine_milestones",
        ["user_id", "occurred_at"],
        unique=False,
    )
    op.create_table(
        "timemachine_months",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("source_key", sa.String(length=40), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("plays", sa.Integer(), server_default="0", nullable=False),
        sa.Column("events", sa.Integer(), server_default="0", nullable=False),
        sa.Column("listened_ms", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("unknown_duration", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skipped", sa.Integer(), server_default="0", nullable=False),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_months_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint(
            "user_id", "month", "source_key", "recording_key", name=op.f("pk_timemachine_months")
        ),
    )
    op.create_index(
        "ix_timemachine_months_user_recording",
        "timemachine_months",
        ["user_id", "recording_key"],
        unique=False,
    )
    op.create_index(
        "ix_timemachine_months_user_track",
        "timemachine_months",
        ["user_id", "track_id"],
        unique=False,
        postgresql_where=sa.text("track_id IS NOT NULL"),
    )
    op.create_table(
        "timemachine_refs",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("owner_kind", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ref_kind", sa.String(length=16), nullable=False),
        sa.Column("ref_id", sa.UUID(), nullable=True),
        sa.Column("ref_key", sa.String(length=120), nullable=True),
        sa.Column(
            "ref_data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "owner_kind IN ('memory', 'chapter')", name=op.f("ck_timemachine_refs_owner_kind")
        ),
        sa.CheckConstraint(
            "ref_kind IN ('track', 'album', 'artist', 'playlist', 'session', 'era', 'chapter', 'range', 'recording')",
            name=op.f("ck_timemachine_refs_ref_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_refs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_refs")),
    )
    op.create_index(
        "ix_timemachine_refs_owner", "timemachine_refs", ["owner_kind", "owner_id", "position"], unique=False
    )
    op.create_index("ix_timemachine_refs_user", "timemachine_refs", ["user_id"], unique=False)
    op.create_table(
        "timemachine_shares",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("subject_kind", sa.String(length=24), nullable=False),
        sa.Column("subject_id", sa.UUID(), nullable=True),
        sa.Column("recipient_user_id", sa.UUID(), nullable=True),
        sa.Column("recipient_role", sa.String(length=40), nullable=True),
        sa.Column(
            "redactions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "subject_kind IN ('mix_snapshot', 'era', 'memory', 'artist_journey', 'comparison', 'rewind', 'on_this_day')",
            name=op.f("ck_timemachine_shares_subject_kind"),
        ),
        sa.CheckConstraint(
            "(recipient_user_id IS NULL) <> (recipient_role IS NULL)",
            name=op.f("ck_timemachine_shares_recipient"),
        ),
        sa.ForeignKeyConstraint(
            ["recipient_user_id"],
            ["users.id"],
            name=op.f("fk_timemachine_shares_recipient_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_shares_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_shares")),
    )
    op.create_index(
        "ix_timemachine_shares_recipient", "timemachine_shares", ["recipient_user_id"], unique=False
    )
    op.create_index(
        "ix_timemachine_shares_user", "timemachine_shares", ["user_id", "created_at"], unique=False
    )
    op.create_table(
        "timemachine_state",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("tz", sa.String(length=64), server_default="UTC", nullable=False),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("complete_through", sa.Date(), nullable=True),
        sa.Column("data_version", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="empty", nullable=False),
        sa.Column(
            "coverage",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "pauses",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("last_built_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_daily_on", sa.Date(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('empty', 'building', 'ready')", name=op.f("ck_timemachine_state_status")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_state_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_timemachine_state")),
    )
    op.create_table(
        "timemachine_chapters",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("start_day", sa.Date(), nullable=False),
        sa.Column("end_day", sa.Date(), nullable=True),
        sa.Column("start_precision", sa.String(length=8), server_default="day", nullable=False),
        sa.Column("end_precision", sa.String(length=8), nullable=True),
        sa.Column("image_id", sa.UUID(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "tags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "end_precision IS NULL OR end_precision IN ('day', 'month', 'year')",
            name=op.f("ck_timemachine_chapters_end_precision"),
        ),
        sa.CheckConstraint(
            "start_precision IN ('day', 'month', 'year')",
            name=op.f("ck_timemachine_chapters_start_precision"),
        ),
        sa.CheckConstraint(
            "end_day IS NULL OR end_day >= start_day", name=op.f("ck_timemachine_chapters_days")
        ),
        sa.ForeignKeyConstraint(
            ["image_id"],
            ["timemachine_images.id"],
            name=op.f("fk_timemachine_chapters_image_id_timemachine_images"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_chapters_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_chapters")),
    )
    op.create_index(
        "ix_timemachine_chapters_user_start", "timemachine_chapters", ["user_id", "start_day"], unique=False
    )
    op.create_table(
        "timemachine_eras",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("start_day", sa.Date(), nullable=False),
        sa.Column("end_day", sa.Date(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("origin", sa.String(length=16), server_default="detected", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="proposed", nullable=False),
        sa.Column("user_edited", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "signals",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("analysis_id", sa.UUID(), nullable=True),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("origin IN ('detected', 'user')", name=op.f("ck_timemachine_eras_origin")),
        sa.CheckConstraint(
            "status IN ('proposed', 'accepted', 'hidden')", name=op.f("ck_timemachine_eras_status")
        ),
        sa.CheckConstraint("end_day >= start_day", name=op.f("ck_timemachine_eras_days")),
        sa.ForeignKeyConstraint(
            ["analysis_id"],
            ["timemachine_era_analyses.id"],
            name=op.f("fk_timemachine_eras_analysis_id_timemachine_era_analyses"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_eras_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_eras")),
    )
    op.create_index(
        "ix_timemachine_eras_user_start", "timemachine_eras", ["user_id", "start_day"], unique=False
    )
    op.create_table(
        "timemachine_memories",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("image_id", sa.UUID(), nullable=True),
        sa.Column("date_start", sa.Date(), nullable=True),
        sa.Column("date_end", sa.Date(), nullable=True),
        sa.Column("date_precision", sa.String(length=8), nullable=True),
        sa.Column(
            "tags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'::text[]"), nullable=False
        ),
        sa.Column("remind_on", sa.Date(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "date_precision IS NULL OR date_precision IN ('day', 'month', 'year', 'range')",
            name=op.f("ck_timemachine_memories_date_precision"),
        ),
        sa.CheckConstraint(
            "date_end IS NULL OR date_start IS NULL OR date_end >= date_start",
            name=op.f("ck_timemachine_memories_dates"),
        ),
        sa.ForeignKeyConstraint(
            ["image_id"],
            ["timemachine_images.id"],
            name=op.f("fk_timemachine_memories_image_id_timemachine_images"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_memories_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_memories")),
    )
    op.create_index(
        "ix_timemachine_memories_remind",
        "timemachine_memories",
        ["remind_on"],
        unique=False,
        postgresql_where=sa.text("remind_on IS NOT NULL"),
    )
    op.create_index(
        "ix_timemachine_memories_user_date", "timemachine_memories", ["user_id", "date_start"], unique=False
    )
    op.create_table(
        "timemachine_mixes",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("strategy", sa.String(length=32), nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("seed", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "period",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("origin", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("preset", sa.String(length=40), nullable=True),
        sa.Column("dynamic", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("refresh", sa.String(length=16), nullable=True),
        sa.Column("playlist_id", sa.UUID(), nullable=True),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "origin IN ('user', 'flow', 'preset', 'on_this_day')", name=op.f("ck_timemachine_mixes_origin")
        ),
        sa.CheckConstraint(
            "refresh IS NULL OR refresh IN ('daily', 'weekly', 'monthly')",
            name=op.f("ck_timemachine_mixes_refresh"),
        ),
        sa.CheckConstraint(
            "strategy IN ('most_played', 'most_listened', 'historical_favorites', 'first_discoveries', 'forgotten_favorites', 'representative', 'chronological', 'deep_cuts', 'artist_journey', 'custom', 'on_this_day')",
            name=op.f("ck_timemachine_mixes_strategy"),
        ),
        sa.ForeignKeyConstraint(
            ["playlist_id"],
            ["playlists.id"],
            name=op.f("fk_timemachine_mixes_playlist_id_playlists"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_mixes_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_mixes")),
    )
    op.create_index(
        "ix_timemachine_mixes_playlist",
        "timemachine_mixes",
        ["playlist_id"],
        unique=False,
        postgresql_where=sa.text("playlist_id IS NOT NULL"),
    )
    op.create_index("ix_timemachine_mixes_user", "timemachine_mixes", ["user_id", "created_at"], unique=False)
    op.create_table(
        "timemachine_mix_snapshots",
        sa.Column("mix_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column(
            "generated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("seed", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("data_version", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "coverage",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "counts",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("saved_playlist_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["mix_id"],
            ["timemachine_mixes.id"],
            name=op.f("fk_timemachine_mix_snapshots_mix_id_timemachine_mixes"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["saved_playlist_id"],
            ["playlists.id"],
            name=op.f("fk_timemachine_mix_snapshots_saved_playlist_id_playlists"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_timemachine_mix_snapshots_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_mix_snapshots")),
        sa.UniqueConstraint("mix_id", "number", name="uq_timemachine_mix_snapshots_mix_number"),
    )
    op.create_index(
        "ix_timemachine_mix_snapshots_user",
        "timemachine_mix_snapshots",
        ["user_id", "generated_at"],
        unique=False,
    )
    op.create_table(
        "timemachine_mix_entries",
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("played_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("substitution", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.CheckConstraint(
            "kind IN ('memory', 'owned_then', 'recommendation', 'reference')",
            name=op.f("ck_timemachine_mix_entries_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["timemachine_mix_snapshots.id"],
            name=op.f("fk_timemachine_mix_entries_snapshot_id_timemachine_mix_snapshots"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("snapshot_id", "position", name=op.f("pk_timemachine_mix_entries")),
    )
    op.create_table(
        "timemachine_substitutions",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            name=op.f("fk_timemachine_substitutions_track_id_tracks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_timemachine_substitutions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timemachine_substitutions")),
        sa.UniqueConstraint("user_id", "recording_key", name="uq_timemachine_substitutions_user_recording"),
    )
    op.create_index(
        "ix_timemachine_substitutions_track", "timemachine_substitutions", ["track_id"], unique=False
    )
    op.add_column(
        "favorites", sa.Column("date_known", sa.Boolean(), server_default=sa.text("true"), nullable=False)
    )
    op.execute(
        """
        UPDATE favorites f SET date_known = false
        FROM migration_journal j JOIN migration_jobs mj ON mj.id = j.job_id
        WHERE j.target_table = 'favorites' AND j.op = 'created'
          AND j.target_id = f.user_id::text || ':' || f.entity_type || ':' || f.entity_id::text
          AND f.created_at >= coalesce(mj.started_at, mj.created_at) - interval '1 minute'
          AND f.created_at <= coalesce(mj.finished_at, now()) + interval '1 minute'
        """
    )
    op.add_column("rewind_reports", sa.Column("label", sa.String(length=120), nullable=True))
    op.drop_constraint(op.f("ck_rewind_reports_kind"), "rewind_reports", type_="check")
    op.create_check_constraint(
        op.f("ck_rewind_reports_kind"), "rewind_reports", "kind IN ('week', 'month', 'quarter', 'year', 'custom')"
    )


def downgrade() -> None:
    # What the running feature wrote elsewhere goes with it (older versions don't know these names).
    op.execute("DELETE FROM scheduled_tasks WHERE task_name LIKE 'timemachine.%'")
    op.execute("DELETE FROM system_settings WHERE key = 'timemachine'")
    op.execute("DELETE FROM notifications WHERE category = 'timemachine'")
    op.execute("UPDATE webhooks SET categories = array_remove(categories, 'timemachine')")
    op.execute(
        "UPDATE user_preferences SET muted_notifications = array_remove(muted_notifications, 'timemachine'), "
        "preferences = (preferences - 'timemachine') #- '{history,imported,timemachine}'"
    )
    op.execute("DELETE FROM user_sidebar_items WHERE item_key = 'page:time-machine'")
    op.execute("DELETE FROM rewind_reports WHERE kind = 'custom'")
    op.drop_constraint(op.f("ck_rewind_reports_kind"), "rewind_reports", type_="check")
    op.create_check_constraint(
        op.f("ck_rewind_reports_kind"), "rewind_reports", "kind IN ('week', 'month', 'quarter', 'year')"
    )
    op.drop_column("rewind_reports", "label")
    op.drop_column("favorites", "date_known")
    op.drop_index("ix_timemachine_substitutions_track", table_name="timemachine_substitutions")
    op.drop_table("timemachine_substitutions")
    op.drop_table("timemachine_mix_entries")
    op.drop_index("ix_timemachine_mix_snapshots_user", table_name="timemachine_mix_snapshots")
    op.drop_table("timemachine_mix_snapshots")
    op.drop_index("ix_timemachine_mixes_user", table_name="timemachine_mixes")
    op.drop_index(
        "ix_timemachine_mixes_playlist",
        table_name="timemachine_mixes",
        postgresql_where=sa.text("playlist_id IS NOT NULL"),
    )
    op.drop_table("timemachine_mixes")
    op.drop_index("ix_timemachine_memories_user_date", table_name="timemachine_memories")
    op.drop_index(
        "ix_timemachine_memories_remind",
        table_name="timemachine_memories",
        postgresql_where=sa.text("remind_on IS NOT NULL"),
    )
    op.drop_table("timemachine_memories")
    op.drop_index("ix_timemachine_eras_user_start", table_name="timemachine_eras")
    op.drop_table("timemachine_eras")
    op.drop_index("ix_timemachine_chapters_user_start", table_name="timemachine_chapters")
    op.drop_table("timemachine_chapters")
    op.drop_table("timemachine_state")
    op.drop_index("ix_timemachine_shares_user", table_name="timemachine_shares")
    op.drop_index("ix_timemachine_shares_recipient", table_name="timemachine_shares")
    op.drop_table("timemachine_shares")
    op.drop_index("ix_timemachine_refs_user", table_name="timemachine_refs")
    op.drop_index("ix_timemachine_refs_owner", table_name="timemachine_refs")
    op.drop_table("timemachine_refs")
    op.drop_index(
        "ix_timemachine_months_user_track",
        table_name="timemachine_months",
        postgresql_where=sa.text("track_id IS NOT NULL"),
    )
    op.drop_index("ix_timemachine_months_user_recording", table_name="timemachine_months")
    op.drop_table("timemachine_months")
    op.drop_index("ix_timemachine_milestones_user_occurred", table_name="timemachine_milestones")
    op.drop_table("timemachine_milestones")
    op.drop_index(
        "ix_timemachine_ledger_due",
        table_name="timemachine_ledger",
        postgresql_where=sa.text("sent_at IS NULL AND due_at IS NOT NULL"),
    )
    op.drop_table("timemachine_ledger")
    op.drop_index(
        "uq_timemachine_jobs_active_key",
        table_name="timemachine_jobs",
        postgresql_where=sa.text("job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting')"),
    )
    op.drop_index("ix_timemachine_jobs_user", table_name="timemachine_jobs")
    op.drop_index("ix_timemachine_jobs_status", table_name="timemachine_jobs")
    op.drop_index("ix_timemachine_jobs_created", table_name="timemachine_jobs")
    op.drop_table("timemachine_jobs")
    op.drop_index("ix_timemachine_images_user", table_name="timemachine_images")
    op.drop_table("timemachine_images")
    op.drop_index("ix_timemachine_forgotten_user_state", table_name="timemachine_forgotten")
    op.drop_table("timemachine_forgotten")
    op.drop_index("ix_timemachine_exclusions_user", table_name="timemachine_exclusions")
    op.drop_table("timemachine_exclusions")
    op.drop_index("ix_timemachine_era_analyses_user", table_name="timemachine_era_analyses")
    op.drop_table("timemachine_era_analyses")
    op.drop_table("timemachine_dirty")
    op.drop_table("timemachine_days")
    op.drop_index("ix_timemachine_comparisons_expires", table_name="timemachine_comparisons")
    op.drop_table("timemachine_comparisons")
