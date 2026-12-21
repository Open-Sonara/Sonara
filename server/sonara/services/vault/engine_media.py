"""The media side of a recovery point (decisions §5, §7): the **media listing** read inside the database dump's
snapshot, and reading each listed file at capture time (local folders, or Sonara Storage locations through the
``backups`` transfer kind).

**The listing** (``<job work dir>/listing.jsonl``, plain JSON lines, one asset per line, written by
:func:`listing_reader` in the dump's ``REPEATABLE READ`` transaction, streamed with ``yield_per`` so a library of any
size takes bounded memory). Order: ``audio`` (present files of the selected library roots, alternate masterings and
kept versions included), ``retired_audio`` (Quality's replaced originals not covered by a verified Quality backup),
``videos``, ``artwork`` (originals; thumbnails are regenerated), then ``originals`` (the inbox quarantine, the
duplicates backup folder, the compilations archive, the images of Time Machine memories and life chapters and those of
Visualizer presets, walked in path order). Keys: ``c`` category, ``t`` asset type,
``id``/``track``/``video``/``root`` ids, ``path`` (relative to the root, the videos or artwork folder, or the data-dir
key ``quarantine/…``, ``duplicates/…``, ``compilations/archive/…``, ``timemachine/images/…``, ``visualizer/images/…``), ``size``/``mtime``/``sha`` as the database knew
them, and the audio details the files manifest carries. The absolute folders are kept in the job's ``plan.json``
(never in a manifest, an event or the job row).

**Capture** (:class:`Sources`): ``stat`` (missing: ``None``), ``hash`` and ``stage`` (a verified local copy in the
work folder) of a listed asset. Remote reads check the background transfer manager's blocks first (``TransferBlocked``
makes the job wait). Read-only roots are only read.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import and_, exists, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import PathNotAllowed
from sonara.core.paths import safe_join

logger = logging.getLogger("sonara.vault.engine")

LISTING = "listing.jsonl"
MEDIA_CATEGORIES = ("audio", "retired_audio", "videos", "artwork", "originals")
TYPE_OF = {
    "audio": "audio",
    "retired_audio": "audio",
    "videos": "video",
    "artwork": "artwork",
    "originals": "file",
}
_CHUNK = 1024 * 1024
_YIELD = 2000

__all__ = ["LISTING", "MEDIA_CATEGORIES", "HashCache", "Selection", "Sources", "item_key", "listing_reader"]


@dataclass(frozen=True)
class Selection:
    """What the listing covers: media categories, and the library roots (None: every enabled root)."""

    categories: frozenset[str]
    library_root_ids: frozenset[str] | None = None

    @property
    def any(self) -> bool:
        return bool(self.categories & set(MEDIA_CATEGORIES))


def item_key(item: dict[str, Any]) -> str:
    """A listed asset's identity across points: ``<type>:<id>`` (``file:<path>`` for data-dir files)."""
    if item.get("t") == "file":
        return f"file:{item.get('path')}"
    return f"{item.get('t')}:{item.get('id')}"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _id(value: Any) -> str | None:
    return str(value) if value is not None else None


# --- the listing ----------------------------------------------------------------------------------------------------


def listing_reader(selection: Selection | None) -> Callable[[Session, Path], dict[str, Any]]:
    """A snapshot reader for ``backup.dump_database``: writes the listing to ``<work>/listing.jsonl`` and returns the
    plan of where things are (roots, folders) with counts and bytes per category."""

    def read(db: Session, work: Path) -> dict[str, Any]:
        return write_listing(db, work / LISTING, selection or Selection(frozenset()))

    return read


