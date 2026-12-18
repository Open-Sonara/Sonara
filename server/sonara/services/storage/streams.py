"""Active streams (Phase 34, spec §50.21.5 "maximum simultaneous streams", §50.21.10): a lease per playing device.

A stream is one device (or sign-in) playing: its id is derived from the account and the device, so every range
request of a track, and the next track on the same device, refresh the same lease instead of counting again. Leases
live in Redis sorted sets (member: the stream id, score: when the lease runs out), one set per group: ``all``,
``remote`` (clients outside the local network), ``user:<id>`` and ``a:<allowance>:<subject>`` for allowances with
a stream limit. :func:`open_stream` checks every group's limit and adds the lease atomically (Lua), so parallel
requests can't pass a limit together. A lease lasts ``storage_protection.stream_lease_s`` (90 s) after the last
stream request or playback report (:func:`heartbeat`, :func:`touch`); the web player reports playback every 15 s.

A server with nothing to enforce opens no leases. So that it can still say how many streams were playing (Phase 43),
:func:`seen` keeps a separate count there, without leases: the set ``seen`` holds an unreadable id per person and
track, says nothing else about them, isn't in :func:`listing` and is in no limit. :func:`sample` adds both up.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from collections.abc import Sequence
from typing import Any

import redis

from sonara.core.redis import get_redis

logger = logging.getLogger("sonara.storage.streams")

PREFIX = "sonara:streams:"
DEFAULT_TTL_S = 90


class StreamLimit(Exception):
    """A group's stream limit is reached. ``group`` names it; ``limit`` and ``active`` say how far."""

    def __init__(self, group: str, limit: int, active: int) -> None:
        super().__init__(group)
        self.group, self.limit, self.active = group, limit, active


def _zset(group: str) -> str:
    return f"{PREFIX}z:{group}"


def _info(stream_id: str) -> str:
    return f"{PREFIX}i:{stream_id}"


def stream_id_for(user_id: uuid.UUID | str, session_key: str | None) -> str:
    """The lease of one account on one device or sign-in (stable across tracks and range requests)."""
    raw = f"{user_id}|{session_key or '-'}".encode()
    return hashlib.sha256(raw).hexdigest()[:32]


# KEYS: the group sets, then the info hash. ARGV: now, expiry, stream id, the groups' names joined with ",", the info
# fields as alternating names and values (after the limits), and one limit per group first (-1: none).
# Returns {1} or {0, group index, active count}.
_OPEN = """
local unpack = unpack or table.unpack
local now = tonumber(ARGV[1])
local expiry = tonumber(ARGV[2])
local member = ARGV[3]
local names = ARGV[4]
local n = #KEYS - 1
local info = KEYS[#KEYS]
for i = 1, n do
  redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now)
end
for i = 1, n do
  local limit = tonumber(ARGV[4 + i])
  if limit >= 0 and not redis.call('ZSCORE', KEYS[i], member) then
    local active = redis.call('ZCARD', KEYS[i])
    if active >= limit then return {0, i, active} end
  end
end
local previous = redis.call('HGET', info, 'groups')
if previous then
  for g in string.gmatch(previous, '([^,]+)') do
    local keep = false
    for i = 1, n do
      if KEYS[i] == g then keep = true end
    end
    if not keep then redis.call('ZREM', g, member) end
  end
end
for i = 1, n do
  redis.call('ZADD', KEYS[i], expiry, member)
  redis.call('EXPIRE', KEYS[i], math.floor(expiry - now) + 60)
end
local fields = {}
for i = 5 + n, #ARGV do table.insert(fields, ARGV[i]) end
redis.call('DEL', info)
redis.call('HSET', info, 'groups', names, unpack(fields))
redis.call('EXPIRE', info, math.floor(expiry - now) + 60)
return {1}
"""

