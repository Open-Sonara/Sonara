"""Sonara Collections (Phase 35, spec §51): catalog knowledge that links to the owned library, collections of
requirements, shared recording matches and missing recordings.

``artists``, ``albums``, ``tracks`` and ``audio_files`` stay the only owned catalog. Everything here either describes
the outside world (release groups, editions and their tracklists, provider references) and *links to* owned rows, or
records what someone wants (collections, requirements) and what Sonara found (matches, missing recordings). Nothing
here owns media: removing any of it never deletes files.

Identity strings (``identity_key``, ``requirement_key``) are built by ``sonara.services.collections.keys`` only.
Foreign keys into ``tracks``, ``albums`` and ``artists`` are ``SET NULL`` or ``CASCADE`` (scans prune orphans with raw
SQL), and the duplicate and album merges re-key them (``services/collections/merges.py``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# --- vocabularies (the migration keeps frozen copies; services import these) ------------------------------------

RELEASE_PRIMARY_TYPES = ("album", "single", "ep", "broadcast", "other")
EDITION_STATUSES = ("official", "promotion", "bootleg", "pseudo", "withdrawn", "cancelled")
CATALOG_STATES = ("complete", "partial", "provisional", "error")
MEDIA_KINDS = ("audio", "video")
# Phase 37 (Sonara Watch): label, work (composition), feed, channel, search and module references, watched through
# monitoring_targets and refreshed by the same pass
REFERENCE_KINDS = (
    "artist",
    "release_group",
    "release",
    "label",
    "work",
    "credits",
    "feed",
    "channel",
    "search",
    "module",
)
REFERENCE_STATES = ("pending", "ok", "not_found", "error")
MATCH_STATES = ("verified", "high_confidence", "possible", "conflicting", "rejected", "review")
MATCH_ORIGINS = ("auto", "user", "module")
COLLECTION_SCOPES = ("personal", "shared", "system")
COLLECTION_KINDS = ("artist", "release", "release_group", "recording_set", "version_set", "video_set", "dynamic",
                    "custom")  # fmt: skip
MODULE_KIND_PREFIX = "module:"  # module-registered kinds: module:<module id>:<key>
COLLECTION_STATES = ("active", "paused", "archived")
MONITORING_MODES = ("disabled", "manual", "selected", "studio", "existing", "future", "full", "completionist",
                    "custom")  # fmt: skip
# The acquisition vocabulary of external_discovery/policy.py (MODES), reused as is.
ACQUISITION_MODES = ("disabled", "suggest", "ask", "wishlist", "auto")
# "migration" (Phase 38, migration 0077): made by Sonara Migration; "import" stays the portable-file importer.
# "blend" (Phase 42, migration 0093): made for a Blend
COLLECTION_ORIGINS = (
    "user",
    "template",
    "import",
    "registry",
    "flow",
    "module",
    "enrollment",
    "migration",
    "blend",
)
SHARE_ACCESS = ("view", "edit")
REQUIREMENT_KINDS = ("recording", "edition_track", "composition", "video")
REQUIREMENT_STATES = ("eligible", "excluded", "ignored")
SATISFACTIONS = ("owned", "owned_quality_fail", "unverified", "missing")
REQUIREMENT_SOURCES = ("catalog", "user", "rule", "import", "module", "flow", "migration", "blend")
PROFILE_SCOPES = ("personal", "system")
PROFILE_ORIGINS = ("user", "official", "template", "import", "registry", "migration")
MISSING_STATUSES = ("missing", "searching", "candidate_found", "review", "awaiting_approval", "wishlisted", "queued",
                    "acquiring", "processing", "verifying", "completed", "unavailable", "temporarily_unavailable",
                    "failed", "ignored", "excluded")  # fmt: skip
MISSING_OPEN = tuple(s for s in MISSING_STATUSES if s not in ("completed", "ignored", "excluded"))
MISSING_DECISIONS = ("approved", "rejected", "ignored", "restored")
JOB_KINDS = ("scan", "refresh", "preview", "complete", "replicate", "report", "import", "export", "cleanup_preview",
             "cleanup", "reconcile",
             # Phase 37 (Sonara Watch): target refreshes, enrollment previews, monitoring reports
             "watch_refresh", "watch_preview", "watch_report")  # fmt: skip
JOB_STATES = ("queued", "running", "ready", "completed", "failed", "cancelled")
JOB_ACTIVE = ("queued", "running", "ready")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


# Sonara Watch's release vocabularies (models/watch.py imports this module, so they are repeated here; a unit test
# keeps the copies equal)
_WATCH_LIFECYCLES = ("unconfirmed", "announced", "scheduled", "pre_release", "partially_released", "released",
                     "available", "delayed", "cancelled", "withdrawn", "unavailable", "archived")  # fmt: skip
_WATCH_PRECISIONS = ("day", "month", "year", "window", "unknown")
_WATCH_CONFIDENCES = ("official", "catalog", "unconfirmed", "conflicting")


def _uuid_fk(target: str, ondelete: str) -> Any:
    return mapped_column(ForeignKey(target, ondelete=ondelete))


# --- catalog: release groups, editions, tracklists, provider references -----------------------------------------


class ReleaseGroup(UUIDPrimaryKey, Timestamps, Base):
    """An album as a work, grouping its editions (MusicBrainz release groups; other providers' editions grouped by
    folded title, artist and barcode). Catalog knowledge only: never a library row."""

    __tablename__ = "release_groups"

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    title_key: Mapped[str] = mapped_column(String(500), nullable=False)  # folded, without edition decorations
    artist_id: Mapped[uuid.UUID | None] = _uuid_fk("artists.id", "SET NULL")
    artist_name: Mapped[str | None] = mapped_column(String(500))
    musicbrainz_artist_id: Mapped[uuid.UUID | None]
    musicbrainz_release_group_id: Mapped[uuid.UUID | None]
    primary_type: Mapped[str | None] = mapped_column(String(16))
    # provider vocabulary, lower case with underscores: compilation, soundtrack, live, remix, dj_mix, demo …
    secondary_types: Mapped[list[str]] = mapped_column(
        ARRAY(String(24)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    first_release_date: Mapped[str | None] = mapped_column(String(10))  # YYYY, YYYY-MM or YYYY-MM-DD
    first_release_year: Mapped[int | None] = mapped_column(SmallInteger)
    provenance: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    user_overrides: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    verified_at: Mapped[datetime | None]
    refreshed_at: Mapped[datetime | None]  # the last refresh that succeeded
    # Phase 37 (Sonara Watch, migration 0069): release intelligence on the shared row (catalog level only; per-person
    # states such as "acquired" are derived, never stored here). Vocabularies in models/watch.py.
    lifecycle: Mapped[str] = mapped_column(String(24), nullable=False, server_default="unconfirmed")
    lifecycle_changed_at: Mapped[datetime | None]
    date_precision: Mapped[str] = mapped_column(String(8), nullable=False, server_default="unknown")
    release_timezone: Mapped[str | None] = mapped_column(String(64))  # IANA, only when a source states one
    date_confidence: Mapped[str | None] = mapped_column(String(12))
    announced_at: Mapped[datetime | None]  # first seen as a release to come
    released_at: Mapped[datetime | None]  # first seen released (a date passing alone isn't availability)
    checked_at: Mapped[datetime | None]  # the last successful check, changed or not
    genres: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, server_default=text("'{}'::varchar[]")
    )

    __table_args__ = (
        CheckConstraint(f"primary_type IS NULL OR {_in('primary_type', RELEASE_PRIMARY_TYPES)}", name="primary_type"),
        CheckConstraint(_in("lifecycle", _WATCH_LIFECYCLES), name="lifecycle"),
        CheckConstraint(_in("date_precision", _WATCH_PRECISIONS), name="date_precision"),
        CheckConstraint(f"date_confidence IS NULL OR {_in('date_confidence', _WATCH_CONFIDENCES)}",
                        name="date_confidence"),
        Index("ix_release_groups_lifecycle", "lifecycle"),
        Index("uq_release_groups_mb", "musicbrainz_release_group_id", unique=True,
              postgresql_where=text("musicbrainz_release_group_id IS NOT NULL")),
        Index("ix_release_groups_artist", "artist_id", "first_release_year"),
        Index("ix_release_groups_mb_artist", "musicbrainz_artist_id"),
        Index("ix_release_groups_title_key", "title_key"),
    )  # fmt: skip


class ReleaseEdition(UUIDPrimaryKey, Timestamps, Base):
    """One edition (release) of a release group: standard, deluxe, regional, remastered… ``album_id`` says "this owned
    album is this edition" (at most one edition per album)."""

    __tablename__ = "release_editions"

    release_group_id: Mapped[uuid.UUID | None] = _uuid_fk("release_groups.id", "SET NULL")
    album_id: Mapped[uuid.UUID | None] = _uuid_fk("albums.id", "SET NULL")
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artist_name: Mapped[str | None] = mapped_column(String(500))
    edition_label: Mapped[str | None] = mapped_column(String(200))  # "Deluxe Edition", a disambiguation
    # deluxe, expanded, anniversary, remastered, regional, explicit, clean, digital, physical, bonus, standard, original
    edition_kinds: Mapped[list[str]] = mapped_column(
        ARRAY(String(16)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    status: Mapped[str | None] = mapped_column(String(16))
    country: Mapped[str | None] = mapped_column(String(8))
    language: Mapped[str | None] = mapped_column(String(8))
    release_date: Mapped[str | None] = mapped_column(String(10))
    release_year: Mapped[int | None] = mapped_column(SmallInteger)
    barcode: Mapped[str | None] = mapped_column(String(32))
    formats: Mapped[list[str]] = mapped_column(
        ARRAY(String(24)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    disc_count: Mapped[int | None] = mapped_column(SmallInteger)
    track_count: Mapped[int | None] = mapped_column(SmallInteger)
    artwork_url: Mapped[str | None] = mapped_column(Text)
    musicbrainz_release_id: Mapped[uuid.UUID | None]
    # complete: the whole tracklist is known; partial: some of it; provisional: only counts (an owned album's
    # total_tracks); error: the last refresh failed and nothing was ever verified
    catalog_state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="provisional")
    provenance: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    user_overrides: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    verified_at: Mapped[datetime | None]
    refreshed_at: Mapped[datetime | None]
    # Phase 37 (Sonara Watch): the record label, its catalog number, and the catalog date from which the edition
    # counts as released (YYYY, YYYY-MM or YYYY-MM-DD; precision kept)
    label: Mapped[str | None] = mapped_column(String(300))
    catalog_number: Mapped[str | None] = mapped_column(String(100))
    available_since: Mapped[str | None] = mapped_column(String(10))

    __table_args__ = (
        CheckConstraint(f"status IS NULL OR {_in('status', EDITION_STATUSES)}", name="status"),
        CheckConstraint(_in("catalog_state", CATALOG_STATES), name="catalog_state"),
        Index("uq_release_editions_album", "album_id", unique=True, postgresql_where=text("album_id IS NOT NULL")),
        Index("uq_release_editions_mb", "musicbrainz_release_id", unique=True,
              postgresql_where=text("musicbrainz_release_id IS NOT NULL")),
        Index("ix_release_editions_group", "release_group_id"),
        Index("ix_release_editions_barcode", "barcode"),
    )  # fmt: skip


class ReleaseEditionTrack(UUIDPrimaryKey, CreatedAt, Base):
    """A position on an edition's tracklist (disc and position) and the recording expected there."""

    __tablename__ = "release_edition_tracks"

    edition_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("release_editions.id", ondelete="CASCADE"), nullable=False
    )
    disc_number: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # 1-based on its disc
    number_text: Mapped[str | None] = mapped_column(String(16))  # "A1", "1-03" as printed
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artist_name: Mapped[str | None] = mapped_column(String(500))
    length_ms: Mapped[int | None] = mapped_column(Integer)
    isrc: Mapped[str | None] = mapped_column(String(15))  # the first of isrcs (sorted)
    isrcs: Mapped[list[str]] = mapped_column(
        ARRAY(String(15)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    musicbrainz_recording_id: Mapped[uuid.UUID | None]
    musicbrainz_track_id: Mapped[
        uuid.UUID | None
    ]  # the release-track id (trap T1: tags store it as a recording id)
    external_recording_id: Mapped[uuid.UUID | None] = _uuid_fk("external_recordings.id", "SET NULL")
    is_bonus: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    media_kind: Mapped[str] = mapped_column(String(8), nullable=False, server_default="audio")
    identity_key: Mapped[str] = mapped_column(
        String(200), nullable=False
    )  # keys.identity_key of the recording
    # Phase 37 (Sonara Watch): the earliest catalog date a released edition carried this recording (a single out
    # before its album), YYYY, YYYY-MM or YYYY-MM-DD
    available_since: Mapped[str | None] = mapped_column(String(10))

    __table_args__ = (
        CheckConstraint(_in("media_kind", MEDIA_KINDS), name="media_kind"),
        CheckConstraint("disc_number >= 1 AND position >= 1", name="position"),
        Index("uq_release_edition_tracks_position", "edition_id", "disc_number", "position", unique=True),
        Index("ix_release_edition_tracks_identity", "identity_key"),
        Index("ix_release_edition_tracks_mb_recording", "musicbrainz_recording_id"),
        Index("ix_release_edition_tracks_isrc", "isrc"),
    )


class ExternalCatalogReference(Base):
    """A provider's id for an artist, release group or release, with its refresh state. One row per provider id;
    refreshing an artist identity happens once however many people follow it. ``provider`` is a catalog provider id
    (``mod_<hash>`` for modules: removing a module's data removes its references)."""

    __tablename__ = "external_catalog_references"

    provider: Mapped[str] = mapped_column(String(24), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    # what it names: a library artist (or none, for an artist only known from a service), a release group, an edition
    artist_id: Mapped[uuid.UUID | None] = _uuid_fk("artists.id", "SET NULL")
    release_group_id: Mapped[uuid.UUID | None] = _uuid_fk("release_groups.id", "CASCADE")
    edition_id: Mapped[uuid.UUID | None] = _uuid_fk("release_editions.id", "CASCADE")
    name: Mapped[str | None] = mapped_column(String(500))
    url: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    fetched_at: Mapped[datetime | None]  # the last fetch that succeeded
    last_attempt_at: Mapped[datetime | None]
    next_refresh_at: Mapped[datetime | None]
    etag: Mapped[str | None] = mapped_column(String(200))
    last_error: Mapped[str | None] = mapped_column(Text)
    failures: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Phase 37 (Sonara Watch): explicit targets before speculative ones (higher first), the last successful check
    # (changed or not), conditional requests (etag, last_modified) and a hash of the last answer where there's none,
    # and what a non-catalog reference names (display name, filters of a search, a feed's title)
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    checked_at: Mapped[datetime | None]
    content_hash: Mapped[str | None] = mapped_column(String(64))
    last_modified: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    __table_args__ = (
        CheckConstraint(_in("kind", REFERENCE_KINDS), name="kind"),
        CheckConstraint(_in("state", REFERENCE_STATES), name="state"),
        Index("ix_external_catalog_references_due", "kind", "next_refresh_at"),
        Index("ix_external_catalog_references_artist", "artist_id"),
        Index("ix_external_catalog_references_group", "release_group_id"),
        Index("ix_external_catalog_references_edition", "edition_id"),
    )


# --- matches between expected recordings and owned tracks --------------------------------------------------------


class RecordingMatch(UUIDPrimaryKey, Timestamps, Base):
    """An owned track proposed or confirmed as an expected recording (``identity_key``). One row per (expected
    recording, track), shared by every collection; survives catalog refreshes; reviewed rows (``reviewed_at``) are
    never changed by automatic matching."""

    __tablename__ = "recording_matches"

    identity_key: Mapped[str] = mapped_column(String(200), nullable=False)
    external_recording_id: Mapped[uuid.UUID | None] = _uuid_fk("external_recordings.id", "SET NULL")
    edition_track_id: Mapped[uuid.UUID | None] = _uuid_fk("release_edition_tracks.id", "SET NULL")
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)  # 0-1
    method: Mapped[str | None] = mapped_column(String(32))
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    origin: Mapped[str] = mapped_column(String(8), nullable=False, server_default="auto")
    module_id: Mapped[str | None] = mapped_column(String(64))  # origin module
    reviewed_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    reviewed_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("state", MATCH_STATES), name="state"),
        CheckConstraint(_in("origin", MATCH_ORIGINS), name="origin"),
        Index("uq_recording_matches_pair", "identity_key", "track_id", unique=True),
        Index("ix_recording_matches_track", "track_id"),
        Index("ix_recording_matches_review", "state", "updated_at", postgresql_where=text("state IN ('review', "
              "'conflicting', 'possible')")),
    )  # fmt: skip


# --- collections ------------------------------------------------------------------------------------------------


class CollectionProfile(UUIDPrimaryKey, Timestamps, Base):
    """A reusable monitoring profile (§51.22). ``settings`` is validated by ``services/collections/profiles.py`` and
    never holds credentials or storage secrets. System profiles (``owner_id`` null) are shared server-wide;
    official examples carry an ``official_key`` and are read-only."""

    __tablename__ = "collection_profiles"

    owner_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "CASCADE")
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="personal")
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    official_key: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    reviewed_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("scope", PROFILE_SCOPES), name="scope"),
        CheckConstraint("(scope = 'system') = (owner_id IS NULL)", name="owner_scope"),
        CheckConstraint(_in("origin", PROFILE_ORIGINS), name="origin"),
        Index("ix_collection_profiles_owner", "owner_id"),
        Index("uq_collection_profiles_official", "official_key", unique=True,
              postgresql_where=text("official_key IS NOT NULL")),
    )  # fmt: skip


