"""streaming routing (Phase 34): per-location routing preferences for local and remote clients, stored streaming
variants (``audio_variants``; their copies are ``media_asset_locations`` rows with ``asset_type = 'variant'``), and
local/remote quality preferences with "lossless only" and a custom codec

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-15 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROUTE = ("prefer", "allow", "avoid")
OLD_ASSET_TYPES = ("audio", "video", "artwork", "backup", "archive")
NEW_ASSET_TYPES = (*OLD_ASSET_TYPES, "variant")
ASSET_TABLES = ("media_asset_locations", "storage_job_items", "storage_integrity_checks", "cache_entries")
OLD_QUALITIES = ("original", "high", "standard", "data_saver", "custom")
NEW_QUALITIES = ("original", "lossless", "high", "standard", "data_saver", "custom")
CODECS = ("opus", "aac", "mp3")
VARIANT_STATES = ("pending", "generating", "present", "failed", "outdated")
VARIANT_ORIGINS = ("import", "request", "bulk", "flow", "playback")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _asset_checks(values: Sequence[str]) -> None:
    for table in ASSET_TABLES:
        op.drop_constraint(op.f(f"ck_{table}_asset_type"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_asset_type"), table, _in("asset_type", values))


def upgrade() -> None:
    # Network-aware routing: every location starts at "allow" for both, so copies keep today's order.
    for column in ("route_local", "route_remote"):
        op.add_column(
            "storage_locations", sa.Column(column, sa.String(8), nullable=False, server_default="allow")
        )
        op.create_check_constraint(op.f(f"ck_storage_locations_{column}"), "storage_locations", _in(column, ROUTE))

    _asset_checks(NEW_ASSET_TYPES)

    op.create_table(
        "audio_variants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("audio_file_id", sa.Uuid(), nullable=False),
        sa.Column("profile_key", sa.String(32), nullable=False),
        sa.Column("codec", sa.String(16), nullable=False),
        sa.Column("bitrate_kbps", sa.Integer(), nullable=False),
        sa.Column("sample_rate_hz", sa.Integer(), nullable=True),
        sa.Column("channels", sa.SmallInteger(), nullable=False),
        sa.Column("encoding_key", sa.String(96), nullable=False),
        sa.Column("source_sha256", sa.LargeBinary(32), nullable=True),
        sa.Column("source_size", sa.BigInteger(), nullable=True),
        sa.Column("source_mtime", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_etag", sa.String(200), nullable=True),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("origin", sa.String(16), nullable=False, server_default="request"),
        sa.Column("local_path", sa.Text(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("sha256", sa.LargeBinary(32), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["audio_file_id"], ["audio_files.id"], ondelete="CASCADE",
                                name=op.f("fk_audio_variants_audio_file_id_audio_files")),  # fmt: skip
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audio_variants")),
        sa.CheckConstraint(_in("state", VARIANT_STATES), name=op.f("ck_audio_variants_state")),
        sa.CheckConstraint(_in("origin", VARIANT_ORIGINS), name=op.f("ck_audio_variants_origin")),
        sa.CheckConstraint(_in("codec", CODECS), name=op.f("ck_audio_variants_codec")),
        sa.CheckConstraint("bitrate_kbps BETWEEN 32 AND 512", name=op.f("ck_audio_variants_bitrate")),
        sa.CheckConstraint("channels IN (1, 2)", name=op.f("ck_audio_variants_channels")),
    )
    op.create_index("uq_audio_variants_profile", "audio_variants", ["audio_file_id", "profile_key"], unique=True)
    op.create_index("ix_audio_variants_state", "audio_variants", ["state", "requested_at"])

    # Quality preferences: "lossless only", a custom codec, and separate preferences for remote connections.
    op.drop_constraint(op.f("ck_user_preferences_streaming_quality"), "user_preferences", type_="check")
    op.create_check_constraint(op.f("ck_user_preferences_streaming_quality"), "user_preferences",
                               _in("streaming_quality", NEW_QUALITIES))  # fmt: skip
    op.add_column("user_preferences", sa.Column("custom_codec", sa.String(8), nullable=True))
    op.add_column("user_preferences", sa.Column("remote_streaming_quality", sa.String(16), nullable=True))
    op.add_column("user_preferences", sa.Column("remote_custom_bitrate_kbps", sa.Integer(), nullable=True))
    op.add_column("user_preferences", sa.Column("remote_custom_codec", sa.String(8), nullable=True))
    op.create_check_constraint(op.f("ck_user_preferences_custom_codec"), "user_preferences",
                               f"custom_codec IS NULL OR {_in('custom_codec', CODECS)}")  # fmt: skip
    op.create_check_constraint(op.f("ck_user_preferences_remote_custom_codec"), "user_preferences",
                               f"remote_custom_codec IS NULL OR {_in('remote_custom_codec', CODECS)}")  # fmt: skip
    op.create_check_constraint(
        op.f("ck_user_preferences_remote_streaming_quality"), "user_preferences",
        f"remote_streaming_quality IS NULL OR {_in('remote_streaming_quality', NEW_QUALITIES)}",
    )  # fmt: skip
    op.add_column("devices", sa.Column("remote_quality_override", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("devices", "remote_quality_override")
    for name in ("remote_streaming_quality", "remote_custom_codec", "custom_codec"):
        op.drop_constraint(op.f(f"ck_user_preferences_{name}"), "user_preferences", type_="check")
    for column in ("remote_custom_codec", "remote_custom_bitrate_kbps", "remote_streaming_quality", "custom_codec"):
        op.drop_column("user_preferences", column)
    op.drop_constraint(op.f("ck_user_preferences_streaming_quality"), "user_preferences", type_="check")
    op.execute("UPDATE user_preferences SET streaming_quality = 'original' WHERE streaming_quality = 'lossless'")
    op.execute("UPDATE devices SET quality_override = 'original' WHERE quality_override = 'lossless'")
    op.create_check_constraint(op.f("ck_user_preferences_streaming_quality"), "user_preferences",
                               _in("streaming_quality", OLD_QUALITIES))  # fmt: skip

    op.drop_index("ix_audio_variants_state", table_name="audio_variants")
    op.drop_index("uq_audio_variants_profile", table_name="audio_variants")
    op.drop_table("audio_variants")
    # Records of variant copies go (the objects stay where they are; they're only ever Sonara's own variant files).
    for table in ASSET_TABLES:
        op.execute(f"DELETE FROM {table} WHERE asset_type = 'variant'")  # noqa: S608 - fixed table names
    _asset_checks(OLD_ASSET_TYPES)

    for column in ("route_remote", "route_local"):
        op.drop_constraint(op.f(f"ck_storage_locations_{column}"), "storage_locations", type_="check")
        op.drop_column("storage_locations", column)
