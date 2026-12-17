"""Sonara Blend (Phase 42, spec §57): Blends, the people and guests in them, invitations, each person's own consent
record, taste profiles, playlist snapshots with their entries, manual curation, suggestions, feedback, exclusions and
notes, discoveries, compatibility over time, influence, the ledger of things that happen once, recaps, challenges,
linked collections, jobs; and the windows of private listening sessions (``private_sessions``).

Two rules shape these tables:

* **People are named by member id.** Everything a Blend stores about what someone did or influenced points at
  ``blend_members.id``, never at a user. When a person leaves, their ``user_id`` is cleared and the id leads to nobody.
  Names, reasons and counts are written when they're read, for that viewer, under the switches as they are then.
* **Recordings are named by recording key** (``t:<track>``, ``x:<external recording>``, ``s:<hash>``: Time Machine's
  ``keys``) with plain ids without foreign keys and a saved title and artist, so history outlives a deleted track.

The vocabularies below are the source of truth for services (``services/blend/registry.py`` re-exports them with their
labels); migration 0093 keeps frozen copies. ``docs/DATABASE.md`` ("Blend") describes every table.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# --- vocabularies (migration 0093 keeps frozen copies) --------------------------------------------------------------

BLEND_TYPES = ("duo", "group", "family", "party", "discovery", "throwback", "genre", "temporary", "custom")
BLEND_STATUSES = ("active", "paused", "archived", "expired")
BLEND_MODES = ("maximum_compatibility", "balanced", "discovery", "comfort", "equal_representation", "experimental",
               "nostalgia", "custom")  # fmt: skip
BLEND_WEIGHTINGS = ("equal", "compatibility_first", "listening_history", "round_robin", "host_priority",
                    "least_represented", "custom")  # fmt: skip
MEMBER_KINDS = ("user", "guest")
MEMBER_ROLES = ("owner", "administrator", "curator", "participant", "viewer", "guest")
MEMBER_STATUSES = ("active", "left", "removed")
INVITE_ROLES = ("administrator", "curator", "participant", "viewer", "guest")
PROFILE_STATUSES = ("building", "ready", "failed")
SNAPSHOT_KINDS = ("generated", "saved", "reconstructed")
TRIGGERS = ("created", "schedule", "join", "leave", "taste", "new_music", "manual", "flow", "rules", "feedback",
            "retry")  # fmt: skip
SECTIONS = ("curated", "generated")
REASONS = ("shared_favorite", "member_favorite", "member_habits", "recently_enjoyed", "forgotten_favorite",
           "nostalgia", "similar_artist", "related_recording", "bridge", "discovery", "exploration", "curated",
           "pinned", "suggested", "module")  # fmt: skip
CURATED_KINDS = ("added", "pinned")
SUGGESTION_KINDS = ("track", "version")
SUGGESTION_STATUSES = ("pending", "approved", "rejected", "withdrawn", "expired")
FEEDBACK_ASPECTS = ("reaction", "steer", "veto", "approval")
FEEDBACK_VALUES = ("like", "love", "dislike", "skip", "more", "less", "veto", "approve", "reject")
NEXT_VALUES = (*FEEDBACK_VALUES, "cleared")  # what a held change of a vote turns it into
EXCLUSION_KINDS = ("recording", "work", "artist", "genre", "language", "version_type", "explicit")
DISCOVERY_STATUSES = ("new", "added", "requested", "available", "rejected")
INFLUENCE_KINDS = ("first_play", "liked", "personal_favorite", "later_play", "artist_growth", "genre_growth")
CERTAINTIES = ("confirmed", "inferred")
RECAP_KINDS = ("month", "year", "lifetime")
CHALLENGE_KINDS = ("who_added", "who_plays_most", "shared_favorite", "original_recording", "guess_song",
                   "predict_like", "module", "like_together", "explore_genre")  # fmt: skip
CHALLENGE_STATUSES = ("open", "closed")
COLLECTION_ROLES = ("shared_favorites", "discoveries", "watchlist", "albums", "artists", "genre", "archive",
                    "curated")  # fmt: skip
JOB_KINDS = ("profile", "compatibility", "generate", "discover", "reconstruct", "recap", "influence", "challenge",
             "artwork", "member_cleanup", "preview")  # fmt: skip
JOB_STATUSES = ("queued", "running", "waiting", "completed", "failed", "cancelled", "superseded")
ACTIVE_JOB_STATUSES = ("queued", "running", "waiting")
JOB_ORIGINS = ("user", "system", "flow")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _jsonb(default: str = "'{}'::jsonb") -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text(default))


def _false() -> Any:
    return mapped_column(Boolean, nullable=False, server_default=text("false"))


def _blend(primary_key: bool = False) -> Any:
    return mapped_column(ForeignKey("blends.id", ondelete="CASCADE"), nullable=False, primary_key=primary_key)


def _member(*, cascade: bool) -> Any:
    """A participant: rows that are the person's own go with them, authorship is cleared."""
    return mapped_column(
        ForeignKey("blend_members.id", ondelete="CASCADE" if cascade else "SET NULL"), nullable=not cascade
    )


