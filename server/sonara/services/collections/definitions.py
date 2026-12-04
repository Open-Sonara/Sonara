"""Collection definitions per kind (``collections.definition``), validated when a collection is created or changed.

A definition says what the collection is about; requirements are built from it by the identity builder
(``requirements.on_definition_changed``). The subject ids also go to typed columns (``artist_id``, ``album_id``,
``release_group_id``, ``edition_id``) so lookups are indexed and merges re-key them.

==================  =========================================================================================
kind                definition
==================  =========================================================================================
``artist``          ``artist_id`` (a library artist) or ``musicbrainz_artist_id`` (one of them), ``release_types``
                    (album, single, ep, broadcast, other, and secondary words such as live, compilation,
                    soundtrack, remix), ``include_appearances``, ``include_unofficial``
``release``         ``album_id`` (an owned album) or ``edition_id`` (a catalog edition), or both
``release_group``   ``release_group_id``, ``preferred_edition_id`` (an edition of that group), ``edition_ids``
                    (more editions monitored on their own)
``recording_set``   ``{}`` (members are requirements added by hand, from imports or by Flow)
``version_set``     ``version_types`` (1-8 version type slugs), and ``artist_id`` or ``composition_id`` (or
                    neither: the whole library), ``include_missing_originals``
``video_set``       ``video_kinds`` (official, lyric, live, acoustic, visualizer, user, alternate), and ``artist_id``
                    or ``album_id`` (or neither: every owned recording)
``dynamic``         ``rules``: a smart playlist rule tree (``services/discovery/rules.py``)
``custom``          ``notes`` (text up to 2000 characters); members are requirements, as for recording sets
==================  =========================================================================================

Every kind may also carry ``exclusions``: exclusion rules (presets, artists, releases, genres, tags and a condition
tree; ``services/collections/exclusions.py``), applied to its catalog requirements.

Module kinds (``module:<module id>:<key>``) are accepted by the database but refused here until modules can declare
collection types in their manifest.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import Album, Artist, Composition, ReleaseEdition, ReleaseGroup
from sonara.models.collections import COLLECTION_KINDS, MODULE_KIND_PREFIX
from sonara.services.collections.base import NotSupported

MAX_BYTES = 64 * 1024
RELEASE_WORDS = ("album", "single", "ep", "broadcast", "other", "live", "compilation", "soundtrack", "remix",
                 "dj_mix", "mixtape", "demo", "spokenword", "interview", "audiobook", "audio_drama",
                 "field_recording")  # fmt: skip
VIDEO_KINDS = ("official", "lyric", "live", "acoustic", "visualizer", "user", "alternate")


class _Def(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Phase 35 (B2): exclusion rules of any kind (services/collections/exclusions.py); left out when unset
    exclusions: dict[str, Any] | None = None

    @field_validator("exclusions")
    @classmethod
    def _exclusions(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        from sonara.services.collections import exclusions

        return exclusions.clean(value) or None


class ArtistDefinition(_Def):
    artist_id: uuid.UUID | None = None
    musicbrainz_artist_id: uuid.UUID | None = None
    release_types: list[str] = Field(default_factory=lambda: ["album"], max_length=len(RELEASE_WORDS))
    include_appearances: bool = False
    include_unofficial: bool = False

    @field_validator("release_types")
    @classmethod
    def _types(cls, value: list[str]) -> list[str]:
        unknown = [v for v in value if v not in RELEASE_WORDS]
        if unknown:
            raise ValueError(f"release types are among {', '.join(RELEASE_WORDS)}")
        return sorted(set(value))

    @model_validator(mode="after")
    def _subject(self) -> ArtistDefinition:
        if self.artist_id is None and self.musicbrainz_artist_id is None:
            raise ValueError("an artist collection needs artist_id or musicbrainz_artist_id")
        return self


class ReleaseDefinition(_Def):
    album_id: uuid.UUID | None = None
    edition_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _subject(self) -> ReleaseDefinition:
        if self.album_id is None and self.edition_id is None:
            raise ValueError("a release collection needs album_id or edition_id")
        return self


class ReleaseGroupDefinition(_Def):
    release_group_id: uuid.UUID
    preferred_edition_id: uuid.UUID | None = None
    edition_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)


class RecordingSetDefinition(_Def):
    pass


class VersionSetDefinition(_Def):
    version_types: list[str] = Field(min_length=1, max_length=8)
    artist_id: uuid.UUID | None = None
    composition_id: uuid.UUID | None = None
    include_missing_originals: bool = False

    @field_validator("version_types")
    @classmethod
    def _slugs(cls, value: list[str]) -> list[str]:
        if any(not isinstance(v, str) or not v or len(v) > 32 for v in value):
            raise ValueError("version type slugs")
        return sorted(set(value))


class VideoSetDefinition(_Def):
    video_kinds: list[str] = Field(
        default_factory=lambda: ["official"], min_length=1, max_length=len(VIDEO_KINDS)
    )
    artist_id: uuid.UUID | None = None
    album_id: uuid.UUID | None = None

    @field_validator("video_kinds")
    @classmethod
    def _kinds(cls, value: list[str]) -> list[str]:
        if any(v not in VIDEO_KINDS for v in value):
            raise ValueError(f"video kinds are among {', '.join(VIDEO_KINDS)}")
        return sorted(set(value))


class DynamicDefinition(_Def):
    rules: dict[str, Any]


class CustomDefinition(_Def):
    notes: str | None = Field(default=None, max_length=2000)


MODELS: dict[str, type[_Def]] = {
    "artist": ArtistDefinition,
    "release": ReleaseDefinition,
    "release_group": ReleaseGroupDefinition,
    "recording_set": RecordingSetDefinition,
    "version_set": VersionSetDefinition,
    "video_set": VideoSetDefinition,
    "dynamic": DynamicDefinition,
    "custom": CustomDefinition,
}
assert set(MODELS) == set(COLLECTION_KINDS)


@dataclass(slots=True)
class Validated:
    definition: dict[str, Any]
    subject: dict[str, uuid.UUID | None] = field(
        default_factory=dict
    )  # artist_id, album_id, release_group_id, edition_id


def _exists(db: Session, model: type[Any], ident: uuid.UUID | None, field_name: str) -> None:
    if ident is not None and db.get(model, ident) is None:
        raise NotFound(f"{field_name.replace('_id', '').replace('_', ' ').capitalize()} not found.",
                       details={"field": field_name})  # fmt: skip


def validate(db: Session, kind: str, definition: Any) -> Validated:
    """A clean definition and the subject columns for ``kind``; 422 for an invalid definition, 404 for ids that
    don't exist, ``not_supported`` for module kinds."""
    if kind.startswith(MODULE_KIND_PREFIX):
        raise NotSupported(
            "Collection types from modules aren't supported yet.", details={"feature": "module_kinds"}
        )
    model = MODELS.get(kind)
    if model is None:
        raise ValidationFailed({"kind": [f"one of {', '.join(COLLECTION_KINDS)}"]})
    raw = definition if definition is not None else {}
    if not isinstance(raw, dict):
        raise ValidationFailed({"definition": ["an object"]})
    if len(json.dumps(raw, default=str).encode("utf-8")) > MAX_BYTES:
        raise ValidationFailed({"definition": [f"at most {MAX_BYTES // 1024} KB"]})
    try:
        parsed = model.model_validate(raw)
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            name = ".".join(["definition", *(str(p) for p in err["loc"])])
            fields.setdefault(name, []).append(str(err["msg"]).removeprefix("Value error, "))
        raise ValidationFailed(fields) from exc
    subject: dict[str, uuid.UUID | None] = {"artist_id": None, "album_id": None, "release_group_id": None,
                                            "edition_id": None}  # fmt: skip
    if isinstance(parsed, ArtistDefinition | VersionSetDefinition | VideoSetDefinition):
        _exists(db, Artist, parsed.artist_id, "artist_id")
        subject["artist_id"] = parsed.artist_id
    if isinstance(parsed, VersionSetDefinition):
        _exists(db, Composition, parsed.composition_id, "composition_id")
    if isinstance(parsed, ReleaseDefinition | VideoSetDefinition):
        _exists(db, Album, parsed.album_id, "album_id")
        subject["album_id"] = parsed.album_id
    if isinstance(parsed, ReleaseDefinition):
        _exists(db, ReleaseEdition, parsed.edition_id, "edition_id")
        subject["edition_id"] = parsed.edition_id
    if isinstance(parsed, ReleaseGroupDefinition):
        _exists(db, ReleaseGroup, parsed.release_group_id, "release_group_id")
        subject["release_group_id"] = parsed.release_group_id
        for edition_id in [parsed.preferred_edition_id, *parsed.edition_ids]:
            if edition_id is None:
                continue
            edition = db.get(ReleaseEdition, edition_id)
            if edition is None or edition.release_group_id != parsed.release_group_id:
                raise ValidationFailed(
                    {"definition.preferred_edition_id": ["an edition of this release group"]}
                )
        subject["edition_id"] = parsed.preferred_edition_id
    if isinstance(parsed, DynamicDefinition):
        from sonara.services.discovery import rules as rule_engine

        parsed = DynamicDefinition(rules=rule_engine.validate(parsed.rules, db), exclusions=parsed.exclusions)
    dumped = parsed.model_dump(mode="json")
    if dumped.get("exclusions") is None:
        dumped.pop("exclusions", None)
    return Validated(dumped, subject)
