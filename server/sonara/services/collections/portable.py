"""B5 (experience): import and export of collection definitions (§51.31) and template kind ``collection``. Exports
keep provider identifiers and public catalog ids, never signed URLs, storage keys, file paths or credentials. Imports
(JSON, CSV, playlist files and links through the existing parsers and ``providers.preview``, Sonara templates) match
first, then add requirements for the rest; imported automation and acquisition settings arrive switched off with
``needs_review`` (like Flow's ``portable.import_file``). Owns job kinds ``import`` and ``export``.

**The file** (``<name>.sonara-collection.json``)::

    {"format": "sonara-collection", "format_version": 1, "name": "...", "description": "...", "kind": "artist",
     "definition": {...}, "subject": {"artist": {"name", "musicbrainz_id"}, "album": {...}, "release_group": {...},
     "edition": {...}, "editions": [...], "composition": {...}}, "artwork_url": "https://...",
     "profile": {"name", "official_key"}, "monitoring": "full", "acquisition_mode": "suggest", "scope": "personal",
     "requirements": [{"kind", "title", "artist", "release", "disc_number", "position", "length_ms", "isrc",
                       "musicbrainz_recording_id", "provider_ids": {"spotify": "..."}, "versions", "state",
                       "exclusion_reason", "source", "version_constraint", "quality_constraint"}],
     "public": true, "exported_at": "...", "sonara_version": "1.9.0"}

**Export** names what the collection is about by public catalog identifiers (MusicBrainz ids, ISRCs, the services'
own ids) next to names, so another server can find the same things. A public export (the default: community sharing,
migration) leaves out everything local: this server's ids, the owner, shares, history and decisions; a backup
(``public=false``) also keeps this server's ids (``definition`` and requirements' ``track_id``) so an import here
links straight back. Neither ever holds file paths, storage keys, signed URLs or credentials (an artwork address
that looks signed is dropped). Smart-playlist rules name genres, moods and tags by slug or name, artists and albums
by name and MusicBrainz id. CSV exports (one requirement per row) are for editing by hand and other tools.

**Import** checks the file strictly, finds each subject on this server (by its local id in a backup made here, else by
MusicBrainz id) and creates a **paused** collection with monitoring and acquisition off, ``needs_review``, owned by the
importer (personal, unless the file says ``system`` and the importer has ``collections.manage``). A subject that
can't be found never widens the collection: an album, release, artist video set or rule set that isn't here becomes
a recording set of the file's requirements. Requirements added by hand (and every requirement of recording sets and
custom collections) are added through ``requirements.add``; catalog requirements come back from the catalog scan.
Exclusions in the file are applied to requirements that exist after the import; the review lists the rest.

Playlist files (CSV, M3U, plain text, Spotify and Sonara playlist exports) and links (``providers``' importers)
become recording sets: identifiers first (MusicBrainz, ISRC, the service's own id, kept as an external recording),
then title and artist (an external recording), never a library track picked by title alone: the matching engine
verifies what the library already has. Large lists run as an ``import`` job.
"""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.errors import Forbidden, SonaraError, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Collection,
    CollectionJob,
    CollectionProfile,
    CollectionRequirement,
    Composition,
    ExternalRecording,
    ExternalRecordingIdentifier,
    Genre,
    Mood,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
    Tag,
    Track,
    TrackExternalId,
    User,
)
from sonara.models.collections import COLLECTION_KINDS
from sonara.services.collections import events, history, jobs, keys
from sonara.services.collections.base import NotSupported, require_enabled

FORMAT = "sonara-collection"
FORMAT_VERSION = 1
MAX_FILE = 4 * 1024 * 1024
MAX_REQUIREMENTS = 20_000
INLINE_ENTRIES = 300
SET_KINDS = ("recording_set", "custom")
HAND_SOURCES = ("user", "import", "rule", "flow", "module", "blend")
_SIGNED = re.compile(r"[?&](x-amz-|signature=|sig=|token=|expires=|x-goog-|se=|sv=|key=)", re.IGNORECASE)
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class FileInvalid(SonaraError):
    status_code, code = 422, "validation_error"


class FileTooLarge(SonaraError):
    status_code, code = 413, "payload_too_large"


# --- the file ----------------------------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RequirementEntry(_Strict):
    kind: Literal["recording", "edition_track", "composition", "video"] = "recording"
    title: str | None = Field(default=None, max_length=500)
    artist: str | None = Field(default=None, max_length=500)
    release: str | None = Field(default=None, max_length=500)
    disc_number: int | None = Field(default=None, ge=1, le=999)
    position: int | None = Field(default=None, ge=1, le=9999)
    length_ms: int | None = Field(default=None, ge=0, le=86_400_000)
    isrc: str | None = Field(default=None, max_length=15)
    musicbrainz_recording_id: uuid.UUID | None = None
    musicbrainz_release_id: uuid.UUID | None = None
    provider_ids: dict[str, str] = Field(default_factory=dict, max_length=20)
    versions: list[str] = Field(default_factory=list, max_length=8)
    version_constraint: dict[str, Any] = Field(default_factory=dict)
    quality_constraint: dict[str, Any] = Field(default_factory=dict)
    state: Literal["eligible", "excluded", "ignored"] = "eligible"
    exclusion_reason: str | None = Field(default=None, max_length=64)
    source: str | None = Field(default=None, max_length=16)
    track_id: uuid.UUID | None = None  # backups only

    @field_validator("provider_ids")
    @classmethod
    def _providers(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not k or len(k) > 24 or not v or len(str(v)) > 200 for k, v in value.items()):
            raise ValueError("provider ids are {provider: id} (24 and 200 characters at most)")
        return {k: str(v) for k, v in value.items()}


