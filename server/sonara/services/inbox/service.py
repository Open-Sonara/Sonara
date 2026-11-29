"""The Sonara Inbox runner: find complete files, identify, route, organize, import, report, and undo.

For every audio file in the inbox that is complete (its folder unchanged for ``stable_seconds``, or marked
with ``marker_name``) and not handled before:

1. read its tags and technical details (unreadable files go to quarantine as ``corrupt``),
2. compute its SHA-256 checksum and Chromaprint fingerprint,
3. look for the same file or recording in the library (tier 1 and 2 duplicates),
4. identify it by fingerprint when its tags don't say what it is (recognition providers),
5. choose the destination library (routing rules, then the default) and render the folder template,
6. refuse unsafe or conflicting destinations, check permissions,
7. record the plan in the journal (``inbox_items``), then copy/move/link with verification,
8. catalog the file, apply the recognized identity, and report.

Files that can't be classified safely go to the quarantine folder with a reason. A preview runs steps 1 to 6
without touching anything. Every imported file can be rolled back from the journal.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, PathNotAllowed, ValidationFailed
from sonara.core.paths import paths_overlap, safe_join
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import (
    AudioFile,
    InboxItem,
    InboxRun,
    LibraryRoot,
    RecordingFingerprint,
    Track,
    TrackRecognition,
    User,
)
from sonara.services.analysis import fingerprint as fp
from sonara.services.inbox import fileops, routing
from sonara.services.inbox.routing import Facts
from sonara.services.library import organize
from sonara.services.library.catalog import (
    prune_entities,
    refresh_availability,
    role_ids,
    title_from_filename,
)
from sonara.services.library.tags import SUPPORTED_EXTENSIONS, AudioMetadata, UnreadableAudio, read_metadata
from sonara.services.library.text import fold
from sonara.services.recognition.base import (
    UNKNOWN_ARTISTS,
    Candidate,
    RecognitionError,
    RecognitionUnavailable,
    Sample,
    junk_title,
)

if TYPE_CHECKING:
    from sonara.services.settings import InboxSettings, RecognitionSettings

logger = logging.getLogger(__name__)

PARTIAL_SUFFIXES = (
    ".part",
    ".partial",
    ".tmp",
    ".crdownload",
    ".download",
    ".!qb",
    ".!ut",
    ".aria2",
    ".filepart",
)
COVER_NAMES = {"cover", "folder", "front", "albumart"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
DONE = ("imported", "skipped", "quarantined", "rolled_back", "deleted")
DUPLICATE_SIMILARITY = 0.95
REASONS = ("unknown_recording", "corrupt", "unsupported", "uncertain_metadata", "duplicate", "conflict",
           "permissions", "no_library")  # fmt: skip
INTERVALS = {"continuous": 60, "every_5_minutes": 300, "hourly": 3600, "daily": 86400}
_LOCK = "inbox:runner"
_SIZES = "inbox:sizes"


def settings(db: Session) -> InboxSettings:
    from sonara.services.settings import InboxSettings, get_group

    return get_group(db, "inbox", InboxSettings)


def inbox_dir() -> Path:
    return get_settings().resolved_inbox_dir


def quarantine_dir() -> Path:
    return get_settings().resolved_quarantine_dir / "inbox"


# --- finding files ----------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Found:
    path: Path
    relative: str
    batch: str
    size: int
    mtime: datetime


@dataclass(slots=True)
class Scan:
    ready: list[Found]
    waiting: list[Found]
    images: dict[str, list[Path]]  # source folder (relative) -> cover images
    other: int  # files that aren't audio (left in place)


def _mtime(value: float) -> datetime:
    return datetime.fromtimestamp(value, UTC).replace(microsecond=0)


def scan(cfg: InboxSettings, *, record_sizes: bool = True, limit: int = 50000) -> Scan:
    """Every audio file in the inbox, split into complete (``ready``) and still arriving (``waiting``)."""
    root = inbox_dir()
    result = Scan([], [], {}, 0)
    if not root.is_dir():
        return result
    now = time.time()
    batches: dict[str, list[tuple[Found, bool]]] = {}
    marked: set[str] = set()
    newest: dict[str, float] = {}
    count = 0
    for directory, folders, files in os.walk(root, followlinks=False):
        folders[:] = sorted(
            f for f in folders if not f.startswith(".") and not os.path.islink(os.path.join(directory, f))
        )
        base = Path(directory)
        rel_dir = base.relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        batch = rel_dir.split("/", 1)[0] if rel_dir else ""
        for name in sorted(files):
            path = base / name
            if name == cfg.marker_name:
                marked.add(rel_dir)
                continue
            if name.startswith(".") or name.lower().endswith(PARTIAL_SUFFIXES) or path.is_symlink():
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            key = batch if rel_dir else f"/{name}"  # loose files are their own batch
            newest[key] = max(newest.get(key, 0.0), st.st_mtime)
            suffix = path.suffix.lower()
            if suffix in SUPPORTED_EXTENSIONS:
                relative = f"{rel_dir}/{name}" if rel_dir else name
                found = Found(path, relative, batch, st.st_size, _mtime(st.st_mtime))
                batches.setdefault(key, []).append((found, True))
                count += 1
            elif suffix in IMAGE_SUFFIXES and path.stem.lower() in COVER_NAMES:
                result.images.setdefault(rel_dir, []).append(path)
            else:
                result.other += 1
            if count >= limit:
                break
        if count >= limit:
            break
    sizes = _previous_sizes()
    current: dict[str, str] = {}
    for key, entries in batches.items():
        if cfg.readiness == "marker":
            batch = key if not key.startswith("/") else ""
            ready = batch in marked
        else:
            ready = now - newest.get(key, now) >= cfg.stable_seconds
        for found, _ in entries:
            current[found.relative] = str(found.size)
            if ready and sizes.get(found.relative, str(found.size)) != str(found.size):
                ready = False  # still growing since the last look
        (result.ready if ready else result.waiting).extend(found for found, _ in entries)
    if record_sizes:
        _remember_sizes(current)
    return result


def _previous_sizes() -> dict[str, str]:
    try:
        raw = get_redis().hgetall(_SIZES)
    except Exception:
        return {}
    return {(k.decode() if isinstance(k, bytes) else str(k)): (v.decode() if isinstance(v, bytes) else str(v))
            for k, v in raw.items()}  # fmt: skip


def _remember_sizes(sizes: dict[str, str]) -> None:
    try:
        redis = get_redis()
        redis.delete(_SIZES)
        if sizes:
            redis.hset(_SIZES, mapping=dict(sizes))  # type: ignore[arg-type]
            redis.expire(_SIZES, 7 * 86400)
    except Exception:
        logger.debug("could not remember inbox file sizes", exc_info=True)


def already_handled(db: Session, found: Found) -> bool:
    count = db.scalar(
        select(func.count())
        .select_from(InboxItem)
        .join(InboxRun, InboxRun.id == InboxItem.run_id)
        .where(InboxRun.dry_run.is_(False), InboxItem.source_path == found.relative,
               InboxItem.size_bytes == found.size, InboxItem.mtime == found.mtime, InboxItem.status.in_(DONE))
    )  # fmt: skip
    return bool(count)


def problems(db: Session) -> list[str]:
    """Reasons the inbox can't run safely (it must stay separate from every library)."""
    root = inbox_dir()
    found = []
    for library in db.scalars(select(LibraryRoot)):
        if paths_overlap(root, Path(library.path)):
            found.append(f"The inbox ({root}) overlaps the library '{library.name}' ({library.path}).")
    if paths_overlap(root, get_settings().resolved_quarantine_dir):
        found.append("The inbox and the quarantine folder overlap.")
    return found