class Collection(UUIDPrimaryKey, Timestamps, Base):
    """A collection definition: logical musical requirements, never a folder (§51.2). Personal and shared collections
    belong to their owner; system collections (``owner_id`` null) are managed with ``collections.manage``. The typed
    subject columns (``artist_id`` …) name what the collection is about; ``definition`` holds the rest (validated per
    ``kind`` by ``services/collections/definitions.py``). Cached statistics are written by the completeness service."""

    __tablename__ = "collections"

    owner_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "CASCADE")
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="personal")
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    artwork_id: Mapped[uuid.UUID | None] = _uuid_fk("artwork.id", "SET NULL")
    artwork_url: Mapped[str | None] = mapped_column(Text)
    artist_id: Mapped[uuid.UUID | None] = _uuid_fk("artists.id", "SET NULL")
    album_id: Mapped[uuid.UUID | None] = _uuid_fk("albums.id", "SET NULL")
    release_group_id: Mapped[uuid.UUID | None] = _uuid_fk("release_groups.id", "SET NULL")
    edition_id: Mapped[uuid.UUID | None] = _uuid_fk(
        "release_editions.id", "SET NULL"
    )  # the preferred edition
    definition: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    profile_id: Mapped[uuid.UUID | None] = _uuid_fk("collection_profiles.id", "SET NULL")
    monitoring: Mapped[str] = mapped_column(String(16), nullable=False, server_default="disabled")
    acquisition_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="disabled")
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    state_changed_at: Mapped[datetime | None]
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # cached statistics (completeness service): counts of requirements; completion = satisfied / eligible
    eligible_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    satisfied_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    owned_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    playable_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    quality_ok_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    replicated_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    unverified_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    missing_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    excluded_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    provisional: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    stats_at: Mapped[datetime | None]
    refreshed_at: Mapped[datetime | None]  # requirements last rebuilt from the catalog

    __table_args__ = (
        CheckConstraint(_in("scope", COLLECTION_SCOPES), name="scope"),
        CheckConstraint("(scope = 'system') = (owner_id IS NULL)", name="owner_scope"),
        CheckConstraint(f"{_in('kind', COLLECTION_KINDS)} OR kind LIKE '{MODULE_KIND_PREFIX}%'", name="kind"),
        CheckConstraint(_in("monitoring", MONITORING_MODES), name="monitoring"),
        CheckConstraint(_in("acquisition_mode", ACQUISITION_MODES), name="acquisition_mode"),
        CheckConstraint(_in("state", COLLECTION_STATES), name="state"),
        CheckConstraint(_in("origin", COLLECTION_ORIGINS), name="origin"),
        Index("ix_collections_owner", "owner_id", "state"),
        Index("ix_collections_scope", "scope", "name"),
        Index("ix_collections_artist", "artist_id"),
        Index("ix_collections_album", "album_id"),
        Index("ix_collections_release_group", "release_group_id"),
        Index("ix_collections_edition", "edition_id"),
        Index("ix_collections_profile", "profile_id"),
    )


