"""Storage usage counters: requests and bytes per location per day, counted in Redis (cheap, from any thread) and
flushed into ``storage_usage_records`` every five minutes (``storage.usage_flush``).

Class A requests are PUT, COPY, POST and LIST; class B are GET and HEAD (how most providers bill). Counts are
Sonara's own: cost reports built on them are estimates, never the provider's bill.

Phase 34 adds ``requests_list`` (the LIST part of class A, priced separately when a profile asks), ``requests_restore``
(archive restore requests), ``requests_background`` (requests of any class made by background work, for the budget's
``max_background_requests``) and ``early_delete_byte_days`` (bytes * days left of the minimum storage duration of
objects Sonara deleted early). Bytes delivered to listeners per user, device and delivery are
:mod:`~sonara.services.storage.metering`'s.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.ids import uuid7
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import StorageUsageRecord

logger = logging.getLogger("sonara.storage.usage")

FIELDS = ("uploaded_bytes", "downloaded_bytes", "requests_class_a", "requests_class_b", "cache_hits",
          "cache_misses", "replication_bytes", "migration_bytes", "requests_list", "requests_restore",
          "requests_background", "early_delete_byte_days")  # fmt: skip
_DIRTY = "storage:usage:dirty"
_FETCH = "storage:fetch:{location}:{day}"


def _key(location_id: uuid.UUID | str, day: date) -> str:
    return f"storage:usage:{location_id}:{day.isoformat()}"


def count(
    location_id: uuid.UUID | str | None,
    *,
    requests_a: int = 0,
    requests_b: int = 0,
    uploaded: int = 0,
    downloaded: int = 0,
    cache_hits: int = 0,
    cache_misses: int = 0,
    replication: int = 0,
    migration: int = 0,
    requests_list: int = 0,
    requests_restore: int = 0,
    requests_background: int = 0,
    early_delete_byte_days: int = 0,
) -> None:
    """Add to today's counters of a location. Never raises (counting must not break storage calls)."""
    if location_id is None:
        return
    values = {"requests_class_a": requests_a, "requests_class_b": requests_b, "uploaded_bytes": uploaded,
              "downloaded_bytes": downloaded, "cache_hits": cache_hits, "cache_misses": cache_misses,
              "replication_bytes": replication, "migration_bytes": migration, "requests_list": requests_list,
              "requests_restore": requests_restore, "requests_background": requests_background,
              "early_delete_byte_days": early_delete_byte_days}  # fmt: skip
    values = {k: int(v) for k, v in values.items() if v}
    if not values:
        return
    key = _key(location_id, utcnow().date())
    try:
        pipe = get_redis().pipeline()
        for name, amount in values.items():
            pipe.hincrby(key, name, amount)
        pipe.expire(key, 7 * 86400)
        pipe.sadd(_DIRTY, key)
        pipe.execute()
    except Exception:
        logger.debug("storage usage not counted", exc_info=True)


def pending(location_id: uuid.UUID | str, day: date | None = None) -> dict[str, int]:
    """Counters not flushed yet (today's by default)."""
    try:
        raw = get_redis().hgetall(_key(location_id, day or utcnow().date()))
    except Exception:
        return {}
    return {k: int(v) for k, v in dict(raw).items() if k in FIELDS}


def flush(db: Session) -> int:
    """Move Redis counters into ``storage_usage_records`` (adding to the day's row). Returns rows touched.

    Each counter hash is renamed before it's read, so counts arriving meanwhile go to a fresh hash; if the database
    write fails, the counts are put back."""
    from sonara.models import StorageLocation

    r = get_redis()
    try:
        keys = sorted(str(k) for k in r.smembers(_DIRTY))
    except Exception:
        logger.warning("storage usage flush skipped: Redis unavailable", exc_info=True)
        return 0
    touched = 0
    for key in keys:
        parts = key.split(":")
        if len(parts) != 4:
            r.srem(_DIRTY, key)
            continue
        _, _, location_raw, day_raw = parts
        temp = f"{key}:flushing:{uuid.uuid4().hex}"
        try:
            r.srem(_DIRTY, key)
            r.rename(key, temp)
        except Exception:  # noqa: S112 - the hash is gone: nothing was counted since the last flush
            continue
        values = {k: int(v) for k, v in dict(r.hgetall(temp)).items() if k in FIELDS}
        try:
            location_id, day = uuid.UUID(location_raw), date.fromisoformat(day_raw)
        except ValueError:
            r.delete(temp)
            continue
        if not values or db.get(StorageLocation, location_id) is None:
            r.delete(temp)
            continue
        try:
            with db.begin_nested():
                stmt = insert(StorageUsageRecord).values(
                    id=uuid7(), location_id=location_id, day=day, **values
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=[StorageUsageRecord.location_id, StorageUsageRecord.day],
                    set_={name: getattr(StorageUsageRecord, name) + stmt.excluded[name] for name in values},
                )
                db.execute(stmt)
            touched += 1
            r.delete(temp)
        except Exception:
            logger.warning("storage usage flush failed; counts kept", extra={"key": key}, exc_info=True)
            pipe = r.pipeline()
            for name, amount in values.items():
                pipe.hincrby(key, name, amount)
            pipe.sadd(_DIRTY, key)
            pipe.delete(temp)
            pipe.execute()
    return touched


def record_snapshot(
    db: Session, location_id: uuid.UUID, *, stored_bytes: int | None, object_count: int | None
) -> None:
    """Today's stored volume of a location (from a usage refresh)."""
    stmt = insert(StorageUsageRecord).values(id=uuid7(), location_id=location_id, day=utcnow().date(),
                                             stored_bytes=stored_bytes, object_count=object_count)  # fmt: skip
    stmt = stmt.on_conflict_do_update(
        index_elements=[StorageUsageRecord.location_id, StorageUsageRecord.day],
        set_={"stored_bytes": stmt.excluded.stored_bytes, "object_count": stmt.excluded.object_count},
    )
    db.execute(stmt)


def daily(db: Session, location_id: uuid.UUID, *, days: int = 30) -> list[StorageUsageRecord]:
    """Recorded days of a location, oldest first (flushed counts; add :func:`pending` for today's live ones)."""
    since = utcnow().date() - timedelta(days=max(1, days) - 1)
    return list(db.scalars(select(StorageUsageRecord)
                           .where(StorageUsageRecord.location_id == location_id, StorageUsageRecord.day >= since)
                           .order_by(StorageUsageRecord.day)))  # fmt: skip


def totals(rows: list[StorageUsageRecord]) -> dict[str, Any]:
    return {name: sum(int(getattr(r, name) or 0) for r in rows) for name in FIELDS}


# --- background fetch budget (storage.background_fetch_daily_gb) --------------------------------------------------


def fetched_today(location_id: uuid.UUID | str) -> int:
    try:
        value = get_redis().get(_FETCH.format(location=location_id, day=utcnow().date().isoformat()))
    except Exception:
        return 0
    return int(value or 0)


def add_fetched(location_id: uuid.UUID | str, size: int) -> None:
    key = _FETCH.format(location=location_id, day=utcnow().date().isoformat())
    try:
        pipe = get_redis().pipeline()
        pipe.incrby(key, int(size))
        pipe.expire(key, 2 * 86400)
        pipe.execute()
    except Exception:
        logger.debug("background fetch not counted", exc_info=True)