# --- deciding ---------------------------------------------------------------------------------------------------


def poor_tags(meta: AudioMetadata) -> bool:
    return (
        not meta.title
        or junk_title(meta.title)
        or not meta.artists
        or all(fold(a) in UNKNOWN_ARTISTS for a in meta.artists)
    )


def facts_from(meta: AudioMetadata, filename: str) -> Facts:
    return Facts(
        title=meta.title or title_from_filename(filename), artists=list(meta.artists),
        album_artists=list(meta.album_artists), album=meta.album, track=meta.track_number,
        track_total=meta.track_total, disc=meta.disc_number, disc_total=meta.disc_total, year=meta.year,
        genres=list(meta.genres), language=meta.languages[0] if meta.languages else None, codec=meta.codec,
        bitrate=meta.bitrate_kbps, lossless=meta.lossless, compilation=meta.compilation,
        recording_id=meta.mb_recording_id,
    )  # fmt: skip


def _apply_values(facts: Facts, values: dict[str, Any]) -> None:
    if values.get("title"):
        facts.title = str(values["title"])
    if values.get("artists"):
        facts.artists = [str(a) for a in values["artists"]]
    if values.get("album_artists"):
        facts.album_artists = [str(a) for a in values["album_artists"]]
    if values.get("album") and not facts.album:
        facts.album = str(values["album"])
    if values.get("year") and not facts.year:
        facts.year = int(values["year"])
    if values.get("genres") and not facts.genres:
        facts.genres = [str(g) for g in values["genres"]]
    if values.get("mb_recording_id"):
        facts.recording_id = str(values["mb_recording_id"])


def _checksum_same_size(db: Session, size: int, digest: bytes) -> uuid.UUID | None:
    """Library files of exactly this size whose checksum isn't known yet: compute it now (there are few)."""
    candidates = db.scalars(
        select(AudioFile).where(AudioFile.size_bytes == size, AudioFile.content_hash.is_(None),
                                AudioFile.status == "present", AudioFile.track_id.is_not(None)).limit(20)
    )  # fmt: skip
    for audio in candidates:
        try:
            path = safe_join(Path(audio.library_root.path), audio.relative_path)
            audio.content_hash = fileops.checksum(path)
        except (OSError, ValueError, PathNotAllowed):
            continue
        if audio.content_hash == digest:
            db.flush()
            return audio.track_id
    db.flush()
    return None


