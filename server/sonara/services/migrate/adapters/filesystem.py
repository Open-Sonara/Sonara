"""Folders and buckets: a filesystem, NAS or mounted share (``filesystem``) and an S3 storage location (``s3``);
builder MA (decisions §12, §13).

Contract: ``filesystem`` is a folder under ``library_bases`` (Docker mounts, SMB/NFS mounted by the operator: Sonara
never mounts shares); the probe reports readable/writable, file counts by format and size; sub-libraries discovered.
``s3`` is an existing read-only storage location and remote root (credentials stay in ``storage_credentials``).
Media is adopted through library roots and the scanner (zero-copy, read-only) or copied/moved through Sonara Storage
jobs; nothing at the source is ever changed unless an administrator authorized move mode.

``filesystem`` sources name their folder in ``settings.path`` (an absolute path inside the library bases, as the
library folder picker shows it) or point at an existing library (``library_root_id``: "convert this library to
Sonara-managed storage" is a copy from it). Their libraries are the folder itself (``.``) and every folder right
inside it that holds audio (``kind`` ``sub_folder``), each with its file count; a plan adopts the folder unless it
picks sub-folders (``categories.media.options.libraries``). The probe walks the folder once (at most
:data:`SURVEY_MAX_FILES` files or :data:`SURVEY_BUDGET_S` seconds, then it says the counts are partial), reading only
directory entries and sizes.

``s3`` sources point at a storage location set up in Sonara Storage (``storage_location_id``; administrators). Its
libraries are the location itself and its top-level prefixes. The ``storage`` category lists the location's audio
objects as storage references (key, size, the provider's SHA-256 when it gives one), linked to the files Sonara
catalogued there.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, PathNotAllowed
from sonara.core.paths import directory_health, resolve_within_bases
from sonara.models import LibraryRoot, StorageLocation, StorageProvider
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CapabilityReport,
    CategoryEstimate,
    ConnectionResult,
    Media,
    Page,
    Scope,
    Support,
    full,
    partial,
    unsupported,
)
from sonara.services.migrate.base import NotSupported, SourceUnreachable
from sonara.services.migrate.records import LibraryRecord, TrackRecord

SURVEY_MAX_FILES = 200_000
SURVEY_BUDGET_S = 15.0
SURVEY_CACHE_S = 60.0
MAX_SUB_LIBRARIES = 500
LIST_PAGE = 1000
PREVIEW_LIST_PAGES = 10
NO_MOUNTING = ("Sonara never mounts network shares itself: mount the SMB or NFS share on the host (or into the "
               "container) under one of Sonara's library folders, then choose it here.")  # fmt: skip
LIBRARY_FROM_TAGS = ("Recordings, artists and albums come from the files' own tags when the folders are scanned "
                     "(Audio files).")  # fmt: skip


# --- the folder survey --------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Survey:
    """What a folder holds: audio files Sonara catalogues (count, bytes, per format), audio in formats it doesn't,
    the same per sub-folder, and whether the walk finished."""

    files: int = 0
    bytes: int = 0
    formats: Counter[str] = field(default_factory=Counter)
    unsupported: Counter[str] = field(default_factory=Counter)
    folders: dict[str, list[int]] = field(default_factory=dict)  # name -> [files, bytes]
    top_files: int = 0
    complete: bool = True
    sizes: list[int] = field(default_factory=list)

    def formats_text(self) -> str:
        parts = [f"{ext.lstrip('.').upper()} {count:,}" for ext, count in self.formats.most_common(6)]
        return ", ".join(parts)


_SURVEYS: dict[str, tuple[float, Survey]] = {}
_SURVEY_LOCK = threading.Lock()


def survey(folder: Path, *, max_files: int = SURVEY_MAX_FILES, budget_s: float = SURVEY_BUDGET_S,
           db: Session | None = None) -> Survey:  # fmt: skip
    """Walk ``folder`` (a resolved folder inside the library bases) the way the scanner does (same formats, same
    exclusion patterns, no links followed), counting without reading any file. Cached for a minute."""
    key = str(folder)
    now = time.monotonic()
    with _SURVEY_LOCK:
        cached = _SURVEYS.get(key)
        if cached is not None and now - cached[0] < SURVEY_CACHE_S:
            return cached[1]
    from sonara.services.library.scanner import Exclusions, walk_root

    patterns: list[str] = []
    if db is not None:
        from sonara.services.settings import LibrarySettings, get_group

        patterns = list(get_group(db, "library", LibrarySettings).excluded_patterns)
    result = Survey()
    started = time.monotonic()
    for found in walk_root(folder, Exclusions.from_globs(patterns), skipped=result.unsupported):
        result.files += 1
        result.bytes += found.size
        result.sizes.append(found.size)
        result.formats[PurePosixPath(found.relative).suffix.lower()] += 1
        head, sep, _rest = found.relative.partition("/")
        if sep:
            counts = result.folders.setdefault(head, [0, 0])
            counts[0] += 1
            counts[1] += found.size
        else:
            result.top_files += 1
        if result.files >= max_files or time.monotonic() - started > budget_s:
            result.complete = False
            break
    with _SURVEY_LOCK:
        _SURVEYS[key] = (time.monotonic(), result)
        if len(_SURVEYS) > 64:
            for stale in sorted(_SURVEYS, key=lambda k: _SURVEYS[k][0])[:32]:
                _SURVEYS.pop(stale, None)
    return result


def forget_surveys() -> None:
    with _SURVEY_LOCK:
        _SURVEYS.clear()


def _bases() -> list[Path]:
    from sonara.services import library_roots

    return library_roots.allowed_bases()


def source_folder(db: Session, source: Any) -> Path:
    """A ``filesystem`` source's folder, resolved inside the library bases. ``PathNotAllowed`` when it isn't set up
    (or not allowed), ``SourceUnreachable`` when it isn't there or can't be read right now (an unmounted share)."""
    raw: str | None
    if source.library_root_id is not None:
        root = db.get(LibraryRoot, source.library_root_id)
        if root is None:
            raise PathNotAllowed("The library this source points at was removed.")
        if root.path.startswith("storage://"):
            raise PathNotAllowed("That library is on a storage location: add it as an S3 source instead.")
        raw = root.path
    else:
        raw = str((source.settings or {}).get("path") or "").strip() or None
    if not raw:
        raise PathNotAllowed("Choose the folder to adopt (a folder inside Sonara's library folders).")
    resolved, _base = resolve_within_bases(raw, _bases())
    if not resolved.is_dir():
        raise SourceUnreachable(f"The folder isn't there. Is the share mounted? {NO_MOUNTING}")
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise SourceUnreachable("Sonara can't read the folder: check the permissions of the user Sonara runs as "
                                "(PUID/PGID).")  # fmt: skip
    return resolved


def _installation_id(kind: str, value: str) -> str:
    return f"{kind}:{hashlib.sha256(value.encode('utf-8')).hexdigest()[:32]}"


class FilesystemAdapter(BaseAdapter):
    id: ClassVar[str] = "filesystem"
    name: ClassVar[str] = "Folder, NAS or mounted share"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("path",)
    supported_versions: ClassVar[str | None] = "Any folder Sonara can read under its library bases"
    categories: ClassVar[dict[str, Support]] = {
        "media": full(),
        "library": unsupported(LIBRARY_FROM_TAGS),
    }
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = (
        "Recordings come from the files' tags, read by Sonara's scanner: playlists, favorites and history aren't in "
        "a folder.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "The folder mounted into Sonara (Sonara never mounts network shares itself).",
    )
    built: ClassVar[bool] = True

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        try:
            folder = source_folder(ctx.db, ctx.source)
        except (PathNotAllowed, SourceUnreachable) as exc:
            return ConnectionResult(ok=False, detail=exc.message)
        quick = survey(folder, max_files=5000, budget_s=3.0, db=ctx.db)
        found = f"{quick.files:,}{'' if quick.complete else '+'} audio files"
        return ConnectionResult(ok=True, detail=f"Sonara can read the folder ({found} found).",
                                installation_id=_installation_id("folder", str(folder)))  # fmt: skip

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = super().capabilities(ctx)
        report.notes.append(NO_MOUNTING)
        try:
            folder = source_folder(ctx.db, ctx.source)
        except (PathNotAllowed, SourceUnreachable) as exc:
            report.narrow("media", Support("needs_setup", exc.message))
            report.areas["media_files"] = Support("needs_setup", exc.message)
            return report
        found = survey(folder, db=ctx.db)
        health = directory_health(folder)
        partial_note = "" if found.complete else " (counted so far: the folder is larger)"
        report.areas["libraries"] = full()
        report.areas["media_files"] = (
            full() if found.files else partial("No audio files were found in the folder.")
        )
        report.areas["required_permissions"] = (
            full() if health.writable else
            partial("Sonara can read the folder but not write to it: adopting and copying work, moving files away "
                    "doesn't (it would have to delete the originals).")
        )  # fmt: skip
        report.areas["incremental"] = partial("Each run scans the folder again; unchanged files aren't read.")
        report.areas["export_limits"] = full()
        if not found.files:
            report.narrow("media", partial("No audio files were found in this folder."))
        report.notes.append(f"{found.files:,} audio files, {_size(found.bytes)}{partial_note}."
                            + (f" Formats: {found.formats_text()}." if found.files else ""))  # fmt: skip
        if found.unsupported:
            other = ", ".join(f"{e.lstrip('.').upper()} {n:,}" for e, n in found.unsupported.most_common(4))
            report.notes.append(f"Audio Sonara doesn't catalogue stays where it is: {other}.")
        subs = [n for n, c in found.folders.items() if c[0]]
        if subs:
            report.notes.append(f"{len(subs):,} folders inside it hold music: adopt the whole folder, or only some "
                                "of them.")  # fmt: skip
        report.notes.append("Readable and writable by Sonara." if health.writable else "Readable by Sonara, not "
                            "writable.")  # fmt: skip
        return report

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]:
        folder = source_folder(ctx.db, ctx.source)
        found = survey(folder, db=ctx.db)
        out: list[Any] = [LibraryRecord(source_id=".", name=folder.name or str(folder), kind="folder",
                                        paths=[str(folder)], item_count=found.files)]  # fmt: skip
        for name in sorted(found.folders, key=str.casefold)[:MAX_SUB_LIBRARIES]:
            files, _bytes = found.folders[name]
            if files:
                out.append(LibraryRecord(source_id=name, name=name, kind="sub_folder", paths=[str(folder / name)],
                                         item_count=files))  # fmt: skip
        return out

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category != "media":
            return super().estimate(ctx, category, options)
        folder = source_folder(ctx.db, ctx.source)
        found = survey(folder, db=ctx.db)
        return CategoryEstimate(category=category, records=found.files, bytes=found.bytes,
                                details={"complete": found.complete, "formats": dict(found.formats)})  # fmt: skip

    def library_facts(self, ctx: AdapterContext, record: LibraryRecord) -> tuple[int, int, list[int], bool]:
        """``(files, bytes, sizes, complete)`` of one discovered library (for estimates)."""
        folder = source_folder(ctx.db, ctx.source)
        found = survey(folder, db=ctx.db)
        if record.source_id in (".", ""):
            return found.files, found.bytes, found.sizes, found.complete
        sub = (
            survey(folder / record.source_id, db=ctx.db) if (folder / record.source_id).is_dir() else Survey()
        )
        return sub.files, sub.bytes, sub.sizes, sub.complete

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category != "media":
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        libraries = self.discover_libraries(ctx)
        yield Page(records=libraries, cursor=None, total=len(libraries))

    def validate(self, ctx: AdapterContext, record: Any) -> list[str]:
        if isinstance(record, LibraryRecord) and not record.paths:
            return ["A folder without a path."]
        return []


# --- S3 (a Sonara Storage location) -------------------------------------------------------------------------------


def source_location(db: Session, source: Any) -> StorageLocation:
    """An ``s3`` source's storage location (``Conflict`` when it's gone or isn't remote, ``SourceUnreachable`` while
    it's disabled or unavailable)."""
    location = db.get(StorageLocation, source.storage_location_id) if source.storage_location_id else None
    if location is None:
        raise Conflict("Choose the storage location to adopt (set up in Settings > Storage).",
                       details={"reason": "no_location"})  # fmt: skip
    provider = db.get(StorageProvider, location.provider_id)
    if provider is None or provider.kind == "local":
        raise Conflict("This location is a folder on this server: add it as a folder source instead.",
                       details={"reason": "local_location"})  # fmt: skip
    if not location.enabled:
        raise SourceUnreachable(
            f"The location “{location.name}” is turned off: enable it in Settings > Storage."
        )
    if location.health_status == "unavailable":
        raise SourceUnreachable(f"The location “{location.name}” is unavailable right now.")
    return location