class RecordingColumns:
    """What names a recording in every Blend table: its recording key, plain ids and the text to show when it is gone.
    Stored titles bypass library restrictions: read them only through ``services/blend/items.resolve``."""

    recording_key: Mapped[str] = mapped_column(String(80), nullable=False)
    track_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str | None] = mapped_column(String(500))
    artist: Mapped[str | None] = mapped_column(String(500))
    album: Mapped[str | None] = mapped_column(String(500))
    duration_ms: Mapped[int | None] = mapped_column(Integer)


# --- Blends and who is in them --------------------------------------------------------------------------------------


class Blend(UUIDPrimaryKey, Timestamps, Base):
    """A Blend: its settings and what its playlist stands at. The owner is the member with role ``owner``.

    ``version`` guards edits of the settings (``expected_version``); ``generation_version`` grows with every request
    for a new playlist, so a running generation knows it is out of date. ``consent_version`` grows when the Blend asks
    participants to share more than before: people with an older one keep their old switches until they confirm.
    ``curation_version`` guards the order of the tracks people added."""

    __tablename__ = "blends"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    mode: Mapped[str] = mapped_column(String(32), nullable=False, server_default="balanced")
    weighting: Mapped[str] = mapped_column(String(32), nullable=False, server_default="equal")
    rules: Mapped[dict[str, Any]] = _jsonb()
    permissions: Mapped[dict[str, Any]] = _jsonb()
    voting: Mapped[dict[str, Any]] = _jsonb()
    refresh: Mapped[dict[str, Any]] = _jsonb()
    sharing_request: Mapped[dict[str, Any]] = _jsonb()  # the switches the host proposes
    library: Mapped[dict[str, Any]] = _jsonb()
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, server_default="UTC")
    expires_at: Mapped[datetime | None]
    allow_guests: Mapped[bool] = _false()
    artwork_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artwork.id", ondelete="SET NULL"))
    artwork: Mapped[dict[str, Any]] = _jsonb()
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    generation_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    consent_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    curation_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    dirty_since: Mapped[datetime | None]
    dirty_reasons: Mapped[list[str]] = mapped_column(
        ARRAY(String(16)), nullable=False, server_default=text("'{}'::character varying[]")
    )
    next_refresh_at: Mapped[datetime | None]
    last_generated_at: Mapped[datetime | None]
    last_error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # {code, message, at, hint}
    current_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # no FK: both ways
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    archived_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("type", BLEND_TYPES), name="type"),
        CheckConstraint(_in("status", BLEND_STATUSES), name="status"),
        CheckConstraint(_in("mode", BLEND_MODES), name="mode"),
        CheckConstraint(_in("weighting", BLEND_WEIGHTINGS), name="weighting"),
        Index("ix_blends_next_refresh", "next_refresh_at", postgresql_where=text("status = 'active'")),
        Index("ix_blends_expires", "expires_at", postgresql_where=text("expires_at IS NOT NULL")),
        Index("ix_blends_created_by", "created_by_id"),
    )