def find_duplicate(
    db: Session, digest: bytes, raw: Any, duration: float, size: int | None = None
) -> tuple[uuid.UUID, int] | None:
    """A library track that is this file (tier 1) or this recording by fingerprint (tier 2)."""
    if size is not None and (same_size := _checksum_same_size(db, size, digest)) is not None:
        return same_size, 1
    same = db.scalar(select(AudioFile.track_id).where(AudioFile.content_hash == digest, AudioFile.status == "present",
                                                      AudioFile.track_id.is_not(None)).limit(1))  # fmt: skip
    if same is not None:
        return same, 1
    if raw is None:
        return None
    rows = db.execute(
        select(RecordingFingerprint.fingerprint, RecordingFingerprint.track_id)
        .where(RecordingFingerprint.track_id.is_not(None), RecordingFingerprint.duration_s.between(duration - 3, duration + 3))
        .order_by(func.abs(RecordingFingerprint.duration_s - duration))
        .limit(2000)
    )  # fmt: skip
    for stored, track_id in rows:
        values = fp.unpack(stored)
        if fp.quick_similarity(raw, values) < DUPLICATE_SIMILARITY - 0.1:
            continue
        if fp.similarity(raw, values)[0] >= DUPLICATE_SIMILARITY and track_id is not None:
            return track_id, 2
    return None


class _Retry(Exception):
    """A provider is unavailable: leave the file in the inbox and try again next run."""


def identify(db: Session, rcfg: RecognitionSettings, path: Path, digest: bytes, raw: Any,
             duration: float) -> tuple[Candidate | None, list[Candidate]]:  # fmt: skip
    from sonara.services.recognition import service as recognition

    sample = Sample(track_id=uuid.UUID(int=0), audio_file_id=uuid.UUID(int=0), path=path, duration_s=duration,
                    fingerprint=raw, content_hash=digest)  # fmt: skip
    found: list[Candidate] = []
    for provider in recognition.PROVIDERS:
        if not provider.enabled(rcfg):
            continue
        if provider.remote and any(c.score >= rcfg.auto_apply_score for c in found):
            break
        try:
            found.extend(provider.identify(db, sample))
        except RecognitionUnavailable as exc:
            raise _Retry(str(exc)) from exc
        except RecognitionError:
            continue
    candidates = recognition.merge_candidates(found)[:5]
    best = candidates[0] if candidates and recognition.decide(candidates, rcfg) == "matched" else None
    return best, candidates


def _root(db: Session, cfg: InboxSettings, root_id: uuid.UUID | None) -> LibraryRoot | None:
    root = db.get(LibraryRoot, root_id) if root_id else None
    if root is None and not cfg.default_root_id:
        root = db.scalar(select(LibraryRoot).where(LibraryRoot.managed.is_(True), LibraryRoot.enabled.is_(True),
                                                   LibraryRoot.read_only.is_(False)).order_by(LibraryRoot.name).limit(1))  # fmt: skip
    if root is None or not root.managed or root.read_only or not root.enabled:
        return None
    return root


def _writable(path: Path) -> bool:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return os.access(probe, os.W_OK)


# --- processing one file ----------------------------------------------------------------------------------------


@dataclass(slots=True)
class Overrides:
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    root_id: uuid.UUID | None = None
    allow_duplicate: bool = False
    allow_unidentified: bool = False


def _quarantine(cfg: InboxSettings, run: InboxRun, item: InboxItem, found: Found, reason: str, error: str | None,
                *, dry_run: bool, in_quarantine: bool) -> InboxItem:  # fmt: skip
    item.reason, item.error = reason, (error or None) and error[:1000]
    if not dry_run and not in_quarantine:
        stamp = (run.started_at or utcnow()).strftime("%Y%m%d")
        relative = organize.unique_path(quarantine_dir(), f"{stamp}/{found.relative}")
        destination = safe_join(quarantine_dir(), relative)
        try:
            fileops.transfer(found.path, destination, cfg.quarantine_operation, expected=item.sha256)
        except (OSError, fileops.TransferError) as exc:
            item.status, item.error = "failed", f"Could not move the file to quarantine: {exc}"[:1000]
            return item
        item.quarantine_path = relative
    item.status = "quarantined"
    return item


