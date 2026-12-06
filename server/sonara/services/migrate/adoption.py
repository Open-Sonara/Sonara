"""Media adoption (builder MA; decisions §12, spec §54.9, §54.11): zero-copy and read-only adoption of the folders a
source reads, through library roots and the scanner.

Contract:

* :func:`adopt_folder` creates or reuses a library root for a folder under ``library_bases`` (read-only by default:
  shared mode, MD21; overlapping sources map into sub-paths, MD22) and requests a scan carrying the migration
  context (:func:`request_scan`). Never the Inbox (MD20). Never writes to the folder.
* :func:`request_scan` starts a scan of a root with ``library_scans.migration_job_id`` set (the scanner seam: during
  such scans no on-import replication or variants, no per-track hook deliveries, one migration notification instead of
  "Library scan finished", duplicate detection deferred to the job's end; ``scanner.request_scan`` must not merge it
  into an unrelated running scan, MX31).
* MA registers the ``media`` category (``engine.register_category``) with ``media``/``verify`` steps (in
  :mod:`sonara.services.migrate.media`).

Reuse rules (MD22): a folder that is an existing library's folder reuses that library as it is (its read-only setting
is never loosened; a writable library adopted "read-only" stays writable and the adoption says so); a folder inside an
existing library reuses it and scans only that folder (``sub_path``), so two sources that see one NAS tree share one
library; a folder that contains existing libraries is refused (adopt its other folders separately). A new library is
read-only for ``read_only`` (and for copy and cloud, whose originals are only read), writable but not managed for
``zero_copy`` and for move mode's source (Sonara deletes an original only after its copy is verified, and only when
an administrator authorized moving). Every root the job creates or reuses is journaled (``library_roots``
``created`` / ``linked``), so rollback knows which libraries are the job's own.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, PathNotAllowed
from sonara.core.paths import resolve_within_bases
from sonara.models import (
    LibraryRoot,
    MigrationJob,
    MigrationJournalEntry,
    StorageLocation,
    StorageProvider,
    User,
)
from sonara.services import library_roots
from sonara.services.migrate.engine import StageContext

# how an adopted library is set up: read-only (shared mode), writable but unmanaged (zero-copy), or writable for a
# move (the storage job deletes originals only after verification, and only when authorized)
ADOPT_MODES = ("zero_copy", "read_only", "move")
TRANSFER_MODES = ("copy", "move", "cloud")  # adopted, then copied by a Sonara Storage migration job
NO_FILE_MODES = ("metadata_only", "reference_only")  # nothing adopted, nothing copied
VERIFY_MODES = ("checksum", "size")
DEFAULT_MODE = "read_only"


# --- what the plan asks for (``categories.media.options``) ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LibraryChoice:
    """How one of the source's libraries is handled: its media mode and, for copy, move and cloud, the Sonara
    Storage location the files go to."""

    mode: str
    location_id: uuid.UUID | None = None


@dataclass(slots=True)
class MediaSettings:
    """The ``media`` category's plan settings, read leniently (a plan stores free-form options): ``options`` is
    ``{libraries?: {<library id>: {mode?, location_id?}} | [<library id>…], location_id?, authorize_move?, verify?}``
    and the category's (or plan's) ``media_mode`` is the default mode. Without ``libraries`` every library the source
    reports except sub-folders is handled in the default mode. ``problems`` lists what couldn't be read."""

    mode: str = DEFAULT_MODE
    location_id: uuid.UUID | None = None
    libraries: dict[str, LibraryChoice] = field(default_factory=dict)
    authorize_move: bool = False
    verify: str = "checksum"
    problems: list[str] = field(default_factory=list)

    def choice_for(self, key: str, kind: str | None = None) -> LibraryChoice | None:
        """The choice for a library (None: not selected)."""
        if self.libraries:
            return self.libraries.get(key)
        if kind == "sub_folder":
            return None
        return LibraryChoice(self.mode, self.location_id)

    @property
    def transfers(self) -> bool:
        if self.libraries:
            return any(c.mode in TRANSFER_MODES for c in self.libraries.values())
        return self.mode in TRANSFER_MODES