def write_listing(db: Session, target: Path, selection: Selection) -> dict[str, Any]:
    from sonara.models import LibraryRoot, VideoFile
    from sonara.services.storage.media import is_remote_root

    settings = get_settings()
    cats = selection.categories
    summary: dict[str, Any] = {"lines": 0, "categories": {}, "roots": {}, "excluded_roots": [], "bases": {},
                               "artwork_dir": str(settings.resolved_artwork_dir),
                               "videos_dir": str(settings.resolved_videos_dir)}  # fmt: skip
    for cat in MEDIA_CATEGORIES:
        if cat in cats:
            summary["categories"][cat] = {"assets": 0, "bytes": 0}
    target.parent.mkdir(parents=True, exist_ok=True)

    def emit(out: Any, cat: str, item: dict[str, Any]) -> None:
        item = {"c": cat, "t": TYPE_OF[cat], **item}
        out.write(json.dumps(item, separators=(",", ":")) + "\n")
        summary["lines"] += 1
        bucket = summary["categories"][cat]
        bucket["assets"] += 1
        bucket["bytes"] += int(item.get("size") or 0)

    with open(target, "w", encoding="utf-8", newline="\n") as out:
        if cats & {"audio", "retired_audio"}:
            active: list[uuid.UUID] = []
            for root in db.scalars(select(LibraryRoot).order_by(LibraryRoot.folder_number)):
                wanted = selection.library_root_ids is None or str(root.id) in selection.library_root_ids
                if not wanted:
                    continue
                if not root.enabled:
                    summary["excluded_roots"].append(
                        {"id": str(root.id), "name": root.name, "reason": "disabled"}
                    )
                    continue
                remote = is_remote_root(root)
                summary["roots"][str(root.id)] = {"name": root.name, "path": None if remote else root.path,
                                                  "read_only": root.read_only, "remote": remote,
                                                  "location_id": _id(root.storage_location_id)}  # fmt: skip
                active.append(root.id)
            for cat, status in (("audio", "present"), ("retired_audio", "retired")):
                if cat not in cats or not active:
                    continue
                for row in _audio_rows(db, active, status, retired=cat == "retired_audio"):
                    root_info = summary["roots"][str(row.library_root_id)]
                    emit(out, cat, {
                        "id": str(row.id), "track": _id(row.track_id), "root": str(row.library_root_id),
                        "path": row.relative_path, "size": row.size_bytes, "mtime": _iso(row.mtime),
                        "sha": row.content_hash.hex() if row.content_hash else None, "codec": row.codec,
                        "container": row.container, "sample_rate": row.sample_rate_hz, "bit_depth": row.bit_depth,
                        "bitrate": row.bitrate_kbps, "lossless": row.lossless, "duration_ms": row.duration_ms,
                        "media_version": row.media_version, "created": _iso(row.created_at),
                        "loc": root_info["location_id"] if root_info["remote"] else None,
                    })  # fmt: skip
        if "videos" in cats:
            stmt = (
                select(VideoFile.id, VideoFile.video_id, VideoFile.relative_path, VideoFile.size_bytes,
                       VideoFile.mtime, VideoFile.container, VideoFile.duration_ms, VideoFile.bitrate_kbps,
                       VideoFile.created_at, VideoFile.storage_location_id)
                .where(VideoFile.status == "present").order_by(VideoFile.id)
            )  # fmt: skip
            for row in db.execute(stmt, execution_options={"yield_per": _YIELD}):
                emit(out, "videos", {
                    "id": str(row.id), "video": _id(row.video_id), "path": row.relative_path, "size": row.size_bytes,
                    "mtime": _iso(row.mtime), "sha": None, "container": row.container,
                    "duration_ms": row.duration_ms, "bitrate": row.bitrate_kbps, "created": _iso(row.created_at),
                    "loc": _id(row.storage_location_id),
                })  # fmt: skip
        if "artwork" in cats:
            from sonara.models import Artwork

            art = select(Artwork.id, Artwork.storage_path, Artwork.sha256, Artwork.created_at,
                         Artwork.storage_location_id).order_by(Artwork.id)  # fmt: skip
            for row in db.execute(art, execution_options={"yield_per": _YIELD}):
                emit(out, "artwork", {"id": str(row.id), "path": row.storage_path, "size": None, "mtime": None,
                                      "sha": row.sha256.hex() if row.sha256 else None,
                                      "created": _iso(row.created_at),
                                      "loc": _id(row.storage_location_id)})  # fmt: skip
        if "originals" in cats:
            bases = _original_bases(db)
            summary["bases"] = {name: str(path) for name, path in bases}
            for name, base in bases:
                for rel, st in _walk(base):
                    emit(out, "originals", {"path": f"{name}/{rel}", "base": name, "rel": rel, "size": st.st_size,
                                            "mtime": datetime.fromtimestamp(st.st_mtime, UTC).isoformat(),
                                            "sha": None})  # fmt: skip
    return summary


