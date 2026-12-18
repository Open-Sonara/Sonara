"""How full storage is and how long it lasts (Phase 43): locations with a size limit of their own, and this server's disks.

**Growth** is a straight line through what was stored on the last :data:`WINDOW_DAYS` days (least squares), and needs at least
:data:`MIN_DAYS` measured ones; before that it isn't known. ``full_on`` is where the line meets the limit. Both are
estimates: they say what happens if it goes on like this.

A **limit** (``quota_bytes``) is measured against what Sonara stores on the location. A **disk** is measured as it is, with
whatever else is on it, but only Sonara's part of it can be followed: the growth is that of the folders Sonara keeps there
(local locations and its own folders), by the sizes that are measured once a day.

A disk is one file system: folders on the same one are one entry, because they fill up together. Its path is never in an
answer; it is named by the locations on it."""

from __future__ import annotations

import os
import shutil
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.models import StorageCategoryDay, StorageLocation, StorageProvider, StorageUsageRecord
from sonara.services.storage import automation

__all__ = [
    "FAR_DAYS",
    "MIN_DAYS",
    "NEAR_DAYS",
    "NEAR_PERCENT",
    "WINDOW_DAYS",
    "Room",
    "Trend",
    "rooms",
    "trend",
]

WINDOW_DAYS = 90
MIN_DAYS = 14
FAR_DAYS = 5 * 365  # further away than this the line says nothing
NEAR_PERCENT, NEAR_DAYS = 90.0, 60  # nearly full, or full soon

Note = Literal["too_few_days", "not_growing", "far", "full"]


@dataclass(frozen=True)
class Trend:
    """Bytes a day, from ``days`` measured days since ``since`` (None: fewer than :data:`MIN_DAYS`)."""

    per_day: float | None
    days: int
    since: date | None


@dataclass(frozen=True)
class Room:
    kind: Literal["location", "disk"]
    locations: tuple[uuid.UUID, ...]  # a disk: the local locations on it
    own_folders: bool  # whether the server's own folders are on it, too
    limit_bytes: int
    used_bytes: int
    trend: Trend
    full_on: date | None = None
    note: Note | None = None  # why there is no date
    names: tuple[str, ...] = field(default=(), compare=False)

    @property
    def free_bytes(self) -> int:
        return max(0, self.limit_bytes - self.used_bytes)

    @property
    def percent(self) -> float:
        return round(100 * self.used_bytes / self.limit_bytes, 1)

    def near(self, today: date) -> bool:
        """Nearly full, or full soon if it goes on like this."""
        soon = self.full_on is not None and (self.full_on - today).days <= NEAR_DAYS
        return soon or self.percent >= NEAR_PERCENT


def trend(sizes: Mapping[date, int]) -> Trend:
    """The line through these sizes (see the module)."""
    days = sorted(sizes)
    if len(days) < MIN_DAYS:
        return Trend(None, len(days), days[0] if days else None)
    xs = [(d - days[0]).days for d in days]
    ys = [sizes[d] for d in days]
    middle, level = sum(xs) / len(xs), sum(ys) / len(ys)
    spread = sum((x - middle) ** 2 for x in xs)
    slope = sum((x - middle) * (y - level) for x, y in zip(xs, ys, strict=True)) / spread
    return Trend(slope, len(days), days[0])


def _room(today: date, *, limit: int, used: int, found: Trend, **more: object) -> Room:
    full_on: date | None = None
    note: Note | None = None
    left = max(0, limit - used)
    if left == 0:
        note = "full"
    elif found.per_day is None:
        note = "too_few_days"
    elif found.per_day < 1:
        note = "not_growing"
    elif left / found.per_day > FAR_DAYS:
        note = "far"
    else:
        full_on = today + timedelta(days=int(left / found.per_day))
    return Room(limit_bytes=limit, used_bytes=used, trend=found, full_on=full_on, note=note, **more)  # type: ignore[arg-type]


