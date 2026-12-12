"""Library scanner: walks library roots and keeps the catalog in sync with the filesystem.

* Incremental scans skip files whose size and modification time are unchanged.
* Full scans re-read every file.
* Files that disappear are marked ``missing`` (never deleted from the catalog automatically), unless
  the whole root looks unmounted, in which case nothing is marked missing.
* A scan can cover one folder of a root (``sub_path``): only files under it are read or marked missing.
* Directory symlinks are not followed; file symlinks resolving outside the root are ignored.
* Phase 31: a library on a remote storage location is scanned from a paged listing of its bucket (see "remote
  libraries" below): tags come from a few ranged reads, unchanged objects (size, ETag, modification time) aren't read
  at all, and a listing that fails or comes back empty never marks anything missing. :func:`scan_object` updates one
  object (provider event notifications).
* Phase 38: files that moved or were renamed (by another app sharing the library, or by hand) keep their catalogue
  row: within one scan, a file that disappeared and a new file with the same size, the same duration and the same
  tags (or the same SHA-256 when it's known) are paired when the pair is unique, and the row follows the file to its
  new path, so the track keeps its favorites, history, playlists and mappings (``files_moved``). Anything ambiguous
  stays as before (missing + new).
* Phase 38: a scan requested for a migration job (``migration_job_id``, trigger ``migration``) runs inside the job's
  migration context (its events follow the job's automation policy): no on-import replication or variants, no
  "Library scan finished" notification (the migration sends its own), duplicate detection, wishlist and Collections
  reconciliation left to the job's end, and the job is woken when the scan ends. It never joins an unrelated scan
  (``ScanBusy``) and waits for another scan of the same library instead of skipping it.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import re
import shutil
import socket
import stat
import uuid
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import or_, select, text, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, PathNotAllowed
from sonara.core.ids import uuid7
from sonara.core.paths import is_within, safe_join
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.db.session import get_engine, get_sessionmaker
from sonara.models import (
    AudioFile,
    LibraryRoot,
    LibraryScan,
    MediaAssetLocation,
    StorageLocation,
    TrackLyrics,
    TrackSource,
    User,
)
from sonara.services.library import artwork as artwork_service
from sonara.services.library import lyrics as lyrics_service
from sonara.services.library.catalog import (
    Arrival,
    CatalogCache,
    MoveFacts,
    apply_metadata,
    move_facts,
    pair_moves,
    prune_orphans,
    refresh_availability,
)
from sonara.services.library.tags import (
    SUPPORTED_EXTENSIONS,
    UNSUPPORTED_AUDIO_EXTENSIONS,
    AudioMetadata,
    AudioUnavailable,
    UnreadableAudio,
    ffprobe_into,
    read_metadata,
    read_metadata_from,
)
from sonara.services.settings import LibrarySettings, get_group
from sonara.services.storage.base import TEST_PREFIX, ObjectInfo, StorageAdapter, StorageError
from sonara.services.vault import deletions
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

COMMIT_EVERY = 100
MAX_ERROR_SAMPLES = 20
STALE_HEARTBEAT = timedelta(minutes=10)
REENQUEUE_AFTER = timedelta(minutes=5)
MAX_ATTEMPTS = 3
ACTIVE_STATES = ("queued", "running")
# Phase 40 (Sonara Vault): files moved to the recycle bin wait in this folder at the top of their library. Scans never
# look inside it, whatever the library's exclusion patterns say.
TRASH_DIR = ".sonara-trash"
# audio_files statuses whose row keeps its path while the file isn't (or mustn't be) catalogued there: replaced by
# Sonara Quality (Phase 36), or held by the recycle bin (Phase 40). Never catalogued again, never "missing".
HELD_STATUSES = ("retired", "trashed")


# --- exclusion patterns ----------------------------------------------------------------------------------


def compile_glob(pattern: str) -> re.Pattern[str]:
    """Translate a glob with ``**`` support into a regex matching POSIX relative paths."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


@dataclass(frozen=True, slots=True)
class Exclusions:
    patterns: tuple[re.Pattern[str], ...]

    @classmethod
    def from_globs(cls, globs: list[str]) -> Exclusions:
        return cls(tuple(compile_glob(g) for g in globs))

    def excludes(self, relative: str, *, is_dir: bool = False) -> bool:
        candidates = [relative, relative + "/"] if is_dir else [relative]
        return any(p.match(c) for p in self.patterns for c in candidates)


@dataclass(frozen=True, slots=True)
class FoundFile:
    relative: str
    path: Path
    size: int
    mtime: datetime
    sidecar: bool = False  # a "<name>.lrc" lyrics file sits next to it


def walk_root(root: Path, exclusions: Exclusions, start: Path | None = None, *,
              skipped: Counter[str] | None = None) -> Iterator[FoundFile]:  # fmt: skip
    """Audio files under ``root`` (or only under ``start``, a folder inside it), paths relative to ``root``.
    ``skipped`` counts, per extension, audio files in formats Sonara doesn't catalogue (Phase 36: reported by Sonara
    Quality's Audio Health, never touched)."""
    real_root = Path(os.path.realpath(root))
    real_start = Path(os.path.realpath(start)) if start is not None else real_root
    if not is_within(real_start, real_root):
        return
    for dirpath, dirnames, filenames in os.walk(real_start, followlinks=False, onerror=lambda _e: None):
        current = Path(dirpath)
        rel_dir = current.relative_to(real_root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not exclusions.excludes(f"{rel_dir}/{d}".lstrip("/"), is_dir=True)
            and not (rel_dir == "" and d == TRASH_DIR)
        )
        lyric_stems = {os.path.splitext(n)[0] for n in filenames if os.path.splitext(n)[1].lower() == ".lrc"}
        for name in sorted(filenames):
            extension = os.path.splitext(name)[1].lower()
            if extension not in SUPPORTED_EXTENSIONS:
                if (skipped is not None and extension in UNSUPPORTED_AUDIO_EXTENSIONS
                        and not exclusions.excludes(f"{rel_dir}/{name}".lstrip("/"))):  # fmt: skip
                    skipped[extension] += 1
                continue
            rel = f"{rel_dir}/{name}".lstrip("/")
            if exclusions.excludes(rel):
                continue
            full = current / name
            try:
                st = full.stat()
                if full.is_symlink() and not is_within(Path(os.path.realpath(full)), real_root):
                    continue
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            yield FoundFile(
                rel,
                full,
                st.st_size,
                datetime.fromtimestamp(st.st_mtime, UTC).replace(microsecond=0),
                os.path.splitext(name)[0] in lyric_stems,
            )


# --- scan requests ---------------------------------------------------------------------------------------


def active_scan(db: Session, root_id: uuid.UUID | None) -> LibraryScan | None:
    condition = (
        LibraryScan.library_root_id.is_(None) if root_id is None else LibraryScan.library_root_id == root_id
    )
    return db.scalar(select(LibraryScan).where(condition, LibraryScan.state.in_(ACTIVE_STATES)))


def normalize_sub_path(db: Session, root_id: uuid.UUID | None, sub_path: str | None) -> str | None:
    """A folder of a root to scan alone, as a clean relative path (``None`` for the whole root). It must stay
    inside the root (checked with :func:`sonara.core.paths.safe_join`) and exist."""
    if sub_path is None:
        return None
    clean = "/".join(part for part in sub_path.strip().replace("\\", "/").split("/") if part not in ("", "."))
    if not clean:
        return None
    if root_id is None:
        raise PathNotAllowed("Choose the library folder the sub-folder belongs to.")
    root = db.get(LibraryRoot, root_id)
    if root is None:
        raise PathNotAllowed("That library folder doesn't exist.")
    from sonara.services.storage import media

    if media.is_remote_root(root):  # a "folder" of a bucket is a prefix with objects under it
        from sonara.services.storage import registry
        from sonara.services.storage.base import InvalidKey, validate_key

        try:
            validate_key(clean)
        except InvalidKey as exc:
            raise PathNotAllowed(f"“{clean}” isn't a folder name.") from exc
        page = registry.adapter_for(db, media.root_location(db, root)).list(f"{clean}/", limit=1)
        if not page.objects:
            raise PathNotAllowed(f"There is no folder “{clean}” in the library “{root.name}”.")
        return clean
    target = safe_join(Path(root.path), clean)
    if not target.is_dir():
        raise PathNotAllowed(f"There is no folder “{clean}” in the library folder “{root.name}”.")
    return clean


