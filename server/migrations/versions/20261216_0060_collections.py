"""collections (Phase 35, Sonara Collections): catalog release groups, editions and tracklists that link to owned
albums, provider references, shared recording matches, collections with requirements, shares, profiles, history and
milestones, edition statistics, missing recordings and collection jobs; monitoring columns on followed artists;
album edition columns and the album_type check that allows "remix"; tracks.collections_checked_at;
external_recordings.musicbrainz_recording_id; discovery_wishlist.missing_recording_id; download_jobs.origin;
permissions collections.use and collections.manage

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-16 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies (sonara/services/permissions.py and sonara/models/collections.py at this revision).
PERMISSIONS = (
    (
        "collections.use",
        "Create personal collections, monitor artists within the limits, and use collection profiles (Sonara "
        "Collections).",
        ("admin", "library_manager", "user"),
    ),
    (
        "collections.manage",
        "Manage shared and system collections, everyone's collection profiles and recording match reviews of "
        "shared collections.",
        ("admin", "library_manager"),
    ),
)
OLD_ALBUM_TYPES = ("album", "single", "ep", "compilation", "live", "soundtrack", "other")
NEW_ALBUM_TYPES = ("album", "single", "ep", "compilation", "live", "soundtrack", "remix", "other")
RELEASE_PRIMARY_TYPES = ("album", "single", "ep", "broadcast", "other")
EDITION_STATUSES = ("official", "promotion", "bootleg", "pseudo", "withdrawn", "cancelled")
CATALOG_STATES = ("complete", "partial", "provisional", "error")
REFERENCE_KINDS = ("artist", "release_group", "release")
REFERENCE_STATES = ("pending", "ok", "not_found", "error")
MATCH_STATES = ("verified", "high_confidence", "possible", "conflicting", "rejected", "review")
COLLECTION_KINDS = ("artist", "release", "release_group", "recording_set", "version_set", "video_set", "dynamic",
                    "custom")  # fmt: skip
MONITORING_MODES = ("disabled", "manual", "selected", "studio", "existing", "future", "full", "completionist",
                    "custom")  # fmt: skip
ACQUISITION_MODES = ("disabled", "suggest", "ask", "wishlist", "auto")
COLLECTION_ORIGINS = ("user", "template", "import", "registry", "flow", "module", "enrollment")
REQUIREMENT_KINDS = ("recording", "edition_track", "composition", "video")
REQUIREMENT_STATES = ("eligible", "excluded", "ignored")
SATISFACTIONS = ("owned", "owned_quality_fail", "unverified", "missing")
REQUIREMENT_SOURCES = ("catalog", "user", "rule", "import", "module", "flow")
PROFILE_ORIGINS = ("user", "official", "template", "import", "registry")
MISSING_STATUSES = ("missing", "searching", "candidate_found", "review", "awaiting_approval", "wishlisted", "queued",
                    "acquiring", "processing", "verifying", "completed", "unavailable", "temporarily_unavailable",
                    "failed", "ignored", "excluded")  # fmt: skip
MISSING_DECISIONS = ("approved", "rejected", "ignored", "restored")
JOB_KINDS = ("scan", "refresh", "preview", "complete", "replicate", "report", "import", "export", "cleanup_preview",
             "cleanup", "reconcile")  # fmt: skip
JOB_STATES = ("queued", "running", "ready", "completed", "failed", "cancelled")
NEW_TABLES = ("collection_jobs", "release_edition_stats", "collection_milestones", "collection_history",
              "collection_requirements", "missing_recordings", "collection_shares", "collections",
              "collection_profiles", "recording_matches", "external_catalog_references", "release_edition_tracks",
              "release_editions", "release_groups")  # fmt: skip


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, postgresql.JSONB(), server_default=sa.text(default), nullable=False)


def _varchars(name: str, size: int) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, postgresql.ARRAY(sa.String(size)), server_default=sa.text("'{}'::varchar[]"),
                     nullable=False)  # fmt: skip


def _ts(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True))


def _created() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _updated() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _fk(name: str, target: str, ondelete: str, *, nullable: bool = True) -> sa.Column:  # type: ignore[type-arg]
    # Postgres names the constraint <table>_<column>_fkey, as in the other migrations
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable)


def _check(table: str, name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(f"ck_{table}_{name}"))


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

    # --- catalog ----------------------------------------------------------------------------------------------
    t = "release_groups"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("title_key", sa.String(500), nullable=False),
        _fk("artist_id", "artists.id", "SET NULL"),
        sa.Column("artist_name", sa.String(500)),
        sa.Column("musicbrainz_artist_id", sa.Uuid()),
        sa.Column("musicbrainz_release_group_id", sa.Uuid()),
        sa.Column("primary_type", sa.String(16)),
        _varchars("secondary_types", 24),
        sa.Column("first_release_date", sa.String(10)),
        sa.Column("first_release_year", sa.SmallInteger()),
        _json("provenance"),
        _json("user_overrides"),
        _ts("verified_at"),
        _ts("refreshed_at"),
        _created(),
        _updated(),
        _check(t, "primary_type", f"primary_type IS NULL OR {_in('primary_type', RELEASE_PRIMARY_TYPES)}"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_release_groups_mb", t, ["musicbrainz_release_group_id"], unique=True,
                    postgresql_where=sa.text("musicbrainz_release_group_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_release_groups_artist", t, ["artist_id", "first_release_year"])
    op.create_index("ix_release_groups_mb_artist", t, ["musicbrainz_artist_id"])
    op.create_index("ix_release_groups_title_key", t, ["title_key"])

    t = "release_editions"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("release_group_id", "release_groups.id", "SET NULL"),
        _fk("album_id", "albums.id", "SET NULL"),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("artist_name", sa.String(500)),
        sa.Column("edition_label", sa.String(200)),
        _varchars("edition_kinds", 16),
        sa.Column("status", sa.String(16)),
        sa.Column("country", sa.String(8)),
        sa.Column("language", sa.String(8)),
        sa.Column("release_date", sa.String(10)),
        sa.Column("release_year", sa.SmallInteger()),
        sa.Column("barcode", sa.String(32)),
        _varchars("formats", 24),
        sa.Column("disc_count", sa.SmallInteger()),
        sa.Column("track_count", sa.SmallInteger()),
        sa.Column("artwork_url", sa.Text()),
        sa.Column("musicbrainz_release_id", sa.Uuid()),
        sa.Column("catalog_state", sa.String(16), server_default="provisional", nullable=False),
        _json("provenance"),
        _json("user_overrides"),
        _ts("verified_at"),
        _ts("refreshed_at"),
        _created(),
        _updated(),
        _check(t, "status", f"status IS NULL OR {_in('status', EDITION_STATUSES)}"),
        _check(t, "catalog_state", _in("catalog_state", CATALOG_STATES)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_release_editions_album", t, ["album_id"], unique=True,
                    postgresql_where=sa.text("album_id IS NOT NULL"))  # fmt: skip
    op.create_index("uq_release_editions_mb", t, ["musicbrainz_release_id"], unique=True,
                    postgresql_where=sa.text("musicbrainz_release_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_release_editions_group", t, ["release_group_id"])
    op.create_index("ix_release_editions_barcode", t, ["barcode"])

    t = "release_edition_tracks"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("edition_id", "release_editions.id", "CASCADE", nullable=False),
        sa.Column("disc_number", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("number_text", sa.String(16)),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("artist_name", sa.String(500)),
        sa.Column("length_ms", sa.Integer()),
        sa.Column("isrc", sa.String(15)),
        _varchars("isrcs", 15),
        sa.Column("musicbrainz_recording_id", sa.Uuid()),
        sa.Column("musicbrainz_track_id", sa.Uuid()),
        _fk("external_recording_id", "external_recordings.id", "SET NULL"),
        sa.Column("is_bonus", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("media_kind", sa.String(8), server_default="audio", nullable=False),
        sa.Column("identity_key", sa.String(200), nullable=False),
        _created(),
        _check(t, "media_kind", _in("media_kind", ("audio", "video"))),
        _check(t, "position", "disc_number >= 1 AND position >= 1"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_release_edition_tracks_position", t, ["edition_id", "disc_number", "position"], unique=True)
    op.create_index("ix_release_edition_tracks_identity", t, ["identity_key"])
    op.create_index("ix_release_edition_tracks_mb_recording", t, ["musicbrainz_recording_id"])
    op.create_index("ix_release_edition_tracks_isrc", t, ["isrc"])

    t = "external_catalog_references"
    op.create_table(
        t,
        sa.Column("provider", sa.String(24), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("external_id", sa.String(200), nullable=False),
        _fk("artist_id", "artists.id", "SET NULL"),
        _fk("release_group_id", "release_groups.id", "CASCADE"),
        _fk("edition_id", "release_editions.id", "CASCADE"),
        sa.Column("name", sa.String(500)),
        sa.Column("url", sa.Text()),
        sa.Column("state", sa.String(16), server_default="pending", nullable=False),
        _ts("fetched_at"),
        _ts("last_attempt_at"),
        _ts("next_refresh_at"),
        sa.Column("etag", sa.String(200)),
        sa.Column("last_error", sa.Text()),
        sa.Column("failures", sa.SmallInteger(), server_default="0", nullable=False),
        _created(),
        _check(t, "kind", _in("kind", REFERENCE_KINDS)),
        _check(t, "state", _in("state", REFERENCE_STATES)),
        sa.PrimaryKeyConstraint("provider", "kind", "external_id", name=f"pk_{t}"),
    )
    op.create_index("ix_external_catalog_references_due", t, ["kind", "next_refresh_at"])
    op.create_index("ix_external_catalog_references_artist", t, ["artist_id"])
    op.create_index("ix_external_catalog_references_group", t, ["release_group_id"])
    op.create_index("ix_external_catalog_references_edition", t, ["edition_id"])

    t = "recording_matches"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("identity_key", sa.String(200), nullable=False),
        _fk("external_recording_id", "external_recordings.id", "SET NULL"),
        _fk("edition_track_id", "release_edition_tracks.id", "SET NULL"),
        _fk("track_id", "tracks.id", "CASCADE", nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("confidence", sa.Float()),
        sa.Column("method", sa.String(32)),
        _json("evidence"),
        sa.Column("origin", sa.String(8), server_default="auto", nullable=False),
        sa.Column("module_id", sa.String(64)),
        _fk("reviewed_by_id", "users.id", "SET NULL"),
        _ts("reviewed_at"),
        _created(),
        _updated(),
        _check(t, "state", _in("state", MATCH_STATES)),
        _check(t, "origin", _in("origin", ("auto", "user", "module"))),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_recording_matches_pair", t, ["identity_key", "track_id"], unique=True)
    op.create_index("ix_recording_matches_track", t, ["track_id"])
    op.create_index("ix_recording_matches_review", t, ["state", "updated_at"],
                    postgresql_where=sa.text("state IN ('review', 'conflicting', 'possible')"))  # fmt: skip

    # --- collections ------------------------------------------------------------------------------------------
    t = "collection_profiles"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("owner_id", "users.id", "CASCADE"),
        _fk("created_by_id", "users.id", "SET NULL"),
        sa.Column("scope", sa.String(16), server_default="personal", nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text()),
        _json("settings"),
        sa.Column("official_key", sa.String(64)),
        sa.Column("origin", sa.String(16), server_default="user", nullable=False),
        sa.Column("needs_review", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _ts("reviewed_at"),
        _created(),
        _updated(),
        _check(t, "scope", _in("scope", ("personal", "system"))),
        _check(t, "owner_scope", "(scope = 'system') = (owner_id IS NULL)"),
        _check(t, "origin", _in("origin", PROFILE_ORIGINS)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("ix_collection_profiles_owner", t, ["owner_id"])
    op.create_index("uq_collection_profiles_official", t, ["official_key"], unique=True,
                    postgresql_where=sa.text("official_key IS NOT NULL"))  # fmt: skip

    t = "collections"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("owner_id", "users.id", "CASCADE"),
        _fk("created_by_id", "users.id", "SET NULL"),
        sa.Column("scope", sa.String(16), server_default="personal", nullable=False),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text()),
        _fk("artwork_id", "artwork.id", "SET NULL"),
        sa.Column("artwork_url", sa.Text()),
        _fk("artist_id", "artists.id", "SET NULL"),
        _fk("album_id", "albums.id", "SET NULL"),
        _fk("release_group_id", "release_groups.id", "SET NULL"),
        _fk("edition_id", "release_editions.id", "SET NULL"),
        _json("definition"),
        _fk("profile_id", "collection_profiles.id", "SET NULL"),
        sa.Column("monitoring", sa.String(16), server_default="disabled", nullable=False),
        sa.Column("acquisition_mode", sa.String(16), server_default="disabled", nullable=False),
        sa.Column("state", sa.String(16), server_default="active", nullable=False),
        _ts("state_changed_at"),
        sa.Column("origin", sa.String(16), server_default="user", nullable=False),
        sa.Column("needs_review", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        *(sa.Column(f"{name}_count", sa.Integer(), server_default="0", nullable=False)
          for name in ("eligible", "satisfied", "owned", "playable", "quality_ok", "replicated", "unverified",
                       "missing", "excluded")),
        _json("stats"),
        sa.Column("provisional", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _ts("stats_at"),
        _ts("refreshed_at"),
        _created(),
        _updated(),
        _check(t, "scope", _in("scope", ("personal", "shared", "system"))),
        _check(t, "owner_scope", "(scope = 'system') = (owner_id IS NULL)"),
        _check(t, "kind", f"{_in('kind', COLLECTION_KINDS)} OR kind LIKE 'module:%'"),
        _check(t, "monitoring", _in("monitoring", MONITORING_MODES)),
        _check(t, "acquisition_mode", _in("acquisition_mode", ACQUISITION_MODES)),
        _check(t, "state", _in("state", ("active", "paused", "archived"))),
        _check(t, "origin", _in("origin", COLLECTION_ORIGINS)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )  # fmt: skip
    op.create_index("ix_collections_owner", t, ["owner_id", "state"])
    op.create_index("ix_collections_scope", t, ["scope", "name"])
    for column, name in (("artist_id", "artist"), ("album_id", "album"), ("release_group_id", "release_group"),
                         ("edition_id", "edition"), ("profile_id", "profile")):  # fmt: skip
        op.create_index(f"ix_collections_{name}", t, [column])

    t = "collection_shares"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("collection_id", "collections.id", "CASCADE", nullable=False),
        _fk("user_id", "users.id", "CASCADE"),
        sa.Column("role_code", sa.String(32)),
        sa.Column("access", sa.String(8), nullable=False),
        _created(),
        sa.ForeignKeyConstraint(["role_code"], ["roles.code"], ondelete="CASCADE", onupdate="CASCADE"),
        _check(t, "access", _in("access", ("view", "edit"))),
        _check(t, "one_target", "(user_id IS NULL) <> (role_code IS NULL)"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_collection_shares_user", t, ["collection_id", "user_id"], unique=True,
                    postgresql_where=sa.text("user_id IS NOT NULL"))  # fmt: skip
    op.create_index("uq_collection_shares_role", t, ["collection_id", "role_code"], unique=True,
                    postgresql_where=sa.text("role_code IS NOT NULL"))  # fmt: skip
    op.create_index("ix_collection_shares_user", t, ["user_id"])

    t = "missing_recordings"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("identity_key", sa.String(200), nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("artist_name", sa.String(500)),
        sa.Column("release_title", sa.String(500)),
        sa.Column("length_ms", sa.Integer()),
        sa.Column("isrc", sa.String(15)),
        sa.Column("musicbrainz_recording_id", sa.Uuid()),
        _fk("external_recording_id", "external_recordings.id", "SET NULL"),
        _fk("composition_id", "compositions.id", "SET NULL"),
        _fk("artist_id", "artists.id", "SET NULL"),
        _fk("edition_id", "release_editions.id", "SET NULL"),
        _fk("edition_track_id", "release_edition_tracks.id", "SET NULL"),
        sa.Column("required_version", sa.String(32)),
        _json("quality_constraint"),
        sa.Column("status", sa.String(24), server_default="missing", nullable=False),
        sa.Column("priority_score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("priority_override", sa.SmallInteger()),
        _json("source_candidates", "'[]'::jsonb"),
        sa.Column("candidate_confidence", sa.Float()),
        _fk("download_job_id", "download_jobs.id", "SET NULL"),
        _fk("resolved_track_id", "tracks.id", "SET NULL"),
        _ts("resolved_at"),
        sa.Column("discovered_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("discovery_source", sa.String(24)),
        _ts("last_searched_at"),
        _ts("next_retry_at"),
        sa.Column("search_count", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("empty_searches", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("failure", postgresql.JSONB()),
        sa.Column("deferred_reason", sa.String(48)),
        sa.Column("decision", sa.String(16)),
        _fk("decided_by_id", "users.id", "SET NULL"),
        _ts("decided_at"),
        _created(),
        _updated(),
        _check(t, "status", _in("status", MISSING_STATUSES)),
        _check(t, "decision", f"decision IS NULL OR {_in('decision', MISSING_DECISIONS)}"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_missing_recordings_identity", t, ["identity_key"], unique=True)
    op.create_index("ix_missing_recordings_due", t, ["status", "next_retry_at"])
    op.create_index("ix_missing_recordings_priority", t, ["status", "priority_score"])
    for column, name in (("resolved_track_id", "resolved_track"), ("download_job_id", "job"), ("isrc", "isrc"),
                         ("musicbrainz_recording_id", "mb_recording"), ("external_recording_id", "external"),
                         ("artist_id", "artist")):  # fmt: skip
        op.create_index(f"ix_missing_recordings_{name}", t, [column])

    t = "collection_requirements"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("collection_id", "collections.id", "CASCADE", nullable=False),
        sa.Column("requirement_key", sa.String(240), nullable=False),
        sa.Column("identity_key", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        _fk("edition_id", "release_editions.id", "SET NULL"),
        _fk("edition_track_id", "release_edition_tracks.id", "SET NULL"),
        _fk("external_recording_id", "external_recordings.id", "SET NULL"),
        _fk("composition_id", "compositions.id", "SET NULL"),
        _fk("track_id", "tracks.id", "SET NULL"),
        _fk("artist_id", "artists.id", "SET NULL"),
        sa.Column("title", sa.String(500)),
        sa.Column("artist_name", sa.String(500)),
        sa.Column("release_title", sa.String(500)),
        sa.Column("disc_number", sa.SmallInteger()),
        sa.Column("position", sa.SmallInteger()),
        sa.Column("length_ms", sa.Integer()),
        sa.Column("sort_key", sa.Integer(), server_default="0", nullable=False),
        _json("version_constraint"),
        _json("quality_constraint"),
        sa.Column("state", sa.String(16), server_default="eligible", nullable=False),
        sa.Column("exclusion_reason", sa.String(64)),
        _ts("state_changed_at"),
        _fk("decided_by_id", "users.id", "SET NULL"),
        sa.Column("satisfaction", sa.String(24), server_default="missing", nullable=False),
        _fk("satisfied_track_id", "tracks.id", "SET NULL"),
        _ts("satisfied_at"),
        _fk("match_id", "recording_matches.id", "SET NULL"),
        sa.Column("playable", sa.Boolean()),
        sa.Column("replicated", sa.Boolean()),
        _fk("missing_recording_id", "missing_recordings.id", "SET NULL"),
        sa.Column("priority_override", sa.SmallInteger()),
        sa.Column("source", sa.String(16), server_default="catalog", nullable=False),
        _ts("checked_at"),
        _created(),
        _updated(),
        _check(t, "kind", _in("kind", REQUIREMENT_KINDS)),
        _check(t, "state", _in("state", REQUIREMENT_STATES)),
        _check(t, "satisfaction", _in("satisfaction", SATISFACTIONS)),
        _check(t, "source", _in("source", REQUIREMENT_SOURCES)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_collection_requirements_key", t, ["collection_id", "requirement_key"], unique=True)
    op.create_index("ix_collection_requirements_state", t, ["collection_id", "state", "satisfaction"])
    for column, name in (("identity_key", "identity"), ("satisfied_track_id", "satisfied"), ("track_id", "track"),
                         ("missing_recording_id", "missing"), ("edition_id", "edition")):  # fmt: skip
        op.create_index(f"ix_collection_requirements_{name}", t, [column])

    t = "collection_history"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("collection_id", "collections.id", "SET NULL"),
        _fk("user_id", "users.id", "CASCADE"),
        _fk("actor_id", "users.id", "SET NULL"),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column("verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("count", sa.Integer(), server_default="1", nullable=False),
        _json("details"),
        _created(),
        _updated(),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("ix_collection_history_collection", t, ["collection_id", "created_at"])
    op.create_index("ix_collection_history_user", t, ["user_id", "created_at"])
    op.create_index("ix_collection_history_action", t, ["action", "created_at"])

    t = "collection_milestones"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("user_id", "users.id", "CASCADE", nullable=False),
        sa.Column("code", sa.String(48), nullable=False),
        _fk("collection_id", "collections.id", "SET NULL"),
        _fk("history_id", "collection_history.id", "SET NULL"),
        _json("details"),
        sa.Column("achieved_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_collection_milestones_code", t, ["user_id", "code"], unique=True)

    t = "release_edition_stats"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("edition_id", "release_editions.id", "CASCADE"),
        _fk("album_id", "albums.id", "CASCADE"),
        *(sa.Column(name, sa.SmallInteger(), server_default="0", nullable=False)
          for name in ("expected", "owned", "missing", "unverified", "quality_fail", "playable", "replicated")),
        sa.Column("provisional", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("dirty", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _ts("computed_at"),
        _check(t, "subject", "edition_id IS NOT NULL OR album_id IS NOT NULL"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )  # fmt: skip
    op.create_index("uq_release_edition_stats_edition", t, ["edition_id"], unique=True,
                    postgresql_where=sa.text("edition_id IS NOT NULL"))  # fmt: skip
    op.create_index("uq_release_edition_stats_album", t, ["album_id"], unique=True,
                    postgresql_where=sa.text("album_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_release_edition_stats_dirty", t, ["id"], postgresql_where=sa.text("dirty"))

    t = "collection_jobs"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        _fk("collection_id", "collections.id", "CASCADE"),
        _fk("created_by_id", "users.id", "SET NULL"),
        sa.Column("state", sa.String(16), server_default="queued", nullable=False),
        sa.Column("job_key", sa.String(200)),
        sa.Column("progress", sa.Float()),
        _json("params"),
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
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_collection_jobs_active_key", t, ["job_key"], unique=True,
                    postgresql_where=sa.text("job_key IS NOT NULL AND state IN ('queued', 'running', 'ready')"))  # fmt: skip
    op.create_index("ix_collection_jobs_collection", t, ["collection_id", "created_at"])
    op.create_index("ix_collection_jobs_state", t, ["state", "next_attempt_at"])

    # --- existing tables --------------------------------------------------------------------------------------
    # albums: the release group an album is an edition of, edition details, and the album_type check that refused
    # "remix" (which enrichment and the editor produce).
    op.add_column("albums", _fk("release_group_id", "release_groups.id", "SET NULL"))
    op.add_column("albums", sa.Column("edition_label", sa.String(200)))
    op.add_column("albums", sa.Column("release_status", sa.String(16)))
    op.add_column("albums", sa.Column("release_country", sa.String(8)))
    op.add_column("albums", sa.Column("barcode", sa.String(32)))
    op.create_index("ix_albums_mb_release_group", "albums", ["musicbrainz_release_group_id"])
    op.create_index("ix_albums_release_group", "albums", ["release_group_id"])
    op.drop_constraint(op.f("ck_albums_album_type"), "albums", type_="check")
    op.create_check_constraint(op.f("ck_albums_album_type"), "albums", _in("album_type", NEW_ALBUM_TYPES))

    # tracks: existing tracks count as checked (a new collection computes its requirements against the whole library
    # anyway); new tracks and identity changes are due for the batched reconcile.
    op.add_column("tracks", _ts("collections_checked_at"))
    op.execute("UPDATE tracks SET collections_checked_at = now()")
    op.create_index("ix_tracks_collections_unchecked", "tracks", ["id"],
                    postgresql_where=sa.text("collections_checked_at IS NULL"))  # fmt: skip

    # external recordings: the MusicBrainz recording id, filled from the identifiers that already name one
    op.add_column("external_recordings", sa.Column("musicbrainz_recording_id", sa.Uuid()))
    op.execute(
        "UPDATE external_recordings r SET musicbrainz_recording_id = x.mbid FROM ("
        " SELECT recording_id, min(external_id)::uuid AS mbid FROM external_recording_identifiers"
        " WHERE provider IN ('musicbrainz', 'listenbrainz')"
        " AND external_id ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
        " GROUP BY recording_id) x WHERE x.recording_id = r.id"
    )
    op.create_index("ix_external_recordings_mb_recording", "external_recordings", ["musicbrainz_recording_id"])

    # followed artists: monitoring as a mode of following ("disabled" keeps every existing follow as it is)
    op.add_column("followed_artists", sa.Column("monitoring", sa.String(16), server_default="disabled",
                                                nullable=False))  # fmt: skip
    op.add_column("followed_artists", _fk("profile_id", "collection_profiles.id", "SET NULL"))
    op.add_column("followed_artists", _fk("collection_id", "collections.id", "SET NULL"))
    op.add_column("followed_artists", sa.Column("musicbrainz_artist_id", sa.Uuid()))
    op.add_column("followed_artists", _varchars("release_types", 16))
    for flag in ("monitor_existing", "monitor_future", "monitor_alternatives", "monitor_videos"):
        op.add_column("followed_artists", sa.Column(flag, sa.Boolean(), server_default=sa.text("false"),
                                                    nullable=False))  # fmt: skip
    op.add_column("followed_artists", sa.Column("acquisition_mode", sa.String(16), server_default="disabled",
                                                nullable=False))  # fmt: skip
    op.add_column("followed_artists", _ts("monitoring_started_at"))
    op.add_column("followed_artists", _ts("monitoring_paused_at"))
    op.create_check_constraint(op.f("ck_followed_artists_monitoring"), "followed_artists", _in("monitoring", MONITORING_MODES))
    op.create_check_constraint(op.f("ck_followed_artists_acquisition_mode"), "followed_artists",
                               _in("acquisition_mode", ACQUISITION_MODES))  # fmt: skip
    # the stable identity of follows of library artists that have a MusicBrainz id (the oldest follow per person
    # and artist, should two names fold to one artist)
    op.execute(
        "UPDATE followed_artists f SET musicbrainz_artist_id = x.mbid FROM ("
        " SELECT DISTINCT ON (fa.user_id, a.musicbrainz_id) fa.id, a.musicbrainz_id AS mbid"
        " FROM followed_artists fa JOIN artists a ON a.id = fa.artist_id WHERE a.musicbrainz_id IS NOT NULL"
        " ORDER BY fa.user_id, a.musicbrainz_id, fa.created_at, fa.id) x WHERE x.id = f.id"
    )
    op.create_index("uq_followed_artists_mb", "followed_artists", ["user_id", "musicbrainz_artist_id"], unique=True,
                    postgresql_where=sa.text("musicbrainz_artist_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_followed_artists_monitored", "followed_artists", ["artist_id"],
                    postgresql_where=sa.text("monitoring <> 'disabled'"))  # fmt: skip

    # wishlist entries point at the shared missing recording; downloads remember who asked
    op.add_column("discovery_wishlist", _fk("missing_recording_id", "missing_recordings.id", "SET NULL"))
    op.create_index("ix_discovery_wishlist_missing", "discovery_wishlist", ["missing_recording_id"])
    op.add_column("download_jobs", sa.Column("origin", postgresql.JSONB()))


def downgrade() -> None:
    op.drop_column("download_jobs", "origin")
    op.drop_index("ix_discovery_wishlist_missing", table_name="discovery_wishlist")
    op.drop_column("discovery_wishlist", "missing_recording_id")

    op.drop_index("ix_followed_artists_monitored", table_name="followed_artists")
    op.drop_index("uq_followed_artists_mb", table_name="followed_artists")
    op.drop_constraint(op.f("ck_followed_artists_acquisition_mode"), "followed_artists", type_="check")
    op.drop_constraint(op.f("ck_followed_artists_monitoring"), "followed_artists", type_="check")
    for column in ("monitoring_paused_at", "monitoring_started_at", "acquisition_mode", "monitor_videos",
                   "monitor_alternatives", "monitor_future", "monitor_existing", "release_types",
                   "musicbrainz_artist_id", "collection_id", "profile_id", "monitoring"):  # fmt: skip
        op.drop_column("followed_artists", column)

    op.drop_index("ix_external_recordings_mb_recording", table_name="external_recordings")
    op.drop_column("external_recordings", "musicbrainz_recording_id")
    op.drop_index("ix_tracks_collections_unchecked", table_name="tracks")
    op.drop_column("tracks", "collections_checked_at")

    # albums typed Remix go back to "other" (the old check refuses "remix")
    op.drop_constraint(op.f("ck_albums_album_type"), "albums", type_="check")
    op.execute("UPDATE albums SET album_type = 'other' WHERE album_type = 'remix'")
    op.create_check_constraint(op.f("ck_albums_album_type"), "albums", _in("album_type", OLD_ALBUM_TYPES))
    op.drop_index("ix_albums_release_group", table_name="albums")
    op.drop_index("ix_albums_mb_release_group", table_name="albums")
    for column in ("barcode", "release_country", "release_status", "edition_label", "release_group_id"):
        op.drop_column("albums", column)

    for table in NEW_TABLES:
        op.drop_table(table)

    for code, _, _ in PERMISSIONS:
        op.execute(
            sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=code)
        )
        op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=code))
