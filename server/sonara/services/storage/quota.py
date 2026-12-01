"""Transfer allowances and atomic quota accounting (Phase 34, spec §50.21.5-7).

Allowances
    ``transfer_allowances`` rows (:class:`~sonara.models.TransferAllowance`): a scope (installation, role, user,
    device, provider, location, library, media type), a traffic class (interactive, offline, all), whether music on
    this server counts (``deliveries``), a period (day, week, month, billing) and optional limits: transfer bytes,
    requests per period, requests per minute, simultaneous streams, a transfer rate. ``actions`` is the ordered list
    of exhaustion actions :mod:`~sonara.services.storage.enforce` applies. Enabled allowances are cached per process
    for :data:`RULES_TTL_S` seconds (:func:`invalidate` after a change); a server without any pays one cached query.

Counters
    One counter per allowance, subject (``*`` for a shared pool, ``user:<id>`` when ``per_user``) and period, kept in
    a Redis hash (``used`` bytes, ``req`` requests, ``grant`` bytes administrators added) and mirrored to
    ``transfer_allowance_counters`` every minute (:func:`flush`, ``storage.enforcement``), so allowances survive
    restarts and the loss of Redis: a counter missing from Redis is seeded again from Postgres before it's used.
    Periods are UTC days, ISO weeks (Monday to Monday), calendar months, or the billing period metering computes
    (``metering.billing_period``; a calendar month until that's available).

Reservations
    :func:`reserve` reserves bytes (and counts requests) on every counter of a :class:`QuotaKey` at once, in one Lua
    script, before any byte flows: concurrent requests can't pass a strict limit together. ``minimum`` below
    ``nbytes`` grants what's left (at least ``minimum``) instead of all or nothing; ``record`` (estimated, direct
    streaming) counts the bytes even past the limit, as they are probably downloaded anyway. :func:`commit` gives
    back what was reserved but not used; :func:`refund` gives back everything. When Redis can't be reached a strict
    reservation **fails closed** (returns None) and an estimated one fails open (an unchecked reservation).
"""

from __future__ import annotations

import calendar
import contextlib
import importlib
import logging
import threading
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, SonaraError, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import (
    Device,
    LibraryRoot,
    Role,
    StorageLocation,
    StorageProvider,
    TransferAllowance,
    TransferAllowanceCounter,
    User,
)
from sonara.models.storage_enforcement import EXHAUSTION_ACTIONS

logger = logging.getLogger("sonara.storage.quota")

RULES_TTL_S = 10.0
PREFIX = "sonara:quota:"
COUNTER_PREFIX = PREFIX + "c:"
REGISTRY_KEY = PREFIX + "keys"  # every counter hash in use, for the Postgres mirror
POOL = "*"
INTERACTIVE_PURPOSES = frozenset({"stream", "prefetch"})
OFFLINE_PURPOSES = frozenset({"offline", "sync"})
PURPOSES = INTERACTIVE_PURPOSES | OFFLINE_PURPOSES
CLOUD_DELIVERIES = frozenset({"direct", "proxied", "gateway"})
STRICT_DELIVERIES = frozenset({"local", "cached", "proxied", "transcoded", "gateway"})


class QuotaUnavailable(Exception):
    """Redis couldn't be reached for a strict check."""


# Error codes of refused streams: (HTTP status, API code). Every refusal says what to do in its message.
DENIALS: dict[str, tuple[int, str]] = {
    "quota_exhausted": (403, "quota_exhausted"),
    "approval_required": (403, "approval_required"),
    "playback_restricted": (403, "playback_restricted"),
    "cloud_suspended": (503, "cloud_playback_suspended"),
    "prefetch_disabled": (403, "prefetch_disabled"),
    "offline_disabled": (403, "offline_disabled"),
    "video_restricted": (403, "video_restricted"),
    "quota_unavailable": (503, "quota_unavailable"),
    "stream_limit": (429, "stream_limit"),
    "rate_limited": (429, "rate_limited"),
}


class PlaybackDenied(SonaraError):
    """A stream refused by an allowance, a protective action, a stream limit or a suspension (see :data:`DENIALS`).
    ``details.reason`` repeats the decision code; ``details.enforcement`` says whether the limit is strict."""

    status_code, code = 403, "quota_exhausted"

    def __init__(self, reason: str, message: str, *, details: dict[str, Any] | None = None,
                 retry_after_s: int | None = None) -> None:  # fmt: skip
        status, code = DENIALS.get(reason, (403, reason))
        headers = {"Retry-After": str(retry_after_s)} if retry_after_s else None
        super().__init__(message, details={"reason": reason, **(details or {})}, headers=headers)
        self.status_code, self.code, self.reason = status, code, reason


# --- allowances (cached rules) --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    """An enabled allowance, detached from the session."""

    id: uuid.UUID
    name: str
    scope: str
    scope_id: uuid.UUID | None
    media_type: str | None
    per_user: bool
    traffic_class: str
    deliveries: str
    period: str
    transfer_bytes: int | None
    emergency_bytes: int | None
    requests_per_minute: int | None
    requests_per_period: int | None
    max_streams: int | None
    max_rate_kbps: int | None
    low_percent: int
    reduced_quality: str
    actions: tuple[str, ...]

    @classmethod
    def of(cls, row: TransferAllowance) -> Rule:
        return cls(id=row.id, name=row.name, scope=row.scope, scope_id=row.scope_id, media_type=row.media_type,
                   per_user=row.per_user, traffic_class=row.traffic_class, deliveries=row.deliveries,
                   period=row.period, transfer_bytes=row.transfer_bytes, emergency_bytes=row.emergency_bytes,
                   requests_per_minute=row.requests_per_minute, requests_per_period=row.requests_per_period,
                   max_streams=row.max_streams, max_rate_kbps=row.max_rate_kbps, low_percent=row.low_percent,
                   reduced_quality=row.reduced_quality,
                   actions=tuple(a for a in (row.actions or []) if a in EXHAUSTION_ACTIONS))  # fmt: skip


_rules: tuple[float, tuple[Rule, ...]] | None = None
_rules_lock = threading.Lock()


def rules(db: Session) -> tuple[Rule, ...]:
    """Enabled allowances (cached per process for :data:`RULES_TTL_S`)."""
    global _rules
    with _rules_lock:
        if _rules is not None and time.monotonic() - _rules[0] < RULES_TTL_S:
            return _rules[1]
    found = tuple(
        Rule.of(r)
        for r in db.scalars(
            select(TransferAllowance)
            .where(TransferAllowance.enabled.is_(True))
            .order_by(TransferAllowance.name)
        )
    )
    with _rules_lock:
        _rules = (time.monotonic(), found)
    return found