class BlendMember(UUIDPrimaryKey, Base):
    """Someone in a Blend: a person of this server or a guest. ``sharing`` are their own switches, ``history_from`` the
    day their listening counts from, ``notify`` their notification choices. When they leave, ``user_id`` and
    ``sharing`` are cleared: snapshots keep the member id, which then leads to nobody. ``taste_mark``: how their taste
    looked to the last playlist, as a fingerprint (``taste.marks``), to notice when it has changed."""

    __tablename__ = "blend_members"

    blend_id: Mapped[uuid.UUID] = _blend()
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default="participant")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    weight: Mapped[float | None] = mapped_column(REAL)
    sharing: Mapped[dict[str, Any]] = _jsonb()
    anonymous: Mapped[bool] = _false()
    history_from: Mapped[date | None] = mapped_column(Date)
    consent_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    consented_at: Mapped[datetime | None]
    notify: Mapped[dict[str, Any]] = _jsonb()
    keep_playlist: Mapped[bool] = _false()
    playlist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("playlists.id", ondelete="SET NULL"))
    taste_mark: Mapped[str | None] = mapped_column(String(64))
    color: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    joined_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    left_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(_in("kind", MEMBER_KINDS), name="kind"),
        CheckConstraint(_in("role", MEMBER_ROLES), name="role"),
        CheckConstraint(_in("status", MEMBER_STATUSES), name="status"),
        CheckConstraint("(kind = 'guest') = (role = 'guest')", name="guest_role"),
        CheckConstraint("kind <> 'guest' OR user_id IS NULL", name="guest_user"),
        Index(
            "uq_blend_members_active_user",
            "blend_id",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index(
            "uq_blend_members_owner",
            "blend_id",
            unique=True,
            postgresql_where=text("role = 'owner' AND status = 'active'"),
        ),
        Index("ix_blend_members_user", "user_id", "status"),
        Index("ix_blend_members_playlist", "playlist_id", postgresql_where=text("playlist_id IS NOT NULL")),
    )


class BlendInvitation(UUIDPrimaryKey, CreatedAt, Base):
    """An invitation: to one person of this server (``invited_user_id``) or a link (``token_hash``, SHA-256)."""

    __tablename__ = "blend_invitations"

    blend_id: Mapped[uuid.UUID] = _blend()
    invited_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default="participant")
    for_guests: Mapped[bool] = _false()
    message: Mapped[str | None] = mapped_column(String(500))
    created_by_member_id: Mapped[uuid.UUID | None] = _member(cascade=False)
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    max_uses: Mapped[int | None] = mapped_column(Integer)
    uses: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    accepted_at: Mapped[datetime | None]
    declined_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]  # taken back, or closed by the tick after it expired

    __table_args__ = (
        CheckConstraint(_in("role", INVITE_ROLES), name="role"),
        CheckConstraint("(invited_user_id IS NULL) <> (token_hash IS NULL)", name="target"),
        CheckConstraint("for_guests = (role = 'guest')", name="guest_role"),
        CheckConstraint("NOT for_guests OR token_hash IS NOT NULL", name="guest_link"),
        Index("uq_blend_invitations_token", "token_hash", unique=True),
        Index(
            "uq_blend_invitations_open_person",
            "blend_id",
            "invited_user_id",
            unique=True,
            postgresql_where=text(
                "invited_user_id IS NOT NULL AND accepted_at IS NULL AND declined_at IS NULL AND revoked_at IS NULL"
            ),
        ),
        Index("ix_blend_invitations_blend", "blend_id", "created_at"),
        Index("ix_blend_invitations_person", "invited_user_id"),
        Index("ix_blend_invitations_expires", "expires_at", postgresql_where=text("revoked_at IS NULL")),
    )


class BlendGuest(Base):
    """What a guest member consists of: the name they chose, their token (hashed) and the taste they entered."""

    __tablename__ = "blend_guests"

    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blend_members.id", ondelete="CASCADE"), primary_key=True
    )
    invitation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("blend_invitations.id", ondelete="SET NULL")
    )
    display_name: Mapped[str] = mapped_column(String(40), nullable=False)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    taste: Mapped[dict[str, Any]] = _jsonb()
    # Ratings of a guest without a name wait for the next tick, like their votes (``BlendFeedback.next_value``): the whole
    # list as it will be then. Only the guest sees it; what counts is in ``taste``.
    next_ratings: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))
    consent_at: Mapped[datetime | None]
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    revoked_at: Mapped[datetime | None]
    last_seen_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("uq_blend_guests_token", "token_hash", unique=True),
        Index("ix_blend_guests_expires", "expires_at", postgresql_where=text("revoked_at IS NULL")),
    )


