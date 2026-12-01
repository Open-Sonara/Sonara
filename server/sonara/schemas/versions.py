"""Recording versions I/O: version types, credits, relationships, compositions and preferences."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.models import (
    Composition,
    RecordingArtistCredit,
    RecordingRelationship,
    RecordingVersionAssignment,
    RecordingVersionType,
)
from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.library import TrackOut


class VersionTypeOut(Schema):
    slug: str
    name: str
    description: str | None
    category: str
    same_performance: bool
    builtin: bool
    browsable: bool
    track_count: int = 0
    keywords: list[str] = Field(
        default_factory=list, description="Words that name the type in titles (custom types)."
    )
    module_id: str | None = Field(default=None, description="The module that registered the type.")
    active: bool = Field(default=True, description="False while the module that registered it can't be used.")

    @classmethod
    def from_row(cls, row: RecordingVersionType, count: int = 0) -> VersionTypeOut:
        return cls(slug=row.slug, name=row.name, description=row.description, category=row.category,
                   same_performance=row.same_performance, builtin=row.builtin, browsable=row.browsable,
                   track_count=count, keywords=list(row.keywords or []), module_id=row.module_id,
                   active=row.active)  # fmt: skip


class VersionTypeIn(Schema):
    slug: str | None = Field(default=None, max_length=32)
    name: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=500)
    category: Literal["original", "edit", "performance", "arrangement", "derivative", "release", "other"] = (
        "other"
    )
    same_performance: bool = False
    keywords: list[str] = Field(default_factory=list, max_length=20)


class VersionTypeUpdate(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=500)
    category: (
        Literal["original", "edit", "performance", "arrangement", "derivative", "release", "other"] | None
    ) = None
    same_performance: bool | None = None
    browsable: bool | None = None
    keywords: list[str] | None = Field(default=None, max_length=20)


class EvidenceOut(Schema):
    origin: str
    confidence: float
    evidence: str | None = None
    module_id: str | None = None


class AssignmentOut(Schema):
    slug: str
    status: str
    origin: str
    confidence: float
    evidence: str | None
    sources: list[EvidenceOut] = Field(
        default_factory=list, description="Every source that agreed, best first."
    )
    module_id: str | None = None

    @classmethod
    def from_row(cls, row: RecordingVersionAssignment) -> AssignmentOut:
        sources = [EvidenceOut(origin=str(e.get("origin")), confidence=float(e.get("confidence") or 0),
                               evidence=e.get("evidence"), module_id=e.get("module_id"))
                   for e in row.sources or [] if isinstance(e, dict) and e.get("origin")]  # fmt: skip
        return cls(slug=row.version_slug, status=row.status, origin=row.origin, confidence=row.confidence,
                   evidence=row.evidence, sources=sources, module_id=row.module_id)  # fmt: skip


class SimilarityOut(Schema):
    """How alike two recordings are by one method: ``fingerprint`` (stored audio fingerprints), ``tempo`` (BPM, key
    and length from the local analysis) or ``fp_adjusted`` (compared by sound after undoing a speed or pitch change;
    ``details`` has ``transform``, ``ratio``, ``semitones``)."""

    method: str
    score: float
    details: dict[str, Any]
    computed_at: UTCDateTime


class CreditOut(Schema):
    id: uuid.UUID
    name: str
    role: str
    artist_id: uuid.UUID | None
    origin: str = Field(
        description="user | title | source_title | tags | musicbrainz | source (what an upload said) | derived "
        "(an edit keeps its original's performers)"
    )
    verified: bool
    confidence: float
    evidence: str | None

    @classmethod
    def from_row(cls, row: RecordingArtistCredit) -> CreditOut:
        return cls(id=row.id, name=row.name, role=row.role, artist_id=row.artist_id, origin=row.origin,
                   verified=row.verified, confidence=row.confidence, evidence=row.evidence)  # fmt: skip


class CompositionRef(Schema):
    id: uuid.UUID
    title: str
    original_artist: str | None
    musicbrainz_work_id: uuid.UUID | None
    verified: bool

    @classmethod
    def from_row(cls, row: Composition) -> CompositionRef:
        return cls(id=row.id, title=row.title, original_artist=row.original_artist_name,
                   musicbrainz_work_id=row.musicbrainz_work_id, verified=row.verified)  # fmt: skip


class RelationshipOut(Schema):
    id: uuid.UUID
    kind: str
    status: str
    origin: str
    method: str | None
    confidence: float
    evidence: dict[str, Any]
    track_id: uuid.UUID
    composition: CompositionRef | None = None
    related_track: TrackOut | None = None
    track: TrackOut | None = None
    created_at: UTCDateTime
    similarity: list[SimilarityOut] = Field(default_factory=list)

    @classmethod
    def from_row(cls, row: RecordingRelationship, **extra: Any) -> RelationshipOut:
        return cls(id=row.id, kind=row.kind, status=row.status, origin=row.origin, method=row.method,
                   confidence=row.confidence, evidence=row.evidence or {}, track_id=row.track_id,
                   created_at=row.created_at, **extra)  # fmt: skip


class VersionEntryOut(Schema):
    track: TrackOut
    types: list[str]
    relation: str
    status: str
    relationship_id: uuid.UUID | None
    confidence: float | None
    plays: int | None = None
    similarity: list[SimilarityOut] = Field(default_factory=list)


class OriginalOut(Schema):
    track: TrackOut | None
    missing: bool = Field(description="This is a version and the original recording is not in the library.")
    title: str | None
    artist: str | None


class LinkOut(Schema):
    relationship: RelationshipOut
    track: TrackOut
    similarity: list[SimilarityOut] = Field(default_factory=list)


class GenreSuggestionOut(Schema):
    id: uuid.UUID
    name: str
    slug: str
    reason: str = Field(description="original_recording or version_type")
    confidence: float
    evidence: str | None


class TrackVersionsOut(Schema):
    track_id: uuid.UUID
    types: list[AssignmentOut]
    credits: list[CreditOut]
    credits_locked: bool
    compositions: list[RelationshipOut]
    derived_from: list[LinkOut]
    derivatives: list[LinkOut]
    other_versions: list[VersionEntryOut]
    original: OriginalOut
    source_title: str | None = None
    source_description: str | None = None
    genre_suggestions: list[GenreSuggestionOut] = Field(default_factory=list)


class CompareOut(Schema):
    """What Sonara measured about two recordings, and how they're linked."""

    track_id: uuid.UUID
    other_id: uuid.UUID
    similarity: list[SimilarityOut]
    relationships: list[RelationshipOut]


