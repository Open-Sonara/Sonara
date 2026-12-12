"""vault (Phase 40, Sonara Vault, spec §55): destinations and keys, policies and assignments, jobs, recovery points,
copies, objects, protected assets, verifications, restores, restore tests, operations, rowgraph snapshots, revisions,
the recycle bin, deletion records, alerts, usage and reports; soft-deleted tracks; the permissions vault.use,
vault.restore and vault.manage

* Twenty new ``vault_*`` tables (docs/DATABASE.md "Vault"). Three pairs refer to each other (jobs and restores, jobs
  and restore tests, operations and recovery points): the job's and the operation's foreign key is added after both
  tables exist.
* ``tracks.deleted_at``/``deleted_by_id``/``deleted_reason``: a track in the recycle bin (null for every existing
  track). ``audio_files.status`` also allows ``trashed``.
* ``metadata_change_sets.operation_id`` (no foreign key) and ``restored_from_id``; ``audio_backups.vault_object_id``
  and ``migration_journal.vault_object_id`` (vault-backed bytes). All nullable, nothing rewritten.
* ``vault.use`` goes to admin, library_manager and user; ``vault.restore`` to admin and library_manager;
  ``vault.manage`` to admin.
* The downgrade drops all of it (and turns ``trashed`` audio files back into ``missing`` first, so the old CHECK holds).

Revision ID: 0083
Revises: 0082
Create Date: 2026-12-30 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0083"
down_revision: str | None = "0082"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies (sonara/services/permissions.py and sonara/models/library.py at this revision). The other
# vocabularies are written out in the CHECK constraints below.
PERMISSIONS = (
    (
        "vault.use",
        "Use your recycle bin and revision history and restore your own playlists, preferences and workflows "
        "(Sonara Vault).",
        ("admin", "library_manager", "user"),
    ),
    (
        "vault.restore",
        "Restore library items (recordings, albums, artists, audio files, metadata) from the recycle bin, revisions "
        "and recovery points, and request library restores.",
        ("admin", "library_manager"),
    ),
    (
        "vault.manage",
        "Manage backup policies, destinations, encryption keys, recovery points, retention, verification, restore "
        "tests, protection rules and permanent deletion (Sonara Vault).",
        ("admin",),
    ),
)
AUDIO_FILE_STATUSES_BEFORE = ("present", "missing", "unreadable", "retired")
AUDIO_FILE_STATUSES = (*AUDIO_FILE_STATUSES_BEFORE, "trashed")


def _swap_audio_file_status(statuses: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_audio_files_status"), "audio_files", type_="check")
    op.create_check_constraint(
        op.f("ck_audio_files_status"), "audio_files", f"status IN ({', '.join(repr(s) for s in statuses)})"
    )


def upgrade() -> None:
    # --- permissions ------------------------------------------------------------------------------------------
    permissions = sa.table("permissions", sa.column("code", sa.String), sa.column("description", sa.Text))
    op.bulk_insert(
        permissions, [{"code": code, "description": description} for code, description, _ in PERMISSIONS]
    )
    for code, _, roles in PERMISSIONS:
        for role in roles:
            op.execute(
                sa.text(
                    "INSERT INTO role_permissions (role_id, permission_code) SELECT id, :code FROM roles "
                    "WHERE code = :role ON CONFLICT DO NOTHING"
                ).bindparams(code=code, role=role)
            )

    # --- tables -----------------------------------------------------------------------------------------------
    op.create_table(
        "vault_alerts",
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("subject_type", sa.String(length=32), server_default="", nullable=False),
        sa.Column("subject_id", sa.String(length=200), server_default="", nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("opened_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column(
            "last_seen_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('backup_failed', 'backup_overdue', 'verification_failed', 'verification_overdue', 'restore_test_failed', 'restore_test_overdue', 'rpo_violated', 'rto_violated', 'destination_unavailable', 'quota_reached', 'chain_invalid', 'key_not_exported', 'unprotected_assets', 'point_expiring', 'protection_blocked')",
            name=op.f("ck_vault_alerts_kind"),
        ),
        sa.CheckConstraint(
            "severity IN ('info', 'warning', 'critical')", name=op.f("ck_vault_alerts_severity")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_alerts")),
    )
    op.create_index("ix_vault_alerts_opened", "vault_alerts", ["opened_at"], unique=False)
    op.create_index(
        "uq_vault_alerts_open",
        "vault_alerts",
        ["kind", "subject_type", "subject_id"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_table(
        "vault_snapshots",
        sa.Column("owner_kind", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=True),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.Text(), nullable=False),
        sa.Column("format", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("rows", sa.Integer(), server_default="0", nullable=False),
        sa.Column("size", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("sha256", sa.LargeBinary(length=32), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("alembic_revision", sa.String(length=32), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "owner_kind IN ('operation', 'recycle_bin', 'revision', 'restore_safety')",
            name=op.f("ck_vault_snapshots_owner_kind"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_snapshots")),
    )
    op.create_index(
        "ix_vault_snapshots_entity", "vault_snapshots", ["entity_type", "entity_id"], unique=False
    )
    op.create_index("ix_vault_snapshots_owner", "vault_snapshots", ["owner_kind", "owner_id"], unique=False)
    op.create_table(
        "vault_deletion_records",
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column(
            "subject",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("mirrored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('user', 'listening_history', 'watch_data', 'entity_purge', 'track_purge', 'file_purge')",
            name=op.f("ck_vault_deletion_records_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_vault_deletion_records_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_deletion_records")),
    )
    op.create_index(
        "ix_vault_deletion_records_created", "vault_deletion_records", ["created_at"], unique=False
    )
    op.create_table(
        "vault_keys",
        sa.Column("key_id", sa.String(length=16), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("recipient", sa.Text(), nullable=False),
        sa.Column("identity_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column(
            "offline_recipients",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("kit_exported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("passphrase_set_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("passphrase_wrapped", sa.LargeBinary(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint("status IN ('active', 'retired')", name=op.f("ck_vault_keys_status")),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_vault_keys_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_keys")),
        sa.UniqueConstraint("key_id", name=op.f("uq_vault_keys_key_id")),
    )
    op.create_table(
        "vault_operations",
        sa.Column("kind", sa.String(length=48), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="protecting", nullable=False),
        sa.Column("requirement", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "affected",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("point_id", sa.UUID(), nullable=True),
        sa.Column(
            "snapshot_ids",
            postgresql.ARRAY(sa.UUID()),
            server_default=sa.text("'{}'::uuid[]"),
            nullable=False,
        ),
        sa.Column(
            "protected_objects",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("override", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('library_root.remove', 'tracks.purge', 'audio_file.purge', 'duplicates.merge', 'inbox.rollback', 'inbox.delete_file', 'compilations.remove_original', 'quality.replace', 'storage.delete_source', 'library.rewrite_tags', 'library.organize', 'metadata.merge', 'metadata.bulk_edit', 'playlist.replace', 'migration.import', 'user.delete', 'flow.replace', 'settings.change', 'db.upgrade', 'collections.cleanup', 'privacy.delete')",
            name=op.f("ck_vault_operations_kind"),
        ),
        sa.CheckConstraint(
            "origin IN ('request', 'task', 'flow', 'migration', 'cli', 'system')",
            name=op.f("ck_vault_operations_origin"),
        ),
        sa.CheckConstraint(
            "requirement IN ('required', 'best_effort', 'off')", name=op.f("ck_vault_operations_requirement")
        ),
        sa.CheckConstraint(
            "status IN ('protecting', 'protected', 'blocked', 'overridden', 'running', 'completed', 'failed', 'rolled_back')",
            name=op.f("ck_vault_operations_status"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name=op.f("fk_vault_operations_actor_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_operations")),
    )
    op.create_index("ix_vault_operations_created", "vault_operations", ["created_at"], unique=False)
    op.create_index("ix_vault_operations_kind", "vault_operations", ["kind", "created_at"], unique=False)
    op.create_table(
        "vault_policies",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("profile_key", sa.String(length=64), nullable=True),
        sa.Column("origin", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("needs_review", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("backup_type", sa.String(length=16), server_default="full", nullable=False),
        sa.Column(
            "categories",
            postgresql.ARRAY(sa.String(length=24)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
        sa.Column("library_root_ids", postgresql.ARRAY(sa.UUID()), nullable=True),
        sa.Column(
            "destination_ids",
            postgresql.ARRAY(sa.UUID()),
            server_default=sa.text("'{}'::uuid[]"),
            nullable=False,
        ),
        sa.Column(
            "schedule",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "full_every",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("encryption_required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("compression", sa.String(length=8), server_default="auto", nullable=False),
        sa.Column(
            "retention",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "verification",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "restore_test",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "limits",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("priority", sa.String(length=16), server_default="normal", nullable=False),
        sa.Column(
            "failure",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "notify",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("rpo_minutes", sa.Integer(), nullable=True),
        sa.Column("rto_minutes", sa.Integer(), nullable=True),
        sa.Column(
            "state",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "backup_type IN ('full', 'incremental', 'differential', 'metadata', 'media', 'configuration')",
            name=op.f("ck_vault_policies_backup_type"),
        ),
        sa.CheckConstraint(
            "compression IN ('auto', 'none', 'gzip')", name=op.f("ck_vault_policies_compression")
        ),
        sa.CheckConstraint(
            "origin IN ('user', 'official', 'template', 'legacy')", name=op.f("ck_vault_policies_origin")
        ),
        sa.CheckConstraint(
            "priority IN ('essential', 'normal', 'low')", name=op.f("ck_vault_policies_priority")
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_vault_policies_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_policies")),
        sa.UniqueConstraint("name", name=op.f("uq_vault_policies_name")),
    )
    op.create_table(
        "vault_reports",
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("origin", sa.String(length=16), server_default="manual", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('backup_summary', 'protection', 'restore_test', 'usage')",
            name=op.f("ck_vault_reports_kind"),
        ),
        sa.CheckConstraint(
            "origin IN ('manual', 'schedule', 'flow', 'system')", name=op.f("ck_vault_reports_origin")
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_vault_reports_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_reports")),
    )
    op.create_index("ix_vault_reports_created", "vault_reports", ["kind", "created_at"], unique=False)
    op.create_table(
        "vault_policy_assignments",
        sa.Column("policy_id", sa.UUID(), nullable=False),
        sa.Column("target_kind", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.String(length=200), nullable=True),
        sa.Column("required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "target_kind IN ('global', 'library', 'collection', 'operation')",
            name=op.f("ck_vault_policy_assignments_target_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["vault_policies.id"],
            name=op.f("fk_vault_policy_assignments_policy_id_vault_policies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_policy_assignments")),
        sa.UniqueConstraint(
            "policy_id",
            "target_kind",
            "target_id",
            name="uq_vault_policy_assignments_target",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        "ix_vault_policy_assignments_target",
        "vault_policy_assignments",
        ["target_kind", "target_id"],
        unique=False,
    )
    op.create_table(
        "vault_recycle_bin",
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.String(length=200), nullable=False),
        sa.Column("label", sa.Text(), server_default="", nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=True),
        sa.Column("deleted_by_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("operation_id", sa.UUID(), nullable=True),
        sa.Column("snapshot_id", sa.UUID(), nullable=True),
        sa.Column(
            "relationships",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "media",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("group_id", sa.UUID(), nullable=True),
        sa.Column("state", sa.String(length=16), server_default="trashed", nullable=False),
        sa.Column("restorable", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("blocker", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "entity_type IN ('track', 'album', 'artist', 'audio_file', 'playlist', 'playlist_folder', 'collection', 'collection_profile', 'quality_profile', 'flow_workflow', 'tag', 'genre', 'followed_artist', 'source_subscription')",
            name=op.f("ck_vault_recycle_bin_entity_type"),
        ),
        sa.CheckConstraint(
            "state IN ('trashed', 'restored', 'purged', 'expired')", name=op.f("ck_vault_recycle_bin_state")
        ),
        sa.ForeignKeyConstraint(
            ["deleted_by_id"],
            ["users.id"],
            name=op.f("fk_vault_recycle_bin_deleted_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["vault_operations.id"],
            name=op.f("fk_vault_recycle_bin_operation_id_vault_operations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("fk_vault_recycle_bin_owner_id_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["vault_snapshots.id"],
            name=op.f("fk_vault_recycle_bin_snapshot_id_vault_snapshots"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_recycle_bin")),
    )
    op.create_index(
        "ix_vault_recycle_bin_entity", "vault_recycle_bin", ["entity_type", "entity_id"], unique=False
    )
    op.create_index("ix_vault_recycle_bin_group", "vault_recycle_bin", ["group_id"], unique=False)
    op.create_index(
        "ix_vault_recycle_bin_owner", "vault_recycle_bin", ["owner_id", "created_at"], unique=False
    )
    op.create_index("ix_vault_recycle_bin_state", "vault_recycle_bin", ["state", "expires_at"], unique=False)
    op.create_table(
        "vault_revisions",
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.String(length=200), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column(
            "state",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("source", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("operation_id", sa.UUID(), nullable=True),
        sa.Column("significant", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "entity_type IN ('playlist', 'smart_playlist', 'playlist_folder', 'flow_workflow', 'settings', 'collection_profile', 'quality_profile', 'storage_rule', 'module_config', 'theme', 'collection')",
            name=op.f("ck_vault_revisions_entity_type"),
        ),
        sa.CheckConstraint(
            "source IN ('user', 'system', 'flow', 'migration', 'restore', 'import')",
            name=op.f("ck_vault_revisions_source"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name=op.f("fk_vault_revisions_actor_id_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["vault_operations.id"],
            name=op.f("fk_vault_revisions_operation_id_vault_operations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("fk_vault_revisions_owner_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_revisions")),
        sa.UniqueConstraint("entity_type", "entity_id", "number", name="uq_vault_revisions_number"),
    )
    op.create_index("ix_vault_revisions_created", "vault_revisions", ["created_at"], unique=False)
    op.create_index("ix_vault_revisions_owner", "vault_revisions", ["owner_id", "created_at"], unique=False)
    op.create_table(
        "vault_destinations",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("storage_location_id", sa.UUID(), nullable=True),
        sa.Column("prefix", sa.Text(), server_default="sonara-vault", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("repository_id", sa.UUID(), nullable=False),
        sa.Column("encryption", sa.String(length=8), server_default="none", nullable=False),
        sa.Column("key_id", sa.UUID(), nullable=True),
        sa.Column("naming_key_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("role_declared", sa.String(length=16), server_default="auto", nullable=False),
        sa.Column(
            "failure_domain",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "capabilities",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("immutable_days", sa.Integer(), nullable=True),
        sa.Column("quota_bytes", sa.BigInteger(), nullable=True),
        sa.Column("health", sa.String(length=16), server_default="unknown", nullable=False),
        sa.Column("last_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("stored_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("object_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(kind = 'builtin' AND storage_location_id IS NULL) OR (kind = 'location' AND storage_location_id IS NOT NULL)",
            name=op.f("ck_vault_destinations_location"),
        ),
        sa.CheckConstraint(
            "encryption = 'none' OR naming_key_encrypted IS NOT NULL",
            name=op.f("ck_vault_destinations_naming_key"),
        ),
        sa.CheckConstraint("encryption IN ('none', 'age')", name=op.f("ck_vault_destinations_encryption")),
        sa.CheckConstraint(
            "health IN ('ok', 'degraded', 'unavailable', 'unknown')",
            name=op.f("ck_vault_destinations_health"),
        ),
        sa.CheckConstraint("kind IN ('builtin', 'location')", name=op.f("ck_vault_destinations_kind")),
        sa.CheckConstraint(
            "role_declared IN ('auto', 'local_rollback', 'independent')",
            name=op.f("ck_vault_destinations_role_declared"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_vault_destinations_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["key_id"],
            ["vault_keys.id"],
            name=op.f("fk_vault_destinations_key_id_vault_keys"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["storage_location_id"],
            ["storage_locations.id"],
            name=op.f("fk_vault_destinations_storage_location_id_storage_locations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_destinations")),
        sa.UniqueConstraint("name", name=op.f("uq_vault_destinations_name")),
    )
    op.create_index(
        "ix_vault_destinations_location", "vault_destinations", ["storage_location_id"], unique=False
    )
    op.create_index(
        "uq_vault_destinations_builtin",
        "vault_destinations",
        ["kind"],
        unique=True,
        postgresql_where=sa.text("kind = 'builtin'"),
    )
    op.create_table(
        "vault_objects",
        sa.Column("destination_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("plaintext_sha256", sa.LargeBinary(length=32), nullable=False),
        sa.Column("plaintext_size", sa.BigInteger(), nullable=False),
        sa.Column("stored_sha256", sa.LargeBinary(length=32), nullable=True),
        sa.Column("stored_size", sa.BigInteger(), nullable=True),
        sa.Column("key_id", sa.String(length=16), nullable=True),
        sa.Column("version_id", sa.Text(), nullable=True),
        sa.Column("retain_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("state", sa.String(length=16), server_default="present", nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verify_ok", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('audio', 'video', 'artwork', 'file', 'database', 'manifest', 'catalog', 'config', 'snapshot', 'key', 'deletion')",
            name=op.f("ck_vault_objects_kind"),
        ),
        sa.CheckConstraint(
            "state IN ('present', 'missing', 'damaged', 'deleted')", name=op.f("ck_vault_objects_state")
        ),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["vault_destinations.id"],
            name=op.f("fk_vault_objects_destination_id_vault_destinations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_objects")),
        sa.UniqueConstraint("destination_id", "name", name="uq_vault_objects_name"),
    )
    op.create_index(
        "ix_vault_objects_plaintext", "vault_objects", ["destination_id", "plaintext_sha256"], unique=False
    )
    op.create_index(
        "ix_vault_objects_verified", "vault_objects", ["destination_id", "verified_at"], unique=False
    )
    op.create_table(
        "vault_recovery_points",
        sa.Column("policy_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("base_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="creating", nullable=False),
        sa.Column(
            "categories",
            postgresql.ARRAY(sa.String(length=24)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
        sa.Column(
            "coverage",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("instance_complete", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "boundary",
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
        sa.Column("pinned", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("protected_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("operation_id", sa.UUID(), nullable=True),
        sa.Column("verification", sa.String(length=24), server_default="none", nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restore_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("legacy_backup_id", sa.UUID(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('full', 'incremental', 'differential', 'metadata', 'media', 'configuration', 'operation', 'upgrade', 'legacy')",
            name=op.f("ck_vault_recovery_points_kind"),
        ),
        sa.CheckConstraint(
            "status IN ('creating', 'complete', 'partial', 'failed', 'expired', 'deleted')",
            name=op.f("ck_vault_recovery_points_status"),
        ),
        sa.CheckConstraint(
            "verification IN ('none', 'uploaded', 'integrity_verified', 'sample_restore_passed', 'full_restore_tested', 'failed')",
            name=op.f("ck_vault_recovery_points_verification"),
        ),
        sa.ForeignKeyConstraint(
            ["base_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_recovery_points_base_id_vault_recovery_points"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_vault_recovery_points_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["legacy_backup_id"],
            ["backup_records.id"],
            name=op.f("fk_vault_recovery_points_legacy_backup_id_backup_records"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["vault_operations.id"],
            name=op.f("fk_vault_recovery_points_operation_id_vault_operations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_recovery_points_parent_id_vault_recovery_points"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["vault_policies.id"],
            name=op.f("fk_vault_recovery_points_policy_id_vault_policies"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_recovery_points")),
    )
    op.create_index("ix_vault_recovery_points_base", "vault_recovery_points", ["base_id"], unique=False)
    op.create_index("ix_vault_recovery_points_created", "vault_recovery_points", ["created_at"], unique=False)
    op.create_index("ix_vault_recovery_points_parent", "vault_recovery_points", ["parent_id"], unique=False)
    op.create_index(
        "ix_vault_recovery_points_policy", "vault_recovery_points", ["policy_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_vault_recovery_points_status", "vault_recovery_points", ["status", "created_at"], unique=False
    )
    op.create_index(
        "uq_vault_recovery_points_legacy",
        "vault_recovery_points",
        ["legacy_backup_id"],
        unique=True,
        postgresql_where=sa.text("legacy_backup_id IS NOT NULL"),
    )
    op.create_table(
        "vault_usage_records",
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("policy_id", sa.UUID(), nullable=True),
        sa.Column("destination_id", sa.UUID(), nullable=False),
        sa.Column("bytes_uploaded", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("bytes_downloaded", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("requests", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("stored_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("estimated_cost", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["vault_destinations.id"],
            name=op.f("fk_vault_usage_records_destination_id_vault_destinations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_usage_records")),
        sa.UniqueConstraint(
            "month",
            "policy_id",
            "destination_id",
            name="uq_vault_usage_records_scope",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        "ix_vault_usage_records_destination", "vault_usage_records", ["destination_id", "month"], unique=False
    )
    op.create_table(
        "vault_jobs",
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("job_key", sa.String(length=200), nullable=True),
        sa.Column("policy_id", sa.UUID(), nullable=True),
        sa.Column("point_id", sa.UUID(), nullable=True),
        sa.Column("destination_id", sa.UUID(), nullable=True),
        sa.Column("restore_id", sa.UUID(), nullable=True),
        sa.Column("test_id", sa.UUID(), nullable=True),
        sa.Column("operation_id", sa.UUID(), nullable=True),
        sa.Column("origin", sa.String(length=16), server_default="manual", nullable=False),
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
        sa.Column("waiting_for", sa.String(length=32), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("pause_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('backup', 'verify', 'restore', 'restore_test', 'retention', 'gc', 'protect', 'purge', 'trash', 'reindex', 'sync', 'rotate_key', 'report')",
            name=op.f("ck_vault_jobs_kind"),
        ),
        sa.CheckConstraint(
            "origin IN ('manual', 'schedule', 'flow', 'operation', 'cli', 'system')",
            name=op.f("ck_vault_jobs_origin"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting', 'paused', 'completed', 'failed', 'cancelled')",
            name=op.f("ck_vault_jobs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_vault_jobs_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["vault_destinations.id"],
            name=op.f("fk_vault_jobs_destination_id_vault_destinations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["vault_operations.id"],
            name=op.f("fk_vault_jobs_operation_id_vault_operations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["point_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_jobs_point_id_vault_recovery_points"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["vault_policies.id"],
            name=op.f("fk_vault_jobs_policy_id_vault_policies"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_jobs")),
    )
    op.create_index("ix_vault_jobs_created", "vault_jobs", ["created_at"], unique=False)
    op.create_index("ix_vault_jobs_point", "vault_jobs", ["point_id"], unique=False)
    op.create_index("ix_vault_jobs_policy", "vault_jobs", ["policy_id", "created_at"], unique=False)
    op.create_index("ix_vault_jobs_status", "vault_jobs", ["status", "next_attempt_at"], unique=False)
    op.create_index(
        "uq_vault_jobs_active_key",
        "vault_jobs",
        ["job_key"],
        unique=True,
        postgresql_where=sa.text(
            "job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting', 'paused')"
        ),
    )
    op.create_table(
        "vault_point_copies",
        sa.Column("point_id", sa.UUID(), nullable=False),
        sa.Column("destination_id", sa.UUID(), nullable=False),
        sa.Column("state", sa.String(length=16), server_default="uploading", nullable=False),
        sa.Column("manifest_name", sa.Text(), nullable=True),
        sa.Column("manifest_sha256", sa.LargeBinary(length=32), nullable=True),
        sa.Column("bytes_new", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("objects_new", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verify_level", sa.String(length=16), nullable=True),
        sa.Column("retain_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "state IN ('uploading', 'stored', 'verified', 'failed', 'missing', 'deleted')",
            name=op.f("ck_vault_point_copies_state"),
        ),
        sa.CheckConstraint(
            "verify_level IS NULL OR verify_level IN ('manifest', 'existence', 'size', 'checksum', 'decrypt', 'database', 'chain', 'sample_restore', 'full_restore')",
            name=op.f("ck_vault_point_copies_verify_level"),
        ),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["vault_destinations.id"],
            name=op.f("fk_vault_point_copies_destination_id_vault_destinations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["point_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_point_copies_point_id_vault_recovery_points"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_point_copies")),
        sa.UniqueConstraint("point_id", "destination_id", name="uq_vault_point_copies_point_destination"),
    )
    op.create_index(
        "ix_vault_point_copies_destination", "vault_point_copies", ["destination_id", "state"], unique=False
    )
    op.create_table(
        "vault_protected_assets",
        sa.Column("asset_type", sa.String(length=16), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=True),
        sa.Column("path_key", sa.Text(), nullable=True),
        sa.Column("destination_id", sa.UUID(), nullable=False),
        sa.Column("object_id", sa.UUID(), nullable=False),
        sa.Column("plaintext_sha256", sa.LargeBinary(length=32), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("point_id", sa.UUID(), nullable=True),
        sa.Column(
            "backed_up_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "(asset_type = 'file') = (asset_id IS NULL AND path_key IS NOT NULL)",
            name=op.f("ck_vault_protected_assets_identity"),
        ),
        sa.CheckConstraint(
            "asset_type IN ('audio', 'video', 'artwork', 'file')",
            name=op.f("ck_vault_protected_assets_asset_type"),
        ),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["vault_destinations.id"],
            name=op.f("fk_vault_protected_assets_destination_id_vault_destinations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["object_id"],
            ["vault_objects.id"],
            name=op.f("fk_vault_protected_assets_object_id_vault_objects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["point_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_protected_assets_point_id_vault_recovery_points"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_protected_assets")),
        sa.UniqueConstraint(
            "asset_type",
            "asset_id",
            "path_key",
            "destination_id",
            name="uq_vault_protected_assets_asset",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index("ix_vault_protected_assets_object", "vault_protected_assets", ["object_id"], unique=False)
    op.create_index(
        "ix_vault_protected_assets_sha", "vault_protected_assets", ["plaintext_sha256"], unique=False
    )
    op.create_table(
        "vault_restore_tests",
        sa.Column("point_id", sa.UUID(), nullable=True),
        sa.Column("policy_id", sa.UUID(), nullable=True),
        sa.Column("scope", sa.String(length=16), server_default="metadata", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("database_name", sa.String(length=63), nullable=True),
        sa.Column(
            "checks",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("media_sampled", sa.Integer(), server_default="0", nullable=False),
        sa.Column("media_ok", sa.Integer(), server_default="0", nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column(
            "report",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("requested_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "scope IN ('metadata', 'sample_media', 'full')", name=op.f("ck_vault_restore_tests_scope")
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'passed', 'failed', 'not_available', 'cancelled')",
            name=op.f("ck_vault_restore_tests_status"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["vault_jobs.id"],
            name=op.f("fk_vault_restore_tests_job_id_vault_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["point_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_restore_tests_point_id_vault_recovery_points"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["vault_policies.id"],
            name=op.f("fk_vault_restore_tests_policy_id_vault_policies"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_id"],
            ["users.id"],
            name=op.f("fk_vault_restore_tests_requested_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_restore_tests")),
    )
    op.create_index("ix_vault_restore_tests_point", "vault_restore_tests", ["point_id"], unique=False)
    op.create_index(
        "ix_vault_restore_tests_policy", "vault_restore_tests", ["policy_id", "created_at"], unique=False
    )
    op.create_table(
        "vault_restores",
        sa.Column("kind", sa.String(length=16), server_default="selective", nullable=False),
        sa.Column("state", sa.String(length=16), server_default="preview", nullable=False),
        sa.Column("point_id", sa.UUID(), nullable=True),
        sa.Column("source", sa.String(length=16), server_default="point", nullable=False),
        sa.Column(
            "selection",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("conflict_policy", sa.String(length=16), server_default="missing_only", nullable=False),
        sa.Column(
            "decisions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "target",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "preview",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "results",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "estimate",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("requested_by_id", sa.UUID(), nullable=True),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "conflict_policy IN ('missing_only', 'merge', 'keep_current', 'use_backup', 'copy', 'ask')",
            name=op.f("ck_vault_restores_conflict_policy"),
        ),
        sa.CheckConstraint("kind IN ('selective', 'instance')", name=op.f("ck_vault_restores_kind")),
        sa.CheckConstraint(
            "source IN ('point', 'revision', 'recycle_bin')", name=op.f("ck_vault_restores_source")
        ),
        sa.CheckConstraint(
            "state IN ('preview', 'ready', 'running', 'completed', 'partial', 'failed', 'cancelled', 'expired')",
            name=op.f("ck_vault_restores_state"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["vault_jobs.id"],
            name=op.f("fk_vault_restores_job_id_vault_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["point_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_restores_point_id_vault_recovery_points"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_id"],
            ["users.id"],
            name=op.f("fk_vault_restores_requested_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_restores")),
    )
    op.create_index("ix_vault_restores_created", "vault_restores", ["created_at"], unique=False)
    op.create_index("ix_vault_restores_point", "vault_restores", ["point_id"], unique=False)
    op.create_index(
        "ix_vault_restores_requested_by", "vault_restores", ["requested_by_id", "created_at"], unique=False
    )
    op.create_table(
        "vault_verifications",
        sa.Column("point_id", sa.UUID(), nullable=False),
        sa.Column("destination_id", sa.UUID(), nullable=True),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="running", nullable=False),
        sa.Column("checked", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "level IN ('manifest', 'existence', 'size', 'checksum', 'decrypt', 'database', 'chain', 'sample_restore', 'full_restore')",
            name=op.f("ck_vault_verifications_level"),
        ),
        sa.CheckConstraint(
            "status IN ('running', 'passed', 'failed', 'error')", name=op.f("ck_vault_verifications_status")
        ),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["vault_destinations.id"],
            name=op.f("fk_vault_verifications_destination_id_vault_destinations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["vault_jobs.id"],
            name=op.f("fk_vault_verifications_job_id_vault_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["point_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_verifications_point_id_vault_recovery_points"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_verifications")),
    )
    op.create_index("ix_vault_verifications_job", "vault_verifications", ["job_id"], unique=False)
    op.create_index(
        "ix_vault_verifications_point", "vault_verifications", ["point_id", "started_at"], unique=False
    )
    op.add_column("audio_backups", sa.Column("vault_object_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_audio_backups_vault_object_id_vault_objects"),
        "audio_backups",
        "vault_objects",
        ["vault_object_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("metadata_change_sets", sa.Column("operation_id", sa.UUID(), nullable=True))
    op.add_column("metadata_change_sets", sa.Column("restored_from_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_metadata_change_sets_restored_from_id_metadata_change_sets"),
        "metadata_change_sets",
        "metadata_change_sets",
        ["restored_from_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("migration_journal", sa.Column("vault_object_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_migration_journal_vault_object_id_vault_objects"),
        "migration_journal",
        "vault_objects",
        ["vault_object_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("tracks", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("tracks", sa.Column("deleted_by_id", sa.UUID(), nullable=True))
    op.add_column("tracks", sa.Column("deleted_reason", sa.Text(), nullable=True))
    op.create_index(
        "ix_tracks_deleted",
        "tracks",
        ["deleted_at"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.create_foreign_key(
        op.f("fk_tracks_deleted_by_id_users"),
        "tracks",
        "users",
        ["deleted_by_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # --- the foreign keys between tables that refer to each other --------------------------------------------
    for name, table, target, column in _CYCLIC_FOREIGN_KEYS:
        op.create_foreign_key(op.f(name), table, target, [column], ["id"], ondelete="SET NULL")

    # --- audio_files.status: trashed --------------------------------------------------------------------------
    _swap_audio_file_status(AUDIO_FILE_STATUSES)


_CYCLIC_FOREIGN_KEYS = (
    (
        "fk_vault_operations_point_id_vault_recovery_points",
        "vault_operations",
        "vault_recovery_points",
        "point_id",
    ),
    ("fk_vault_jobs_restore_id_vault_restores", "vault_jobs", "vault_restores", "restore_id"),
    ("fk_vault_jobs_test_id_vault_restore_tests", "vault_jobs", "vault_restore_tests", "test_id"),
)


def downgrade() -> None:
    # Vault's settings, its bootstrap marker and its schedules go with it, so a later upgrade starts over (Essential
    # Protection is made again; 1.11 makes its own maintenance.backup schedule again).
    op.execute("DELETE FROM scheduled_tasks WHERE task_name LIKE 'vault.%'")
    op.execute("DELETE FROM system_settings WHERE key IN ('vault', 'vault_recovery', 'vault_bootstrap')")
    # The notification category and the restores transfer kind go with the feature (older versions don't know them).
    op.execute("DELETE FROM notifications WHERE category = 'vault'")
    op.execute("UPDATE webhooks SET categories = array_remove(categories, 'vault')")
    op.execute("UPDATE user_preferences SET muted_notifications = array_remove(muted_notifications, 'vault')")
    op.execute(
        "UPDATE system_settings SET value = jsonb_set(value, '{kinds}', (value -> 'kinds') - 'restores') "
        "WHERE key = 'storage_background' AND jsonb_typeof(value -> 'kinds') = 'object'"
    )
    op.execute("UPDATE system_settings SET value = value #- '{paused,restores}' WHERE key = 'storage_background_state'")
    # Trashed audio files fall back to missing (the old check doesn't know trashed); nothing is deleted.
    op.execute("UPDATE audio_files SET status = 'missing' WHERE status = 'trashed'")
    _swap_audio_file_status(AUDIO_FILE_STATUSES_BEFORE)
    for name, table, _, _ in _CYCLIC_FOREIGN_KEYS:
        op.drop_constraint(op.f(name), table, type_="foreignkey")
    op.drop_constraint(op.f("fk_tracks_deleted_by_id_users"), "tracks", type_="foreignkey")
    op.drop_index(
        "ix_tracks_deleted", table_name="tracks", postgresql_where=sa.text("deleted_at IS NOT NULL")
    )
    op.drop_column("tracks", "deleted_reason")
    op.drop_column("tracks", "deleted_by_id")
    op.drop_column("tracks", "deleted_at")
    op.drop_constraint(
        op.f("fk_migration_journal_vault_object_id_vault_objects"), "migration_journal", type_="foreignkey"
    )
    op.drop_column("migration_journal", "vault_object_id")
    op.drop_constraint(
        op.f("fk_metadata_change_sets_restored_from_id_metadata_change_sets"),
        "metadata_change_sets",
        type_="foreignkey",
    )
    op.drop_column("metadata_change_sets", "restored_from_id")
    op.drop_column("metadata_change_sets", "operation_id")
    op.drop_constraint(
        op.f("fk_audio_backups_vault_object_id_vault_objects"), "audio_backups", type_="foreignkey"
    )
    op.drop_column("audio_backups", "vault_object_id")
    op.drop_index("ix_vault_verifications_point", table_name="vault_verifications")
    op.drop_index("ix_vault_verifications_job", table_name="vault_verifications")
    op.drop_table("vault_verifications")
    op.drop_index("ix_vault_restores_requested_by", table_name="vault_restores")
    op.drop_index("ix_vault_restores_point", table_name="vault_restores")
    op.drop_index("ix_vault_restores_created", table_name="vault_restores")
    op.drop_table("vault_restores")
    op.drop_index("ix_vault_restore_tests_policy", table_name="vault_restore_tests")
    op.drop_index("ix_vault_restore_tests_point", table_name="vault_restore_tests")
    op.drop_table("vault_restore_tests")
    op.drop_index("ix_vault_protected_assets_sha", table_name="vault_protected_assets")
    op.drop_index("ix_vault_protected_assets_object", table_name="vault_protected_assets")
    op.drop_table("vault_protected_assets")
    op.drop_index("ix_vault_point_copies_destination", table_name="vault_point_copies")
    op.drop_table("vault_point_copies")
    op.drop_index(
        "uq_vault_jobs_active_key",
        table_name="vault_jobs",
        postgresql_where=sa.text(
            "job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting', 'paused')"
        ),
    )
    op.drop_index("ix_vault_jobs_status", table_name="vault_jobs")
    op.drop_index("ix_vault_jobs_policy", table_name="vault_jobs")
    op.drop_index("ix_vault_jobs_point", table_name="vault_jobs")
    op.drop_index("ix_vault_jobs_created", table_name="vault_jobs")
    op.drop_table("vault_jobs")
    op.drop_index("ix_vault_usage_records_destination", table_name="vault_usage_records")
    op.drop_table("vault_usage_records")
    op.drop_index(
        "uq_vault_recovery_points_legacy",
        table_name="vault_recovery_points",
        postgresql_where=sa.text("legacy_backup_id IS NOT NULL"),
    )
    op.drop_index("ix_vault_recovery_points_status", table_name="vault_recovery_points")
    op.drop_index("ix_vault_recovery_points_policy", table_name="vault_recovery_points")
    op.drop_index("ix_vault_recovery_points_parent", table_name="vault_recovery_points")
    op.drop_index("ix_vault_recovery_points_created", table_name="vault_recovery_points")
    op.drop_index("ix_vault_recovery_points_base", table_name="vault_recovery_points")
    op.drop_table("vault_recovery_points")
    op.drop_index("ix_vault_objects_verified", table_name="vault_objects")
    op.drop_index("ix_vault_objects_plaintext", table_name="vault_objects")
    op.drop_table("vault_objects")
    op.drop_index(
        "uq_vault_destinations_builtin",
        table_name="vault_destinations",
        postgresql_where=sa.text("kind = 'builtin'"),
    )
    op.drop_index("ix_vault_destinations_location", table_name="vault_destinations")
    op.drop_table("vault_destinations")
    op.drop_index("ix_vault_revisions_owner", table_name="vault_revisions")
    op.drop_index("ix_vault_revisions_created", table_name="vault_revisions")
    op.drop_table("vault_revisions")
    op.drop_index("ix_vault_recycle_bin_state", table_name="vault_recycle_bin")
    op.drop_index("ix_vault_recycle_bin_owner", table_name="vault_recycle_bin")
    op.drop_index("ix_vault_recycle_bin_group", table_name="vault_recycle_bin")
    op.drop_index("ix_vault_recycle_bin_entity", table_name="vault_recycle_bin")
    op.drop_table("vault_recycle_bin")
    op.drop_index("ix_vault_policy_assignments_target", table_name="vault_policy_assignments")
    op.drop_table("vault_policy_assignments")
    op.drop_index("ix_vault_reports_created", table_name="vault_reports")
    op.drop_table("vault_reports")
    op.drop_table("vault_policies")
    op.drop_index("ix_vault_operations_kind", table_name="vault_operations")
    op.drop_index("ix_vault_operations_created", table_name="vault_operations")
    op.drop_table("vault_operations")
    op.drop_table("vault_keys")
    op.drop_index("ix_vault_deletion_records_created", table_name="vault_deletion_records")
    op.drop_table("vault_deletion_records")
    op.drop_index("ix_vault_snapshots_owner", table_name="vault_snapshots")
    op.drop_index("ix_vault_snapshots_entity", table_name="vault_snapshots")
    op.drop_table("vault_snapshots")
    op.drop_index(
        "uq_vault_alerts_open", table_name="vault_alerts", postgresql_where=sa.text("resolved_at IS NULL")
    )
    op.drop_index("ix_vault_alerts_opened", table_name="vault_alerts")
    op.drop_table("vault_alerts")
    for code, _, _ in PERMISSIONS:
        op.execute(
            sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=code)
        )
        op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=code))