def rooms(db: Session, *, today: date | None = None) -> list[Room]:
    """Every enabled location with a limit and every disk that can be read, the fullest first."""
    today = today or utcnow().date()
    since = today - timedelta(days=WINDOW_DAYS - 1)
    rows = db.execute(
        select(StorageLocation, StorageProvider).join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
        .where(StorageLocation.enabled.is_(True)).order_by(StorageLocation.name)
    ).all()  # fmt: skip
    found = _limited(db, [loc for loc, _provider in rows], since, today)
    found += _disks(
        db, [(loc, p.flavor) for loc, p in rows if p.kind == "local" and loc.base_path], since, today
    )
    return sorted(found, key=lambda room: (-room.percent, room.kind, room.names))


def _limited(db: Session, locations: Iterable[StorageLocation], since: date, today: date) -> list[Room]:
    wanted = {loc.id: loc for loc in locations if loc.quota_bytes and loc.used_bytes is not None}
    sizes: dict[uuid.UUID, dict[date, int]] = defaultdict(dict)
    for location_id, day, stored in db.execute(
        select(StorageUsageRecord.location_id, StorageUsageRecord.day, StorageUsageRecord.stored_bytes)
        .where(StorageUsageRecord.location_id.in_(wanted), StorageUsageRecord.day >= since,
               StorageUsageRecord.day <= today, StorageUsageRecord.stored_bytes.is_not(None))
    ):  # fmt: skip
        sizes[location_id][day] = int(stored or 0)
    return [
        _room(today, limit=int(loc.quota_bytes or 0), used=int(loc.used_bytes or 0), found=trend(sizes[loc.id]),
              kind="location", locations=(loc.id,), own_folders=False, names=(loc.name,))
        for loc in wanted.values()
    ]  # fmt: skip


def _disks(db: Session, folders: list[tuple[StorageLocation, str]], since: date, today: date) -> list[Room]:
    disks: dict[int, tuple[int, int]] = {}
    on: dict[int, list[StorageLocation | None]] = defaultdict(list)
    data = get_settings().data_dir
    for location, path, flavor in (
        (None, str(data), ""),
        *((loc, str(loc.base_path), flavor) for loc, flavor in folders),
    ):
        disk = _disk(path, flavor)
        if disk is not None:
            device, total, free = disk
            disks[device] = (total, total - free)
            on[device].append(location)
    daily: dict[uuid.UUID | None, dict[date, int]] = defaultdict(dict)
    for day, location_id, size in db.execute(
        select(StorageCategoryDay.day, StorageCategoryDay.location_id, func.sum(StorageCategoryDay.bytes))
        .where(StorageCategoryDay.day >= since, StorageCategoryDay.day <= today)
        .group_by(StorageCategoryDay.day, StorageCategoryDay.location_id)
        # a day on which something couldn't be measured would look like a loss
        .having(func.count() == func.count(StorageCategoryDay.bytes))
    ):  # fmt: skip
        daily[location_id][day] = int(size or 0)
    out = []
    for device, (total, used) in disks.items():
        there = [loc for loc in on[device] if loc is not None]
        own = len(there) < len(on[device])
        parts = [daily[key] for key in (*(loc.id for loc in there), *((None,) if own else ())) if daily[key]]
        # only days that have all of them: a folder that joins later hasn't grown by its whole size
        sizes = (
            {d: sum(part[d] for part in parts) for d in set.intersection(*map(set, parts))} if parts else {}
        )
        out.append(_room(today, limit=total, used=used, found=trend(sizes), kind="disk",
                         locations=tuple(loc.id for loc in there), own_folders=own,
                         names=tuple(loc.name for loc in there)))  # fmt: skip
    return out


def _disk(path: str, flavor: str) -> tuple[int, int, int] | None:
    """``(file system, total, free)``; None when it can't be read or a network folder doesn't answer in time."""

    def read() -> tuple[int, int, int]:
        space = shutil.disk_usage(path)
        return os.stat(path).st_dev, int(space.total), int(space.free)

    try:
        if flavor not in automation.NETWORK_FLAVORS:
            found = read()
        else:
            found = automation._POOL.submit(read).result(timeout=automation.DISK_TIMEOUT_S)
    except (OSError, FutureTimeout):
        return None
    return found if found[1] > 0 else None