def process_file(db: Session, cfg: InboxSettings, rcfg: RecognitionSettings, run: InboxRun, item: InboxItem,
                 found: Found, claimed: set[tuple[uuid.UUID, str]], *, dry_run: bool,
                 overrides: Overrides | None = None, in_quarantine: bool = False) -> InboxItem:  # fmt: skip
    """Decide what happens to one file and, unless previewing, do it. The item is the journal entry."""

    def quarantine(reason: str, error: str | None = None) -> InboxItem:
        return _quarantine(cfg, run, item, found, reason, error, dry_run=dry_run, in_quarantine=in_quarantine)

    over = overrides or Overrides()
    try:
        meta = read_metadata(found.path)
    except UnreadableAudio as exc:
        return quarantine("corrupt", str(exc))
    if not meta.duration_ms:
        return quarantine("corrupt", "The file has no audio duration.")
    item.sha256 = fileops.checksum(found.path)
    duration = meta.duration_ms / 1000
    raw = None
    if fp.fpcalc_binary() is not None:
        with contextlib.suppress(fp.FingerprintError):
            duration_fp, raw = fp.fingerprint_file(found.path)
            duration = duration_fp or duration
    facts = facts_from(meta, found.path.name)
    details: dict[str, Any] = {"tags": {"title": meta.title, "artists": meta.artists, "album": meta.album,
                                        "year": meta.year}, "source": "tags", "codec": meta.codec,
                               "bitrate": meta.bitrate_kbps, "lossless": meta.lossless}  # fmt: skip
    duplicate = find_duplicate(db, item.sha256, raw, duration, found.size)
    if duplicate is not None:
        item.duplicate_of_track_id, details["duplicate_tier"] = duplicate
    recognized: Candidate | None = None
    poor = poor_tags(meta)
    if over.title or over.artist or over.album:
        _apply_values(facts, {"title": over.title, "artists": [over.artist] if over.artist else None,
                              "album": over.album})  # fmt: skip
        if over.album:
            facts.album = over.album
        details["source"], poor = "person", False
    elif poor and cfg.identify and raw is not None:
        try:
            recognized, candidates = identify(db, rcfg, found.path, item.sha256, raw, duration)
        except _Retry as exc:
            item.status, item.error = "failed", f"Recognition is unavailable, will retry: {exc}"[:1000]
            item.details = details
            return item
        details["candidates"] = [c.to_json() for c in candidates]
        if recognized is not None:
            _apply_values(facts, recognized.values)
            details["source"], item.score = "recognition", recognized.score
    facts.identified = not poor or recognized is not None
    details["recognized"] = recognized.to_json() if recognized else None
    details["changes"] = {name: [old, new] for name, old, new in (
        ("title", meta.title, facts.title), ("artists", meta.artists, facts.artists),
        ("album", meta.album, facts.album), ("year", meta.year, facts.year)) if old != new}  # fmt: skip
    item.details = details
    if not facts.identified and cfg.unidentified == "quarantine" and not over.allow_unidentified:
        return quarantine(
            "unknown_recording", "The file's tags don't say what it is and it wasn't recognized."
        )
    if duplicate is not None and cfg.duplicates != "import" and not over.allow_duplicate:
        if cfg.duplicates == "skip" and not in_quarantine:
            item.status, item.reason = "skipped", "duplicate"
            return item
        return quarantine("duplicate", "This recording is already in the library.")
    root_id, rule = routing.destination_root_id(cfg, facts)
    root = _root(db, cfg, over.root_id or root_id)
    if root is None:
        item.status, item.reason = "failed", "no_library"
        item.error = "Choose a writable, enabled *managed* library as the inbox destination."
        return item
    kind, template = routing.template_for(cfg, facts)
    relative = routing.render(template, facts, found.path.suffix, added=utcnow().date().isoformat())
    target = safe_join(Path(root.path), relative)
    details.update(template=kind, rule=rule)
    item.details = dict(details)
    key = (root.id, relative.lower())
    item.destination_root_id, item.destination_path = root.id, relative
    if target.exists() or key in claimed:
        same = (
            target.exists()
            and target.stat().st_size == found.size
            and fileops.checksum(target) == item.sha256
        )
        if same and cfg.duplicates == "skip" and not in_quarantine:
            item.status, item.reason = "skipped", "duplicate"
            return item
        return quarantine("duplicate" if same else "conflict",
                          "The same file is already at the destination." if same
                          else f"Another file would be written to {relative}.")  # fmt: skip
    claimed.add(key)
    operation = "move" if in_quarantine else cfg.operation
    if not _writable(target.parent) or (operation == "move" and not os.access(found.path.parent, os.W_OK)):
        return quarantine("permissions", "Sonara can't write to the destination or remove the original.")
    item.operation = operation
    if dry_run:
        item.status = "planned"
        return item
    item.status = "importing"
    db.commit()  # the journal knows about the operation before any file moves
    try:
        item.operation = fileops.transfer(found.path, target, operation, expected=item.sha256)
    except (OSError, fileops.TransferError) as exc:
        item.status, item.error = "failed", f"Could not place the file: {exc}"[:1000]
        return item
    _catalog(db, item, root, target, raw, duration, recognized, over)
    return item


