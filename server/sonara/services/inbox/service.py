"""The Sonara Inbox runner: find complete files, identify, route, organize, import, report, and undo.

Sonara watches the main inbox (``SONARA_INBOX_DIR``) and any extra watched folders. For every file in them that
is complete and not handled before:

1. wait until it is complete: seen twice with the same size and modification time, ``stable_seconds`` apart (and
   unchanged by its own clock for as long), or its folder has ``marker_name``,
2. tell its kind: audio, a music video (it has a video stream), a sidecar left alone, or unsupported,
3. read its tags and technical details (unreadable files go to quarantine as ``corrupt``),
4. compute its SHA-256 checksum and Chromaprint fingerprint,
5. look for the same file or recording in the library (tier 1 and 2 duplicates); a recording that sounds like a
   library track but says it is another version of it (a remaster, a clean or radio edit…, by its title and tags
   against the track's versions) is a related recording, not a duplicate, and is imported,
6. identify it by fingerprint when its tags don't say what it is (uncertain matches go to quarantine as
   ``uncertain_metadata`` with their candidates),
7. look it up on MusicBrainz by recording id or ISRC, for the album, album artist, release type and year,
8. give files of one album (same folder, or its disc folders) the same album artist, compilation, disc count,
   year, genre (by the genre taxonomy), destination library and template,
9. choose the destination library (routing rules, then the folder's and the inbox's default; a library that
   can't receive files is skipped) and render the folder template,
10. refuse unsafe or conflicting destinations, check permissions,
11. record the plan in the journal (``inbox_items``), then copy/move/link with verification,
12. catalog the file (music videos through the videos service), apply the identity, and report.

Files that can't be classified safely go to the quarantine folder with a reason. A preview runs the decisions
without touching anything, including the disk space every destination needs. Every imported file can be rolled
back from the journal.

Phase 31 (Sonara Storage): the destination library passes through ``storage.routing.choose_root``. A library on a
remote storage location receives the file with ``media.store_new`` (a verified upload; move and copy work, hard
links and reflinks become copies), the existing-file check asks the bucket, the duplicate check never downloads
library files to compare (remote files count only when their checksum is known), the file is cataloged from the
local copy it was uploaded from, and ``storage.routing.after_import`` runs for every imported file.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, PathNotAllowed, ValidationFailed
from sonara.core.paths import paths_overlap, safe_join, sanitize_component
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import (
    AudioFile,
    Genre,
    InboxItem,
    InboxRun,
    LibraryRoot,
    RecordingFingerprint,
    ScheduledTask,
    Track,
    TrackRecognition,
    User,
    WatchedFolder,
)
from sonara.services.analysis import fingerprint as fp
from sonara.services.inbox import fileops, kinds, routing
from sonara.services.inbox.routing import Facts
from sonara.services.library import organize
from sonara.services.library.catalog import (
    prune_entities,
    refresh_availability,
    role_ids,
    title_from_filename,
)
from sonara.services.library.tags import AudioMetadata, UnreadableAudio, read_metadata
from sonara.services.library.text import fold
from sonara.services.recognition.base import (
    UNKNOWN_ARTISTS,
    Candidate,
    RecognitionError,
    RecognitionUnavailable,
    Sample,
    junk_title,
)
from sonara.services.storage import routing as storage_routing

if TYPE_CHECKING:
    from sonara.services.metadata.genres import GenreIndex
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
# Reasons a quarantined file can have. ``no_library`` items stay "failed" in the inbox (nothing is wrong with the
# file; it is tried again once a library can receive it), so the quarantine dashboard doesn't offer it.
QUARANTINE_REASONS = tuple(r for r in REASONS if r != "no_library")
# continuous: filesystem events (see watch.py) plus this check every minute as the safety net
INTERVALS = {"continuous": 60, "every_5_minutes": 300, "hourly": 3600, "daily": 86400}
_LOCK = "inbox:runner"
_SEEN = "inbox:seen:"  # + folder key: relative path -> "size:mtime_ns:first seen (epoch s)"
_DISC_FOLDER = re.compile(r"^(?:cd|disc|disk|dvd|side)\s*[-_.]?\s*\d{1,2}\b", re.IGNORECASE)
_clock = time.time  # tests move it forward


def settings(db: Session) -> InboxSettings:
    from sonara.services.settings import InboxSettings, get_group

    return get_group(db, "inbox", InboxSettings)


def _version_templates(db: Session) -> dict[str, str]:
    """The folder templates of version types (library settings), which the Inbox uses too."""
    from sonara.services.settings import LibrarySettings, get_group

    return get_group(db, "library", LibrarySettings).version_templates


def inbox_dir() -> Path:
    return get_settings().resolved_inbox_dir


def quarantine_dir() -> Path:
    return get_settings().resolved_quarantine_dir / "inbox"


# --- folders ----------------------------------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Folder:
    """A folder Sonara watches: the main inbox (``id`` None) or a watched folder."""

    id: uuid.UUID | None
    name: str
    path: Path
    enabled: bool
    mode: str
    operation: str
    default_root_id: str | None

    @property
    def key(self) -> str:
        return "main" if self.id is None else str(self.id)

    @property
    def stored_path(self) -> str | None:
        """What journal items remember (the main inbox follows ``SONARA_INBOX_DIR`` instead)."""
        return None if self.id is None else str(self.path)


def main_folder(cfg: InboxSettings) -> Folder:
    return Folder(None, "Inbox", inbox_dir(), cfg.enabled, cfg.mode, cfg.operation, cfg.default_root_id)


def _folder(row: WatchedFolder) -> Folder:
    return Folder(row.id, row.name, Path(row.path), row.enabled, row.mode, row.operation,
                  str(row.default_root_id) if row.default_root_id else None)  # fmt: skip


def folders(db: Session, cfg: InboxSettings) -> list[Folder]:
    """The main inbox, then the watched folders by name."""
    rows = db.scalars(select(WatchedFolder).order_by(WatchedFolder.name, WatchedFolder.id))
    return [main_folder(cfg), *(_folder(r) for r in rows)]


def folder_for(db: Session, cfg: InboxSettings, folder_id: uuid.UUID | None) -> Folder:
    if folder_id is None:
        return main_folder(cfg)
    row = db.get(WatchedFolder, folder_id)
    if row is None:
        raise NotFound("Watched folder not found.")
    return _folder(row)


def source_root(item: InboxItem) -> Path:
    """The inbox folder an item's file came from."""
    return Path(item.folder_path) if item.folder_path else inbox_dir()


def _item_folder(db: Session, cfg: InboxSettings, item: InboxItem) -> Folder:
    if item.folder_id is not None and (row := db.get(WatchedFolder, item.folder_id)) is not None:
        return _folder(row)
    if item.folder_path:  # its watched folder was removed: use its place with the inbox's settings
        return Folder(None, "Removed folder", Path(item.folder_path), False, "manual", cfg.operation, None)
    return main_folder(cfg)


# --- finding files ----------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Found:
    path: Path
    relative: str
    batch: str
    size: int
    mtime: datetime
    kind: str = "media"  # media (audio or video, decided while processing) | unsupported


@dataclass(slots=True)
class Scan:
    ready: list[Found]
    waiting: list[Found]
    images: dict[str, list[Path]]  # source folder (relative) -> cover images
    other: int  # files that are left in place (sidecars, and unsupported files unless they're quarantined)
    next_check: float | None = None  # when a waiting batch could be complete (epoch seconds)


def _mtime(value: float) -> datetime:
    return datetime.fromtimestamp(value, UTC).replace(microsecond=0)


def _observe(key: str, current: dict[str, str], *, complete: bool,
             now: float) -> dict[str, tuple[float, bool]]:  # fmt: skip
    """Remember what a scan saw (size and modification time per file) and say, per file, since when it has
    looked exactly like this and whether it changed since the last look. Without Redis every file is new."""
    stored: dict[str, str] = {}
    redis = None
    try:
        redis = get_redis()
        raw = redis.hgetall(_SEEN + key)
        stored = {(k.decode() if isinstance(k, bytes) else str(k)): (v.decode() if isinstance(v, bytes) else str(v))
                  for k, v in raw.items()}  # fmt: skip
    except Exception:
        logger.debug("could not read inbox observations", exc_info=True)
    out: dict[str, tuple[float, bool]] = {}
    changed: dict[str, str] = {}
    for relative, signature in current.items():
        previous = stored.get(relative)
        if previous is not None and previous.rsplit(":", 1)[0] == signature:
            try:
                out[relative] = (float(previous.rsplit(":", 1)[1]), False)
                continue
            except ValueError:
                pass
        out[relative] = (now, previous is not None)
        changed[relative] = f"{signature}:{now:.0f}"
    gone = [k for k in stored if k not in current] if complete else []
    if redis is not None and (changed or gone):
        try:
            pipe = redis.pipeline()
            if changed:
                pipe.hset(_SEEN + key, mapping=changed)  # type: ignore[arg-type]
            if gone:
                pipe.hdel(_SEEN + key, *gone)
            pipe.expire(_SEEN + key, 7 * 86400)
            pipe.execute()
        except Exception:
            logger.debug("could not remember inbox observations", exc_info=True)
    return out