class ScanBusy(Conflict):
    """Phase 38: a migration asked to scan a library while an unrelated scan of it (or of every library) is active.
    A migration scan never joins another scan (MX31): the caller asks again once that one has finished."""


def request_scan(
    db: Session,
    *,
    root_id: uuid.UUID | None,
    kind: str,
    trigger: str,
    requested_by: User | None = None,
    enqueue: bool = True,
    sub_path: str | None = None,
    migration_job_id: uuid.UUID | None = None,
) -> tuple[LibraryScan, bool]:
    """Create a queued scan (or return the active one). Returns ``(scan, created)``.

    ``sub_path`` limits the scan to one folder of the root ``root_id`` (validated by :func:`normalize_sub_path`).
    One scan per root runs at a time: while any scan of the root is active, that scan is returned.

    Phase 38: ``migration_job_id`` asks for a migration scan (trigger ``migration``) of one root. It returns the job's
    own active scan of the root, and raises :class:`ScanBusy` while any other scan of the root, or a scan of every
    library, is active (never merged: MX31)."""
    sub_path = normalize_sub_path(db, root_id, sub_path)
    if migration_job_id is not None:
        if root_id is None:
            raise ValueError("a migration scan covers one library")
        trigger = "migration"
        for busy in (active_scan(db, root_id), active_scan(db, None)):
            if (
                busy is not None
                and busy.migration_job_id == migration_job_id
                and busy.library_root_id == root_id
            ):
                return busy, False
            if busy is not None:
                raise ScanBusy("Another scan of this library is running; the migration scans it afterwards.",
                               details={"reason": "scan_busy", "scan_id": str(busy.id)})  # fmt: skip
    existing = active_scan(db, root_id)
    if existing is not None:
        return existing, False
    stmt = (
        insert(LibraryScan)
        .values(
            id=uuid7(),
            library_root_id=root_id,
            kind=kind,
            trigger=trigger,
            requested_by_id=requested_by.id if requested_by else None,
            heartbeat_at=utcnow(),
            sub_path=sub_path,
            migration_job_id=migration_job_id,
        )
        .on_conflict_do_nothing()
        .returning(LibraryScan.id)
    )
    new_id = db.execute(stmt).scalar()
    if new_id is None:  # lost a race with another request
        scan = active_scan(db, root_id)
        assert scan is not None
        if migration_job_id is not None and scan.migration_job_id != migration_job_id:
            raise ScanBusy("Another scan of this library is running; the migration scans it afterwards.",
                           details={"reason": "scan_busy", "scan_id": str(scan.id)})  # fmt: skip
        return scan, False
    scan = db.get(LibraryScan, new_id)
    assert scan is not None
    if enqueue:
        dispatch.enqueue_after_commit(db, "library.scan", queue="default", scan_id=str(scan.id))
    from sonara.services import hooks

    hooks.emit(db, "library.scan_requested", {"scan_id": str(scan.id), "root_id": str(root_id) if root_id else None,
                                               "kind": scan.kind, "sub_path": sub_path})  # fmt: skip
    return scan, True


def cancel_scan(db: Session, scan: LibraryScan) -> None:
    if scan.state in ACTIVE_STATES:
        scan.state = "cancelled"
        scan.finished_at = utcnow()
        scan.message = "Cancelled"
        db.flush()


# --- scan execution -----------------------------------------------------------------------------------------


class _ScanCancelled(Exception):
    pass


class _RootBusy(Exception):
    """A migration scan found another scan holding the library's lock: it goes back to the queue (never skipped)."""


@dataclass(slots=True)
class _Counters:
    seen: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    missing: int = 0
    errors: int = 0
    moved: int = 0
    purged: int = 0  # Phase 40: files left in place by a permanent deletion, never catalogued again


@dataclass(slots=True)
class _Move:
    """A unique pair found by move detection: the row of the file that disappeared and whether the bytes are known to
    be the same (same SHA-256, or same size and modification time), so the content isn't treated as new."""

    audio_file_id: uuid.UUID
    same_bytes: bool