def _catalog(db: Session, item: InboxItem, root: LibraryRoot, target: Path, raw: Any, duration: float,
             recognized: Candidate | None, over: Overrides) -> None:  # fmt: skip
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.library.ingest import ingest_file
    from sonara.services.recognition import service as recognition
    from sonara.services.recognition import store

    assert item.destination_path is not None
    audio = ingest_file(db, root, item.destination_path, target)
    if raw is not None:
        store.remember(db, audio, target, duration, raw)
    else:
        audio.content_hash = item.sha256
    item.status, item.audio_file_id, item.track_id = "imported", audio.id, audio.track_id
    from sonara.services import events

    events.after_commit(db, events.library_users(db), "library.track_added",
                        {"count": 1, "track_id": str(audio.track_id), "source": "inbox"})  # fmt: skip
    from sonara.services import hooks

    hooks.emit(db, "track.imported", {"track_id": str(audio.track_id), "source": "inbox"})
    if audio.track_id is not None:  # wishlist entries and playlist slots waiting for it resolve right away
        from sonara.services.external_discovery import wishlist

        wishlist.on_track_imported(db, audio.track_id)
    candidate = recognized.to_json() if recognized else None
    if candidate is None and (over.title or over.artist or over.album):
        values = {k: v for k, v in {"title": over.title, "artists": [over.artist] if over.artist else None,
                                    "album": over.album}.items() if v}  # fmt: skip
        candidate = {"key": "person", "provider": "person", "score": 1.0, "values": values}
    if candidate is not None and audio.track_id is not None:
        job = TrackRecognition(track_id=audio.track_id, reason="inbox", status="matched", candidates=[candidate],
                               best_score=candidate.get("score"), providers=candidate.get("providers") or [])  # fmt: skip
        db.add(job)
        db.flush()
        recognition.apply(db, job, None, actor=None)
    mark_dirty(db)
    db.flush()


# --- runs ---------------------------------------------------------------------------------------------------------


def create_run(db: Session, *, trigger: str, dry_run: bool, actor: User | None) -> InboxRun:
    run = InboxRun(trigger=trigger, dry_run=dry_run, created_by_id=actor.id if actor else None)
    db.add(run)
    db.flush()
    return run


def reconcile(db: Session) -> int:
    """Repair items a crash left "importing": finish them if the file arrived, otherwise mark them failed."""
    repaired = 0
    for item in db.scalars(select(InboxItem).where(InboxItem.status == "importing")):
        root = db.get(LibraryRoot, item.destination_root_id) if item.destination_root_id else None
        source = safe_join(inbox_dir(), item.source_path)
        target = safe_join(Path(root.path), item.destination_path) if root and item.destination_path else None
        if target is not None:
            fileops.remove_partials(target)
        if (
            root is not None
            and target is not None
            and target.exists()
            and (item.sha256 is None or fileops.checksum(target) == item.sha256)
        ):
            if (
                item.operation == "move"
                and source.exists()
                and item.sha256
                and fileops.checksum(source) == item.sha256
            ):
                source.unlink()
            _catalog(db, item, root, target, None, 0.0, None, Overrides())
        else:
            item.status, item.error = (
                "failed",
                "Interrupted before the file was placed; it will be tried again.",
            )
        repaired += 1
    db.flush()
    return repaired


def _cleanup(cfg: InboxSettings, handled_dirs: set[str]) -> None:
    """Remove the completion markers of fully handled folders, then empty folders (never the inbox itself)."""
    root = inbox_dir()
    if cfg.readiness == "marker":
        for rel_dir in handled_dirs:
            with contextlib.suppress(OSError):
                safe_join(root, f"{rel_dir}/{cfg.marker_name}" if rel_dir else cfg.marker_name).unlink()
    if not cfg.remove_empty_folders:
        return
    for directory, _folders, _files in os.walk(root, topdown=False, followlinks=False):
        path = Path(directory)
        if path == root:
            continue
        with contextlib.suppress(OSError):
            path.rmdir()  # only succeeds when empty


def _copy_covers(
    cfg: InboxSettings, scan_result: Scan, items: list[InboxItem], roots: dict[uuid.UUID, Path]
) -> None:
    """Bring cover images along with the music from their folder (never overwriting)."""
    by_folder: dict[str, set[Path]] = {}
    for item in items:
        if item.status != "imported" or item.destination_root_id not in roots or not item.destination_path:
            continue
        folder = str(PurePosixPath(item.source_path).parent)
        folder = "" if folder == "." else folder
        target = safe_join(roots[item.destination_root_id], item.destination_path).parent
        by_folder.setdefault(folder, set()).add(target)
    for folder, images in scan_result.images.items():
        targets = by_folder.get(folder)
        if not targets:
            continue
        for image in images:
            copied = True
            for target_dir in targets:
                destination = target_dir / image.name
                if not destination.exists():
                    try:
                        fileops.transfer(image, destination, "copy")
                    except (OSError, fileops.TransferError):
                        logger.warning(
                            "could not copy a cover image", extra={"path": image.name}, exc_info=True
                        )
                        copied = False
            if cfg.operation == "move" and copied:
                with contextlib.suppress(OSError):
                    image.unlink()


def _usage(db: Session, items: list[InboxItem]) -> dict[str, Any]:
    planned = sum(i.size_bytes for i in items if i.status in ("planned", "imported"))
    additional = sum(
        i.size_bytes
        for i in items
        if i.status in ("planned", "imported") and i.operation in ("copy", "reflink")
    )
    free: dict[str, int] = {}
    for root_id in {i.destination_root_id for i in items if i.destination_root_id}:
        root = db.get(LibraryRoot, root_id)
        if root is not None:
            with contextlib.suppress(OSError):
                free[str(root_id)] = shutil.disk_usage(root.path).free
    return {"planned_bytes": planned, "additional_bytes": additional, "free_bytes": free}