class BlendConsent(UUIDPrimaryKey, Base):
    """The person's own record of what they agreed to share with a Blend, and when they changed or withdrew it. It is
    theirs: it outlives the Blend and the membership, and nobody else reads it."""

    __tablename__ = "blend_consents"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    blend_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)  # no FK
    blend_name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    sharing: Mapped[dict[str, Any]] = _jsonb()  # the switches, with ``anonymous`` and ``history_from``
    given_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    withdrawn_at: Mapped[datetime | None]

    __table_args__ = (Index("ix_blend_consents_user", "user_id", "blend_id", "given_at"),)


# --- taste (transient: never in backups) ----------------------------------------------------------------------------


class BlendTasteProfile(UUIDPrimaryKey, Base):
    """A person's stored taste (``services/blend/taste/document.py``), built by a job: one row per variant in use.
    ``since`` is the ``history_from`` day of the memberships that use it (null: everything); ``with_private`` tells
    whether plays during private sessions are in it (only for Blends the person allowed that for)."""

    __tablename__ = "blend_taste_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    since: Mapped[date | None] = mapped_column(Date)
    with_private: Mapped[bool] = _false()
    cache_key: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="building")
    data: Mapped[dict[str, Any]] = _jsonb()
    confidence: Mapped[float] = mapped_column(REAL, nullable=False, server_default="0")
    plays: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    built_at: Mapped[datetime | None]
    stale_since: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(_in("status", PROFILE_STATUSES), name="status"),
        Index(
            "uq_blend_taste_profiles_variant",
            "user_id",
            "since",
            "with_private",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "ix_blend_taste_profiles_stale", "stale_since", postgresql_where=text("stale_since IS NOT NULL")
        ),
    )


# --- the playlist ---------------------------------------------------------------------------------------------------


class BlendSnapshot(UUIDPrimaryKey, CreatedAt, Base):
    """A playlist of the Blend as it was generated, saved or reconstructed. ``current_from``/``current_to``: when it
    was the Blend's playlist (null for reconstructions, which never were)."""

    __tablename__ = "blend_snapshots"

    blend_id: Mapped[uuid.UUID] = _blend()
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="generated")
    title: Mapped[str | None] = mapped_column(String(200))
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")
    config: Mapped[dict[str, Any]] = _jsonb()  # frozen: rules, mode, weighting
    seed: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    participants: Mapped[list[dict[str, Any]]] = _jsonb(
        "'[]'::jsonb"
    )  # {member_id, weight, share, confidence}
    coverage: Mapped[dict[str, Any]] = _jsonb()
    counts: Mapped[dict[str, Any]] = _jsonb()
    warnings: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")
    period: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    current_from: Mapped[datetime | None]
    current_to: Mapped[datetime | None]
    keep: Mapped[bool] = _false()

    __table_args__ = (
        CheckConstraint(_in("kind", SNAPSHOT_KINDS), name="kind"),
        CheckConstraint(_in("trigger", TRIGGERS), name="trigger"),
        Index("uq_blend_snapshots_number", "blend_id", "number", unique=True),
        Index("ix_blend_snapshots_current", "blend_id", "current_from"),
    )


class BlendEntry(UUIDPrimaryKey, RecordingColumns, Base):
    """One track of a snapshot. ``sources``: ``{members: [member ids], seed: {kind, id, label}, year, pool, score}``:
    the facts the reason's sentence is written from when it's read. ``removed_at``: taken out by hand while the
    snapshot was the playlist (hidden from the list, kept so plays before that still count)."""

    __tablename__ = "blend_entries"

    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blend_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str] = mapped_column(String(16), nullable=False, server_default="generated")
    pinned: Mapped[bool] = _false()
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    sources: Mapped[dict[str, Any]] = _jsonb()
    first_added_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    removed_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("section", SECTIONS), name="section"),
        CheckConstraint(_in("reason", REASONS), name="reason"),
        Index("ix_blend_entries_snapshot", "snapshot_id", "position"),
        Index("ix_blend_entries_recording", "recording_key"),
        Index("ix_blend_entries_track", "track_id", postgresql_where=text("track_id IS NOT NULL")),
    )