class ScanRunner:
    def __init__(self, scan_id: uuid.UUID, worker_id: str | None = None) -> None:
        self.scan_id = scan_id
        self.worker_id = worker_id or socket.gethostname()
        self.migration_job_id: uuid.UUID | None = (
            None  # Phase 38: a migration's scan (see the module docstring)
        )
        self.counters = _Counters()
        # audio files in formats Sonara doesn't catalogue, per library and extension (whole-library scans only)
        self.skipped: dict[str, Counter[str]] = {}
        self.error_samples: list[dict[str, str]] = []
        self.cache = CatalogCache()
        self._folder_art: dict[Path | str, uuid.UUID | None] = {}
        self._remote: _Remote | None = None  # set while a remote library is scanned
        self._new_audio: list[uuid.UUID] = []  # files added since the last checkpoint (on-import replication)

    # Persistence helpers ---------------------------------------------------------------------------------
    def _checkpoint(self, db: Session, message: str | None = None) -> None:
        values: dict[str, object] = {
            "files_seen": self.counters.seen,
            "files_added": self.counters.added,
            "files_updated": self.counters.updated,
            "files_unchanged": self.counters.unchanged,
            "files_missing": self.counters.missing,
            "files_moved": self.counters.moved,
            "errors": self.counters.errors,
            "error_samples": self.error_samples,
            "skipped_formats": {root: dict(counts) for root, counts in self.skipped.items()},
            "heartbeat_at": utcnow(),
        }
        if message is not None:
            values["message"] = message
        self._after_import(db)
        db.execute(update(LibraryScan).where(LibraryScan.id == self.scan_id).values(**values))
        db.commit()
        state = db.scalar(select(LibraryScan.state).where(LibraryScan.id == self.scan_id))
        if state == "cancelled":
            raise _ScanCancelled

    def _after_import(self, db: Session) -> None:
        """Files this scan added follow ``on_import`` replication rules, like imports do (Phase 34). Batched per
        checkpoint; one cached check while no such rule exists; never stops the scan. Phase 38: never for a migration's
        scan (replication of adopted files waits for an administrator's approval after the job, MD25/MX15)."""
        if not self._new_audio:
            return
        ids, self._new_audio = self._new_audio, []
        if self.migration_job_id is not None:
            return
        from sonara.services.storage import routing as storage_routing

        try:
            with db.begin_nested():
                storage_routing.after_import_many(db, ids)
        except Exception:
            logger.warning(
                "on-import replication of scanned files failed", extra={"files": len(ids)}, exc_info=True
            )

    def _record_error(self, relative: str, error: str) -> None:
        self.counters.errors += 1
        if len(self.error_samples) < MAX_ERROR_SAMPLES:
            self.error_samples.append({"path": relative, "error": error[:300]})

    # Main entry --------------------------------------------------------------------------------------------
    def run(self) -> str:
        session_factory = get_sessionmaker()
        with session_factory() as db:
            claimed = db.execute(
                update(LibraryScan)
                .where(LibraryScan.id == self.scan_id, LibraryScan.state == "queued")
                .values(
                    state="running",
                    started_at=utcnow(),
                    heartbeat_at=utcnow(),
                    worker_id=self.worker_id[:128],
                    attempts=LibraryScan.attempts + 1,
                )
                .returning(
                    LibraryScan.kind,
                    LibraryScan.library_root_id,
                    LibraryScan.sub_path,
                    LibraryScan.migration_job_id,
                )
            ).first()
            db.commit()
            if claimed is None:
                return "skipped"
            kind, root_id, sub_path, migration_job_id = claimed
            self.migration_job_id = migration_job_id
            with self._migration_context(db) as job:
                outcome = self._run_claimed(db, kind, root_id, sub_path)
                if job is not None and outcome != "queued":
                    self._after_migration_scan(db, job)
            return outcome

    def _run_claimed(self, db: Session, kind: str, root_id: uuid.UUID | None, sub_path: str | None) -> str:
        try:
            roots = self._roots(db, root_id)
            for root in roots:
                try:
                    self._scan_root(db, root, full=kind == "full", sub_path=sub_path if root_id else None)
                except RemoteScanFailed as exc:
                    if root_id is not None:
                        raise
                    # one unreachable remote library doesn't stop the scan of the others
                    db.rollback()
                    self._record_error(root.name, str(exc))
                    self._checkpoint(db)
            prune_orphans(db)
            db.execute(
                update(LibraryScan)
                .where(LibraryScan.id == self.scan_id, LibraryScan.state == "running")
                .values(state="completed", finished_at=utcnow())
            )
            if self.counters.added or self.counters.updated or self.counters.missing:
                from sonara.services.discovery.smart import mark_dirty

                mark_dirty(db)
            migration = self.migration_job_id is not None
            # Phase 38: a migration's scan leaves duplicate detection, the wishlist and Collections to the job's end
            # (once for every library it adopts) and sends no notification of its own (the migration's says it all)
            if (self.counters.added or self.counters.updated) and not migration:
                dispatch.enqueue_after_commit(db, "library.duplicates", queue="default")
            if (
                self.counters.added and not migration
            ):  # wishlist entries and playlist slots waiting for new music
                dispatch.enqueue_after_commit(db, "wishlist.reconcile", queue="default")
                from sonara.services.collections.base import any_collections

                if any_collections(db):  # Sonara Collections: the new tracks against missing recordings
                    dispatch.enqueue_after_commit(db, "collections.reconcile", queue="default")
            if (self.counters.added or self.counters.missing or self.counters.errors) and not migration:
                self._notify("Library scan finished", self._summary())
            if self.counters.added or self.counters.missing:
                from sonara.services import events

                users = events.library_users(db)
                if self.counters.added:
                    events.after_commit(db, users, "library.track_added",
                                        {"count": self.counters.added, "scan_id": str(self.scan_id)})  # fmt: skip
                if self.counters.missing:
                    events.after_commit(db, users, "library.track_removed",
                                        {"count": self.counters.missing, "scan_id": str(self.scan_id)})  # fmt: skip
            from sonara.services import hooks

            hooks.emit(db, "library.scan_completed", {"scan_id": str(self.scan_id), "added": self.counters.added,
                                                       "missing": self.counters.missing})  # fmt: skip
            self._checkpoint(db, self._summary())
            return "completed"
        except _ScanCancelled:
            db.rollback()
            return "cancelled"
        except _RootBusy:
            # Phase 38: a migration's scan never skips its library: back to the queue (``reconcile_scans`` sends it
            # again in a few minutes), keeping what it did so far
            db.rollback()
            db.execute(update(LibraryScan).where(LibraryScan.id == self.scan_id).values(
                state="queued", worker_id=None, heartbeat_at=utcnow(),
                message="Waiting for another scan of this library to finish."))  # fmt: skip
            db.commit()
            return "queued"
        except RemoteScanFailed as exc:
            db.rollback()
            db.execute(
                update(LibraryScan)
                .where(LibraryScan.id == self.scan_id)
                .values(state="failed", finished_at=utcnow(), message=str(exc)[:2000])
            )
            if self.migration_job_id is None:  # a migration reports its scans' failures itself
                self._notify("Library scan failed", str(exc)[:500], db=db)
            db.commit()
            return "failed"
        except Exception as exc:
            logger.exception("library scan failed", extra={"scan_id": str(self.scan_id)})
            db.rollback()
            db.execute(
                update(LibraryScan)
                .where(LibraryScan.id == self.scan_id)
                .values(state="failed", finished_at=utcnow(), message=f"{type(exc).__name__}: {exc}"[:2000])
            )
            if self.migration_job_id is None:
                self._notify("Library scan failed", f"{type(exc).__name__}: {exc}"[:500], db=db)
            db.commit()
            return "failed"

    @contextlib.contextmanager
    def _migration_context(self, db: Session) -> Iterator[Any]:
        """Phase 38: run a migration's scan inside the job's migration context (decisions §9: hook deliveries such as
        ``track.discovered``, ``artist.added`` and ``album.added`` follow the job's automation policy). Yields the job
        (None for every other scan, or when the job was deleted)."""
        if self.migration_job_id is None:
            yield None
            return
        from sonara.models import MigrationJob
        from sonara.services.migrate import context as migration_context

        job = db.get(MigrationJob, self.migration_job_id)
        if job is None:
            yield None
            return
        with migration_context.inside(job):
            yield job

    def _after_migration_scan(self, db: Session, job: Any) -> None:
        """Phase 38: what the scan held back goes into the job's counters, and a job waiting for its scans is woken
        (never fails the scan)."""
        from sonara.models import MigrationJob
        from sonara.services.migrate import context as migration_context
        from sonara.services.migrate import engine

        try:
            locked = db.scalar(select(MigrationJob).where(MigrationJob.id == job.id).with_for_update())
            if locked is None:
                db.rollback()
                return
            ctx = migration_context.active()
            if ctx is not None and ctx.job_id == locked.id:
                migration_context.flush(locked, ctx)
            if locked.state == "waiting" and locked.waiting_for == "resources":
                engine.wake(db, locked)
            db.commit()
        except Exception:
            db.rollback()
            logger.warning("could not wake the migration after its scan", extra={"scan_id": str(self.scan_id)},
                           exc_info=True)  # fmt: skip

    def _notify(self, title: str, body: str, *, db: Session | None = None) -> None:
        """Tell everyone who can scan (in its own transaction unless ``db`` is given)."""
        from sonara.db.session import session_scope
        from sonara.services import notifications

        try:
            if db is not None:
                notifications.notify_permission(db, "library.scan", "library", title, body,
                                                data={"scan_id": str(self.scan_id)})  # fmt: skip
                return
            with session_scope() as own:
                notifications.notify_permission(own, "library.scan", "library", title, body,
                                                data={"scan_id": str(self.scan_id)})  # fmt: skip
        except Exception:
            logger.warning("could not send the scan notification", exc_info=True)

    def _summary(self) -> str:
        c = self.counters
        moved = f"{c.moved} moved, " if c.moved else ""
        return (
            f"{c.seen} files: {c.added} added, {c.updated} updated, {moved}{c.unchanged} unchanged, "
            f"{c.missing} missing, {c.errors} errors"
        )

    def _roots(self, db: Session, root_id: uuid.UUID | None) -> list[LibraryRoot]:
        stmt = select(LibraryRoot).where(LibraryRoot.enabled.is_(True)).order_by(LibraryRoot.name)
        if root_id is not None:
            stmt = select(LibraryRoot).where(LibraryRoot.id == root_id)
        return list(db.scalars(stmt))

    def _scan_root(self, db: Session, root: LibraryRoot, *, full: bool, sub_path: str | None = None) -> None:
        from sonara.services.storage import media

        if media.is_remote_root(root):
            location = _remote_location(db, root)
            waiting = _remote_scan_waits(db, location)
            if waiting is not None:  # nothing is read, so nothing is marked missing
                self._record_error(root.name, waiting)
                self._checkpoint(db)
                return
            self._locked(
                db, root, lambda: self._scan_remote_locked(db, root, location, full=full, sub_path=sub_path)
            )
            return
        root_path = Path(root.path)
        if not root_path.is_dir():
            self._record_error(root.path, "library folder is not available (unmounted or removed)")
            self._checkpoint(db)
            return
        if sub_path:
            try:
                folder: Path | None = safe_join(root_path, sub_path)
            except PathNotAllowed:
                folder = None
            if folder is None or not folder.is_dir():
                self._record_error(
                    sub_path, "the folder to scan is not in the library folder (moved or removed)"
                )
                self._checkpoint(db)
                return
        self._locked(
            db, root, lambda: self._scan_root_locked(db, root, root_path, full=full, sub_path=sub_path)
        )

    def _locked(self, db: Session, root: LibraryRoot, scan: Callable[[], None]) -> None:
        """Serialize scans of the same root across workers with an advisory lock held on its own connection."""
        lock_key = zlib.crc32(root.id.bytes) & 0x7FFFFFFF
        with get_engine().connect() as lock_conn:
            if not lock_conn.execute(text("SELECT pg_try_advisory_lock(42, :k)"), {"k": lock_key}).scalar():
                if self.migration_job_id is not None:
                    raise _RootBusy
                self._record_error(root.path, "another scan of this library is already running")
                return
            try:
                scan()
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(42, :k)"), {"k": lock_key})
                lock_conn.commit()

    def _start(
        self, db: Session, root: LibraryRoot, sub_path: str | None
    ) -> tuple[Exclusions, dict[str, Any]]:
        """Mark the root's scan as started and load the exclusions and the catalog's files of the root."""
        root_id = root.id
        if not sub_path:  # a folder's scan doesn't count as a scan of the whole root
            db.execute(
                update(LibraryRoot).where(LibraryRoot.id == root_id).values(last_scan_started_at=utcnow())
            )
            db.commit()
        settings = get_group(db, "library", LibrarySettings)
        exclusions = Exclusions.from_globs([*settings.excluded_patterns, *(root.excluded_patterns or [])])

        # Files whose track has no recorded tags yet (scanned before Phase 6) are re-read once.
        has_source = (
            select(TrackSource.track_id)
            .where(TrackSource.track_id == AudioFile.track_id, TrackSource.source == "embedded")
            .exists()
        )
        # Lyrics from tags or a sidecar that aren't stored yet (files scanned before Phase 8, or a .lrc added
        # later) also get the file re-read; once stored, unchanged files are skipped again.
        lyrics_known = select(TrackLyrics.track_id).where(TrackLyrics.track_id == AudioFile.track_id).exists()
        lyrics_settled = (
            select(TrackLyrics.track_id)
            .where(
                TrackLyrics.track_id == AudioFile.track_id,
                TrackLyrics.status == "found",
                or_(TrackLyrics.source != "lrclib", TrackLyrics.synced_lrc.is_not(None)),
            )
            .exists()
        )
        existing = {
            row.relative_path: row
            for row in db.execute(
                select(
                    AudioFile.id,
                    AudioFile.relative_path,
                    AudioFile.size_bytes,
                    AudioFile.mtime,
                    AudioFile.object_etag,
                    AudioFile.status,
                    AudioFile.track_id,
                    has_source.label("has_source"),
                    AudioFile.has_embedded_lyrics,
                    lyrics_known.label("lyrics_known"),
                    lyrics_settled.label("lyrics_settled"),
                ).where(
                    AudioFile.library_root_id == root_id,
                    AudioFile.relative_path.startswith(f"{sub_path}/", autoescape=True)
                    if sub_path
                    else true(),
                )
            )
        }
        return exclusions, existing

    def _scan_root_locked(self, db: Session, root: LibraryRoot, root_path: Path, *, full: bool,
                          sub_path: str | None = None) -> None:  # fmt: skip
        root_id = root.id
        exclusions, existing = self._start(db, root, sub_path)
        # Sonara Storage: files recorded as extra copies of other files on this root's location (a migration's
        # original, a replica) are never indexed as new files.
        known_copies = set(db.scalars(select(MediaAssetLocation.object_key).where(
            MediaAssetLocation.location_id == root.storage_location_id, MediaAssetLocation.state != "deleted")))  # fmt: skip
        seen: set[str] = set()
        since_commit = 0
        folder = safe_join(root_path, sub_path) if sub_path else None
        skipped = self.skipped.setdefault(str(root_id), Counter()) if folder is None else None
        movable = self._movable_sizes(db, root_id, existing, sub_path)
        purged = deletions.purged_files(db, root_id)
        arrivals: list[
            FoundFile
        ] = []  # new files that might be moved ones (Phase 38), settled after the walk
        for found in walk_root(root_path, exclusions, folder, skipped=skipped):
            if found.relative in known_copies and found.relative not in existing:
                continue
            seen.add(found.relative)
            self.counters.seen += 1
            prior: Any = existing.get(found.relative)
            if (
                prior is None
                and found.relative in purged
                and deletions.is_purged(found, purged[found.relative])
            ):
                self.counters.purged += (
                    1  # Phase 40: someone permanently deleted it; it stays out of the catalog
                )
                continue
            if prior is None and found.size in movable:
                arrivals.append(found)
                continue
            if prior is not None and prior.status in HELD_STATUSES:
                # Phase 36: an asset Sonara Quality replaced is never catalogued again (neither as present nor as
                # a new file) while its row holds the path; Phase 40: nor is one held by the recycle bin
                self.counters.unchanged += 1
            elif (
                prior is not None
                and not full
                and prior.status == "present"
                and prior.size_bytes == found.size
                and prior.mtime == found.mtime
                and prior.has_source
                and (prior.lyrics_known or not prior.has_embedded_lyrics)
                and (prior.lyrics_settled or not found.sidecar)
            ):
                self.counters.unchanged += 1
            else:
                self._process(db, root_id, found, prior.id if prior is not None else None)
            since_commit += 1
            if since_commit >= COMMIT_EVERY:
                self._checkpoint(db)
                since_commit = 0

        self._settle_arrivals(db, root, existing, seen, arrivals, sub_path)
        self._finish(db, root, existing, seen, sub_path,
                     empty="library folder is empty; not marking files missing (is it mounted?)")  # fmt: skip

    def _movable_sizes(self, db: Session, root_id: uuid.UUID, existing: dict[str, Any],
                       sub_path: str | None) -> set[int]:  # fmt: skip
        """Phase 38: sizes of catalogued files of the root that could turn out to have moved (with a track, present or
        missing; for a folder's scan, missing files elsewhere in the root too). A new file of another size is new."""
        sizes = {int(row.size_bytes) for row in existing.values()
                 if row.track_id is not None and row.status in ("present", "missing")}  # fmt: skip
        if sub_path:
            sizes.update(int(size) for size in db.scalars(select(AudioFile.size_bytes).distinct().where(
                AudioFile.library_root_id == root_id, AudioFile.status == "missing", AudioFile.track_id.isnot(None),
                ~AudioFile.relative_path.startswith(f"{sub_path}/", autoescape=True))))  # fmt: skip
        return sizes

    def _settle_arrivals(self, db: Session, root: LibraryRoot, existing: dict[str, Any], seen: set[str],
                         arrivals: list[Any], sub_path: str | None) -> None:  # fmt: skip
        """Phase 38 (MD7): new files whose size matches a file that disappeared in this walk (or was missing already)
        are paired with it when the pair is unique and certain (``catalog.pair_moves``): the old row follows the file
        to its new path. Every other new file is catalogued as new, as before."""
        if not arrivals:
            return
        sizes = {item.size for item in arrivals}
        gone_ids = [row.id for rel, row in existing.items()
                    if rel not in seen and row.track_id is not None and row.status in ("present", "missing")
                    and int(row.size_bytes) in sizes]  # fmt: skip
        if sub_path:
            gone_ids += list(db.scalars(select(AudioFile.id).where(
                AudioFile.library_root_id == root.id, AudioFile.status == "missing", AudioFile.track_id.isnot(None),
                AudioFile.size_bytes.in_(sorted(sizes)),
                ~AudioFile.relative_path.startswith(f"{sub_path}/", autoescape=True))))  # fmt: skip
        facts = move_facts(db, gone_ids) if gone_ids else []
        candidate_sizes = {f.size_bytes for f in facts}
        metas: dict[str, AudioMetadata | None] = {}
        candidates: list[Arrival] = []
        for item in arrivals:
            if item.size not in candidate_sizes:
                continue
            metas[item.relative] = self._read_for_move(item)
            checksum = None
            if isinstance(item, FoundFile):
                from sonara.services.analysis.fingerprint import file_checksum

                checksum = lambda path=item.path: file_checksum(path)  # noqa: E731
            candidates.append(
                Arrival(key=item.relative, size=item.size, meta=metas[item.relative], checksum=checksum)
            )
        pairs = pair_moves(facts, candidates) if candidates else {}
        digests = {a.key: a.known_digest for a in candidates}
        since_commit = 0
        for item in arrivals:
            old: MoveFacts | None = pairs.get(item.relative)
            move = None
            if old is not None and metas.get(item.relative) is None:
                old = None  # recognized by its checksum but unreadable now: catalogued as new, as before
            if old is not None:
                same = (old.content_hash is not None and digests.get(item.relative) == old.content_hash) or (
                    old.mtime == item.mtime
                )
                move = _Move(old.audio_file_id, same)
                seen.add(old.relative_path)
            meta = metas.get(item.relative)
            if isinstance(item, RemoteObject):
                from sonara.services.storage import background

                with background.transfer("metadata"):
                    self._process(db, root.id, item, old.audio_file_id if old else None, meta=meta, move=move)
            else:
                self._process(db, root.id, item, old.audio_file_id if old else None, meta=meta, move=move)
            since_commit += 1
            if since_commit >= COMMIT_EVERY:
                self._checkpoint(db)
                since_commit = 0

    def _read_for_move(self, item: Any) -> AudioMetadata | None:
        """Tags of a possibly moved file (None when it can't be read now: then it's catalogued as new, and the read
        error is recorded as usual)."""
        from sonara.services.storage.base import StorageError as _StorageError

        try:
            if isinstance(item, RemoteObject):
                from sonara.services.storage import background

                with background.transfer("metadata"):
                    return self._read_remote(item)
            return read_metadata(item.path)
        except (AudioUnavailable, UnreadableAudio, _StorageError, OSError):
            return None

    def _finish(self, db: Session, root: LibraryRoot, existing: dict[str, Any], seen: set[str],
                sub_path: str | None, *, empty: str) -> None:  # fmt: skip
        """Mark what a complete walk or listing didn't find as missing (never when it found nothing at all while
        the catalog has files there: an unmounted drive or an empty listing), then record the scan's end."""
        # retired assets (Phase 36) and files held by the recycle bin (Phase 40) aren't at their path any more by
        # design: never "gone"
        gone = [
            row
            for rel, row in existing.items()
            if rel not in seen and row.status != "missing" and row.status not in HELD_STATUSES
        ]
        if not seen and gone:
            # An empty root that used to hold files is almost always an unmounted drive.
            self._record_error(root.path if not root.path.startswith("storage://") else root.name, empty)
        elif gone:
            self.counters.missing += _mark_missing(db, root.id, [row.id for row in gone])
        if not sub_path:
            db.execute(
                update(LibraryRoot).where(LibraryRoot.id == root.id).values(last_scan_completed_at=utcnow())
            )
        self._checkpoint(db)

    def _scan_remote_locked(self, db: Session, root: LibraryRoot, location: StorageLocation, *, full: bool,
                            sub_path: str | None = None) -> None:  # fmt: skip
        """A remote library: one complete paged listing (sorted into audio, sidecars, folder images and known
        copies), then only new or changed objects are read. A provider failure stops this library's scan before
        anything is marked missing."""
        from sonara.services.storage import background, media

        exclusions, existing = self._start(db, root, sub_path)
        adapter = media.scan_adapter(db, location)

        def heartbeat(pages: int) -> None:
            if pages % 20 == 0:
                self._checkpoint(db)

        with background.transfer("scanning"):
            listing = list_remote(adapter, exclusions, prefix=f"{sub_path}/" if sub_path else "",
                                  known=_known_copy_keys(db, location.id), on_page=heartbeat,
                                  skipped=None if sub_path else self.skipped.setdefault(str(root.id), Counter()))  # fmt: skip
        self._remote = _Remote(location=location, adapter=adapter, images=listing.images, listed=True)
        try:
            seen: set[str] = set()
            since_commit = 0
            movable = self._movable_sizes(db, root.id, existing, sub_path)
            purged = deletions.purged_files(db, root.id)
            arrivals: list[RemoteObject] = []  # new objects that might be moved ones (Phase 38)
            for obj in listing.audio:
                seen.add(obj.relative)
                self.counters.seen += 1
                prior: Any = existing.get(obj.relative)
                if (
                    prior is None
                    and obj.relative in purged
                    and deletions.is_purged(obj, purged[obj.relative])
                ):
                    self.counters.purged += 1  # Phase 40: permanently deleted; stays out of the catalog
                    continue
                if prior is None and obj.size in movable and not obj.archived:
                    arrivals.append(obj)
                    continue
                if prior is not None and prior.status in HELD_STATUSES:
                    # Phase 36: a replaced asset is never catalogued again; Phase 40: nor one held by the recycle bin
                    self.counters.unchanged += 1
                elif (
                    prior is not None
                    and not full
                    and prior.status == "present"
                    and prior.size_bytes == obj.size
                    and prior.mtime == obj.mtime
                    and (prior.object_etag is None or obj.etag is None or prior.object_etag == obj.etag)
                    and prior.has_source
                    and (prior.lyrics_known or not prior.has_embedded_lyrics)
                    and (prior.lyrics_settled or obj.sidecar is None)
                ):
                    self.counters.unchanged += 1
                elif obj.archived:
                    # an object in archive storage can't be read until it's restored; keep what's known
                    self._record_error(
                        obj.relative, "in archive storage: its tags are read once it's restored"
                    )
                else:
                    with background.transfer("metadata"):  # tags read from the object
                        self._process(db, root.id, obj, prior.id if prior is not None else None)
                since_commit += 1
                if since_commit >= COMMIT_EVERY:
                    self._checkpoint(db)
                    since_commit = 0
            if listing.known_copies:
                _touch_copies(db, location.id, listing.known_copies)
            self._settle_arrivals(db, root, existing, seen, arrivals, sub_path)
            self._finish(db, root, existing, seen, sub_path,
                         empty="the library's storage listing is empty; not marking files missing")  # fmt: skip
        finally:
            self._remote = None

    def _remote_folder_artwork(self, db: Session, obj: RemoteObject) -> uuid.UUID | None:
        """The cover image found next to a remote object (in the listing, or one listing of its folder), read
        whole when it's small enough."""
        remote = self._remote
        assert remote is not None
        directory = obj.directory
        cache_key = f"remote:{directory}"
        if cache_key in self._folder_art:
            return self._folder_art[cache_key]
        if directory not in remote.images and not remote.listed:
            best: tuple[int, str, int] | None = None
            page = remote.adapter.list(f"{directory}/" if directory else "", limit=1000, delimiter="/")
            for item in page.objects:
                rank = _image_rank(item.key.rpartition("/")[2])
                if rank is not None and (best is None or rank < best[0]):
                    best = (rank, item.key, item.size)
            remote.images[directory] = (best[1], best[2]) if best else None
        image = remote.images.get(directory)
        art_id = None
        if image is not None and 0 < image[1] <= artwork_service.MAX_IMAGE_BYTES:
            try:
                data = remote.adapter.read_range(image[0], 0, image[1] - 1)
                art_id = artwork_service.store_image(db, data, source="folder").id
            except (artwork_service.InvalidImage, StorageError) as exc:
                logger.info("ignoring folder artwork", extra={"path": image[0], "reason": str(exc)})
        self._folder_art[cache_key] = art_id
        return art_id

    def _read_remote(self, obj: RemoteObject) -> AudioMetadata:
        """Tags of a remote object from ranged reads (a few blocks); FFprobe on a temporary URL, or on a staged copy,
        only when mutagen can't read it. The ``.lrc`` sidecar from the listing comes along."""
        from sonara.services.storage.rangeio import RangeReader

        remote = self._remote
        assert remote is not None
        reader = RangeReader(remote.adapter, obj.relative, size=obj.size)
        with io.BufferedReader(reader, buffer_size=reader.block_size) as fh:
            meta = read_metadata_from(fh, name=PurePosixPath(obj.relative).name,
                                      probe=lambda m: self._probe_remote(obj, m))  # fmt: skip
        meta.sidecar_lrc = ""  # nothing next to it unless the listing found one (no requests to look)
        if obj.sidecar is not None and 0 < obj.sidecar[1] <= lyrics_service.SIDECAR_MAX_BYTES:
            try:
                data = remote.adapter.read_range(obj.sidecar[0], 0, obj.sidecar[1] - 1)
                meta.sidecar_lrc = lyrics_service.decode_sidecar(data) or ""
            except StorageError as exc:
                logger.info("lyrics sidecar not read", extra={"path": obj.sidecar[0], "reason": exc.code})
        return meta

    def _probe_remote(self, obj: RemoteObject, meta: AudioMetadata) -> bool:
        """FFprobe for an object mutagen couldn't read: on a temporary URL when the provider makes them (never
        logged), otherwise on a copy staged for the moment."""
        from sonara.services.storage import config as storage_config
        from sonara.services.storage.base import Capability

        remote = self._remote
        assert remote is not None
        if shutil.which("ffprobe") is None:
            return False
        if remote.adapter.supports(Capability.PRESIGNED_URLS):
            try:
                url = remote.adapter.presign(obj.relative, expires_s=300)
            except StorageError:
                url = None
            if url is not None:
                return ffprobe_into(url, meta)
        workdir = storage_config.staging_dir() / uuid.uuid4().hex
        try:
            target = workdir / (PurePosixPath(obj.relative).name[-100:] or "audio")
            workdir.mkdir(parents=True, exist_ok=True)
            stream = remote.adapter.open(obj.relative)
            try:
                with target.open("wb") as out:
                    for chunk in stream:
                        out.write(chunk)
            finally:
                stream.close()
            return ffprobe_into(target, meta)
        except (StorageError, OSError):
            return False
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _folder_artwork(self, db: Session, found: FoundFile) -> uuid.UUID | None:
        directory = found.path.parent
        if directory in self._folder_art:
            return self._folder_art[directory]
        art_id = None
        image_path = artwork_service.find_folder_image(directory)
        if image_path is not None:
            try:
                data = (
                    image_path.read_bytes()
                    if image_path.stat().st_size <= artwork_service.MAX_IMAGE_BYTES
                    else b""
                )
                art_id = artwork_service.store_image(db, data, source="folder").id
            except (artwork_service.InvalidImage, OSError) as exc:
                logger.info("ignoring folder artwork", extra={"path": str(image_path), "reason": str(exc)})
        self._folder_art[directory] = art_id
        return art_id

    def _process(
        self,
        db: Session,
        root_id: uuid.UUID,
        found: FoundFile | RemoteObject,
        audio_file_id: uuid.UUID | None,
        *,
        meta: AudioMetadata | None = None,
        move: _Move | None = None,
    ) -> None:
        """Catalogue one new or changed file (``meta``: its tags when already read). Phase 38: ``move`` re-points the
        row of a file that moved (``audio_file_id``) to ``found``'s path, keeping its track and everything on it."""
        from sonara.services.storage.base import ObjectNotFound, ProviderUnavailable

        remote = isinstance(found, RemoteObject)
        try:
            if meta is None:
                meta = (
                    self._read_remote(found) if isinstance(found, RemoteObject) else read_metadata(found.path)
                )
        except AudioUnavailable as exc:
            # the storage didn't answer (QM6): not the file's fault, so the row stays as it was
            self._record_error(found.relative, f"the file couldn't be read right now ({exc.strerror or exc})")
            return
        except UnreadableAudio as exc:
            self._record_error(found.relative, str(exc))
            self._upsert_unreadable(db, root_id, found, None if move is not None else audio_file_id, str(exc))
            return
        except ObjectNotFound:
            self._record_error(found.relative, "the object disappeared while the library was scanned")
            return
        except (
            ProviderUnavailable
        ) as exc:  # the provider went away mid-scan: stop before anything is marked missing
            raise RemoteScanFailed(f"The library's storage stopped answering during the scan: {exc.message} "
                                   "Nothing was marked missing.") from exc  # fmt: skip
        except (
            StorageError
        ) as exc:  # e.g. access refused for this object: not the file's fault, so not "unreadable"
            self._record_error(found.relative, exc.message)
            return

        art_id: uuid.UUID | None = None
        if meta.picture is not None:
            try:
                art_id = artwork_service.store_image(db, meta.picture.data, source="embedded").id
            except artwork_service.InvalidImage as exc:
                logger.info("ignoring embedded artwork", extra={"path": found.relative, "reason": str(exc)})
        if art_id is None:
            try:
                art_id = (
                    self._remote_folder_artwork(db, found)
                    if isinstance(found, RemoteObject)
                    else self._folder_artwork(db, found)
                )
            except StorageError as exc:
                logger.info("folder artwork not read", extra={"path": found.relative, "reason": exc.code})

        try:
            with db.begin_nested():
                audio = db.get(AudioFile, audio_file_id) if audio_file_id else None
                created = audio is None
                if audio is None:
                    audio = AudioFile(library_root_id=root_id, relative_path=found.relative)
                    db.add(audio)
                elif move is not None:  # Phase 38: the same file at its new path
                    audio.relative_path = found.relative
                    if move.same_bytes:
                        audio.mtime = found.mtime
                    if remote:
                        from sonara.services.storage import cache

                        cache.invalidate(db, "audio", audio.id)
                changed = created or _content_changed(audio, found)
                if not created and (audio.size_bytes != found.size or audio.mtime != found.mtime):
                    audio.content_hash = None  # recomputed with the next fingerprint
                audio.size_bytes = found.size
                audio.mtime = found.mtime
                if isinstance(found, RemoteObject):
                    if not created:
                        _forget_cached_if_changed(db, audio, found)
                    audio.object_etag, audio.object_version = found.etag, found.version
                if changed:
                    _new_content(audio)
                audio.codec = meta.codec[:24]
                audio.container = meta.container[:24]
                audio.bitrate_kbps = meta.bitrate_kbps
                audio.sample_rate_hz = meta.sample_rate_hz
                audio.bit_depth = meta.bit_depth
                audio.channels = meta.channels
                audio.duration_ms = meta.duration_ms
                _technical_extras(audio, meta, changed=changed)
                audio.replaygain_track_db = meta.replaygain_track_db
                audio.replaygain_album_db = meta.replaygain_album_db
                audio.replaygain_track_peak = meta.replaygain_track_peak
                audio.has_embedded_lyrics = meta.has_lyrics
                audio.status = "present"
                audio.status_detail = None
                audio.missing_since = None
                if art_id is not None or not artwork_service.is_fallback(db, audio.artwork_id):
                    audio.artwork_id = (
                        art_id  # a video thumbnail standing in stays until the file has a cover
                    )
                audio.tags_raw = meta.raw
                audio.scanned_at = utcnow()
                db.flush()
                filename = PurePosixPath(found.relative).name if remote else found.path.name  # type: ignore[union-attr]
                apply_metadata(db, audio, meta, filename=filename, artwork_id=art_id, cache=self.cache)
        except IntegrityError as exc:
            self.cache = CatalogCache()  # cached ids may belong to rolled-back rows
            self._record_error(found.relative, f"database conflict: {exc.orig}")
            return
        if created:
            self.counters.added += 1
            self._new_audio.append(audio.id)
        elif move is not None:
            self.counters.moved += 1
            logger.info("file moved", extra={"audio_file_id": str(audio.id), "file": found.relative[:300]})
        else:
            self.counters.updated += 1

    def _upsert_unreadable(
        self,
        db: Session,
        root_id: uuid.UUID,
        found: FoundFile | RemoteObject,
        audio_file_id: uuid.UUID | None,
        error: str,
    ) -> None:
        audio = db.get(AudioFile, audio_file_id) if audio_file_id else None
        if audio is None:
            audio = AudioFile(
                library_root_id=root_id, relative_path=found.relative, codec="unknown", container="unknown"
            )
            db.add(audio)
        changed = audio_file_id is None or _content_changed(audio, found)
        audio.size_bytes = found.size
        audio.mtime = found.mtime
        if isinstance(found, RemoteObject):
            if audio_file_id is not None:
                _forget_cached_if_changed(db, audio, found)
            audio.object_etag, audio.object_version = found.etag, found.version
        if changed:
            _new_content(audio)
        audio.status = "unreadable"
        audio.status_detail = error[:500]
        audio.scanned_at = utcnow()
        db.flush()
        if audio.track_id:
            refresh_availability(db, [audio.track_id])