def scan(cfg: InboxSettings, folder: Folder | None = None, *, limit: int = 50000) -> Scan:
    """Every file to handle in a folder, split into complete (``ready``) and still arriving (``waiting``).

    A file is complete when it was seen with the same size and modification time ``stable_seconds`` ago and its
    whole top-level folder is unchanged for as long (files copied with their old times can't fool that), or —
    with ``readiness: "marker"`` — when its top-level folder has the marker and it didn't change since the last
    look."""
    folder = folder or main_folder(cfg)
    root = folder.path
    result = Scan([], [], {}, 0)
    if not root.is_dir():
        return result
    now = _clock()
    batches: dict[str, list[Found]] = {}
    marked: set[str] = set()
    newest: dict[str, float] = {}
    current: dict[str, str] = {}
    count = 0
    complete = True
    for directory, subfolders, files in os.walk(root, followlinks=False):
        subfolders[:] = sorted(
            f for f in subfolders if not f.startswith(".") and not os.path.islink(os.path.join(directory, f))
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
            kind = kinds.by_name(name)
            if kind == "media" or (kind == "unsupported" and cfg.unsupported == "quarantine"):
                relative = f"{rel_dir}/{name}" if rel_dir else name
                batches.setdefault(key, []).append(
                    Found(path, relative, batch, st.st_size, _mtime(st.st_mtime), kind)
                )
                current[relative] = f"{st.st_size}:{st.st_mtime_ns}"
                count += 1
            elif suffix in IMAGE_SUFFIXES and path.stem.lower() in COVER_NAMES:
                result.images.setdefault(rel_dir, []).append(path)
            else:
                result.other += 1
            if count >= limit:
                complete = False
                break
        if count >= limit:
            complete = False
            break
    seen = _observe(folder.key, current, complete=complete, now=now)
    wait = cfg.stable_seconds
    for key, entries in batches.items():
        changed = any(seen[f.relative][1] for f in entries)
        if cfg.readiness == "marker":
            ready = (key if not key.startswith("/") else "") in marked and not changed
            due = None
        else:
            settled = max([seen[f.relative][0] for f in entries] + [newest.get(key, now)])
            ready = now - settled >= wait
            due = settled + wait
        (result.ready if ready else result.waiting).extend(entries)
        if not ready and due is not None:
            result.next_check = due if result.next_check is None else min(result.next_check, due)
    return result


def already_handled(db: Session, found: Found, folder: Folder | None = None) -> bool:
    # by the folder's place, so a watched folder removed and added again doesn't handle its leftovers twice
    place = (
        InboxItem.folder_path == folder.stored_path
        if folder is not None and folder.id is not None
        else (InboxItem.folder_id.is_(None) & InboxItem.folder_path.is_(None))
    )
    count = db.scalar(
        select(func.count())
        .select_from(InboxItem)
        .join(InboxRun, InboxRun.id == InboxItem.run_id)
        .where(InboxRun.dry_run.is_(False), place, InboxItem.source_path == found.relative,
               InboxItem.size_bytes == found.size, InboxItem.mtime == found.mtime, InboxItem.status.in_(DONE))
    )  # fmt: skip
    return bool(count)


def _internal_dirs() -> list[tuple[str, Path]]:
    s = get_settings()
    return [("the quarantine folder", s.resolved_quarantine_dir), ("the music videos folder", s.resolved_videos_dir),
            ("Sonara's configuration", s.resolved_config_dir), ("the artwork folder", s.resolved_artwork_dir),
            ("the cache", s.resolved_cache_dir), ("the backups folder", s.resolved_backup_dir)]  # fmt: skip


def folder_problems(db: Session, folder: Folder, others: list[Folder]) -> list[str]:
    """Reasons a folder can't be processed safely (it must stay separate from libraries and Sonara's folders)."""
    found = []
    label = "The inbox" if folder.id is None else f"The watched folder '{folder.name}'"
    for library in db.scalars(select(LibraryRoot)):
        if library.path.startswith("storage://"):  # a remote library has no folder to overlap
            continue
        if paths_overlap(folder.path, Path(library.path)):
            found.append(f"{label} ({folder.path}) overlaps the library '{library.name}' ({library.path}).")
    for name, path in _internal_dirs():
        if paths_overlap(folder.path, path):
            found.append(f"{label} ({folder.path}) and {name} ({path}) overlap.")
    for other in others:
        if other.id != folder.id and paths_overlap(folder.path, other.path):
            found.append(f"{label} overlaps the inbox folder '{other.name}' ({other.path}).")
    return found


def problems(db: Session, folder: Folder | None = None) -> list[str]:
    """Reasons the main inbox (or ``folder``) can't run safely."""
    cfg = settings(db)
    every = folders(db, cfg)
    return folder_problems(db, folder or every[0], every)


# --- deciding ---------------------------------------------------------------------------------------------------


def poor_tags(meta: AudioMetadata) -> bool:
    return (
        not meta.title
        or junk_title(meta.title)
        or not meta.artists
        or all(fold(a) in UNKNOWN_ARTISTS for a in meta.artists)
    )


def facts_from(meta: AudioMetadata, filename: str) -> Facts:
    facts = Facts(
        title=meta.title or title_from_filename(filename), artists=list(meta.artists),
        album_artists=list(meta.album_artists), album=meta.album, track=meta.track_number,
        track_total=meta.track_total, disc=meta.disc_number, disc_total=meta.disc_total, year=meta.year,
        genres=list(meta.genres), language=meta.languages[0] if meta.languages else None, codec=meta.codec,
        bitrate=meta.bitrate_kbps, lossless=meta.lossless, compilation=meta.compilation,
        release_types=list(meta.release_types), recording_id=meta.mb_recording_id,
    )  # fmt: skip
    facts.refresh_album_type()
    return facts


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


def _candidate_values(candidate: dict[str, Any]) -> dict[str, Any]:
    """What applying a candidate writes: its values, or at least its title, artist and album."""
    values = {k: v for k, v in dict(candidate.get("values") or {}).items() if v not in (None, "", [])}
    if not values:
        values = {k: v for k, v in {"title": candidate.get("title"),
                                    "artists": [candidate["artist"]] if candidate.get("artist") else None,
                                    "album": candidate.get("album"),
                                    "mb_recording_id": candidate.get("recording_id")}.items() if v}  # fmt: skip
    return values


def _checksum_same_size(db: Session, size: int, digest: bytes) -> uuid.UUID | None:
    """Library files of exactly this size whose checksum isn't known yet: compute it now (there are few)."""
    candidates = db.scalars(
        select(AudioFile).join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
        .where(AudioFile.size_bytes == size, AudioFile.content_hash.is_(None), AudioFile.status == "present",
               AudioFile.track_id.is_not(None),
               ~LibraryRoot.path.startswith("storage://"))  # remote files aren't downloaded to compare
        .limit(20)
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


def other_version(
    db: Session, track_id: uuid.UUID, title: str | None, tags: dict[str, Any]
) -> dict[str, Any] | None:
    """Phase 33 (§48.7): when a file that sounds like a library track (tier 2) says it is another version of it, the
    versions it and the track have; None when they're the same version (a duplicate after all). Its versions come
    from its title and tags, the track's from its title markers and version types, in one vocabulary."""
    from sonara.services.library.duplicates import canonical_versions
    from sonara.services.library.text import version_tags
    from sonara.services.versions import detect
    from sonara.services.versions import service as versions

    track = db.get(Track, track_id)
    if track is None:
        return None
    said = detect.parse(title).slugs | {d.slug for d in detect.from_tags(tags or {}).versions}
    incoming = canonical_versions(version_tags(title), sorted(said))
    library = canonical_versions(
        list(track.version_tags or []), versions.known_types(db, [track]).get(track.id, [])
    )
    if incoming == library:
        return None
    return {"track_id": str(track.id), "versions": list(incoming), "library_versions": list(library)}


class _Retry(Exception):
    """A provider is unavailable: leave the file in the inbox and try again next run."""


def identify(db: Session, rcfg: RecognitionSettings, path: Path, digest: bytes, raw: Any,
             duration: float) -> tuple[Candidate | None, list[Candidate], str]:  # fmt: skip
    """(the match to use, every candidate, the decision: matched | review | no_match)."""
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
    decision = recognition.decide(candidates, rcfg)
    best = candidates[0] if candidates and decision == "matched" else None
    return best, candidates, decision


def _usable(root: LibraryRoot | None) -> bool:
    return root is not None and root.managed and not root.read_only and root.enabled


def choose_root(db: Session, cfg: InboxSettings, facts: Facts, folder: Folder,
                override: uuid.UUID | None = None) -> tuple[LibraryRoot | None, str | None, list[dict[str, Any]]]:  # fmt: skip
    """(library, rule name, skipped destinations). Matching rules by priority, then the folder's default library,
    then the inbox's; a library that can't receive files (missing, disabled, read-only, not managed) is skipped.
    Without any default configured, the first writable managed library is used."""
    skipped: list[dict[str, Any]] = []
    if override is not None:
        root = db.get(LibraryRoot, override)
        return (root if _usable(root) else None), None, skipped
    for root_id, rule in routing.destinations(cfg, facts, folder_default=folder.default_root_id):
        root = db.get(LibraryRoot, root_id)
        if _usable(root):
            return root, rule, skipped
        skipped.append({"rule": rule, "root_id": str(root_id),
                        "problem": "missing" if root is None else "can't receive files"})  # fmt: skip
    if not folder.default_root_id and not cfg.default_root_id:
        root = db.scalar(select(LibraryRoot).where(LibraryRoot.managed.is_(True), LibraryRoot.enabled.is_(True),
                                                   LibraryRoot.read_only.is_(False)).order_by(LibraryRoot.name).limit(1))  # fmt: skip
        if root is not None:
            return root, None, skipped
    return None, None, skipped


def _writable(path: Path) -> bool:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return os.access(probe, os.W_OK)


def _device(path: Path) -> int | None:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return os.stat(probe).st_dev
    except OSError:
        return None


def _same_device(source: Path, target: Path) -> bool | None:
    a, b = _device(source), _device(target)
    return None if a is None or b is None else a == b


# --- MusicBrainz and the genre taxonomy -------------------------------------------------------------------------


def lookup_musicbrainz(db: Session, meta: AudioMetadata | None, facts: Facts,
                       recognized: dict[str, Any] | None) -> dict[str, Any] | None:  # fmt: skip
    """Look the file up on MusicBrainz by recording id (its tags or the recognized recording) or ISRC, when the
    library's enrichment uses MusicBrainz. Fills what the tags lack (album, album artist, release type, year,
    track and disc numbers, genres); returns what was looked up for the journal."""
    from sonara.providers.metadata import musicbrainz as mb
    from sonara.services import matching
    from sonara.services.metadata import enrichment

    cfg = enrichment.config(db)
    if not cfg.musicbrainz:
        return None
    recording_id = (recognized or {}).get("recording_id") or facts.recording_id
    isrc = meta.isrc if meta else None
    rec = None
    method = None
    try:
        if recording_id and routing._uuid(str(recording_id)) is not None:
            rec, method = mb.lookup_recording(str(recording_id), contact=cfg.contact), "recording_id"
        if rec is None and isrc:
            title = fold(matching.core_title(facts.title) or facts.title)
            found = mb.lookup_isrc(isrc, contact=cfg.contact)
            rec = next((r for r in found if fold(matching.core_title(r.title) or r.title) == title),
                       found[0] if len(found) == 1 else None)  # fmt: skip
            method = "isrc"
        if rec is None:
            return None
        release = enrichment.pick_release(rec, facts.album, prefer_id=meta.mb_release_id if meta else None,
                                          track_total=facts.track_total)  # fmt: skip
        info = mb.lookup_release(release.id, contact=cfg.contact) if release else None
    except mb.MusicBrainzError as exc:
        return {"error": str(exc)[:300]}
    values = enrichment.values_from(rec, release, info, isrc)
    filled: list[str] = []

    def fill(name: str, current: Any, new: Any) -> Any:
        if new in (None, "", []) or current not in (None, "", []):
            return current
        filled.append(name)
        return new

    facts.album = fill("album", facts.album, values.get("album"))
    facts.album_artists = fill("album_artists", facts.album_artists, values.get("album_artists") or [])
    facts.year = fill("year", facts.year, values.get("year"))
    facts.track = fill("track", facts.track, values.get("track_number"))
    facts.track_total = fill("track_total", facts.track_total, values.get("track_total"))
    facts.disc = fill("disc", facts.disc, values.get("disc_number"))
    facts.disc_total = fill("disc_total", facts.disc_total, values.get("disc_total"))
    facts.genres = fill("genres", facts.genres, values.get("genres") or [])
    facts.language = fill("language", facts.language, values.get("language"))
    facts.recording_id = fill("recording_id", facts.recording_id, values.get("mb_recording_id"))
    if values.get("compilation") and not facts.compilation:
        facts.compilation = True
        filled.append("compilation")
    if release is not None and not facts.release_types:
        primary = (info.primary_type if info else None) or release.primary_type
        secondary = info.secondary_types if info else release.secondary_types
        facts.release_types = [t.lower() for t in [primary, *secondary] if t]
        if facts.release_types:
            filled.append("release_types")
    facts.refresh_album_type()
    return {"method": method, "recording_id": rec.id, "release_id": release.id if release else None,
            "filled": filled}  # fmt: skip


@dataclass(slots=True)
class Taxonomy:
    """The genre taxonomy: spelling keys and aliases to genres, and their names."""

    index: GenreIndex
    names: dict[uuid.UUID, str]

    @classmethod
    def load(cls, db: Session) -> Taxonomy:
        from sonara.services.metadata.genres import GenreIndex

        names = {gid: str(name) for gid, name in db.execute(select(Genre.id, Genre.name)).all()}
        return cls(GenreIndex.load(db), names)

    def keys(self, values: list[str]) -> list[str]:
        """Spelling keys of these genres and of every parent genre above them."""
        from sonara.services.metadata.genres import genre_key

        out: list[str] = []
        for value in values:
            key = genre_key(value)
            if key and key not in out:
                out.append(key)
            genre_id = self.index.keys.get(key)
            seen: set[uuid.UUID] = set()
            while genre_id is not None and genre_id not in seen:
                seen.add(genre_id)
                genre_id = self.index.parents.get(genre_id)
                parent = self.names.get(genre_id) if genre_id is not None else None
                if parent and (parent_key := genre_key(parent)) not in out:
                    out.append(parent_key)
        return out


def canonical_genres(taxonomy: Taxonomy | None, values: list[str]) -> list[str]:
    """Genre spellings as the taxonomy names them ("hip hop" -> "Hip-Hop", aliases to their genre); ignored
    spellings are dropped and unknown ones kept as written."""
    from sonara.services.metadata.genres import display_name, genre_key, split_values

    if taxonomy is None:
        return values
    out: list[str] = []
    for value in split_values(values):
        key = genre_key(value)
        if key in taxonomy.index.keys:
            genre_id = taxonomy.index.keys[key]
            if genre_id is None:
                continue  # a spelling the taxonomy ignores
            value = taxonomy.names.get(genre_id, value)
        else:
            value = display_name(value)
        if value not in out:
            out.append(value)
    return out


# --- processing one file ----------------------------------------------------------------------------------------


@dataclass(slots=True)
class Overrides:
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    root_id: uuid.UUID | None = None
    allow_duplicate: bool = False
    allow_unidentified: bool = False
    candidate: dict[str, Any] | None = None  # a recognition candidate a person picked (quarantine review)


@dataclass(slots=True)
class Context:
    """What one run (or one retry) works with."""

    cfg: InboxSettings
    rcfg: RecognitionSettings
    run: InboxRun
    folder: Folder
    dry_run: bool
    claimed: set[tuple[str, str]] = field(default_factory=set)
    genres: Taxonomy | None = None
    videos_enabled: bool = True


@dataclass(slots=True)
class Analysis:
    """A file whose kind, identity and duplicates are known, waiting for its destination."""

    item_id: uuid.UUID
    found: Found
    kind: str  # audio | video
    facts: Facts
    raw: Any = None
    duration: float = 0.0
    recognized: dict[str, Any] | None = None
    album_key: tuple[str, str] | None = None
    forced_root: tuple[uuid.UUID, str | None] | None = None
    forced_template: str | None = None
    album_group: dict[str, Any] | None = None
    skipped: list[dict[str, Any]] = field(default_factory=list)  # destinations the album decision passed over


def _quarantine(ctx: Context, item: InboxItem, found: Found, reason: str, error: str | None, *,
                in_quarantine: bool) -> InboxItem:  # fmt: skip
    item.reason, item.error = reason, (error or None) and error[:1000]
    details = dict(item.details or {})
    if not in_quarantine:
        details["quarantine_operation"] = ctx.cfg.quarantine_operation
        details["same_device"] = _same_device(found.path, quarantine_dir())
    if not ctx.dry_run and not in_quarantine:
        stamp = (ctx.run.started_at or utcnow()).strftime("%Y%m%d")
        prefix = f"{stamp}/" if ctx.folder.id is None else f"{stamp}/{sanitize_component(ctx.folder.name)}/"
        relative = organize.unique_path(quarantine_dir(), prefix + found.relative)
        destination = safe_join(quarantine_dir(), relative)
        try:
            details["quarantine_operation"] = fileops.transfer(
                found.path, destination, ctx.cfg.quarantine_operation, expected=item.sha256
            )
        except (OSError, fileops.TransferError) as exc:
            item.details = details
            item.status, item.error = "failed", f"Could not move the file to quarantine: {exc}"[:1000]
            return item
        item.quarantine_path = relative
    item.details = details
    item.status = "quarantined"
    return item


def _unsupported(
    ctx: Context, item: InboxItem, found: Found, error: str, *, in_quarantine: bool
) -> InboxItem:
    item.kind = "other"
    if ctx.cfg.unsupported == "quarantine" or in_quarantine:
        return _quarantine(ctx, item, found, "unsupported", error, in_quarantine=in_quarantine)
    item.status, item.reason, item.error = "skipped", "unsupported", error[:1000]
    return item


def _video_facts(path: Path) -> Facts:
    from sonara.services.videos.service import _guess

    meta = None
    with contextlib.suppress(Exception):  # a container Mutagen can't read: the file name says enough
        meta = read_metadata(path)
    artist, title = _guess(path)
    return Facts(title=(meta.title if meta and meta.title else title) or path.stem,
                  artists=list(meta.artists) if meta and meta.artists else ([artist] if artist else []),
                  year=meta.year if meta else None, genres=list(meta.genres) if meta else [],
                  codec=meta.codec if meta else "", kind="video")  # fmt: skip


def analyze(db: Session, ctx: Context, item: InboxItem, found: Found, *, overrides: Overrides | None = None,
            in_quarantine: bool = False) -> Analysis | None:  # fmt: skip
    """Steps up to the destination. Returns None when the file's fate is already decided (quarantine, skipped,
    failed); otherwise the item stays "planned" and :func:`place` finishes it."""
    over = overrides or Overrides()

    def quarantine(reason: str, error: str | None = None) -> None:
        _quarantine(ctx, item, found, reason, error, in_quarantine=in_quarantine)

    if found.kind == "unsupported":
        _unsupported(ctx, item, found, f"Sonara can't catalog “{found.path.suffix or found.path.name}” files.",
                     in_quarantine=in_quarantine)  # fmt: skip
        return None
    kind = kinds.media_kind(found.path)
    if kind == "unsupported":
        _unsupported(ctx, item, found, "This file has no stream Sonara can catalog as audio or video.",
                     in_quarantine=in_quarantine)  # fmt: skip
        return None
    if kind == "video":
        item.kind = "video"
        if not ctx.videos_enabled:
            _unsupported(ctx, item, found, "Music videos are turned off in the server settings.",
                         in_quarantine=in_quarantine)  # fmt: skip
            return None
        item.sha256 = fileops.checksum(found.path)
        facts = _video_facts(found.path)
        if over.title:
            facts.title = over.title
        if over.artist:
            facts.artists = [over.artist]
        item.details = {"source": "person" if over.title or over.artist else "tags", "kind": "video",
                        "tags": {"title": facts.title, "artists": facts.artists}, "codec": facts.codec or None}  # fmt: skip
        return Analysis(item.id, found, "video", facts)

    item.kind = "audio"
    try:
        meta = read_metadata(found.path)
    except UnreadableAudio as exc:
        quarantine("corrupt", str(exc))
        return None
    if not meta.duration_ms:
        quarantine("corrupt", "The file has no audio duration.")
        return None
    item.sha256 = fileops.checksum(found.path)
    duration = meta.duration_ms / 1000
    raw = None
    if fp.fpcalc_binary() is not None:
        with contextlib.suppress(fp.FingerprintError):
            duration_fp, raw = fp.fingerprint_file(found.path)
            duration = duration_fp or duration
    facts = facts_from(meta, found.path.name)
    details: dict[str, Any] = {"tags": {"title": meta.title, "artists": meta.artists, "album": meta.album,
                                        "album_artists": meta.album_artists, "year": meta.year,
                                        "release_types": meta.release_types},
                               "source": "tags", "codec": meta.codec, "bitrate": meta.bitrate_kbps,
                               "lossless": meta.lossless}  # fmt: skip
    duplicate = find_duplicate(db, item.sha256, raw, duration, found.size)
    if duplicate is not None:
        item.duplicate_of_track_id, details["duplicate_tier"] = duplicate
    recognized: dict[str, Any] | None = None
    poor = poor_tags(meta)
    uncertain = False
    if over.candidate is not None:
        recognized = {**over.candidate, "values": _candidate_values(over.candidate)}
        _apply_values(facts, recognized["values"])
        if recognized["values"].get("album"):
            facts.album = str(recognized["values"]["album"])
        details["source"], poor = "review", False
        item.score = over.candidate.get("score")
        details["candidates"] = (item.details or {}).get("candidates") or [over.candidate]
    elif over.title or over.artist or over.album:
        _apply_values(facts, {"title": over.title, "artists": [over.artist] if over.artist else None,
                              "album": over.album})  # fmt: skip
        if over.album:
            facts.album = over.album
        details["source"], poor = "person", False
    elif poor and ctx.cfg.identify and raw is not None:
        try:
            best, candidates, decision = identify(db, ctx.rcfg, found.path, item.sha256, raw, duration)
        except _Retry as exc:
            item.status, item.error = "failed", f"Recognition is unavailable, will retry: {exc}"[:1000]
            item.details = details
            return None
        details["candidates"] = [c.to_json() for c in candidates]
        if best is not None:
            recognized = best.to_json()
            _apply_values(facts, best.values)
            details["source"], item.score = "recognition", best.score
        elif decision == "review":
            uncertain = True
            item.score = candidates[0].score
    facts.identified = not poor or recognized is not None
    if facts.kind == "audio" and facts.identified and ctx.cfg.lookup_metadata:
        looked_up = lookup_musicbrainz(db, meta, facts, recognized)
        if looked_up is not None:
            details["musicbrainz"] = looked_up
    facts.genres = canonical_genres(ctx.genres, facts.genres)
    facts.genre_keys = ctx.genres.keys(facts.genres) if ctx.genres is not None else []
    facts.refresh_album_type()
    if duplicate is not None and duplicate[1] == 2:
        # Sounds like a library track but says it's another version of it: related, not a duplicate (imported).
        related = other_version(db, duplicate[0], facts.title, meta.raw)
        if related is not None:
            item.duplicate_of_track_id, duplicate = None, None
            details.pop("duplicate_tier", None)
            details["related_to"] = related
    details["recognized"] = recognized
    details["changes"] = _changes(meta, facts)
    item.details = details
    allow_unknown = over.allow_unidentified or ctx.cfg.unidentified == "import"
    if uncertain and not allow_unknown:
        quarantine("uncertain_metadata", "Recognition found possible matches, but none is certain enough to file "
                                         "it automatically. Pick the right one, or enter the details.")  # fmt: skip
        return None
    if not facts.identified and not allow_unknown:
        quarantine("unknown_recording", "The file's tags don't say what it is and it wasn't recognized.")
        return None
    if duplicate is not None and ctx.cfg.duplicates != "import" and not over.allow_duplicate:
        if ctx.cfg.duplicates == "skip" and not in_quarantine:
            item.status, item.reason = "skipped", "duplicate"
            return None
        quarantine("duplicate", "This recording is already in the library.")
        _offer_quality_candidate(db, ctx, item, meta)
        return None
    return Analysis(item.id, found, "audio", facts, raw, duration, recognized)


def _offer_quality_candidate(db: Session, ctx: Context, item: InboxItem, meta: AudioMetadata) -> None:
    """Phase 36 (decisions 6): a file quarantined as the same recording (fingerprint, tier 2) may be a better copy of
    it, so Sonara Quality offers it as an upgrade candidate (promoted only through its verified pipeline). What the
    Inbox did stays exactly as it was; a problem here is logged, never the Inbox's."""
    if ctx.dry_run or item.status != "quarantined" or (item.details or {}).get("duplicate_tier") != 2:
        return
    try:
        with db.begin_nested():
            from sonara.services.quality import candidates

            candidates.offer_inbox(db, item, meta=meta)
    except Exception:
        logger.warning("could not offer a quarantined file to Sonara Quality", exc_info=True)


def _changes(meta: AudioMetadata, facts: Facts) -> dict[str, list[Any]]:
    pairs = (("title", meta.title, facts.title), ("artists", meta.artists, facts.artists),
             ("album", meta.album, facts.album), ("album_artists", meta.album_artists, facts.album_artists),
             ("year", meta.year, facts.year), ("album_type", None, facts.album_type))  # fmt: skip
    return {
        name: [old, new]
        for name, old, new in pairs
        if old != new and not (old in (None, []) and new in (None, []))
    }


def place(db: Session, ctx: Context, item: InboxItem, analysis: Analysis, *, overrides: Overrides | None = None,
          in_quarantine: bool = False) -> InboxItem:  # fmt: skip
    """Choose the destination, render the template, refuse unsafe destinations and (unless previewing) place and
    catalog the file."""
    from sonara.services.videos.service import videos_dir

    over = overrides or Overrides()
    found, facts = analysis.found, analysis.facts
    details = dict(item.details or {})

    def quarantine(reason: str, error: str) -> InboxItem:
        item.details = details
        return _quarantine(ctx, item, found, reason, error, in_quarantine=in_quarantine)

    root: LibraryRoot | None = None
    if analysis.kind == "video":
        base, rule = videos_dir(), None
        kind, template = routing.template_for(ctx.cfg, facts)
        claim_root = "videos"
    else:
        if analysis.forced_root is not None and over.root_id is None:
            root = db.get(LibraryRoot, analysis.forced_root[0])
            rule = analysis.forced_root[1]
            skipped = analysis.skipped
            if not _usable(root):
                root, rule, skipped = choose_root(db, ctx.cfg, facts, ctx.folder)
            if skipped:
                details["skipped_destinations"] = skipped
        else:
            root, rule, skipped = choose_root(db, ctx.cfg, facts, ctx.folder, over.root_id)
            if skipped:
                details["skipped_destinations"] = skipped
        if root is None:
            item.details = details
            item.status, item.reason = "failed", "no_library"
            item.error = (
                "The library you chose can't receive files." if over.root_id is not None else
                "No library can receive this file: every matching rule's library and the default library are "
                "missing, disabled, read-only or not managed. Choose an enabled, writable *managed* library."
            )  # fmt: skip
            return item
        if over.root_id is None:  # Phase 31: storage routing may place it in another library
            routed = storage_routing.choose_root(db, _route_context(facts, found), default=root)
            root = routed if _usable(routed) else root
        base, claim_root = Path(root.path), str(root.id)
        kind, template = routing.template_for(ctx.cfg, facts, _version_templates(db))
        if analysis.forced_template not in (None, "version") and facts.identified and kind != "version":
            kind = analysis.forced_template
            template = getattr(ctx.cfg.templates, kind, None) or ctx.cfg.templates.default
    relative = routing.render(template, facts, found.path.suffix, added=utcnow().date().isoformat())
    details.update(template=kind, rule=rule)
    if analysis.album_group:
        details["album_group"] = analysis.album_group
    item.destination_root_id = root.id if root is not None else None
    item.destination_path = relative
    if root is not None and root.path.startswith("storage://"):
        return _place_remote(
            db, ctx, item, analysis, root, relative, details, over, in_quarantine=in_quarantine
        )
    target = safe_join(base, relative)
    key = (claim_root, relative.lower())
    if target.exists() or key in ctx.claimed:
        same = (
            target.exists()
            and target.stat().st_size == found.size
            and fileops.checksum(target) == item.sha256
        )
        if same and ctx.cfg.duplicates == "skip" and not in_quarantine:
            item.details = details
            item.status, item.reason = "skipped", "duplicate"
            return item
        return quarantine("duplicate" if same else "conflict",
                          "The same file is already at the destination." if same
                          else f"Another file would be written to {relative}.")  # fmt: skip
    ctx.claimed.add(key)
    operation = "move" if in_quarantine else ctx.folder.operation
    if not _writable(target.parent) or (operation == "move" and not os.access(found.path.parent, os.W_OK)):
        return quarantine("permissions", "Sonara can't write to the destination or remove the original.")
    details["same_device"] = _same_device(found.path, target)
    item.details = details
    item.operation = operation
    if ctx.dry_run:
        item.status = "planned"
        return item
    item.status = "importing"
    db.commit()  # the journal knows about the operation before any file moves
    try:
        item.operation = fileops.transfer(found.path, target, operation, expected=item.sha256)
    except (OSError, fileops.TransferError) as exc:
        item.status, item.error = "failed", f"Could not place the file: {exc}"[:1000]
        return item
    if analysis.kind == "video":
        _catalog_video(db, item, target, facts)
    else:
        assert root is not None
        _catalog(db, item, root, target, analysis.raw, analysis.duration, analysis.recognized, over)
    return item


def _route_context(facts: Facts, found: Found) -> storage_routing.RouteContext:
    return storage_routing.RouteContext(
        content_type="lossless" if facts.lossless else "audio", codec=facts.codec or None,
        bitrate_kbps=facts.bitrate, size_bytes=found.size, lossless=facts.lossless, genres=list(facts.genres),
        artists=list(facts.artists), album=facts.album,
    )  # fmt: skip


def _same_remote(db: Session, root: LibraryRoot, relative: str, info: Any, sha256: bytes | None) -> bool:
    """Whether the object already at a remote destination is this file: its provider checksum, or the catalog's
    checksum of the file there, matches (an ETag is never a checksum)."""
    if sha256 is None or info.size is None:
        return False
    if info.checksum_sha256 is not None:
        return bool(info.checksum_sha256 == sha256)
    known = db.scalar(select(AudioFile.content_hash).where(AudioFile.library_root_id == root.id,
                                                           AudioFile.relative_path == relative))  # fmt: skip
    return known is not None and known == sha256


def _place_remote(db: Session, ctx: Context, item: InboxItem, analysis: Analysis, root: LibraryRoot,
                  relative: str, details: dict[str, Any], over: Overrides, *, in_quarantine: bool) -> InboxItem:  # fmt: skip
    """Place a file in a library on a remote storage location: a verified upload (``media.store_new``), then the
    catalog entry from the local copy, then (for a move) the original goes."""
    from sonara.services.storage import media
    from sonara.services.storage.base import StorageError

    found = analysis.found

    def quarantine(reason: str, error: str) -> InboxItem:
        item.details = details
        return _quarantine(ctx, item, found, reason, error, in_quarantine=in_quarantine)

    key = (str(root.id), relative.lower())
    try:
        media.check_writable(db, root, size=found.size)
        existing = media.object_info(db, root, relative)
    except StorageError as exc:
        item.details = details
        item.status = "failed"
        item.error = f"The library “{root.name}” can't receive files right now: {exc.message}"[:1000]
        return item
    if existing is not None or key in ctx.claimed:
        same = existing is not None and existing.size == found.size and \
            _same_remote(db, root, relative, existing, item.sha256)  # fmt: skip
        if same and ctx.cfg.duplicates == "skip" and not in_quarantine:
            item.details = details
            item.status, item.reason = "skipped", "duplicate"
            return item
        return quarantine("duplicate" if same else "conflict",
                          "The same file is already at the destination." if same
                          else f"Another file would be written to {relative}.")  # fmt: skip
    ctx.claimed.add(key)
    operation = "move" if in_quarantine else ctx.folder.operation
    if operation == "move" and not os.access(found.path.parent, os.W_OK):
        return quarantine("permissions", "Sonara can't remove the original after uploading it.")
    details["same_device"] = False
    item.details = details
    item.operation = "move" if operation == "move" else "copy"  # links can't reach remote storage: copies
    if ctx.dry_run:
        item.status = "planned"
        return item
    item.status = "importing"
    db.commit()  # the journal knows about the operation before anything is uploaded
    try:
        stored = media.store_new(db, root, relative, found.path, move=False, sha256=item.sha256)
    except StorageError as exc:
        item.status, item.error = "failed", f"Could not upload the file: {exc.message}"[:1000]
        return item
    item.destination_path = stored.relative_path
    _catalog(
        db, item, root, found.path, analysis.raw, analysis.duration, analysis.recognized, over, stored=stored
    )
    if item.operation == "move":
        found.path.unlink(missing_ok=True)  # uploaded and verified: the original goes, as a move does
    return item


def process_file(db: Session, ctx: Context, item: InboxItem, found: Found, *, overrides: Overrides | None = None,
                 in_quarantine: bool = False) -> InboxItem:  # fmt: skip
    """Decide what happens to one file and, unless previewing, do it. The item is the journal entry."""
    analysis = analyze(db, ctx, item, found, overrides=overrides, in_quarantine=in_quarantine)
    if analysis is None:
        return item
    return place(db, ctx, item, analysis, overrides=overrides, in_quarantine=in_quarantine)


def _catalog_video(db: Session, item: InboxItem, target: Path, facts: Facts) -> None:
    from sonara.services.videos import service as videos

    row = videos.process_file(db, target, title=facts.title, artist=", ".join(facts.artists) or None)
    item.status, item.video_file_id = "imported", row.id
    db.flush()


def _catalog(db: Session, item: InboxItem, root: LibraryRoot, target: Path, raw: Any, duration: float,
             recognized: dict[str, Any] | None, over: Overrides, *, stored: Any = None) -> None:  # fmt: skip
    """Catalog a placed file. ``target`` is the file in its folder library, or (with ``stored``, the result of
    ``media.store_new`` for a remote library) the local copy that was uploaded."""
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.library.ingest import ingest_file
    from sonara.services.recognition import service as recognition
    from sonara.services.recognition import store

    assert item.destination_path is not None
    audio = ingest_file(db, root, item.destination_path, target, stored=stored)
    if raw is not None:
        store.remember(db, audio, target, duration, raw)
    else:
        audio.content_hash = item.sha256
    item.status, item.audio_file_id, item.track_id = "imported", audio.id, audio.track_id
    if item.folder_path is None:  # Phase 43: the download log, when a module delivered the file
        from sonara.services import acquisition_log

        db.flush()
        acquisition_log.module_imported(db, item.source_path, audio)
    from sonara.services import events

    events.after_commit(db, events.library_users(db), "library.track_added",
                        {"count": 1, "track_id": str(audio.track_id), "source": "inbox"})  # fmt: skip
    from sonara.services import hooks

    hooks.emit(db, "track.imported", {"track_id": str(audio.track_id), "source": "inbox"})
    if audio.track_id is not None:  # wishlist entries and playlist slots waiting for it resolve right away
        from sonara.services.external_discovery import wishlist

        wishlist.on_track_imported(db, audio.track_id)
        from sonara.services.collections import missing as collection_missing

        collection_missing.on_tracks_imported(db, [audio.track_id])  # missing recordings it verifiably is
        from sonara.services.blend import acquire as blend_acquire

        blend_acquire.on_tracks_imported(
            db, [audio.track_id]
        )  # Phase 42: a worker looks whether a Blend waited
    own = db.get(Track, audio.track_id) if audio.track_id is not None else None
    own_title = (
        own.title if own is not None and not junk_title(own.title) else None
    )  # what the file called itself
    candidate = dict(recognized) if recognized else None
    if candidate is None and (over.title or over.artist or over.album):
        values = {k: v for k, v in {"title": over.title, "artists": [over.artist] if over.artist else None,
                                    "album": over.album}.items() if v}  # fmt: skip
        candidate = {"key": "person", "provider": "person", "score": 1.0, "values": values}
    if candidate is not None and audio.track_id is not None and _candidate_values(candidate):
        candidate["values"] = _candidate_values(candidate)
        job = TrackRecognition(track_id=audio.track_id, reason="inbox", status="matched", candidates=[candidate],
                               best_score=candidate.get("score"), providers=candidate.get("providers") or [])  # fmt: skip
        db.add(job)
        db.flush()
        recognition.apply(db, job, None, actor=None)
        db.flush()
        if own is not None and own_title and not own.source_title and fold(own.title) != fold(own_title):
            # Phase 33: renamed by the match: the file's own title is kept as its source title for version detection
            own.source_title, own.versions_checked_at = own_title[:500], None
    mark_dirty(db)
    storage_routing.after_import(db, audio)  # replication rules that run on import
    db.flush()


# --- albums -----------------------------------------------------------------------------------------------------


def album_dir(relative: str) -> str:
    """The folder that holds an album: a file's folder, or its parent for disc folders ("CD1", "Disc 2")."""
    parent = str(PurePosixPath(relative).parent)
    parent = "" if parent == "." else parent
    if parent and _DISC_FOLDER.match(PurePosixPath(parent).name):
        up = str(PurePosixPath(parent).parent)
        return "" if up == "." else up
    return parent


def _most_common(values: list[Any]) -> Any:
    present = [v for v in values if v not in (None, "", [], ())]
    if not present:
        return None
    counts = Counter(present)
    best = max(counts.values())
    return next(v for v in present if counts[v] == best)  # the first of the most common


def consolidate(db: Session, ctx: Context, analyses: list[Analysis]) -> None:
    """Files of one album (same folder or its disc folders, same album name) share album-level decisions: album
    artist (or Various Artists when the track artists differ), compilation, disc and track counts, year, release
    type, primary genre, destination library and template. Only the destination and folder template use them; the
    files' own tags are cataloged as they are."""
    groups: dict[tuple[str, str], list[Analysis]] = {}
    for a in analyses:
        if a.kind != "audio" or not a.facts.album or not a.facts.identified:
            continue
        a.album_key = (album_dir(a.found.relative), fold(a.facts.album))
        groups.setdefault(a.album_key, []).append(a)
    for (directory, _album), members in groups.items():
        if len(members) < 2:
            continue
        facts = [m.facts for m in members]
        album_artists = _most_common([tuple(f.album_artists) for f in facts])
        various = False
        if album_artists:
            shared = list(album_artists)
        else:
            firsts = {fold(f.artists[0]) for f in facts if f.artists}
            if len(firsts) > 1 and not directory:
                continue  # loose files in the inbox itself: only a shared album name doesn't make them one album
            if len(firsts) > 1:
                shared, various = ["Various Artists"], True
            else:
                shared = [next(f.artists[0] for f in facts if f.artists)] if firsts else []
        compilation = various or any(f.compilation or f.various for f in facts)
        discs = max([f.disc_total or 0 for f in facts] + [f.disc or 0 for f in facts])
        totals = max([f.track_total or 0 for f in facts])
        year = _most_common([f.year for f in facts])
        release_types = _most_common([tuple(f.release_types) for f in facts])
        genre = _most_common([f.genres[0] for f in facts if f.genres])
        for f in facts:
            f.album_artists = list(shared)
            f.compilation = compilation
            f.disc_total = discs or f.disc_total
            f.track_total = totals or f.track_total
            f.year = year if year is not None else f.year
            if release_types:
                f.release_types = list(release_types)
            if genre:
                f.genres = [genre, *(g for g in f.genres if g != genre)]
                if ctx.genres is not None:
                    f.genre_keys = ctx.genres.keys(f.genres)
            f.refresh_album_type()
        choices: list[tuple[uuid.UUID, str | None]] = []
        for m in members:
            root, rule, m.skipped = choose_root(db, ctx.cfg, m.facts, ctx.folder)
            if root is not None:
                choices.append((root.id, rule))
        root_choice = _most_common(choices)
        templates = _version_templates(db)
        template_choice = _most_common(
            [routing.template_for(ctx.cfg, m.facts, templates)[0] for m in members]
        )
        summary = {"files": len(members), "album_artist": ", ".join(shared) or None, "various": various,
                   "compilation": compilation, "discs": discs or None, "year": year, "genre": genre}  # fmt: skip
        for m in members:
            m.forced_root = root_choice
            m.forced_template = template_choice
            m.album_group = summary


# --- runs ---------------------------------------------------------------------------------------------------------


def create_run(db: Session, *, trigger: str, dry_run: bool, actor: User | None, scope: str = "all",
               folder_id: uuid.UUID | None = None) -> InboxRun:  # fmt: skip
    run = InboxRun(trigger=trigger, dry_run=dry_run, created_by_id=actor.id if actor else None, scope=scope,
                   folder_id=folder_id)  # fmt: skip
    db.add(run)
    db.flush()
    return run


def reconcile(db: Session) -> int:
    """Repair what a crash left behind: items left "importing" are finished if the file arrived, otherwise marked
    failed; "planned" items and "running" runs of real runs are marked interrupted."""
    from sonara.services.videos.service import videos_dir

    repaired = 0
    for item in db.scalars(select(InboxItem).where(InboxItem.status == "importing")):
        root = db.get(LibraryRoot, item.destination_root_id) if item.destination_root_id else None
        source = safe_join(source_root(item), item.source_path)
        if item.kind != "video" and root is not None and root.path.startswith("storage://"):
            _reconcile_remote(db, item, root, source)
            repaired += 1
            continue
        base = videos_dir() if item.kind == "video" else (Path(root.path) if root else None)
        target = (
            safe_join(base, item.destination_path) if base is not None and item.destination_path else None
        )
        if target is not None:
            fileops.remove_partials(target)
        if (
            target is not None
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
            if item.kind == "video":
                _catalog_video(db, item, target, Facts(title=PurePosixPath(item.destination_path or "").stem))
            elif root is not None:
                _catalog(db, item, root, target, None, 0.0, None, Overrides())
        else:
            item.status, item.error = (
                "failed",
                "Interrupted before the file was placed; it will be tried again.",
            )
        repaired += 1
    stale = (
        select(InboxItem)
        .join(InboxRun, InboxRun.id == InboxItem.run_id)
        .where(InboxItem.status == "planned", InboxRun.dry_run.is_(False))
    )
    for item in db.scalars(stale):
        item.status, item.error = "failed", "Interrupted before a decision was made; it will be tried again."
        repaired += 1
    for run in db.scalars(select(InboxRun).where(InboxRun.status == "running")):
        run.status, run.finished_at = "failed", utcnow()
        run.error = run.error or "Interrupted (the worker stopped); files not handled are tried again."
    db.flush()
    return repaired


def _reconcile_remote(db: Session, item: InboxItem, root: LibraryRoot, source: Path) -> None:
    """An upload to a remote library that a crash interrupted: catalog it when the object arrived and the original
    is still here to read it from; otherwise try again (nothing arrived) or leave it to the library's next scan."""
    from sonara.services.storage import media
    from sonara.services.storage.base import StorageError
    from sonara.services.storage.media import StoredObject

    try:
        info = media.object_info(db, root, item.destination_path) if item.destination_path else None
    except StorageError:
        item.status, item.error = "failed", "Interrupted while uploading, and the library's storage can't be " \
                                            "reached to check; it will be tried again."  # fmt: skip
        return
    original = source.exists() and (item.sha256 is None or fileops.checksum(source) == item.sha256)
    if info is not None and info.size == item.size_bytes and original and item.destination_path:
        stored = StoredObject(relative_path=item.destination_path, size=info.size,
                              mtime=info.last_modified, etag=info.etag, version=info.version, sha256=item.sha256)  # fmt: skip
        _catalog(db, item, root, source, None, 0.0, None, Overrides(), stored=stored)
        if item.operation == "move":
            source.unlink(missing_ok=True)
    elif info is not None:
        item.status, item.error = (
            "failed",
            "Interrupted after the upload; the library's next scan catalogs it.",
        )
    else:
        item.status, item.error = "failed", "Interrupted before the file was placed; it will be tried again."


def _cleanup(cfg: InboxSettings, root: Path, handled_dirs: set[str], marker_dirs: set[str]) -> None:
    """Remove the completion markers of fully handled folders, then the folders this run emptied (and their
    parents once empty); never other folders, and never the inbox folder itself."""
    if cfg.readiness == "marker":
        for rel_dir in marker_dirs:
            with contextlib.suppress(OSError, PathNotAllowed):
                safe_join(root, f"{rel_dir}/{cfg.marker_name}" if rel_dir else cfg.marker_name).unlink()
    if not cfg.remove_empty_folders:
        return
    for rel_dir in sorted(handled_dirs, key=lambda d: -d.count("/")):
        parts = [p for p in rel_dir.split("/") if p]
        while parts:
            try:
                safe_join(root, "/".join(parts)).rmdir()  # only succeeds when empty
            except (OSError, PathNotAllowed):
                break
            parts.pop()


def _copy_covers(
    cfg: InboxSettings,
    operation: str,
    scan_result: Scan,
    items: list[InboxItem],
    roots: dict[uuid.UUID, Path],
    remote: dict[uuid.UUID, LibraryRoot] | None = None,
    db: Session | None = None,
) -> None:
    """Bring cover images along with the music from their folder (never overwriting). Phase 31: into a remote
    library they're uploaded next to the music (``remote`` maps those libraries; ``db`` reaches their storage)."""
    by_folder: dict[str, set[Path]] = {}
    by_folder_remote: dict[str, set[tuple[uuid.UUID, str]]] = {}
    remote = remote or {}
    for item in items:
        if item.status != "imported" or not item.destination_path:
            continue
        folder = str(PurePosixPath(item.source_path).parent)
        folder = "" if folder == "." else folder
        if item.destination_root_id in remote:
            parent = str(PurePosixPath(item.destination_path).parent)
            by_folder_remote.setdefault(folder, set()).add(
                (item.destination_root_id, "" if parent == "." else parent)
            )
            continue
        if item.destination_root_id not in roots:
            continue
        target = safe_join(roots[item.destination_root_id], item.destination_path).parent
        by_folder.setdefault(folder, set()).add(target)
    for folder, images in scan_result.images.items():
        targets = by_folder.get(folder, set())
        uploads = by_folder_remote.get(folder, set())
        if not targets and not uploads:
            continue
        for image in images:
            copied = True
            for root_id, directory in uploads:
                if db is None or not _upload_cover(db, remote[root_id], directory, image):
                    copied = False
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
            if operation == "move" and copied:
                with contextlib.suppress(OSError):
                    image.unlink()


def _upload_cover(db: Session, root: LibraryRoot, directory: str, image: Path) -> bool:
    """Upload a cover image next to the music in a remote library (never overwriting). True when it's there."""
    from sonara.services.storage import media, registry
    from sonara.services.storage.base import PreconditionFailed, StorageError

    key = f"{directory}/{image.name}" if directory else image.name
    try:
        location = media.check_writable(db, root)
        registry.adapter_for(db, location).write_file(key, image, if_none_match=True)
    except PreconditionFailed:
        return True  # one is there already
    except (StorageError, OSError):
        logger.warning("could not upload a cover image", extra={"path": image.name}, exc_info=True)
        return False
    return True


def _space(operation: str | None, same: bool | None, size: int, *, dry_run: bool) -> tuple[int, int]:
    """(bytes certainly needed at the destination, bytes needed only if reflinks don't work there)."""
    if operation in ("move", "hardlink"):
        return (0, 0) if same else (size, 0)
    if operation == "reflink":
        if not dry_run:
            return 0, 0  # done: it shares the original's blocks
        return (0, size) if same and sys.platform.startswith("linux") else (size, 0)
    return size, 0


def _usage(db: Session, run: InboxRun, items: list[InboxItem]) -> dict[str, Any]:
    """Disk space per destination (libraries, the music videos folder, quarantine): bytes filed, bytes needed
    (moves and hard links on the same filesystem need none; across filesystems they're copies), free space, and
    whether it fits — destinations on one filesystem share its free space."""
    from sonara.services.videos.service import videos_dir

    dests: dict[str, dict[str, Any]] = {}
    paths: dict[str, Path] = {}
    remote_free: dict[str, int | None] = {}  # Phase 31: remote libraries report what's left of their quota
    planned = additional = maybe = 0
    for item in items:
        details = item.details or {}
        if item.status in ("planned", "imported", "importing") and item.destination_path:
            if item.kind == "video":
                key, kind, path, name = "videos", "videos", videos_dir(), "Music videos"
            else:
                root = db.get(LibraryRoot, item.destination_root_id) if item.destination_root_id else None
                if root is None:
                    continue
                key, kind, path, name = str(root.id), "library", Path(root.path), root.name
                if root.path.startswith("storage://") and key not in remote_free:
                    from sonara.services.storage import media

                    remote_free[key] = media.free_bytes(db, root)
            operation = item.operation
            planned += item.size_bytes
        elif item.status == "quarantined" and (run.dry_run or item.quarantine_path):
            key, kind, path, name = "quarantine", "quarantine", quarantine_dir(), "Quarantine"
            operation = details.get("quarantine_operation")
        else:
            continue
        need, could = _space(operation, details.get("same_device"), item.size_bytes, dry_run=run.dry_run)
        entry = dests.setdefault(key, {"key": key, "kind": kind, "root_id": key if kind == "library" else None,
                                       "name": name, "files": 0, "bytes": 0, "additional_bytes": 0,
                                       "maybe_bytes": 0, "free_bytes": None, "same_device": details.get("same_device")})  # fmt: skip
        entry["files"] += 1
        entry["bytes"] += item.size_bytes
        entry["additional_bytes"] += need
        entry["maybe_bytes"] += could
        if entry["same_device"] != details.get("same_device"):
            entry["same_device"] = None  # mixed
        additional += need
        maybe += could
        if key in remote_free:
            continue
        paths[key] = path
    for key, free in remote_free.items():  # a remote library: its quota, or no known limit
        entry = dests[key]
        entry["same_device"] = False
        entry["free_bytes"] = free
        if free is not None:
            need = entry["additional_bytes"] + entry["maybe_bytes"]
            entry["fits"] = "yes" if need <= free else "no"
            entry["filesystem_needed_bytes"] = need
    devices: dict[int, list[str]] = {}
    for key, path in paths.items():
        probe = path
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        with contextlib.suppress(OSError):
            dests[key]["free_bytes"] = shutil.disk_usage(probe).free
            devices.setdefault(os.stat(probe).st_dev, []).append(key)
    for keys in devices.values():  # destinations on one filesystem share its free space
        need = sum(dests[k]["additional_bytes"] for k in keys)
        could = sum(dests[k]["maybe_bytes"] for k in keys)
        for k in keys:
            free = dests[k]["free_bytes"]
            dests[k]["fits"] = "yes" if need + could <= free else "maybe" if need <= free else "no"
            dests[k]["filesystem_needed_bytes"] = need + could
    for entry in dests.values():
        entry.setdefault("fits", "unknown")
    free_by_root = {k: d["free_bytes"] for k, d in dests.items() if d["kind"] == "library"}
    return {"planned_bytes": planned, "additional_bytes": additional, "maybe_bytes": maybe, "free_bytes": free_by_root,
            "destinations": sorted(dests.values(), key=lambda d: (d["kind"] != "library", d["name"]))}  # fmt: skip


def _nudge(db: Session, folder: Folder, when: float) -> None:
    """Bring the folder's next scheduled pass forward to when waiting files could be complete."""
    if not folder.enabled or folder.mode == "manual":
        return
    row = db.scalar(select(ScheduledTask).where(
        ScheduledTask.task_name == "inbox.run",
        ScheduledTask.entity_id.is_(None) if folder.id is None else ScheduledTask.entity_id == folder.id))  # fmt: skip
    if row is None or not row.enabled:
        return
    at = datetime.fromtimestamp(when + 1, UTC)
    if at < row.next_run_at:
        row.next_run_at = max(at, utcnow())


def _targets(db: Session, cfg: InboxSettings, run: InboxRun | None, folder_id: uuid.UUID | None,
             scheduled_main: bool) -> list[Folder]:  # fmt: skip
    every = folders(db, cfg)
    if run is not None and run.scope == "folder":
        return [f for f in every if f.id == run.folder_id]
    if run is not None and run.scope == "main":
        return every[:1]
    if run is not None:
        return every
    if folder_id is not None:
        return [f for f in every if f.id == folder_id and f.enabled]
    return every[:1] if scheduled_main and every[0].enabled else []


def run_pending(run_id: uuid.UUID | None = None, *, folder_id: uuid.UUID | None = None, trigger: str = "schedule",
                dry_run: bool = False, budget_s: float = 3300.0) -> dict[str, int]:  # fmt: skip
    """One pass: a queued run, or a scheduled pass over the main inbox or one watched folder (``folder_id``) that
    creates its run only if there is work."""
    from sonara.services import notifications
    from sonara.services.recognition.service import settings as recognition_settings
    from sonara.services.videos.service import settings as video_settings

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
            videos_enabled = video_settings(db).enabled
            run = db.get(InboxRun, run_id) if run_id else None
            dry_run = run.dry_run if run is not None else dry_run
            targets = _targets(db, cfg, run, folder_id, scheduled_main=run_id is None and folder_id is None)
            if not targets:
                if run is not None:
                    run.status, run.error, run.finished_at = (
                        "failed",
                        "That folder no longer exists.",
                        utcnow(),
                    )
                    db.commit()
                return {"disabled": 1}
            every = folders(db, cfg)
            blocked = {f.key: folder_problems(db, f, every) for f in targets}
            ready_folders = [f for f in targets if not blocked[f.key]]
            found_problems = [p for f in targets for p in blocked[f.key]]
            if not ready_folders:
                if run is not None:
                    run.status, run.error, run.finished_at = "failed", " ".join(found_problems), utcnow()
                    db.commit()
                return {"misconfigured": 1}
            if not dry_run:
                reconcile(db)
                expire_previews(db)
                db.commit()
            plans: list[tuple[Folder, Scan, list[Found]]] = []
            waiting = 0
            for folder in ready_folders:
                if folder.id is None:
                    folder.path.mkdir(parents=True, exist_ok=True)
                result = scan(cfg, folder)
                plans.append(
                    (folder, result, [f for f in result.ready if not already_handled(db, f, folder)])
                )
                waiting += sum(1 for f in result.waiting if not already_handled(db, f, folder))
                if result.next_check is not None and not dry_run:
                    _nudge(db, folder, result.next_check)
            db.commit()
            if run is None:
                if not any(todo for _, _, todo in plans):
                    return {"idle": 1}
                one = ready_folders[0]
                run = create_run(db, trigger=trigger, dry_run=dry_run, actor=None,
                                 scope="main" if one.id is None else "folder", folder_id=one.id)  # fmt: skip
            run.status, run.started_at = "running", utcnow()
            if found_problems:
                run.error = "Skipped: " + " ".join(found_problems)
            counts["waiting"] = waiting
            counts["other_files"] = sum(r.other for _, r, _ in plans)
            db.commit()
            current_run_id = run.id
            genre_index = Taxonomy.load(db)
        for folder, result, todo in plans:
            _run_folder(session_factory, cfg, rcfg, current_run_id, folder, result, todo, counts, started, budget_s,
                        dry_run=dry_run, genres=genre_index, videos_enabled=videos_enabled)  # fmt: skip
        with session_factory() as db:
            run = db.get(InboxRun, current_run_id)
            assert run is not None
            items = list(db.scalars(select(InboxItem).where(InboxItem.run_id == run.id)))
            run.usage = _usage(db, run, items)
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


def _run_folder(session_factory: Any, cfg: InboxSettings, rcfg: RecognitionSettings, run_id: uuid.UUID,
                folder: Folder, result: Scan, todo: list[Found], counts: dict[str, int], started: float,
                budget_s: float, *, dry_run: bool, genres: Taxonomy | None, videos_enabled: bool) -> None:  # fmt: skip
    """Analyze the folder's ready files album by album, give each album its shared decisions, then place them."""
    claimed: set[tuple[str, str]] = set()
    handled_dirs: set[str] = set()
    handled_batches: set[str] = set()
    unfinished: set[str] = set()
    groups: dict[str, list[Found]] = {}
    for found in todo:
        groups.setdefault(album_dir(found.relative), []).append(found)

    def count(item: InboxItem, found: Found) -> None:
        counts[item.status] = counts.get(item.status, 0) + 1
        parent = str(PurePosixPath(found.relative).parent)
        handled_dirs.add("" if parent == "." else parent)
        handled_batches.add(found.batch)
        if item.status in ("failed", "planned", "importing"):
            unfinished.add(found.batch)  # keep its marker so the folder is tried again

    def failed(db: Session, found: Found, exc: Exception) -> InboxItem:
        logger.exception("inbox file failed", extra={"path": found.relative})
        db.rollback()
        row = InboxItem(run_id=run_id, folder_id=folder.id, folder_path=folder.stored_path,
                        source_path=found.relative, batch=found.batch, size_bytes=found.size, mtime=found.mtime,
                        status="failed", error=f"{type(exc).__name__}: {exc}"[:1000])  # fmt: skip
        db.add(row)
        db.commit()
        return row

    def context(db: Session) -> Context:
        run = db.get(InboxRun, run_id)
        assert run is not None
        return Context(cfg, rcfg, run, folder, dry_run, claimed, genres, videos_enabled)

    for files in groups.values():
        analyses: list[Analysis] = []
        for found in files:
            if time.monotonic() - started > budget_s:
                counts["deferred"] = counts.get("deferred", 0) + 1
                unfinished.add(found.batch)
                continue
            with session_factory() as db:
                ctx = context(db)
                item = InboxItem(run_id=run_id, folder_id=folder.id, folder_path=folder.stored_path,
                                 source_path=found.relative, batch=found.batch, size_bytes=found.size,
                                 mtime=found.mtime)  # fmt: skip
                db.add(item)
                db.flush()
                try:
                    analysis = analyze(db, ctx, item, found)
                    db.commit()
                except Exception as exc:
                    count(failed(db, found, exc), found)
                    continue
                if analysis is None:
                    count(item, found)
                else:
                    analyses.append(analysis)
        if not analyses:
            continue
        with session_factory() as db:
            try:
                consolidate(db, context(db), analyses)
            except Exception:
                logger.exception("could not group an album's files", extra={"folder": folder.key})
        for analysis in analyses:
            with session_factory() as db:
                ctx = context(db)
                item = db.get(InboxItem, analysis.item_id)
                assert item is not None
                try:
                    place(db, ctx, item, analysis)
                    db.commit()
                except Exception as exc:
                    db.rollback()
                    logger.exception("inbox file failed", extra={"path": analysis.found.relative})
                    item = db.get(InboxItem, analysis.item_id)
                    assert item is not None
                    item.status, item.error = "failed", f"{type(exc).__name__}: {exc}"[:1000]
                    db.commit()
                count(item, analysis.found)
    if not dry_run:
        with session_factory() as db:
            items = list(db.scalars(select(InboxItem).where(InboxItem.run_id == run_id,
                                                            InboxItem.folder_id.is_(None) if folder.id is None
                                                            else InboxItem.folder_id == folder.id)))  # fmt: skip
            all_roots = list(db.scalars(select(LibraryRoot)))
            roots = {r.id: Path(r.path) for r in all_roots if not r.path.startswith("storage://")}
            remote = {r.id: r for r in all_roots if r.path.startswith("storage://")}
            _copy_covers(cfg, folder.operation, result, items, roots, remote, db)
            if folder.id is None:
                _log_refused(db, items)
        finished = handled_batches - unfinished
        _cleanup(cfg, folder.path, {d for d in handled_dirs if d.split("/", 1)[0] in finished or d == ""},
                 set(finished))  # fmt: skip


def _log_refused(db: Session, items: list[InboxItem]) -> None:
    """Phase 43: files a module delivered that didn't get into the library, for the download log."""
    from sonara.services import acquisition_log

    for item in items:
        if item.status not in ("quarantined", "skipped"):
            continue
        duplicate = item.reason == "duplicate"
        acquisition_log.module_imported(db, item.source_path, None, event="skipped" if duplicate else "failed",
                                        failure_kind=None if duplicate else "invalid")  # fmt: skip
    db.commit()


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
               offset: int, folder_id: uuid.UUID | None = None) -> tuple[list[InboxItem], int]:  # fmt: skip
    base = select(InboxItem)
    if run_id is not None:
        base = base.where(InboxItem.run_id == run_id)
    else:  # outside one run's report, previews (which changed nothing) are left out
        base = base.join(InboxRun, InboxRun.id == InboxItem.run_id).where(InboxRun.dry_run.is_(False))
    if status:
        base = base.where(InboxItem.status == status)
    if reason:
        base = base.where(InboxItem.reason == reason)
    if folder_id is not None:
        base = base.where(InboxItem.folder_id == folder_id)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = db.scalars(
        base.order_by(InboxItem.created_at.desc(), InboxItem.source_path).limit(limit).offset(offset)
    )
    return list(rows), int(total)


def _waiting_for_library(db: Session) -> int:
    """Files of the latest real run that wait in the inbox because no library could receive them."""
    last = db.scalar(
        select(InboxRun.id).where(InboxRun.dry_run.is_(False)).order_by(InboxRun.created_at.desc()).limit(1)
    )
    if last is None:
        return 0
    return int(db.scalar(select(func.count()).select_from(InboxItem).where(
        InboxItem.run_id == last, InboxItem.status == "failed", InboxItem.reason == "no_library")) or 0)  # fmt: skip


def folder_status(db: Session, cfg: InboxSettings, folder: Folder, every: list[Folder]) -> dict[str, Any]:
    from sonara.services.inbox import watch

    root = folder.path
    result = scan(cfg, folder, limit=10000) if root.is_dir() else Scan([], [], {}, 0)
    pending = [f for f in result.ready if not already_handled(db, f, folder)]
    waiting = [
        f for f in result.waiting if not already_handled(db, f, folder)
    ]  # copies left behind aren't news
    return {
        "id": folder.id, "name": folder.name, "path": str(root), "main": folder.id is None,
        "enabled": folder.enabled, "mode": folder.mode, "operation": folder.operation,
        "default_root_id": folder.default_root_id, "exists": root.is_dir(),
        "writable": root.is_dir() and os.access(root, os.W_OK),
        "pending": {"ready": len(pending), "waiting": len(waiting), "other_files": result.other,
                    "bytes": sum(f.size for f in pending + waiting)},
        "problems": folder_problems(db, folder, every),
        "watch": watch.state_for(cfg, folder),
    }  # fmt: skip


def status(db: Session) -> dict[str, Any]:
    cfg = settings(db)
    every = folders(db, cfg)
    per_folder = [folder_status(db, cfg, f, every) for f in every]
    main = per_folder[0]
    last = db.scalar(
        select(InboxRun).where(InboxRun.dry_run.is_(False)).order_by(InboxRun.created_at.desc()).limit(1)
    )
    quarantined = db.scalar(
        select(func.count()).select_from(InboxItem).join(InboxRun, InboxRun.id == InboxItem.run_id)
        .where(InboxItem.status == "quarantined", InboxRun.dry_run.is_(False))
    ) or 0  # fmt: skip
    totals = {
        k: sum(f["pending"][k] for f in per_folder) for k in ("ready", "waiting", "other_files", "bytes")
    }
    return {
        "enabled": cfg.enabled, "mode": cfg.mode, "path": main["path"], "exists": main["exists"],
        "writable": main["writable"], "quarantine_path": str(quarantine_dir()), "pending": totals,
        "quarantined": int(quarantined), "problems": [p for f in per_folder for p in f["problems"]],
        "runnable": any(not f["problems"] for f in per_folder), "waiting_for_library": _waiting_for_library(db),
        "folders": per_folder, "watch": main["watch"],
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
    """Process a quarantined file again (optionally with corrected details, a picked candidate or allowances)."""
    from sonara.services.recognition.service import settings as recognition_settings
    from sonara.services.videos.service import settings as video_settings

    path = _quarantined_file(item)
    run = db.get(InboxRun, item.run_id)
    assert run is not None
    st = path.stat()
    found = Found(path, item.source_path, item.batch, st.st_size, _mtime(st.st_mtime),
                  "unsupported" if kinds.by_name(path.name) != "media" else "media")  # fmt: skip
    item.reason = item.error = None
    item.status = "planned"
    cfg = settings(db)
    ctx = Context(cfg, recognition_settings(db), run, _item_folder(db, cfg, item), False, set(), Taxonomy.load(db),
                  video_settings(db).enabled)  # fmt: skip
    process_file(db, ctx, item, found, overrides=overrides, in_quarantine=True)
    if item.status == "imported":
        item.quarantine_path = None
    elif item.status != "quarantined":
        item.status = "quarantined"  # the file is still in quarantine; the reason and error say why
    db.flush()
    return item


def review(db: Session, item: InboxItem, key: str, *, root_id: uuid.UUID | None = None,
           allow_duplicate: bool = False) -> InboxItem:  # fmt: skip
    """Import a quarantined file as the recognition candidate a person picked (from its ``details.candidates``)."""
    _quarantined_file(item)
    candidates = list((item.details or {}).get("candidates") or [])
    chosen = next((c for c in candidates if isinstance(c, dict) and c.get("key") == key), None)
    if chosen is None:
        raise ValidationFailed({"candidate": ["choose one of the suggested recordings"]})
    if not _candidate_values(chosen):
        raise ValidationFailed({"candidate": ["this suggestion has no details to use"]})
    return retry(db, item, Overrides(root_id=root_id, allow_duplicate=allow_duplicate, candidate=chosen))


def restore(db: Session, item: InboxItem) -> InboxItem:
    """Put a quarantined file back where it was in the inbox. When the quarantine holds a copy of a file that never
    left the inbox (``quarantine_operation: "copy"``), the copy is removed instead of making a second file."""
    path = _quarantined_file(item)
    root = source_root(item)
    source = safe_join(root, item.source_path)
    if source.is_file():
        digest = item.sha256 or fileops.checksum(path)
        if fileops.checksum(path) == digest and fileops.checksum(source) == digest:
            path.unlink()  # Sonara's quarantine copy; the original is still in the inbox
            item.status, item.quarantine_path = "restored", None
            db.flush()
            return item
    relative = organize.unique_path(root, item.source_path)
    fileops.transfer(path, safe_join(root, relative), "move", expected=item.sha256)
    item.status, item.quarantine_path = "restored", None
    db.flush()
    return item


QUARANTINE_LATER = ("unsupported", "duplicate")


def quarantine_later(db: Session, item: InboxItem) -> InboxItem:
    """Move a file the Inbox left where it was to the quarantine folder, as the Inbox's own rules would have.

    Eligible: items ``skipped`` because their file is unsupported (``unsupported: leave``) or a duplicate
    (``duplicates: skip``), whose file is still in its inbox folder unchanged. The file is placed exactly like a
    quarantined file of a run (``quarantine_operation``, same folder layout) and can be retried, restored or deleted
    from the quarantine dashboard."""
    from sonara.services.recognition.service import settings as recognition_settings

    if item.status != "skipped" or item.reason not in QUARANTINE_LATER:
        raise Conflict("Only files the Inbox left in place (unsupported files and skipped duplicates) can be moved "
                       "to quarantine.")  # fmt: skip
    path = safe_join(source_root(item), item.source_path)
    if not path.is_file():
        raise Conflict("The file is no longer in the inbox.")
    st = path.stat()
    if st.st_size != item.size_bytes or _mtime(st.st_mtime) != item.mtime:
        raise Conflict("The file changed since the Inbox looked at it; it will be looked at again.")
    run = db.get(InboxRun, item.run_id)
    assert run is not None
    cfg = settings(db)
    ctx = Context(cfg, recognition_settings(db), run, _item_folder(db, cfg, item), False)
    found = Found(path, item.source_path, item.batch, st.st_size, _mtime(st.st_mtime),
                  "unsupported" if item.reason == "unsupported" else "media")  # fmt: skip
    _quarantine(ctx, item, found, item.reason or "unsupported", item.error, in_quarantine=False)
    if item.status != "quarantined":
        raise Conflict(item.error or "The file could not be moved to quarantine.")
    db.flush()
    return item


def delete_file(db: Session, item: InboxItem, *, actor_id: uuid.UUID | None = None) -> InboxItem:
    """Permanently delete a quarantined file (an explicit decision by a person). Sonara Vault keeps its bytes first
    (``inbox.delete_file``)."""
    from sonara.services.vault import protection

    path = _quarantined_file(item)
    operation = protection.guard(db, "inbox.delete_file", actor_id=actor_id, origin=protection.current_origin(),
                                 media=[protection.file_media(path)],
                                 summary=f"Deleting the quarantined file “{path.name}”")  # fmt: skip
    path.unlink()
    item.status, item.quarantine_path = "deleted", None
    db.flush()
    protection.finish(db, operation.id, status="completed")
    return item


# --- rollback -----------------------------------------------------------------------------------------------------


def _undo_video(db: Session, item: InboxItem) -> None:
    from sonara.models import MusicVideo, VideoFile

    row = db.get(VideoFile, item.video_file_id) if item.video_file_id else None
    if row is None:
        return
    video = db.get(MusicVideo, row.video_id) if row.video_id else None
    db.delete(row)
    db.flush()
    if video is not None and video.source_kind in ("local", "upload") and video.source_ref == str(row.id):
        db.delete(video)
        db.flush()


def _undo_import(db: Session, item: InboxItem) -> None:
    from sonara.services.videos.service import videos_dir

    root: LibraryRoot | None = None
    if item.kind == "video":
        base = videos_dir()
    else:
        root = db.get(LibraryRoot, item.destination_root_id) if item.destination_root_id else None
        if root is None:
            raise Conflict("The destination library is gone.")
        base = Path(root.path)
    if not item.destination_path:
        raise Conflict("The destination is unknown.")
    if item.kind != "video" and root is not None and root.path.startswith("storage://"):
        _undo_remote(db, item, root)
    else:
        _undo_local(item, base)
    _forget_import(db, item)


def _undo_remote(db: Session, item: InboxItem, root: LibraryRoot) -> None:
    """Undo an upload to a remote library: a moved file is downloaded back (verified) before the object is
    deleted; a copy's object is deleted (the original never left the inbox). The object is left alone when it
    changed since."""
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import ChecksumMismatch, StorageError

    assert item.destination_path is not None
    source = safe_join(source_root(item), item.source_path)
    audio = db.get(AudioFile, item.audio_file_id) if item.audio_file_id else None
    try:
        info = media.object_info(db, root, item.destination_path)
        if info is None:
            return
        if audio is not None and audio.object_etag and info.etag and audio.object_etag != info.etag:
            raise Conflict("The imported file has changed since; it was left in place.")
        location = media.root_location(db, root)
        if item.operation == "move":
            if source.exists():
                raise Conflict("A file is already back at the original place.")
            _info, digest = objects.get_to_file(db, location, item.destination_path, source)
            if item.sha256 and digest != item.sha256:
                source.unlink(missing_ok=True)
                raise ChecksumMismatch("The downloaded file isn't the one that was imported.")
        objects.delete(db, location, item.destination_path, actor=None, reason="inbox_undo", allow_primary=True,
                       size=info.size)  # fmt: skip
    except StorageError as exc:
        raise Conflict(f"The library's storage couldn't be changed: {exc.message}") from exc


def _undo_local(item: InboxItem, base: Path) -> None:
    assert item.destination_path is not None
    target = safe_join(base, item.destination_path)
    source = safe_join(source_root(item), item.source_path)
    if item.operation == "move":
        if source.exists():
            raise Conflict("A file is already back at the original place.")
        if target.exists():
            fileops.transfer(target, source, "move", expected=item.sha256)
    elif target.exists():
        if item.sha256 and fileops.checksum(target) != item.sha256:
            raise Conflict("The imported file has changed since; it was left in place.")
        target.unlink()  # the copy Sonara made; the original never left the inbox


def _forget_import(db: Session, item: InboxItem) -> None:
    if item.kind == "video":
        _undo_video(db, item)
        item.status = "rolled_back"
        return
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
                from sonara.services import hooks
                from sonara.services.vault import recycle_purge

                hooks.emit(db, "track.removed", {"track_id": str(track.id), "title": track.title,
                                                 "reason": "import_undone"})  # fmt: skip
                recycle_purge.fill_snapshots(
                    db, [track.id]
                )  # plays and playlist slots keep it by name (Phase 41)
                db.delete(track)
                db.flush()
                prune_entities(db, album_ids=album_ids, artist_ids=artist_ids)
    item.status = "rolled_back"


def _undo_quarantine(item: InboxItem) -> None:
    if not item.quarantine_path:
        item.status = "rolled_back"
        return
    path = safe_join(quarantine_dir(), item.quarantine_path)
    source = safe_join(source_root(item), item.source_path)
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


def rollback(db: Session, run: InboxRun, *, actor_id: uuid.UUID | None = None) -> dict[str, int]:
    """Undo a run from its journal: imported files go back to the inbox (or Sonara's copies are removed) and
    leave the library; quarantined files return too. Rolled-back files aren't processed again until they change."""
    if run.dry_run:
        raise Conflict("A preview didn't change anything.")
    if run.status in ("queued", "running"):
        raise Conflict("Wait until the run has finished.")
    undone = kept = 0
    items = list(db.scalars(select(InboxItem).where(InboxItem.run_id == run.id,
                                                    InboxItem.status.in_(("imported", "quarantined")))
                            .order_by(InboxItem.created_at.desc())))  # fmt: skip
    from sonara.services.vault import protection

    imported = [i for i in items if i.status == "imported"]
    track_ids = list(db.scalars(select(AudioFile.track_id).where(
        AudioFile.id.in_([i.audio_file_id for i in imported if i.audio_file_id]))))  # fmt: skip
    entities = protection.track_entities(db, track_ids)
    entities += [
        ("video_file", str(i.video_file_id)) for i in imported if i.kind == "video" and i.video_file_id
    ]
    operation = protection.guard(db, "inbox.rollback", actor_id=actor_id, origin=protection.current_origin(),
                                 entities=entities, summary=f"Rolling back an inbox run ({len(imported)} imported)")  # fmt: skip
    for item in items:
        try:
            with db.begin_nested():
                if item.status == "imported":
                    _undo_import(db, item)
                else:
                    _undo_quarantine(item)
            undone += 1
        except (Conflict, OSError, fileops.TransferError, PathNotAllowed) as exc:
            item.error = f"Not rolled back: {exc}"[:1000]
            kept += 1
    if not kept:
        run.status = "rolled_back"
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db)
    db.flush()
    protection.finish(db, operation.id, status="completed")
    return {"rolled_back": undone, "kept": kept}


# --- templates ----------------------------------------------------------------------------------------------------


def preview_template(db: Session, template: str) -> list[dict[str, str]]:
    """Where a few library tracks would go under ``template`` (validated first), with every variable filled in as
    the inbox would fill it (genre and language included)."""
    from sonara.models import Album, Artist
    from sonara.models.metadata import TrackLanguage
    from sonara.services.metadata.genres import track_genres
    from sonara.services.settings import validate_template

    try:
        template = validate_template(template)
    except ValueError as exc:
        raise ValidationFailed({"template": [str(exc)]}) from exc
    out = []
    tracks = list(
        db.scalars(select(Track).where(Track.available.is_(True)).order_by(Track.added_at.desc()).limit(6))
    )
    genres = track_genres(db, [t.id for t in tracks])
    for track in tracks:
        names = dict(
            db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(role_ids(track, "primary")))).all()
        )
        album = db.get(Album, track.album_id) if track.album_id else None
        album_artist = db.get(Artist, album.album_artist_id) if album else None
        audio = track.primary_audio_file
        language = db.scalar(select(TrackLanguage.language).where(TrackLanguage.track_id == track.id)
                             .order_by(TrackLanguage.confidence.desc(), TrackLanguage.language).limit(1))  # fmt: skip
        facts = Facts(
            title=track.title, artists=list(names.values()), album_artists=[album_artist.name] if album_artist else [],
            album=album.title if album else None, track=track.track_number, disc=track.disc_number,
            disc_total=album.total_discs if album else None, year=track.release_year,
            genres=[genre.name for genre, _source, _confidence in genres.get(track.id, [])], language=language,
            codec=audio.codec if audio else "", bitrate=audio.bitrate_kbps if audio else None,
            lossless=bool(audio and audio.lossless),
            recording_id=str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
        )  # fmt: skip
        extension = PurePosixPath(audio.relative_path).suffix if audio else ".flac"
        out.append({"track_id": str(track.id), "title": track.title,
                    "path": routing.render(template, facts, extension, added=utcnow().date().isoformat())})  # fmt: skip
    return out


def schedule_interval(cfg: InboxSettings | str) -> int:
    mode = cfg if isinstance(cfg, str) else cfg.mode
    return INTERVALS.get(mode, 300)