class BlendCurated(UUIDPrimaryKey, RecordingColumns, CreatedAt, Base):
    """A track people added by hand (``added``, ordered by ``position``) or pinned (``pinned``). ``suggested``: it was a
    suggestion that was approved (``member_id`` suggested it)."""

    __tablename__ = "blend_curated"

    blend_id: Mapped[uuid.UUID] = _blend()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    position: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(Text)
    member_id: Mapped[uuid.UUID | None] = _member(cascade=False)
    hide_name: Mapped[bool] = _false()
    suggested: Mapped[bool] = _false()

    __table_args__ = (
        CheckConstraint(_in("kind", CURATED_KINDS), name="kind"),
        Index("uq_blend_curated_recording", "blend_id", "recording_key", unique=True),
        Index("ix_blend_curated_member", "member_id"),
    )


class BlendSuggestion(UUIDPrimaryKey, RecordingColumns, CreatedAt, Base):
    """A track (or another version of one) someone suggested for the playlist."""

    __tablename__ = "blend_suggestions"

    blend_id: Mapped[uuid.UUID] = _blend()
    member_id: Mapped[uuid.UUID | None] = _member(cascade=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="track")
    replaces_key: Mapped[str | None] = mapped_column(String(80))
    note: Mapped[str | None] = mapped_column(String(1000))
    hide_name: Mapped[bool] = _false()
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    closes_at: Mapped[datetime | None]
    decided_at: Mapped[datetime | None]
    decided_by_member_id: Mapped[uuid.UUID | None] = _member(cascade=False)

    __table_args__ = (
        CheckConstraint(_in("kind", SUGGESTION_KINDS), name="kind"),
        CheckConstraint(_in("status", SUGGESTION_STATUSES), name="status"),
        Index(
            "uq_blend_suggestions_pending",
            "blend_id",
            "recording_key",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_blend_suggestions_blend", "blend_id", "status", "created_at"),
        Index("ix_blend_suggestions_closes", "closes_at", postgresql_where=text("status = 'pending'")),
        Index("ix_blend_suggestions_member", "member_id"),
    )


# --- what participants say ------------------------------------------------------------------------------------------


class BlendFeedback(UUIDPrimaryKey, RecordingColumns, Timestamps, Base):
    """One person's word on one recording, for this Blend only (never a favorite, rating or hide).

    Anonymous ones wait for the next tick, so the moment doesn't tell who it was: ``held`` is a vote nobody but its
    author sees yet, ``next_value`` what one that counts already changes to (``cleared``: it goes away). Whoever reads
    votes leaves out ``held`` ones and takes ``value``; ``services/blend/feedback.py`` does."""

    __tablename__ = "blend_feedback"

    blend_id: Mapped[uuid.UUID] = _blend()
    member_id: Mapped[uuid.UUID] = _member(cascade=True)
    aspect: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[str] = mapped_column(String(16), nullable=False)
    anonymous: Mapped[bool] = _false()
    held: Mapped[bool] = _false()
    next_value: Mapped[str | None] = mapped_column(String(16))

    __table_args__ = (
        CheckConstraint(
            "(aspect = 'reaction' AND value IN ('like', 'love', 'dislike', 'skip')) OR "
            "(aspect = 'steer' AND value IN ('more', 'less')) OR (aspect = 'veto' AND value = 'veto') OR "
            "(aspect = 'approval' AND value IN ('approve', 'reject'))",
            name="value",
        ),
        CheckConstraint(_in("next_value", NEXT_VALUES), name="next_value"),
        Index(
            "uq_blend_feedback_member_recording",
            "blend_id",
            "member_id",
            "recording_key",
            "aspect",
            unique=True,
        ),
        Index("ix_blend_feedback_recording", "blend_id", "recording_key"),
        Index("ix_blend_feedback_member", "member_id"),
    )


class BlendExclusion(UUIDPrimaryKey, CreatedAt, Base):
    """Something that stays out of the playlist: the Blend's own rule (``member_id`` null) or one person's. Those count
    from the next tick on (``held``) and until the one after they're taken back (``withdrawn``): see
    :class:`BlendFeedback`."""

    __tablename__ = "blend_exclusions"

    blend_id: Mapped[uuid.UUID] = _blend()
    member_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("blend_members.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ref_key: Mapped[str] = mapped_column(String(120), nullable=False)
    label: Mapped[str | None] = mapped_column(String(300))
    until: Mapped[date | None] = mapped_column(Date)  # the last day it counts; null: always
    anonymous: Mapped[bool] = _false()
    held: Mapped[bool] = _false()
    withdrawn: Mapped[bool] = _false()

    __table_args__ = (
        CheckConstraint(_in("kind", EXCLUSION_KINDS), name="kind"),
        Index(
            "uq_blend_exclusions_subject",
            "blend_id",
            "member_id",
            "kind",
            "ref_key",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_blend_exclusions_until", "until", postgresql_where=text("until IS NOT NULL")),
        Index("ix_blend_exclusions_member", "member_id"),
    )


class BlendNote(UUIDPrimaryKey, Timestamps, Base):
    """A participant's note beside a track."""

    __tablename__ = "blend_notes"

    blend_id: Mapped[uuid.UUID] = _blend()
    member_id: Mapped[uuid.UUID] = _member(cascade=True)
    recording_key: Mapped[str] = mapped_column(String(80), nullable=False)
    text: Mapped[str] = mapped_column(String(1000), nullable=False)

    __table_args__ = (
        Index("uq_blend_notes_member_recording", "blend_id", "recording_key", "member_id", unique=True),
        Index("ix_blend_notes_member", "member_id"),
    )


class BlendDiscovery(UUIDPrimaryKey, RecordingColumns, Base):
    """Music new to every participant, from the library or an outside source."""

    __tablename__ = "blend_discoveries"

    blend_id: Mapped[uuid.UUID] = _blend()
    source: Mapped[str] = mapped_column(String(32), nullable=False, server_default="library")
    reason: Mapped[str] = mapped_column(String(32), nullable=False, server_default="discovery")
    sources: Mapped[dict[str, Any]] = _jsonb()  # as on blend_entries
    score: Mapped[float] = mapped_column(REAL, nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="new")
    first_shown_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    resolved_track_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # missing_recordings: what somebody asked for (migration 0100; no foreign key, like the track)
    missing_recording_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    everyone_liked_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("reason", REASONS), name="reason"),
        CheckConstraint(_in("status", DISCOVERY_STATUSES), name="status"),
        Index("uq_blend_discoveries_recording", "blend_id", "recording_key", unique=True),
        Index("ix_blend_discoveries_status", "blend_id", "status", "score"),
        Index(
            "ix_blend_discoveries_waiting",
            "external_recording_id",
            postgresql_where=text("resolved_track_id IS NULL AND external_recording_id IS NOT NULL"),
        ),
    )


# --- over time ------------------------------------------------------------------------------------------------------


class BlendCompatibility(UUIDPrimaryKey, CreatedAt, Base):
    """How similar the music of two participants (or of the whole Blend: both null) was on a day. The stored points
    are the history: later imports add a new point, old ones are never recomputed."""

    __tablename__ = "blend_compatibility"

    blend_id: Mapped[uuid.UUID] = _blend()
    member_a: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("blend_members.id", ondelete="CASCADE"))
    member_b: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("blend_members.id", ondelete="CASCADE"))
    day: Mapped[date] = mapped_column(Date, nullable=False)
    score: Mapped[float | None] = mapped_column(REAL)
    categories: Mapped[dict[str, Any]] = _jsonb()
    basis: Mapped[dict[str, Any]] = _jsonb()
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    note: Mapped[str | None] = mapped_column(String(300))

    __table_args__ = (
        CheckConstraint(
            "(member_a IS NULL AND member_b IS NULL) OR "
            "(member_a IS NOT NULL AND member_b IS NOT NULL AND member_a < member_b)",
            name="pair",
        ),
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)", name="score"),
        Index(
            "uq_blend_compatibility_day",
            "blend_id",
            "member_a",
            "member_b",
            "day",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_blend_compatibility_member_a", "member_a"),
        Index("ix_blend_compatibility_member_b", "member_b"),
    )