def invalidate() -> None:
    global _rules
    with _rules_lock:
        _rules = None


# --- who and what a request is --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Context:
    """One transfer: who asks, from where, what for. ``cloud``: the bytes come from a remote location (direct,
    proxied, through the gateway, or a transcode of a remote file); cached and local copies aren't cloud."""

    user_id: uuid.UUID | None
    role_ids: frozenset[uuid.UUID] = frozenset()
    device_id: uuid.UUID | None = None
    provider_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    library_root_id: uuid.UUID | None = None
    media_type: str = "audio"
    purpose: str = "stream"
    delivery: str = "local"
    cloud: bool = False


def context_for(
    db: Session,
    *,
    user: User | None,
    device_id: uuid.UUID | None,
    location: StorageLocation | None,
    media_type: str,
    purpose: str,
    delivery: str,
    library_root_id: uuid.UUID | None = None,
    cloud: bool | None = None,
) -> Context:
    remote = cloud if cloud is not None else delivery in CLOUD_DELIVERIES
    return Context(
        user_id=user.id if user is not None else None,
        role_ids=frozenset(r.id for r in user.roles) if user is not None else frozenset(),
        device_id=device_id,
        provider_id=location.provider_id if location is not None else None,
        location_id=location.id if location is not None else None,
        library_root_id=library_root_id,
        media_type=media_type,
        purpose=purpose if purpose in PURPOSES else "stream",
        delivery=delivery,
        cloud=remote,
    )


def in_scope(rule: Rule, ctx: Context) -> bool:
    match rule.scope:
        case "installation":
            return True
        case "role":
            return rule.scope_id in ctx.role_ids
        case "user":
            return rule.scope_id is not None and rule.scope_id == ctx.user_id
        case "device":
            return rule.scope_id is not None and rule.scope_id == ctx.device_id
        case "provider":
            return rule.scope_id is not None and rule.scope_id == ctx.provider_id
        case "location":
            return rule.scope_id is not None and rule.scope_id == ctx.location_id
        case "library":
            return rule.scope_id is not None and rule.scope_id == ctx.library_root_id
        case "media_type":
            return rule.media_type == ctx.media_type
    return False


def counts(rule: Rule, ctx: Context) -> bool:
    """Whether this transfer counts against ``rule`` (its traffic class and deliveries)."""
    if rule.traffic_class == "interactive" and ctx.purpose not in INTERACTIVE_PURPOSES:
        return False
    if rule.traffic_class == "offline" and ctx.purpose not in OFFLINE_PURPOSES:
        return False
    return rule.deliveries == "all" or ctx.cloud


def subject(rule: Rule, user_id: uuid.UUID | None) -> str:
    if rule.per_user and rule.scope not in ("user", "device") and user_id is not None:
        return f"user:{user_id}"
    return POOL


# --- periods --------------------------------------------------------------------------------------------------------


def _month(day: date) -> tuple[date, date]:
    start = day.replace(day=1)
    days = calendar.monthrange(day.year, day.month)[1]
    return start, start + timedelta(days=days)


def _billing(db: Session | None, provider_id: uuid.UUID | None, today: date) -> tuple[date, date]:
    """Metering's billing period (``metering.billing_period``) when it's available, else the calendar month."""
    try:  # the metering builder's module (34b); absent until it's merged
        metering = importlib.import_module("sonara.services.storage.metering")
    except ImportError:
        return _month(today)
    fn = getattr(metering, "billing_period", None)
    if fn is None or db is None:
        return _month(today)
    try:
        start, end = fn(db, provider_id=provider_id, today=today)
    except Exception:
        logger.warning("billing period unavailable; using the calendar month", exc_info=True)
        return _month(today)
    return start, end


def period_bounds(
    period: str, *, today: date | None = None, db: Session | None = None, provider_id: uuid.UUID | None = None
) -> tuple[date, date]:
    """``[start, end)`` of the period containing ``today`` (UTC)."""
    day = today or utcnow().date()
    if period == "day":
        return day, day + timedelta(days=1)
    if period == "week":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=7)
    if period == "billing":
        return _billing(db, provider_id, day)
    return _month(day)


def _rule_provider(db: Session | None, rule: Rule, ctx: Context | None) -> uuid.UUID | None:
    if rule.scope == "provider":
        return rule.scope_id
    if rule.scope == "location" and db is not None and rule.scope_id is not None:
        location = db.get(StorageLocation, rule.scope_id)
        return location.provider_id if location is not None else None
    return ctx.provider_id if ctx is not None else None


# --- counters and keys ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Counter:
    """One counter of one allowance, with the limits it's checked against (``None``: no such limit)."""

    allowance_id: uuid.UUID
    subject: str
    period_start: date
    period_end: date
    byte_limit: int | None = None
    request_limit: int | None = None
    rpm_limit: int | None = None

    @property
    def key(self) -> str:
        return f"{COUNTER_PREFIX}{self.allowance_id}|{self.subject}|{self.period_start}|{self.period_end}"

    @property
    def rpm_key(self) -> str:
        return f"{PREFIX}rpm:{self.allowance_id}|{self.subject}|{int(time.time()) // 60}"

    def ttl_s(self) -> int:
        end = datetime(self.period_end.year, self.period_end.month, self.period_end.day, tzinfo=UTC)
        return max(3600, int((end - datetime.now(UTC)).total_seconds()) + 2 * 86400)


def parse_key(key: str) -> tuple[uuid.UUID, str, date, date] | None:
    if not key.startswith(COUNTER_PREFIX):
        return None
    try:
        aid, subj, start, end = key[len(COUNTER_PREFIX) :].split("|")
        return uuid.UUID(aid), subj, date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return None


@dataclass(frozen=True)
class QuotaKey:
    """The counters one transfer is reserved against (contract: ``quota.reserve(db, key=…)``)."""

    counters: tuple[Counter, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.counters)

    @property
    def allowance_ids(self) -> tuple[uuid.UUID, ...]:
        return tuple(c.allowance_id for c in self.counters)


def counter_for(
    db: Session | None,
    rule: Rule,
    ctx: Context,
    *,
    emergency: bool = False,
    today: date | None = None,
) -> Counter:
    start, end = period_bounds(rule.period, today=today, db=db, provider_id=_rule_provider(db, rule, ctx))
    limit = rule.transfer_bytes
    if limit is not None and emergency and rule.emergency_bytes:
        limit += rule.emergency_bytes
    return Counter(allowance_id=rule.id, subject=subject(rule, ctx.user_id), period_start=start, period_end=end,
                   byte_limit=limit, request_limit=rule.requests_per_period, rpm_limit=rule.requests_per_minute)  # fmt: skip