class SourceIn(Schema):
    source_title: str | None = Field(default=None, max_length=500)
    source_description: str | None = Field(default=None, max_length=2000)


class GenreDecisionIn(Schema):
    status: Literal["accepted", "dismissed"]


class ModuleTypeIn(Schema):
    slug: str = Field(max_length=32)
    confidence: float = Field(ge=0, le=1)
    evidence: str | None = Field(default=None, max_length=300)


class ModuleTypesIn(Schema):
    """The calling module's version types for a track (replacing what it said before)."""

    types: list[ModuleTypeIn] = Field(max_length=10)


class CompositionArtistOut(Schema):
    name: str
    role: str
    artist_id: uuid.UUID | None


class CompositionGenreOut(Schema):
    id: uuid.UUID
    name: str
    slug: str
    source: str


class CompositionOut(Schema):
    id: uuid.UUID
    title: str
    musicbrainz_work_id: uuid.UUID | None
    iswc: str | None
    language: str | None
    notes: str | None
    origin: str
    verified: bool
    original_artist: str | None
    original_track: TrackOut | None
    artists: list[CompositionArtistOut]
    genres: list[CompositionGenreOut]
    recordings: list[VersionEntryOut]
    plays: int = Field(description="Your plays across all recordings.")
    updated_at: UTCDateTime


class CompositionIn(Schema):
    title: str = Field(min_length=1, max_length=500)
    original_artist: str | None = Field(default=None, max_length=500)
    musicbrainz_work_id: uuid.UUID | None = None
    genre_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    original_track_id: uuid.UUID | None = None


class CompositionArtistIn(Schema):
    name: str = Field(min_length=1, max_length=500)
    role: Literal["composer", "songwriter", "lyricist", "arranger"]


class CompositionUpdate(Schema):
    title: str | None = Field(default=None, min_length=1, max_length=500)
    original_artist: str | None = Field(default=None, max_length=500)
    musicbrainz_work_id: uuid.UUID | None = None
    original_track_id: uuid.UUID | None = None
    iswc: str | None = Field(default=None, max_length=15)
    language: str | None = Field(default=None, max_length=16)
    notes: str | None = Field(default=None, max_length=4000)
    artists: list[CompositionArtistIn] | None = Field(default=None, max_length=50)


class RelationshipIn(Schema):
    kind: Literal["recording_of", "derived_from"]
    composition_id: uuid.UUID | None = None
    related_track_id: uuid.UUID | None = None
    new_composition: CompositionIn | None = None


class StatusIn(Schema):
    status: Literal["confirmed", "rejected"]


class BulkReviewIn(Schema):
    relationship_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    status: Literal["confirmed", "rejected"]


class TypeReviewIn(Schema):
    track_id: uuid.UUID
    slug: str = Field(max_length=32)
    status: Literal["confirmed", "rejected"]


class TypesIn(Schema):
    types: list[str] = Field(max_length=20)


class CreditIn(Schema):
    name: str = Field(min_length=1, max_length=500)
    role: str = Field(max_length=20)
    artist_id: uuid.UUID | None = None


class CreditsIn(Schema):
    credits: list[CreditIn] = Field(max_length=100)


class SuggestedTypeOut(Schema):
    track: TrackOut
    type: AssignmentOut


class ReviewOut(Schema):
    relationships: list[RelationshipOut]
    total: int
    types: list[SuggestedTypeOut]


class ArtistVersionsOut(Schema):
    own: list[TrackOut]
    remixes_by: list[TrackOut]
    covers_by: list[TrackOut]
    covers_of: list[TrackOut]
    related: list[TrackOut]


class VersionPreferences(Schema):
    mode: Literal["include_all", "prefer_original", "prefer_types"] = "include_all"
    preferred_types: list[str] = Field(default_factory=list, max_length=40)
    excluded_types: list[str] = Field(default_factory=list, max_length=40)
    explicit: Literal["any", "explicit", "clean"] = "any"
    separate_versions: bool = False
    substitute_in_imports: bool = False


class CompositionStatOut(Schema):
    composition: CompositionRef
    plays: int
    recordings: list[dict[str, Any]]
