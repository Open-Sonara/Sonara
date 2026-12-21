"""How much space everything takes, by what it is (Phase 43, Sonara Insights): ``storage_category_days``.

Two sizes, defined here and nowhere else:

* **Logical size**: the music and videos in the library, each file once: ``audio_files`` that are ``present`` and
  ``video_files`` that are. What the library's own size says (``browse.library_stats``).
* **Physical size**: everything Sonara stores, wherever it is: the logical size, plus audio that's on disk but not in
  the library (unreadable, in the recycle bin, replaced, in quarantine), other copies of the same files, artwork,
  stored variants, caches, work folders, backups, exports and the database.

:data:`CATEGORIES` says what each category counts. Every byte is in one category only: a Quality backup is its copy on
a location, or a Vault object when the Vault keeps it, never both; what's in the recycle bin isn't in ``audio``.
Not included: installed modules and themes, and images added to Time Machine chapters (they are small and not walked).

Sizes come from the database where it knows them (``counted``), from adding up a folder (``walked``), or from
PostgreSQL (``reported``). Folders are only walked by the daily task (:func:`record`), with a time limit: a category that
couldn't be measured in time, or at all, has no size that day (null, never 0). ``unsized`` counts objects whose size
isn't known although they are there (a copy whose provider never said): the bytes are then at least that much.

These are sizes by kind. ``storage_usage_records.stored_bytes`` is the size of a location, whatever is on it. Never add
the two together.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, and_, case, delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import PathNotAllowed
from sonara.core.ids import uuid7
from sonara.core.paths import safe_join
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artwork,
    AudioFile,
    AudioVariant,
    BackupRecord,
    DuplicateBackup,
    LibraryRoot,
    MediaAssetLocation,
    StorageCategoryDay,
    StorageLocation,
    VaultDestination,
    VaultObject,
    VideoFile,
)

logger = logging.getLogger("sonara.storage.sizes")

CATEGORIES: dict[str, str] = {
    "audio": "Music in the library",
    "audio_held": "Audio outside the library: in the recycle bin, replaced, unreadable or in quarantine",
    "video": "Music videos",
    "artwork": "Covers and artist images, with their thumbnails",
    "replica": "Other copies of music, videos and artwork on storage locations",
    "variant": "Stored streaming variants",
    "media_cache": "Local copies of files on storage locations",
    "transcode_cache": "Transcoded copies, prepared videos and spectrograms",
    "staging": "Downloads and other work in progress",
    "quality_backup": "Backups of replaced audio files",
    "vault": "Sonara Vault's recovery points",
    "backup": "Database backups",
    "export": "Exported files",
    "database": "The database",
}
LOGICAL = ("audio", "video")
WALK_BUDGET_S = 300.0  # for all folders of one run together
ARTWORK_BATCH = 500


@dataclass(frozen=True, slots=True)
class Size:
    """What one category takes on one location (None: the server's own folders). ``bytes`` None: not measured;
    ``unsized``: how many of the objects have no known size."""

    category: str
    location_id: uuid.UUID | None
    bytes: int | None
    objects: int | None
    basis: str
    unsized: int = 0


# --- what counts --------------------------------------------------------------------------------------------------


def _left_the_disk() -> ColumnElement[bool]:
    """A replaced original whose file is gone (its row stays, under a placeholder path)."""
    from sonara.services.library.catalog import RETIRED_PATH_PREFIX

    return AudioFile.relative_path.startswith(RETIRED_PATH_PREFIX, autoescape=True)


def in_library() -> ColumnElement[bool]:
    """Audio files that make up the logical size."""
    return AudioFile.status == "present"


def on_disk() -> ColumnElement[bool]:
    """Audio files that take space where their library is: everything but files that are missing and replaced
    originals that were removed."""
    return and_(AudioFile.status != "missing", or_(AudioFile.status != "retired", ~_left_the_disk()))


def totals(sizes: Iterable[Size]) -> dict[str, Any]:
    """The logical and physical size of these categories. ``unmeasured`` lists categories without a size and
    ``unsized`` counts objects without one: the physical size is then at least what it says."""
    logical = physical = unsized = 0
    unmeasured: set[str] = set()
    for size in sizes:
        if size.bytes is None:
            unmeasured.add(size.category)
            continue
        unsized += size.unsized
        physical += size.bytes
        if size.category in LOGICAL:
            logical += size.bytes
    return {"logical_bytes": logical, "physical_bytes": physical,
            "unmeasured": sorted(unmeasured, key=list(CATEGORIES).index), "unsized": unsized}  # fmt: skip


# --- from the database --------------------------------------------------------------------------------------------


def counted(db: Session) -> list[Size]:
    """The categories whose sizes the database knows."""
    found: dict[tuple[str, uuid.UUID | None], list[Any]] = {}

    def add(category: str, rows: Iterable[Any]) -> None:
        """``rows``: (location, bytes, objects, objects without a size)."""
        for location_id, size, objects, unknown in rows:
            entry = found.setdefault((category, location_id), [0, 0, 0])
            entry[0] += int(size or 0)
            entry[1] += int(objects or 0)
            entry[2] += int(unknown or 0)

    def grouped(column: Any, size: Any, *where: Any, join: Any = None, on: Any = None) -> Any:
        stmt = select(column, func.sum(size), func.count(), func.count().filter(size.is_(None)))
        if join is not None:
            stmt = stmt.join(join, on)
        return db.execute(stmt.where(*where).group_by(column))

    root = LibraryRoot.storage_location_id
    at_root = {"join": LibraryRoot, "on": LibraryRoot.id == AudioFile.library_root_id}
    add("audio", grouped(root, AudioFile.size_bytes, in_library(), **at_root))
    add("audio_held", grouped(root, AudioFile.size_bytes, on_disk(), ~in_library(), **at_root))
    add("audio_held", grouped(DuplicateBackup.storage_location_id, DuplicateBackup.size_bytes,
                              DuplicateBackup.status == "backed_up",
                              DuplicateBackup.storage_location_id.isnot(None)))  # fmt: skip
    add("video", grouped(VideoFile.storage_location_id, VideoFile.size_bytes, VideoFile.status != "missing"))
    add("artwork", grouped(Artwork.storage_location_id, Artwork.size_bytes, Artwork.id.isnot(None)))
    copy = MediaAssetLocation
    kind = case((copy.asset_type == "variant", "variant"),
                (copy.asset_type == "backup", "backup"),
                (copy.role == "backup", "quality_backup"), else_="replica")  # fmt: skip
    copies = db.execute(
        select(kind, copy.location_id, func.sum(copy.size_bytes), func.count(),
               func.count().filter(copy.size_bytes.is_(None)))
        .where(copy.state.in_(("present", "archived", "restoring"))).group_by(kind, copy.location_id)
    )  # fmt: skip
    for category, *row in copies:
        add(category, [row])
    none: Any = None
    add("variant", [(none, *row) for row in db.execute(
        select(func.sum(AudioVariant.size_bytes), func.count(), func.count().filter(AudioVariant.size_bytes.is_(None)))
        .where(AudioVariant.local_path.isnot(None))) if row[1]])  # fmt: skip
    stored = func.coalesce(VaultObject.stored_size, VaultObject.plaintext_size)
    add("vault", grouped(VaultDestination.storage_location_id, stored, VaultObject.state == "present",
                         join=VaultObject, on=VaultObject.destination_id == VaultDestination.id))  # fmt: skip
    add("backup", grouped(BackupRecord.storage_location_id, BackupRecord.size_bytes,
                          BackupRecord.storage_location_id.isnot(None), BackupRecord.object_key.isnot(None)))  # fmt: skip
    for category in ("audio", "video", "artwork"):  # an empty library is 0, not unknown
        if not any(key[0] == category for key in found):
            found[(category, None)] = [0, 0, 0]
    return [Size(category, location_id, size, objects, "counted", unknown)
            for (category, location_id), (size, objects, unknown) in sorted(
                found.items(), key=lambda i: (list(CATEGORIES).index(i[0][0]), str(i[0][1] or "")))]  # fmt: skip


def database(db: Session) -> Size:
    size = db.scalar(text("SELECT pg_database_size(current_database())"))
    return Size("database", None, int(size) if size is not None else None, None, "reported")


# --- from the folders ---------------------------------------------------------------------------------------------


class _OutOfTime(Exception):
    pass


def _walk(folder: Path, deadline: float, skip: frozenset[Path]) -> Iterator[int]:
    """The size of every file under a folder. Links are not followed."""
    waiting = [folder]
    while waiting:
        if time.monotonic() > deadline:
            raise _OutOfTime
        with os.scandir(waiting.pop()) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if Path(entry.path) not in skip:
                            waiting.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        yield entry.stat(follow_symlinks=False).st_size
                except FileNotFoundError:  # it went while this looked
                    continue


def _outermost(paths: Sequence[Path]) -> list[Path]:
    """The folders without those that are inside another one of them."""
    found = list(dict.fromkeys(Path(os.path.abspath(p)) for p in paths))
    return [p for p in found if not any(other in p.parents for other in found)]


def folders(db: Session) -> dict[str, list[Path]]:
    """The server's own folders whose sizes the database doesn't know."""
    from sonara.services.library import artwork, duplicates, transcode
    from sonara.services.quality import assets
    from sonara.services.storage import config, routing

    s = get_settings()
    data, cache = s.data_dir, s.resolved_cache_dir
    downloads = s.resolved_downloads_dir / ".sonara-tmp"
    return {
        "audio_held": [s.resolved_quarantine_dir, duplicates.backup_base(duplicates.settings(db)),
                       data / "compilations" / "archive"],
        "media_cache": [config.cache_dir(), artwork.artwork_cache_dir()],
        "transcode_cache": [transcode.cache_dir(), cache / "video", cache / "spectrograms",
                            cache / "visualizer"],
        "staging": [downloads, routing.local_dir(db, "acquisition_temp", default=downloads), config.staging_dir(),
                    assets.staging_root(), data / "migration" / "tmp", data / "migration" / "uploads",
                    data / "compilations" / "work"],
        "backup": [s.resolved_backup_dir],
        "export": [data / "exports", data / "migration" / "exports"],
    }  # fmt: skip


def walked(wanted: dict[str, list[Path]], *, budget_s: float = WALK_BUDGET_S) -> list[Size]:
    """Add up the folders. One that can't be read, or that there was no time for, makes its category unknown; one
    that doesn't exist is empty."""
    deadline = time.monotonic() + budget_s
    skip = frozenset(
        {Path(os.path.abspath(get_settings().resolved_backup_dir / "vault"))}
    )  # the Vault's own repository is in ``vault``
    out = []
    for category, paths in wanted.items():
        size = objects = 0
        done = True
        for path in _outermost(paths):
            try:
                if path.is_dir():
                    for n in _walk(path, deadline, skip):
                        size, objects = size + n, objects + 1
            except _OutOfTime:
                logger.info("folder not measured: no time left", extra={"category": category})
                done = False
                break
            except OSError as exc:
                logger.info("folder not measured", extra={"category": category, "error": type(exc).__name__})
                done = False
                break
        out.append(Size(category, None, size if done else None, objects if done else None, "walked"))
    return out


# --- artwork ------------------------------------------------------------------------------------------------------


def artwork_size(artwork: Artwork) -> int | None:
    """An image's original and thumbnails together, from the artwork folder. A file that's gone takes no space; None
    when the folder can't be read."""
    from sonara.services.library import artwork as service

    total = 0
    for relative in service.files(artwork):
        try:
            total += safe_join(service.artwork_dir(), relative).stat().st_size
        except FileNotFoundError:
            continue
        except (OSError, PathNotAllowed):
            return None
    return total


def backfill_artwork(*, budget_s: float = 120.0) -> int:
    """Measure images stored before sizes were recorded (Phase 43): files in the artwork folder one by one, images on
    a storage location from its listing. Commits as it goes; what there's no time for is left for the next day."""
    from sonara.db.session import session_scope
    from sonara.services.library import artwork as service

    deadline = time.monotonic() + budget_s
    done = 0
    if not service.artwork_dir().is_dir():  # not mounted: nothing to learn about the images in it
        return 0
    after: uuid.UUID | None = None
    while time.monotonic() < deadline:
        with session_scope() as db:
            stmt = select(Artwork).where(Artwork.size_bytes.is_(None), Artwork.storage_location_id.is_(None))
            if after is not None:
                stmt = stmt.where(Artwork.id > after)
            rows = list(db.scalars(stmt.order_by(Artwork.id).limit(ARTWORK_BATCH)))
            for row in rows:
                row.size_bytes = artwork_size(row)
                done += row.size_bytes is not None
        if len(rows) < ARTWORK_BATCH:
            break
        after = rows[-1].id
    with session_scope() as db:
        locations = list(db.scalars(select(Artwork.storage_location_id).where(
            Artwork.size_bytes.is_(None), Artwork.storage_location_id.isnot(None)).distinct()))  # fmt: skip
    for location_id in locations:
        if location_id is not None and time.monotonic() < deadline:
            done += _backfill_remote_artwork(location_id, deadline)
    return done


def _backfill_remote_artwork(location_id: uuid.UUID, deadline: float) -> int:
    """Images on a storage location: one listing (1,000 objects a request) instead of a request per file."""
    from sonara.db.session import session_scope
    from sonara.services.library import artwork as service
    from sonara.services.storage import registry
    from sonara.services.storage.base import StorageError

    sizes: dict[str, int] = {}
    with session_scope() as db:
        location = db.get(StorageLocation, location_id)
        if location is None:
            return 0
        adapter = registry.adapter_for(db, location)
    cursor: str | None = None
    try:
        while time.monotonic() < deadline:
            page = adapter.list("artwork/", cursor=cursor, limit=1000)
            sizes.update({o.key.removeprefix("artwork/"): o.size for o in page.objects})
            cursor = page.cursor
            if not cursor:
                break
        else:
            return 0
    except StorageError as exc:
        logger.info("artwork not measured", extra={"location_id": str(location_id), "error": exc.code})
        return 0
    done = 0
    with session_scope() as db:
        rows = db.scalars(select(Artwork).where(Artwork.size_bytes.is_(None),
                                                Artwork.storage_location_id == location_id))  # fmt: skip
        for row in rows:
            row.size_bytes = sum(sizes.get(name, 0) for name in service.files(row))
            done += 1
    return done


# --- the daily record ---------------------------------------------------------------------------------------------


def store(db: Session, day: date, sizes: Sequence[Size]) -> None:
    """Write a day's sizes; measuring again the same day replaces them."""
    table = StorageCategoryDay
    db.execute(delete(table).where(table.day == day, table.category.in_({s.category for s in sizes})))
    if sizes:
        db.execute(insert(table), [{"id": uuid7(), "day": day, "category": s.category, "location_id": s.location_id,
                                    "bytes": s.bytes, "objects": s.objects, "unsized": s.unsized, "basis": s.basis,
                                    "measured_at": utcnow()} for s in sizes])  # fmt: skip


def record(*, budget_s: float = WALK_BUDGET_S) -> int:
    """``metrics.daily``: measure everything and store today's row per category and location. Only in a worker."""
    from sonara.db.session import session_scope

    backfill_artwork()
    with session_scope() as db:
        wanted = folders(db)
    found = walked(wanted, budget_s=budget_s)  # no transaction stays open while folders are read
    with session_scope() as db:
        known = counted(db)
        store(db, utcnow().date(), merge([*known, *found, database(db)]))
    return len(known) + len(found) + 1


def merge(sizes: Iterable[Size]) -> list[Size]:
    """One entry per category and location (``audio_held`` is counted on library locations and walked in the server's
    own folders). Unknown wins: a sum that misses a part isn't a size."""
    out: dict[tuple[str, uuid.UUID | None], Size] = {}
    for size in sizes:
        key = (size.category, size.location_id)
        have = out.get(key)
        if have is None:
            out[key] = size
            continue
        out[key] = Size(*key, _sum(have.bytes, size.bytes), _sum(have.objects, size.objects),
                        "walked" if "walked" in (have.basis, size.basis) else have.basis,
                        have.unsized + size.unsized)  # fmt: skip
    return list(out.values())


def _sum(a: int | None, b: int | None) -> int | None:
    return None if a is None or b is None else a + b


# --- reading ------------------------------------------------------------------------------------------------------


def days(
    db: Session, since: date, until: date, *, categories: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    """The recorded sizes from ``since`` to ``until`` (inclusive): ``{day, category, location_id, bytes, objects,
    unsized, basis, measured_at}``, by day. A day without rows wasn't measured."""
    table = StorageCategoryDay
    stmt = select(table).where(table.day >= since, table.day <= until)
    if categories is not None:
        stmt = stmt.where(table.category.in_(categories))
    return [{"day": r.day, "category": r.category, "location_id": r.location_id, "bytes": r.bytes,
             "objects": r.objects, "unsized": r.unsized, "basis": r.basis, "measured_at": r.measured_at}
            for r in db.scalars(stmt.order_by(table.day, table.category, table.location_id))]  # fmt: skip


def latest(db: Session, on: date | None = None) -> dict[str, Any] | None:
    """The last measured day (up to ``on``): ``{day, measured_at, logical_bytes, physical_bytes, unmeasured, unsized,
    categories: [...]}``, or None before the first one."""
    table = StorageCategoryDay
    stmt = select(func.max(table.day))
    if on is not None:
        stmt = stmt.where(table.day <= on)
    day = db.scalar(stmt)
    if day is None:
        return None
    rows = days(db, day, day)
    return {"day": day, "measured_at": max(r["measured_at"] for r in rows), **totals(map(_size, rows)),
            "categories": rows}  # fmt: skip


def _size(row: dict[str, Any]) -> Size:
    return Size(
        row["category"], row["location_id"], row["bytes"], row["objects"], row["basis"], row["unsized"]
    )


def history(db: Session, since: date, until: date) -> list[dict[str, Any]]:
    """``{day, logical_bytes, physical_bytes, unmeasured, unsized}`` for every measured day of the range."""
    by_day: dict[date, list[Size]] = {}
    for row in days(db, since, until):
        by_day.setdefault(row["day"], []).append(_size(row))
    return [{"day": day, **totals(sizes)} for day, sizes in sorted(by_day.items())]


__all__ = ["CATEGORIES", "LOGICAL", "Size", "backfill_artwork", "counted", "days", "history", "in_library", "latest",
           "on_disk", "record", "totals"]  # fmt: skip