class CollectionShare(UUIDPrimaryKey, CreatedAt, Base):
    """A collection definition shared with a person or a role: ``view`` (read-only) or ``edit`` (collaborative).
    Sharing never transfers media or the owner's listening data."""

    __tablename__ = "collection_shares"

    collection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "CASCADE")
    role_code: Mapped[str | None] = mapped_column(
        ForeignKey("roles.code", ondelete="CASCADE", onupdate="CASCADE")
    )
    access: Mapped[str] = mapped_column(String(8), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("access", SHARE_ACCESS), name="access"),
        CheckConstraint("(user_id IS NULL) <> (role_code IS NULL)", name="one_target"),
        Index("uq_collection_shares_user", "collection_id", "user_id", unique=True,
              postgresql_where=text("user_id IS NOT NULL")),
        Index("uq_collection_shares_role", "collection_id", "role_code", unique=True,
              postgresql_where=text("role_code IS NOT NULL")),
        Index("ix_collection_shares_user", "user_id"),
    )  # fmt: skip


class MissingRecording(UUIDPrimaryKey, Timestamps, Base):
    """An expected recording that isn't in the library: one row per identity (``identity_key``), shared by every
    collection and person that wants it, so acquisition is never requested twice for it (§51.14). Candidate library
    matches live in ``recording_matches``; candidate sources in ``source_candidates`` (the wishlist's shape)."""

    __tablename__ = "missing_recordings"

    identity_key: Mapped[str] = mapped_column(String(200), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artist_name: Mapped[str | None] = mapped_column(String(500))
    release_title: Mapped[str | None] = mapped_column(String(500))
    length_ms: Mapped[int | None] = mapped_column(Integer)
    isrc: Mapped[str | None] = mapped_column(String(15))
    musicbrainz_recording_id: Mapped[uuid.UUID | None]
    external_recording_id: Mapped[uuid.UUID | None] = _uuid_fk("external_recordings.id", "SET NULL")
    composition_id: Mapped[uuid.UUID | None] = _uuid_fk("compositions.id", "SET NULL")
    artist_id: Mapped[uuid.UUID | None] = _uuid_fk("artists.id", "SET NULL")
    edition_id: Mapped[uuid.UUID | None] = _uuid_fk("release_editions.id", "SET NULL")
    edition_track_id: Mapped[uuid.UUID | None] = _uuid_fk("release_edition_tracks.id", "SET NULL")
    required_version: Mapped[str | None] = mapped_column(String(32))  # a version type slug
    quality_constraint: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, server_default="missing")
    priority_score: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    priority_override: Mapped[int | None] = mapped_column(SmallInteger)
    # [{url, provider, provider_name, title, artist, channel, duration_s, score, authorized, note}]
    source_candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    candidate_confidence: Mapped[float | None] = mapped_column(Float)
    download_job_id: Mapped[uuid.UUID | None] = _uuid_fk("download_jobs.id", "SET NULL")
    resolved_track_id: Mapped[uuid.UUID | None] = _uuid_fk("tracks.id", "SET NULL")
    resolved_at: Mapped[datetime | None]
    discovered_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    discovery_source: Mapped[str | None] = mapped_column(
        String(24)
    )  # catalog, original, flow, import, user, module
    last_searched_at: Mapped[datetime | None]
    next_retry_at: Mapped[datetime | None]
    search_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    empty_searches: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    failure: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # {kind, message, at}
    deferred_reason: Mapped[str | None] = mapped_column(String(48))
    decision: Mapped[str | None] = mapped_column(String(16))
    decided_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    decided_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("status", MISSING_STATUSES), name="status"),
        CheckConstraint(f"decision IS NULL OR {_in('decision', MISSING_DECISIONS)}", name="decision"),
        Index("uq_missing_recordings_identity", "identity_key", unique=True),
        Index("ix_missing_recordings_due", "status", "next_retry_at"),
        Index("ix_missing_recordings_priority", "status", "priority_score"),
        Index("ix_missing_recordings_resolved_track", "resolved_track_id"),
        Index("ix_missing_recordings_job", "download_job_id"),
        Index("ix_missing_recordings_isrc", "isrc"),
        Index("ix_missing_recordings_mb_recording", "musicbrainz_recording_id"),
        Index("ix_missing_recordings_external", "external_recording_id"),
        Index("ix_missing_recordings_artist", "artist_id"),
    )


