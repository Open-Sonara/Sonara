"""Fixed-window rate limiting backed by Redis."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import redis

from sonara.core.errors import RateLimited

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Limit:
    key: str
    max_attempts: int
    window_s: int


class RateLimiter:
    """Counts attempts per key within a fixed window.

    If Redis is unavailable the limiter *fails open* (logs a warning): an outage of the cache must not
    lock every user out. Authentication still requires valid credentials.
    """

    prefix = "sonara:rl:"

    def __init__(self, client: redis.Redis) -> None:
        self._redis = client

    def check(self, *limits: Limit) -> None:
        """Raise :class:`RateLimited` if any limit is already exhausted (does not count an attempt)."""
        try:
            for limit in limits:
                key = self.prefix + limit.key
                count = self._redis.get(key)
                if count is not None and int(count) >= limit.max_attempts:
                    ttl = self._redis.ttl(key)
                    raise RateLimited(
                        max(int(ttl), 1) if isinstance(ttl, int) and ttl > 0 else limit.window_s
                    )
        except redis.RedisError:
            logger.warning("rate limiter unavailable; failing open")

    def hit(self, *limits: Limit) -> None:
        """Record one attempt against each limit."""
        try:
            pipe = self._redis.pipeline()
            for limit in limits:
                key = self.prefix + limit.key
                pipe.incr(key)
                pipe.expire(key, limit.window_s, nx=True)
            pipe.execute()
        except redis.RedisError:
            logger.warning("rate limiter unavailable; attempt not counted")

    def reset(self, *limits: Limit) -> None:
        try:
            self._redis.delete(*(self.prefix + limit.key for limit in limits))
        except redis.RedisError:
            logger.warning("rate limiter unavailable; reset skipped")