class CollectionFile(_Strict):
    format: Literal["sonara-collection"]
    format_version: int
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    kind: str = Field(min_length=1, max_length=64)
    definition: dict[str, Any] = Field(default_factory=dict)
    subject: dict[str, Any] = Field(default_factory=dict)
    artwork_url: str | None = Field(default=None, max_length=2000)
    profile: dict[str, Any] | None = None
    monitoring: str = Field(default="disabled", max_length=16)
    acquisition_mode: str = Field(default="disabled", max_length=16)
    scope: Literal["personal", "shared", "system"] = "personal"
    requirements: list[RequirementEntry] = Field(default_factory=list, max_length=MAX_REQUIREMENTS)
    public: bool = True
    exported_at: str | None = Field(default=None, max_length=40)
    sonara_version: str | None = Field(default=None, max_length=32)
    version: str | None = Field(default=None, max_length=32)
    author: str | None = Field(default=None, max_length=200)

    @field_validator("format_version")
    @classmethod
    def _format_version(cls, value: int) -> int:
        if value > FORMAT_VERSION:
            raise ValueError(f"made with a newer Sonara (format version {value}); update Sonara to import it")
        if value < FORMAT_VERSION:
            raise ValueError("not a format version Sonara knows")
        return value

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        if value not in COLLECTION_KINDS:
            raise ValueError(f"one of {', '.join(COLLECTION_KINDS)}")
        return value

    @field_validator("artwork_url")
    @classmethod
    def _artwork(cls, value: str | None) -> str | None:
        return value if value and value.startswith("https://") and not _SIGNED.search(value) else None


def _errors(exc: ValidationError, prefix: str = "file") -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    for err in exc.errors():
        loc = ".".join(str(p) for p in (prefix, *err["loc"]))
        fields.setdefault(loc, []).append(str(err["msg"]).removeprefix("Value error, "))
    return fields


