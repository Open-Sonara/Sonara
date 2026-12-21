"""How the API processes tell each other about players and who follows them. One process needs little of it: frames only
travel here when somebody at another process follows a player, and one that isn't taken in time is replaced by the next.

``RedisTransport`` is what runs; ``MemoryTransport`` lets tests put several hubs beside each other in one process.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from typing import Protocol

import redis

from sonara.core.config import get_settings
from sonara.core.redis import get_redis

logger = logging.getLogger(__name__)
Handler = Callable[[str, str], None]  # (channel, text)

__all__ = ["Handler", "MemoryTransport", "RedisTransport", "Transport"]


class Transport(Protocol):
    def start(self, handler: Handler) -> None:
        """Hand every message of a subscribed channel to ``handler`` (from a thread of its own). Calling it again is fine."""

    def subscribe(self, channel: str) -> None: ...
    def unsubscribe(self, channel: str) -> None: ...
    def publish(self, channel: str, text: str) -> None: ...
    def put(self, key: str, field: str, value: str, ttl_s: int) -> None:
        """One entry of a hash that is forgotten ``ttl_s`` after its last entry was put."""

    def drop(self, key: str, field: str, only: str | None = None) -> None:
        """Take an entry out (with ``only``: when this text is still in it)."""

    def entries(self, key: str) -> dict[str, str]: ...
    def count(self, key: str) -> int: ...


class RedisTransport:
    """Nothing here raises: without Redis the players and screens of this process still find each other."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._channels: set[str] = set()
        self._pubsub: redis.client.PubSub | None = None
        self._thread: threading.Thread | None = None
        self._handler: Handler | None = None
        self._ready = threading.Event()

    def start(self, handler: Handler) -> None:
        with self._lock:
            self._handler = handler
            if self._thread is None or not self._thread.is_alive():
                self._ready.clear()
                self._thread = threading.Thread(target=self._listen, name="visualizer-listener", daemon=True)
                self._thread.start()

    def _listen(self) -> None:
        while True:
            try:
                client = redis.Redis.from_url(get_settings().redis_url, decode_responses=True, socket_connect_timeout=2,
                                              health_check_interval=30)  # fmt: skip
                pubsub = client.pubsub(ignore_subscribe_messages=True)
                with self._lock:
                    if self._channels:
                        pubsub.subscribe(*self._channels)
                    self._pubsub = pubsub
                self._ready.set()
                while True:
                    if not pubsub.subscribed:
                        time.sleep(0.05)
                        continue
                    message = pubsub.get_message(timeout=1.0)
                    if message and message.get("type") == "message" and self._handler is not None:
                        self._handler(str(message["channel"]), str(message["data"]))
            except Exception:
                logger.warning("the visualizer's listener lost Redis; reconnecting", exc_info=True)
                with self._lock:
                    self._pubsub = None
                time.sleep(2)

    def subscribe(self, channel: str) -> None:
        with self._lock:
            self._channels.add(channel)
            if self._pubsub is not None:
                with contextlib.suppress(redis.RedisError, OSError):
                    self._pubsub.subscribe(channel)

    def unsubscribe(self, channel: str) -> None:
        with self._lock:
            self._channels.discard(channel)
            if self._pubsub is not None:
                with contextlib.suppress(redis.RedisError, OSError):
                    self._pubsub.unsubscribe(channel)  # type: ignore[no-untyped-call]

    def publish(self, channel: str, text: str) -> None:
        with contextlib.suppress(redis.RedisError, OSError):
            get_redis().publish(channel, text)

    def put(self, key: str, field: str, value: str, ttl_s: int) -> None:
        try:
            pipe = get_redis().pipeline()
            pipe.hset(key, field, value)
            pipe.expire(key, ttl_s)
            pipe.execute()
        except (redis.RedisError, OSError):
            logger.warning("could not note a player or a screen in Redis")

    def drop(self, key: str, field: str, only: str | None = None) -> None:
        with contextlib.suppress(redis.RedisError, OSError):
            client = get_redis()
            if only is None or client.hget(key, field) == only:
                client.hdel(key, field)

    def entries(self, key: str) -> dict[str, str]:
        try:
            found: dict[str, str] = get_redis().hgetall(key)  # type: ignore[assignment]
            return {str(k): str(v) for k, v in found.items()}
        except (redis.RedisError, OSError):
            return {}

    def count(self, key: str) -> int:
        try:
            return int(get_redis().hlen(key))
        except (redis.RedisError, OSError):
            return 0


class MemoryTransport:
    """A Redis of its own for tests: hubs that share one ``shared()`` are like API processes that share a Redis. Messages are
    delivered at once, in the thread that publishes them."""

    def __init__(self, beside: MemoryTransport | None = None) -> None:
        self.hashes: dict[str, dict[str, str]] = beside.hashes if beside else defaultdict(dict)
        self.peers: list[MemoryTransport] = beside.peers if beside else []
        self.peers.append(self)
        self.channels: set[str] = set()
        self.published: list[tuple[str, str]] = []
        self.handler: Handler | None = None

    def start(self, handler: Handler) -> None:
        self.handler = handler

    def subscribe(self, channel: str) -> None:
        self.channels.add(channel)

    def unsubscribe(self, channel: str) -> None:
        self.channels.discard(channel)

    def publish(self, channel: str, text: str) -> None:
        self.published.append((channel, text))
        for peer in list(self.peers):
            if channel in peer.channels and peer.handler is not None:
                peer.handler(channel, text)

    def put(self, key: str, field: str, value: str, ttl_s: int) -> None:
        self.hashes[key][field] = value

    def drop(self, key: str, field: str, only: str | None = None) -> None:
        if only is None or self.hashes[key].get(field) == only:
            self.hashes[key].pop(field, None)

    def entries(self, key: str) -> dict[str, str]:
        return dict(self.hashes[key])

    def count(self, key: str) -> int:
        return len(self.hashes[key])