def key_for(
    db: Session,
    *,
    user: User | None,
    device_id: uuid.UUID | None,
    location: StorageLocation | None,
    media_type: str = "audio",
    purpose: str = "stream",
    delivery: str = "proxied",
    library_root_id: uuid.UUID | None = None,
    emergency: bool = False,
) -> QuotaKey:
    """The :class:`QuotaKey` of a transfer: every enabled allowance in scope that counts it (for the gateway's
    reservation endpoint and other callers outside the stream path)."""
    ctx = context_for(db, user=user, device_id=device_id, location=location, media_type=media_type,
                      purpose=purpose, delivery=delivery, library_root_id=library_root_id)  # fmt: skip
    return QuotaKey(tuple(counter_for(db, r, ctx, emergency=emergency) for r in rules(db) if in_scope(r, ctx)
                          and counts(r, ctx)))  # fmt: skip


# --- Lua ------------------------------------------------------------------------------------------------------------

# KEYS: the counter hashes, then one per-minute key per counter. ARGV: bytes, minimum (-1: record the bytes past any
# limit), requests to add, ttl of the per-minute keys, ttl of the counters, then per counter: byte limit, request
# limit, per-minute limit (-1: none). Returns {1, granted}, {0, available} (not enough), {-1, i} (counter i isn't in
# Redis: seed it), {-2, i} (requests per period), {-3, i} (requests per minute).
_RESERVE = """
local n = tonumber(ARGV[1])
local minb = tonumber(ARGV[2])
local addreq = tonumber(ARGV[3])
local rpmttl = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])
local count = #KEYS / 2
for i = 1, count do
  if redis.call('EXISTS', KEYS[i]) == 0 then return {-1, i} end
end
local granted = n
for i = 1, count do
  local base = 5 + (i - 1) * 3
  local blim = tonumber(ARGV[base + 1])
  local rlim = tonumber(ARGV[base + 2])
  local mlim = tonumber(ARGV[base + 3])
  local used = tonumber(redis.call('HGET', KEYS[i], 'used') or '0')
  local req = tonumber(redis.call('HGET', KEYS[i], 'req') or '0')
  local grant = tonumber(redis.call('HGET', KEYS[i], 'grant') or '0')
  if addreq > 0 and rlim >= 0 and req + addreq > rlim then return {-2, i} end
  if addreq > 0 and mlim >= 0 then
    local m = tonumber(redis.call('GET', KEYS[count + i]) or '0')
    if m + addreq > mlim then return {-3, i} end
  end
  if blim >= 0 and minb >= 0 then
    local avail = blim + grant - used
    if avail < granted then granted = avail end
  end
end
if granted < 0 then granted = 0 end
if minb >= 0 and granted < minb then return {0, granted} end
for i = 1, count do
  if granted > 0 then redis.call('HINCRBY', KEYS[i], 'used', granted) end
  if addreq > 0 then
    redis.call('HINCRBY', KEYS[i], 'req', addreq)
    local base = 5 + (i - 1) * 3
    if tonumber(ARGV[base + 3]) >= 0 then
      redis.call('INCRBY', KEYS[count + i], addreq)
      redis.call('EXPIRE', KEYS[count + i], rpmttl)
    end
  end
  redis.call('EXPIRE', KEYS[i], ttl)
end
return {1, granted}
"""

# KEYS[1]: the counter, KEYS[2]: the registry. ARGV: used, requests, granted, ttl. Seeds only a missing counter.
_SEED = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
redis.call('HSET', KEYS[1], 'used', ARGV[1], 'req', ARGV[2], 'grant', ARGV[3])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[4]))
redis.call('SADD', KEYS[2], KEYS[1])
return 1
"""

# KEYS: counters. ARGV[1]: bytes to give back. Never below zero; a missing counter is left alone.
_RELEASE = """
local n = tonumber(ARGV[1])
for i = 1, #KEYS do
  if redis.call('EXISTS', KEYS[i]) == 1 then
    local v = redis.call('HINCRBY', KEYS[i], 'used', -n)
    if v < 0 then redis.call('HSET', KEYS[i], 'used', 0) end
  end
