"""the server's own numbers (Phase 43, Sonara Insights)

* ``server_metric_days``: daily totals of transcodes, background tasks, streams, queues, Sonara Flow runs, range
  requests and playback diagnostics. Codes and ids only.
* ``storage_category_days``: how much space each kind of data takes, per day and location. ``artwork.size_bytes`` is
  new: nothing recorded the size of images.
* ``library_snapshots``: the library's totals per day, for the whole library and per folder.
* ``acquisition_log``: what happened to downloads, kept after the list is cleared. Filled once from the downloads and
  acquired files the server still knows (``basis`` ``backfilled``).
* ``video_plays``: how often a person watched a video and when last.
* ``devices``: a group name, and ``hidden_at`` instead of deleting a person's oldest devices.
* ``transfer_usage_records``: rows of accounts that are gone lose the person and the device.

Revision ID: 0105
Revises: 0102
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0105"
down_revision: str | None = "0102"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CATEGORIES = ("audio", "audio_held", "video", "artwork", "replica", "variant", "media_cache", "transcode_cache",
              "staging", "quality_backup", "vault", "backup", "export", "database")  # fmt: skip
SIZE_BASES = ("counted", "walked", "reported")
EVENTS = ("requested", "started", "failed", "completed", "skipped", "retried", "cancelled")
LOG_BASES = ("recorded", "backfilled")

# Accounts deleted before this version left their id in the transfer records: the totals stay, the person goes.
FORGET_GONE = """
WITH gone AS (
    DELETE FROM transfer_usage_records t
    WHERE t.user_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM users u WHERE u.id = t.user_id)
    RETURNING *
)
INSERT INTO transfer_usage_records AS kept (id, day, location_id, user_id, device_id, media_type, traffic_class,
    delivery, network, exact_bytes, estimated_bytes, requests, presigns)
SELECT gen_random_uuid(), day, location_id, NULL, NULL, media_type, traffic_class, delivery, network,
       sum(exact_bytes), sum(estimated_bytes), sum(requests), sum(presigns)
FROM gone GROUP BY day, location_id, media_type, traffic_class, delivery, network
ON CONFLICT ON CONSTRAINT uq_transfer_usage_records_dims DO UPDATE SET
    exact_bytes = kept.exact_bytes + EXCLUDED.exact_bytes,
    estimated_bytes = kept.estimated_bytes + EXCLUDED.estimated_bytes,
    requests = kept.requests + EXCLUDED.requests,
    presigns = kept.presigns + EXCLUDED.presigns
"""

# What a job's origin says, in the log's words (the same order as services/acquisition_log.py:origin_kind).
_ORIGIN = """
    CASE WHEN j.origin ->> 'kind' IN ('collection', 'watch_video', 'watch_playlist', 'quality_upgrade')
              THEN j.origin ->> 'kind'
         WHEN j.origin ->> 'workflow_id' IS NOT NULL THEN 'flow'
         WHEN j.origin ->> 'kind' IS NOT NULL THEN 'other'
         WHEN j.subscription_entry_id IS NOT NULL THEN 'subscription'
         WHEN j.import_entry_id IS NOT NULL THEN 'import'
         WHEN j.automatic THEN 'automatic'
         ELSE 'person' END
"""

# The end of each download the list still has.
SEED_ENDS = f"""
INSERT INTO acquisition_log (id, at, event, job_id, provider, media, failure_kind, attempt, seconds, bytes,
                             origin_kind, automatic, requester_id, track_id, recording_key, quality, basis)