def run_scan(scan_id: uuid.UUID, worker_id: str | None = None) -> str:
    return ScanRunner(scan_id, worker_id).run()


# --- remote libraries (Phase 31) ------------------------------------------------------------------------------------
#
# A library on a remote storage location (``path`` = ``storage://<location id>``) is scanned from a paged listing of
# its bucket and prefix instead of a folder walk. Change detection compares (size, ETag, modification time) with the
# catalog, so an incremental scan reads nothing for unchanged objects; tags come from a few ranged reads through a
# ``RangeReader``; ``.lrc`` sidecars and folder images are found in the same listing. Objects registered as copies
# of another file (``media_asset_locations``) are known copies, never new files. Nothing is marked missing unless the
# listing completed, and never when it came back empty while the catalog has files there.


class RemoteScanFailed(Exception):
    """A remote library couldn't be listed or read completely (the provider is unavailable, access was refused, the
    location is disabled): the scan stops for that library and nothing is marked missing. The message is safe to
    show."""


@dataclass(frozen=True, slots=True)
class RemoteObject:
    relative: str
    size: int
    mtime: datetime
    etag: str | None = None
    version: str | None = None
    archived: bool = False
    sidecar: tuple[str, int] | None = None  # the "<name>.lrc" object next to it: (key, size)

    @property
    def directory(self) -> str:
        return self.relative.rpartition("/")[0]


