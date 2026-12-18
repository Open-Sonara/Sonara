"""Sonara Connect: a listener's devices see each other, hand playback over and control each other.

Each API process holds the WebSockets of the devices connected to it. Events are delivered to local
connections at once and published on Redis (channel ``connect:<user id>``) for the other processes, so any
number of API replicas work. Presence, the active device and the last reported playback state live in
Redis with expiry: none of it is durable, and the play queue itself stays in the database
(``playback_queues``), so a device that takes over loads it from there.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

import redis

from sonara.core.config import get_settings
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow

logger = logging.getLogger(__name__)

PRESENCE_TTL_S = 75  # clients ping every 25 seconds
STATE_TTL_S = 24 * 3600
ACTIONS = ("play", "pause", "toggle", "next", "previous", "seek", "volume", "shuffle", "repeat")
REPEAT_MODES = ("off", "all", "one")
PROCESS_ID = uuid.uuid4().hex
_CHANNEL = "connect:"


def _presence_key(user_id: uuid.UUID, device_id: uuid.UUID) -> str:
    return f"connect:online:{user_id}:{device_id}"


def _active_key(user_id: uuid.UUID) -> str:
    return f"connect:active:{user_id}"


def _state_key(user_id: uuid.UUID) -> str:
    return f"connect:state:{user_id}"


# --- presence, active device and state ------------------------------------------------------------------


def mark_online(user_id: uuid.UUID, device_id: uuid.UUID, connection_id: str) -> None:
    get_redis().set(_presence_key(user_id, device_id), connection_id, ex=PRESENCE_TTL_S)


def mark_offline(user_id: uuid.UUID, device_id: uuid.UUID, connection_id: str) -> bool:
    """Forget the device's presence unless a newer connection of the same device took it over."""
    client = get_redis()
    key = _presence_key(user_id, device_id)
    if client.get(key) != connection_id:
        return False
    client.delete(key)
    return True