class CollectionRequirement(UUIDPrimaryKey, Timestamps, Base):
    """One thing a collection needs: an edition position, a recording, a version of a composition or a video.
    ``requirement_key`` is stable per collection (catalog refreshes update rows in place); ``identity_key`` names the
    expected recording (joins ``recording_matches`` and ``missing_recordings``). Excluded and ignored requirements
    stay as rows and leave the completeness denominator."""

    __tablename__ = "collection_requirements"

    collection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), nullable=False
    )
    requirement_key: Mapped[str] = mapped_column(String(240), nullable=False)
    identity_key: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    edition_id: Mapped[uuid.UUID | None] = _uuid_fk("release_editions.id", "SET NULL")
    edition_track_id: Mapped[uuid.UUID | None] = _uuid_fk("release_edition_tracks.id", "SET NULL")
    external_recording_id: Mapped[uuid.UUID | None] = _uuid_fk("external_recordings.id", "SET NULL")
    composition_id: Mapped[uuid.UUID | None] = _uuid_fk("compositions.id", "SET NULL")
    track_id: Mapped[uuid.UUID | None] = _uuid_fk(
        "tracks.id", "SET NULL"
    )  # an explicitly chosen owned recording
    artist_id: Mapped[uuid.UUID | None] = _uuid_fk("artists.id", "SET NULL")
    # what it is, kept so the requirement reads well after catalog rows change
    title: Mapped[str | None] = mapped_column(String(500))
    artist_name: Mapped[str | None] = mapped_column(String(500))
    release_title: Mapped[str | None] = mapped_column(String(500))
    disc_number: Mapped[int | None] = mapped_column(SmallInteger)
    position: Mapped[int | None] = mapped_column(SmallInteger)
    length_ms: Mapped[int | None] = mapped_column(Integer)
    sort_key: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # {"allowed": [version slugs], "substitution": false}; {"lossless": true, "min_bitrate_kbps": 256, …}
    version_constraint: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    quality_constraint: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="eligible")
    exclusion_reason: Mapped[str | None] = mapped_column(String(64))
    state_changed_at: Mapped[datetime | None]
    decided_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    satisfaction: Mapped[str] = mapped_column(String(24), nullable=False, server_default="missing")
    satisfied_track_id: Mapped[uuid.UUID | None] = _uuid_fk("tracks.id", "SET NULL")
    satisfied_at: Mapped[datetime | None]
    match_id: Mapped[uuid.UUID | None] = _uuid_fk("recording_matches.id", "SET NULL")
    playable: Mapped[bool | None]
    replicated: Mapped[bool | None]
    missing_recording_id: Mapped[uuid.UUID | None] = _uuid_fk("missing_recordings.id", "SET NULL")
    priority_override: Mapped[int | None] = mapped_column(SmallInteger)
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="catalog")
    checked_at: Mapped[datetime | None]
    # Phase 36: the quality compliance of the owned recording (sonara.models.quality.REQUIREMENT_QUALITY_STATES);
    # null until Sonara Quality computes it. Quality never changes ``satisfaction``.
    quality_state: Mapped[str | None] = mapped_column(String(16))

    __table_args__ = (
        CheckConstraint(_in("kind", REQUIREMENT_KINDS), name="kind"),
        CheckConstraint(_in("state", REQUIREMENT_STATES), name="state"),
        CheckConstraint(_in("satisfaction", SATISFACTIONS), name="satisfaction"),
        CheckConstraint(
            "quality_state IS NULL OR quality_state IN ('preferred', 'acceptable', 'temporary', "
            "'below_quality', 'not_assessable', 'not_applicable')",
            name="quality_state",
        ),
        CheckConstraint(_in("source", REQUIREMENT_SOURCES), name="source"),
        Index("uq_collection_requirements_key", "collection_id", "requirement_key", unique=True),
        Index("ix_collection_requirements_state", "collection_id", "state", "satisfaction"),
        Index("ix_collection_requirements_identity", "identity_key"),
        Index("ix_collection_requirements_satisfied", "satisfied_track_id"),
        Index("ix_collection_requirements_track", "track_id"),
        Index("ix_collection_requirements_missing", "missing_recording_id"),
        Index("ix_collection_requirements_edition", "edition_id"),
    )