@dataclass(slots=True)
class RemoteListing:
    audio: list[RemoteObject]
    known_copies: list[str]
    images: dict[str, tuple[str, int] | None]  # directory -> its cover image (key, size)


@dataclass(slots=True)
class _Remote:
    """What processing a remote library's objects needs (set while a remote library is scanned)."""

    location: StorageLocation
    adapter: StorageAdapter
    images: dict[str, tuple[str, int] | None]
    listed: bool  # images holds every directory (a full listing); otherwise directories are listed on demand


def _remote_mtime(value: datetime) -> datetime:
    return (
        value.astimezone(UTC).replace(microsecond=0)
        if value.tzinfo
        else value.replace(tzinfo=UTC, microsecond=0)
    )


def _dir_excluded(exclusions: Exclusions, directory: str, cache: dict[str, bool]) -> bool:
    """Whether a directory (or one of its parents) is excluded, the way the folder walk prunes directories."""
    if not directory:
        return False
    if directory in cache:
        return cache[directory]
    parent = directory.rpartition("/")[0]
    excluded = _dir_excluded(exclusions, parent, cache) or exclusions.excludes(directory, is_dir=True)
    cache[directory] = excluded
    return excluded


def _image_rank(name: str) -> int | None:
    lower = name.lower()
    for i, stem in enumerate(artwork_service.FOLDER_IMAGE_NAMES):
        for j, ext in enumerate(artwork_service.FOLDER_IMAGE_EXTS):
            if lower == stem + ext:
                return i * len(artwork_service.FOLDER_IMAGE_EXTS) + j
    return None