SELECT gen_random_uuid(), j.finished_at, j.state, j.id, j.provider, j.media, j.failure_kind, NULLIF(j.attempts, 0),
       CASE WHEN j.started_at IS NOT NULL AND j.finished_at >= j.started_at AND j.state IN ('completed', 'failed')
            THEN LEAST(extract(epoch FROM j.finished_at - j.started_at), 2000000000)::int END,
       CASE WHEN j.state = 'completed' THEN f.size_bytes END,
       {_ORIGIN}, j.automatic, j.requested_by_id, j.result_track_id, 't:' || j.result_track_id,
       CASE WHEN j.state = 'completed' AND f.id IS NOT NULL THEN jsonb_strip_nulls(jsonb_build_object(
            'codec', f.codec, 'lossless', f.lossless, 'bitrate_kbps', f.bitrate_kbps,
            'sample_rate_hz', f.sample_rate_hz, 'bit_depth', f.bit_depth)) END,
       'backfilled'
FROM download_jobs j
LEFT JOIN LATERAL (
    SELECT a.* FROM audio_files a
    WHERE j.media = 'audio' AND a.track_id = j.result_track_id
      AND a.source_key = j.provider || ':' || j.source_kind || ':' || j.source_id
    ORDER BY a.status = 'present' DESC, a.created_at LIMIT 1
) f ON true
WHERE j.finished_at IS NOT NULL AND j.state IN ('completed', 'failed', 'skipped', 'cancelled')
"""  # noqa: S608 - constants above

SEED_REQUESTS = f"""
INSERT INTO acquisition_log (id, at, event, job_id, provider, media, origin_kind, automatic, requester_id, basis)
SELECT gen_random_uuid(), j.created_at, 'requested', j.id, j.provider, j.media, {_ORIGIN}, j.automatic,
       j.requested_by_id, 'backfilled'
FROM download_jobs j
"""  # noqa: S608 - constants above

# Acquired files whose download was cleared from the list: that they arrived, when, from where and how large. Nothing
# else about the download is known, so nothing else is written.
SEED_FILES = """
INSERT INTO acquisition_log (id, at, event, provider, media, bytes, origin_kind, track_id, recording_key, quality, basis)
SELECT gen_random_uuid(), a.acquired_at, 'completed', split_part(a.source_key, ':', 1), 'audio', a.size_bytes,
       'unknown', a.track_id, 't:' || a.track_id,
       jsonb_strip_nulls(jsonb_build_object('codec', a.codec, 'lossless', a.lossless, 'bitrate_kbps', a.bitrate_kbps,
            'sample_rate_hz', a.sample_rate_hz, 'bit_depth', a.bit_depth)), 'backfilled'
FROM audio_files a
WHERE a.source_key IS NOT NULL AND a.acquired_at IS NOT NULL AND split_part(a.source_key, ':', 1) <> ''
  AND length(split_part(a.source_key, ':', 1)) <= 32
  AND NOT EXISTS (
    SELECT 1 FROM download_jobs j
    WHERE j.media = 'audio' AND j.state = 'completed' AND j.finished_at IS NOT NULL
      AND j.result_track_id = a.track_id
      AND a.source_key = j.provider || ':' || j.source_kind || ':' || j.source_id)