class CollectionHistory(UUIDPrimaryKey, Timestamps, Base):
    """What happened to a collection (§51.37). Bursts of the same action merge (``count``). Rows outlive the collection
    (``collection_id`` set null, the name kept in ``details``) so milestones and Rewind can still read them;
    ``verified`` marks events backed by verified data (milestones only count those)."""

    __tablename__ = "collection_history"

    collection_id: Mapped[uuid.UUID | None] = _uuid_fk("collections.id", "SET NULL")
    user_id: Mapped[uuid.UUID | None] = _uuid_fk(
        "users.id", "CASCADE"
    )  # whose history (the owner); null: system
    actor_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")  # who did it; null: Sonara
    action: Mapped[str] = mapped_column(String(48), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # Phase 37 (Sonara Watch): the release an entry is about (date changes, cancellations, reminders…)
    release_group_id: Mapped[uuid.UUID | None] = _uuid_fk("release_groups.id", "SET NULL")

    __table_args__ = (
        Index("ix_collection_history_collection", "collection_id", "created_at"),
        Index("ix_collection_history_release_group", "release_group_id"),
        Index("ix_collection_history_user", "user_id", "created_at"),
        Index("ix_collection_history_action", "action", "created_at"),
    )


class CollectionMilestone(UUIDPrimaryKey, Base):
    """A milestone someone reached (§51.37), derived only from verified history rows. Once per person and code."""

    __tablename__ = "collection_milestones"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    code: Mapped[str] = mapped_column(String(48), nullable=False)
    collection_id: Mapped[uuid.UUID | None] = _uuid_fk("collections.id", "SET NULL")
    history_id: Mapped[uuid.UUID | None] = _uuid_fk("collection_history.id", "SET NULL")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    achieved_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("uq_collection_milestones_code", "user_id", "code", unique=True),)