def _parse(raw: Any) -> CollectionFile:
    if not isinstance(raw, dict):
        raise ValidationFailed({"file": ["a collection file (a JSON object)"]})
    try:
        size = len(json.dumps(raw, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationFailed({"file": ["the file holds values that aren't JSON"]}) from exc
    if size > MAX_FILE:
        raise FileTooLarge(f"A collection file can be at most {MAX_FILE // (1024 * 1024)} MB.")
    if raw.get("format") != FORMAT:
        raise ValidationFailed(
            {"file.format": ['this isn\'t a Sonara collection file ("format": "sonara-collection")']}
        )
    try:
        return CollectionFile.model_validate(raw)
    except ValidationError as exc:
        raise ValidationFailed(_errors(exc)) from exc


def parse_file(content: Any) -> dict[str, Any]:
    """Check a portable collection file (also template kind ``collection``); 422 when this server can't read it."""
    return _parse(content).model_dump(mode="json")


# --- export ------------------------------------------------------------------------------------------------------


def _artist_ref(db: Session, artist_id: Any) -> dict[str, Any] | None:
    artist = db.get(Artist, uuid.UUID(str(artist_id))) if artist_id else None
    if artist is None:
        return None
    return {
        "name": artist.name,
        "musicbrainz_id": str(artist.musicbrainz_id) if artist.musicbrainz_id else None,
    }


def _album_ref(db: Session, album_id: Any) -> dict[str, Any] | None:
    album = db.get(Album, uuid.UUID(str(album_id))) if album_id else None
    if album is None:
        return None
    return {"title": album.title, "artist": album.album_artist.name if album.album_artist else None,
            "year": album.release_year or album.original_year, "barcode": album.barcode,
            "musicbrainz_release_id": str(album.musicbrainz_release_id) if album.musicbrainz_release_id else None,
            "musicbrainz_release_group_id": str(album.musicbrainz_release_group_id)
            if album.musicbrainz_release_group_id else None}  # fmt: skip


def _edition_ref(db: Session, edition_id: Any) -> dict[str, Any] | None:
    edition = db.get(ReleaseEdition, uuid.UUID(str(edition_id))) if edition_id else None
    if edition is None:
        return None
    return {"title": edition.title, "artist": edition.artist_name, "edition_label": edition.edition_label,
            "country": edition.country, "release_date": edition.release_date, "barcode": edition.barcode,
            "musicbrainz_release_id": str(edition.musicbrainz_release_id) if edition.musicbrainz_release_id else None}  # fmt: skip


def _group_ref(db: Session, group_id: Any) -> dict[str, Any] | None:
    group = db.get(ReleaseGroup, uuid.UUID(str(group_id))) if group_id else None
    if group is None:
        return None
    return {"title": group.title, "artist": group.artist_name, "primary_type": group.primary_type,
            "first_release_date": group.first_release_date,
            "musicbrainz_release_group_id": str(group.musicbrainz_release_group_id)
            if group.musicbrainz_release_group_id else None,
            "musicbrainz_artist_id": str(group.musicbrainz_artist_id) if group.musicbrainz_artist_id else None}  # fmt: skip


def _rule_values_out(
    db: Session, rules: dict[str, Any], needs_setup: list[str], path: str = "rules"
) -> dict[str, Any]:
    """A smart-playlist rule tree with local ids replaced by names and public ids (``{"ref": {...}}``)."""
    from sonara.services.discovery.rules import FIELDS

    out: dict[str, Any] = {"match": rules.get("match", "all"), "rules": []}
    for n, item in enumerate(rules.get("rules", [])):
        if isinstance(item, dict) and "rules" in item:
            out["rules"].append(_rule_values_out(db, item, needs_setup, f"{path}.rules[{n}]"))
            continue
        cond = dict(item)
        spec = FIELDS.get(str(cond.get("field")))
        value = cond.get("value")
        if spec is not None and isinstance(value, str) and _UUID.match(value):
            ref: dict[str, Any] | None = None
            ident = uuid.UUID(value)
            if spec.kind == "genre" and (g := db.get(Genre, ident)) is not None:
                ref = {"genre": g.slug, "name": g.name}
            elif spec.kind == "mood" and (m := db.get(Mood, ident)) is not None:
                ref = {"mood": m.slug, "name": m.name}
            elif spec.kind == "tag" and (t := db.get(Tag, ident)) is not None:
                ref = {"tag": t.slug, "name": t.name}
            elif spec.kind == "artist":
                ref = {"artist": _artist_ref(db, ident)}
            elif spec.kind == "album":
                ref = {"album": _album_ref(db, ident)}
            if ref is None or None in ref.values():
                needs_setup.append(f"{path}.rules[{n}]")
            cond["value"] = {"ref": ref}
        out["rules"].append(cond)
    return out


def _provider_ids(db: Session, reqs: list[CollectionRequirement]) -> dict[uuid.UUID, dict[str, str]]:
    out: dict[uuid.UUID, dict[str, str]] = {r.id: {} for r in reqs}
    by_ext: dict[uuid.UUID, list[uuid.UUID]] = {}
    by_track: dict[uuid.UUID, list[uuid.UUID]] = {}
    for r in reqs:
        if r.external_recording_id:
            by_ext.setdefault(r.external_recording_id, []).append(r.id)
        track = r.track_id or r.satisfied_track_id
        if track:
            by_track.setdefault(track, []).append(r.id)
    for start in range(0, len(by_ext), 1000):
        part = list(by_ext)[start : start + 1000]
        for provider, external_id, recording_id in db.execute(select(
                ExternalRecordingIdentifier.provider, ExternalRecordingIdentifier.external_id,
                ExternalRecordingIdentifier.recording_id).where(ExternalRecordingIdentifier.recording_id.in_(part))).all():  # fmt: skip
            for rid in by_ext[recording_id]:
                out[rid].setdefault(provider, external_id)
    for start in range(0, len(by_track), 1000):
        part = list(by_track)[start : start + 1000]
        for provider, external_id, track_id in db.execute(select(TrackExternalId.provider, TrackExternalId.external_id,
                                                                 TrackExternalId.track_id)
                                                          .where(TrackExternalId.track_id.in_(part))).all():  # fmt: skip
            for rid in by_track[track_id]:
                out[rid].setdefault(provider, external_id)
    return out


def _requirement_entries(db: Session, collection: Collection, *, public: bool) -> list[dict[str, Any]]:
    reqs = list(db.scalars(select(CollectionRequirement).where(CollectionRequirement.collection_id == collection.id)
                           .order_by(CollectionRequirement.sort_key, CollectionRequirement.id).limit(MAX_REQUIREMENTS)))  # fmt: skip
    providers = _provider_ids(db, reqs)
    tracks = {t.id: t for t in db.scalars(select(Track).where(Track.id.in_(
        [r.satisfied_track_id or r.track_id for r in reqs if r.satisfied_track_id or r.track_id])))} if reqs else {}  # fmt: skip
    edition_tracks = {e.id: e for e in db.scalars(select(ReleaseEditionTrack).where(ReleaseEditionTrack.id.in_(
        [r.edition_track_id for r in reqs if r.edition_track_id])))} if reqs else {}  # fmt: skip
    editions = {e.id: e for e in db.scalars(select(ReleaseEdition).where(ReleaseEdition.id.in_(
        [r.edition_id for r in reqs if r.edition_id])))} if reqs else {}  # fmt: skip
    out = []
    for r in reqs:
        kind, _, rest = r.identity_key.partition(":")
        owned_id = r.satisfied_track_id or r.track_id
        track = tracks.get(owned_id) if owned_id else None
        position = edition_tracks.get(r.edition_track_id) if r.edition_track_id else None
        mbrec = rest if kind == "mbrec" else None
        mbrec = mbrec or (
            str(position.musicbrainz_recording_id) if position and position.musicbrainz_recording_id else None
        )
        mbrec = mbrec or (
            str(track.musicbrainz_recording_id) if track and track.musicbrainz_recording_id else None
        )
        isrc = rest.upper() if kind == "isrc" else None
        isrc = isrc or (position.isrc if position else None) or (track.isrc if track else None)
        edition = editions.get(r.edition_id) if r.edition_id else None
        entry: dict[str, Any] = {
            "kind": r.kind, "title": r.title or (track.title if track else None), "artist": r.artist_name,
            "release": r.release_title, "disc_number": r.disc_number, "position": r.position,
            "length_ms": r.length_ms, "isrc": isrc, "musicbrainz_recording_id": mbrec,
            "musicbrainz_release_id": str(edition.musicbrainz_release_id) if edition and edition.musicbrainz_release_id else None,
            "provider_ids": providers.get(r.id, {}), "versions": [],
            "version_constraint": dict(r.version_constraint or {}), "quality_constraint": dict(r.quality_constraint or {}),
            "state": r.state, "exclusion_reason": r.exclusion_reason, "source": r.source,
        }  # fmt: skip
        if kind == "comp" and "v=" in rest:
            entry["versions"] = rest.split("v=", 1)[1].split("+")[:8]
        if not public and r.track_id is not None:
            entry["track_id"] = str(r.track_id)
        out.append(entry)
    return out


def _public_definition(
    db: Session, collection: Collection, needs_setup: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The definition without this server's ids, and the subject named by public ids."""
    definition = dict(collection.definition or {})
    subject: dict[str, Any] = {}
    if definition.get("artist_id"):
        subject["artist"] = _artist_ref(db, definition["artist_id"])
        mbid = (subject["artist"] or {}).get("musicbrainz_id")
        if collection.kind == "artist" and mbid and not definition.get("musicbrainz_artist_id"):
            definition["musicbrainz_artist_id"] = mbid
    if definition.get("album_id"):
        subject["album"] = _album_ref(db, definition["album_id"])
    if definition.get("edition_id"):
        subject["edition"] = _edition_ref(db, definition["edition_id"])
    if definition.get("release_group_id"):
        subject["release_group"] = _group_ref(db, definition["release_group_id"])
    if definition.get("preferred_edition_id"):
        subject["edition"] = _edition_ref(db, definition["preferred_edition_id"])
    if definition.get("edition_ids"):
        subject["editions"] = [_edition_ref(db, e) for e in definition["edition_ids"]]
    if definition.get("composition_id"):
        work = db.get(Composition, uuid.UUID(str(definition["composition_id"])))
        subject["composition"] = {"title": work.title, "original_artist": work.original_artist_name,
                                  "musicbrainz_work_id": str(work.musicbrainz_work_id) if work.musicbrainz_work_id else None
                                  } if work else None  # fmt: skip
    if isinstance(definition.get("rules"), dict):
        definition["rules"] = _rule_values_out(db, definition["rules"], needs_setup)
    return definition, {k: v for k, v in subject.items() if v}


def export(db: Session, user: User, collection: Collection, *, public: bool = True) -> dict[str, Any]:
    """``GET /collections/{id}/export``: a portable collection file."""
    needs_setup: list[str] = []
    definition, subject = _public_definition(db, collection, needs_setup)
    if public:
        for key in ("artist_id", "album_id", "edition_id", "release_group_id", "preferred_edition_id", "edition_ids",
                    "composition_id"):  # fmt: skip
            definition.pop(key, None)
    else:
        definition = {
            **dict(collection.definition or {}),
            **{k: v for k, v in definition.items() if k == "rules"},
        }
    profile = db.get(CollectionProfile, collection.profile_id) if collection.profile_id else None
    requirement_entries = _requirement_entries(db, collection, public=public)
    artwork = (
        collection.artwork_url
        if collection.artwork_url and not _SIGNED.search(collection.artwork_url)
        else None
    )
    out = {"format": FORMAT, "format_version": FORMAT_VERSION, "name": collection.name,
           "description": collection.description, "kind": collection.kind, "definition": definition, "subject": subject,
           "artwork_url": artwork,
           "profile": {"name": profile.name, "official_key": profile.official_key} if profile else None,
           "monitoring": collection.monitoring, "acquisition_mode": collection.acquisition_mode,
           "scope": "system" if collection.scope == "system" else "personal",
           "requirements": requirement_entries, "public": public,
           "exported_at": utcnow().isoformat(), "sonara_version": __version__}  # fmt: skip
    if needs_setup:
        out["needs_setup"] = needs_setup
    history.record(db, collection, "exported", actor_id=user.id,
                   details={"public": public, "requirements": len(requirement_entries)}, merge=True)  # fmt: skip
    return out


CSV_COLUMNS = ("title", "artist", "album", "duration_ms", "isrc", "musicbrainz_recording_id", "disc", "position",
               "kind", "state", "exclusion_reason", "provider_ids")  # fmt: skip


def export_csv(db: Session, user: User, collection: Collection) -> str:
    """The requirements as CSV (one row each), for editing by hand; the columns read back as a playlist file."""
    file = export(db, user, collection, public=True)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for r in file["requirements"]:
        writer.writerow([r.get("title") or "", r.get("artist") or "", r.get("release") or "", r.get("length_ms") or "",
                         r.get("isrc") or "", r.get("musicbrainz_recording_id") or "", r.get("disc_number") or "",
                         r.get("position") or "", r["kind"], r["state"], r.get("exclusion_reason") or "",
                         ";".join(f"{k}:{v}" for k, v in sorted((r.get("provider_ids") or {}).items()))])  # fmt: skip
    return buffer.getvalue()


@jobs.handler("export")
def _run_export(db: Session, job: CollectionJob) -> dict[str, Any]:
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    user = db.get(User, job.created_by_id) if job.created_by_id else None
    if collection is None or user is None:
        from sonara.core.errors import NotFound

        raise NotFound("Collection not found.")
    return {"file": export(db, user, collection, public=bool((job.params or {}).get("public", True)))}


# --- import: finding things on this server ----------------------------------------------------------------------


def _uuid_or_none(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _find_artist(db: Session, local: Any, ref: dict[str, Any] | None, mbid: Any = None) -> uuid.UUID | None:
    if (ident := _uuid_or_none(local)) is not None and db.get(Artist, ident) is not None:
        return ident
    mb = _uuid_or_none(mbid) or _uuid_or_none((ref or {}).get("musicbrainz_id"))
    return db.scalar(select(Artist.id).where(Artist.musicbrainz_id == mb)) if mb else None


def _find_album(db: Session, local: Any, ref: dict[str, Any] | None) -> uuid.UUID | None:
    if (ident := _uuid_or_none(local)) is not None and db.get(Album, ident) is not None:
        return ident
    mb = _uuid_or_none((ref or {}).get("musicbrainz_release_id"))
    return db.scalar(select(Album.id).where(Album.musicbrainz_release_id == mb).limit(1)) if mb else None


def _find_edition(
    db: Session, local: Any, ref: dict[str, Any] | None, group_id: uuid.UUID | None = None
) -> uuid.UUID | None:
    ident = _uuid_or_none(local)
    edition = db.get(ReleaseEdition, ident) if ident is not None else None
    if edition is not None and (group_id is None or edition.release_group_id == group_id):
        return ident
    mb = _uuid_or_none((ref or {}).get("musicbrainz_release_id"))
    if mb is None:
        return None
    stmt = select(ReleaseEdition.id).where(ReleaseEdition.musicbrainz_release_id == mb)
    if group_id is not None:
        stmt = stmt.where(ReleaseEdition.release_group_id == group_id)
    return db.scalar(stmt.limit(1))


def _find_group(db: Session, local: Any, ref: dict[str, Any] | None) -> uuid.UUID | None:
    if (ident := _uuid_or_none(local)) is not None and db.get(ReleaseGroup, ident) is not None:
        return ident
    mb = _uuid_or_none((ref or {}).get("musicbrainz_release_group_id"))
    return (
        db.scalar(select(ReleaseGroup.id).where(ReleaseGroup.musicbrainz_release_group_id == mb))
        if mb
        else None
    )


def _rule_values_in(
    db: Session, rules: dict[str, Any], dropped: list[str], path: str = "rules"
) -> dict[str, Any]:
    out: dict[str, Any] = {"match": rules.get("match", "all"), "rules": []}
    for n, item in enumerate(rules.get("rules", []) if isinstance(rules.get("rules"), list) else []):
        if isinstance(item, dict) and "rules" in item:
            out["rules"].append(_rule_values_in(db, item, dropped, f"{path}.rules[{n}]"))
            continue
        if not isinstance(item, dict):
            continue
        cond = dict(item)
        value = cond.get("value")
        if isinstance(value, dict) and "ref" in value:
            ref = value["ref"] or {}
            found: uuid.UUID | None = None
            if ref.get("genre"):
                found = db.scalar(select(Genre.id).where(Genre.slug == str(ref["genre"])))
            elif ref.get("mood"):
                found = db.scalar(select(Mood.id).where(Mood.slug == str(ref["mood"])))
            elif ref.get("tag"):
                found = db.scalar(select(Tag.id).where(Tag.slug == str(ref["tag"])))
            elif ref.get("artist"):
                found = _find_artist(db, None, ref["artist"])
            elif ref.get("album"):
                found = _find_album(db, None, ref["album"])
            if found is None:
                dropped.append(f"{path}.rules[{n}] ({cond.get('field')})")
                continue
            cond["value"] = str(found)
        elif isinstance(value, str) and _UUID.match(value):
            from sonara.services.discovery.rules import FIELDS

            spec = FIELDS.get(str(cond.get("field")))
            model: Any = {"genre": Genre, "mood": Mood, "tag": Tag, "artist": Artist, "album": Album}.get(
                spec.kind if spec else ""
            )
            if model is not None and db.get(model, uuid.UUID(value)) is None:
                dropped.append(f"{path}.rules[{n}] ({cond.get('field')})")
                continue
        out["rules"].append(cond)
    return out


def _count_conditions(rules: dict[str, Any]) -> int:
    return sum(
        _count_conditions(i) if isinstance(i, dict) and "rules" in i else 1
        for i in rules.get("rules", []) or []
    )


def _resolve(db: Session, parsed: CollectionFile) -> tuple[str, dict[str, Any], list[str]]:
    """The kind and definition to create here, and what couldn't be found (a missing subject turns the collection
    into a recording set of the file's requirements instead of a wider collection)."""
    kind, d, subject = parsed.kind, dict(parsed.definition), parsed.subject or {}
    notes: list[str] = []

    def fallback(why: str) -> tuple[str, dict[str, Any], list[str]]:
        notes.append(f"{why} It was imported as a recording set of the file's recordings.")
        return "recording_set", {}, notes

    if kind == "artist":
        artist = _find_artist(db, d.get("artist_id"), subject.get("artist"), d.get("musicbrainz_artist_id"))
        mbid = d.get("musicbrainz_artist_id") or (subject.get("artist") or {}).get("musicbrainz_id")
        d.pop("artist_id", None)
        if artist is not None:
            d["artist_id"] = str(artist)
        elif mbid:
            d["musicbrainz_artist_id"] = str(mbid)
            notes.append("The artist isn't in this library; the collection follows their MusicBrainz id.")
        else:
            return fallback("The artist isn't in this library and the file has no MusicBrainz id for them.")
        return kind, d, notes
    if kind == "release":
        album = _find_album(db, d.get("album_id"), subject.get("album"))
        edition = _find_edition(db, d.get("edition_id"), subject.get("edition"))
        if album is None and edition is None:
            return fallback("The album isn't in this library or Sonara's catalog.")
        return (
            kind,
            {"album_id": str(album) if album else None, "edition_id": str(edition) if edition else None},
            notes,
        )
    if kind == "release_group":
        group = _find_group(db, d.get("release_group_id"), subject.get("release_group"))
        if group is None:
            return fallback("The release isn't in Sonara's catalog yet.")
        preferred = _find_edition(db, d.get("preferred_edition_id"), subject.get("edition"), group)
        extra = [
            e for e in (_find_edition(db, None, ref, group) for ref in subject.get("editions") or []) if e
        ]
        if subject.get("edition") and preferred is None:
            notes.append(
                "The preferred edition isn't in Sonara's catalog yet; choose one after the catalog refresh."
            )
        return kind, {"release_group_id": str(group), "preferred_edition_id": str(preferred) if preferred else None,
                      "edition_ids": [str(e) for e in dict.fromkeys(extra)]}, notes  # fmt: skip
    if kind in ("version_set", "video_set"):
        out = {k: v for k, v in d.items() if k not in ("artist_id", "album_id", "composition_id")}
        if d.get("artist_id") or subject.get("artist"):
            artist = _find_artist(db, d.get("artist_id"), subject.get("artist"))
            if artist is None:
                return fallback("The artist isn't in this library.")
            out["artist_id"] = str(artist)
        if kind == "video_set" and (d.get("album_id") or subject.get("album")):
            album = _find_album(db, d.get("album_id"), subject.get("album"))
            if album is None:
                return fallback("The album isn't in this library.")
            out["album_id"] = str(album)
        if kind == "version_set" and (d.get("composition_id") or subject.get("composition")):
            work_mb = _uuid_or_none((subject.get("composition") or {}).get("musicbrainz_work_id"))
            local = _uuid_or_none(d.get("composition_id"))
            work = local if local and db.get(Composition, local) else (
                db.scalar(select(Composition.id).where(Composition.musicbrainz_work_id == work_mb)) if work_mb else None)  # fmt: skip
            if work is None:
                return fallback("The song (composition) isn't known on this server.")
            out["composition_id"] = str(work)
        return kind, out, notes
    if kind == "dynamic":
        raw_rules = d.get("rules")
        rules: dict[str, Any] = raw_rules if isinstance(raw_rules, dict) else {"match": "all", "rules": []}
        dropped: list[str] = []
        converted = _rule_values_in(db, rules, dropped)
        if dropped:
            notes.append(f"{len(dropped)} rules name things this server doesn't have and were left out.")
        if _count_conditions(rules) and not _count_conditions(converted):
            return fallback("None of the rules could be used here.")
        return kind, {"rules": converted}, notes
    return kind, d, notes


# --- import: requirements ----------------------------------------------------------------------------------------


def _external_recording(db: Session, entry: dict[str, Any]) -> uuid.UUID | None:
    """The external recording for an entry without a MusicBrainz id or ISRC: by a service's id (kept as an identifier),
    else by its exact title and first artist (never merged across versions by a folded title: trap T4)."""
    from sonara.providers.catalog.base import ExternalTrack
    from sonara.services.external_discovery import engine
    from sonara.services.library.text import search_key
    from sonara.services.versions.detect import title_key

    title = (entry.get("title") or "").strip()[:500]
    if not title:
        return None
    artists = [
        a
        for a in (
            [entry.get("artist")] if isinstance(entry.get("artist"), str) else entry.get("artists") or []
        )
        if a
    ]
    for provider, external_id in (entry.get("provider_ids") or {}).items():
        track = ExternalTrack(provider=str(provider)[:24], id=str(external_id)[:200], title=title, artists=artists,
                              album=entry.get("release"), duration_ms=entry.get("length_ms"), isrc=entry.get("isrc"))  # fmt: skip
        return engine.upsert_recording(db, track).id
    artist_key = search_key(artists[0] if artists else "")[:300]
    found = db.scalar(select(ExternalRecording.id).where(ExternalRecording.artist_key == artist_key,
                                                         func.lower(ExternalRecording.title) == title.lower()).limit(1))  # fmt: skip
    if found is not None:
        return found
    row = ExternalRecording(title=title, artists=[a[:300] for a in artists[:10]], album=(entry.get("release") or None),
                            duration_ms=entry.get("length_ms"), isrc=entry.get("isrc"),
                            title_key=title_key(title) or search_key(title)[:500], artist_key=artist_key)  # fmt: skip
    db.add(row)
    db.flush()
    return row.id


def _item(db: Session, user: User, entry: dict[str, Any], *, backup_tracks: bool) -> dict[str, Any] | None:
    """A ``requirements.add`` item for a file entry: the strongest identifier it has."""
    item: dict[str, Any] = {"title": entry.get("title"), "artist": entry.get("artist"),
                            "version_constraint": entry.get("version_constraint") or {},
                            "quality_constraint": entry.get("quality_constraint") or {}}  # fmt: skip
    track_id = _uuid_or_none(entry.get("track_id")) if backup_tracks else None
    if track_id is not None and db.scalar(select(Track.id).where(Track.id == track_id)) is not None:
        item["track_id"] = track_id
        return item
    if entry.get("musicbrainz_recording_id"):
        item["musicbrainz_recording_id"] = _uuid_or_none(entry["musicbrainz_recording_id"])
    if keys.norm_isrc(entry.get("isrc")):
        item["isrc"] = keys.norm_isrc(entry.get("isrc"))
    if item.get("musicbrainz_recording_id") or item.get("isrc"):
        return item
    external = _external_recording(db, entry)
    if external is None:
        return None
    item["external_recording_id"] = external
    return item


def _identity(item: dict[str, Any]) -> str:
    return keys.identity_key(musicbrainz_recording_id=item.get("musicbrainz_recording_id"), isrc=item.get("isrc"),
                             external_recording_id=item.get("external_recording_id"), track_id=item.get("track_id"))  # fmt: skip


def _add(db: Session, user: User, collection: Collection, entries: list[dict[str, Any]], *, source: str = "import",
         backup_tracks: bool = False) -> dict[str, Any]:  # fmt: skip
    """Add entries as requirements (and apply their exclusions). Returns counts for the review."""
    from sonara.services.collections import exclusions, requirements

    items: list[dict[str, Any]] = []
    states: dict[str, tuple[str, str | None]] = {}
    skipped = 0
    for entry in entries:
        item = _item(db, user, entry, backup_tracks=backup_tracks)
        if item is None:
            skipped += 1
            continue
        items.append(item)
        if entry.get("state") in ("excluded", "ignored"):
            states[_identity(item)] = (str(entry["state"]), entry.get("exclusion_reason"))
    counts: dict[str, Any] = {"in_file": len(entries), "added": 0, "skipped": skipped, "with_identifiers": sum(
        1 for i in items if i.get("musicbrainz_recording_id") or i.get("isrc") or i.get("track_id")),
        "exclusions_in_file": len(states), "exclusions_applied": 0, "pending": None}  # fmt: skip
    if not items:
        return counts
    try:
        added = requirements.add(db, user, collection, items, source=source)
    except NotSupported:
        counts["pending"] = "Adding requirements isn't available on this server yet."
        return counts
    counts["added"] = len(added)
    if states:
        rows = db.execute(select(CollectionRequirement.id, CollectionRequirement.identity_key).where(
            CollectionRequirement.collection_id == collection.id,
            CollectionRequirement.identity_key.in_(list(states)))).all()  # fmt: skip
        by_action: dict[tuple[str, str | None], list[uuid.UUID]] = {}
        for rid, identity in rows:
            state, reason = states[identity]
            by_action.setdefault(("exclude" if state == "excluded" else "ignore", reason), []).append(rid)
        for (action, reason), ids in by_action.items():
            try:
                exclusions.apply(db, user, collection, ids, action, reason=reason)
                counts["exclusions_applied"] += len(ids)
            except NotSupported:
                break
    return counts


def _profile(db: Session, user: User, ref: dict[str, Any] | None) -> tuple[uuid.UUID | None, str | None]:
    """An official profile named by the file (by its key), when this server has it; personal profiles never travel."""
    key = (ref or {}).get("official_key")
    if not key:
        return None, ((ref or {}).get("name") or None)
    found = db.scalar(select(CollectionProfile.id).where(CollectionProfile.official_key == str(key)))
    return found, None if found else (ref or {}).get("name")


def import_file(db: Session, user: User, content: Any, *, origin: str = "import",
                name: str | None = None) -> tuple[Collection, dict[str, Any]]:  # fmt: skip
    """``POST /collections/import`` and templates: a new paused collection with monitoring and acquisition off and
    ``needs_review``; returns it and the review."""
    from sonara.services.collections import service

    require_enabled(db)
    parsed = _parse(content)
    scope = "system" if parsed.scope == "system" and user.has_permission("collections.manage") else "personal"
    kind, definition, notes = _resolve(db, parsed)
    profile_id, profile_missing = _profile(db, user, parsed.profile)
    if profile_missing:
        notes.append(f"The profile “{profile_missing}” isn't on this server; choose one when you review it.")
    collection = service.create(db, user, kind=kind, name=(name or parsed.name).strip()[:200] or parsed.name,
                                description=parsed.description, scope=scope, definition=definition,
                                profile_id=profile_id, monitoring="disabled", acquisition_mode="disabled",
                                artwork_url=parsed.artwork_url, origin=origin, needs_review=True, state="paused")  # fmt: skip
    entries = [e.model_dump(mode="json") for e in parsed.requirements]
    if kind not in SET_KINDS:
        # requirements someone added by hand come along; catalog ones come back from the catalog scan
        hand = [e for e in entries if (e.get("source") or "user") in HAND_SOURCES]
        catalog_states = [
            e for e in entries if (e.get("source") or "user") not in HAND_SOURCES and e["state"] != "eligible"
        ]
    else:
        hand, catalog_states = entries, []
    backup_tracks = not parsed.public
    counts = _add_or_queue(db, user, collection, hand, backup_tracks=backup_tracks)
    review = {
        "format": FORMAT, "kind": kind, "kind_in_file": parsed.kind, "kind_changed": kind != parsed.kind,
        "scope": scope, "scope_changed": scope != ("system" if parsed.scope == "system" else "personal"),
        "state": "paused", "needs_review": True, "notes": notes,
        "automation": {"monitoring_in_file": parsed.monitoring, "acquisition_mode_in_file": parsed.acquisition_mode,
                       "monitoring": "disabled", "acquisition_mode": "disabled"},
        "requirements": counts,
        "catalog_exclusions": [{"title": e.get("title"), "artist": e.get("artist"), "state": e["state"],
                                "reason": e.get("exclusion_reason")} for e in catalog_states[:200]],
    }  # fmt: skip
    _imported(db, user, collection, origin, review)
    return collection, review


def _imported(db: Session, user: User, collection: Collection, origin: str, review: dict[str, Any]) -> None:
    history.record(db, collection, "imported", actor_id=user.id,
                   details={"origin": origin, "requirements": (review.get("requirements") or {}).get("in_file", 0)})  # fmt: skip
    events.emit(db, "collection.review_required", collection, {"count": 1, "kind": "import"})


def _add_or_queue(db: Session, user: User, collection: Collection, entries: list[dict[str, Any]], *,
                  backup_tracks: bool = False) -> dict[str, Any]:  # fmt: skip
    cfg = require_enabled(db)
    entries = entries[: cfg.max_requirements_per_collection]
    if len(entries) <= INLINE_ENTRIES:
        return _add(db, user, collection, entries, backup_tracks=backup_tracks)
    job, _ = jobs.create(db, "import", collection=collection, user=user,
                         params={"entries": entries, "backup_tracks": backup_tracks})  # fmt: skip
    return {"in_file": len(entries), "added": 0, "job_id": str(job.id),
            "pending": "The recordings are being added in the background."}  # fmt: skip


@jobs.handler("import")
def _run_import(db: Session, job: CollectionJob) -> dict[str, Any]:
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    user = db.get(User, job.created_by_id) if job.created_by_id else None
    if collection is None or user is None:
        from sonara.core.errors import NotFound

        raise NotFound("Collection not found.")
    entries = list((job.params or {}).get("entries") or [])
    backup = bool((job.params or {}).get("backup_tracks"))
    totals: dict[str, Any] = {"in_file": len(entries), "added": 0, "skipped": 0, "exclusions_applied": 0}
    for start in range(0, len(entries), 200):
        counts = _add(db, user, collection, entries[start : start + 200], backup_tracks=backup)
        for key in ("added", "skipped", "exclusions_applied"):
            totals[key] += int(counts.get(key) or 0)
        if counts.get("pending"):
            totals["pending"] = counts["pending"]
            break
        jobs.set_progress(db, job, (start + 200) / max(1, len(entries)), **totals)
        if not jobs.heartbeat(db, job):
            break
    return totals


# --- import: playlist files and links ----------------------------------------------------------------------------


def _entries_from_playlist(playlist: Any) -> list[dict[str, Any]]:
    out = []
    for e in playlist.entries:
        provider_ids = {"spotify": e.source_id} if e.source_id else {}
        out.append({"kind": "recording", "title": e.title, "artist": e.artists[0] if e.artists else None,
                    "artists": list(e.artists), "release": e.album, "length_ms": e.duration_ms, "isrc": e.isrc,
                    "provider_ids": provider_ids, "state": "eligible"})  # fmt: skip
    return out


def _own_csv(text: str) -> list[dict[str, Any]] | None:
    """Rows of a CSV this module exported (it has the ``musicbrainz_recording_id`` and ``state`` columns), or None."""
    reader = csv.DictReader(io.StringIO(text))
    headers = {h.strip().lower() for h in reader.fieldnames or [] if h}
    if not {"title", "musicbrainz_recording_id", "state"} <= headers:
        return None
    out = []
    for row in reader:
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        if not row.get("title"):
            continue
        providers = dict(p.split(":", 1) for p in row.get("provider_ids", "").split(";") if ":" in p)
        state = row.get("state") if row.get("state") in ("eligible", "excluded", "ignored") else "eligible"
        out.append({"kind": "recording", "title": row["title"][:500], "artist": row.get("artist") or None,
                    "release": row.get("album") or None,
                    "length_ms": int(row["duration_ms"]) if row.get("duration_ms", "").isdigit() else None,
                    "isrc": row.get("isrc") or None,
                    "musicbrainz_recording_id": row.get("musicbrainz_recording_id") if _UUID.match(row.get("musicbrainz_recording_id", "")) else None,
                    "provider_ids": providers, "state": state, "exclusion_reason": row.get("exclusion_reason") or None})  # fmt: skip
        if len(out) >= MAX_REQUIREMENTS:
            break
    return out


def import_source(db: Session, user: User, *, text: str | None = None, filename: str | None = None,
                  url: str | None = None, name: str | None = None) -> tuple[Collection, dict[str, Any]]:  # fmt: skip
    """``POST /collections/import`` with a playlist file's text (CSV, M3U, plain text, Spotify or Sonara playlist
    JSON, or a Sonara collection file) or a link to a service's playlist or album: a paused recording set for review."""
    from sonara.services import providers
    from sonara.services.collections import service
    from sonara.services.imports import parsers

    require_enabled(db)
    source: str
    title: str
    notes: list[str] = []
    if url:
        if not user.has_permission("imports.create"):
            raise Forbidden(
                "Importing from a link needs imports.create.", details={"missing": ["imports.create"]}
            )
        ref, found = providers._collection(db, user, url)
        title, source = (found.name or "Imported collection"), f"link:{ref.provider}"
        entries = [{"kind": "recording", "title": t.title or "Untitled", "artist": t.artists[0] if t.artists else None,
                    "artists": list(t.artists), "release": t.album, "length_ms": t.duration_ms, "isrc": t.isrc,
                    "provider_ids": {t.provider: t.id} if t.id else {}, "state": "eligible"} for t in found.tracks]  # fmt: skip
    else:
        body = (text or "").strip()
        if not body:
            raise ValidationFailed({"text": ["paste or choose a file"]})
        if body.startswith("{"):
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict) and data.get("format") == FORMAT:
                return import_file(db, user, data, origin="import", name=name)
        own = (
            _own_csv(body)
            if (filename or "").lower().endswith(".csv") or body.split("\n", 1)[0].count(",") >= 3
            else None
        )
        if own is not None:
            entries, title, source = own, (name or _stem(filename) or "Imported collection"), "csv"
        else:
            playlists = parsers.detect_and_parse(body.encode("utf-8"), filename or "import.txt", name=name)
            if not playlists:
                raise ValidationFailed({"text": ["no recordings found in this file"]})
            if len(playlists) > 1:
                notes.append(
                    f"The file holds {len(playlists)} playlists; the first, “{playlists[0].name}”, was imported."
                )
            title, source = playlists[0].name, playlists[0].source_type
            entries = _entries_from_playlist(playlists[0])
    if not entries:
        raise ValidationFailed({"text": ["no recordings found"]})
    collection = service.create(db, user, kind="recording_set", name=(name or title).strip()[:200] or "Imported collection",
                                description=None, origin="import", needs_review=True, state="paused")  # fmt: skip
    counts = _add_or_queue(db, user, collection, entries)
    review = {"format": source, "kind": "recording_set", "kind_in_file": None, "kind_changed": False, "scope": "personal",
              "scope_changed": False, "state": "paused", "needs_review": True, "notes": notes,
              "automation": {"monitoring_in_file": None, "acquisition_mode_in_file": None, "monitoring": "disabled",
                             "acquisition_mode": "disabled"},
              "requirements": counts, "catalog_exclusions": []}  # fmt: skip
    _imported(db, user, collection, "import", review)
    return collection, review


def _stem(filename: str | None) -> str | None:
    if not filename:
        return None
    return re.sub(r"\.[a-z0-9]+$", "", filename.rsplit("/", 1)[-1], flags=re.IGNORECASE)[:200] or None


def export_filename(collection: Collection, fmt: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]+", "", collection.name).strip()[:80] or "collection"
    stamp = date.today().isoformat()
    return f"{base} {stamp}.sonara-collection.json" if fmt == "json" else f"{base} {stamp}.csv"
