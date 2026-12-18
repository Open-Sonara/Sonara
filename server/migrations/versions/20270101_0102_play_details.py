"""what a play records, and changes of taste (Phase 43, Sonara Insights)

* ``listening_events``: the device and client, what started it, time at the clock, distinct parts heard, positions,
  speed, offline, shuffle, repeat, the event that continued it, the protocol version, the last report and details. All
  nullable: null means it wasn't recorded (earlier plays, imports, apps that can't tell).
* An index on (person, track, start): a track's, artist's or album's listening over time.
* ``playback_queue_entries.source`` takes everything that can start a track (``mix:daily-1``), so a queue that moves to
  another device still knows it.
* ``preference_changes``: likes, ratings, playlist changes and hides as they happen, from now on (append-only).

Revision ID: 0102
Revises: 0101
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0102"
down_revision: str | None = "0101"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = ("liked", "unliked", "rated", "unrated", "playlist_added", "playlist_removed", "hidden", "unhidden")
ENTITIES = ("track", "album", "artist", "playlist")
SOURCES = ("native", "import", "migration", "job")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _columns() -> list[sa.Column[object]]:
    return [
        sa.Column("client", sa.String(48), nullable=True),
        sa.Column("source_kind", sa.String(24), nullable=True),
        sa.Column("source_ref", sa.String(96), nullable=True),
        sa.Column("wall_ms", sa.Integer(), nullable=True),
        sa.Column("covered_ms", sa.Integer(), nullable=True),
        sa.Column("start_position_ms", sa.Integer(), nullable=True),
        sa.Column("end_position_ms", sa.Integer(), nullable=True),
        sa.Column("speed", sa.REAL(), nullable=True),
        sa.Column("offline", sa.Boolean(), nullable=True),
        sa.Column("shuffle", sa.Boolean(), nullable=True),
        sa.Column("repeat_mode", sa.String(8), nullable=True),
        sa.Column("continued_by", sa.String(64), nullable=True),
        sa.Column("schema_version", sa.SmallInteger(), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("detail", postgresql.JSONB(none_as_null=True), nullable=True),
    ]


def upgrade() -> None:
    op.add_column("listening_events", sa.Column("device_id", sa.UUID(), nullable=True))
    for column in _columns():
        op.add_column("listening_events", column)
    op.create_foreign_key(op.f("fk_listening_events_device_id_devices"), "listening_events", "devices", ["device_id"],
                          ["id"], ondelete="SET NULL")  # fmt: skip
    op.create_index("ix_listening_events_user_track_started", "listening_events", ["user_id", "track_id", "started_at"])
    op.create_index("ix_listening_events_device", "listening_events", ["device_id"],
                    postgresql_where=sa.text("device_id IS NOT NULL"))  # fmt: skip
    op.drop_constraint(op.f("ck_playback_queue_entries_source"), "playback_queue_entries", type_="check")
    op.alter_column("playback_queue_entries", "source", type_=sa.String(128), existing_type=sa.String(16),
                    existing_nullable=False, existing_server_default="context")  # fmt: skip
    op.create_table(
        "preference_changes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("entity_type", sa.String(16), nullable=False),
        sa.Column("entity_id", sa.UUID(), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("playlist_id", sa.UUID(), nullable=True),
        sa.Column("old", sa.SmallInteger(), nullable=True),
        sa.Column("new", sa.SmallInteger(), nullable=True),
        sa.Column("source", sa.String(12), server_default="native", nullable=False),
        sa.Column("date_known", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(_in("kind", KINDS), name=op.f("ck_preference_changes_kind")),
        sa.CheckConstraint(_in("entity_type", ENTITIES), name=op.f("ck_preference_changes_entity_type")),
        sa.CheckConstraint(_in("source", SOURCES), name=op.f("ck_preference_changes_source")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_preference_changes_user_id_users"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_preference_changes")),
    )  # fmt: skip
    op.create_index("ix_preference_changes_user_at", "preference_changes", ["user_id", "occurred_at"])
    op.create_index("ix_preference_changes_user_track", "preference_changes", ["user_id", "track_id"],
                    postgresql_where=sa.text("track_id IS NOT NULL"))  # fmt: skip


def downgrade() -> None:
    op.drop_table("preference_changes")
    op.execute("UPDATE playback_queue_entries SET source = CASE WHEN split_part(source, ':', 1) = 'autoplay' "
               "THEN 'autoplay' ELSE 'context' END WHERE source NOT IN ('context', 'user', 'autoplay')")  # fmt: skip
    op.alter_column("playback_queue_entries", "source", type_=sa.String(16), existing_type=sa.String(128),
                    existing_nullable=False, existing_server_default="context")  # fmt: skip
    op.create_check_constraint(op.f("ck_playback_queue_entries_source"), "playback_queue_entries",
                               "source IN ('context', 'user', 'autoplay')")  # fmt: skip
    op.drop_index("ix_listening_events_device", table_name="listening_events")
    op.drop_index("ix_listening_events_user_track_started", table_name="listening_events")
    op.drop_constraint(op.f("fk_listening_events_device_id_devices"), "listening_events", type_="foreignkey")
    for column in reversed(_columns()):
        op.drop_column("listening_events", column.name)
    op.drop_column("listening_events", "device_id")
