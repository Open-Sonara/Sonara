"""visualizer (Phase 44, Sonara Visualizer, spec §59): presets with what people mark about them, collections, rules, timelines,
pictures, settings per device, lights and opt-in usage numbers

* Nine new ``visualizer_*`` tables (docs/DATABASE.md "Visualizer"). None holds listening, sound or anything drawn.
* ``widget_tokens.kind`` allows ``visualizer_overlay``; ``vault_recycle_bin.entity_type`` and ``vault_revisions.entity_type``
  allow ``visualizer_preset`` and ``visualizer_collection``.
* ``visualizer.use`` goes to admin, library_manager and user. Custom roles don't get it: looking needs only
  ``library.stream``.

Revision ID: 0115
Revises: 0114
Create Date: 2027-01-05 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0115"
down_revision: str | None = "0114"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERMISSION = (
    "visualizer.use",
    "Create, import and share visualizer presets, make overlays and displays, and use lights that are open to you "
    "(Sonara Visualizer).",
)
PERMISSION_ROLES = ("admin", "library_manager", "user")

ENTITIES = ("visualizer_preset", "visualizer_collection")
OLD_WIDGET_KINDS = ("now_playing", "insights_card")
OLD_BIN_ENTITIES = ("track", "album", "artist", "audio_file", "playlist", "playlist_folder", "collection",
                    "collection_profile", "quality_profile", "flow_workflow", "tag", "genre", "followed_artist",
                    "source_subscription", "blend", "insights_dashboard", "insights_report")  # fmt: skip
OLD_REVISION_ENTITIES = ("playlist", "smart_playlist", "playlist_folder", "flow_workflow", "settings",
                         "collection_profile", "quality_profile", "storage_rule", "module_config", "theme",
                         "collection")  # fmt: skip
# (table, column = constraint name, old values, what is new)
WIDENED = (
    ("widget_tokens", "kind", OLD_WIDGET_KINDS, ("visualizer_overlay",)),
    ("vault_recycle_bin", "entity_type", OLD_BIN_ENTITIES, ENTITIES),
    ("vault_revisions", "entity_type", OLD_REVISION_ENTITIES, ENTITIES),
)
NEW_TABLES = (
    "visualizer_usage",
    "visualizer_timelines",
    "visualizer_rules",
    "visualizer_presets",
    "visualizer_marks",
    "visualizer_lights",
    "visualizer_images",
    "visualizer_device_settings",
    "visualizer_collections",
)  # in the order they can be dropped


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
        "visualizer_collections",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=1000), server_default="", nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_rotation_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("visibility", sa.String(length=8), server_default="private", nullable=False),
        sa.Column("origin", sa.String(length=16), server_default="own", nullable=False),
        sa.Column("ref", sa.String(length=200), nullable=True),
        sa.Column("ref_version", sa.String(length=32), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "origin IN ('own', 'copy', 'import', 'template', 'module')",
            name=op.f("ck_visualizer_collections_origin"),
        ),
        sa.CheckConstraint(
            "visibility IN ('private', 'server')", name=op.f("ck_visualizer_collections_visibility")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_visualizer_collections_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visualizer_collections")),
    )
    op.create_index(
        "ix_visualizer_collections_shared",
        "visualizer_collections",
        ["updated_at"],
        unique=False,
        postgresql_where=sa.text("visibility = 'server'"),
    )
    op.create_index(
        "ix_visualizer_collections_user", "visualizer_collections", ["user_id", "updated_at"], unique=False
    )
    op.create_index(
        "uq_visualizer_collections_default",
        "visualizer_collections",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_rotation_default"),
    )
    op.create_index(
        "uq_visualizer_collections_ref",
        "visualizer_collections",
        ["user_id", "ref"],
        unique=True,
        postgresql_where=sa.text("ref IS NOT NULL"),
    )
    op.create_table(
        "visualizer_images",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("attached_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('texture', 'preview')", name=op.f("ck_visualizer_images_kind")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_visualizer_images_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visualizer_images")),
    )
    op.create_index("ix_visualizer_images_content", "visualizer_images", ["user_id", "sha256"], unique=False)
    op.create_index("ix_visualizer_images_user", "visualizer_images", ["user_id", "created_at"], unique=False)
    op.create_table(
        "visualizer_lights",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("address", sa.String(length=500), nullable=False),
        sa.Column("credentials_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("allowed", sa.String(length=8), server_default="admins", nullable=False),
        sa.Column(
            "allowed_users",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="unchecked", nullable=False),
        sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(length=64), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "allowed IN ('admins', 'everyone', 'chosen')", name=op.f("ck_visualizer_lights_allowed")
        ),
        sa.CheckConstraint(
            "kind IN ('wled', 'home_assistant', 'hue', 'openrgb')", name=op.f("ck_visualizer_lights_kind")
        ),
        sa.CheckConstraint(
            "status IN ('unchecked', 'ok', 'unreachable', 'refused', 'failing', 'paused')",
            name=op.f("ck_visualizer_lights_status"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_visualizer_lights_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visualizer_lights")),
    )
    op.create_table(
        "visualizer_marks",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("preset_ref", sa.String(length=200), nullable=False),
        sa.Column("favorite", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("skip_rotation", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("overrides", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("uses", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_visualizer_marks_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "preset_ref", name=op.f("pk_visualizer_marks")),
    )
    op.create_index("ix_visualizer_marks_used", "visualizer_marks", ["user_id", "last_used_at"], unique=False)
    op.create_table(
        "visualizer_rules",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "conditions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "action",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_visualizer_rules_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visualizer_rules")),
    )
    op.create_index("ix_visualizer_rules_user", "visualizer_rules", ["user_id", "position"], unique=False)
    op.create_table(
        "visualizer_usage",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("preset_ref", sa.String(length=200), nullable=False),
        sa.Column("starts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("seconds", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_visualizer_usage_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "day", "preset_ref", name=op.f("pk_visualizer_usage")),
    )
    op.create_table(
        "visualizer_device_settings",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["devices.id"],
            name=op.f("fk_visualizer_device_settings_device_id_devices"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_visualizer_device_settings_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "device_id", name=op.f("pk_visualizer_device_settings")),
    )
    op.create_index(
        "ix_visualizer_device_settings_device", "visualizer_device_settings", ["device_id"], unique=False
    )
    op.create_table(
        "visualizer_presets",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=1000), server_default="", nullable=False),
        sa.Column("author", sa.String(length=100), server_default="", nullable=False),
        sa.Column("license", sa.String(length=60), server_default="", nullable=False),
        sa.Column("category", sa.String(length=40), nullable=False),
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "document",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("origin", sa.String(length=16), server_default="own", nullable=False),
        sa.Column("ref", sa.String(length=200), nullable=True),
        sa.Column("ref_version", sa.String(length=32), nullable=True),
        sa.Column("base", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("overrides", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("source_format", sa.String(length=16), nullable=True),
        sa.Column("source_text", sa.Text(), nullable=True),
        sa.Column("flashing", sa.String(length=8), server_default="none", nullable=False),
        sa.Column("motion", sa.String(length=8), server_default="low", nullable=False),
        sa.Column(
            "requirements",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("preview_image_id", sa.UUID(), nullable=True),
        sa.Column("visibility", sa.String(length=8), server_default="private", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "flashing IN ('none', 'mild', 'strong')", name=op.f("ck_visualizer_presets_flashing")
        ),
        sa.CheckConstraint(
            "motion IN ('still', 'low', 'medium', 'high')", name=op.f("ck_visualizer_presets_motion")
        ),
        sa.CheckConstraint(
            "origin IN ('own', 'copy', 'import', 'template', 'module')",
            name=op.f("ck_visualizer_presets_origin"),
        ),
        sa.CheckConstraint(
            "source_format IS NULL OR source_format IN ('milkdrop', 'butterchurn', 'shadertoy', 'isf')",
            name=op.f("ck_visualizer_presets_source_format"),
        ),
        sa.CheckConstraint(
            "visibility IN ('private', 'server')", name=op.f("ck_visualizer_presets_visibility")
        ),
        sa.ForeignKeyConstraint(
            ["preview_image_id"],
            ["visualizer_images.id"],
            name=op.f("fk_visualizer_presets_preview_image_id_visualizer_images"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_visualizer_presets_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visualizer_presets")),
    )
    op.create_index("ix_visualizer_presets_preview", "visualizer_presets", ["preview_image_id"], unique=False)
    op.create_index(
        "ix_visualizer_presets_shared",
        "visualizer_presets",
        ["updated_at"],
        unique=False,
        postgresql_where=sa.text("visibility = 'server'"),
    )
    op.create_index(
        "ix_visualizer_presets_user", "visualizer_presets", ["user_id", "updated_at"], unique=False
    )
    op.create_index(
        "uq_visualizer_presets_ref",
        "visualizer_presets",
        ["user_id", "ref"],
        unique=True,
        postgresql_where=sa.text("ref IS NOT NULL"),
    )
    op.create_table(
        "visualizer_timelines",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column(
            "recording",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "document",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("visibility", sa.String(length=8), server_default="private", nullable=False),
        sa.Column("origin", sa.String(length=16), server_default="own", nullable=False),
        sa.Column("ref", sa.String(length=200), nullable=True),
        sa.Column("ref_version", sa.String(length=32), nullable=True),
        sa.Column("needs_check", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "origin IN ('own', 'copy', 'import', 'template', 'module')",
            name=op.f("ck_visualizer_timelines_origin"),
        ),
        sa.CheckConstraint(
            "visibility IN ('private', 'server')", name=op.f("ck_visualizer_timelines_visibility")
        ),
        sa.ForeignKeyConstraint(
            ["track_id"],
            ["tracks.id"],
            name=op.f("fk_visualizer_timelines_track_id_tracks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_visualizer_timelines_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visualizer_timelines")),
    )
    op.create_index("ix_visualizer_timelines_track", "visualizer_timelines", ["track_id"], unique=False)
    op.create_index(
        "ix_visualizer_timelines_user", "visualizer_timelines", ["user_id", "updated_at"], unique=False
    )
    op.create_index(
        "uq_visualizer_timelines_ref",
        "visualizer_timelines",
        ["user_id", "ref"],
        unique=True,
        postgresql_where=sa.text("ref IS NOT NULL"),
    )


def downgrade() -> None:
    # What the running feature wrote elsewhere goes with it (older versions don't know these names).
    op.execute("DELETE FROM scheduled_tasks WHERE task_name LIKE 'visualizer.%'")
    op.execute("DELETE FROM system_settings WHERE key = 'visualizer'")
    op.execute("UPDATE user_preferences SET preferences = preferences - 'visualizer'")
    op.execute(
        "DELETE FROM user_sidebar_items WHERE item_key LIKE 'visualizer:%' OR item_key = 'page:visualizer'"
    )
    op.execute(
        "DELETE FROM user_pinned_collections WHERE item_key LIKE 'visualizer:%' OR item_key = 'page:visualizer'"
    )
    op.execute("UPDATE api_keys SET scopes = array_remove(scopes, 'visualizer:read')")
    op.execute("DELETE FROM widget_tokens WHERE kind = 'visualizer_overlay'")
    for table in ("vault_recycle_bin", "vault_revisions"):
        op.execute(f"DELETE FROM {table} WHERE entity_type IN ('visualizer_preset', 'visualizer_collection')")
    for table, column, old, _ in WIDENED:
        _swap_check(table, column, old)
    for table in NEW_TABLES:
        op.drop_table(table)
    op.execute(
        sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=PERMISSION[0])
    )
    op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=PERMISSION[0]))