end
return 1
"""

_scripts: dict[str, Any] = {}
_scripts_lock = threading.Lock()


def _script(name: str, source: str) -> Any:
    client = get_redis()
    with _scripts_lock:
        cached = _scripts.get(name)
        if cached is None or cached[0] is not client:
            cached = (client, client.register_script(source))
            _scripts[name] = cached
    return cached[1]


# --- seeding from Postgres ------------------------------------------------------------------------------------------


def _stored(db: Session, counter: Counter) -> tuple[int, int, int]:
    row = db.get(TransferAllowanceCounter, (counter.allowance_id, counter.subject, counter.period_start))
    if row is None:
        return 0, 0, 0
    return int(row.used_bytes), int(row.requests), int(row.granted_bytes)


def seed(db: Session | None, counter: Counter) -> None:
    """Put a counter missing from Redis back from its Postgres mirror (or zeros)."""
    if db is None:
        from sonara.db.session import session_scope

        with session_scope() as own:
            used, req, grant = _stored(own, counter)
    else:
        used, req, grant = _stored(db, counter)
    _script("seed", _SEED)(keys=[counter.key, REGISTRY_KEY], args=[used, req, grant, counter.ttl_s()])


# --- reservations ---------------------------------------------------------------------------------------------------


@dataclass
class Reservation:
    """Bytes held on every counter of ``key``. ``unchecked``: Redis couldn't be reached and the reservation failed
    open (estimated mode); nothing was counted."""

    key: QuotaKey
    reserved: int = 0
    strict: bool = True
    unchecked: bool = False
    settled: bool = False
    used: int = field(default=0)


@dataclass(frozen=True)
class Refusal:
    """Why :func:`try_reserve` refused: ``bytes`` (not enough left), ``requests`` (per period), ``rate`` (per
    minute) or ``unavailable`` (Redis down, strict)."""

    reason: str
    counter: Counter | None = None
    available: int = 0


def _limit(value: int | None) -> int:
    return -1 if value is None else int(value)


def try_reserve(
    db: Session | None,
    key: QuotaKey,
    nbytes: int,
    *,
    strict: bool,
    minimum: int | None = None,
    requests: int = 0,
    record: bool = False,
) -> Reservation | Refusal:
    """Reserve ``nbytes`` (at least ``minimum``, default all of it) and count ``requests`` on every counter of
    ``key``, atomically. ``record``: count the bytes even past the limits (estimated transfers)."""
    nbytes = max(0, int(nbytes))
    if not key:
        return Reservation(key=key, reserved=0, strict=strict)
    want_min = -1 if record else (nbytes if minimum is None else max(0, min(int(minimum), nbytes)))
    counters = key.counters
    keys = [c.key for c in counters] + [c.rpm_key for c in counters]
    args: list[int] = [nbytes, want_min, max(0, int(requests)), 120, max(c.ttl_s() for c in counters)]
    for c in counters:
        args += [_limit(c.byte_limit), _limit(c.request_limit), _limit(c.rpm_limit)]
    try:
        script = _script("reserve", _RESERVE)
        for _attempt in range(4):
            status, value = (int(v) for v in script(keys=keys, args=args))
            if status == -1:
                seed(db, counters[value - 1])
                continue
            break
        else:  # pragma: no cover - a counter that keeps vanishing
            raise QuotaUnavailable("counter not seeded")
    except (redis.RedisError, QuotaUnavailable, OSError) as exc:
        if strict:
            logger.warning(
                "quota counters unavailable; refusing (strict)", extra={"error": type(exc).__name__}
            )
            return Refusal("unavailable")
        logger.warning(
            "quota counters unavailable; allowing (estimated)", extra={"error": type(exc).__name__}
        )
        return Reservation(key=key, reserved=0, strict=False, unchecked=True)
    if status == 1:
        return Reservation(key=key, reserved=value, strict=strict)
    if status == 0:
        return Refusal("bytes", available=value)
    return Refusal("requests" if status == -2 else "rate", counter=counters[value - 1])


def reserve(
    db: Session | None,
    *,
    key: QuotaKey,
    nbytes: int,
    strict: bool,
    minimum: int | None = None,
    requests: int = 0,
) -> Reservation | None:
    """Contract: reserve ``nbytes`` on ``key`` before they flow; None when a limit (or, strict, Redis) refuses."""
    result = try_reserve(db, key, nbytes, strict=strict, minimum=minimum, requests=requests)
    return result if isinstance(result, Reservation) else None


def _release(reservation: Reservation, amount: int) -> None:
    if amount <= 0 or not reservation.key or reservation.unchecked:
        return
    try:
        _script("release", _RELEASE)(keys=[c.key for c in reservation.key.counters], args=[int(amount)])
    except redis.RedisError:
        logger.warning("quota release failed; the counters keep the reservation until the next flush")


def commit(reservation: Reservation, used: int) -> None:
    """Keep ``used`` of the reserved bytes and give the rest back (idempotent)."""
    if reservation.settled:
        return
    reservation.settled = True
    keep = max(0, min(int(used), reservation.reserved))
    reservation.used = keep
    _release(reservation, reservation.reserved - keep)


def refund(reservation: Reservation) -> None:
    """Give back everything reserved (the transfer didn't happen)."""
    commit(reservation, 0)


def dump_reservation(reservation: Reservation) -> dict[str, Any]:
    """A reservation as JSON (the cloud gateway keeps it with a playback token until the token's final report)."""
    return {
        "counters": [
            {
                "allowance_id": str(c.allowance_id),
                "subject": c.subject,
                "period_start": c.period_start.isoformat(),
                "period_end": c.period_end.isoformat(),
                "byte_limit": c.byte_limit,
                "request_limit": c.request_limit,
                "rpm_limit": c.rpm_limit,
            }
            for c in reservation.key.counters
        ],
        "reserved": reservation.reserved,
        "strict": reservation.strict,
        "unchecked": reservation.unchecked,
        "settled": reservation.settled,
        "used": reservation.used,
    }


def load_reservation(data: dict[str, Any]) -> Reservation:
    """The reservation :func:`dump_reservation` wrote."""
    counters = tuple(
        Counter(
            allowance_id=uuid.UUID(c["allowance_id"]),
            subject=str(c["subject"]),
            period_start=date.fromisoformat(c["period_start"]),
            period_end=date.fromisoformat(c["period_end"]),
            byte_limit=c.get("byte_limit"),
            request_limit=c.get("request_limit"),
            rpm_limit=c.get("rpm_limit"),
        )
        for c in data.get("counters") or []
    )
    return Reservation(key=QuotaKey(counters), reserved=int(data.get("reserved") or 0),
                       strict=bool(data.get("strict", True)), unchecked=bool(data.get("unchecked")),
                       settled=bool(data.get("settled")), used=int(data.get("used") or 0))  # fmt: skip


class Budget:
    """A growing reservation for a transfer whose length isn't known up front (proxied streams, files served by
    Sonara): :meth:`take` reserves in steps of ``step`` bytes from Redis (never Postgres) and grants what's left;
    :meth:`finish` keeps what was sent and gives the rest back. One Redis call per step, not per range request."""

    def __init__(self, key: QuotaKey, *, strict: bool = True, step: int = 1024 * 1024) -> None:
        self.key = key
        self.strict = strict
        self.step = max(64 * 1024, int(step))
        self.reserved = 0
        self.used = 0
        self.refused: Refusal | None = None
        self._finished = False
        self._lock = threading.Lock()

    def available(self, db: Session | None = None) -> int | None:
        """What the counters have left now (None: no byte limit)."""
        return remaining_for(db, self.key)

    def take(self, nbytes: int) -> int:
        """Bytes of ``nbytes`` that may be sent now (less when the allowance runs out; 0 when it has)."""
        with self._lock:
            if nbytes <= 0:
                return 0
            if not self.key:
                self.used += nbytes
                return nbytes
            while self.reserved - self.used < nbytes and self.refused is None:
                want = max(self.step, nbytes - (self.reserved - self.used))
                result = try_reserve(None, self.key, want, strict=self.strict, minimum=1)
                if isinstance(result, Refusal):
                    self.refused = result
                    break
                if result.unchecked:
                    self.reserved += want
                else:
                    self.reserved += result.reserved
                    if result.reserved < want:
                        self.refused = Refusal("bytes", available=0)
            granted = max(0, min(nbytes, self.reserved - self.used))
            self.used += granted
            return granted

    def finish(self) -> None:
        with self._lock:
            if self._finished:
                return
            self._finished = True
            leftover = self.reserved - self.used
        if leftover > 0 and self.key:
            _release(Reservation(key=self.key, reserved=self.reserved, strict=self.strict), leftover)


# --- reading counters -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Usage:
    used: int = 0
    requests: int = 0
    granted: int = 0


def read(db: Session | None, counters: Sequence[Counter]) -> list[Usage]:
    """Current values (seeding counters Redis lost). Raises :class:`QuotaUnavailable` when Redis is down."""
    if not counters:
        return []
    try:
        client = get_redis()
        pipe = client.pipeline()
        for c in counters:
            pipe.exists(c.key)
            pipe.hmget(c.key, "used", "req", "grant")
        raw = pipe.execute()
        out: list[Usage] = []
        for index, c in enumerate(counters):
            present, values = raw[index * 2], raw[index * 2 + 1]
            if not present:
                seed(db, c)
                values = client.hmget(c.key, "used", "req", "grant")
            used, req, grant = (int(v or 0) for v in values)
            out.append(Usage(used, req, grant))
        return out
    except redis.RedisError as exc:
        raise QuotaUnavailable(str(exc)) from exc


def remaining_for(db: Session | None, key: QuotaKey) -> int | None:
    """The least any byte-limited counter of ``key`` has left (None without byte limits). Raises
    :class:`QuotaUnavailable` when Redis can't be reached."""
    limited = [c for c in key.counters if c.byte_limit is not None]
    if not limited:
        return None
    values = read(db, limited)
    return max(
        0, min(int(c.byte_limit or 0) + u.granted - u.used for c, u in zip(limited, values, strict=True))
    )


def remaining(
    db: Session,
    *,
    user_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    period: str = "month",
) -> dict[str, Any]:
    """Contract: the allowances that apply to ``user_id`` / ``location_id`` (all of them when neither is given),
    for ``period`` (``day``, ``week``, ``month``, ``billing``, or ``all``), with what each has left now."""
    user = db.get(User, user_id) if user_id else None
    location = db.get(StorageLocation, location_id) if location_id else None
    items: list[dict[str, Any]] = []
    for rule in rules(db):
        if period != "all" and rule.period != period:
            continue
        if user_id is not None and not _may_apply_to_user(rule, user):
            continue
        if location is not None and not _may_apply_to_location(rule, location):
            continue
        ctx = Context(user_id=user_id, provider_id=location.provider_id if location else None,
                      location_id=location_id)  # fmt: skip
        counter = counter_for(db, rule, ctx)
        items.append(_counter_out(db, rule, counter))
    return {"items": items, "estimated_note": ESTIMATED_NOTE}


ESTIMATED_NOTE = ("Direct streaming is counted from estimates (the size of what was linked); streams through Sonara are "
                  "counted exactly.")  # fmt: skip


def _may_apply_to_user(rule: Rule, user: User | None) -> bool:
    if rule.scope == "user":
        return user is not None and rule.scope_id == user.id
    if rule.scope == "role":
        return user is not None and any(r.id == rule.scope_id for r in user.roles)
    return rule.scope != "device"


def _may_apply_to_location(rule: Rule, location: StorageLocation) -> bool:
    if rule.scope == "location":
        return rule.scope_id == location.id
    if rule.scope == "provider":
        return rule.scope_id == location.provider_id
    return rule.scope in ("installation", "role", "user", "media_type")


def _counter_out(db: Session, rule: Rule, counter: Counter) -> dict[str, Any]:
    try:
        usage = read(db, [counter])[0]
        live = True
    except QuotaUnavailable:
        usage, live = Usage(*_stored(db, counter)), False
    limit = rule.transfer_bytes
    left = None if limit is None else max(0, limit + usage.granted - usage.used)
    return {
        "allowance_id": rule.id, "name": rule.name, "scope": rule.scope, "scope_id": rule.scope_id,
        "subject": counter.subject, "period": rule.period, "period_start": counter.period_start,
        "resets_at": counter.period_end, "limit_bytes": limit, "granted_bytes": usage.granted,
        "used_bytes": usage.used, "remaining_bytes": left, "requests": usage.requests,
        "request_limit": rule.requests_per_period, "emergency_bytes": rule.emergency_bytes,
        "exhausted": left is not None and left <= 0, "live": live,
    }  # fmt: skip


# --- decisions --------------------------------------------------------------------------------------------------------

QUALITY_ORDER = ("data_saver", "standard", "high")


@dataclass
class Decision:
    """Whether one copy may be delivered one way (contract ``quota.decide``), and how.

    ``allow`` False comes with ``code`` (``quota_exhausted``, ``playback_restricted``, ``cloud_suspended``,
    ``prefetch_disabled``, ``offline_disabled``, ``video_restricted``, ``quota_unavailable``) and the ordered
    exhaustion ``actions`` of the allowances that ran out, which :mod:`~sonara.services.storage.enforce` walks
    (``prefer_local``, ``other_location``, ``emergency``, ``require_approval``, ``block_cloud``). ``quality`` and
    ``force_proxy`` are set while an allowance with those actions is below its ``low_percent``. ``enforcement`` is
    ``strict`` (Sonara sees every byte), ``estimated`` (direct streaming) or None (no allowance counts it)."""

    allow: bool = True
    code: str | None = None
    message: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    delivery: str = "local"
    prefer_local: bool = False
    prefer_location_id: uuid.UUID | None = None
    quality: str | None = None
    force_proxy: bool = False
    prefetch_allowed: bool = True
    emergency: bool = False
    emergency_available: bool = False
    enforcement: str | None = None
    key: QuotaKey = field(default_factory=QuotaKey)
    actions: tuple[str, ...] = ()
    exhausted: tuple[Rule, ...] = ()
    exhausted_counters: tuple[Counter, ...] = ()
    remaining: int | None = None
    stream_groups: tuple[tuple[str, int | None], ...] = ()
    max_rate_kbps: int | None = None
    background_pause: tuple[str, ...] = ()


def asset_facts(db: Session, obj: Any) -> tuple[str, uuid.UUID | None]:
    """``(media type, library root id)`` of a Track, AudioFile, MusicVideo or VideoFile."""
    from sonara.models import AudioFile, MusicVideo, Track, VideoFile

    if isinstance(obj, MusicVideo | VideoFile):
        return "video", None
    if isinstance(obj, Track):
        audio = db.get(AudioFile, obj.primary_audio_file_id) if obj.primary_audio_file_id else None
        return "audio", audio.library_root_id if audio is not None else None
    if isinstance(obj, AudioFile):
        return "audio", obj.library_root_id
    return "audio", None


def _deny(code: str, message: str, *, details: dict[str, Any] | None = None, **extra: Any) -> Decision:
    return Decision(allow=False, code=code, message=message, details=details or {}, **extra)


def _merge_actions(rules_: Iterable[Rule]) -> tuple[str, ...]:
    out: list[str] = []
    for r in rules_:
        for a in r.actions:
            if a not in out:
                out.append(a)
    return tuple(out)


def _lower(a: str | None, b: str) -> str:
    if a is None:
        return b
    return a if QUALITY_ORDER.index(a) <= QUALITY_ORDER.index(b) else b


def _pause_target(rule: Rule) -> str:
    if rule.scope == "location":
        return f"location:{rule.scope_id}"
    if rule.scope == "provider":
        return f"provider:{rule.scope_id}"
    return "all"


def decide(
    db: Session,
    *,
    user: User | None,
    device_id: uuid.UUID | None,
    track_or_video: Any,
    location: StorageLocation | None,
    purpose: str,
    delivery: str,
    nbytes_hint: int = 0,
    cloud: bool | None = None,
    emergency: bool = False,
) -> Decision:
    """Contract: may this copy (on ``location``) be delivered to ``user`` this way now? Reads the allowances, their
    counters, protective actions and the budget suspension; reserves nothing. ``emergency`` asks whether the
    allowances' emergency bytes may be used."""
    from sonara.services.storage import protection

    purpose = purpose if purpose in PURPOSES else "stream"
    media_type, root_id = asset_facts(db, track_or_video)
    is_cloud = cloud if cloud is not None else delivery in CLOUD_DELIVERIES
    account = protection.state_for(db, user.id if user is not None else None)
    if account.restricted is not None:
        until = account.restricted.until
        return _deny("playback_restricted", f"Streaming is paused for your account until {until:%Y-%m-%d %H:%M} UTC.",
                     delivery=delivery, details={"until": until.isoformat(), "reason": account.restricted.reason})  # fmt: skip
    force_proxy = False
    if delivery == "direct" and account.force_proxy:
        delivery, force_proxy = "proxied", True
    prefetch_allowed = not account.prefetch_disabled
    if purpose == "prefetch" and not prefetch_allowed:
        return _deny("prefetch_disabled", "Prefetching is turned off for your account right now.", delivery=delivery,
                     prefetch_allowed=False)  # fmt: skip
    provider_id = location.provider_id if location is not None else None
    held = (
        protection.location_suspension(db, location.id, user.id if user is not None else None)
        if is_cloud and location is not None
        else None
    )
    if held is not None and location is not None:
        return _deny("cloud_suspended", f"Cloud playback from {location.name} is suspended right now.",
                     delivery=delivery, prefer_local=True, prefetch_allowed=prefetch_allowed,
                     details={"until": held.until.isoformat(), "reason": held.reason, "location_id": str(location.id)})  # fmt: skip
    if is_cloud and (
        account.cloud_suspended is not None or protection.budget_suspended(db, provider_id=provider_id)
    ):
        suspended = account.cloud_suspended
        return _deny("cloud_suspended", "Cloud playback is suspended right now.", delivery=delivery,
                     prefer_local=True, prefetch_allowed=prefetch_allowed,
                     details={"until": suspended.until.isoformat() if suspended else None,
                              "reason": suspended.reason if suspended else "budget"})  # fmt: skip

    ctx = context_for(db, user=user, device_id=device_id, location=location, media_type=media_type, purpose=purpose,
                      delivery=delivery, library_root_id=root_id, cloud=is_cloud)  # fmt: skip
    scoped = [r for r in rules(db) if in_scope(r, ctx)]
    counting = [r for r in scoped if counts(r, ctx)]
    groups: list[tuple[str, int | None]] = []
    if account.max_streams is not None and user is not None:
        groups.append((f"user:{user.id}", account.max_streams))
    strict = delivery in STRICT_DELIVERIES
    if not scoped:
        return Decision(delivery=delivery, force_proxy=force_proxy, prefetch_allowed=prefetch_allowed,
                        stream_groups=tuple(groups), enforcement=None)  # fmt: skip

    limited = [r for r in scoped if r.transfer_bytes is not None or r.requests_per_period is not None]
    counters = {r.id: counter_for(db, r, ctx) for r in scoped}
    try:
        usage = dict(zip([r.id for r in limited], read(db, [counters[r.id] for r in limited]), strict=True))
    except QuotaUnavailable:
        if strict and any(r in counting for r in limited):
            return _deny("quota_unavailable", "Playback limits can't be checked right now. Try again shortly.",
                         delivery=delivery, enforcement="strict")  # fmt: skip
        usage = {}

    quality: str | None = None
    exhausted: list[Rule] = []
    pauses: list[str] = []
    remaining_left: int | None = None
    for r in scoped:
        u = usage.get(r.id)
        if u is None:
            continue
        left = None if r.transfer_bytes is None else r.transfer_bytes + u.granted - u.used
        out_of_requests = r.requests_per_period is not None and u.requests >= r.requests_per_period
        if (left is not None and left <= 0) or out_of_requests:
            if "disable_prefetch" in r.actions:
                prefetch_allowed = False
            if "pause_background" in r.actions:
                pauses.append(_pause_target(r))
            if "block_offline" in r.actions and purpose in OFFLINE_PURPOSES:
                return _deny("offline_disabled", "Offline downloads are turned off until the allowance resets.",
                             delivery=delivery, details=_exhausted_details(r, counters[r.id], u))  # fmt: skip
            if "restrict_video" in r.actions and media_type == "video":
                return _deny("video_restricted", "Music videos are turned off until the allowance resets.",
                             delivery=delivery, details=_exhausted_details(r, counters[r.id], u))  # fmt: skip
            if r in counting:
                exhausted.append(r)
            continue
        if r not in counting or left is None or r.transfer_bytes is None:
            continue
        remaining_left = left if remaining_left is None else min(remaining_left, left)
        low = left * 100 < r.transfer_bytes * r.low_percent
        estimate_too_big = delivery == "direct" and nbytes_hint > left
        if (low or estimate_too_big) and "force_proxy" in r.actions and delivery == "direct":
            delivery, force_proxy, strict = "proxied", True, True
        if low and "reduce_quality" in r.actions:
            quality = _lower(quality, r.reduced_quality)
    if pauses:
        _pause_background(pauses, [counters[r.id] for r in scoped if r.id in usage])
    if purpose == "prefetch" and not prefetch_allowed:
        return _deny("prefetch_disabled", "Prefetching is off until the allowance resets.", delivery=delivery,
                     prefetch_allowed=False)  # fmt: skip
    for r in counting:
        if r.max_streams is not None and purpose == "stream":
            groups.append((f"a:{r.id}:{counters[r.id].subject}", r.max_streams))
    rates = [r.max_rate_kbps for r in counting if r.max_rate_kbps]
    enforcement = ("strict" if strict else "estimated") if counting else None
    if exhausted:
        emergency_ok = all(_emergency_left(r, usage[r.id]) > 0 for r in exhausted)
        if not (emergency and emergency_ok):
            first = exhausted[0]
            return Decision(
                allow=False, code="quota_exhausted", delivery=delivery, prefetch_allowed=prefetch_allowed,
                message=_exhausted_message(first, counters[first.id]), enforcement=enforcement,
                details=_exhausted_details(first, counters[first.id], usage[first.id]),
                actions=_merge_actions(exhausted), exhausted=tuple(exhausted),
                exhausted_counters=tuple(counters[r.id] for r in exhausted), emergency_available=emergency_ok,
                stream_groups=tuple(groups))  # fmt: skip
        counters.update({r.id: counter_for(db, r, ctx, emergency=True) for r in exhausted})
    return Decision(
        delivery=delivery, quality=quality, force_proxy=force_proxy, prefetch_allowed=prefetch_allowed,
        emergency=bool(exhausted), enforcement=enforcement, key=QuotaKey(tuple(counters[r.id] for r in counting)),
        remaining=remaining_left, stream_groups=tuple(groups), max_rate_kbps=min(rates) if rates else None,
        exhausted=tuple(exhausted), exhausted_counters=tuple(counters[r.id] for r in exhausted),
        background_pause=tuple(pauses))  # fmt: skip


def _emergency_left(rule: Rule, usage: Usage) -> int:
    """What the emergency bytes leave (0 without ``emergency`` in the actions, or when requests ran out)."""
    if "emergency" not in rule.actions or not rule.emergency_bytes or rule.transfer_bytes is None:
        return 0
    if rule.requests_per_period is not None and usage.requests >= rule.requests_per_period:
        return 0
    return max(0, rule.transfer_bytes + rule.emergency_bytes + usage.granted - usage.used)


def _exhausted_message(rule: Rule, counter: Counter) -> str:
    period = {"day": "today", "week": "this week", "month": "this month", "billing": "this billing period"}
    return (f"The streaming allowance “{rule.name}” is used up for {period.get(rule.period, 'now')}. It resets on "
            f"{counter.period_end:%Y-%m-%d}.")  # fmt: skip


def _exhausted_details(rule: Rule, counter: Counter, usage: Usage) -> dict[str, Any]:
    return {"allowance_id": str(rule.id), "allowance": rule.name, "period": rule.period,
            "resets_at": counter.period_end.isoformat(), "limit_bytes": rule.transfer_bytes,
            "granted_bytes": usage.granted, "used_bytes": usage.used, "request_limit": rule.requests_per_period,
            "requests": usage.requests}  # fmt: skip


# --- pausing background work ------------------------------------------------------------------------------------------


def _pause_background(targets: Sequence[str], counters: Sequence[Counter]) -> None:
    """``pause_background``: background work on these locations (``location:<id>``, ``provider:<id>``, ``all``)
    pauses until the exhausted period ends. Never raises."""
    ttl = min((c.ttl_s() for c in counters), default=86400)
    try:
        pipe = get_redis().pipeline()
        for target in targets:
            pipe.set(f"{PREFIX}bgpause:{target}", "1", ex=ttl)
        pipe.execute()
    except redis.RedisError:
        logger.debug("background pause not recorded", exc_info=True)


def background_paused(db: Session, location: StorageLocation) -> bool:
    """Whether an exhausted allowance with ``pause_background`` paused background work on ``location``: one Redis
    round trip, and none without allowances (a cached check). Never raises."""
    try:
        if not any("pause_background" in r.actions for r in rules(db)):
            return False
    except Exception:
        return False
    try:
        values = get_redis().mget([f"{PREFIX}bgpause:all", f"{PREFIX}bgpause:location:{location.id}",
                                   f"{PREFIX}bgpause:provider:{location.provider_id}"])  # fmt: skip
    except redis.RedisError:
        return False
    return any(values)


# --- the Postgres mirror ----------------------------------------------------------------------------------------------


def flush(db: Session) -> int:
    """Copy every counter in Redis into ``transfer_allowance_counters`` (Redis is the truth while it has them).
    Counters whose allowance is gone are dropped; returns how many were written."""
    try:
        client = get_redis()
        keys = sorted(str(k) for k in client.smembers(REGISTRY_KEY))
    except redis.RedisError:
        logger.warning("quota counters not flushed: Redis unavailable")
        return 0
    if not keys:
        return 0
    known = set(db.scalars(select(TransferAllowance.id)))
    written = 0
    now = utcnow()
    for key in keys:
        parsed = parse_key(key)
        try:
            values = client.hmget(key, "used", "req", "grant")
        except redis.RedisError:
            return written
        if parsed is None or values[0] is None:
            with contextlib.suppress(redis.RedisError):
                client.srem(REGISTRY_KEY, key)
            continue
        aid, subj, start, end = parsed
        if aid not in known:
            with contextlib.suppress(redis.RedisError):
                client.srem(REGISTRY_KEY, key)
                client.delete(key)
            continue
        used, req, grant = (max(0, int(v or 0)) for v in values)
        stmt = insert(TransferAllowanceCounter).values(allowance_id=aid, subject=subj, period_start=start,
                                                       period_end=end, used_bytes=used, requests=req,
                                                       granted_bytes=grant, updated_at=now)  # fmt: skip
        db.execute(stmt.on_conflict_do_update(
            index_elements=[TransferAllowanceCounter.allowance_id, TransferAllowanceCounter.subject,
                            TransferAllowanceCounter.period_start],
            set_={"used_bytes": stmt.excluded.used_bytes, "requests": stmt.excluded.requests,
                  "granted_bytes": stmt.excluded.granted_bytes, "updated_at": now}))  # fmt: skip
        written += 1
    db.flush()
    return written


def prune(db: Session, *, keep_days: int = 400) -> int:
    """Remove counters of periods that ended more than ``keep_days`` ago."""
    from sqlalchemy import delete

    cutoff = utcnow().date() - timedelta(days=keep_days)
    result = db.execute(delete(TransferAllowanceCounter).where(TransferAllowanceCounter.period_end < cutoff))
    return int(getattr(result, "rowcount", 0) or 0)


# --- administration -------------------------------------------------------------------------------------------------


def validate_scope(db: Session, scope: str, scope_id: uuid.UUID | None, media_type: str | None) -> None:
    """The scope's target exists (a role, user, device, provider, location or library)."""
    if scope == "installation":
        if scope_id is not None or media_type is not None:
            raise ValidationFailed({"scope_id": ["the installation scope has no target"]})
        return
    if scope == "media_type":
        if media_type not in ("audio", "video") or scope_id is not None:
            raise ValidationFailed({"media_type": ["choose audio or video"]})
        return
    if scope_id is None:
        raise ValidationFailed({"scope_id": ["choose what this allowance covers"]})
    if media_type is not None:
        raise ValidationFailed({"media_type": ["only the media type scope has a media type"]})
    model: Any = {"role": Role, "user": User, "device": Device, "provider": StorageProvider,
                  "location": StorageLocation, "library": LibraryRoot}[scope]  # fmt: skip
    if db.get(model, scope_id) is None:
        raise ValidationFailed({"scope_id": [f"{scope} not found"]})


def scope_label(db: Session, scope: str, scope_id: uuid.UUID | None, media_type: str | None) -> str:
    """A readable name for an allowance's scope ("Everyone", "Role: Listener", "User: alex"…)."""
    if scope == "installation":
        return "Everyone"
    if scope == "media_type":
        return "Music videos" if media_type == "video" else "Music"
    if scope_id is None:
        return scope
    match scope:
        case "role":
            role = db.get(Role, scope_id)
            return f"Role: {role.name}" if role else "Role (deleted)"
        case "user":
            user = db.get(User, scope_id)
            return f"User: {user.username}" if user else "User (deleted)"
        case "device":
            device = db.get(Device, scope_id)
            return f"Device: {device.name}" if device else "Device (deleted)"
        case "provider":
            provider = db.get(StorageProvider, scope_id)
            return f"Provider: {provider.name}" if provider else "Provider (deleted)"
        case "location":
            location = db.get(StorageLocation, scope_id)
            return f"Location: {location.name}" if location else "Location (deleted)"
        case "library":
            root = db.get(LibraryRoot, scope_id)
            return f"Library: {root.name}" if root else "Library (deleted)"
    return scope


def counters_of(db: Session, allowance: TransferAllowance, *, limit: int = 50) -> list[dict[str, Any]]:
    """This period's counters of an allowance (live from Redis where it has them), busiest first."""
    rule = Rule.of(allowance)
    start, end = period_bounds(rule.period, db=db, provider_id=_rule_provider(db, rule, None))
    subjects: set[str] = {POOL} if not (rule.per_user and rule.scope not in ("user", "device")) else set()
    subjects.update(db.scalars(select(TransferAllowanceCounter.subject).where(
        TransferAllowanceCounter.allowance_id == allowance.id, TransferAllowanceCounter.period_start == start)))  # fmt: skip
    try:
        for key in get_redis().smembers(REGISTRY_KEY):
            parsed = parse_key(str(key))
            if parsed and parsed[0] == allowance.id and parsed[2] == start:
                subjects.add(parsed[1])
    except redis.RedisError:
        pass
    out = []
    for subj in subjects:
        counter = Counter(allowance_id=rule.id, subject=subj, period_start=start, period_end=end)
        item = _counter_out(db, rule, counter)
        row = db.get(TransferAllowanceCounter, (rule.id, subj, start))
        item["approval_requested_at"] = row.approval_requested_at if row else None
        item["user"] = _subject_user(db, subj)
        out.append(item)
    out.sort(key=lambda i: (i["approval_requested_at"] is None, -int(i["used_bytes"])))
    return out[:limit]


def _subject_user(db: Session, subj: str) -> dict[str, Any] | None:
    if not subj.startswith("user:"):
        return None
    try:
        user = db.get(User, uuid.UUID(subj[5:]))
    except ValueError:
        return None
    return {"id": user.id, "username": user.username, "display_name": user.display_name} if user else None


def grant(db: Session, allowance: TransferAllowance, *, subject_key: str, nbytes: int) -> dict[str, Any]:
    """Add ``nbytes`` to one counter of this period (an administrator's approval). Written to Postgres at once and
    to Redis when it holds the counter; it ends with the period."""
    if nbytes <= 0:
        raise ValidationFailed({"bytes": ["must be more than 0"]})
    rule = Rule.of(allowance)
    if subject_key != POOL and not subject_key.startswith("user:"):
        raise ValidationFailed({"subject": ["unknown subject"]})
    start, end = period_bounds(rule.period, db=db, provider_id=_rule_provider(db, rule, None))
    counter = Counter(allowance_id=rule.id, subject=subject_key, period_start=start, period_end=end)
    try:
        read(
            db, [counter]
        )  # seeds the counter in Redis from Postgres first, so the grant isn't lost on a reseed
        get_redis().hincrby(counter.key, "grant", int(nbytes))
        live = read(db, [counter])[0]
        values = {"used_bytes": live.used, "requests": live.requests, "granted_bytes": live.granted}
    except (QuotaUnavailable, redis.RedisError):
        used, req, granted = _stored(db, counter)
        values = {"used_bytes": used, "requests": req, "granted_bytes": granted + int(nbytes)}
    stmt = insert(TransferAllowanceCounter).values(allowance_id=rule.id, subject=subject_key, period_start=start,
                                                   period_end=end, **values)  # fmt: skip
    db.execute(stmt.on_conflict_do_update(
        index_elements=[TransferAllowanceCounter.allowance_id, TransferAllowanceCounter.subject,
                        TransferAllowanceCounter.period_start],
        set_={**{k: getattr(stmt.excluded, k) for k in values}, "approval_requested_at": None,
              "updated_at": utcnow()}))  # fmt: skip
    db.flush()
    return _counter_out(db, rule, counter)


def mark_approval_requested(db: Session, counter: Counter) -> bool:
    """Record that a ``require_approval`` allowance asked administrators (once per counter and period). Returns
    whether this was the first request."""
    try:
        first = bool(get_redis().set(f"{PREFIX}approval:{counter.key}", "1", nx=True, ex=counter.ttl_s()))
    except redis.RedisError:
        first = True
    if not first:
        return False
    stmt = insert(TransferAllowanceCounter).values(allowance_id=counter.allowance_id, subject=counter.subject,
                                                   period_start=counter.period_start, period_end=counter.period_end,
                                                   approval_requested_at=utcnow())  # fmt: skip
    db.execute(stmt.on_conflict_do_update(
        index_elements=[TransferAllowanceCounter.allowance_id, TransferAllowanceCounter.subject,
                        TransferAllowanceCounter.period_start],
        set_={"approval_requested_at": utcnow()}))  # fmt: skip
    return True


def once(name: str, counter: Counter) -> bool:
    """True the first time ``name`` happens for this counter and period (notifications, events)."""
    try:
        return bool(get_redis().set(f"{PREFIX}once:{name}:{counter.key}", "1", nx=True, ex=counter.ttl_s()))
    except redis.RedisError:
        return False


def get_allowance(db: Session, allowance_id: uuid.UUID) -> TransferAllowance:
    row = db.get(TransferAllowance, allowance_id)
    if row is None:
        raise NotFound("Allowance not found.")
    return row


def has_allowances(db: Session) -> bool:
    return bool(rules(db))


def by_ids(db: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Rule]:
    wanted = set(ids)
    return {r.id: r for r in rules(db) if r.id in wanted}


__all__ = [
    "Budget",
    "Context",
    "Counter",
    "Decision",
    "PlaybackDenied",
    "QuotaKey",
    "QuotaUnavailable",
    "Refusal",
    "Reservation",
    "Rule",
    "background_paused",
    "commit",
    "context_for",
    "counts",
    "decide",
    "flush",
    "in_scope",
    "invalidate",
    "key_for",
    "period_bounds",
    "refund",
    "remaining",
    "reserve",
    "rules",
    "try_reserve",
]