def list_remote(
    adapter: StorageAdapter,
    exclusions: Exclusions,
    *,
    prefix: str = "",
    known: frozenset[str] = frozenset(),
    on_page: Callable[[int], None] | None = None,
    skipped: Counter[str] | None = None,
) -> RemoteListing:
    """List a remote library completely (every page) and sort what's there: audio objects (supported extensions, not
    excluded), keys of known copies, ``.lrc`` sidecars and folder images. Raises :class:`RemoteScanFailed` when any
    page can't be listed: a partial listing is never used to mark files missing. ``skipped`` counts audio objects in
    formats Sonara doesn't catalogue, per extension (Phase 36)."""
    audio: list[ObjectInfo] = []
    copies: list[str] = []
    sidecars: dict[tuple[str, str], tuple[str, int]] = {}
    images: dict[str, tuple[int, str, int]] = {}
    excluded_dirs: dict[str, bool] = {}
    cursor: str | None = None
    pages = 0
    while True:
        try:
            page = adapter.list(prefix, cursor=cursor, limit=1000)
        except StorageError as exc:
            raise RemoteScanFailed(f"The library's storage couldn't be listed: {exc.message} Nothing was marked "
                                   "missing.") from exc  # fmt: skip
        pages += 1
        for obj in page.objects:
            key = obj.key
            if key.startswith(TEST_PREFIX) or key.endswith("/") or key.startswith(f"{TRASH_DIR}/"):
                continue
            if key in known:
                copies.append(key)
                continue
            directory, _, name = key.rpartition("/")
            if _dir_excluded(exclusions, directory, excluded_dirs):
                continue
            stem, ext = os.path.splitext(name)
            ext = ext.lower()
            if ext == ".lrc":
                current = sidecars.get((directory, stem))
                if current is None or name.endswith(
                    ".lrc"
                ):  # prefer ".lrc" over ".LRC", as the folder scan reads
                    sidecars[(directory, stem)] = (key, obj.size)
                continue
            rank = _image_rank(name)
            if rank is not None:
                if directory not in images or rank < images[directory][0]:
                    images[directory] = (rank, key, obj.size)
                continue
            if ext not in SUPPORTED_EXTENSIONS or exclusions.excludes(key):
                if (
                    skipped is not None
                    and ext in UNSUPPORTED_AUDIO_EXTENSIONS
                    and not exclusions.excludes(key)
                ):
                    skipped[ext] += 1
                continue
            audio.append(obj)
        if on_page is not None:
            on_page(pages)
        cursor = page.cursor
        if not cursor:
            break
    found = [
        RemoteObject(relative=o.key, size=o.size, mtime=_remote_mtime(o.last_modified), etag=o.etag,
                     version=o.version, archived=o.archived,
                     sidecar=sidecars.get((o.key.rpartition("/")[0], os.path.splitext(o.key.rpartition("/")[2])[0])))
        for o in audio
    ]  # fmt: skip
    found.sort(key=lambda o: o.relative)
    return RemoteListing(audio=found, known_copies=copies,
                         images={d: (k, s) for d, (_r, k, s) in images.items()})  # fmt: skip


