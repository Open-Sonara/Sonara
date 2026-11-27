from __future__ import annotations

from functools import lru_cache

import redis

from sonara.core.config import get_settings


@lru_cache
def get_redis() -> redis.Redis:
    """Shared synchronous Redis client (connection-pooled, thread-safe)."""
    return redis.Redis.from_url(
        get_settings().redis_url,
        socket_connect_timeout=2,
        socket_timeout=5,
        health_check_interval=30,
        decode_responses=True,
    )