# KEYS[1]: the info hash. ARGV: now, expiry, stream id. Refreshes the lease in every group it's in.
_HEARTBEAT = """
local groups = redis.call('HGET', KEYS[1], 'groups')
if not groups then return 0 end
local now = tonumber(ARGV[1])
local expiry = tonumber(ARGV[2])
for g in string.gmatch(groups, '([^,]+)') do
  redis.call('ZADD', g, 'XX', expiry, ARGV[3])
  redis.call('EXPIRE', g, math.floor(expiry - now) + 60)
end
redis.call('EXPIRE', KEYS[1], math.floor(expiry - now) + 60)
return 1
"""

_CLOSE = """
local groups = redis.call('HGET', KEYS[1], 'groups')
if groups then
  for g in string.gmatch(groups, '([^,]+)') do redis.call('ZREM', g, ARGV[1]) end
end
redis.call('DEL', KEYS[1])
return 1
"""

_scripts: dict[str, Any] = {}
_lock = threading.Lock()


def _script(name: str, source: str) -> Any:
    client = get_redis()
    with _lock:
        cached = _scripts.get(name)
        if cached is None or cached[0] is not client:
            cached = (client, client.register_script(source))
            _scripts[name] = cached
    return cached[1]


def open_stream(
    *,
    user_id: uuid.UUID,
    device_id: uuid.UUID | None,
    session_id: str | uuid.UUID | None,
    track_id: uuid.UUID | None,
    network: str,
    delivery: str,
    limits: Sequence[tuple[str, int | None]] = (),
    location_id: uuid.UUID | None = None,
    ttl_s: int = DEFAULT_TTL_S,
    stream_id: str | None = None,
) -> str:
    """Open (or refresh) the lease of this account on this device; returns the stream id. ``limits`` adds groups
    with their limits (``None``: counted, no limit). Raises :class:`StreamLimit` when a limit is reached and
    :class:`redis.RedisError` when Redis can't be reached (the caller decides whether that fails closed)."""
    sid = stream_id or stream_id_for(user_id, str(device_id or session_id or ""))
    groups: dict[str, int] = {"all": -1, f"user:{user_id}": -1}
    if network == "remote":
        groups["remote"] = -1
    for group, limit in limits:
        value = -1 if limit is None else int(limit)
        current = groups.get(group, -1)
        groups[group] = value if current < 0 else (min(current, value) if value >= 0 else current)
    names = list(groups)
    keys = [_zset(g) for g in names] + [_info(sid)]
    now = time.time()
    fields: list[Any] = []
    info: tuple[tuple[str, object], ...] = (
        ("user_id", user_id), ("device_id", device_id or ""), ("session_id", session_id or ""),
        ("track_id", track_id or ""), ("network", network), ("delivery", delivery),
        ("location_id", location_id or ""), ("started_at", int(now)))  # fmt: skip
    for name, field_value in info:
        fields += [name, str(field_value)]
    args: list[Any] = [now, now + ttl_s, sid, ",".join(_zset(g) for g in names)]
    args += [groups[g] for g in names]
    args += fields
    result = _script("open", _OPEN)(keys=keys, args=args)
    if int(result[0]) == 0:
        index, active = int(result[1]) - 1, int(result[2])
        raise StreamLimit(names[index], groups[names[index]], active)
    return sid


def heartbeat(stream_id: str, *, ttl_s: int = DEFAULT_TTL_S) -> bool:
    """Keep a lease alive (another range request, a playback report). Never raises."""
    now = time.time()
    try:
        return bool(
            _script("heartbeat", _HEARTBEAT)(keys=[_info(stream_id)], args=[now, now + ttl_s, stream_id])
        )
    except redis.RedisError:
        return False


def close_stream(stream_id: str) -> None:
    """End a lease now. Never raises."""
    try:
        _script("close", _CLOSE)(keys=[_info(stream_id)], args=[stream_id])
    except redis.RedisError:
        logger.debug("stream lease not closed", exc_info=True)


def _count(group: str) -> int:
    client = get_redis()
    key = _zset(group)
    client.zremrangebyscore(key, "-inf", time.time())
    return int(client.zcard(key))