def online_ids(user_id: uuid.UUID, device_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not device_ids:
        return set()
    try:
        values = get_redis().mget([_presence_key(user_id, d) for d in device_ids])
    except redis.RedisError:
        return set()
    return {d for d, value in zip(device_ids, values, strict=True) if value}


def active_device(user_id: uuid.UUID) -> uuid.UUID | None:
    try:
        value = get_redis().get(_active_key(user_id))
        return uuid.UUID(str(value)) if value else None
    except (redis.RedisError, ValueError):
        return None


def set_active(user_id: uuid.UUID, device_id: uuid.UUID | None) -> None:
    client = get_redis()
    if device_id is None:
        client.delete(_active_key(user_id))
    else:
        client.set(_active_key(user_id), str(device_id), ex=STATE_TTL_S)


def clear_active_if(user_id: uuid.UUID, device_id: uuid.UUID) -> bool:
    client = get_redis()
    if client.get(_active_key(user_id)) == str(device_id):
        client.delete(_active_key(user_id))
        return True
    return False


def get_state(user_id: uuid.UUID) -> dict[str, Any] | None:
    try:
        raw = get_redis().get(_state_key(user_id))
    except redis.RedisError:
        return None
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def clean_state(raw: object) -> dict[str, Any] | None:
    """The playback state a device reports, with only known, well-formed fields."""
    if not isinstance(raw, dict):
        return None
    state: dict[str, Any] = {}
    track = raw.get("track_id")
    if track is not None:
        try:
            state["track_id"] = str(uuid.UUID(str(track)))
        except ValueError:
            return None
    else:
        state["track_id"] = None
    for name, limit in (("position_ms", 24 * 3600 * 1000), ("duration_ms", 24 * 3600 * 1000)):
        value = raw.get(name)
        if isinstance(value, int | float) and not isinstance(value, bool) and 0 <= value <= limit:
            state[name] = int(value)
    if isinstance(raw.get("playing"), bool):
        state["playing"] = raw["playing"]
    volume = raw.get("volume")
    if isinstance(volume, int | float) and not isinstance(volume, bool) and 0 <= volume <= 1:
        state["volume"] = float(volume)
    if isinstance(raw.get("shuffle"), bool):
        state["shuffle"] = raw["shuffle"]
    if raw.get("repeat") in REPEAT_MODES:
        state["repeat"] = raw["repeat"]
    version = raw.get("queue_version")
    if isinstance(version, int) and not isinstance(version, bool) and version >= 0:
        state["queue_version"] = version
    # Phase 43: the play being reported and what started the track, so the device taking over goes on with both
    for name, limit in (("play_id", 64), ("source_kind", 24), ("source_ref", 96)):
        value = raw.get(name)
        if isinstance(value, str) and value and len(value) <= limit and value.isprintable():
            state[name] = value
    return state


def save_state(user_id: uuid.UUID, device_id: uuid.UUID, state: dict[str, Any]) -> dict[str, Any]:
    stored = {**state, "device_id": str(device_id), "updated_at": utcnow().isoformat()}
    get_redis().set(_state_key(user_id), json.dumps(stored), ex=STATE_TTL_S)
    return stored


def clear_state_if(user_id: uuid.UUID, device_id: uuid.UUID) -> None:
    """Forget the last playback state when it came from this device (e.g. the device was removed)."""
    state = get_state(user_id)
    if state is not None and state.get("device_id") == str(device_id):
        get_redis().delete(_state_key(user_id))


def clean_command(raw: dict[str, Any]) -> tuple[str, Any] | None:
    action = raw.get("action")
    value = raw.get("value")
    if action not in ACTIONS:
        return None
    if action == "seek":
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 24 * 3600 * 1000:
            return None
    elif action == "volume":
        if not isinstance(value, int | float) or isinstance(value, bool) or not 0 <= value <= 1:
            return None
        value = float(value)
    elif action == "shuffle":
        if not isinstance(value, bool):
            return None
    elif action == "repeat":
        if value not in REPEAT_MODES:
            return None
    else:
        value = None
    return action, value


# --- delivery ---------------------------------------------------------------------------------------------


@dataclass(eq=False)
class Connection:
    user_id: uuid.UUID
    device_id: uuid.UUID
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def offer(self, event: dict[str, Any]) -> None:
        """Queue an event for this socket from any thread; a client too slow to keep up loses events."""

        def put() -> None:
            try:
                self.queue.put_nowait(event)
            except asyncio.QueueFull:
                logger.info("connect client is not keeping up", extra={"device_id": str(self.device_id)})

        with contextlib.suppress(RuntimeError):  # the connection's event loop is gone
            self.loop.call_soon_threadsafe(put)


class Hub:
    def __init__(self) -> None:
        self._connections: dict[uuid.UUID, set[Connection]] = {}
        self._lock = threading.Lock()
        self._listener: threading.Thread | None = None

    def register(self, conn: Connection) -> None:
        with self._lock:
            self._connections.setdefault(conn.user_id, set()).add(conn)
            if self._listener is None or not self._listener.is_alive():
                self._listener = threading.Thread(target=self._listen, name="connect-listener", daemon=True)
                self._listener.start()

    def unregister(self, conn: Connection) -> None:
        with self._lock:
            conns = self._connections.get(conn.user_id)
            if conns is not None:
                conns.discard(conn)
                if not conns:
                    del self._connections[conn.user_id]

    def local_count(self) -> int:
        with self._lock:
            return sum(len(c) for c in self._connections.values())

    def publish(self, user_id: uuid.UUID, event: dict[str, Any], *, to: uuid.UUID | None = None,
                exclude: uuid.UUID | None = None) -> None:  # fmt: skip
        """Send an event to the user's devices (one device with ``to``; all but one with ``exclude``)."""
        envelope = {
            "event": event,
            "to": str(to) if to else None,
            "exclude": str(exclude) if exclude else None,
        }
        self._deliver(user_id, envelope)
        try:
            get_redis().publish(_CHANNEL + str(user_id), json.dumps({**envelope, "origin": PROCESS_ID}))
        except redis.RedisError:
            logger.warning("could not publish a Connect event to other API processes")

    def _deliver(self, user_id: uuid.UUID, envelope: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._connections.get(user_id, ()))
        for conn in targets:
            device = str(conn.device_id)
            if envelope.get("to") not in (None, device) or envelope.get("exclude") == device:
                continue
            conn.offer(envelope["event"])

    def _listen(self) -> None:
        settings = get_settings()
        while True:
            try:
                client = redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2,
                                              health_check_interval=30)  # fmt: skip
                pubsub = client.pubsub(ignore_subscribe_messages=True)
                pubsub.psubscribe(_CHANNEL + "*")
                while True:
                    message = pubsub.get_message(timeout=1.0)
                    if not message or message.get("type") != "pmessage":
                        continue
                    self._dispatch(str(message.get("channel", "")), message.get("data"))
            except Exception:
                logger.warning("Connect event listener lost Redis; reconnecting", exc_info=True)
                threading.Event().wait(2)

    def _dispatch(self, channel: str, data: object) -> None:
        try:
            envelope = json.loads(data) if isinstance(data, str) else None
            user_id = uuid.UUID(channel.removeprefix(_CHANNEL))
        except ValueError:
            return
        if not isinstance(envelope, dict) or envelope.get("origin") == PROCESS_ID:
            return  # already delivered locally
        if isinstance(envelope.get("event"), dict):
            self._deliver(user_id, envelope)


hub = Hub()