"""


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "server_metric_days",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("metric", sa.String(24), nullable=False),
        sa.Column("d1", sa.String(160), server_default="", nullable=False),
        sa.Column("d2", sa.String(160), server_default="", nullable=False),
        sa.Column("d3", sa.String(160), server_default="", nullable=False),
        sa.Column("count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("sum_ms", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("max_ms", sa.BigInteger(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("day", "metric", "d1", "d2", "d3", name=op.f("pk_server_metric_days")),
    )
    op.create_index("ix_server_metric_days_metric_day", "server_metric_days", ["metric", "day"])

    op.create_table(
        "storage_category_days",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("category", sa.String(24), nullable=False),
        sa.Column("location_id", sa.UUID(), nullable=True),
        sa.Column("bytes", sa.BigInteger(), nullable=True),
        sa.Column("objects", sa.BigInteger(), nullable=True),
        sa.Column("unsized", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("basis", sa.String(12), nullable=False),
        sa.Column("measured_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(_in("category", CATEGORIES), name=op.f("ck_storage_category_days_category")),
        sa.CheckConstraint(_in("basis", SIZE_BASES), name=op.f("ck_storage_category_days_basis")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_storage_category_days")),
        sa.UniqueConstraint("day", "category", "location_id", name="uq_storage_category_days_dims",
                            postgresql_nulls_not_distinct=True),
    )  # fmt: skip

    op.create_table(
        "library_snapshots",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("root_id", sa.UUID(), nullable=True),
        sa.Column("data", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["root_id"], ["library_roots.id"], ondelete="CASCADE",
                                name=op.f("fk_library_snapshots_root_id_library_roots")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_library_snapshots")),
        sa.UniqueConstraint("day", "root_id", name="uq_library_snapshots_day_root",
                            postgresql_nulls_not_distinct=True),
    )  # fmt: skip
    op.create_index("ix_library_snapshots_root", "library_snapshots", ["root_id"],
                    postgresql_where=sa.text("root_id IS NOT NULL"))  # fmt: skip

    op.create_table(
        "acquisition_log",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("event", sa.String(12), nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("module_id", sa.String(100), nullable=True),
        sa.Column("media", sa.String(8), server_default="audio", nullable=False),
        sa.Column("failure_kind", sa.String(16), nullable=True),
        sa.Column("attempt", sa.SmallInteger(), nullable=True),
        sa.Column("seconds", sa.Integer(), nullable=True),
        sa.Column("bytes", sa.BigInteger(), nullable=True),
        sa.Column("origin_kind", sa.String(24), server_default="person", nullable=False),
        sa.Column("automatic", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("requester_id", sa.UUID(), nullable=True),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("recording_key", sa.String(80), nullable=True),
        sa.Column("quality", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("basis", sa.String(12), server_default="recorded", nullable=False),
        sa.CheckConstraint(_in("event", EVENTS), name=op.f("ck_acquisition_log_event")),
        sa.CheckConstraint(_in("basis", LOG_BASES), name=op.f("ck_acquisition_log_basis")),
        sa.ForeignKeyConstraint(["requester_id"], ["users.id"], ondelete="SET NULL",
                                name=op.f("fk_acquisition_log_requester_id_users")),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], ondelete="SET NULL",
                                name=op.f("fk_acquisition_log_track_id_tracks")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_acquisition_log")),
    )  # fmt: skip
    op.execute(SEED_REQUESTS)
    op.execute(SEED_ENDS)
    op.execute(SEED_FILES)
    op.create_index("ix_acquisition_log_at", "acquisition_log", ["at"])
    op.create_index("ix_acquisition_log_job", "acquisition_log", ["job_id"],
                    postgresql_where=sa.text("job_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_acquisition_log_requester", "acquisition_log", ["requester_id", "at"],
                    postgresql_where=sa.text("requester_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_acquisition_log_track", "acquisition_log", ["track_id"],
                    postgresql_where=sa.text("track_id IS NOT NULL"))  # fmt: skip

    op.create_table(
        "video_plays",
        sa.Column("video_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("plays", sa.Integer(), server_default="1", nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["video_id"], ["music_videos.id"], ondelete="CASCADE",
                                name=op.f("fk_video_plays_video_id_music_videos")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE",
                                name=op.f("fk_video_plays_user_id_users")),
        sa.PrimaryKeyConstraint("video_id", "user_id", name=op.f("pk_video_plays")),
    )  # fmt: skip
    op.create_index("ix_video_plays_user", "video_plays", ["user_id", "last_at"])

    op.add_column("artwork", sa.Column("size_bytes", sa.BigInteger(), nullable=True))
    op.add_column("devices", sa.Column("group_name", sa.String(64), nullable=True))
    op.add_column("devices", sa.Column("hidden_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(FORGET_GONE)


def downgrade() -> None:
    op.drop_column("devices", "hidden_at")
    op.drop_column("devices", "group_name")
    op.drop_column("artwork", "size_bytes")
    op.drop_table("video_plays")
    op.drop_table("acquisition_log")
    op.drop_table("library_snapshots")
    op.drop_table("storage_category_days")
    op.drop_table("server_metric_days")