class BlendInfluence(UUIDPrimaryKey, CreatedAt, Base):
    """What a participant (the listener) took up through the Blend: confirmed by a play or like in it, or inferred
    ("may have"). ``subject_key`` is the recording key, or ``artist:<id>``/``genre:<id>``."""

    __tablename__ = "blend_influence"

    blend_id: Mapped[uuid.UUID] = _blend()
    listener_id: Mapped[uuid.UUID] = _member(cascade=True)
    introducer_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    certainty: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_key: Mapped[str] = mapped_column(String(120), nullable=False)
    recording_key: Mapped[str | None] = mapped_column(String(80))
    track_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str | None] = mapped_column(String(500))
    artist: Mapped[str | None] = mapped_column(String(500))
    album: Mapped[str | None] = mapped_column(String(500))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    artist_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    genre_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    occurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    evidence: Mapped[dict[str, Any]] = _jsonb()

    __table_args__ = (
        CheckConstraint(_in("kind", INFLUENCE_KINDS), name="kind"),
        CheckConstraint(_in("certainty", CERTAINTIES), name="certainty"),
        Index("uq_blend_influence_subject", "blend_id", "listener_id", "kind", "subject_key", unique=True),
        Index("ix_blend_influence_occurred", "blend_id", "occurred_on"),
        Index("ix_blend_influence_listener", "listener_id"),
    )