def run_pending(run_id: uuid.UUID | None = None, *, trigger: str = "schedule", dry_run: bool = False,
                budget_s: float = 3300.0) -> dict[str, int]:  # fmt: skip
    """One pass over the inbox (a queued run, or a scheduled pass that creates its run only if there is work)."""
    from sonara.services import notifications
    from sonara.services.recognition.service import settings as recognition_settings

    redis = get_redis()
    if not redis.set(_LOCK, "1", nx=True, ex=int(budget_s) + 300):
        if run_id is not None:
            with get_sessionmaker()() as db:
                queued = db.get(InboxRun, run_id)
                if queued is not None and queued.status == "queued":
                    queued.status, queued.error = (
                        "failed",
                        "Another inbox run was in progress; start it again.",
                    )
                    db.commit()
        return {"skipped": 1}
    session_factory = get_sessionmaker()
    started = time.monotonic()
    counts: dict[str, int] = {}
    try:
        with session_factory() as db:
            cfg, rcfg = settings(db), recognition_settings(db)
            run = db.get(InboxRun, run_id) if run_id else None
            dry_run = run.dry_run if run is not None else dry_run
            if run is None and not cfg.enabled:
                return {"disabled": 1}
            found_problems = problems(db)
            if found_problems:
                if run is not None:
                    run.status, run.error, run.finished_at = "failed", " ".join(found_problems), utcnow()
                    db.commit()
                return {"misconfigured": 1}
            inbox_dir().mkdir(parents=True, exist_ok=True)
            if not dry_run:
                reconcile(db)
                expire_previews(db)
                db.commit()
            result = scan(cfg, record_sizes=not dry_run)
            todo = [f for f in result.ready if not already_handled(db, f)]
            if run is None:
                if not todo:
                    return {"idle": 1}
                run = create_run(db, trigger=trigger, dry_run=dry_run, actor=None)
            run.status, run.started_at = "running", utcnow()
            counts["waiting"] = len(result.waiting)
            counts["other_files"] = result.other
            db.commit()
            current_run_id = run.id
        claimed: set[tuple[uuid.UUID, str]] = set()
        handled_dirs: set[str] = set()
        unfinished: set[str] = set()
        for found in todo:
            if time.monotonic() - started > budget_s:
                counts["deferred"] = counts.get("deferred", 0) + 1
                continue
            with session_factory() as db:
                run = db.get(InboxRun, current_run_id)
                assert run is not None
                item = InboxItem(run_id=run.id, source_path=found.relative, batch=found.batch, size_bytes=found.size,
                                 mtime=found.mtime)  # fmt: skip
                db.add(item)
                db.flush()
                try:
                    process_file(db, cfg, rcfg, run, item, found, claimed, dry_run=dry_run)
                    db.commit()
                except Exception as exc:
                    logger.exception("inbox file failed", extra={"path": found.relative})
                    db.rollback()
                    failed = InboxItem(run_id=current_run_id, source_path=found.relative, batch=found.batch,
                                       size_bytes=found.size, mtime=found.mtime, status="failed",
                                       error=f"{type(exc).__name__}: {exc}"[:1000])  # fmt: skip
                    db.add(failed)
                    db.commit()
                    item = failed
                counts[item.status] = counts.get(item.status, 0) + 1
                handled_dirs.add(found.batch)
                if item.status in ("failed", "planned", "importing"):
                    unfinished.add(found.batch)  # keep its marker so the folder is tried again
        with session_factory() as db:
            run = db.get(InboxRun, current_run_id)
            assert run is not None
            items = list(db.scalars(select(InboxItem).where(InboxItem.run_id == run.id)))
            if not dry_run:
                roots = {r.id: Path(r.path) for r in db.scalars(select(LibraryRoot))}
                _copy_covers(cfg, result, items, roots)
                _cleanup(cfg, handled_dirs - unfinished)
            run.usage = _usage(db, items)
            run.counts = counts
            run.status, run.finished_at = "completed", utcnow()
            imported, quarantined = counts.get("imported", 0), counts.get("quarantined", 0)
            if not dry_run and (imported or quarantined):
                body = (
                    f"{imported} imported"
                    + (f", {quarantined} in quarantine for review" if quarantined else "")
                    + "."
                )
                notifications.notify_permission(db, "library.manage", "library", "Inbox processed", body,
                                                data={"kind": "inbox", "run_id": str(run.id)}, group_key="inbox")  # fmt: skip
            db.commit()
    finally:
        redis.delete(_LOCK)
    if counts:
        logger.info("inbox run finished", extra=counts)
    return counts


# --- reading ------------------------------------------------------------------------------------------------------


def delete_preview(db: Session, run: InboxRun) -> None:
    if not run.dry_run:
        raise Conflict(
            "Only previews can be deleted; real runs stay in the journal (roll them back instead)."
        )
    if run.status in ("queued", "running"):
        raise Conflict("Wait until the preview has finished.")
    db.delete(run)
    db.flush()


