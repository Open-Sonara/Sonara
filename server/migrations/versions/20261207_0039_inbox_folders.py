"""inbox: watched folders, run scopes, and the folder, kind and video file of journal items

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-07 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "watched_folders",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("mode", sa.String(length=16), server_default="every_5_minutes", nullable=False),
        sa.Column("operation", sa.String(length=16), server_default="move", nullable=False),
        sa.Column("default_root_id", sa.UUID(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "mode IN ('continuous', 'every_5_minutes', 'hourly', 'daily', 'manual')",
            name=op.f("ck_watched_folders_mode"),
        ),
        sa.CheckConstraint(
            "operation IN ('move', 'copy', 'hardlink', 'reflink')", name=op.f("ck_watched_folders_operation")
        ),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_watched_folders_created_by_id_users"),
                                ondelete="SET NULL"),  # fmt: skip
        sa.ForeignKeyConstraint(["default_root_id"], ["library_roots.id"],
                                name=op.f("fk_watched_folders_default_root_id_library_roots"), ondelete="SET NULL"),  # fmt: skip
        sa.PrimaryKeyConstraint("id", name=op.f("pk_watched_folders")),
    )
    op.create_index("uq_watched_folders_path", "watched_folders", ["path"], unique=True)

    op.add_column("inbox_runs", sa.Column("scope", sa.String(length=8), server_default="all", nullable=False))
    op.add_column("inbox_runs", sa.Column("folder_id", sa.UUID(), nullable=True))
    op.create_check_constraint(op.f("ck_inbox_runs_scope"), "inbox_runs", "scope IN ('all', 'main', 'folder')")
    op.create_foreign_key(op.f("fk_inbox_runs_folder_id_watched_folders"), "inbox_runs", "watched_folders",
                          ["folder_id"], ["id"], ondelete="SET NULL")  # fmt: skip

    op.add_column("inbox_items", sa.Column("folder_id", sa.UUID(), nullable=True))
    op.add_column("inbox_items", sa.Column("folder_path", sa.Text(), nullable=True))
    op.add_column("inbox_items", sa.Column("kind", sa.String(length=8), server_default="audio", nullable=False))
    op.add_column("inbox_items", sa.Column("video_file_id", sa.UUID(), nullable=True))
    op.create_check_constraint(op.f("ck_inbox_items_kind"), "inbox_items", "kind IN ('audio', 'video', 'other')")
    op.create_foreign_key(op.f("fk_inbox_items_folder_id_watched_folders"), "inbox_items", "watched_folders",
                          ["folder_id"], ["id"], ondelete="SET NULL")  # fmt: skip
    op.create_foreign_key(op.f("fk_inbox_items_video_file_id_video_files"), "inbox_items", "video_files",
                          ["video_file_id"], ["id"], ondelete="SET NULL")  # fmt: skip
    op.create_index("ix_inbox_items_folder", "inbox_items", ["folder_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_inbox_items_folder", table_name="inbox_items")
    op.drop_constraint(op.f("fk_inbox_items_video_file_id_video_files"), "inbox_items", type_="foreignkey")
    op.drop_constraint(op.f("fk_inbox_items_folder_id_watched_folders"), "inbox_items", type_="foreignkey")
    op.drop_constraint(op.f("ck_inbox_items_kind"), "inbox_items", type_="check")
    op.drop_column("inbox_items", "video_file_id")
    op.drop_column("inbox_items", "kind")
    op.drop_column("inbox_items", "folder_path")
    op.drop_column("inbox_items", "folder_id")
    op.drop_constraint(op.f("fk_inbox_runs_folder_id_watched_folders"), "inbox_runs", type_="foreignkey")
    op.drop_constraint(op.f("ck_inbox_runs_scope"), "inbox_runs", type_="check")
    op.drop_column("inbox_runs", "folder_id")
    op.drop_column("inbox_runs", "scope")
    op.drop_index("uq_watched_folders_path", table_name="watched_folders")
    op.drop_table("watched_folders")