def _known_copy_keys(db: Session, location_id: uuid.UUID) -> frozenset[str]:
    return frozenset(
        db.scalars(
            select(MediaAssetLocation.object_key).where(
                MediaAssetLocation.location_id == location_id, MediaAssetLocation.state != "deleted"
            )
        )
    )


def _touch_copies(db: Session, location_id: uuid.UUID, keys: list[str]) -> None:
    now = utcnow()
    for start in range(0, len(keys), 500):
        db.execute(
            update(MediaAssetLocation)
            .where(MediaAssetLocation.location_id == location_id, MediaAssetLocation.state != "deleted",
                   MediaAssetLocation.object_key.in_(keys[start : start + 500]))
            .values(last_seen_at=now)
            .execution_options(synchronize_session=False)
        )  # fmt: skip


def _remote_scan_waits(db: Session, location: StorageLocation) -> str | None:
    """Why a remote library's scan waits (Phase 34): a cost or traffic restriction on background work there
    (``costs.background_allowed``, as the location's settings say), or the background transfer manager (scanning
    paused, outside its window, or remote streams active). None: it may run."""
    from sonara.services.storage import background, costs

    if not costs.background_allowed(db, location):
        reason = location.restricted_reason or "a cost or traffic limit was reached"
        return (
            f"Scanning “{location.name}” waits: background work there is restricted ({reason.rstrip('.')})."
        )
    waiting = background.blocked_reason(db, "scanning")
    if waiting is not None:
        return f"Scanning “{location.name}” waits: {waiting.removeprefix(background.WAIT_PREFIX)}"
    return None


def _remote_location(db: Session, root: LibraryRoot) -> StorageLocation:
    from sonara.services.storage import media

    location = media.root_location(db, root)
    if not location.enabled:
        raise RemoteScanFailed(f"The storage location “{location.name}” is disabled, so the library “{root.name}” "
                               "can't be scanned. Nothing was marked missing.")  # fmt: skip
    return location


