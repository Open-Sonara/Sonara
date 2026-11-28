"""Dependency and process health checks."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import redis
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.paths import directory_health

logger = logging.getLogger(__name__)

WORKER_HEARTBEAT_PREFIX = "sonara:health:worker:"
SCHEDULER_HEARTBEAT_KEY = "sonara:health:scheduler"
HEARTBEAT_TTL_S = 90


@dataclass(slots=True)
class ServiceHealth:
    status: str  # ok | degraded | down
    latency_ms: float | None = None
    detail: str | None = None
    last_heartbeat_at: datetime | None = None


def check_database(db: Session) -> ServiceHealth:
    start = time.perf_counter()
    try:
        version = db.execute(text("SHOW server_version")).scalar_one()
    except SQLAlchemyError as exc:
        logger.warning("database health check failed", exc_info=exc)
        return ServiceHealth("down", detail="Database is unreachable")
    return ServiceHealth("ok", round((time.perf_counter() - start) * 1000, 2), f"PostgreSQL {version}")


def check_redis(client: redis.Redis) -> ServiceHealth:
    start = time.perf_counter()
    try:
        client.ping()
    except redis.RedisError:
        return ServiceHealth("down", detail="Redis is unreachable")
    return ServiceHealth("ok", round((time.perf_counter() - start) * 1000, 2))


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str | bytes) or not value:
        return None
    try:
        return datetime.fromtimestamp(float(value), UTC)
    except ValueError:
        return None


def check_workers(client: redis.Redis) -> ServiceHealth:
    try:
        keys = list(client.scan_iter(match=WORKER_HEARTBEAT_PREFIX + "*", count=100))
        stamps = [_parse_ts(v) for v in client.mget(keys)] if keys else []
    except redis.RedisError:
        return ServiceHealth("down", detail="Cannot read worker heartbeats (Redis unreachable)")
    live = [s for s in stamps if s is not None]
    if not live:
        return ServiceHealth("down", detail="No worker heartbeat received")
    count = len(live)
    return ServiceHealth(
        "ok", detail=f"{count} worker{'s' if count != 1 else ''} online", last_heartbeat_at=max(live)
    )


def check_scheduler(client: redis.Redis) -> ServiceHealth:
    try:
        stamp = _parse_ts(client.get(SCHEDULER_HEARTBEAT_KEY))
    except redis.RedisError:
        return ServiceHealth("down", detail="Cannot read scheduler heartbeat (Redis unreachable)")
    if stamp is None:
        return ServiceHealth("down", detail="No scheduler heartbeat received")
    return ServiceHealth("ok", last_heartbeat_at=stamp)


def write_heartbeat(client: redis.Redis, key: str) -> None:
    try:
        client.set(key, str(time.time()), ex=HEARTBEAT_TTL_S)
    except redis.RedisError:
        logger.warning("could not write heartbeat", extra={"key": key})


@dataclass(slots=True)
class StorageUsage:
    label: str
    path: str
    total_bytes: int | None
    free_bytes: int | None
    used_bytes: int | None


def storage_usage() -> list[StorageUsage]:
    settings = get_settings()
    locations: list[tuple[str, Path]] = [
        ("Data", settings.data_dir),
        ("Downloads", settings.resolved_downloads_dir),
        *(
            ("Music" if len(settings.library_bases) == 1 else f"Music {i}", b)
            for i, b in enumerate(settings.library_bases, 1)
        ),
    ]
    seen: set[str] = set()
    result = []
    for label, path in locations:
        if str(path) in seen:
            continue
        seen.add(str(path))
        h = directory_health(path)
        used = (
            h.total_bytes - h.free_bytes if h.total_bytes is not None and h.free_bytes is not None else None
        )
        result.append(StorageUsage(label, str(path), h.total_bytes, h.free_bytes, used))
    return result