class BlendLedgerEntry(UUIDPrimaryKey, CreatedAt, Base):
    """Something that happens once per Blend, kind, subject and period: milestones, shared favorites, thresholds,
    notifications (``registry``/``services/blend/ledger.py``)."""

    __tablename__ = "blend_ledger"

    blend_id: Mapped[uuid.UUID] = _blend()
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_key: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    period_key: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    data: Mapped[dict[str, Any]] = _jsonb()

    __table_args__ = (
        Index("uq_blend_ledger_once", "blend_id", "kind", "subject_key", "period_key", unique=True),
        Index("ix_blend_ledger_created", "blend_id", "created_at"),
    )


class BlendAppearance(UUIDPrimaryKey, RecordingColumns, Base):
    """When a recording was in the Blend's playlist (``shown_from`` to ``shown_to``), kept after old snapshots are gone:
    what a play that started from the Blend is checked against (``services/blend/appearances.py``, migration 0099).
    ``member_ids``: whose taste or hand it came from."""

    __tablename__ = "blend_appearances"

    blend_id: Mapped[uuid.UUID] = _blend()
    member_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    shown_from: Mapped[datetime] = mapped_column(nullable=False)
    shown_to: Mapped[datetime] = mapped_column(nullable=False)

    __table_args__ = (
        Index("ix_blend_appearances_recording", "blend_id", "recording_key"),
        Index("ix_blend_appearances_shown", "blend_id", "shown_to"),
    )


class BlendRecap(UUIDPrimaryKey, Base):
    """A Blend Rewind: one per month (``2027-01``), year (``2027``) or lifetime (``all``)."""

    __tablename__ = "blend_recaps"

    blend_id: Mapped[uuid.UUID] = _blend()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    period_key: Mapped[str] = mapped_column(String(16), nullable=False)
    data: Mapped[dict[str, Any]] = _jsonb()
    finalized: Mapped[bool] = _false()
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    generated_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("kind", RECAP_KINDS), name="kind"),
        Index("uq_blend_recaps_period", "blend_id", "kind", "period_key", unique=True),
    )


# --- challenges -----------------------------------------------------------------------------------------------------


class BlendChallenge(UUIDPrimaryKey, CreatedAt, Base):
    """A quiz or goal of a Blend. ``questions`` hold the answers and are never sent as they are; ``subject_ids`` are
    the members the questions are about (they disappear when one leaves or withdraws)."""

    __tablename__ = "blend_challenges"

    blend_id: Mapped[uuid.UUID] = _blend()
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    created_by_member_id: Mapped[uuid.UUID | None] = _member(cascade=False)
    subject_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    questions: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")
    config: Mapped[dict[str, Any]] = _jsonb()
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="open")
    closes_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", CHALLENGE_KINDS), name="kind"),
        CheckConstraint(_in("status", CHALLENGE_STATUSES), name="status"),
        Index("ix_blend_challenges_blend", "blend_id", "status", "created_at"),
    )