def scan_object(db: Session, root_id: uuid.UUID, key: str, *, force: bool = False) -> str:
    """Bring one object of a remote library up to date (provider event notifications, ``library.scan_object``).

    Returns ``added``, ``updated``, ``unchanged``, ``unreadable``, ``missing`` (the object is gone, confirmed by a
    HEAD request that answered "not found"), ``ignored`` (not audio, excluded, a known copy, or not a remote
    library) or ``unavailable`` (the location is disabled). A ``.lrc`` sidecar re-reads the audio next to it.
    Provider errors are raised (the task retries later); they never mark anything missing. The caller commits."""
    from sonara.services.storage import media
    from sonara.services.storage.base import InvalidKey, ObjectNotFound, validate_key

    root = db.get(LibraryRoot, root_id)
    if root is None or not root.enabled or not media.is_remote_root(root):
        return "ignored"
    try:
        key = validate_key(key)
    except InvalidKey:
        return "ignored"
    if key.startswith(TEST_PREFIX) or key.startswith(f"{TRASH_DIR}/"):
        return "ignored"
    location = media.root_location(db, root)
    if not location.enabled:
        return "unavailable"
    settings = get_group(db, "library", LibrarySettings)
    exclusions = Exclusions.from_globs([*settings.excluded_patterns, *(root.excluded_patterns or [])])
    directory, _, name = key.rpartition("/")
    if _dir_excluded(exclusions, directory, {}):
        return "ignored"
    stem, ext = os.path.splitext(name)
    if ext.lower() == ".lrc":  # a sidecar arrived, changed or went: read the audio next to it again
        prefix = f"{directory}/{stem}." if directory else f"{stem}."
        rows = db.scalars(select(AudioFile.relative_path).where(
            AudioFile.library_root_id == root.id, AudioFile.relative_path.startswith(prefix, autoescape=True)))  # fmt: skip
        outcomes = [
            scan_object(db, root_id, rel, force=True)
            for rel in rows
            if os.path.splitext(rel)[0] == prefix[:-1]
        ]
        return "updated" if any(o in ("added", "updated") for o in outcomes) else "ignored"
    if ext.lower() not in SUPPORTED_EXTENSIONS or exclusions.excludes(key):
        return "ignored"
    known = db.scalar(
        select(MediaAssetLocation.id)
        .where(MediaAssetLocation.location_id == location.id, MediaAssetLocation.object_key == key,
               MediaAssetLocation.state != "deleted")
        .limit(1)
    )  # fmt: skip
    if known is not None:  # a copy of another file: never a file of its own
        _touch_copies(db, location.id, [key])
        return "ignored"
    adapter = media.scan_adapter(db, location)
    audio = db.scalar(
        select(AudioFile).where(AudioFile.library_root_id == root.id, AudioFile.relative_path == key)
    )
    if audio is not None and audio.status in HELD_STATUSES:
        return "ignored"  # Phase 36: an asset Sonara Quality replaced is never catalogued again (Phase 40: nor one in
        # the recycle bin)
    try:
        info = adapter.head(key)
    except ObjectNotFound:
        if audio is None:
            return "ignored"
        if audio.status != "missing":
            _mark_missing(db, root.id, [audio.id])
        return "missing"
    obj = RemoteObject(relative=key, size=info.size, mtime=_remote_mtime(info.last_modified), etag=info.etag,
                       version=info.version, archived=info.archived)  # fmt: skip
    if audio is None:
        purged = deletions.purged_files(db, root.id).get(key)
        if purged is not None and deletions.is_purged(obj, purged):
            return "ignored"  # Phase 40: someone permanently deleted it; it stays out of the catalog
    if (
        not force
        and audio is not None
        and audio.status == "present"
        and audio.size_bytes == obj.size
        and audio.mtime == obj.mtime
        and (audio.object_etag is None or obj.etag is None or audio.object_etag == obj.etag)
    ):
        return "unchanged"
    for suffix in (".lrc", ".LRC"):
        sidecar_key = f"{directory}/{stem}{suffix}" if directory else f"{stem}{suffix}"
        try:
            found = adapter.head(sidecar_key)
        except ObjectNotFound:
            continue
        obj = RemoteObject(relative=obj.relative, size=obj.size, mtime=obj.mtime, etag=obj.etag, version=obj.version,
                           archived=obj.archived, sidecar=(sidecar_key, found.size))  # fmt: skip
        break
    runner = ScanRunner(uuid.UUID(int=0))
    runner._remote = _Remote(location=location, adapter=adapter, images={}, listed=False)
    if obj.archived and audio is None:
        return "ignored"  # tags can't be read until it's restored; a scan after the restore catalogs it
    runner._process(db, root.id, obj, audio.id if audio is not None else None)
    c = runner.counters
    outcome = "added" if c.added else "updated" if c.updated else "unreadable" if c.errors else "unchanged"
    runner._after_import(db)
    if outcome in ("added", "updated"):
        from sonara.services.discovery.smart import mark_dirty

        mark_dirty(db)
        dispatch.enqueue_after_commit(db, "library.duplicates", queue="default")
        if outcome == "added":
            dispatch.enqueue_after_commit(db, "wishlist.reconcile", queue="default")
    return outcome


def queue_scan_object(db: Session, root_id: uuid.UUID, key: str) -> None:
    """Queue ``library.scan_object`` for one object of a remote library (sent when the transaction commits)."""
    dispatch.enqueue_after_commit(db, "library.scan_object", queue="default", root_id=str(root_id), key=key)


def _content_changed(audio: AudioFile, found: FoundFile | RemoteObject) -> bool:
    """Whether the file's bytes changed since it was catalogued: another size or modification time, or (remote)
    another ETag."""
    if audio.size_bytes != found.size or audio.mtime != found.mtime:
        return True
    return bool(
        isinstance(found, RemoteObject)
        and audio.object_etag
        and found.etag
        and audio.object_etag != found.etag
    )


def _new_content(audio: AudioFile) -> None:
    """A new or changed file (Phase 36): a new media key content version, and what was known about the old bytes'
    integrity and encoding goes (the probe and the analysis learn them again)."""
    from sonara.services.library.media_key import computed_version

    audio.media_version = computed_version(audio)
    audio.integrity_status, audio.integrity_level, audio.integrity_checked_at = "unknown", None, None
    audio.codec_profile = audio.bitrate_mode = audio.encoder = audio.channel_layout = None


def _technical_extras(audio: AudioFile, meta: AudioMetadata, *, changed: bool) -> None:
    """The ``lossless`` flag and the Phase 36 extras from the tags. An unchanged file keeps a lossless decision that
    rests on more than the codec name (Sonara Quality's header probe or decode), and extras the tags don't report."""
    if changed or audio.lossless_basis not in ("header", "decoded"):
        audio.lossless = meta.lossless
        audio.lossless_basis = meta.lossless_basis
    for name in ("codec_profile", "bitrate_mode", "encoder", "channel_layout"):
        value = getattr(meta, name)
        if value is not None:
            setattr(audio, name, value)


def _forget_cached_if_changed(db: Session, audio: AudioFile, found: RemoteObject) -> None:
    """A remote object changed at the provider (another ETag or version): its cached copy is stale, so it goes now
    rather than at the cache's next reconcile (``lookup`` already refuses it)."""
    if (audio.object_etag, audio.object_version) == (found.etag, found.version):
        return
    from sonara.services.storage import cache

    cache.invalidate(db, "audio", audio.id)


def _mark_missing(db: Session, root_id: uuid.UUID, ids: list[uuid.UUID]) -> int:
    """Mark files missing (never deletes them), refresh their tracks' availability and tell automations."""
    now = utcnow()
    from sonara.services.storage import media

    root = db.get(LibraryRoot, root_id)
    if root is not None and media.is_remote_root(root):
        # gone from a complete listing, or confirmed with a HEAD: a cached copy of a deleted object goes too
        from sonara.services.storage import cache

        for file_id in ids:
            cache.invalidate(db, "audio", file_id)
    for start in range(0, len(ids), 500):
        db.execute(
            update(AudioFile)
            .where(AudioFile.id.in_(ids[start : start + 500]), AudioFile.status.notin_(HELD_STATUSES))
            .values(status="missing", missing_since=now)
            .execution_options(synchronize_session=False)
        )
    files = db.execute(
        select(AudioFile.id, AudioFile.track_id, AudioFile.relative_path).where(
            in_values(AudioFile.id, ids), AudioFile.track_id.isnot(None)
        )
    ).all()
    track_ids = [f.track_id for f in files]
    refresh_availability(db, [t for t in track_ids if t is not None])
    from sonara.services import hooks

    for f in files:
        hooks.emit(db, "track.file_missing", {"track_id": str(f.track_id), "audio_file_id": str(f.id),
                                              "file": f.relative_path[:300], "root_id": str(root_id)})  # fmt: skip
    return len(ids)


# --- reconciliation (called by the scheduler) ---------------------------------------------------------------


def reconcile_scans(db: Session) -> int:
    """Requeue scans whose worker died and re-send queued scans whose message may have been lost."""
    now = utcnow()
    actions = 0
    stale = db.scalars(
        select(LibraryScan)
        .where(LibraryScan.state == "running", LibraryScan.heartbeat_at < now - STALE_HEARTBEAT)
        .with_for_update(skip_locked=True, of=LibraryScan)
    )
    for scan in stale:
        actions += 1
        if scan.attempts >= MAX_ATTEMPTS:
            scan.state, scan.finished_at = "failed", now
            scan.message = "The worker stopped responding too many times."
        else:
            scan.state, scan.heartbeat_at = "queued", now
            scan.message = "Requeued after the worker stopped responding."
            dispatch.enqueue_after_commit(db, "library.scan", queue="default", scan_id=str(scan.id))
    lost = db.scalars(
        select(LibraryScan)
        .where(LibraryScan.state == "queued", LibraryScan.heartbeat_at < now - REENQUEUE_AFTER)
        .with_for_update(skip_locked=True, of=LibraryScan)
    )
    for scan in lost:
        actions += 1
        scan.heartbeat_at = now
        dispatch.enqueue_after_commit(db, "library.scan", queue="default", scan_id=str(scan.id))
    db.flush()
    return actions
