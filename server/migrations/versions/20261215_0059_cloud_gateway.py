"""cloud gateway (Phase 34): location options, the "gateway" streaming mode, gateway secrets as credentials of kind
"gateway", and the callbacks a gateway made (for idempotency)

Revision ID: 0059
Revises: 0056
Create Date: 2026-12-15 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0059"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_MODES = ("proxied", "direct", "auto")
NEW_MODES = (*OLD_MODES, "gateway")
OLD_KINDS = ("static", "env", "file", "none", "module")
NEW_KINDS = (*OLD_KINDS, "gateway")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    # Another Phase 34 migration may add the same column: add it only when it isn't there.
    op.execute("ALTER TABLE storage_locations ADD COLUMN IF NOT EXISTS options jsonb NOT NULL DEFAULT '{}'::jsonb")
    op.drop_constraint(op.f("ck_storage_locations_streaming_mode"), "storage_locations", type_="check")
    op.create_check_constraint(op.f("ck_storage_locations_streaming_mode"), "storage_locations",
                               _in("streaming_mode", NEW_MODES))  # fmt: skip
    op.drop_constraint(op.f("ck_storage_credentials_kind"), "storage_credentials", type_="check")
    op.create_check_constraint(op.f("ck_storage_credentials_kind"), "storage_credentials", _in("kind", NEW_KINDS))
    # A provider has one active credential of its own; gateway secrets (one or two per location) aren't counted.
    op.drop_index("uq_storage_credentials_active", table_name="storage_credentials")
    op.create_index("uq_storage_credentials_active", "storage_credentials", ["provider_id"], unique=True,
                    postgresql_where=sa.text("state = 'active' AND kind <> 'gateway'"))  # fmt: skip

    op.create_table(
        "storage_gateway_callbacks",
        sa.Column("location_id", sa.Uuid(), nullable=False),
        sa.Column("callback_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("result", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_in("kind", ("usage", "reserve")), name=op.f("ck_storage_gateway_callbacks_kind")),
        sa.ForeignKeyConstraint(["location_id"], ["storage_locations.id"], ondelete="CASCADE",
                                name=op.f("fk_storage_gateway_callbacks_location_id_storage_locations")),  # fmt: skip
        sa.PrimaryKeyConstraint("location_id", "callback_id", name=op.f("pk_storage_gateway_callbacks")),
    )
    op.create_index("ix_storage_gateway_callbacks_received", "storage_gateway_callbacks", ["received_at"])


def downgrade() -> None:
    op.drop_index("ix_storage_gateway_callbacks_received", table_name="storage_gateway_callbacks")
    op.drop_table("storage_gateway_callbacks")
    # Locations that streamed through a gateway go back to streaming through Sonara; gateway secrets are dropped.
    op.execute("UPDATE storage_locations SET streaming_mode = 'proxied' WHERE streaming_mode = 'gateway'")
    op.execute("UPDATE storage_locations SET options = options - 'gateway'")
    op.execute("DELETE FROM storage_credentials WHERE kind = 'gateway'")
    op.drop_index("uq_storage_credentials_active", table_name="storage_credentials")
    op.create_index("uq_storage_credentials_active", "storage_credentials", ["provider_id"], unique=True,
                    postgresql_where=sa.text("state = 'active'"))  # fmt: skip
    op.drop_constraint(op.f("ck_storage_credentials_kind"), "storage_credentials", type_="check")
    op.create_check_constraint(op.f("ck_storage_credentials_kind"), "storage_credentials", _in("kind", OLD_KINDS))
    op.drop_constraint(op.f("ck_storage_locations_streaming_mode"), "storage_locations", type_="check")
    op.create_check_constraint(op.f("ck_storage_locations_streaming_mode"), "storage_locations",
                               _in("streaming_mode", OLD_MODES))  # fmt: skip
    # options stays when another migration still uses it; this one added it only if it was missing
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM storage_locations WHERE options <> '{}'::jsonb) THEN "
        "ALTER TABLE storage_locations DROP COLUMN options; END IF; END $$"
    )
