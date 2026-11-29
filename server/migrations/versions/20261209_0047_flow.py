"""flow: Sonara Flow workflows, versions, trigger index, event intake, executions, steps, approvals; permissions
flow.use and flow.manage

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-09 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies of the new permissions (sonara/services/permissions.py at this revision) and the roles that get them.
PERMISSIONS = (
    (
        "flow.use",
        "Create, edit and run personal automations (Sonara Flow).",
        ("admin", "library_manager", "user"),
    ),
    (
        "flow.manage",
        "Manage system automations, anyone's workflows and runs, and the Flow settings.",
        ("admin",),
    ),
)


def _uuid_array() -> sa.types.TypeEngine[list[object]]:
    return postgresql.ARRAY(postgresql.UUID(as_uuid=True))


def upgrade() -> None:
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

    op.create_table(
        "flow_workflows",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("owner_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("created_by_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("draft", postgresql.JSONB(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("draft_updated_at", sa.DateTime(timezone=True)),
        sa.Column("draft_updated_by_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("current_version", sa.Integer()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("suspended", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("suspended_reason", sa.Text()),
        sa.Column("suspended_at", sa.DateTime(timezone=True)),
        sa.Column("options", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("origin", sa.String(16), nullable=False, server_default="user"),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_total", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("limit_hit_hour", sa.DateTime(timezone=True)),
        sa.Column("limit_hit_streak", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("scope IN ('personal', 'shared', 'system')", name="ck_flow_workflows_scope"),
        sa.CheckConstraint("(scope = 'system') = (owner_id IS NULL)", name="ck_flow_workflows_owner_scope"),
        sa.CheckConstraint(
            "origin IN ('user', 'template', 'import', 'registry')", name="ck_flow_workflows_origin"
        ),
    )
    op.create_index("ix_flow_workflows_owner", "flow_workflows", ["owner_id"])
    op.create_index("ix_flow_workflows_scope", "flow_workflows", ["scope", "name"])

    op.create_table(
        "flow_workflow_shares",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "workflow_id", sa.UUID(), sa.ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column(
            "role_code", sa.String(32), sa.ForeignKey("roles.code", ondelete="CASCADE", onupdate="CASCADE")
        ),
        sa.Column("access", sa.String(8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("access IN ('view', 'run', 'edit')", name="ck_flow_workflow_shares_access"),
        sa.CheckConstraint(
            "(user_id IS NULL) <> (role_code IS NULL)", name="ck_flow_workflow_shares_one_target"
        ),
    )
    op.create_index(
        "uq_flow_workflow_shares_user",
        "flow_workflow_shares",
        ["workflow_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("user_id IS NOT NULL"),
    )
    op.create_index(
        "uq_flow_workflow_shares_role",
        "flow_workflow_shares",
        ["workflow_id", "role_code"],
        unique=True,
        postgresql_where=sa.text("role_code IS NOT NULL"),
    )
    op.create_index("ix_flow_workflow_shares_user", "flow_workflow_shares", ["user_id"])

    op.create_table(
        "flow_workflow_versions",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "workflow_id", sa.UUID(), sa.ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("graph", postgresql.JSONB(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_by_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "uq_flow_workflow_versions_number", "flow_workflow_versions", ["workflow_id", "number"], unique=True
    )

    op.create_table(
        "flow_triggers",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "workflow_id", sa.UUID(), sa.ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("event_type", sa.String(120)),
        sa.Column("config", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        sa.Column("webhook_token_hash", sa.LargeBinary(32)),
        sa.Column("webhook_token_created_at", sa.DateTime(timezone=True)),
        sa.Column("webhook_secret_encrypted", sa.Text()),
        sa.Column("entity_type", sa.String(16)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('event', 'schedule', 'manual', 'webhook', 'module')", name="ck_flow_triggers_kind"
        ),
    )
    op.create_index("uq_flow_triggers_node", "flow_triggers", ["workflow_id", "node_id"], unique=True)
    op.create_index(
        "ix_flow_triggers_event",
        "flow_triggers",
        ["event_type"],
        postgresql_where=sa.text("kind IN ('event', 'module')"),
    )
    op.create_index(
        "ix_flow_triggers_due",
        "flow_triggers",
        ["next_run_at"],
        postgresql_where=sa.text("next_run_at IS NOT NULL"),
    )
    op.create_index(
        "uq_flow_triggers_webhook",
        "flow_triggers",
        ["webhook_token_hash"],
        unique=True,
        postgresql_where=sa.text("webhook_token_hash IS NOT NULL"),
    )

    op.create_table(
        "flow_events",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("event_id", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(120), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("user_id", sa.UUID()),
        sa.Column("origin_execution_id", sa.UUID()),
        sa.Column("origin_workflow_id", sa.UUID()),
        sa.Column("correlation_id", sa.UUID()),
        sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ancestry", _uuid_array(), nullable=False, server_default=sa.text("'{}'::uuid[]")),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("uq_flow_events_event_id", "flow_events", ["event_id"], unique=True)
    op.create_index(
        "ix_flow_events_unprocessed",
        "flow_events",
        ["created_at"],
        postgresql_where=sa.text("processed_at IS NULL"),
    )

    op.create_table(
        "flow_executions",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "workflow_id", sa.UUID(), sa.ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("version_id", sa.UUID(), sa.ForeignKey("flow_workflow_versions.id", ondelete="CASCADE")),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("graph", postgresql.JSONB()),
        sa.Column("state", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("reason", sa.Text()),
        sa.Column("test", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("trigger_kind", sa.String(16), nullable=False),
        sa.Column("trigger_node_id", sa.String(64)),
        sa.Column("trigger_label", sa.String(200), nullable=False, server_default=""),
        sa.Column("trigger_data", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("event_id", sa.String(64)),
        sa.Column("correlation_id", sa.UUID(), nullable=False),
        sa.Column("parent_execution_id", sa.UUID(), sa.ForeignKey("flow_executions.id", ondelete="SET NULL")),
        sa.Column("parent_step_id", sa.UUID()),
        sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ancestry", _uuid_array(), nullable=False, server_default=sa.text("'{}'::uuid[]")),
        sa.Column("context", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("started_by_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("action_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("step_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("running_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("running_since", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("dedup_key", sa.String(240)),
        sa.Column("skip_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "state IN ('pending', 'running', 'waiting', 'awaiting_approval', 'completed', 'partial', 'failed', "
            "'cancelled', 'timed_out', 'skipped')",
            name="ck_flow_executions_state",
        ),
    )
    op.create_index(
        "uq_flow_executions_dedup",
        "flow_executions",
        ["dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key IS NOT NULL"),
    )
    op.create_index("ix_flow_executions_workflow", "flow_executions", ["workflow_id", "created_at"])
    op.create_index(
        "ix_flow_executions_pending",
        "flow_executions",
        ["created_at"],
        postgresql_where=sa.text("state = 'pending'"),
    )
    op.create_index(
        "ix_flow_executions_active",
        "flow_executions",
        ["workflow_id", "state"],
        postgresql_where=sa.text("state IN ('running', 'waiting', 'awaiting_approval')"),
    )
    op.create_index(
        "ix_flow_executions_finished",
        "flow_executions",
        ["finished_at"],
        postgresql_where=sa.text("finished_at IS NOT NULL"),
    )
    op.create_index(
        "ix_flow_executions_parent",
        "flow_executions",
        ["parent_execution_id"],
        postgresql_where=sa.text("parent_execution_id IS NOT NULL"),
    )
    op.create_index("ix_flow_executions_created", "flow_executions", ["created_at"])

    op.create_table(
        "flow_steps",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "execution_id", sa.UUID(), sa.ForeignKey("flow_executions.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("node_type", sa.String(160), nullable=False),
        sa.Column("scope_key", sa.String(400), nullable=False, server_default=""),
        sa.Column("item_index", sa.Integer()),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("port", sa.String(80)),
        sa.Column("wake_at", sa.DateTime(timezone=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("state_data", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("input", postgresql.JSONB()),
        sa.Column("output", postgresql.JSONB()),
        sa.Column("error", postgresql.JSONB()),
        sa.Column("handled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("simulated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("quota", sa.String(32)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "state IN ('pending', 'running', 'waiting', 'completed', 'failed', 'skipped', 'cancelled')",
            name="ck_flow_steps_state",
        ),
    )
    op.create_index("uq_flow_steps_node", "flow_steps", ["execution_id", "node_id", "scope_key"], unique=True)
    op.create_index(
        "ix_flow_steps_wake",
        "flow_steps",
        ["wake_at"],
        postgresql_where=sa.text("state = 'waiting' AND wake_at IS NOT NULL"),
    )
    op.create_index(
        "ix_flow_steps_lease", "flow_steps", ["lease_until"], postgresql_where=sa.text("state = 'running'")
    )
    op.create_index(
        "ix_flow_steps_pending", "flow_steps", ["created_at"], postgresql_where=sa.text("state = 'pending'")
    )
    op.create_index(
        "ix_flow_steps_quota",
        "flow_steps",
        ["quota", "finished_at"],
        postgresql_where=sa.text("quota IS NOT NULL"),
    )

    op.create_table(
        "flow_approvals",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "execution_id", sa.UUID(), sa.ForeignKey("flow_executions.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("step_id", sa.UUID(), sa.ForeignKey("flow_steps.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "workflow_id", sa.UUID(), sa.ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("node_label", sa.String(200), nullable=False),
        sa.Column("message", sa.Text()),
        sa.Column("permission", sa.String(64)),
        sa.Column("user_ids", _uuid_array(), nullable=False, server_default=sa.text("'{}'::uuid[]")),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("note", sa.Text()),
        sa.CheckConstraint(
            "state IN ('pending', 'approved', 'rejected', 'expired', 'cancelled')",
            name="ck_flow_approvals_state",
        ),
    )
    op.create_index(
        "ix_flow_approvals_pending",
        "flow_approvals",
        ["requested_at"],
        postgresql_where=sa.text("state = 'pending'"),
    )
    op.create_index("ix_flow_approvals_execution", "flow_approvals", ["execution_id"])


def downgrade() -> None:
    for table in ("flow_approvals", "flow_steps", "flow_executions", "flow_events", "flow_triggers",
                  "flow_workflow_versions", "flow_workflow_shares", "flow_workflows"):  # fmt: skip
        op.drop_table(table)
    for code, _, _ in PERMISSIONS:
        op.execute(
            sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=code)
        )
        op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=code))