def expire_previews(db: Session, *, days: int = 30) -> int:
    from datetime import timedelta

    from sqlalchemy import delete

    result = db.execute(delete(InboxRun).where(InboxRun.dry_run.is_(True), InboxRun.status.in_(("completed", "failed")),
                                               InboxRun.created_at < utcnow() - timedelta(days=days)))  # fmt: skip
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def get_run(db: Session, run_id: uuid.UUID) -> InboxRun:
    run = db.get(InboxRun, run_id)
    if run is None:
        raise NotFound("Inbox run not found.")
    return run


def get_item(db: Session, item_id: uuid.UUID) -> InboxItem:
    item = db.get(InboxItem, item_id)
    if item is None:
        raise NotFound("Inbox item not found.")
    return item


def list_runs(db: Session, *, limit: int, offset: int) -> tuple[list[InboxRun], int]:
    total = db.scalar(select(func.count()).select_from(InboxRun)) or 0
    rows = db.scalars(select(InboxRun).order_by(InboxRun.created_at.desc()).limit(limit).offset(offset))
    return list(rows), int(total)


def list_items(db: Session, *, run_id: uuid.UUID | None, status: str | None, reason: str | None, limit: int,
               offset: int) -> tuple[list[InboxItem], int]:  # fmt: skip
    base = select(InboxItem)
    if run_id is not None:
        base = base.where(InboxItem.run_id == run_id)
    else:  # outside one run's report, previews (which changed nothing) are left out
        base = base.join(InboxRun, InboxRun.id == InboxItem.run_id).where(InboxRun.dry_run.is_(False))
    if status:
        base = base.where(InboxItem.status == status)
    if reason:
        base = base.where(InboxItem.reason == reason)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = db.scalars(
        base.order_by(InboxItem.created_at.desc(), InboxItem.source_path).limit(limit).offset(offset)
    )
    return list(rows), int(total)


def status(db: Session) -> dict[str, Any]:
    cfg = settings(db)
    root = inbox_dir()
    result = scan(cfg, record_sizes=False, limit=10000) if root.is_dir() else Scan([], [], {}, 0)
    pending = [f for f in result.ready if not already_handled(db, f)]
    last = db.scalar(
        select(InboxRun).where(InboxRun.dry_run.is_(False)).order_by(InboxRun.created_at.desc()).limit(1)
    )
    quarantined = db.scalar(
        select(func.count()).select_from(InboxItem).join(InboxRun, InboxRun.id == InboxItem.run_id)
        .where(InboxItem.status == "quarantined", InboxRun.dry_run.is_(False))
    ) or 0  # fmt: skip
    return {
        "enabled": cfg.enabled, "mode": cfg.mode, "path": str(root), "exists": root.is_dir(),
        "writable": root.is_dir() and os.access(root, os.W_OK), "quarantine_path": str(quarantine_dir()),
        "pending": {"ready": len(pending), "waiting": len(result.waiting), "other_files": result.other,
                    "bytes": sum(f.size for f in pending + result.waiting)},
        "quarantined": int(quarantined), "problems": problems(db),
        "last_run_id": last.id if last else None, "last_run_at": last.finished_at if last else None,
    }  # fmt: skip


# --- quarantine actions -------------------------------------------------------------------------------------------


def _quarantined_file(item: InboxItem) -> Path:
    if item.status != "quarantined" or not item.quarantine_path:
        raise Conflict("This file is not in quarantine.")
    path = safe_join(quarantine_dir(), item.quarantine_path)
    if not path.is_file():
        raise Conflict("The quarantined file is no longer there.")
    return path


def retry(db: Session, item: InboxItem, overrides: Overrides) -> InboxItem:
    """Process a quarantined file again (optionally with corrected details or allowances)."""
    from sonara.services.recognition.service import settings as recognition_settings

    path = _quarantined_file(item)
    run = db.get(InboxRun, item.run_id)
    assert run is not None
    st = path.stat()
    found = Found(path, item.source_path, item.batch, st.st_size, _mtime(st.st_mtime))
    item.reason = item.error = None
    item.status = "planned"
    process_file(db, settings(db), recognition_settings(db), run, item, found, set(), dry_run=False,
                 overrides=overrides, in_quarantine=True)  # fmt: skip
    if item.status == "imported":
        item.quarantine_path = None
    elif item.status != "quarantined":
        item.status = "quarantined"  # the file is still in quarantine; the reason and error say why
    db.flush()
    return item


def restore(db: Session, item: InboxItem) -> InboxItem:
    """Put a quarantined file back where it was in the inbox."""
    path = _quarantined_file(item)
    relative = organize.unique_path(inbox_dir(), item.source_path)
    fileops.transfer(path, safe_join(inbox_dir(), relative), "move", expected=item.sha256)
    item.status, item.quarantine_path = "restored", None
    db.flush()
    return item


def delete_file(db: Session, item: InboxItem) -> InboxItem:
    """Permanently delete a quarantined file (an explicit decision by a person)."""
    _quarantined_file(item).unlink()
    item.status, item.quarantine_path = "deleted", None
    db.flush()
    return item


