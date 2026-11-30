"""Library scanner: walks library roots and keeps the catalog in sync with the filesystem.

* Incremental scans skip files whose size and modification time are unchanged.
* Full scans re-read every file.
* Files that disappear are marked ``missing`` (never deleted from the catalog automatically), unless
  the whole root looks unmounted, in which case nothing is marked missing.
* A scan can cover one folder of a root (``sub_path``): only files under it are read or marked missing.
* Directory symlinks are not followed; file symlinks resolving outside the root are ignored.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import stat
import uuid
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import or_, select, text, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sonara.core.errors import PathNotAllowed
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
    TrackLyrics,
    TrackSource,
    User,
)
from sonara.services.library import artwork as artwork_service
from sonara.services.library.catalog import CatalogCache, apply_metadata, prune_orphans, refresh_availability
from sonara.services.library.tags import SUPPORTED_EXTENSIONS, UnreadableAudio, read_metadata
from sonara.services.settings import LibrarySettings, get_group
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

COMMIT_EVERY = 100
MAX_ERROR_SAMPLES = 20
STALE_HEARTBEAT = timedelta(minutes=10)
REENQUEUE_AFTER = timedelta(minutes=5)
MAX_ATTEMPTS = 3
ACTIVE_STATES = ("queued", "running")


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


def walk_root(root: Path, exclusions: Exclusions, start: Path | None = None) -> Iterator[FoundFile]:
    """Audio files under ``root`` (or only under ``start``, a folder inside it), paths relative to ``root``."""
    real_root = Path(os.path.realpath(root))
    real_start = Path(os.path.realpath(start)) if start is not None else real_root
    if not is_within(real_start, real_root):
        return
    for dirpath, dirnames, filenames in os.walk(real_start, followlinks=False, onerror=lambda _e: None):
        current = Path(dirpath)
        rel_dir = current.relative_to(real_root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dirnames[:] = sorted(
            d for d in dirnames if not exclusions.excludes(f"{rel_dir}/{d}".lstrip("/"), is_dir=True)
        )
        lyric_stems = {os.path.splitext(n)[0] for n in filenames if os.path.splitext(n)[1].lower() == ".lrc"}
        for name in sorted(filenames):
            if os.path.splitext(name)[1].lower() not in SUPPORTED_EXTENSIONS:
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
    target = safe_join(Path(root.path), clean)
    if not target.is_dir():
        raise PathNotAllowed(f"There is no folder “{clean}” in the library folder “{root.name}”.")
    return clean


def request_scan(
    db: Session,
    *,
    root_id: uuid.UUID | None,
    kind: str,
    trigger: str,
    requested_by: User | None = None,
    enqueue: bool = True,
    sub_path: str | None = None,
) -> tuple[LibraryScan, bool]:
    """Create a queued scan (or return the active one). Returns ``(scan, created)``.

    ``sub_path`` limits the scan to one folder of the root ``root_id`` (validated by :func:`normalize_sub_path`).
    One scan per root runs at a time: while any scan of the root is active, that scan is returned."""
    sub_path = normalize_sub_path(db, root_id, sub_path)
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
        )
        .on_conflict_do_nothing()
        .returning(LibraryScan.id)
    )
    new_id = db.execute(stmt).scalar()
    if new_id is None:  # lost a race with another request
        scan = active_scan(db, root_id)
        assert scan is not None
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


@dataclass(slots=True)
class _Counters:
    seen: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    missing: int = 0
    errors: int = 0


class ScanRunner:
    def __init__(self, scan_id: uuid.UUID, worker_id: str | None = None) -> None:
        self.scan_id = scan_id
        self.worker_id = worker_id or socket.gethostname()
        self.counters = _Counters()
        self.error_samples: list[dict[str, str]] = []
        self.cache = CatalogCache()
        self._folder_art: dict[Path, uuid.UUID | None] = {}

    # Persistence helpers ---------------------------------------------------------------------------------
    def _checkpoint(self, db: Session, message: str | None = None) -> None:
        values: dict[str, object] = {
            "files_seen": self.counters.seen,
            "files_added": self.counters.added,
            "files_updated": self.counters.updated,
            "files_unchanged": self.counters.unchanged,
            "files_missing": self.counters.missing,
            "errors": self.counters.errors,
            "error_samples": self.error_samples,
            "heartbeat_at": utcnow(),
        }
        if message is not None:
            values["message"] = message
        db.execute(update(LibraryScan).where(LibraryScan.id == self.scan_id).values(**values))
        db.commit()
        state = db.scalar(select(LibraryScan.state).where(LibraryScan.id == self.scan_id))
        if state == "cancelled":
            raise _ScanCancelled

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
                .returning(LibraryScan.kind, LibraryScan.library_root_id, LibraryScan.sub_path)
            ).first()
            db.commit()
            if claimed is None:
                return "skipped"
            kind, root_id, sub_path = claimed
            try:
                roots = self._roots(db, root_id)
                for root in roots:
                    self._scan_root(db, root, full=kind == "full", sub_path=sub_path if root_id else None)
                prune_orphans(db)
                db.execute(
                    update(LibraryScan)
                    .where(LibraryScan.id == self.scan_id, LibraryScan.state == "running")
                    .values(state="completed", finished_at=utcnow())
                )
                if self.counters.added or self.counters.updated or self.counters.missing:
                    from sonara.services.discovery.smart import mark_dirty

                    mark_dirty(db)
                if self.counters.added or self.counters.updated:
                    dispatch.enqueue_after_commit(db, "library.duplicates", queue="default")
                if self.counters.added:  # wishlist entries and playlist slots waiting for new music
                    dispatch.enqueue_after_commit(db, "wishlist.reconcile", queue="default")
                if self.counters.added or self.counters.missing or self.counters.errors:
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
            except Exception as exc:
                logger.exception("library scan failed", extra={"scan_id": str(self.scan_id)})
                db.rollback()
                db.execute(
                    update(LibraryScan)
                    .where(LibraryScan.id == self.scan_id)
                    .values(
                        state="failed", finished_at=utcnow(), message=f"{type(exc).__name__}: {exc}"[:2000]
                    )
                )
                self._notify("Library scan failed", f"{type(exc).__name__}: {exc}"[:500], db=db)
                db.commit()
                return "failed"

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
        return (
            f"{c.seen} files: {c.added} added, {c.updated} updated, {c.unchanged} unchanged, "
            f"{c.missing} missing, {c.errors} errors"
        )

    def _roots(self, db: Session, root_id: uuid.UUID | None) -> list[LibraryRoot]:
        stmt = select(LibraryRoot).where(LibraryRoot.enabled.is_(True)).order_by(LibraryRoot.name)
        if root_id is not None:
            stmt = select(LibraryRoot).where(LibraryRoot.id == root_id)
        return list(db.scalars(stmt))

    def _scan_root(self, db: Session, root: LibraryRoot, *, full: bool, sub_path: str | None = None) -> None:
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

        # Serialize scans of the same root across workers with an advisory lock held on its own connection.
        lock_key = zlib.crc32(root.id.bytes) & 0x7FFFFFFF
        with get_engine().connect() as lock_conn:
            if not lock_conn.execute(text("SELECT pg_try_advisory_lock(42, :k)"), {"k": lock_key}).scalar():
                self._record_error(root.path, "another scan of this library is already running")
                return
            try:
                self._scan_root_locked(db, root, root_path, full=full, sub_path=sub_path)
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(42, :k)"), {"k": lock_key})
                lock_conn.commit()

    def _scan_root_locked(self, db: Session, root: LibraryRoot, root_path: Path, *, full: bool,
                          sub_path: str | None = None) -> None:  # fmt: skip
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
                    AudioFile.status,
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
        # Sonara Storage: files recorded as extra copies of other files on this root's location (a migration's
        # original, a replica) are never indexed as new files.
        known_copies = set(db.scalars(select(MediaAssetLocation.object_key).where(
            MediaAssetLocation.location_id == root.storage_location_id, MediaAssetLocation.state != "deleted")))  # fmt: skip
        seen: set[str] = set()
        since_commit = 0
        folder = safe_join(root_path, sub_path) if sub_path else None
        for found in walk_root(root_path, exclusions, folder):
            if found.relative in known_copies and found.relative not in existing:
                continue
            seen.add(found.relative)
            self.counters.seen += 1
            prior = existing.get(found.relative)
            if (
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

        gone = [row for rel, row in existing.items() if rel not in seen and row.status != "missing"]
        if not seen and gone:
            # An empty root that used to hold files is almost always an unmounted drive.
            self._record_error(
                root.path, "library folder is empty; not marking files missing (is it mounted?)"
            )
        elif gone:
            now = utcnow()
            ids = [row.id for row in gone]
            for start in range(0, len(ids), 500):
                db.execute(
                    update(AudioFile)
                    .where(AudioFile.id.in_(ids[start : start + 500]))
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
            self.counters.missing += len(ids)
            from sonara.services import hooks

            for f in files:
                hooks.emit(db, "track.file_missing", {"track_id": str(f.track_id), "audio_file_id": str(f.id),
                                                      "file": f.relative_path[:300], "root_id": str(root_id)})  # fmt: skip
        if not sub_path:
            db.execute(
                update(LibraryRoot).where(LibraryRoot.id == root_id).values(last_scan_completed_at=utcnow())
            )
        self._checkpoint(db)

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
        self, db: Session, root_id: uuid.UUID, found: FoundFile, audio_file_id: uuid.UUID | None
    ) -> None:
        try:
            meta = read_metadata(found.path)
        except UnreadableAudio as exc:
            self._record_error(found.relative, str(exc))
            self._upsert_unreadable(db, root_id, found, audio_file_id, str(exc))
            return

        art_id: uuid.UUID | None = None
        if meta.picture is not None:
            try:
                art_id = artwork_service.store_image(db, meta.picture.data, source="embedded").id
            except artwork_service.InvalidImage as exc:
                logger.info("ignoring embedded artwork", extra={"path": found.relative, "reason": str(exc)})
        if art_id is None:
            art_id = self._folder_artwork(db, found)

        try:
            with db.begin_nested():
                audio = db.get(AudioFile, audio_file_id) if audio_file_id else None
                created = audio is None
                if audio is None:
                    audio = AudioFile(library_root_id=root_id, relative_path=found.relative)
                    db.add(audio)
                elif audio.size_bytes != found.size or audio.mtime != found.mtime:
                    audio.content_hash = None  # recomputed with the next fingerprint
                audio.size_bytes = found.size
                audio.mtime = found.mtime
                audio.codec = meta.codec[:24]
                audio.container = meta.container[:24]
                audio.bitrate_kbps = meta.bitrate_kbps
                audio.sample_rate_hz = meta.sample_rate_hz
                audio.bit_depth = meta.bit_depth
                audio.channels = meta.channels
                audio.duration_ms = meta.duration_ms
                audio.lossless = meta.lossless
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
                apply_metadata(db, audio, meta, filename=found.path.name, artwork_id=art_id, cache=self.cache)
        except IntegrityError as exc:
            self.cache = CatalogCache()  # cached ids may belong to rolled-back rows
            self._record_error(found.relative, f"database conflict: {exc.orig}")
            return
        if created:
            self.counters.added += 1
        else:
            self.counters.updated += 1

    def _upsert_unreadable(
        self, db: Session, root_id: uuid.UUID, found: FoundFile, audio_file_id: uuid.UUID | None, error: str
    ) -> None:
        audio = db.get(AudioFile, audio_file_id) if audio_file_id else None
        if audio is None:
            audio = AudioFile(
                library_root_id=root_id, relative_path=found.relative, codec="unknown", container="unknown"
            )
            db.add(audio)
        audio.size_bytes = found.size
        audio.mtime = found.mtime
        audio.status = "unreadable"
        audio.status_detail = error[:500]
        audio.scanned_at = utcnow()
        db.flush()
        if audio.track_id:
            refresh_availability(db, [audio.track_id])


def run_scan(scan_id: uuid.UUID, worker_id: str | None = None) -> str:
    return ScanRunner(scan_id, worker_id).run()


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
