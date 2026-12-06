"""Sonara migration bundles (builder MP; decisions §14, spec §54.44): ``*.sonara-migration.zip`` exports (an async
``export_bundle`` job, streamed, JSONL members, ``manifest.json`` with sha256 per member) and their import through the
``sonara_bundle`` adapter (validated with the archive caps, checksums verified, records handed to the category
handlers, Flow workflows imported turned off).

**Format version 1.** A ZIP archive with:

- ``manifest.json``: ``format`` (``sonara-migration-bundle``), ``format_version``, ``sonara_version``,
  ``instance_id`` (the origin installation, ``instance.instance_id``), ``exported_at``, ``scope`` (``personal`` or
  ``server``), ``categories``, ``counts`` (records per category), ``members`` (every other file and its sha256),
  ``member_info`` (each member's category, source account, record count and the installations its records
  started on), ``media`` (audio files with checksums)
  and, for personal bundles, ``exported_by`` (the origin account's id, for echo checks).
- ``data/<category>.jsonl``: one normalized record per line (``services/migrate/records.py``, or the bundle-only
  records of ``sonara_data``), source ids origin-qualified (``<instance>:<id>``). In server bundles personal
  categories are per account: ``data/<category>/<account id>.jsonl``, with the accounts in ``users.jsonl`` (names
  and email, never passwords).
- ``data/relationships.jsonl`` (server bundles with the catalog): confirmed recording relationships (§48), a
  ``recording_of`` link with its composition's title, original artist, MusicBrainz work id and ISWC. The library
  step imports them last (:func:`import_relationships`).
- ``media/<file id>.<ext>`` (server bundles, ``migration.manage``): audio files streamed from Sonara Storage with
  their sha256. Importing them isn't built: copy the folder into a library folder and scan it; recordings then
  match by checksum, MusicBrainz id or ISRC.

**Import.** :func:`read_manifest` validates everything before a single record is read: the archive caps
(``archives.open_archive``: traversal, links, member count, member size, total size, compression ratio), the
format and version (newer format versions are refused, not guessed), that every file is listed in the manifest and
named as the format says, and every member's sha256. Records are read member by member, a line at a time (lines
over :data:`LINE_MAX` are refused); destination ids are never copied: each record's source id becomes a mapping.
Bundles aren't encrypted (protect the file; encryption isn't built).

This module also registers the categories MP owns: ``lyrics``, ``music_videos``, ``preferences`` and ``settings``.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    MigrationExport,
    MigrationJob,
    MusicVideo,
    SystemSetting,
    Track,
    TrackLyrics,
    TrackVideoLink,
    User,
    UserPreferences,
)
from sonara.services.migrate import archives, engine, exports, instance
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.adapters.module import InvalidRecord, from_json
from sonara.services.migrate.base import NotSupported, UnreadableFile, safe_message
from sonara.services.migrate.sonara_data import (
    LYRICS_SOURCES,
    PORTABLE_SETTINGS,
    PREFERENCE_COLUMNS,
    VIDEO_SERVICES,
    LyricsRecord,
    MusicVideoRecord,
    PreferencesRecord,
    Reader,
    RelationshipRecord,
    SettingsRecord,
    VideoLinkRecord,
    WorkflowRecord,
    origin_of,
    qualify,
    scrub,
)

BUNDLE_FORMAT = "sonara-migration-bundle"
FORMAT_VERSION = 1
SUFFIX = ".sonara-migration.zip"
MANIFEST = "manifest.json"
USERS = "users.jsonl"
RELATIONSHIPS = "data/relationships.jsonl"
MANIFEST_MAX = 16 * 1024 * 1024
LINE_MAX = 8 * 1024 * 1024
LYRICS_MAX = 200_000
WORKFLOW_MAX = 1024 * 1024
USERS_MAX = 1000
ORIGINS_MAX = 50  # installations named per member (echo checks scan a member only when this server is one)
LIMITS = archives.DEFAULT_LIMITS  # the foundation's caps (tests narrow them)
# personal categories (one member per account in server bundles)
PERSONAL_DATA = ("playlists", "smart_playlists", "favorites", "ratings", "follows", "history", "play_counts",
                 "collections", "monitoring", "preferences")  # fmt: skip
OWNED = (
    "quality_profiles",
    "automation",
)  # a person's own (personal bundles) or the system's (server bundles)
LIBRARY = ("library", "tags", "lyrics", "music_videos", "settings")
SCOPE_CATEGORIES: dict[str, tuple[str, ...]] = {
    "personal": PERSONAL_DATA + OWNED,
    "server": PERSONAL_DATA + OWNED + LIBRARY + ("media",),
}
# the record type each member category holds
RECORD_TYPES: dict[str, type[Any]] = {
    "library": rec.TrackRecord, "playlists": rec.PlaylistRecord, "smart_playlists": rec.SmartPlaylistRecord,
    "favorites": rec.FavoriteRecord, "ratings": rec.RatingRecord, "follows": rec.FollowRecord,
    "history": rec.ListenRecord, "play_counts": rec.AggregateRecord, "collections": rec.MonitorRecord,
    "monitoring": rec.MonitorRecord, "quality_profiles": rec.QualityProfileRecord, "tags": rec.TagRecord,
    "users": rec.UserRecord, "music_videos": MusicVideoRecord, "relationships": RelationshipRecord,
}  # fmt: skip
_MEMBER = re.compile(r"^(?:users\.jsonl|data/[a-z_]{1,32}\.jsonl|data/[a-z_]{1,32}/[0-9a-f-]{1,64}\.jsonl|"
                     r"media/[0-9a-f-]{1,64}(?:\.[a-z0-9]{1,8})?)$")  # fmt: skip
_VIDEO_REF = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(slots=True)
class BundleManifest:
    format: str
    format_version: int
    sonara_version: str
    instance_id: str
    exported_at: str
    scope: str
    categories: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    members: dict[str, str] = field(default_factory=dict)  # name -> sha256
    media: list[dict[str, Any]] = field(default_factory=list)
    member_info: dict[str, dict[str, Any]] = field(default_factory=dict)  # name -> {category, user, records}
    exported_by: str | None = None  # personal bundles: the origin account

    def to_json(self) -> dict[str, Any]:
        return {"format": self.format, "format_version": self.format_version, "sonara_version": self.sonara_version,
                "instance_id": self.instance_id, "exported_at": self.exported_at, "scope": self.scope,
                "categories": self.categories, "counts": self.counts, "members": self.members, "media": self.media,
                "member_info": self.member_info, "exported_by": self.exported_by}  # fmt: skip

    def users(self) -> list[str]:
        """Source accounts with data in the bundle (server bundles)."""
        return sorted({str(i.get("user")) for i in self.member_info.values() if i.get("user")})

    def member_for(self, category: str, source_user_id: str) -> str | None:
        """The member holding ``category`` for a source account ('' for personal bundles and library data)."""
        for name, info in self.member_info.items():
            if info.get("category") == category and str(info.get("user") or "") == source_user_id:
                return name
        return None

    def origin_user(self, source_user_id: str) -> str | None:
        return self.exported_by if self.scope == "personal" else (source_user_id or None)


def _refuse(reason: str, message: str, member: str | None = None) -> UnreadableFile:
    details: dict[str, Any] = {"reason": reason}
    if member is not None:
        details["member"] = member[:200]
    return UnreadableFile(message, details=details)


def _manifest_from(raw: Any) -> BundleManifest:
    if not isinstance(raw, dict):
        raise _refuse("malformed", "The bundle's manifest isn't readable.")
    if raw.get("format") != BUNDLE_FORMAT:
        raise _refuse("malformed", "This isn't a Sonara migration bundle.")
    version = raw.get("format_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise _refuse("malformed", "The bundle's format version is missing.")
    if version > FORMAT_VERSION:
        raise _refuse("unknown_version", f"This bundle uses format version {version}, newer than this server reads "
                                         f"({FORMAT_VERSION}). Update Sonara to import it.")  # fmt: skip
    scope = raw.get("scope")
    if scope not in SCOPE_CATEGORIES:
        raise _refuse("malformed", "The bundle's scope is unknown.")

    def _text(name: str, limit: int = 64) -> str:
        value = raw.get(name)
        if not isinstance(value, str) or not value or len(value) > limit:
            raise _refuse("malformed", f"The bundle's manifest has no valid {name}.")
        return value

    members = raw.get("members")
    if not isinstance(members, dict) or not all(isinstance(k, str) and isinstance(v, str) and re.fullmatch(
            r"[0-9a-f]{64}", v) for k, v in members.items()):  # fmt: skip
        raise _refuse("malformed", "The bundle's manifest doesn't list its files with checksums.")
    info = raw.get("member_info") or {}
    if not isinstance(info, dict):
        raise _refuse("malformed", "The bundle's manifest is malformed.")
    categories = [c for c in raw.get("categories") or [] if isinstance(c, str)][:40]
    counts = {str(k): int(v) for k, v in (raw.get("counts") or {}).items()
              if isinstance(v, int) and not isinstance(v, bool)}  # fmt: skip
    media = [m for m in raw.get("media") or [] if isinstance(m, dict)]
    exported_by = raw.get("exported_by")
    return BundleManifest(format=BUNDLE_FORMAT, format_version=version, sonara_version=_text("sonara_version"),
                          instance_id=_text("instance_id", 128), exported_at=_text("exported_at"), scope=scope,
                          categories=categories, counts=counts, members=dict(members), media=media,
                          member_info={str(k): dict(v) for k, v in info.items() if isinstance(v, dict)},
                          exported_by=str(exported_by)[:64] if isinstance(exported_by, str) else None)  # fmt: skip


def _digest(archive: archives.Archive, name: str) -> str:
    digest = hashlib.sha256()
    with archive.open(name) as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_manifest(path: Path, *, verify: bool = True) -> BundleManifest:
    """Validate a bundle (format, version, caps, checksums) and return its manifest. Raises ``UnreadableFile`` (422,
    ``details.reason``: the archive's reasons, ``malformed``, ``unknown_version``, ``unexpected_member``,
    ``missing``, ``checksum``)."""
    with archives.open_archive(path, "zip", limits=LIMITS) as archive:
        member = archive.get(MANIFEST)
        if member is None:
            raise _refuse("malformed", "This isn't a Sonara migration bundle (it has no manifest.json).")
        if member.size > MANIFEST_MAX:
            raise _refuse("too_big_to_load", "The bundle's manifest is too large.", MANIFEST)
        with archive.open(member) as stream:
            data = stream.read(MANIFEST_MAX + 1)
        try:
            raw = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise _refuse("malformed", "The bundle's manifest isn't readable.") from None
        manifest = _manifest_from(raw)
        present = {m.name for m in archive.members()}
        for name in sorted(present - {MANIFEST}):
            if name not in manifest.members or not _MEMBER.fullmatch(name):
                raise _refuse(
                    "unexpected_member", "The bundle contains a file its manifest doesn't list.", name
                )
        for name in manifest.members:
            if name not in present:
                raise _refuse("missing", "A file the bundle's manifest lists is missing.", name)
        if verify:
            for name, expected in manifest.members.items():
                if _digest(archive, name) != expected:
                    raise _refuse("checksum", "A file in the bundle doesn't match its checksum: the bundle is "
                                              "damaged or was changed.", name)  # fmt: skip
    return manifest


def member_lines(path: Path, name: str, expected: str, *, start: int = 0) -> Iterator[tuple[int, Any]]:
    """The JSON lines of one member from line ``start`` (its checksum verified first), as ``(line number, value)``.
    A line that isn't JSON is yielded as an :class:`InvalidRecord` (an item failure, not the end of the import)."""
    with archives.open_archive(path, "zip", limits=LIMITS) as archive:
        if _digest(archive, name) != expected:
            raise _refuse("checksum", "A file in the bundle doesn't match its checksum.", name)
        with archive.open(name) as stream:
            number = 0
            while True:
                line = stream.readline(LINE_MAX + 1)
                if not line:
                    return
                if len(line) > LINE_MAX and not line.endswith(b"\n"):
                    raise _refuse("too_big_to_load", "A record in the bundle is too large.", name)
                current, number = number, number + 1
                if current < start or not line.strip():
                    continue
                try:
                    yield current, json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    yield current, InvalidRecord(f"line {current + 1} of {name} isn't valid JSON")