def _audio_rows(db: Session, roots: list[uuid.UUID], status: str, *, retired: bool) -> Iterator[Any]:
    from sonara.models import AudioBackup, AudioFile

    stmt = select(AudioFile.id, AudioFile.track_id, AudioFile.library_root_id, AudioFile.relative_path,
                  AudioFile.size_bytes, AudioFile.mtime, AudioFile.content_hash, AudioFile.codec,
                  AudioFile.container, AudioFile.sample_rate_hz, AudioFile.bit_depth, AudioFile.bitrate_kbps,
                  AudioFile.lossless, AudioFile.duration_ms, AudioFile.media_version, AudioFile.created_at
                  ).where(AudioFile.status == status, AudioFile.library_root_id.in_(roots))  # fmt: skip
    if retired:  # covered by a verified Quality backup: not needed twice
        stmt = stmt.where(~exists().where(and_(AudioBackup.audio_file_id == AudioFile.id,
                                               AudioBackup.state == "verified",
                                               AudioBackup.verify_ok.is_(True))))  # fmt: skip
    yield from db.execute(stmt.order_by(AudioFile.id), execution_options={"yield_per": _YIELD})


def _original_bases(db: Session) -> list[tuple[str, Path]]:
    """``quarantine`` (inbox quarantine and the default duplicates folder), a custom ``duplicates`` backup folder
    outside it, ``compilations/archive``, ``timemachine/images`` (Phase 41: the images people add to memories and life
    chapters) and ``visualizer/images`` (Phase 44: the pictures in people's presets); a whole-server recovery puts them
    back under the data folder, where their rows point. Folders that don't exist are left out."""
    from sonara.services.settings import DuplicateSettings, get_group

    settings = get_settings()
    quarantine = settings.resolved_quarantine_dir
    found: list[tuple[str, Path]] = [("quarantine", quarantine)]
    custom = get_group(db, "duplicates", DuplicateSettings).backup_folder
    if custom:
        path = Path(custom)
        try:
            inside = path.resolve().is_relative_to(quarantine.resolve())
        except OSError:
            inside = False
        if not inside:
            found.append(("duplicates", path))
    found.append(("compilations/archive", Path(settings.data_dir) / "compilations" / "archive"))
    found.append(("timemachine/images", Path(settings.data_dir) / "timemachine" / "images"))
    found.append(("visualizer/images", Path(settings.data_dir) / "visualizer" / "images"))
    return [(name, path) for name, path in found if path.is_dir()]


def _walk(base: Path) -> Iterator[tuple[str, os.stat_result]]:
    """Regular files under ``base`` in path order (links aren't followed), as POSIX paths relative to it."""
    stack = [base]
    while stack:
        folder = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name, reverse=True)
        except OSError:
            continue
        files: list[tuple[str, os.stat_result]] = []
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    stack.append(Path(entry.path))
                elif entry.is_file():
                    files.append((Path(entry.path).relative_to(base).as_posix(), entry.stat()))
            except OSError:
                continue
        yield from sorted(files)


# --- reading listed files at capture time ---------------------------------------------------------------------------


@dataclass
class Stat:
    size: int
    mtime: float | None  # seconds (local files only)