def _display(location: StorageLocation, prefix: str = "") -> str:
    base = "/".join(p for p in ((location.prefix or "").strip("/"), prefix.strip("/")) if p)
    bucket = location.bucket or location.name
    return f"s3://{bucket}/{base}" if base else f"s3://{bucket}"


class S3Adapter(BaseAdapter):
    id: ClassVar[str] = "s3"
    name: ClassVar[str] = "S3 bucket (Sonara Storage location)"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("storage_location",)
    supported_versions: ClassVar[str | None] = "S3-compatible storage configured in Sonara Storage"
    categories: ClassVar[dict[str, Support]] = {
        "media": full(),
        "storage": full(),
        "library": unsupported(LIBRARY_FROM_TAGS),
    }
    media: ClassVar[Media] = "storage"
    limitations: ClassVar[tuple[str, ...]] = (
        "The location's credentials stay in Sonara Storage; Sonara Migration never sees them.",
    )
    requirements: ClassVar[tuple[str, ...]] = ("A storage location set up in Sonara Storage.",)
    built: ClassVar[bool] = True

    @staticmethod
    def _adapter(db: Session, location: StorageLocation) -> Any:
        from sonara.services.storage import registry

        return registry.adapter_for(db, location)

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        from sonara.services.storage.base import StorageError

        try:
            location = source_location(ctx.db, ctx.source)
            self._adapter(ctx.db, location).list("", limit=1)
        except (Conflict, SourceUnreachable) as exc:
            return ConnectionResult(ok=False, detail=exc.message)
        except StorageError as exc:
            return ConnectionResult(ok=False, detail=f"The location didn't answer: {exc.message}")
        return ConnectionResult(ok=True, detail=f"Sonara Storage reached “{location.name}”.",
                                installation_id=f"storage-location:{location.id}")  # fmt: skip

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        from sonara.services.storage import locations as storage_locations

        report = super().capabilities(ctx)
        try:
            location = source_location(ctx.db, ctx.source)
        except (Conflict, SourceUnreachable) as exc:
            for category in ("media", "storage"):
                report.narrow(category, Support("needs_setup", exc.message))
            report.areas["media_files"] = Support("needs_setup", exc.message)
            return report
        report.areas["libraries"] = full()
        report.areas["media_files"] = full()
        report.areas["incremental"] = partial("Each run lists the location again; unchanged objects (size, ETag, "
                                              "date) aren't read.")  # fmt: skip
        if location.mode != "read_write":
            report.areas["required_permissions"] = partial("The location is read-only: adopting and copying work, "
                                                           "moving files away doesn't.")  # fmt: skip
            report.notes.append(f"“{location.name}” is read-only in Sonara Storage: Sonara never writes or deletes "
                                "there.")  # fmt: skip
        else:
            report.areas["required_permissions"] = full()
        root = storage_locations.library_root_of(ctx.db, location)
        if root is not None:
            report.notes.append(f"The location is already the library “{root.name}”: adopting it reuses that library "
                                "as it is.")  # fmt: skip
        if location.object_count is not None and location.used_bytes is not None:
            report.notes.append(f"{int(location.object_count):,} objects, {_size(int(location.used_bytes))} (as Sonara "
                                "Storage last measured).")  # fmt: skip
        report.notes.append("Its credentials stay in Sonara Storage.")
        return report

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]:
        location = source_location(ctx.db, ctx.source)
        out: list[Any] = [LibraryRecord(source_id=".", name=location.name, kind="bucket", paths=[_display(location)],
                                        item_count=int(location.object_count) if location.object_count else None)]  # fmt: skip
        page = self._adapter(ctx.db, location).list("", limit=LIST_PAGE, delimiter="/")
        for prefix in sorted(page.prefixes, key=str.casefold)[:MAX_SUB_LIBRARIES]:
            name = prefix.strip("/")
            if name and not name.startswith("."):
                out.append(LibraryRecord(source_id=name, name=name, kind="sub_folder",
                                         paths=[_display(location, name)]))  # fmt: skip
        return out

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category not in ("media", "storage"):
            return super().estimate(ctx, category, options)
        location = source_location(ctx.db, ctx.source)
        files, size, complete = self._count(ctx.db, location, "")
        warnings = (
            [] if complete else [f"Counted the first {files:,} audio objects; the location holds more."]
        )
        return CategoryEstimate(category=category, records=files, bytes=size, warnings=warnings,
                                details={"complete": complete})  # fmt: skip

    def _count(self, db: Session, location: StorageLocation, prefix: str) -> tuple[int, int, bool]:
        from sonara.services.library.tags import SUPPORTED_EXTENSIONS

        adapter = self._adapter(db, location)
        files = size = 0
        cursor: str | None = None
        for _ in range(PREVIEW_LIST_PAGES):
            page = adapter.list(prefix, cursor=cursor, limit=LIST_PAGE)
            for obj in page.objects:
                if PurePosixPath(obj.key).suffix.lower() in SUPPORTED_EXTENSIONS:
                    files += 1
                    size += int(obj.size)
            cursor = page.cursor
            if cursor is None:
                return files, size, True
        return files, size, False

    def library_facts(self, ctx: AdapterContext, record: LibraryRecord) -> tuple[int, int, list[int], bool]:
        location = source_location(ctx.db, ctx.source)
        prefix = "" if record.source_id in (".", "") else f"{record.source_id}/"
        files, size, complete = self._count(ctx.db, location, prefix)
        return files, size, [], complete

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category == "media":
            libraries = self.discover_libraries(ctx)
            yield Page(records=libraries, cursor=None, total=len(libraries))
            return
        if category != "storage":
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        from sonara.services.library.tags import SUPPORTED_EXTENSIONS

        location = source_location(ctx.db, ctx.source)
        adapter = self._adapter(ctx.db, location)
        token = (cursor or {}).get("token")
        while True:
            page = adapter.list("", cursor=token, limit=LIST_PAGE)
            records = [
                TrackRecord(source_id=obj.key[:512], title=PurePosixPath(obj.key).stem[:500] or None, path=obj.key,
                            size_bytes=int(obj.size),
                            checksum=f"sha256:{obj.checksum_sha256.hex()}" if obj.checksum_sha256 else None,
                            extra={"etag": obj.etag} if obj.etag else {})
                for obj in page.objects
                if PurePosixPath(obj.key).suffix.lower() in SUPPORTED_EXTENSIONS and len(obj.key) <= 4096
            ]  # fmt: skip
            token = page.cursor
            yield Page(records=records, cursor={"token": token} if token else None)
            if token is None:
                return

    def validate(self, ctx: AdapterContext, record: Any) -> list[str]:
        if isinstance(record, TrackRecord) and not record.path:
            return ["An object without a key."]
        return []


def _size(value: int) -> str:
    from sonara.services.storage.jobs.common import size_text

    return size_text(value)


def library_facts(
    adapter: Any, ctx: AdapterContext, record: LibraryRecord
) -> tuple[int, int, list[int], bool] | None:
    """Files, bytes, sizes and completeness of a library of a folder or bucket source (None for other adapters)."""
    facts = getattr(adapter, "library_facts", None)
    if facts is None:
        return None
    try:
        return facts(ctx, record)  # type: ignore[no-any-return]
    except (NotSupported, SourceUnreachable, PathNotAllowed, Conflict):
        return None


ADAPTERS = (FilesystemAdapter(), S3Adapter())
