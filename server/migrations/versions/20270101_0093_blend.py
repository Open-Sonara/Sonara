"""blend (Phase 42, Sonara Blend, spec §57): Blends, participants, guests, invitations, consent records, taste profiles,
playlist snapshots with entries, curation, suggestions, feedback, exclusions, notes, discoveries, compatibility over
time, influence, the ledger, recaps, challenges, linked collections and jobs; the windows of private listening sessions

* Twenty-two new ``blend*`` tables and ``private_sessions`` (docs/DATABASE.md "Blend"). ``blends.current_snapshot_id``
  has no foreign key (snapshots already point at their Blend).
* ``playlists.kind`` allows ``blend``: a participant's own kept copy of a Blend's playlist.
* ``user_sidebar_items.folder_id``: the sidebar folder a Blend was put in (null for every existing row).
* ``listening_events``: a partial index on ``(context_id, started_at)`` for plays started from a Blend.
* ``collections.origin`` and ``monitoring_targets.origin`` (one vocabulary) and ``collection_requirements.source`` allow
  ``blend``; ``vault_recycle_bin.entity_type`` allows ``blend``; ``vault_deletion_records.kind`` allows
  ``blend_membership`` and ``blend_data``.
* ``blend.use`` goes to admin, library_manager and user. Custom roles don't get it.

Private sessions from before this migration left no record, so nothing is backfilled.

The downgrade drops all of it. What the running feature wrote elsewhere goes first so the old checks hold: kept
playlists become ordinary ones, collections and requirements made for a Blend stay as the person's own, bin entries and
deletion records of Blends are deleted.

Revision ID: 0093
Revises: 0092
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0093"
down_revision: str | None = "0092"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Frozen copies (sonara/services/permissions.py and the models at this revision). The Blend tables' vocabularies are
# written out in their CHECK constraints below.
PERMISSION = ("blend.use", "Create and run Blends and invite people to them (Sonara Blend).")
PERMISSION_ROLES = ("admin", "library_manager", "user")
OLD_PLAYLIST_KINDS = ("custom", "smart", "imported", "source_managed", "snapshot")
OLD_ORIGINS = ("user", "template", "import", "registry", "flow", "module", "enrollment", "migration")
OLD_REQUIREMENT_SOURCES = ("catalog", "user", "rule", "import", "module", "flow", "migration")
OLD_BIN_ENTITIES = ("track", "album", "artist", "audio_file", "playlist", "playlist_folder", "collection",
                    "collection_profile", "quality_profile", "flow_workflow", "tag", "genre", "followed_artist",
                    "source_subscription")  # fmt: skip
OLD_DELETION_KINDS = ("user", "listening_history", "watch_data", "entity_purge", "track_purge", "file_purge",
                      "timemachine_data")  # fmt: skip
NEW_TABLES = (
    "blend_collections",
    "blend_guests",
    "blend_challenge_plays",
    "blend_suggestions",
    "blend_notes",
    "blend_invitations",
    "blend_influence",
    "blend_feedback",
    "blend_exclusions",
    "blend_entries",
    "blend_curated",
    "blend_compatibility",
    "blend_challenges",
    "blend_snapshots",
    "blend_recaps",
    "blend_members",
    "blend_ledger",
    "blend_jobs",
    "blend_discoveries",
    "blends",
    "private_sessions",
    "blend_taste_profiles",
    "blend_consents",
)  # in the order they can be dropped
# (table, column = constraint name, old values, what is new)
WIDENED = (
    ("playlists", "kind", OLD_PLAYLIST_KINDS, ("blend",)),
    ("collections", "origin", OLD_ORIGINS, ("blend",)),
    ("monitoring_targets", "origin", OLD_ORIGINS, ("blend",)),
    ("collection_requirements", "source", OLD_REQUIREMENT_SOURCES, ("blend",)),
    ("vault_recycle_bin", "entity_type", OLD_BIN_ENTITIES, ("blend",)),
    ("vault_deletion_records", "kind", OLD_DELETION_KINDS, ("blend_membership", "blend_data")),
)


def _swap_check(table: str, column: str, values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{column}"), table, type_="check")
    op.create_check_constraint(
        op.f(f"ck_{table}_{column}"), table, f"{column} IN ({', '.join(repr(v) for v in values)})"
    )


def upgrade() -> None:
    permissions = sa.table("permissions", sa.column("code", sa.String), sa.column("description", sa.Text))
    code, description = PERMISSION
    op.bulk_insert(permissions, [{"code": code, "description": description}])
    for role in PERMISSION_ROLES:
        op.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_code) SELECT id, :code FROM roles "
                "WHERE code = :role ON CONFLICT DO NOTHING"
            ).bindparams(code=code, role=role)
        )
    for table, column, old, new in WIDENED:
        _swap_check(table, column, (*old, *new))

    op.create_table(
        "blend_consents",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("blend_name", sa.String(length=200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column(
            "sharing",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("given_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_blend_consents_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_consents")),
    )
    op.create_index(
        "ix_blend_consents_user", "blend_consents", ["user_id", "blend_id", "given_at"], unique=False
    )
    op.create_table(
        "blend_taste_profiles",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("since", sa.Date(), nullable=True),
        sa.Column("with_private", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("cache_key", sa.String(length=64), server_default="", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="building", nullable=False),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("confidence", sa.REAL(), server_default="0", nullable=False),
        sa.Column("plays", sa.Integer(), server_default="0", nullable=False),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stale_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "status IN ('building', 'ready', 'failed')", name=op.f("ck_blend_taste_profiles_status")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_blend_taste_profiles_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_taste_profiles")),
    )
    op.create_index(
        "ix_blend_taste_profiles_stale",
        "blend_taste_profiles",
        ["stale_since"],
        unique=False,
        postgresql_where=sa.text("stale_since IS NOT NULL"),
    )
    op.create_index(
        "uq_blend_taste_profiles_variant",
        "blend_taste_profiles",
        ["user_id", "since", "with_private"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_table(
        "private_sessions",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint("ends_at >= started_at", name=op.f("ck_private_sessions_window")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_private_sessions_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_private_sessions")),
    )
    op.create_index(
        "ix_private_sessions_user_started", "private_sessions", ["user_id", "started_at"], unique=False
    )
    op.create_table(
        "blends",
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("mode", sa.String(length=32), server_default="balanced", nullable=False),
        sa.Column("weighting", sa.String(length=32), server_default="equal", nullable=False),
        sa.Column(
            "rules",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "permissions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "voting",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "refresh",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "sharing_request",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "library",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("timezone", sa.String(length=64), server_default="UTC", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("allow_guests", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("artwork_id", sa.UUID(), nullable=True),
        sa.Column(
            "artwork",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("generation_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("consent_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("dirty_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "dirty_reasons",
            postgresql.ARRAY(sa.String(length=16)),
            server_default=sa.text("'{}'::character varying[]"),
            nullable=False,
        ),
        sa.Column("next_refresh_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("current_snapshot_id", sa.UUID(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "mode IN ('maximum_compatibility', 'balanced', 'discovery', 'comfort', 'equal_representation', 'experimental', 'nostalgia', 'custom')",
            name=op.f("ck_blends_mode"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'archived', 'expired')", name=op.f("ck_blends_status")
        ),
        sa.CheckConstraint(
            "type IN ('duo', 'group', 'family', 'party', 'discovery', 'throwback', 'genre', 'temporary', 'custom')",
            name=op.f("ck_blends_type"),
        ),
        sa.CheckConstraint(
            "weighting IN ('equal', 'compatibility_first', 'listening_history', 'round_robin', 'host_priority', 'least_represented', 'custom')",
            name=op.f("ck_blends_weighting"),
        ),
        sa.ForeignKeyConstraint(
            ["artwork_id"], ["artwork.id"], name=op.f("fk_blends_artwork_id_artwork"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], name=op.f("fk_blends_created_by_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blends")),
    )
    op.create_index("ix_blends_created_by", "blends", ["created_by_id"], unique=False)
    op.create_index(
        "ix_blends_expires",
        "blends",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("expires_at IS NOT NULL"),
    )
    op.create_index(
        "ix_blends_next_refresh",
        "blends",
        ["next_refresh_at"],
        unique=False,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "blend_discoveries",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=32), server_default="library", nullable=False),
        sa.Column("reason", sa.String(length=32), server_default="discovery", nullable=False),
        sa.Column(
            "sources",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("score", sa.REAL(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="new", nullable=False),
        sa.Column(
            "first_shown_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("resolved_track_id", sa.UUID(), nullable=True),
        sa.Column("everyone_liked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "reason IN ('shared_favorite', 'member_favorite', 'member_habits', 'recently_enjoyed', 'forgotten_favorite', 'nostalgia', 'similar_artist', 'related_recording', 'bridge', 'discovery', 'exploration', 'curated', 'pinned', 'suggested', 'module')",
            name=op.f("ck_blend_discoveries_reason"),
        ),
        sa.CheckConstraint(
            "status IN ('new', 'added', 'requested', 'available', 'rejected')",
            name=op.f("ck_blend_discoveries_status"),
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_discoveries_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_discoveries")),
    )
    op.create_index(
        "ix_blend_discoveries_status", "blend_discoveries", ["blend_id", "status", "score"], unique=False
    )
    op.create_index(
        "ix_blend_discoveries_waiting",
        "blend_discoveries",
        ["external_recording_id"],
        unique=False,
        postgresql_where=sa.text("resolved_track_id IS NULL AND external_recording_id IS NOT NULL"),
    )
    op.create_index(
        "uq_blend_discoveries_recording", "blend_discoveries", ["blend_id", "recording_key"], unique=True
    )
    op.create_table(
        "blend_jobs",
        sa.Column("blend_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=24), nullable=False),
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
        sa.Column("generation_version", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("waiting_for", sa.String(length=32), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("requested_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('profile', 'compatibility', 'generate', 'discover', 'reconstruct', 'recap', 'influence', 'artwork', 'member_cleanup')",
            name=op.f("ck_blend_jobs_kind"),
        ),
        sa.CheckConstraint("origin IN ('user', 'system', 'flow')", name=op.f("ck_blend_jobs_origin")),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting', 'completed', 'failed', 'cancelled', 'superseded')",
            name=op.f("ck_blend_jobs_status"),
        ),
        sa.CheckConstraint("blend_id IS NOT NULL OR user_id IS NOT NULL", name=op.f("ck_blend_jobs_subject")),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_jobs_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_id"],
            ["users.id"],
            name=op.f("fk_blend_jobs_requested_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_blend_jobs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_jobs")),
    )
    op.create_index("ix_blend_jobs_blend", "blend_jobs", ["blend_id", "created_at"], unique=False)
    op.create_index("ix_blend_jobs_created", "blend_jobs", ["created_at"], unique=False)
    op.create_index("ix_blend_jobs_status", "blend_jobs", ["status", "next_attempt_at"], unique=False)
    op.create_index("ix_blend_jobs_user", "blend_jobs", ["user_id", "created_at"], unique=False)
    op.create_index(
        "uq_blend_jobs_active_key",
        "blend_jobs",
        ["job_key"],
        unique=True,
        postgresql_where=sa.text("job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting')"),
    )
    op.create_table(
        "blend_ledger",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("subject_key", sa.String(length=120), server_default="", nullable=False),
        sa.Column("period_key", sa.String(length=32), server_default="", nullable=False),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_ledger_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_ledger")),
    )
    op.create_index("ix_blend_ledger_created", "blend_ledger", ["blend_id", "created_at"], unique=False)
    op.create_index(
        "uq_blend_ledger_once", "blend_ledger", ["blend_id", "kind", "subject_key", "period_key"], unique=True
    )
    op.create_table(
        "blend_members",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("role", sa.String(length=16), server_default="participant", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("weight", sa.REAL(), nullable=True),
        sa.Column(
            "sharing",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("anonymous", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("history_from", sa.Date(), nullable=True),
        sa.Column("consent_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("consented_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "notify",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("keep_playlist", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("playlist_id", sa.UUID(), nullable=True),
        sa.Column("color", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("joined_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint("(kind = 'guest') = (role = 'guest')", name=op.f("ck_blend_members_guest_role")),
        sa.CheckConstraint("kind <> 'guest' OR user_id IS NULL", name=op.f("ck_blend_members_guest_user")),
        sa.CheckConstraint("kind IN ('user', 'guest')", name=op.f("ck_blend_members_kind")),
        sa.CheckConstraint(
            "role IN ('owner', 'administrator', 'curator', 'participant', 'viewer', 'guest')",
            name=op.f("ck_blend_members_role"),
        ),
        sa.CheckConstraint("status IN ('active', 'left', 'removed')", name=op.f("ck_blend_members_status")),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_members_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["playlist_id"],
            ["playlists.id"],
            name=op.f("fk_blend_members_playlist_id_playlists"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_blend_members_user_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_members")),
    )
    op.create_index(
        "ix_blend_members_playlist",
        "blend_members",
        ["playlist_id"],
        unique=False,
        postgresql_where=sa.text("playlist_id IS NOT NULL"),
    )
    op.create_index("ix_blend_members_user", "blend_members", ["user_id", "status"], unique=False)
    op.create_index(
        "uq_blend_members_active_user",
        "blend_members",
        ["blend_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "uq_blend_members_owner",
        "blend_members",
        ["blend_id"],
        unique=True,
        postgresql_where=sa.text("role = 'owner' AND status = 'active'"),
    )
    op.create_table(
        "blend_recaps",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("finalized", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "generated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint("kind IN ('month', 'year', 'lifetime')", name=op.f("ck_blend_recaps_kind")),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_recaps_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_recaps")),
    )
    op.create_index("uq_blend_recaps_period", "blend_recaps", ["blend_id", "kind", "period_key"], unique=True)
    op.create_table(
        "blend_snapshots",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), server_default="generated", nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("trigger", sa.String(length=16), server_default="manual", nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("seed", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "participants",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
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
        sa.Column(
            "warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("period", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("current_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("keep", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('generated', 'saved', 'reconstructed')", name=op.f("ck_blend_snapshots_kind")
        ),
        sa.CheckConstraint(
            "trigger IN ('created', 'schedule', 'join', 'leave', 'taste', 'new_music', 'manual', 'flow', 'rules', 'feedback', 'retry')",
            name=op.f("ck_blend_snapshots_trigger"),
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_snapshots_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_snapshots")),
    )
    op.create_index(
        "ix_blend_snapshots_current", "blend_snapshots", ["blend_id", "current_from"], unique=False
    )
    op.create_index("uq_blend_snapshots_number", "blend_snapshots", ["blend_id", "number"], unique=True)
    op.create_table(
        "blend_challenges",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("created_by_member_id", sa.UUID(), nullable=True),
        sa.Column(
            "subject_ids", postgresql.ARRAY(sa.UUID()), server_default=sa.text("'{}'::uuid[]"), nullable=False
        ),
        sa.Column(
            "questions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("closes_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('who_added', 'who_plays_most', 'shared_favorite', 'original_recording', 'guess_song', 'predict_like', 'like_together', 'explore_genre')",
            name=op.f("ck_blend_challenges_kind"),
        ),
        sa.CheckConstraint("status IN ('open', 'closed')", name=op.f("ck_blend_challenges_status")),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_challenges_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by_member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_challenges_created_by_member_id_blend_members"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_challenges")),
    )
    op.create_index(
        "ix_blend_challenges_blend", "blend_challenges", ["blend_id", "status", "created_at"], unique=False
    )
    op.create_table(
        "blend_compatibility",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("member_a", sa.UUID(), nullable=True),
        sa.Column("member_b", sa.UUID(), nullable=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("score", sa.REAL(), nullable=True),
        sa.Column(
            "categories",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "basis",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(member_a IS NULL AND member_b IS NULL) OR (member_a IS NOT NULL AND member_b IS NOT NULL AND member_a < member_b)",
            name=op.f("ck_blend_compatibility_pair"),
        ),
        sa.CheckConstraint(
            "score IS NULL OR (score >= 0 AND score <= 100)", name=op.f("ck_blend_compatibility_score")
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"],
            ["blends.id"],
            name=op.f("fk_blend_compatibility_blend_id_blends"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["member_a"],
            ["blend_members.id"],
            name=op.f("fk_blend_compatibility_member_a_blend_members"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["member_b"],
            ["blend_members.id"],
            name=op.f("fk_blend_compatibility_member_b_blend_members"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_compatibility")),
    )
    op.create_index("ix_blend_compatibility_member_a", "blend_compatibility", ["member_a"], unique=False)
    op.create_index("ix_blend_compatibility_member_b", "blend_compatibility", ["member_b"], unique=False)
    op.create_index(
        "uq_blend_compatibility_day",
        "blend_compatibility",
        ["blend_id", "member_a", "member_b", "day"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_table(
        "blend_curated",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("position", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("member_id", sa.UUID(), nullable=True),
        sa.Column("hide_name", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('added', 'pinned')", name=op.f("ck_blend_curated_kind")),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_curated_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_curated_member_id_blend_members"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_curated")),
    )
    op.create_index("ix_blend_curated_member", "blend_curated", ["member_id"], unique=False)
    op.create_index("uq_blend_curated_recording", "blend_curated", ["blend_id", "recording_key"], unique=True)
    op.create_table(
        "blend_entries",
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(length=16), server_default="generated", nullable=False),
        sa.Column("pinned", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column(
            "sources",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "first_added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "reason IN ('shared_favorite', 'member_favorite', 'member_habits', 'recently_enjoyed', 'forgotten_favorite', 'nostalgia', 'similar_artist', 'related_recording', 'bridge', 'discovery', 'exploration', 'curated', 'pinned', 'suggested', 'module')",
            name=op.f("ck_blend_entries_reason"),
        ),
        sa.CheckConstraint("section IN ('curated', 'generated')", name=op.f("ck_blend_entries_section")),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["blend_snapshots.id"],
            name=op.f("fk_blend_entries_snapshot_id_blend_snapshots"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_entries")),
    )
    op.create_index("ix_blend_entries_recording", "blend_entries", ["recording_key"], unique=False)
    op.create_index("ix_blend_entries_snapshot", "blend_entries", ["snapshot_id", "position"], unique=False)
    op.create_index(
        "ix_blend_entries_track",
        "blend_entries",
        ["track_id"],
        unique=False,
        postgresql_where=sa.text("track_id IS NOT NULL"),
    )
    op.create_table(
        "blend_exclusions",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("member_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("ref_id", sa.UUID(), nullable=True),
        sa.Column("ref_key", sa.String(length=120), nullable=False),
        sa.Column("label", sa.String(length=300), nullable=True),
        sa.Column("until", sa.Date(), nullable=True),
        sa.Column("anonymous", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('recording', 'work', 'artist', 'genre', 'language', 'version_type', 'explicit')",
            name=op.f("ck_blend_exclusions_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_exclusions_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_exclusions_member_id_blend_members"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_exclusions")),
    )
    op.create_index("ix_blend_exclusions_member", "blend_exclusions", ["member_id"], unique=False)
    op.create_index(
        "ix_blend_exclusions_until",
        "blend_exclusions",
        ["until"],
        unique=False,
        postgresql_where=sa.text("until IS NOT NULL"),
    )
    op.create_index(
        "uq_blend_exclusions_subject",
        "blend_exclusions",
        ["blend_id", "member_id", "kind", "ref_key"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    op.create_table(
        "blend_feedback",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("member_id", sa.UUID(), nullable=False),
        sa.Column("aspect", sa.String(length=16), nullable=False),
        sa.Column("value", sa.String(length=16), nullable=False),
        sa.Column("anonymous", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(aspect = 'reaction' AND value IN ('like', 'love', 'dislike', 'skip')) OR (aspect = 'steer' AND value IN ('more', 'less')) OR (aspect = 'veto' AND value = 'veto') OR (aspect = 'approval' AND value IN ('approve', 'reject'))",
            name=op.f("ck_blend_feedback_value"),
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_feedback_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_feedback_member_id_blend_members"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_feedback")),
    )
    op.create_index("ix_blend_feedback_member", "blend_feedback", ["member_id"], unique=False)
    op.create_index(
        "ix_blend_feedback_recording", "blend_feedback", ["blend_id", "recording_key"], unique=False
    )
    op.create_index(
        "uq_blend_feedback_member_recording",
        "blend_feedback",
        ["blend_id", "member_id", "recording_key", "aspect"],
        unique=True,
    )
    op.create_table(
        "blend_influence",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("listener_id", sa.UUID(), nullable=False),
        sa.Column(
            "introducer_ids",
            postgresql.ARRAY(sa.UUID()),
            server_default=sa.text("'{}'::uuid[]"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("certainty", sa.String(length=16), nullable=False),
        sa.Column("subject_key", sa.String(length=120), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=True),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("artist_id", sa.UUID(), nullable=True),
        sa.Column("genre_id", sa.UUID(), nullable=True),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "certainty IN ('confirmed', 'inferred')", name=op.f("ck_blend_influence_certainty")
        ),
        sa.CheckConstraint(
            "kind IN ('first_play', 'liked', 'personal_favorite', 'later_play', 'artist_growth', 'genre_growth')",
            name=op.f("ck_blend_influence_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_influence_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["listener_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_influence_listener_id_blend_members"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_influence")),
    )
    op.create_index("ix_blend_influence_listener", "blend_influence", ["listener_id"], unique=False)
    op.create_index(
        "ix_blend_influence_occurred", "blend_influence", ["blend_id", "occurred_on"], unique=False
    )
    op.create_index(
        "uq_blend_influence_subject",
        "blend_influence",
        ["blend_id", "listener_id", "kind", "subject_key"],
        unique=True,
    )
    op.create_table(
        "blend_invitations",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("invited_user_id", sa.UUID(), nullable=True),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=True),
        sa.Column("role", sa.String(length=16), server_default="participant", nullable=False),
        sa.Column("for_guests", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("message", sa.String(length=500), nullable=True),
        sa.Column("created_by_member_id", sa.UUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("max_uses", sa.Integer(), nullable=True),
        sa.Column("uses", sa.Integer(), server_default="0", nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("declined_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("for_guests = (role = 'guest')", name=op.f("ck_blend_invitations_guest_role")),
        sa.CheckConstraint(
            "role IN ('administrator', 'curator', 'participant', 'viewer', 'guest')",
            name=op.f("ck_blend_invitations_role"),
        ),
        sa.CheckConstraint(
            "(invited_user_id IS NULL) <> (token_hash IS NULL)", name=op.f("ck_blend_invitations_target")
        ),
        sa.CheckConstraint(
            "NOT for_guests OR token_hash IS NOT NULL", name=op.f("ck_blend_invitations_guest_link")
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_invitations_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by_member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_invitations_created_by_member_id_blend_members"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["invited_user_id"],
            ["users.id"],
            name=op.f("fk_blend_invitations_invited_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_invitations")),
    )
    op.create_index(
        "ix_blend_invitations_blend", "blend_invitations", ["blend_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_blend_invitations_expires",
        "blend_invitations",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index("ix_blend_invitations_person", "blend_invitations", ["invited_user_id"], unique=False)
    op.create_index(
        "uq_blend_invitations_open_person",
        "blend_invitations",
        ["blend_id", "invited_user_id"],
        unique=True,
        postgresql_where=sa.text(
            "invited_user_id IS NOT NULL AND accepted_at IS NULL AND declined_at IS NULL AND revoked_at IS NULL"
        ),
    )
    op.create_index("uq_blend_invitations_token", "blend_invitations", ["token_hash"], unique=True)
    op.create_table(
        "blend_notes",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("member_id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("text", sa.String(length=1000), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_notes_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_notes_member_id_blend_members"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_notes")),
    )
    op.create_index("ix_blend_notes_member", "blend_notes", ["member_id"], unique=False)
    op.create_index(
        "uq_blend_notes_member_recording",
        "blend_notes",
        ["blend_id", "recording_key", "member_id"],
        unique=True,
    )
    op.create_table(
        "blend_suggestions",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("member_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=16), server_default="track", nullable=False),
        sa.Column("replaces_key", sa.String(length=80), nullable=True),
        sa.Column("note", sa.String(length=1000), nullable=True),
        sa.Column("hide_name", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("closes_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by_member_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('track', 'version')", name=op.f("ck_blend_suggestions_kind")),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'withdrawn', 'expired')",
            name=op.f("ck_blend_suggestions_status"),
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_suggestions_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_suggestions_decided_by_member_id_blend_members"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_suggestions_member_id_blend_members"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_suggestions")),
    )
    op.create_index(
        "ix_blend_suggestions_blend", "blend_suggestions", ["blend_id", "status", "created_at"], unique=False
    )
    op.create_index(
        "ix_blend_suggestions_closes",
        "blend_suggestions",
        ["closes_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index("ix_blend_suggestions_member", "blend_suggestions", ["member_id"], unique=False)
    op.create_index(
        "uq_blend_suggestions_pending",
        "blend_suggestions",
        ["blend_id", "recording_key"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_table(
        "blend_challenge_plays",
        sa.Column("challenge_id", sa.UUID(), nullable=False),
        sa.Column("member_id", sa.UUID(), nullable=False),
        sa.Column(
            "state",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["challenge_id"],
            ["blend_challenges.id"],
            name=op.f("fk_blend_challenge_plays_challenge_id_blend_challenges"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_challenge_plays_member_id_blend_members"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("challenge_id", "member_id", name=op.f("pk_blend_challenge_plays")),
    )
    op.create_index("ix_blend_challenge_plays_member", "blend_challenge_plays", ["member_id"], unique=False)
    op.create_table(
        "blend_guests",
        sa.Column("member_id", sa.UUID(), nullable=False),
        sa.Column("invitation_id", sa.UUID(), nullable=True),
        sa.Column("display_name", sa.String(length=40), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column(
            "taste",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["invitation_id"],
            ["blend_invitations.id"],
            name=op.f("fk_blend_guests_invitation_id_blend_invitations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["member_id"],
            ["blend_members.id"],
            name=op.f("fk_blend_guests_member_id_blend_members"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("member_id", name=op.f("pk_blend_guests")),
    )
    op.create_index(
        "ix_blend_guests_expires",
        "blend_guests",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index("uq_blend_guests_token", "blend_guests", ["token_hash"], unique=True)
    op.create_table(
        "blend_collections",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("collection_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "role IN ('shared_favorites', 'discoveries', 'watchlist', 'albums', 'artists', 'genre', 'archive', 'curated')",
            name=op.f("ck_blend_collections_role"),
        ),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_blend_collections_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["collection_id"],
            ["collections.id"],
            name=op.f("fk_blend_collections_collection_id_collections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("blend_id", "collection_id", name=op.f("pk_blend_collections")),
    )
    op.create_index("ix_blend_collections_collection", "blend_collections", ["collection_id"], unique=False)
    op.create_index(
        "ix_listening_events_blend",
        "listening_events",
        ["context_id", "started_at"],
        unique=False,
        postgresql_where=sa.text("context_type = 'blend'"),
    )
    op.add_column("user_sidebar_items", sa.Column("folder_id", sa.UUID(), nullable=True))
    op.create_index(
        "ix_user_sidebar_items_folder",
        "user_sidebar_items",
        ["folder_id"],
        unique=False,
        postgresql_where=sa.text("folder_id IS NOT NULL"),
    )
    op.create_foreign_key(
        op.f("fk_user_sidebar_items_folder_id_playlist_folders"),
        "user_sidebar_items",
        "playlist_folders",
        ["folder_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    # What the running feature wrote elsewhere goes with it (older versions don't know these names).
    op.execute("DELETE FROM scheduled_tasks WHERE task_name LIKE 'blend.%'")
    op.execute("DELETE FROM system_settings WHERE key = 'blend'")
    op.execute("DELETE FROM notifications WHERE category = 'blend'")
    op.execute("UPDATE webhooks SET categories = array_remove(categories, 'blend')")
    op.execute(
        "UPDATE user_preferences SET muted_notifications = array_remove(muted_notifications, 'blend'), "
        "preferences = preferences - 'blend'"
    )
    for table in ("user_sidebar_items", "user_pinned_collections"):
        op.execute(f"DELETE FROM {table} WHERE item_key = 'page:blends' OR item_key LIKE 'blend:%'")
    op.execute("UPDATE playlists SET kind = 'custom' WHERE kind = 'blend'")
    op.execute("UPDATE collections SET origin = 'user' WHERE origin = 'blend'")
    op.execute("UPDATE monitoring_targets SET origin = 'user' WHERE origin = 'blend'")
    op.execute("UPDATE collection_requirements SET source = 'user' WHERE source = 'blend'")
    op.execute("DELETE FROM vault_recycle_bin WHERE entity_type = 'blend'")
    op.execute("DELETE FROM vault_deletion_records WHERE kind IN ('blend_membership', 'blend_data')")
    for table, column, old, _ in WIDENED:
        _swap_check(table, column, old)

    op.drop_constraint(
        op.f("fk_user_sidebar_items_folder_id_playlist_folders"), "user_sidebar_items", type_="foreignkey"
    )
    op.drop_index("ix_user_sidebar_items_folder", table_name="user_sidebar_items")
    op.drop_column("user_sidebar_items", "folder_id")
    op.drop_index("ix_listening_events_blend", table_name="listening_events")
    for table in NEW_TABLES:
        op.drop_table(table)
    op.execute(
        sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=PERMISSION[0])
    )
    op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=PERMISSION[0]))
