"""A small cache for answers that are expensive to compute, in Redis as JSON.

It **fails open**: without Redis, or when a value doesn't fit, the answer is computed again and nothing else changes. So
whatever decides *whether someone may see* a value belongs into the key (the person, their library restrictions, the version
of the data), never into a check after reading.

``key(namespace, *parts)`` hashes its parts, so they may be long and may hold ids; they never appear in Redis.
:func:`generation` is a number to put into a key and :func:`bump` raises it: everything cached under the old one is never
read again (it expires by itself).
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime
from typing import Any
from uuid import UUID

import redis

from sonara.core.redis import get_redis

__all__ = ["MAX_BYTES", "bump", "digest", "generation", "get", "key", "put"]

logger = logging.getLogger(__name__)

PREFIX = "sonara:cache:"
MAX_BYTES = 1_000_000  # a larger answer isn't kept: it would push everything else out of a small Redis
GENERATION_TTL_S = 30 * 86400  # longer than anything is cached


def _default(value: Any) -> Any:
    if isinstance(value, UUID | date | datetime):
        return value.isoformat() if not isinstance(value, UUID) else str(value)
    if isinstance(value, set | frozenset):
        return sorted(value, key=str)
    raise TypeError(f"{type(value).__name__} can't be cached")


def digest(*parts: Any) -> str:
    """A stable SHA-256 of JSON-like parts (ids, dates and sets allowed)."""
    text = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=_default, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def key(namespace: str, *parts: Any) -> str:
    return f"{PREFIX}{namespace}:{digest(*parts)}"


def get(cache_key: str) -> Any | None:
    """The cached value, or None (also when Redis doesn't answer or the value can't be read)."""
    try:
        raw = get_redis().get(cache_key)
    except redis.RedisError:
        return None
    if raw is None:
        return None
    try:
        return json.loads(str(raw))
    except ValueError:
        return None


def put(cache_key: str, value: Any, ttl_s: int) -> bool:
    """Keep a JSON-ready value for ``ttl_s`` seconds. False when it wasn't kept."""
    if ttl_s <= 0:
        return False
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode()) > MAX_BYTES:
        return False
    try:
        get_redis().set(cache_key, text, ex=ttl_s)
    except redis.RedisError:
        logger.debug("could not cache an answer", exc_info=True)
        return False
    return True


def generation(name: str) -> int:
    """The current generation of ``name`` (0 until it's raised, and without Redis)."""
    try:
        raw = get_redis().get(f"{PREFIX}generation:{name}")
        return int(str(raw)) if raw is not None else 0
    except (redis.RedisError, ValueError):
        return 0


def bump(name: str) -> None:
    """Forget everything cached under ``name``'s current generation."""
    try:
        pipe = get_redis().pipeline()
        pipe.incr(f"{PREFIX}generation:{name}")
        pipe.expire(f"{PREFIX}generation:{name}", GENERATION_TTL_S)
        pipe.execute()
    except redis.RedisError:
        logger.warning("could not forget cached answers of %s", name)