def _uuid(value: Any) -> uuid.UUID | None:
    if value in (None, ""):
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def media_settings(category_options: dict[str, Any] | None) -> MediaSettings:
    """Read ``plans.options(plan, "media")`` (or ``"storage"``) into :class:`MediaSettings`."""
    from sonara.models.migrate import MEDIA_MODES

    raw = dict(category_options or {})
    options = raw.get("options")
    inner: dict[str, Any] = dict(options) if isinstance(options, dict) else {}
    out = MediaSettings()
    mode = raw.get("media_mode") or inner.get("mode")
    if mode is not None:
        if mode in MEDIA_MODES:
            out.mode = str(mode)
        else:
            out.problems.append(f"“{mode}” isn't a media mode; files are adopted read-only.")
    if inner.get("location_id") is not None:
        out.location_id = _uuid(inner.get("location_id"))
        if out.location_id is None:
            out.problems.append("The destination isn't a storage location id.")
    out.authorize_move = inner.get("authorize_move") is True
    verify = inner.get("verify", "checksum")
    out.verify = verify if verify in VERIFY_MODES else "checksum"
    libraries = inner.get("libraries")
    if isinstance(libraries, list):
        libraries = {str(k): {} for k in libraries if isinstance(k, str | int)}
    if isinstance(libraries, dict):
        for key, item in list(libraries.items())[:1000]:
            item = item if isinstance(item, dict) else ({"mode": item} if isinstance(item, str) else {})
            wanted = item.get("mode") or out.mode
            if wanted not in MEDIA_MODES:
                out.problems.append(
                    f"“{wanted}” isn't a media mode (library “{key}”); it's adopted read-only."
                )
                wanted = DEFAULT_MODE
            location = (
                _uuid(item.get("location_id")) if item.get("location_id") is not None else out.location_id
            )
            out.libraries[str(key)] = LibraryChoice(str(wanted), location)
    return out


def adoption_mode(mode: str) -> str:
    """How the library of a media mode is set up (``ADOPT_MODES``): copies and cloud copies only read originals."""
    return mode if mode in ("zero_copy", "move") else "read_only"


def choice_problem(db: Session, source: Any, settings: MediaSettings, choice: LibraryChoice) -> str | None:
    """Why a library's choice can't run (None: it can): the destination of a copy, move or cloud copy (there,
    enabled, writable, a cloud provider for ``cloud``, not the source itself), and the authorization a move needs."""
    if choice.mode not in TRANSFER_MODES:
        return None
    if choice.location_id is None:
        if choice.mode == "cloud" and source.adapter == "s3":
            return None  # already in the cloud: adopted where it is
        return "Choose the storage location the files are copied to."
    location = db.get(StorageLocation, choice.location_id)
    if location is None:
        return "The destination storage location was deleted."
    if not location.enabled:
        return f"The destination “{location.name}” is turned off."
    if location.mode != "read_write":
        return f"The destination “{location.name}” is read-only, so nothing can be copied there."
    provider = db.get(StorageProvider, location.provider_id)
    if choice.mode == "cloud" and (provider is None or provider.kind == "local"):
        return f"“{location.name}” is a folder on this server: cloud mode copies to a cloud location."
    if source.storage_location_id is not None and source.storage_location_id == location.id:
        return f"The files are on “{location.name}” already."
    if choice.mode == "move" and not settings.authorize_move:
        return ("Moving deletes each original after its copy is verified: an administrator must authorize it "
                "first (or choose copy, which keeps the originals).")  # fmt: skip
    return None


class ScanBusy(Conflict):
    """Another (unrelated) scan of the library is active: a migration never joins it (MX31); wait and ask again."""


@dataclass(slots=True)
class AdoptionResult:
    library_root_id: uuid.UUID
    created_root: bool
    read_only: bool
    scan_id: uuid.UUID | None = None
    sub_path: str | None = None
    note: str | None = (
        None  # plain text: what the adoption did differently from what was asked (reused as is)
    )


def _actor(db: Session, job: MigrationJob) -> User:
    for user_id in (job.approved_by_id, job.owner_id):
        user = db.get(User, user_id) if user_id else None
        if user is not None:
            return user
    raise Conflict("The person who approved this migration no longer exists.")


def _journaled(db: Session, job: MigrationJob, root_id: uuid.UUID) -> bool:
    return db.scalar(select(MigrationJournalEntry.id).where(
        MigrationJournalEntry.job_id == job.id, MigrationJournalEntry.target_table == "library_roots",
        MigrationJournalEntry.target_id == str(root_id)).limit(1)) is not None  # fmt: skip