class BlendChallengePlay(Base):
    """One participant's answers to a challenge."""

    __tablename__ = "blend_challenge_plays"

    challenge_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blend_challenges.id", ondelete="CASCADE"), primary_key=True
    )
    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blend_members.id", ondelete="CASCADE"), primary_key=True
    )
    state: Mapped[dict[str, Any]] = _jsonb()
    score: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    total: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    started_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None]

    __table_args__ = (Index("ix_blend_challenge_plays_member", "member_id"),)


# --- library --------------------------------------------------------------------------------------------------------


class BlendCollection(Base):
    """A Sonara Collection linked to a Blend, and what the Blend uses it for."""

    __tablename__ = "blend_collections"

    blend_id: Mapped[uuid.UUID] = _blend(primary_key=True)
    collection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    settings: Mapped[dict[str, Any]] = _jsonb()
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("role", COLLECTION_ROLES), name="role"),
        Index("ix_blend_collections_collection", "collection_id"),
    )


class BlendArtworkDesign(UUIDPrimaryKey, CreatedAt, Base):
    """A design for covers (``services/blend/cover.py``): one a person keeps for their Blends (``user_id``), or the copy a
    Blend is drawn by (``blend_id``, at most one). ``ref`` is the id of the template it came from."""

    __tablename__ = "blend_artwork_designs"

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    blend_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("blends.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    design: Mapped[dict[str, Any]] = _jsonb()
    ref: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        CheckConstraint("(user_id IS NULL) <> (blend_id IS NULL)", name="belongs"),
        Index("ix_blend_artwork_designs_user", "user_id", postgresql_where=text("user_id IS NOT NULL")),
        Index("uq_blend_artwork_designs_blend", "blend_id", unique=True,
              postgresql_where=text("blend_id IS NOT NULL")),
    )  # fmt: skip


# --- jobs -----------------------------------------------------------------------------------------------------------


class BlendJob(UUIDPrimaryKey, Base):
    """A durable Blend job (``services/blend/jobs.py``). Celery (task ``blend.job``, queue ``blend``) carries its id;
    this row is the source of truth. Profile jobs have a ``user_id`` and no Blend. ``attempts`` counts claims,
    ``failures`` only runs that failed, so a long job handed on between workers doesn't use up its tries."""

    __tablename__ = "blend_jobs"

    blend_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("blends.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    job_key: Mapped[str | None] = mapped_column(String(200))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    step: Mapped[str | None] = mapped_column(String(32))
    progress: Mapped[dict[str, Any]] = _jsonb()
    params: Mapped[dict[str, Any]] = _jsonb()
    result: Mapped[dict[str, Any]] = _jsonb()
    error: Mapped[str | None] = mapped_column(Text)
    generation_version: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    waiting_for: Mapped[str | None] = mapped_column(String(32))  # slot | retry | a handler's reason
    next_attempt_at: Mapped[datetime | None]
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    cancel_requested: Mapped[bool] = _false()
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", JOB_KINDS), name="kind"),
        CheckConstraint(_in("status", JOB_STATUSES), name="status"),
        CheckConstraint(_in("origin", JOB_ORIGINS), name="origin"),
        CheckConstraint("blend_id IS NOT NULL OR user_id IS NOT NULL", name="subject"),
        Index(
            "uq_blend_jobs_active_key",
            "job_key",
            unique=True,
            postgresql_where=text("job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting')"),
        ),
        Index("ix_blend_jobs_status", "status", "next_attempt_at"),
        Index("ix_blend_jobs_blend", "blend_id", "created_at"),
        Index("ix_blend_jobs_user", "user_id", "created_at"),
        Index("ix_blend_jobs_created", "created_at"),
    )


# --- private listening sessions -------------------------------------------------------------------------------------


class PrivateSession(UUIDPrimaryKey, Base):
    """A window of private listening (from 1.14 on), written when a person starts, extends or ends a private session
    (``now_playing.update_profile``). Plays that started inside one stay out of Blends unless the person allows them
    for that Blend. Earlier private sessions left no record."""

    __tablename__ = "private_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    started_at: Mapped[datetime] = mapped_column(nullable=False)
    ends_at: Mapped[datetime] = mapped_column(nullable=False)

    __table_args__ = (
        CheckConstraint("ends_at >= started_at", name="window"),
        Index("ix_private_sessions_user_started", "user_id", "started_at"),
    )