class ReleaseEditionStats(UUIDPrimaryKey, Base):
    """Library-wide completeness of an edition or an owned album, updated incrementally (``dirty``). Restricted people
    get counts computed for them instead (stored aggregates bypass content restrictions; trap T9)."""

    __tablename__ = "release_edition_stats"

    edition_id: Mapped[uuid.UUID | None] = _uuid_fk("release_editions.id", "CASCADE")
    album_id: Mapped[uuid.UUID | None] = _uuid_fk("albums.id", "CASCADE")
    expected: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    owned: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    missing: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    unverified: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    quality_fail: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    playable: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    replicated: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    provisional: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    computed_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("edition_id IS NOT NULL OR album_id IS NOT NULL", name="subject"),
        Index("uq_release_edition_stats_edition", "edition_id", unique=True,
              postgresql_where=text("edition_id IS NOT NULL")),
        Index("uq_release_edition_stats_album", "album_id", unique=True, postgresql_where=text("album_id IS NOT NULL")),
        Index("ix_release_edition_stats_dirty", "id", postgresql_where=text("dirty")),
    )  # fmt: skip


class CollectionJob(UUIDPrimaryKey, Base):
    """A durable Collections job (scan, catalog refresh, completion preview, complete, report, import, cleanup…).
    Celery carries its id; this row is the source of truth. ``job_key`` deduplicates active jobs; ``origin`` is the
    Sonara Flow step that started it (its events are emitted inside that origin); a preview waits ``ready`` for a
    person to confirm it until ``expires_at``."""

    __tablename__ = "collection_jobs"

    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    collection_id: Mapped[uuid.UUID | None] = _uuid_fk("collections.id", "CASCADE")
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    job_key: Mapped[str | None] = mapped_column(String(200))
    progress: Mapped[float | None] = mapped_column(Float)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    origin: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None]
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(_in("kind", JOB_KINDS), name="kind"),
        CheckConstraint(_in("state", JOB_STATES), name="state"),
        Index("uq_collection_jobs_active_key", "job_key", unique=True,
              postgresql_where=text("job_key IS NOT NULL AND state IN ('queued', 'running', 'ready')")),
        Index("ix_collection_jobs_collection", "collection_id", "created_at"),
        Index("ix_collection_jobs_state", "state", "next_attempt_at"),
    )  # fmt: skip