def active_streams(*, remote_only: bool = False) -> int:
    """Streams playing now (only those of clients outside the local network with ``remote_only``). 0 when Redis
    can't be reached."""
    try:
        return _count("remote" if remote_only else "all")
    except redis.RedisError:
        return 0


def active_for_user(user_id: uuid.UUID) -> int:
    try:
        return _count(f"user:{user_id}")
    except redis.RedisError:
        return 0


def touch(user_id: uuid.UUID, track_id: uuid.UUID | None = None, *, final: bool = False,
          ttl_s: int = DEFAULT_TTL_S) -> int:  # fmt: skip
    """A playback report from ``user_id``: refresh their leases playing ``track_id`` (all of them without one), or
    end them when the play is over (``final``). Returns how many. Never raises."""
    try:
        client = get_redis()
        members = [str(m) for m in client.zrangebyscore(_zset(f"user:{user_id}"), time.time(), "+inf")]
        done = 0
        for sid in members:
            if track_id is not None and client.hget(_info(sid), "track_id") != str(track_id):
                continue
            if final:
                close_stream(sid)
            else:
                heartbeat(sid, ttl_s=ttl_s)
            done += 1
        return done
    except redis.RedisError:
        return 0


SEEN_AGAIN_S = 30.0  # a track's many range requests tell Redis at most this often
_seen: dict[str, float] = {}


def seen(user_id: uuid.UUID, track_id: uuid.UUID, *, remote: bool | None = None, final: bool = False,
         ttl_s: int = DEFAULT_TTL_S) -> None:  # fmt: skip
    """Someone is playing a track on a server without leases, or stopped (``final``): for the number of streams only.
    ``remote``: where a stream request came from (None: a playback report, which doesn't say). Never raises."""
    sid = stream_id_for(user_id, f"seen:{track_id}")
    now = time.time()
    try:
        if remote is not None and now - _seen.get(sid, 0.0) < SEEN_AGAIN_S:
            return
        pipe = get_redis().pipeline()
        if final:
            _seen.pop(sid, None)
            pipe.zrem(_zset("seen"), sid)
            pipe.zrem(_zset("seen-remote"), sid)
        else:
            if len(_seen) > 5000:
                _seen.clear()
            _seen[sid] = now
            pipe.zadd(_zset("seen"), {sid: now + ttl_s})
            pipe.zadd(_zset("seen-remote"), {sid: now + ttl_s}, xx=not remote)
            pipe.expire(_zset("seen"), ttl_s + 60)
            pipe.expire(_zset("seen-remote"), ttl_s + 60)
        pipe.execute()
    except Exception:
        logger.debug("stream not seen", exc_info=True)


def sample() -> tuple[int, int] | None:
    """How many streams are playing now, and how many of them outside the local network; None when Redis can't be
    reached (unknown, not 0)."""
    try:
        return _count("all") + _count("seen"), _count("remote") + _count("seen-remote")
    except redis.RedisError:
        return None


def listing(*, limit: int = 200) -> list[dict[str, Any]]:
    """The streams playing now, newest lease first (for the Usage protection and Cloud Usage pages)."""
    try:
        client = get_redis()
        key = _zset("all")
        client.zremrangebyscore(key, "-inf", time.time())
        out: list[dict[str, Any]] = []
        rows: list[Any] = list(client.zrevrange(key, 0, limit - 1, withscores=True))
        for sid, score in rows:
            info: dict[str, Any] = {str(k): v for k, v in client.hgetall(_info(str(sid))).items()}
            if not info:
                continue
            info.pop("groups", None)
            out.append({"id": str(sid), "expires_at": float(score), **info})
        return out
    except redis.RedisError:
        return []


__all__ = [
    "StreamLimit",
    "active_for_user",
    "active_streams",
    "close_stream",
    "heartbeat",
    "listing",
    "open_stream",
    "sample",
    "seen",
    "stream_id_for",
    "touch",
]