# --- records ----------------------------------------------------------------------------------------------------


def _long_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\x00", "")[:limit]
    return text or None


def parse(category: str, raw: Any) -> Any:
    """A bundle line as the record its category holds (an ``InvalidRecord`` when it isn't one)."""
    if isinstance(raw, InvalidRecord):
        return raw
    if not isinstance(raw, dict):
        return InvalidRecord("a record is a JSON object")
    try:
        if category == "lyrics":
            track = from_json(rec.TrackRecord, raw.get("track") or {})
            return LyricsRecord(source_id=rec.source_key(raw.get("source_id")), track=track,
                                source=str(raw.get("source") or "user")[:16],
                                synced_lrc=_long_text(raw.get("synced_lrc"), LYRICS_MAX),
                                plain_text=_long_text(raw.get("plain_text"), LYRICS_MAX),
                                language=rec.text(raw.get("language"), 16),
                                offset_ms=max(-600_000, min(600_000, int(raw.get("offset_ms") or 0))))  # fmt: skip
        if category == "preferences":
            values = raw.get("values")
            if not isinstance(values, dict) or len(json.dumps(values, default=str)) > 32_768:
                return InvalidRecord("preferences are an object of at most 32 KB")
            return PreferencesRecord(source_id=rec.source_key(raw.get("source_id")), values=values)
        if category == "settings":
            value = raw.get("value")
            if not isinstance(value, dict) or len(json.dumps(value, default=str)) > 65_536:
                return InvalidRecord("settings are an object of at most 64 KB")
            return SettingsRecord(source_id=rec.source_key(raw.get("source_id")),
                                  group=str(raw.get("group") or "")[:32], value=value)  # fmt: skip
        if category == "automation":
            portable = raw.get("portable")
            if not isinstance(portable, dict) or len(json.dumps(portable, default=str)) > WORKFLOW_MAX:
                return InvalidRecord("a workflow is its portable file (at most 1 MB)")
            return WorkflowRecord(source_id=rec.source_key(raw.get("source_id")),
                                  name=rec.text(raw.get("name"), 200) or "Workflow",
                                  scope="system" if raw.get("scope") == "system" else "personal", portable=portable)  # fmt: skip
        record_type = RECORD_TYPES.get(category)
        if record_type is None:
            return InvalidRecord(f"bundles don't carry {category}")
        return from_json(record_type, raw)
    except (TypeError, ValueError, KeyError) as exc:
        return InvalidRecord(safe_message(f"{type(exc).__name__}: {exc}", 200))