# --- rollback -----------------------------------------------------------------------------------------------------


def _undo_import(db: Session, item: InboxItem) -> None:
    root = db.get(LibraryRoot, item.destination_root_id) if item.destination_root_id else None
    if root is None or not item.destination_path:
        raise Conflict("The destination library is gone.")
    target = safe_join(Path(root.path), item.destination_path)
    source = safe_join(inbox_dir(), item.source_path)
    if item.operation == "move":
        if source.exists():
            raise Conflict("A file is already back at the original place.")
        if target.exists():
            fileops.transfer(target, source, "move", expected=item.sha256)
    elif target.exists():
        if item.sha256 and fileops.checksum(target) != item.sha256:
            raise Conflict("The imported file has changed since; it was left in place.")
        target.unlink()  # the copy Sonara made; the original never left the inbox
    audio = db.get(AudioFile, item.audio_file_id) if item.audio_file_id else None
    if audio is not None:
        track_id = audio.track_id
        db.delete(audio)
        db.flush()
        track = db.get(Track, track_id) if track_id else None
        if track is not None:
            others = db.scalar(
                select(func.count()).select_from(AudioFile).where(AudioFile.track_id == track.id)
            )
            if others:
                refresh_availability(db, [track.id])
            else:
                album_ids = [track.album_id] if track.album_id else []
                artist_ids = list(set(role_ids(track, "primary")) | set(role_ids(track, "featured")))
                db.delete(track)
                db.flush()
                prune_entities(db, album_ids=album_ids, artist_ids=artist_ids)
    item.status = "rolled_back"


def _undo_quarantine(item: InboxItem) -> None:
    if not item.quarantine_path:
        item.status = "rolled_back"
        return
    path = safe_join(quarantine_dir(), item.quarantine_path)
    source = safe_join(inbox_dir(), item.source_path)
    if path.exists():
        if source.exists():
            if (
                item.sha256
                and fileops.checksum(path) == item.sha256
                and fileops.checksum(source) == item.sha256
            ):
                path.unlink()  # a quarantine copy of a file that never left the inbox
            else:
                raise Conflict("A different file is now at the original place.")
        else:
            fileops.transfer(path, source, "move", expected=item.sha256)
    item.status, item.quarantine_path = "rolled_back", None


def rollback(db: Session, run: InboxRun) -> dict[str, int]:
    """Undo a run from its journal: imported files go back to the inbox (or Sonara's copies are removed) and
    leave the library; quarantined files return too. Rolled-back files aren't processed again until they change."""
    if run.dry_run:
        raise Conflict("A preview didn't change anything.")
    if run.status in ("queued", "running"):
        raise Conflict("Wait until the run has finished.")
    undone = kept = 0
    items = db.scalars(select(InboxItem).where(InboxItem.run_id == run.id, InboxItem.status.in_(("imported", "quarantined")))
                       .order_by(InboxItem.created_at.desc()))  # fmt: skip
    for item in list(items):
        try:
            with db.begin_nested():
                if item.status == "imported":
                    _undo_import(db, item)
                else:
                    _undo_quarantine(item)
            undone += 1
        except (Conflict, OSError, fileops.TransferError) as exc:
            item.error = f"Not rolled back: {exc}"[:1000]
            kept += 1
    if not kept:
        run.status = "rolled_back"
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db)
    db.flush()
    return {"rolled_back": undone, "kept": kept}


# --- templates ----------------------------------------------------------------------------------------------------


def preview_template(db: Session, template: str) -> list[dict[str, str]]:
    """Where a few library tracks would go under ``template`` (validated first)."""
    from sonara.models import Album, Artist
    from sonara.services.settings import validate_template

    try:
        template = validate_template(template)
    except ValueError as exc:
        raise ValidationFailed({"template": [str(exc)]}) from exc
    out = []
    tracks = db.scalars(
        select(Track).where(Track.available.is_(True)).order_by(Track.added_at.desc()).limit(6)
    )
    for track in tracks:
        names = dict(
            db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(role_ids(track, "primary")))).all()
        )
        album = db.get(Album, track.album_id) if track.album_id else None
        album_artist = db.get(Artist, album.album_artist_id) if album else None
        audio = track.primary_audio_file
        facts = Facts(
            title=track.title, artists=list(names.values()), album_artists=[album_artist.name] if album_artist else [],
            album=album.title if album else None, track=track.track_number, disc=track.disc_number,
            disc_total=album.total_discs if album else None, year=track.release_year,
            codec=audio.codec if audio else "", bitrate=audio.bitrate_kbps if audio else None,
            lossless=bool(audio and audio.lossless),
            recording_id=str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
        )  # fmt: skip
        extension = PurePosixPath(audio.relative_path).suffix if audio else ".flac"
        out.append({"track_id": str(track.id), "title": track.title,
                    "path": routing.render(template, facts, extension, added=utcnow().date().isoformat())})  # fmt: skip
    return out


def schedule_interval(cfg: InboxSettings) -> int:
    return INTERVALS.get(cfg.mode, 300)