class Sources:
    """Reads listed assets for one backup job: local files by path, location objects through Storage."""

    def __init__(self, db: Session, plan: dict[str, Any]) -> None:
        self.db = db
        self.plan = plan
        self._adapters: dict[str, Any] = {}
        self._locations: dict[str, Any] = {}

    # where an asset is
    def local_path(self, item: dict[str, Any]) -> Path | None:
        """The local file of an asset, or None when it is on a location (or its root is unknown)."""
        try:
            if item.get("loc"):
                return None
            cat = item.get("c")
            if cat in ("audio", "retired_audio"):
                root = self.plan["media"]["roots"].get(item.get("root") or "")
                if root is None or root.get("path") is None:
                    return None
                return safe_join(Path(root["path"]), item["path"])
            if cat == "videos":
                return safe_join(Path(self.plan["media"]["videos_dir"]), item["path"])
            if cat == "artwork":
                return safe_join(Path(self.plan["media"]["artwork_dir"]), item["path"])
            if cat == "originals":
                base = self.plan["media"]["bases"].get(item.get("base") or "")
                return safe_join(Path(base), item["rel"]) if base else None
        except PathNotAllowed:
            return None
        return None

    def remote_key(self, item: dict[str, Any]) -> str:
        return f"artwork/{item['path']}" if item.get("c") == "artwork" else str(item["path"])

    def _location(self, location_id: str) -> Any:
        from sonara.models import StorageLocation
        from sonara.services.vault.store import StoreUnavailable

        if location_id not in self._locations:
            location = self.db.get(StorageLocation, uuid.UUID(location_id))
            if location is None:
                raise StoreUnavailable("A library's storage location no longer exists.")
            self._locations[location_id] = location
        return self._locations[location_id]

    def _adapter(self, location_id: str) -> Any:
        from sonara.services.storage import registry

        if location_id not in self._adapters:
            self._adapters[location_id] = registry.adapter_for(self.db, self._location(location_id))
        return self._adapters[location_id]

    def check_remote(self, location_id: str) -> None:
        """Raise ``TransferBlocked`` when background reads from the location must wait (a paused backups kind, its
        window, a budget or cost stop)."""
        from sonara.services.storage import background, costs
        from sonara.services.vault.store import TransferBlocked

        reason = background.blocked_reason(self.db, "backups")
        if reason is not None:
            raise TransferBlocked(reason.removeprefix(background.WAIT_PREFIX).rstrip("."))
        location = self._location(location_id)
        if location.provider.kind != "local":
            reason = costs.background_block_reason(self.db, location)
            if reason is not None:
                raise TransferBlocked(reason)

    def stat(self, item: dict[str, Any]) -> Stat | None:
        """The asset's size now (and mtime for local files), or None when it is gone."""
        from sonara.services.storage.base import ObjectNotFound, StorageError
        from sonara.services.vault.store import StoreUnavailable

        location_id = item.get("loc")
        if location_id:
            self.check_remote(location_id)
            try:
                info = self._adapter(location_id).head(self.remote_key(item))
            except ObjectNotFound:
                return None
            except StorageError as exc:
                raise StoreUnavailable(f"A library location can't be read ({exc.code}).") from exc
            return Stat(size=info.size, mtime=None)
        path = self.local_path(item)
        if path is None:
            return None
        try:
            st = path.stat()
        except OSError:
            return None
        if not path.is_file():
            return None
        return Stat(size=st.st_size, mtime=st.st_mtime)

    def stage(self, item: dict[str, Any], target: Path) -> tuple[bytes, int]:
        """A verified copy of the asset at ``target`` (local files are copied and hashed in one pass; location
        objects are downloaded through Storage in the ``backups`` transfer kind). Returns (SHA-256, size).
        ``FileNotFoundError`` when it is gone."""
        from sonara.services.storage import background, objects
        from sonara.services.storage.base import ObjectNotFound, StorageError
        from sonara.services.vault.store import StoreUnavailable

        location_id = item.get("loc")
        if location_id:
            self.check_remote(location_id)
            try:
                with background.transfer("backups"):
                    info, digest = objects.get_to_file(self.db, self._location(location_id), self.remote_key(item),
                                                       target, adapter=self._adapter(location_id))  # fmt: skip
            except ObjectNotFound:
                raise FileNotFoundError(item.get("path")) from None
            except StorageError as exc:
                raise StoreUnavailable(f"A library location can't be read ({exc.code}).") from exc
            return digest, info.size
        path = self.local_path(item)
        if path is None:
            raise FileNotFoundError(item.get("path"))
        partial = target.with_name(target.name + ".partial")
        hasher, size = hashlib.sha256(), 0
        try:
            with open(path, "rb") as source, open(partial, "wb") as out:
                while chunk := source.read(_CHUNK):
                    out.write(chunk)
                    hasher.update(chunk)
                    size += len(chunk)
            os.replace(partial, target)
        finally:
            with contextlib.suppress(OSError):
                partial.unlink()
        return hasher.digest(), size

    def hash_local(self, path: Path) -> tuple[bytes, int]:
        digest, size = hashlib.sha256(), 0
        with open(path, "rb") as source:
            while chunk := source.read(_CHUNK):
                digest.update(chunk)
                size += len(chunk)
        return digest.digest(), size


# --- hashes computed during the job (shared by its destinations) ----------------------------------------------------


class HashCache:
    """SHA-256 of assets read during this job, by asset key and (size, mtime): a second destination doesn't read a
    file again to learn its hash. A SQLite file in the job's work folder (kept across hand-offs)."""

    def __init__(self, path: Path) -> None:
        self.conn = sqlite3.connect(path)
        self.conn.execute("CREATE TABLE IF NOT EXISTS hashes (key TEXT PRIMARY KEY, size INTEGER, mtime REAL, "
                          "sha BLOB)")  # fmt: skip

    def get(self, key: str, stat: Stat) -> bytes | None:
        row = self.conn.execute("SELECT size, mtime, sha FROM hashes WHERE key = ?", (key,)).fetchone()
        if row is None or row[0] != stat.size or row[1] != stat.mtime:
            return None
        return bytes(row[2])

    def put(self, key: str, stat: Stat, sha: bytes) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO hashes VALUES (?, ?, ?, ?)", (key, stat.size, stat.mtime, sha)
        )

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.conn.commit()
        self.conn.close()