# --- writing ----------------------------------------------------------------------------------------------------


def clean_options(db: Session, user: User, scope: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Bundle options: ``users`` (server bundles: the accounts whose personal data goes in; default every active
    person) and ``media`` (server bundles: ``false`` leaves the audio files out even with the ``media`` category)."""
    out: dict[str, Any] = {}
    if scope != "server":
        if raw.get("users") or raw.get("media"):
            raise ValidationFailed({"options": ["personal bundles hold your own data only"]})
        return out
    wanted = raw.get("users")
    if wanted is not None:
        if not isinstance(wanted, list) or len(wanted) > USERS_MAX:
            raise ValidationFailed({"options.users": [f"a list of at most {USERS_MAX} accounts"]})
        try:
            ids = list(dict.fromkeys(uuid.UUID(str(u)) for u in wanted))
        except ValueError:
            raise ValidationFailed({"options.users": ["account ids"]}) from None
        found = set(db.scalars(select(User.id).where(User.id.in_(ids)))) if ids else set()
        if len(found) != len(ids):
            raise ValidationFailed({"options.users": ["every account must exist"]})
        out["users"] = [str(i) for i in ids]
    if "media" in raw:
        out["media"] = bool(raw["media"])
    return out


def request_export(db: Session, user: User, *, categories: list[str], scope: str = "personal",
                   options: dict[str, Any] | None = None) -> MigrationJob:  # fmt: skip
    """Queue an ``export_bundle`` job (``engine.create_kind_job``) of the person's own data (``personal``) or, with
    ``migration.manage``, server data; its ``migration_exports`` row (format ``bundle``) holds the download."""
    export = exports.create_export(
        db, user, scope=scope, format="bundle", categories=categories, options=options
    )
    job = db.get(MigrationJob, export.job_id)
    assert job is not None
    return job


class _Members:
    """Writes JSONL members into the bundle, hashing as it goes, and fills the manifest."""

    def __init__(self, archive: zipfile.ZipFile, manifest: BundleManifest, checker: exports.Checker) -> None:
        self.archive, self.manifest, self.checker = archive, manifest, checker

    def write(self, name: str, category: str, user: str, records: Iterable[Any]) -> int:
        digest = hashlib.sha256()
        count = 0
        origins: set[str] = set()
        with self.archive.open(name, "w", force_zip64=True) as raw:
            for record in records:
                data = (exports.line(record) + "\n").encode("utf-8")
                raw.write(data)
                digest.update(data)
                count += 1
                if category != "users" and len(origins) < ORIGINS_MAX:
                    origin = origin_of(rec.record_key(record))
                    if origin is not None:
                        origins.add(origin[0])
                self.checker.tick()
        self.manifest.members[name] = digest.hexdigest()
        self.manifest.member_info[name] = {"category": category, "user": user, "records": count,
                                           "origins": sorted(origins)}  # fmt: skip
        if category != "users":
            self.manifest.counts[category] = self.manifest.counts.get(category, 0) + count
        return count


def _people(db: Session, options: dict[str, Any]) -> list[User]:
    wanted = options.get("users")
    query = select(User).order_by(User.username)
    if wanted:
        query = query.where(User.id.in_([uuid.UUID(u) for u in wanted]))
    else:
        query = query.where(User.is_active.is_(True), User.kind == "person")
    return list(db.scalars(query))


def _personal_records(reader: Reader, category: str, person: User) -> Iterator[Any]:
    if category == "playlists":
        yield from reader.playlists(person.id)
    elif category == "smart_playlists":
        yield from reader.smart_playlists(person.id)
    elif category == "favorites":
        yield from reader.favorites(person.id)
    elif category == "ratings":
        yield from reader.ratings(person.id)
    elif category == "follows":
        yield from reader.follows(person.id)
    elif category == "history":
        yield from reader.listens(person.id)
    elif category == "play_counts":
        yield from reader.aggregates(person.id)
    elif category == "collections":
        yield from reader.collections(person)
    elif category == "monitoring":
        yield from reader.monitoring(person.id)
    elif category == "preferences":
        yield from reader.preferences(person.id)


def _write_media(
    db: Session, archive: zipfile.ZipFile, manifest: BundleManifest, checker: exports.Checker
) -> None:
    """Audio files of the library, streamed from wherever Sonara keeps them (local folders or Storage), each with
    its sha256 (computed while copying)."""
    from sonara.models import AudioFile
    from sonara.services.storage import media as storage_media

    missing = 0
    after: uuid.UUID | None = None
    while True:
        query = select(Track.id, Track.primary_audio_file_id).where(Track.primary_audio_file_id.isnot(None))
        if after is not None:
            query = query.where(Track.id > after)
        rows = db.execute(query.order_by(Track.id).limit(500)).all()
        if not rows:
            break
        for track_id, audio_id in rows:
            audio = db.get(AudioFile, audio_id)
            if audio is None or audio.status != "present":
                missing += 1
                continue
            ext = PurePosixPath(audio.relative_path).suffix.lower().lstrip(".")
            name = f"media/{audio.id}" + (f".{ext}" if re.fullmatch(r"[a-z0-9]{1,8}", ext) else "")
            digest = hashlib.sha256()
            size = 0
            try:
                reader = storage_media.open_reader(db, audio)
            except Exception:  # unavailable copy: listed as missing, the bundle goes on
                missing += 1
                continue
            with reader as stream, archive.open(name, "w", force_zip64=True) as out:
                while block := stream.read(1 << 20):
                    out.write(block)
                    digest.update(block)
                    size += len(block)
            manifest.members[name] = digest.hexdigest()
            manifest.media.append({"name": name, "sha256": digest.hexdigest(), "size": size,
                                   "track": qualify(manifest.instance_id, track_id),
                                   "relative_path": audio.relative_path})  # fmt: skip
            checker.tick(100)
        after = rows[-1][0]
    manifest.counts["media"] = len(manifest.media)
    if missing:
        manifest.counts["media_missing"] = missing


def write_bundle(
    db: Session, job: MigrationJob, export: MigrationExport, check: Callable[[], bool]
) -> dict[str, int]:
    """Write a bundle (see the module docstring), streaming: member by member, record by record."""
    from sonara import __version__

    owner = db.get(User, export.owner_id)
    if owner is None:
        raise Conflict("The person who asked for this bundle is gone.")
    scope = export.scope
    categories = list(export.categories or [])
    options = dict(export.options or {})
    origin = instance.instance_id(db)
    reader = Reader(db, instance=origin, with_paths=scope == "server")
    checker = exports.Checker(check)
    people = [owner] if scope == "personal" else _people(db, options)
    manifest = BundleManifest(format=BUNDLE_FORMAT, format_version=FORMAT_VERSION, sonara_version=__version__,
                              instance_id=origin, exported_at=utcnow().isoformat(), scope=scope,
                              categories=[c for c in categories if c != "media"],
                              exported_by=str(owner.id) if scope == "personal" else None)  # fmt: skip
    writing = exports.Writing(export, f"sonara-{utcnow().strftime('%Y-%m-%d')}{SUFFIX}")
    try:
        with zipfile.ZipFile(writing.part, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            members = _Members(archive, manifest, checker)
            if scope == "server":
                members.write(USERS, "users", "", reader.users([p.id for p in people], emails=True))
            for category in categories:
                if category in PERSONAL_DATA:
                    for person in people:
                        name = (
                            f"data/{category}.jsonl"
                            if scope == "personal"
                            else f"data/{category}/{person.id}.jsonl"
                        )
                        user = "" if scope == "personal" else str(person.id)
                        members.write(name, category, user, _personal_records(reader, category, person))
                elif category == "quality_profiles":
                    owner_id = owner.id if scope == "personal" else None
                    members.write(
                        "data/quality_profiles.jsonl", category, "", reader.quality_profiles(owner_id)
                    )
                elif category == "automation":
                    owner_id = owner.id if scope == "personal" else None
                    members.write("data/automation.jsonl", category, "", reader.workflows(owner_id))
                elif category == "library":
                    members.write("data/library.jsonl", category, "", reader.catalog())
                    members.write(RELATIONSHIPS, "relationships", "", reader.relationships())
                elif category == "tags":
                    members.write("data/tags.jsonl", category, "", reader.tags())
                elif category == "lyrics":
                    members.write("data/lyrics.jsonl", category, "", reader.lyrics())
                elif category == "music_videos":
                    members.write("data/music_videos.jsonl", category, "", reader.music_videos())
                elif category == "settings":
                    members.write("data/settings.jsonl", category, "", reader.settings())
            if "media" in categories and scope == "server" and options.get("media", True):
                _write_media(db, archive, manifest, checker)
            archive.writestr(
                MANIFEST, json.dumps(manifest.to_json(), ensure_ascii=False, indent=1, default=str)
            )
        writing.finish(db, dict(manifest.counts))
    except BaseException:
        writing.abandon()
        raise
    return dict(manifest.counts)


def _still_running(db: Session, job: MigrationJob) -> bool:
    """Heartbeat and "should the export go on?" (False when paused or cancelled; never hands off mid-file)."""
    db.execute(update(MigrationJob).where(MigrationJob.id == job.id,
                                          MigrationJob.state.in_(("running", "pausing", "cancelling")))
               .values(heartbeat_at=utcnow()))  # fmt: skip
    db.commit()
    db.refresh(job, ["state"])
    if job.state == "running":
        return True
    return engine.keep_going(db, job)  # records why it stops (paused, cancelled) for the engine


def run_export_job(db: Session, job: MigrationJob) -> str:
    """The ``export_bundle`` job runner (``engine.KIND_RUNNERS``): "done" or "stopped" (paused or cancelled; a
    resumed export starts its file over). Writes every export format; bundles here, the rest in ``exports``."""
    raw_id = (job.params or {}).get("export_id")
    try:
        export = db.get(MigrationExport, uuid.UUID(str(raw_id))) if raw_id else None
    except ValueError:
        export = None
    if export is None:
        raise Conflict("This export was removed.", details={"reason": "no_export"})
    if export.state == "deleted":
        return "done"
    export.state, export.error = "running", None
    db.commit()
    export_id = export.id
    try:
        if export.format == "bundle":
            counts = write_bundle(db, job, export, lambda: _still_running(db, job))
        else:
            counts = exports.write_export(db, job, export, lambda: _still_running(db, job))
    except exports.Stopped:
        db.rollback()
        export = db.get(MigrationExport, export_id)
        db.refresh(job, ["state"])
        if export is not None:
            if job.state in ("cancelling", "cancelled"):
                exports.fail(db, export, "The export was cancelled.")
            else:
                export.state = "queued"
        db.commit()
        return "stopped"
    except Exception as exc:
        db.rollback()
        export = db.get(MigrationExport, export_id)
        if export is not None:
            exports.fail(db, export, exc.message if isinstance(exc, UnreadableFile | Conflict) else
                         "The export couldn't be written.")  # fmt: skip
            db.commit()
        raise
    job.counters = {
        **dict(job.counters or {}),
        "exported": sum(v for k, v in counts.items() if k != "media_missing"),
    }
    db.flush()
    return "done"


# --- MP's categories --------------------------------------------------------------------------------------------


def _estimate_from_adapter(pctx: engine.PreviewContext) -> CategoryEstimate:
    """Counts from the adapter (a bundle's manifest; other adapters' own estimates)."""
    try:
        return pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)
    except NotSupported as exc:
        return CategoryEstimate(category=pctx.category, unavailable=exc.message)


def _resolve(sctx: engine.StageContext, tracks: list[rec.TrackRecord]) -> list[Any]:
    """Recordings through the identity service (MI); ``None`` each while it isn't built (never a guessed match)."""
    if not tracks:
        return []
    from sonara.services.migrate import identity

    try:
        return list(identity.resolve(sctx.db, sctx.source, tracks, source_user_id=sctx.scope.source_user_id,
                                     job=sctx.job))  # fmt: skip
    except NotSupported:
        return [None] * len(tracks)


def _usable(resolution: Any) -> uuid.UUID | None:
    if resolution is None or not resolution.usable():
        return None
    track_id: uuid.UUID | None = resolution.track_id
    return track_id


def _apply_lyrics(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
    """Lyrics people entered or shared through LRCLIB, for recordings Sonara has; never over lyrics a recording
    already has or that someone locked."""
    db = sctx.db
    result = engine.BatchResult()
    good = [r for r in records if isinstance(r, LyricsRecord)]
    for record in records:
        if not isinstance(record, LyricsRecord):
            result.fail(rec.record_key(record), "not lyrics")
    resolutions = _resolve(sctx, [r.track for r in good])
    now = utcnow()
    for record, resolution in zip(good, resolutions, strict=True):
        track_id = _usable(resolution)
        if record.source not in LYRICS_SOURCES or not (record.synced_lrc or record.plain_text):
            result.rejected += 1
            continue
        if track_id is None:
            result.skipped += 1
            continue
        result.matched += 1
        row = db.get(TrackLyrics, track_id)
        if row is not None and (row.locked or row.status == "found"):
            result.skipped += 1
            continue
        values = {"status": "found", "source": record.source, "synced_lrc": record.synced_lrc,
                  "plain_text": record.plain_text, "language": record.language, "offset_ms": record.offset_ms,
                  "error": None, "fetched_at": now, "next_retry_at": None}  # fmt: skip
        if row is None:
            db.add(TrackLyrics(track_id=track_id, **values))
            db.flush()
            sctx.journal("created", "track_lyrics", track_id)
        else:
            before = {k: getattr(row, k) for k in values}
            for key, value in values.items():
                setattr(row, key, value)
            db.flush()
            sctx.journal("updated", "track_lyrics", track_id, before={"columns": before})
        track = db.get(Track, track_id)
        status = "synced" if record.synced_lrc else "available"
        if track is not None and track.lyrics_status != status:
            sctx.journal(
                "updated", "tracks", track_id, before={"columns": {"lyrics_status": track.lyrics_status}}
            )
            track.lyrics_status = status
            db.flush()
        result.imported += 1
    return result


def _valid_video(record: Any) -> MusicVideoRecord | None:
    if isinstance(record, MusicVideoRecord):
        return record
    if isinstance(record, rec.TrackRecord):  # a module adapter's music video: a recording with extra["video"]
        video = record.extra.get("video") if isinstance(record.extra, dict) else None
        if isinstance(video, dict) and video.get("source_kind") and video.get("source_ref"):
            return MusicVideoRecord(source_id=record.source_id, title=str(video.get("title") or record.title or ""),
                                    source_kind=str(video["source_kind"]), source_ref=str(video["source_ref"]),
                                    artist=", ".join(record.artists) or None, links=[VideoLinkRecord(track=record)])  # fmt: skip
    return None


def _apply_videos(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
    """Music videos on embedded services (found again by service and video id, never duplicated) and their links to
    recordings Sonara has; local and uploaded video files don't travel."""
    db = sctx.db
    result = engine.BatchResult()
    videos: list[MusicVideoRecord] = []
    for record in records:
        video = _valid_video(record)
        if (
            video is None
            or video.source_kind not in VIDEO_SERVICES
            or not _VIDEO_REF.fullmatch(video.source_ref)
        ):
            result.rejected += 1
            continue
        videos.append(video)
    links = [(video, link) for video in videos for link in video.links]
    resolutions = _resolve(sctx, [link.track for _, link in links])
    resolved = {id(link): _usable(r) for (_, link), r in zip(links, resolutions, strict=True)}
    for video in videos:
        row = db.scalar(select(MusicVideo).where(MusicVideo.source_kind == video.source_kind,
                                                 MusicVideo.source_ref == video.source_ref))  # fmt: skip
        if row is None:
            row = MusicVideo(title=(video.title or "Music video")[:500], artist=video.artist, kind=video.kind[:16],
                             source_kind=video.source_kind, source_ref=video.source_ref, channel=video.channel,
                             channel_id=video.channel_id, official=video.official, duration_ms=video.duration_ms,
                             created_by_id=sctx.job.owner_id)  # fmt: skip
            db.add(row)
            db.flush()
            sctx.journal("created", "music_videos", row.id)
            result.imported += 1
        else:
            sctx.journal("linked", "music_videos", row.id)
            result.merged += 1
            result.duplicates_prevented += 1
        for link in video.links:
            track_id = resolved.get(id(link))
            if track_id is None:
                result.skipped += 1
                continue
            if db.get(TrackVideoLink, (track_id, row.id)) is not None:
                continue
            has_default = db.scalar(select(TrackVideoLink.video_id).where(TrackVideoLink.track_id == track_id,
                                                                          TrackVideoLink.is_default.is_(True)))  # fmt: skip
            db.add(TrackVideoLink(track_id=track_id, video_id=row.id, status="confirmed",
                                  same_recording=link.same_recording, sync_offset_ms=link.sync_offset_ms,
                                  is_default=bool(link.is_default and has_default is None)))  # fmt: skip
            db.flush()
            sctx.journal("created", "track_video_links", (track_id, row.id))
            result.matched += 1
    return result


def _preferences_values(db: Session, values: dict[str, Any]) -> dict[str, Any]:
    from pydantic import ValidationError

    from sonara.schemas.accounts import PreferencesIn

    known = {k: v for k, v in values.items() if k in PREFERENCE_COLUMNS or k in ("preferences", "theme_id")}
    muted = known.pop("muted_notifications", None)
    theme_id = known.pop("theme_id", None)
    try:
        checked = PreferencesIn.model_validate(known)
    except ValidationError:
        raise ValueError("these preferences aren't valid on this server") from None
    out = {k: getattr(checked, k) for k in known if k != "preferences"}
    if "preferences" in known:
        out["preferences"] = scrub(dict(checked.preferences))
    if isinstance(muted, list):
        out["muted_notifications"] = [str(m)[:64] for m in muted if isinstance(m, str)][:100]
    if isinstance(theme_id, str) and theme_id:
        from sonara.models import Theme

        if db.get(Theme, theme_id) is not None:
            out["theme_id"] = theme_id
    return out


def _apply_preferences(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
    """A person's supported preferences (theme, colors, streaming quality, time zone, the preference map merged
    key by key)."""
    db = sctx.db
    result = engine.BatchResult()
    user_id = sctx.user_id
    for record in records:
        if not isinstance(record, PreferencesRecord):
            result.fail(rec.record_key(record), "not preferences")
            continue
        if user_id is None:
            result.skipped += 1
            continue
        try:
            values = _preferences_values(db, record.values)
        except ValueError as exc:
            result.fail(record.source_id, str(exc))
            continue
        row = db.get(UserPreferences, user_id)
        if row is None:
            db.add(UserPreferences(user_id=user_id, **values))
            db.flush()
            sctx.journal("created", "user_preferences", user_id)
            result.imported += 1
            continue
        if "preferences" in values:
            values["preferences"] = {**dict(row.preferences or {}), **values["preferences"]}
        changed = {k: v for k, v in values.items() if getattr(row, k) != v}
        if not changed:
            result.skipped += 1
            continue
        before = {k: getattr(row, k) for k in changed}
        for key, value in changed.items():
            setattr(row, key, value)
        row.updated_at = utcnow()
        db.flush()
        sctx.journal("updated", "user_preferences", user_id, before={"columns": before})
        result.imported += 1
    return result


def _estimate_settings(pctx: engine.PreviewContext) -> CategoryEstimate:
    estimate = _estimate_from_adapter(pctx)
    if estimate.unavailable is None and estimate.records:
        estimate.destructive.append({"kind": "replace_settings", "count": estimate.records,
                                     "label": "Server settings are replaced by the bundle's values (a rollback "
                                              "restores them)."})  # fmt: skip
    return estimate


def _apply_settings(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
    """Portable server settings groups (administrators only; validated by this server's own rules; secret-looking
    fields and paths never apply)."""
    from pydantic import ValidationError

    from sonara.services import settings as settings_service

    db = sctx.db
    result = engine.BatchResult()
    owner = db.get(User, sctx.job.owner_id) if sctx.job.owner_id else None
    if owner is None or not owner.has_permission("migration.manage"):
        for record in records:
            result.fail(rec.record_key(record), "only an administrator can import server settings")
        return result
    for record in records:
        if not isinstance(record, SettingsRecord) or record.group not in PORTABLE_SETTINGS:
            result.rejected += 1
            continue
        model = settings_service.GROUPS[record.group]
        current = settings_service.get_group(db, record.group, model).model_dump(mode="json")
        incoming = {k: v for k, v in scrub(record.value).items() if k in model.model_fields}
        try:
            validated = model.model_validate({**current, **incoming})
        except ValidationError:
            result.fail(record.source_id, f"the {record.group} settings aren't valid on this server")
            continue
        if validated.model_dump(mode="json") == current:
            result.skipped += 1
            continue
        row = db.get(SystemSetting, record.group)
        before = {"columns": {"value": dict(row.value)}} if row is not None else None
        settings_service.put_group(db, record.group, validated, actor=owner)
        db.flush()
        if before is not None:
            sctx.journal("updated", "system_settings", record.group, before=before)
        else:
            sctx.journal("created", "system_settings", record.group)
        result.imported += 1
    return result


RELATIONSHIP_PAGE = 500


def import_relationships(sctx: engine.StageContext) -> None:
    """The library step's last part for a Sonara bundle: its confirmed recording relationships (§48) between
    recordings this server has, written through the versions service (``add_relationship``: confirmed, announced,
    audited) and journaled, so a rollback removes them. A relationship this server already has (confirmed, suggested
    or rejected by someone) is left as it is, so importing twice adds nothing. A ``recording_of`` link finds its
    composition by MusicBrainz work id, ISWC, or title and original artist, and creates it when there's none (a
    rollback keeps compositions, like recordings, and lists them for review)."""
    from sonara.services.migrate.adapters.sonara_bundle import _bundle_path

    if sctx.source.adapter != "sonara_bundle":
        return
    path = _bundle_path(sctx.adapter_ctx)
    if path is None:
        return
    manifest = read_manifest(
        path, verify=False
    )  # validated before the job started; the member is verified below
    member = manifest.member_for("relationships", "")
    if member is None:
        return
    owner = sctx.db.get(User, sctx.job.owner_id)
    if owner is None:
        return
    result = engine.BatchResult()
    batch: list[RelationshipRecord] = []
    for _, raw in member_lines(path, member, manifest.members[member]):
        record = parse("relationships", raw)
        if not isinstance(record, RelationshipRecord):
            result.fail("relationship", str(record) or "not a recording relationship", "RelationshipRecord")
            continue
        batch.append(record)
        if len(batch) >= RELATIONSHIP_PAGE:
            _relationships(sctx, owner, batch, result)
            batch = []
    if batch:
        _relationships(sctx, owner, batch, result)
    engine._count(sctx.stage, {"imported": result.imported, "skipped": result.skipped, "failed": result.failed,
                               "duplicates_prevented": result.duplicates_prevented})  # fmt: skip
    engine._keep_failures(sctx.stage, result.failures)
    sctx.db.flush()


def _relationships(sctx: engine.StageContext, owner: User, records: list[RelationshipRecord],
                   result: engine.BatchResult) -> None:  # fmt: skip
    from sonara.models import RecordingRelationship
    from sonara.services.versions import service as versions

    db = sctx.db
    found = _resolve(sctx, [r.track for r in records])
    others = iter(_resolve(sctx, [r.related for r in records if r.related is not None]))
    for record, resolution in zip(records, found, strict=True):
        other = _usable(next(others)) if record.related is not None else None
        track_id = _usable(resolution)
        if record.kind not in ("recording_of", "derived_from") or track_id is None:
            result.skipped += 1  # a recording this server doesn't have (or a kind it doesn't know)
            continue
        composition_id: uuid.UUID | None = None
        query = select(RecordingRelationship.id).where(RecordingRelationship.track_id == track_id,
                                                       RecordingRelationship.kind == record.kind)  # fmt: skip
        if record.kind == "derived_from":
            if other is None or other == track_id:
                result.skipped += 1
                continue
            query = query.where(RecordingRelationship.related_track_id == other)
        else:
            composition_id = _composition(sctx, owner, record.composition or {})
            if composition_id is None:
                result.skipped += 1
                continue
            query = query.where(RecordingRelationship.composition_id == composition_id)
        if db.scalar(query.limit(1)) is not None:
            result.duplicates_prevented += 1
            continue
        track = db.get(Track, track_id)
        if track is None:
            result.skipped += 1
            continue
        try:
            with db.begin_nested():
                row = versions.add_relationship(db, owner, track, kind=record.kind, composition_id=composition_id,
                                                related_track_id=other if record.kind == "derived_from" else None)  # fmt: skip
        except ValidationFailed:
            result.fail(
                record.source_id, "the relationship would make a derivation loop here", "RelationshipRecord"
            )
            continue
        row.method = "migration"
        db.flush()
        sctx.journal("created", "recording_relationships", row.id)
        result.imported += 1


def _composition(sctx: engine.StageContext, owner: User, info: dict[str, str]) -> uuid.UUID | None:
    """The composition a ``recording_of`` link names: by MusicBrainz work id, then ISWC, then the same title and
    original artist (only when exactly one matches); created (and journaled) when this server has none."""
    from sonara.models import Composition
    from sonara.services.library.text import fold
    from sonara.services.versions import detect
    from sonara.services.versions import service as versions

    db = sctx.db
    title = (info.get("title") or "").strip()[:500]
    if not title:
        return None
    try:
        work = uuid.UUID(info["musicbrainz_work_id"]) if info.get("musicbrainz_work_id") else None
    except ValueError:
        work = None
    if work is not None:
        found: uuid.UUID | None = db.scalar(
            select(Composition.id).where(Composition.musicbrainz_work_id == work)
        )
        if found is not None:
            return found
    iswc = (info.get("iswc") or "").strip()[:15] or None
    if iswc is not None:
        ids = list(db.scalars(select(Composition.id).where(Composition.iswc == iswc).limit(2)))
        if len(ids) == 1:
            return ids[0]
    artist = (info.get("original_artist") or "").strip()[:500] or None
    rows = db.execute(select(Composition.id, Composition.original_artist_name)
                      .where(Composition.title_normalized == detect.title_key(title)).limit(20)).all()  # fmt: skip
    same: list[uuid.UUID] = [r.id for r in rows if fold(r.original_artist_name or "") == fold(artist or "")]
    if len(same) == 1:
        return same[0]
    if same:
        return None  # several compositions fit: not guessed
    with db.begin_nested():
        row = versions.create_composition(
            db, owner, title=title, original_artist=artist, musicbrainz_work_id=work
        )
    row.iswc = iswc
    db.flush()
    sctx.journal("created", "compositions", row.id)
    return row.id


def _rollback_generic(
    db: Session, job: MigrationJob, entries: list[Any], dry_run: bool
) -> engine.RollbackOutcome:
    """MP's categories roll back with the generic rules (rows they created or changed, unless changed since)."""
    from sonara.services.migrate import rollback

    outcome = engine.RollbackOutcome()
    tally = rollback.Tally()
    for entry in entries:
        if dry_run:
            savepoint = db.begin_nested()
            state = rollback.generic_entry(db, job, entry, tally)
            savepoint.rollback()
        else:
            state = rollback.generic_entry(db, job, entry, tally)
        {"reverted": outcome.reverted, "kept_modified": outcome.kept_modified,
         "kept_referenced": outcome.kept_referenced, "review": outcome.review}[state].append(entry.id)  # fmt: skip
    outcome.notes.extend(tally.notes)
    return outcome


engine.register_category(
    "lyrics", estimate=_estimate_from_adapter, apply=_apply_lyrics, rollback=_rollback_generic
)
engine.register_category("music_videos", estimate=_estimate_from_adapter, apply=_apply_videos)
engine.register_category("preferences", estimate=_estimate_from_adapter, apply=_apply_preferences,
                         rollback=_rollback_generic)  # fmt: skip
engine.register_category(
    "settings", estimate=_estimate_settings, apply=_apply_settings, rollback=_rollback_generic
)


__all__ = ["BUNDLE_FORMAT", "FORMAT_VERSION", "LIMITS", "MANIFEST", "RECORD_TYPES", "SCOPE_CATEGORIES", "SUFFIX",
           "BundleManifest", "LyricsRecord", "MusicVideoRecord", "PreferencesRecord", "SettingsRecord",
           "WorkflowRecord", "clean_options", "import_relationships", "member_lines", "parse", "read_manifest",
           "request_export", "run_export_job", "write_bundle"]  # fmt: skip