def _record(ctx: StageContext, root: LibraryRoot, *, created: bool) -> None:
    if created:
        ctx.journal("created", "library_roots", root.id)
    elif not _journaled(ctx.db, ctx.job, root.id):
        ctx.journal("linked", "library_roots", root.id)


def _reuse_note(root: LibraryRoot, mode: str) -> str | None:
    if mode == "read_only" and not root.read_only:
        return (f"The library “{root.name}” already existed and isn't read-only, so it was kept as it is. Make it "
                "read-only in Settings > Library if another app shares these files.")  # fmt: skip
    return None


def adopt_folder(ctx: StageContext, *, path: str, mode: str, scan: bool = True,
                 name: str | None = None) -> AdoptionResult:  # fmt: skip
    """Adopt ``path`` (absolute, under ``library_bases``) as a library root in ``mode`` (``zero_copy`` or
    ``read_only``; ``move`` for move mode's writable source), journaled (``library_roots`` ``created``), and request
    its scan with the migration context (``scan=False``: the caller requests scans later, one per library).

    Raises ``PathNotAllowed`` (outside the library bases, or not there: an unmounted share) and ``Conflict`` (the
    folder holds other libraries; move mode on a read-only library)."""
    if mode not in ADOPT_MODES:
        raise ValueError(f"unknown adoption mode {mode!r}")
    db = ctx.db
    resolved, _base = resolve_within_bases(path, library_roots.allowed_bases())
    if not resolved.is_dir():
        raise PathNotAllowed("The folder isn't there (is the share mounted into Sonara?).")
    covering = library_roots.covering_root(db, resolved)
    note = None
    if covering is not None:
        root, sub_path = covering
        if mode == "move" and root.read_only:
            raise Conflict(f"The library “{root.name}” is read-only, so Sonara never deletes files from it: choose "
                           "copy to keep the originals.", details={"reason": "read_only_root"})  # fmt: skip
        if not root.enabled:
            raise Conflict(f"The library “{root.name}” is turned off. Turn it on in Settings > Library first.",
                           details={"reason": "root_disabled"})  # fmt: skip
        created = False
        note = _reuse_note(root, mode)
    else:
        inside = library_roots.roots_inside(db, resolved)
        if inside:
            names = ", ".join(f"“{r.name}”" for r in inside[:3])
            raise Conflict(f"This folder holds the library {names} already. Adopt its other folders one by one, or "
                           "remove that library first.", details={"reason": "contains_roots"})  # fmt: skip
        root = library_roots.create_root(db, actor=_actor(db, ctx.job),
                                         name=library_roots.unique_name(db, name or resolved.name or "Music"),
                                         path=str(resolved), read_only=mode == "read_only", managed=False,
                                         enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
        sub_path, created = None, True
    _record(ctx, root, created=created)
    scan_id = request_scan(db, ctx.job, root.id, sub_path=sub_path) if scan else None
    return AdoptionResult(library_root_id=root.id, created_root=created, read_only=root.read_only, scan_id=scan_id,
                          sub_path=sub_path, note=note)  # fmt: skip


def adopt_location(ctx: StageContext, *, location_id: uuid.UUID, mode: str, sub_path: str | None = None,
                   scan: bool = True) -> AdoptionResult:  # fmt: skip
    """Adopt a Sonara Storage location (an S3 source) as a remote library: its existing library when it has one
    (reused as it is), else a new one, read-only unless ``mode`` is ``zero_copy`` or ``move`` on a writable location.
    Credentials stay in Sonara Storage. ``sub_path`` scans one prefix of it."""
    if mode not in ADOPT_MODES:
        raise ValueError(f"unknown adoption mode {mode!r}")
    db = ctx.db
    from sonara.services.storage import locations as storage_locations

    location = db.get(StorageLocation, location_id)
    if location is None:
        raise Conflict("The storage location of this source was deleted.", details={"reason": "no_location"})
    provider = db.get(StorageProvider, location.provider_id)
    if provider is None or provider.kind == "local":
        raise Conflict("This location is a folder on this server: add it as a folder source instead.",
                       details={"reason": "local_location"})  # fmt: skip
    root = storage_locations.library_root_of(db, location)
    note = None
    if root is not None:
        if mode == "move" and (root.read_only or location.mode != "read_write"):
            raise Conflict(f"The library “{root.name}” is read-only, so Sonara never deletes from it: choose copy "
                           "to keep the originals.", details={"reason": "read_only_root"})  # fmt: skip
        created = False
        note = _reuse_note(root, mode)
    else:
        read_only = mode == "read_only" or location.mode != "read_write"
        if mode == "move" and read_only:
            raise Conflict(f"The location “{location.name}” is read-only, so Sonara never deletes from it.",
                           details={"reason": "read_only_root"})  # fmt: skip
        root = library_roots.create_remote_root(db, actor=_actor(db, ctx.job),
                                                name=library_roots.unique_name(db, location.name),
                                                location_id=location.id, read_only=read_only, managed=False,
                                                enabled=True, excluded_patterns=[], ip_address=None)  # fmt: skip
        created = True
    _record(ctx, root, created=created)
    scan_id = request_scan(db, ctx.job, root.id, sub_path=sub_path) if scan else None
    return AdoptionResult(library_root_id=root.id, created_root=created, read_only=root.read_only, scan_id=scan_id,
                          sub_path=sub_path, note=note)  # fmt: skip


def use_root(ctx: StageContext, *, library_root_id: uuid.UUID, sub_path: str | None, mode: str,
             scan: bool = True) -> AdoptionResult:  # fmt: skip
    """Adopt a folder a path mapping places inside an existing library (servers such as Plex or Jellyfin report their
    own paths: the administrator maps them to Sonara's libraries): the library is reused as it is, journaled
    ``linked``, and only that folder is scanned. Move mode is refused on a read-only library."""
    if mode not in ADOPT_MODES:
        raise ValueError(f"unknown adoption mode {mode!r}")
    root = ctx.db.get(LibraryRoot, library_root_id)
    if root is None:
        raise Conflict("The library a path mapping points at was removed.", details={"reason": "no_root"})
    if mode == "move" and root.read_only:
        raise Conflict(f"The library “{root.name}” is read-only, so Sonara never deletes files from it: choose copy "
                       "to keep the originals.", details={"reason": "read_only_root"})  # fmt: skip
    if not root.enabled:
        raise Conflict(f"The library “{root.name}” is turned off. Turn it on in Settings > Library first.",
                       details={"reason": "root_disabled"})  # fmt: skip
    _record(ctx, root, created=False)
    scan_id = request_scan(ctx.db, ctx.job, root.id, sub_path=sub_path) if scan else None
    return AdoptionResult(library_root_id=root.id, created_root=False, read_only=root.read_only, scan_id=scan_id,
                          sub_path=sub_path, note=_reuse_note(root, mode))  # fmt: skip


def request_scan(db: Session, job: MigrationJob, library_root_id: uuid.UUID, *,
                 sub_path: str | None = None) -> uuid.UUID:  # fmt: skip
    """Start a scan of one root for a migration job (``library_scans.migration_job_id``); returns the scan id.

    The job's own active scan of the root is returned as it is. Raises :class:`ScanBusy` while another scan of the
    root (or of every library) is active: a migration scan never joins an unrelated one, so the caller waits."""
    from sonara.services.library import scanner

    root = db.get(LibraryRoot, library_root_id)
    if root is None:
        raise Conflict("The library folder was removed.", details={"reason": "no_root"})
    try:
        scan, _created = scanner.request_scan(db, root_id=root.id, kind="incremental", trigger="migration",
                                              sub_path=sub_path, migration_job_id=job.id)  # fmt: skip
    except scanner.ScanBusy as exc:
        raise ScanBusy(exc.message, details=exc.details) from exc
    return scan.id


def folder_of(path: str) -> Path:
    """A source folder resolved inside the library bases (``PathNotAllowed`` otherwise)."""
    resolved, _base = resolve_within_bases(path, library_roots.allowed_bases())
    return resolved


__all__ = [
    "ADOPT_MODES",
    "DEFAULT_MODE",
    "NO_FILE_MODES",
    "TRANSFER_MODES",
    "VERIFY_MODES",
    "AdoptionResult",
    "LibraryChoice",
    "MediaSettings",
    "ScanBusy",
    "adopt_folder",
    "adopt_location",
    "adoption_mode",
    "choice_problem",
    "folder_of",
    "media_settings",
    "request_scan",
    "use_root",
]
