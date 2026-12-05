"""quality (Phase 36, Sonara Quality): quality profiles and assignments, the per-recording quality status, the upgrade
watchlist and candidates, quality history, audio analysis results, audio integrity checks, protected audio backups and
quality jobs; the retired audio file status, the preferred file pin and the frozen media key version; technical
extras, integrity summary and metadata authority on audio files; protected copies, backup-only locations, the
audio_backups routing content type and the upgrade variant origin; collection_requirements.quality_state;
listening_events.delivered; the built-in alternate_mix version type; permissions quality.use and quality.manage

* ``audio_files``: ``status`` may be ``retired`` (an asset Sonara Quality replaced; never primary, scanned or
  streamed); ``superseded_by_id``; ``codec_profile``, ``bitrate_mode``, ``encoder``, ``channel_layout``;
  ``lossless_basis`` (``codec`` for every existing file with a known codec: that is what the flag rests on today);
  ``integrity_status`` (``unknown``), ``integrity_level``, ``integrity_checked_at``; ``metadata_authority`` (true);
  ``media_version``, backfilled in SQL with today's media key formula so no key changes (QM13).
* ``tracks.preferred_audio_file_id``: the chosen asset (null for every existing track: nothing changes).
* ``media_asset_locations.protected``/``retain_until``, ``storage_locations.playback_allowed`` (true).
* Nothing existing is deleted or rewritten except the backfills above.

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-18 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0067"
down_revision: str | None = "0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies (sonara/services/permissions.py, sonara/models/library.py, storage.py and quality.py at this revision).
PERMISSIONS = (
    (
        "quality.use",
        "See audio quality, analysis and upgrade information, keep personal quality profiles and request upgrades "
        "(Sonara Quality).",
        ("admin", "library_manager", "user"),
    ),
    (
        "quality.manage",
        "Manage shared quality profiles and assignments, approve upgrades and changes to shared audio assets, review "
        "suspected quality problems and manage backups of replaced assets.",
        ("admin", "library_manager"),
    ),
)
OLD_AUDIO_FILE_STATUSES = ("present", "missing", "unreadable")
AUDIO_FILE_STATUSES = ("present", "missing", "unreadable", "retired")
LOSSLESS_BASES = ("codec", "header", "decoded")
INTEGRITY_STATUSES = ("unknown", "ok", "warnings", "failed", "unavailable")
INTEGRITY_LEVELS = ("metadata", "container", "partial_decode", "full_decode", "checksum", "comprehensive")
BITRATE_MODES = ("cbr", "vbr", "abr", "unknown")
OLD_ROUTABLE = ("audio", "lossless", "archived", "video", "album_artwork", "artist_artwork", "backups",
                "acquisition_temp", "transcode_cache")  # fmt: skip
ROUTABLE = (*OLD_ROUTABLE, "audio_backups")
OLD_VARIANT_ORIGINS = ("import", "request", "bulk", "flow", "playback")
VARIANT_ORIGINS = (*OLD_VARIANT_ORIGINS, "upgrade")
REQUIREMENT_QUALITY_STATES = ("preferred", "acceptable", "temporary", "below_quality", "not_assessable",
                              "not_applicable")  # fmt: skip
PROFILE_SCOPES = ("personal", "system")
PROFILE_ORIGINS = ("user", "official", "template", "import", "registry")
ASSIGNMENT_TARGETS = ("server", "library_root", "genre", "artist", "album", "track", "collection")
TIER_KINDS = ("preferred", "acceptable", "temporary", "emergency", "rejected")
PROFILE_SOURCES = ("track", "album", "artist", "genre", "library_root", "server", "collection", "personal")
COMPLIANCE = ("preferred", "acceptable", "temporary", "below_minimum", "not_assessable", "unavailable", "no_profile")
MONITORING = ("off", "manual", "auto")
WATCH_STATUSES = ("active", "paused", "satisfied", "stopped", "exhausted")
WATCH_REASONS = ("temporary_fallback", "below_target", "integrity", "suspected_transcode", "mastering", "requested",
                 "collection", "flow")  # fmt: skip
CANDIDATE_SOURCES = ("provider", "inbox", "library", "duplicate", "module")
CANDIDATE_STATES = ("found", "excluded", "requested", "staged", "verified", "review", "approved", "promoting",
                    "promoted", "rejected", "failed", "expired")  # fmt: skip
HISTORY_OUTCOMES = ("ok", "failed", "cancelled", "skipped", "pending")
ANALYSIS_STATUSES = ("ok", "failed", "deferred")
AUTHENTICITY_VERDICTS = ("no_indicators", "possible_lossy_origin", "likely_lossy_origin", "confirmed_by_source",
                         "not_assessable")  # fmt: skip
INTEGRITY_RESULTS = ("ok", "warnings", "failed", "unavailable", "skipped")
INTEGRITY_FAILURES = ("unreadable_header", "no_audio_stream", "decode_errors", "truncated", "duration_mismatch",
                      "checksum_mismatch", "audio_md5_mismatch", "unsupported", "empty")  # fmt: skip
INTEGRITY_TRIGGERS = ("acquisition", "upgrade", "scan", "manual", "flow", "backup")
BACKUP_STATES = ("creating", "verified", "failed", "restoring", "restored", "expired", "deleted")
BACKUP_PROTECTIONS = ("protected", "standard")
BACKUP_REASONS = ("upgrade", "manual", "rollback_safety", "corruption_recovery")
JOB_KINDS = ("analyze", "analyze_scan", "verify", "verify_scan", "spectrogram", "classify", "search", "upgrade",
             "rollback", "backup", "backup_verify", "backup_cleanup", "variant_refresh", "optimize_preview",
             "report")  # fmt: skip
JOB_STATES = ("queued", "running", "pausing", "paused", "waiting", "ready", "completed", "failed", "cancelled")
JOB_STEPS = ("validating", "acquiring", "staged", "verifying", "analyzing", "matching", "comparing",
             "awaiting_approval", "backing_up", "registering", "switching", "confirming", "refreshing", "restoring",
             "finishing", "undoing")  # fmt: skip
JOB_WAITING_FOR = ("approval", "backup_location", "backup_capacity", "storage", "window", "budget", "acquisition")
ALTERNATE_MIX = {
    "slug": "alternate_mix",
    "name": "Alternate mix",
    "category": "release",
    "description": "The same performance mixed differently: a mono or stereo mix, a new mix of the original takes.",
    "position": 225,  # after Remastered (220), before Re-recorded (230)
}
NEW_TABLES = ("audio_backups", "audio_integrity_checks", "audio_analysis_results", "quality_history", "quality_jobs",
              "quality_upgrade_candidates", "quality_watchlist", "recording_quality_status",
              "quality_profile_assignments", "quality_profiles")  # fmt: skip
# The media key content version of services/library/media_key.py (computed_version), in SQL: the SHA-256 prefix when
# known, else sha256("etag:<etag>:<size>") for remote objects, else sha256("file:<size>:<mtime epoch seconds>").
MEDIA_VERSION_SQL = (
    "CASE WHEN content_hash IS NOT NULL AND length(content_hash) > 0 THEN substr(encode(content_hash, 'hex'), 1, 16) "
    "WHEN object_etag IS NOT NULL AND object_etag <> '' "
    "THEN substr(encode(sha256(convert_to('etag:' || object_etag || ':' || size_bytes::text, 'UTF8')), 'hex'), 1, 16) "
    "ELSE substr(encode(sha256(convert_to('file:' || size_bytes::text || ':' "
    "|| trunc(extract(epoch FROM mtime))::bigint::text, 'UTF8')), 'hex'), 1, 16) END"
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _null_or_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IS NULL OR {_in(column, values)}"


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, postgresql.JSONB(), server_default=sa.text(default), nullable=False)


def _ts(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True))


def _created() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _updated() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _flag(name: str, default: bool) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.Boolean(), server_default=sa.text("true" if default else "false"), nullable=False)


def _fk(name: str, target: str, ondelete: str, *, nullable: bool = True) -> sa.Column:  # type: ignore[type-arg]
    # Postgres names the constraint <table>_<column>_fkey, as in the other migrations
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable)


def _check(table: str, name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(f"ck_{table}_{name}"))


def _swap_check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, condition)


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

    # --- audio_files ------------------------------------------------------------------------------------------
    t = "audio_files"
    _swap_check(t, "status", _in("status", AUDIO_FILE_STATUSES))
    op.add_column(t, _fk("superseded_by_id", "audio_files.id", "SET NULL"))
    op.add_column(t, sa.Column("codec_profile", sa.String(32)))
    op.add_column(t, sa.Column("bitrate_mode", sa.String(8)))
    op.add_column(t, sa.Column("encoder", sa.String(100)))
    op.add_column(t, sa.Column("channel_layout", sa.String(32)))
    op.add_column(t, sa.Column("lossless_basis", sa.String(16)))
    op.add_column(t, sa.Column("integrity_status", sa.String(16), server_default="unknown", nullable=False))
    op.add_column(t, sa.Column("integrity_level", sa.String(16)))
    op.add_column(t, _ts("integrity_checked_at"))
    op.add_column(t, _flag("metadata_authority", True))
    op.add_column(t, sa.Column("media_version", sa.String(16)))
    op.create_check_constraint(op.f("ck_audio_files_lossless_basis"), t, _null_or_in("lossless_basis", LOSSLESS_BASES))
    op.create_check_constraint(op.f("ck_audio_files_integrity_status"), t, _in("integrity_status", INTEGRITY_STATUSES))
    op.create_check_constraint(op.f("ck_audio_files_integrity_level"), t,
                               _null_or_in("integrity_level", INTEGRITY_LEVELS))  # fmt: skip
    op.create_check_constraint(op.f("ck_audio_files_bitrate_mode"), t, _null_or_in("bitrate_mode", BITRATE_MODES))
    op.create_index("ix_audio_files_superseded_by", t, ["superseded_by_id"],
                    postgresql_where=sa.text("superseded_by_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_audio_files_integrity", t, ["integrity_status"],
                    postgresql_where=sa.text("integrity_status <> 'unknown'"))  # fmt: skip
    # Today's lossless flag rests on the codec name; the media key content version is frozen with today's formula
    # (before any checksum backfill can change it).
    op.execute("UPDATE audio_files SET lossless_basis = 'codec' WHERE codec <> 'unknown'")
    op.execute(f"UPDATE audio_files SET media_version = {MEDIA_VERSION_SQL}")  # noqa: S608 - a constant

    # --- tracks: the preferred file ---------------------------------------------------------------------------
    op.add_column("tracks", _fk("preferred_audio_file_id", "audio_files.id", "SET NULL"))
    op.create_index("ix_tracks_preferred_audio_file", "tracks", ["preferred_audio_file_id"],
                    postgresql_where=sa.text("preferred_audio_file_id IS NOT NULL"))  # fmt: skip

    # --- Sonara Storage ---------------------------------------------------------------------------------------
    op.add_column("media_asset_locations", _flag("protected", False))
    op.add_column("media_asset_locations", _ts("retain_until"))
    op.add_column("storage_locations", _flag("playback_allowed", True))
    _swap_check("storage_routing_rules", "content_type", _in("content_type", ROUTABLE))
    _swap_check("audio_variants", "origin", _in("origin", VARIANT_ORIGINS))

    # --- Collections, playback --------------------------------------------------------------------------------
    op.add_column("collection_requirements", sa.Column("quality_state", sa.String(16)))
    op.create_check_constraint(op.f("ck_collection_requirements_quality_state"), "collection_requirements",
                               _null_or_in("quality_state", REQUIREMENT_QUALITY_STATES))  # fmt: skip
    op.add_column("listening_events", sa.Column("delivered", postgresql.JSONB()))

    # --- the built-in alternate_mix version type ---------------------------------------------------------------
    # A type someone already created with this slug becomes the built-in one in place (its assignments stay).
    bind = op.get_bind()
    existing = bind.execute(sa.text("SELECT slug FROM recording_version_types WHERE slug = :slug"),
                            {"slug": ALTERNATE_MIX["slug"]}).first()  # fmt: skip
    if existing is None:
        bind.execute(sa.text(
            "INSERT INTO recording_version_types (slug, name, description, category, same_performance, builtin, "
            "browsable, position) VALUES (:slug, :name, :description, :category, true, true, true, :position)"
        ), ALTERNATE_MIX)  # fmt: skip
    else:
        bind.execute(sa.text(
            "UPDATE recording_version_types SET builtin = true, category = :category, same_performance = true, "
            "position = :position, module_id = NULL, active = true, "
            "description = COALESCE(description, :description) WHERE slug = :slug"
        ), ALTERNATE_MIX)  # fmt: skip

    # --- quality profiles and assignments ---------------------------------------------------------------------
    t = "quality_profiles"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("owner_id", "users.id", "CASCADE"),
        _fk("created_by_id", "users.id", "SET NULL"),
        sa.Column("scope", sa.String(16), server_default="system", nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text()),
        _json("settings"),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("official_key", sa.String(64)),
        sa.Column("origin", sa.String(16), server_default="user", nullable=False),
        _flag("needs_review", False),
        _ts("reviewed_at"),
        _created(),
        _updated(),
        _check(t, "scope", _in("scope", PROFILE_SCOPES)),
        _check(t, "owner_scope", "(scope = 'system') = (owner_id IS NULL)"),
        _check(t, "origin", _in("origin", PROFILE_ORIGINS)),
        _check(t, "version", "version >= 1"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("ix_quality_profiles_owner", t, ["owner_id"])
    op.create_index("uq_quality_profiles_official", t, ["official_key"], unique=True,
                    postgresql_where=sa.text("official_key IS NOT NULL"))  # fmt: skip

    t = "quality_profile_assignments"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("profile_id", "quality_profiles.id", "CASCADE", nullable=False),
        sa.Column("target_kind", sa.String(16), nullable=False),
        sa.Column("target_id", sa.Uuid()),
        sa.Column("priority", sa.SmallInteger(), server_default="0", nullable=False),
        _fk("assigned_by_id", "users.id", "SET NULL"),
        _created(),
        _check(t, "target_kind", _in("target_kind", ASSIGNMENT_TARGETS)),
        _check(t, "target", "(target_kind = 'server') = (target_id IS NULL)"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_quality_profile_assignments_target", t, ["target_kind", "target_id"], unique=True,
                    postgresql_where=sa.text("target_id IS NOT NULL"))  # fmt: skip
    op.create_index("uq_quality_profile_assignments_server", t, ["target_kind"], unique=True,
                    postgresql_where=sa.text("target_kind = 'server'"))  # fmt: skip
    op.create_index("ix_quality_profile_assignments_profile", t, ["profile_id"])

    # --- per-recording status ---------------------------------------------------------------------------------
    t = "recording_quality_status"
    op.create_table(
        t,
        _fk("track_id", "tracks.id", "CASCADE", nullable=False),
        _fk("assessed_audio_file_id", "audio_files.id", "SET NULL"),
        _fk("profile_id", "quality_profiles.id", "SET NULL"),
        sa.Column("profile_source", sa.String(16)),
        sa.Column("profile_version", sa.Integer()),
        sa.Column("tier_key", sa.String(32)),
        sa.Column("tier_rank", sa.SmallInteger()),
        sa.Column("tier_kind", sa.String(12)),
        sa.Column("desired_tier_rank", sa.SmallInteger()),
        sa.Column("compliance", sa.String(16), server_default="not_assessable", nullable=False),
        _json("dimensions"),
        _flag("temporary", False),
        _flag("accepted_permanently", False),
        _fk("accepted_by_id", "users.id", "SET NULL"),
        _ts("accepted_at"),
        sa.Column("pinned_mastering", sa.String(64)),
        sa.Column("monitoring", sa.String(12), server_default="off", nullable=False),
        _flag("upgrade_available", False),
        _flag("dirty", True),
        _ts("assessed_at"),
        sa.Column("analysis_version", sa.String(16)),
        _created(),
        _updated(),
        _check(t, "compliance", _in("compliance", COMPLIANCE)),
        _check(t, "tier_kind", _null_or_in("tier_kind", TIER_KINDS)),
        _check(t, "profile_source", _null_or_in("profile_source", PROFILE_SOURCES)),
        _check(t, "monitoring", _in("monitoring", MONITORING)),
        sa.PrimaryKeyConstraint("track_id", name=f"pk_{t}"),
    )
    op.create_index("ix_recording_quality_status_compliance", t, ["compliance"])
    op.create_index("ix_recording_quality_status_tier_kind", t, ["tier_kind"])
    op.create_index("ix_recording_quality_status_profile", t, ["profile_id"])
    op.create_index("ix_recording_quality_status_file", t, ["assessed_audio_file_id"])
    op.create_index("ix_recording_quality_status_upgrades", t, ["track_id"],
                    postgresql_where=sa.text("upgrade_available"))  # fmt: skip
    op.create_index("ix_recording_quality_status_dirty", t, ["track_id"], postgresql_where=sa.text("dirty"))

    # --- watchlist and candidates -----------------------------------------------------------------------------
    t = "quality_watchlist"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("track_id", "tracks.id", "CASCADE", nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column("reason", sa.String(24), server_default="requested", nullable=False),
        sa.Column("target_tier_rank", sa.SmallInteger()),
        _fk("requested_by_id", "users.id", "SET NULL"),
        _fk("requested_profile_id", "quality_profiles.id", "SET NULL"),
        _fk("collection_id", "collections.id", "SET NULL"),
        _flag("request_only", False),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("empty_searches", sa.SmallInteger(), server_default="0", nullable=False),
        _ts("last_searched_at"),
        _ts("next_search_at"),
        sa.Column("failure", postgresql.JSONB()),
        sa.Column("deferred_reason", sa.String(48)),
        sa.Column("stopped_reason", sa.String(48)),
        sa.Column("origin", postgresql.JSONB()),
        _created(),
        _updated(),
        _check(t, "status", _in("status", WATCH_STATUSES)),
        _check(t, "reason", _in("reason", WATCH_REASONS)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_quality_watchlist_track", t, ["track_id"], unique=True,
                    postgresql_where=sa.text("status IN ('active', 'paused')"))  # fmt: skip
    op.create_index("ix_quality_watchlist_due", t, ["status", "next_search_at"])
    op.create_index("ix_quality_watchlist_track", t, ["track_id"])
    op.create_index("ix_quality_watchlist_collection", t, ["collection_id"])

    t = "quality_upgrade_candidates"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("track_id", "tracks.id", "CASCADE", nullable=False),
        _fk("watch_id", "quality_watchlist.id", "SET NULL"),
        sa.Column("source", sa.String(12), nullable=False),
        sa.Column("provider", sa.String(32)),
        sa.Column("source_key", sa.String(200), nullable=False),
        sa.Column("url", sa.Text()),
        sa.Column("title", sa.String(500)),
        _json("claimed"),
        _json("match"),
        _json("measured"),
        _json("improvement"),
        sa.Column("state", sa.String(16), server_default="found", nullable=False),
        sa.Column("reason", sa.Text()),
        _flag("rejected_permanently", False),
        _fk("decided_by_id", "users.id", "SET NULL"),
        _ts("decided_at"),
        _fk("audio_file_id", "audio_files.id", "SET NULL"),
        _fk("related_track_id", "tracks.id", "SET NULL"),
        _fk("download_job_id", "download_jobs.id", "SET NULL"),
        _fk("inbox_item_id", "inbox_items.id", "SET NULL"),
        _ts("expires_at"),
        _created(),
        _updated(),
        _check(t, "source", _in("source", CANDIDATE_SOURCES)),
        _check(t, "state", _in("state", CANDIDATE_STATES)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_quality_upgrade_candidates_source", t, ["track_id", "source_key"], unique=True)
    op.create_index("ix_quality_upgrade_candidates_state", t, ["state", "updated_at"])
    for name, column in (("watch", "watch_id"), ("file", "audio_file_id"), ("related", "related_track_id"),
                         ("download", "download_job_id")):  # fmt: skip
        op.create_index(f"ix_quality_upgrade_candidates_{name}", t, [column])

    # --- jobs -------------------------------------------------------------------------------------------------
    t = "quality_jobs"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("state", sa.String(16), server_default="queued", nullable=False),
        sa.Column("step", sa.String(24)),
        sa.Column("waiting_for", sa.String(24)),
        sa.Column("job_key", sa.String(200)),
        _fk("track_id", "tracks.id", "SET NULL"),
        _fk("audio_file_id", "audio_files.id", "SET NULL"),
        _fk("candidate_id", "quality_upgrade_candidates.id", "SET NULL"),
        _fk("created_by_id", "users.id", "SET NULL"),
        sa.Column("progress", sa.Float()),
        _json("params"),
        _json("intent"),
        _json("result"),
        sa.Column("origin", postgresql.JSONB()),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        _ts("next_attempt_at"),
        sa.Column("worker_id", sa.String(128)),
        _ts("heartbeat_at"),
        sa.Column("error", sa.Text()),
        _ts("expires_at"),
        _created(),
        _ts("started_at"),
        _ts("finished_at"),
        _updated(),
        _check(t, "kind", _in("kind", JOB_KINDS)),
        _check(t, "state", _in("state", JOB_STATES)),
        _check(t, "step", _null_or_in("step", JOB_STEPS)),
        _check(t, "waiting_for", _null_or_in("waiting_for", JOB_WAITING_FOR)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_quality_jobs_active_key", t, ["job_key"], unique=True,
                    postgresql_where=sa.text("job_key IS NOT NULL AND state IN ('queued', 'running', 'pausing', "
                                             "'paused', 'waiting', 'ready')"))  # fmt: skip
    op.create_index("ix_quality_jobs_state", t, ["state", "next_attempt_at"])
    op.create_index("ix_quality_jobs_track", t, ["track_id", "created_at"])
    op.create_index("ix_quality_jobs_kind", t, ["kind", "created_at"])
    op.create_index("ix_quality_jobs_candidate", t, ["candidate_id"])

    # --- history ----------------------------------------------------------------------------------------------
    t = "quality_history"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("track_id", "tracks.id", "SET NULL"),
        sa.Column("audio_file_id", sa.Uuid()),  # no foreign key: the row outlives the file
        sa.Column("track_title", sa.String(500)),
        sa.Column("artist_name", sa.String(500)),
        sa.Column("action", sa.String(48), nullable=False),
        _fk("actor_id", "users.id", "SET NULL"),
        sa.Column("origin", postgresql.JSONB()),
        sa.Column("before", postgresql.JSONB()),
        sa.Column("after", postgresql.JSONB()),
        sa.Column("outcome", sa.String(16), server_default="ok", nullable=False),
        _flag("verified", False),
        sa.Column("count", sa.Integer(), server_default="1", nullable=False),
        _json("details"),
        _created(),
        _check(t, "outcome", _in("outcome", HISTORY_OUTCOMES)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("ix_quality_history_track", t, ["track_id", "created_at"])
    op.create_index("ix_quality_history_action", t, ["action", "created_at"])
    op.create_index("ix_quality_history_created", t, ["created_at"])
    op.create_index("ix_quality_history_actor", t, ["actor_id", "created_at"])

    # --- analysis and integrity -------------------------------------------------------------------------------
    t = "audio_analysis_results"
    op.create_table(
        t,
        _fk("audio_file_id", "audio_files.id", "CASCADE", nullable=False),
        sa.Column("algorithm_version", sa.SmallInteger(), nullable=False),
        sa.Column("content_version", sa.String(16)),
        sa.Column("status", sa.String(16), server_default="ok", nullable=False),
        sa.Column("error", sa.Text()),
        _json("measured"),
        _json("spectral"),
        _json("claims"),
        _json("diagnostics", "'[]'::jsonb"),
        sa.Column("authenticity", sa.String(24)),
        sa.Column("authenticity_confidence", sa.Float()),
        _json("authenticity_signals", "'[]'::jsonb"),
        sa.Column("authenticity_override", sa.String(24)),
        _fk("authenticity_override_by_id", "users.id", "SET NULL"),
        _ts("authenticity_override_at"),
        sa.Column("authenticity_override_note", sa.Text()),
        _fk("source_location_id", "storage_locations.id", "SET NULL"),
        sa.Column("elapsed_ms", sa.Integer()),
        _ts("analyzed_at"),
        _created(),
        _updated(),
        _check(t, "status", _in("status", ANALYSIS_STATUSES)),
        _check(t, "authenticity", _null_or_in("authenticity", AUTHENTICITY_VERDICTS)),
        _check(t, "authenticity_override", _null_or_in("authenticity_override", AUTHENTICITY_VERDICTS)),
        sa.PrimaryKeyConstraint("audio_file_id", name=f"pk_{t}"),
    )
    op.create_index("ix_audio_analysis_results_status", t, ["status", "algorithm_version"])
    op.create_index("ix_audio_analysis_results_authenticity", t, ["authenticity"])

    t = "audio_integrity_checks"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("audio_file_id", "audio_files.id", "SET NULL"),
        _fk("track_id", "tracks.id", "SET NULL"),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("failure", sa.String(24)),
        sa.Column("trigger", sa.String(16), server_default="manual", nullable=False),
        sa.Column("detail", sa.Text()),
        sa.Column("decoder_messages", sa.Integer()),
        sa.Column("measured_duration_ms", sa.Integer()),
        sa.Column("header_duration_ms", sa.Integer()),
        sa.Column("content_version", sa.String(16)),
        _fk("storage_check_id", "storage_integrity_checks.id", "SET NULL"),
        _fk("job_id", "quality_jobs.id", "SET NULL"),
        sa.Column("checked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _check(t, "level", _in("level", INTEGRITY_LEVELS)),
        _check(t, "result", _in("result", INTEGRITY_RESULTS)),
        _check(t, "failure", _null_or_in("failure", INTEGRITY_FAILURES)),
        _check(t, "trigger", _in("trigger", INTEGRITY_TRIGGERS)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("ix_audio_integrity_checks_file", t, ["audio_file_id", "checked_at"])
    op.create_index("ix_audio_integrity_checks_result", t, ["result", "checked_at"])
    op.create_index("ix_audio_integrity_checks_track", t, ["track_id"])

    # --- backups ----------------------------------------------------------------------------------------------
    t = "audio_backups"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("audio_file_id", "audio_files.id", "SET NULL"),
        _fk("track_id", "tracks.id", "SET NULL"),
        _fk("replacement_audio_file_id", "audio_files.id", "SET NULL"),
        _fk("copy_id", "media_asset_locations.id", "SET NULL"),
        _fk("location_id", "storage_locations.id", "SET NULL"),
        sa.Column("location_name", sa.String(100)),
        sa.Column("object_key", sa.Text()),
        _fk("original_root_id", "library_roots.id", "SET NULL"),
        sa.Column("original_relative_path", sa.Text()),
        sa.Column("original_tier", sa.String(32)),
        _json("original_quality"),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("source_sha256", sa.LargeBinary(32), nullable=False),
        sa.Column("backup_sha256", sa.LargeBinary(32)),
        _ts("verified_at"),
        sa.Column("verify_ok", sa.Boolean()),
        _flag("same_device", False),
        sa.Column("state", sa.String(16), server_default="creating", nullable=False),
        sa.Column("protection", sa.String(16), server_default="protected", nullable=False),
        _ts("retain_until"),
        _json("policy"),
        sa.Column("reason", sa.String(32), server_default="upgrade", nullable=False),
        _fk("created_by_id", "users.id", "SET NULL"),
        _fk("job_id", "quality_jobs.id", "SET NULL"),
        _ts("restored_at"),
        _ts("deleted_at"),
        _created(),
        _updated(),
        _check(t, "state", _in("state", BACKUP_STATES)),
        _check(t, "protection", _in("protection", BACKUP_PROTECTIONS)),
        _check(t, "reason", _in("reason", BACKUP_REASONS)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_audio_backups_live", t, ["audio_file_id"], unique=True,
                    postgresql_where=sa.text("state IN ('creating', 'verified', 'restoring')"))  # fmt: skip
    op.create_index("ix_audio_backups_retention", t, ["state", "retain_until"])
    op.create_index("ix_audio_backups_track", t, ["track_id"])
    op.create_index("ix_audio_backups_location", t, ["location_id"])
    op.create_index("ix_audio_backups_copy", t, ["copy_id"])


def downgrade() -> None:
    for table in NEW_TABLES:
        op.drop_table(table)

    # The alternate_mix type stays as an ordinary custom type when people used it; otherwise it goes.
    op.execute(
        "DELETE FROM recording_version_types WHERE slug = 'alternate_mix' AND NOT EXISTS "
        "(SELECT 1 FROM recording_version_assignments WHERE version_slug = 'alternate_mix')"
    )
    op.execute(
        "UPDATE recording_version_types SET builtin = false, position = 1000 WHERE slug = 'alternate_mix'"
    )

    op.drop_column("listening_events", "delivered")
    op.drop_constraint(op.f("ck_collection_requirements_quality_state"), "collection_requirements", type_="check")
    op.drop_column("collection_requirements", "quality_state")

    # Variants made for upgrades count as requested ones; rules routing backups of replaced audio go (the old check
    # refuses both).
    op.drop_constraint(op.f("ck_audio_variants_origin"), "audio_variants", type_="check")
    op.execute("UPDATE audio_variants SET origin = 'request' WHERE origin = 'upgrade'")
    op.create_check_constraint(op.f("ck_audio_variants_origin"), "audio_variants", _in("origin", OLD_VARIANT_ORIGINS))
    op.drop_constraint(op.f("ck_storage_routing_rules_content_type"), "storage_routing_rules", type_="check")
    op.execute("DELETE FROM storage_routing_rules WHERE content_type = 'audio_backups'")
    op.create_check_constraint(op.f("ck_storage_routing_rules_content_type"), "storage_routing_rules",
                               _in("content_type", OLD_ROUTABLE))  # fmt: skip
    op.drop_column("storage_locations", "playback_allowed")
    op.drop_column("media_asset_locations", "retain_until")
    op.drop_column("media_asset_locations", "protected")

    op.drop_index("ix_tracks_preferred_audio_file", table_name="tracks")
    op.drop_column("tracks", "preferred_audio_file_id")

    t = "audio_files"
    op.drop_index("ix_audio_files_integrity", table_name=t)
    op.drop_index("ix_audio_files_superseded_by", table_name=t)
    for name in ("bitrate_mode", "integrity_level", "integrity_status", "lossless_basis"):
        op.drop_constraint(op.f(f"ck_audio_files_{name}"), t, type_="check")
    for column in ("media_version", "metadata_authority", "integrity_checked_at", "integrity_level",
                   "integrity_status", "lossless_basis", "channel_layout", "encoder", "bitrate_mode",
                   "codec_profile", "superseded_by_id"):  # fmt: skip
        op.drop_column(t, column)
    # retired assets become missing files (the old check refuses "retired"); nothing is deleted
    op.drop_constraint(op.f("ck_audio_files_status"), t, type_="check")
    op.execute("UPDATE audio_files SET status = 'missing', missing_since = COALESCE(missing_since, now()) "
               "WHERE status = 'retired'")  # fmt: skip
    op.create_check_constraint(op.f("ck_audio_files_status"), t, _in("status", OLD_AUDIO_FILE_STATUSES))

    for code, _, _ in PERMISSIONS:
        op.execute(
            sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=code)
        )
        op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=code))
