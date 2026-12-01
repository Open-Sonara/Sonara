"""Recording relationships, covers and alternative versions (Phase 18).

Sonara separates four things: a **composition** (the musical work), a **recording** (a performance or
interpretation of it; a ``tracks`` row), a **release** (``albums``) and an **audio asset** (``audio_files``).
Recordings point at the compositions they perform (several for mashups and medleys) and at the recordings they
were made from (a nightcore edit of a recording, a remix of it). Version types say what kind of version a
recording is, possibly several at once (a live acoustic cover). Nothing here deletes or merges recordings.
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
    SmallInteger,
    String,
    Text,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.orm.base import NEVER_SET, NO_VALUE

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey
from sonara.models.library import Track


class RecordingVersionType(Base):
    """A kind of version (cover, nightcore, live, …). Built-in types come from the migration; administrators
    and modules may add more."""

    __tablename__ = "recording_version_types"

    slug: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    # original | edit (same performance, modified) | performance | arrangement | derivative | release | other
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    # Keeps the original performance (and its credits): nightcore, sped up, remasters, clean/explicit edits…
    same_performance: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    browsable: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="100")
    module_id: Mapped[str | None] = mapped_column(String(64))
    # Phase 33: words and phrases that name the type in a title's decorations ("vaporwave", "phonk remix"), for types
    # added by administrators and modules (built-in types have their own patterns). Plain text, never a pattern.
    keywords: Mapped[list[str]] = mapped_column(ARRAY(String(60)), nullable=False, server_default="{}")
    # False while the module that registered the type is switched off, no longer allowed or removed: its
    # assignments stay, but it isn't offered, browsed or detected.
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class Composition(UUIDPrimaryKey, Timestamps, Base):
    """A musical work that recordings perform."""

    __tablename__ = "compositions"

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    title_normalized: Mapped[str] = mapped_column(String(500), nullable=False)
    musicbrainz_work_id: Mapped[uuid.UUID | None] = mapped_column(unique=True)
    iswc: Mapped[str | None] = mapped_column(String(15))
    language: Mapped[str | None] = mapped_column(String(16))
    notes: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="auto"
    )  # auto|user|musicbrainz|module
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # The original recording when it is in the library; the credited original artist even when it is not.
    original_track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    original_artist_name: Mapped[str | None] = mapped_column(String(500))

    __table_args__ = (Index("ix_compositions_title_normalized", "title_normalized"),)


class CompositionArtist(UUIDPrimaryKey, Base):
    """Who a composition belongs to: original performing artist, composers, songwriters, lyricists, arrangers."""

    __tablename__ = "composition_artists"

    composition_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("compositions.id", ondelete="CASCADE"), nullable=False
    )
    artist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artists.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(500), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")

    __table_args__ = (
        Index("uq_composition_artists_role_name", "composition_id", "role", func.lower(name), unique=True),
        CheckConstraint(
            "role IN ('original_artist', 'composer', 'songwriter', 'lyricist', 'arranger')", name="role"
        ),
    )


class CompositionGenre(Base):
    """Genres of the composition itself (separate from the genres of each recording)."""

    __tablename__ = "composition_genres"

    composition_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("compositions.id", ondelete="CASCADE"), primary_key=True
    )
    genre_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("genres.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(24), nullable=False, server_default="user")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class RecordingRelationship(UUIDPrimaryKey, Timestamps, Base):
    """``recording_of``: a recording performs a composition. ``derived_from``: a recording was made from another
    recording (nightcore, sped up, remix, edit, mashup source). Derivations never form a cycle.

    ``suggested`` relationships wait for review; ``confirmed`` and ``rejected`` ones set by a person (or a
    confident automatic match) are never overwritten by detection, and rejected ones are not suggested again.
    Deleting a recording deletes only its relationships, never the related recordings.
    """

    __tablename__ = "recording_relationships"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    composition_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("compositions.id", ondelete="CASCADE")
    )
    related_track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="suggested")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="auto")
    method: Mapped[str | None] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0"))
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(
            "(kind = 'recording_of' AND composition_id IS NOT NULL AND related_track_id IS NULL) OR "
            "(kind = 'derived_from' AND related_track_id IS NOT NULL AND composition_id IS NULL)",
            name="target",
        ),
        CheckConstraint("related_track_id IS NULL OR related_track_id <> track_id", name="not_self"),
        CheckConstraint("status IN ('suggested', 'confirmed', 'rejected')", name="status"),
        Index(
            "uq_recording_relationships_composition",
            "track_id",
            "composition_id",
            unique=True,
            postgresql_where=text("kind = 'recording_of'"),
        ),
        Index(
            "uq_recording_relationships_derived",
            "track_id",
            "related_track_id",
            unique=True,
            postgresql_where=text("kind = 'derived_from'"),
        ),
        Index("ix_recording_relationships_composition_id", "composition_id"),
        Index("ix_recording_relationships_related_track_id", "related_track_id"),
        Index("ix_recording_relationships_review", "status", "confidence"),
    )


class RecordingVersionAssignment(Base):
    """A version type of a recording, with where it came from. Rejected rows stop the type being suggested again."""

    __tablename__ = "recording_version_assignments"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    version_slug: Mapped[str] = mapped_column(
        ForeignKey("recording_version_types.slug", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="suggested")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="title")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0"))
    evidence: Mapped[str | None] = mapped_column(String(300))
    # Phase 33: every source that agreed ({origin, confidence, evidence, module_id?}), best first; ``evidence`` is the
    # best one's text. ``module_id``: the module that assigned it (origin ``module``).
    sources: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    module_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("status IN ('suggested', 'confirmed', 'rejected')", name="status"),
        Index("ix_recording_version_assignments_slug", "version_slug", "status"),
        Index(
            "ix_recording_version_assignments_module",
            "module_id",
            postgresql_where=text("module_id IS NOT NULL"),
        ),
    )


class TrackGenreSuggestion(Base):
    """A genre suggested for a recording from its relationships (Phase 33): the original's genres for a confirmed
    same-performance edit, or a genre a version type implies (piano or orchestral arrangement → Classical). It's
    only a suggestion: it never changes the track's genres until someone accepts it, and a dismissed one isn't
    suggested again."""

    __tablename__ = "track_genre_suggestions"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    genre_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("genres.id", ondelete="CASCADE"), primary_key=True)
    reason: Mapped[str] = mapped_column(String(24), nullable=False)  # original_recording | version_type
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="suggested")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0.4"))
    evidence: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('suggested', 'accepted', 'dismissed')", name="status"),
        CheckConstraint("reason IN ('original_recording', 'version_type')", name="reason"),
    )


class RecordingArtistCredit(UUIDPrimaryKey, Base):
    """A credit on a recording beyond its performing artists (``track_artists``): the original artist of a cover,
    the remixer, the editor of a nightcore edit, the uploader or source channel (never a performer by itself)."""

    __tablename__ = "recording_artist_credits"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    artist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artists.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(500), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    # user | derived | source | title | source_title | tags | musicbrainz (Phase 33: the real origin of each
    # automatic credit, so a detection pass only prunes what it checked again)
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="auto")
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0"))
    evidence: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("uq_recording_artist_credits_role_name", "track_id", "role", func.lower(name), unique=True),
        Index("ix_recording_artist_credits_artist", "artist_id", "role"),
        CheckConstraint(
            "role IN ('original_artist', 'performer', 'cover_artist', 'remixer', 'editor', 'producer', 'featured', "
            "'composer', 'songwriter', 'arranger', 'uploader', 'source_channel')",
            name="role",
        ),
    )


class RecordingSimilarityScore(Base):
    """How alike two recordings are by one method, kept as evidence: ``fingerprint`` (stored Chromaprint
    fingerprints), ``tempo`` (BPM, key and length ratios from the local analysis) and, Phase 33, ``fp_adjusted`` (the
    audio compared after undoing a measured speed or pitch change; ``details`` say how)."""

    __tablename__ = "recording_similarity_scores"

    track_a_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True
    )
    track_b_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True
    )
    method: Mapped[str] = mapped_column(String(16), primary_key=True)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    computed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("track_a_id < track_b_id", name="ordered"),
        Index("ix_recording_similarity_scores_b", "track_b_id"),
    )


class RecordingRelationshipReview(UUIDPrimaryKey, Base):
    """What a person decided about versions, relationships and credits (an audit trail for corrections), and what
    duplicate merges carried over. Rows outlive their recording (``track_id`` is set to null)."""

    __tablename__ = "recording_relationship_reviews"

    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    relationship_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("recording_relationships.id", ondelete="SET NULL")
    )
    composition_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("compositions.id", ondelete="SET NULL")
    )
    subject: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # relationship | version_types | credits | composition | genres | source | recording (a duplicate merge)
    action: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # confirm | reject | create | delete | edit | merge
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_recording_relationship_reviews_track", "track_id"),)


class UserVersionPreferences(Base):
    """Which versions someone prefers or never wants, applied to search, imports, recommendations, radio, mixes,
    automatic matching and smart playlists."""

    __tablename__ = "user_version_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="include_all")
    preferred_types: Mapped[list[str]] = mapped_column(ARRAY(String(32)), nullable=False, server_default="{}")
    excluded_types: Mapped[list[str]] = mapped_column(ARRAY(String(32)), nullable=False, server_default="{}")
    explicit: Mapped[str] = mapped_column(
        String(8), nullable=False, server_default="any"
    )  # any | explicit | clean
    separate_versions: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    substitute_in_imports: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )


@event.listens_for(Track.title, "set")
def _title_changed(target: Track, value: Any, oldvalue: Any, _initiator: Any) -> None:
    """Keep the base-title key current; a retitled recording gets its versions detected again (manual
    decisions are kept)."""
    from sonara.services.versions.detect import title_key

    target.title_key = title_key(value) or None
    if oldvalue not in (NO_VALUE, NEVER_SET) and oldvalue != value:
        target.versions_checked_at = None
