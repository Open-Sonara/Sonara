"""Protective actions and abnormal usage detection (Phase 34, spec §50.21.11).

Protective actions
    ``storage_protective_actions`` rows on one account, or on the whole installation (``suspend_cloud`` only):
    ``reduce_concurrency`` (at most ``value`` streams), ``disable_prefetch`` (no speculative transfers),
    ``suspend_cloud`` (cloud copies don't play; music on this server and in its cache still does), ``force_proxy``
    (streams go through Sonara, counted exactly), ``restrict_account`` (no streaming at all), ``require_reauth``
    (every sign-in ends at once; the row records it) and ``notify`` (administrators were told). Every action has an
    end (``until``), is audited, and can be lifted or extended by an administrator. Active actions are cached per
    process for :data:`ACTIONS_TTL_S` seconds (:func:`invalidate`).

Detection (``storage_protection.detection_enabled``, off by default)
    While it's on, every stream request adds to the account's counters for the current window in Redis
    (:func:`observe`, one pipelined round trip): requests, bytes, whole-file requests, seeks, temporary links,
    distinct recordings and sessions (HyperLogLogs), and the most media requests in flight at once. Offline
    downloads and sync are never counted. :func:`detect` (``storage.enforcement``, every minute) looks at each
    window once it's over: an account is flagged when ``detection_score`` indicators are over their thresholds,
    which scale with the devices it used (a household), up to ``household_devices``. Only after
    ``detection_persistence`` flagged windows in a row are the configured ``responses`` taken; one unusual event never
    triggers anything. ``storage.abnormal_usage_detected`` is emitted with the indicators and actions.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import StorageProtectiveAction, User
from sonara.models.storage_enforcement import PROTECTIVE_ACTIONS
from sonara.services import audit
from sonara.services.settings import StorageProtectionSettings, get_group

logger = logging.getLogger("sonara.storage.protection")

ACTIONS_TTL_S = 10.0
SETTINGS_TTL_S = 15.0
PREFIX = "sonara:abuse:"
INDICATORS = ("transfer_mb", "distinct_tracks", "full_downloads", "parallel_streams", "signed_urls", "requests",
              "sessions", "seeks")  # fmt: skip
ACTION_LABELS = {
    "notify": "Notify administrators",
    "reduce_concurrency": "Reduce simultaneous streams",
    "disable_prefetch": "Turn off prefetching",
    "suspend_cloud": "Suspend cloud playback",
    "require_reauth": "Require signing in again",
    "force_proxy": "Stream through Sonara",
    "restrict_account": "Restrict streaming",
}


# --- settings (cached) ----------------------------------------------------------------------------------------------

_settings: tuple[float, StorageProtectionSettings] | None = None
_settings_lock = threading.Lock()


def settings(db: Session) -> StorageProtectionSettings:
    global _settings
    with _settings_lock:
        if _settings is not None and time.monotonic() - _settings[0] < SETTINGS_TTL_S:
            return _settings[1]
    value = get_group(db, "storage_protection", StorageProtectionSettings)
    with _settings_lock:
        _settings = (time.monotonic(), value)
    return value


# --- active actions (cached) ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ActiveAction:
    id: uuid.UUID
    user_id: uuid.UUID | None
    action: str
    value: int | None
    until: datetime
    reason: str
    location_id: uuid.UUID | None = None  # a cloud playback suspension of one storage location


def _location_of(details: Any) -> uuid.UUID | None:
    value = details.get("location_id") if isinstance(details, dict) else None
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


_active: tuple[float, tuple[ActiveAction, ...]] | None = None
_active_lock = threading.Lock()


def active(db: Session) -> tuple[ActiveAction, ...]:
    """Every action in force now, on any account (cached per process for :data:`ACTIONS_TTL_S`)."""
    global _active
    with _active_lock:
        if _active is not None and time.monotonic() - _active[0] < ACTIONS_TTL_S:
            return _active[1]
    now = utcnow()
    rows = db.scalars(select(StorageProtectiveAction).where(
        StorageProtectiveAction.lifted_at.is_(None), StorageProtectiveAction.until > now))  # fmt: skip
    found = tuple(ActiveAction(r.id, r.user_id, r.action, r.value, r.until, r.reason, _location_of(r.details))
                  for r in rows)  # fmt: skip
    with _active_lock:
        _active = (time.monotonic(), found)
    return found


def invalidate() -> None:
    global _active, _settings
    with _active_lock:
        _active = None
    with _settings_lock:
        _settings = None


@dataclass(frozen=True)
class AccountState:
    """What protective actions mean for one account's next request."""

    restricted: ActiveAction | None = None
    cloud_suspended: ActiveAction | None = None
    force_proxy: bool = False
    prefetch_disabled: bool = False
    max_streams: int | None = None


def state_for(db: Session, user_id: uuid.UUID | None) -> AccountState:
    now = utcnow()
    restricted = suspended = None
    force = no_prefetch = False
    streams: int | None = None
    for a in active(db):
        if a.until <= now or (a.user_id is not None and a.user_id != user_id):
            continue
        if a.action == "restrict_account" and a.user_id is not None:
            restricted = a
        elif a.action == "suspend_cloud" and a.location_id is None:
            suspended = suspended or a
        elif a.action == "force_proxy":
            force = True
        elif a.action == "disable_prefetch":
            no_prefetch = True
        elif a.action == "reduce_concurrency":
            limit = max(1, int(a.value or 1))
            streams = limit if streams is None else min(streams, limit)
    return AccountState(restricted, suspended, force, no_prefetch, streams)


# --- the budget's emergency suspension (metering, 34b) ----------------------------------------------------------------


def budget_suspended(db: Session, *, provider_id: uuid.UUID | None = None, anywhere: bool = False) -> bool:
    """Whether the budget's emergency suspension stops cloud playback: installation-wide or for ``provider_id``
    (``costs.suspended``), or for any provider at all with ``anywhere``. Never raises."""
    from sonara.services.storage import budgets, costs

    try:
        if anywhere:
            return budgets.any_suspended(db)
        return bool(costs.suspended(db, provider_id=provider_id))
    except Exception:
        logger.warning(
            "budget suspension couldn't be read; treating cloud playback as allowed", exc_info=True
        )
        return False


# --- taking, lifting, extending -------------------------------------------------------------------------------------


def _row(db: Session, action_id: uuid.UUID) -> StorageProtectiveAction:
    row = db.get(StorageProtectiveAction, action_id)
    if row is None:
        raise NotFound("Protective action not found.")
    return row


def take(
    db: Session,
    *,
    user_id: uuid.UUID | None,
    action: str,
    minutes: int,
    reason: str,
    source: str = "admin",
    actor: User | None = None,
    value: int | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> StorageProtectiveAction:
    """Take a protective action (audited). ``require_reauth`` ends the account's sign-ins now."""
    if action not in PROTECTIVE_ACTIONS:
        raise ValidationFailed({"action": ["unknown action"]})
    if user_id is None and action != "suspend_cloud":
        raise ValidationFailed(
            {"user_id": ["choose an account (only cloud playback can be suspended for everyone)"]}
        )
    if not 1 <= minutes <= 43_200:
        raise ValidationFailed({"minutes": ["must be between 1 minute and 30 days"]})
    if user_id is not None and db.get(User, user_id) is None:
        raise ValidationFailed({"user_id": ["user not found"]})
    extra = dict(details or {})
    if action == "reduce_concurrency":
        value = max(1, int(value or 1))
    if action == "require_reauth" and user_id is not None:
        from sonara.services import auth

        extra["sessions_ended"] = auth.revoke_user_sessions(db, user_id)
    row = StorageProtectiveAction(user_id=user_id, action=action, value=value, reason=reason[:1000] or action,
                                  until=utcnow() + timedelta(minutes=minutes), source=source, details=extra,
                                  created_by_id=actor.id if actor else None)  # fmt: skip
    db.add(row)
    db.flush()
    audit.record(db, "storage.protection.take", actor=actor, target_type="user" if user_id else "installation",
                 target_id=user_id, ip_address=ip_address,
                 details={"action": action, "minutes": minutes, "reason": row.reason, "source": source,
                          "value": value, "protective_action_id": str(row.id)})  # fmt: skip
    invalidate()
    return row


def lift(
    db: Session, action_id: uuid.UUID, *, actor: User | None, ip_address: str | None = None
) -> StorageProtectiveAction:
    row = _row(db, action_id)
    if row.lifted_at is None and row.until > utcnow():
        row.lifted_at, row.lifted_by_id = utcnow(), actor.id if actor else None
        db.flush()
        audit.record(db, "storage.protection.lift", actor=actor, target_type="user" if row.user_id else "installation",
                     target_id=row.user_id, ip_address=ip_address,
                     details={"action": row.action, "protective_action_id": str(row.id)})  # fmt: skip
        invalidate()
    return row


def extend(
    db: Session, action_id: uuid.UUID, *, minutes: int, actor: User | None, ip_address: str | None = None
) -> StorageProtectiveAction:
    row = _row(db, action_id)
    if row.lifted_at is not None:
        raise ValidationFailed({"action": ["this action was lifted; take a new one instead"]})
    if not 1 <= minutes <= 43_200:
        raise ValidationFailed({"minutes": ["must be between 1 minute and 30 days"]})
    row.until = max(row.until, utcnow()) + timedelta(minutes=minutes)
    db.flush()
    audit.record(db, "storage.protection.extend", actor=actor, target_type="user" if row.user_id else "installation",
                 target_id=row.user_id, ip_address=ip_address,
                 details={"action": row.action, "minutes": minutes, "until": row.until.isoformat(),
                          "protective_action_id": str(row.id)})  # fmt: skip
    invalidate()
    return row


def listing(db: Session, *, include_ended: bool = False, limit: int = 200) -> list[dict[str, Any]]:
    stmt = select(StorageProtectiveAction).order_by(StorageProtectiveAction.created_at.desc()).limit(limit)
    if not include_ended:
        stmt = stmt.where(
            StorageProtectiveAction.lifted_at.is_(None), StorageProtectiveAction.until > utcnow()
        )
    return [out(db, r) for r in db.scalars(stmt)]


def out(db: Session, row: StorageProtectiveAction) -> dict[str, Any]:
    user = db.get(User, row.user_id) if row.user_id else None
    now = utcnow()
    return {
        "id": row.id, "user": {"id": user.id, "username": user.username, "display_name": user.display_name}
        if user else None, "action": row.action, "label": ACTION_LABELS.get(row.action, row.action),
        "value": row.value, "until": row.until, "reason": row.reason, "source": row.source, "details": row.details,
        "created_at": row.created_at, "lifted_at": row.lifted_at,
        "active": row.lifted_at is None and row.until > now,
    }  # fmt: skip


def suspend_cloud_playback(
    db: Session, *, minutes: int, reason: str, actor: User | None = None, source: str = "admin",
    user_id: uuid.UUID | None = None, location_id: uuid.UUID | None = None,
) -> StorageProtectiveAction:  # fmt: skip
    """Suspend cloud playback for everyone (or one account), from every remote location or only ``location_id``:
    those copies stop playing until ``minutes`` pass or it's lifted; music on this server and in the cache keeps
    playing, and nothing is marked missing. For Sonara Flow's "suspend cloud playback"."""
    details = {"location_id": str(location_id)} if location_id is not None else None
    return take(db, user_id=user_id, action="suspend_cloud", minutes=minutes, reason=reason, source=source,
                actor=actor, details=details)  # fmt: skip


def location_suspension(
    db: Session, location_id: uuid.UUID, user_id: uuid.UUID | None = None
) -> ActiveAction | None:
    """An active suspension of cloud playback from ``location_id`` (for everyone, or for ``user_id``)."""
    now = utcnow()
    for a in active(db):
        if (a.action == "suspend_cloud" and a.location_id == location_id and a.until > now
                and (a.user_id is None or a.user_id == user_id)):  # fmt: skip
            return a
    return None


def resume_cloud_playback(
    db: Session,
    *,
    actor: User | None = None,
    user_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
) -> int:
    """Lift active cloud playback suspensions (everyone's, or one account's; of every location, or only those of
    ``location_id``). Returns how many."""
    now = utcnow()
    rows = list(db.scalars(select(StorageProtectiveAction).where(
        StorageProtectiveAction.action == "suspend_cloud", StorageProtectiveAction.lifted_at.is_(None),
        StorageProtectiveAction.until > now,
        StorageProtectiveAction.user_id.is_(None) if user_id is None else StorageProtectiveAction.user_id == user_id)))  # fmt: skip
    if location_id is not None:
        rows = [r for r in rows if _location_of(r.details) == location_id]
    for row in rows:
        lift(db, row.id, actor=actor)
    return len(rows)


# --- abnormal usage: observation (hot path) -------------------------------------------------------------------------


def _bucket(window_minutes: int, at: float | None = None) -> int:
    return int((at if at is not None else time.time()) // (window_minutes * 60))


def _key(bucket: int, user_id: uuid.UUID | str) -> str:
    return f"{PREFIX}w:{bucket}:{user_id}"


@dataclass(frozen=True)
class Observation:
    """One stream request, as the detector sees it."""

    user_id: uuid.UUID
    track_id: uuid.UUID | None
    session_key: str | None
    purpose: str
    delivery: str
    nbytes: int = 0
    full_file: bool = False
    seek: bool = False
    signed_url: bool = False


def observe(db: Session, obs: Observation) -> None:
    """Count one request for the detector (when detection is on). Offline downloads and sync are exempt. Never
    raises."""
    cfg = settings(db)
    if not cfg.detection_enabled or obs.purpose in ("offline", "sync"):
        return
    bucket = _bucket(cfg.detection_window_minutes)
    key = _key(bucket, obs.user_id)
    ttl = cfg.detection_window_minutes * 60 * (cfg.detection_persistence + 2)
    try:
        pipe = get_redis().pipeline()
        pipe.hincrby(key, "requests", 1)
        if obs.nbytes:
            pipe.hincrby(key, "bytes", int(obs.nbytes))
        if obs.full_file:
            pipe.hincrby(key, "full", 1)
        if obs.seek:
            pipe.hincrby(key, "seeks", 1)
        if obs.signed_url:
            pipe.hincrby(key, "signed", 1)
        pipe.expire(key, ttl)
        if obs.track_id is not None:
            pipe.pfadd(f"{key}:t", str(obs.track_id))
            pipe.expire(f"{key}:t", ttl)
        if obs.session_key:
            pipe.pfadd(f"{key}:s", obs.session_key)
            pipe.expire(f"{key}:s", ttl)
        pipe.sadd(f"{PREFIX}users:{bucket}", str(obs.user_id))
        pipe.expire(f"{PREFIX}users:{bucket}", ttl)
        pipe.execute()
    except redis.RedisError:
        logger.debug("abnormal usage counters unavailable", exc_info=True)


def in_flight(db: Session, user_id: uuid.UUID, delta: int) -> None:
    """Media requests being answered right now for an account (+1 when one starts, -1 when it ends); the window
    keeps the highest number seen. Never raises."""
    cfg = settings(db)
    if not cfg.detection_enabled:
        return
    try:
        client = get_redis()
        now = client.incrby(f"{PREFIX}inflight:{user_id}", delta)
        client.expire(f"{PREFIX}inflight:{user_id}", 3600)
        if delta > 0:
            key = _key(_bucket(cfg.detection_window_minutes), user_id)
            current = int(client.hget(key, "parallel") or 0)
            if int(now) > current:
                client.hset(key, "parallel", int(now))
        elif int(now) < 0:
            client.set(f"{PREFIX}inflight:{user_id}", 0, ex=3600)
    except redis.RedisError:
        logger.debug("abnormal usage counters unavailable", exc_info=True)


# --- abnormal usage: detection (scheduled) --------------------------------------------------------------------------


@dataclass
class Assessment:
    user_id: uuid.UUID
    bucket: int
    values: dict[str, int] = field(default_factory=dict)
    limits: dict[str, int] = field(default_factory=dict)
    indicators: list[str] = field(default_factory=list)
    devices: int = 1

    @property
    def score(self) -> int:
        return len(self.indicators)


def assess(cfg: StorageProtectionSettings, user_id: uuid.UUID, bucket: int) -> Assessment | None:
    """One account's indicators for one finished window (None when it had no counted requests)."""
    client = get_redis()
    key = _key(bucket, user_id)
    raw = client.hgetall(key)
    if not raw:
        return None
    values = {
        "transfer_mb": int(raw.get("bytes", 0)) // (1024 * 1024),
        "requests": int(raw.get("requests", 0)),
        "full_downloads": int(raw.get("full", 0)),
        "seeks": int(raw.get("seeks", 0)),
        "signed_urls": int(raw.get("signed", 0)),
        "parallel_streams": int(raw.get("parallel", 0)),
        "distinct_tracks": int(client.pfcount(f"{key}:t") or 0),
        "sessions": int(client.pfcount(f"{key}:s") or 0),
    }
    devices = max(1, min(values["sessions"], cfg.household_devices))
    base = cfg.thresholds.model_dump()
    # A household streams more: volume and request thresholds grow with the devices seen (up to the cap). The
    # sessions threshold itself doesn't scale.
    limits = {k: (v if k == "sessions" else v * devices) for k, v in base.items()}
    found = [k for k in INDICATORS if values.get(k, 0) > limits[k]]
    return Assessment(user_id=user_id, bucket=bucket, values=values, limits=limits, indicators=found,
                      devices=devices)  # fmt: skip


def _users_in(bucket: int) -> list[uuid.UUID]:
    out = []
    for raw in get_redis().smembers(f"{PREFIX}users:{bucket}"):
        try:
            out.append(uuid.UUID(str(raw)))
        except ValueError:
            continue
    return out


def detect(db: Session) -> dict[str, int]:
    """Assess the last finished window once (when detection is on) and act on accounts flagged in
    ``detection_persistence`` windows in a row. Returns counts."""
    cfg = settings(db)
    counts = {"assessed": 0, "flagged": 0, "acted": 0}
    if not cfg.detection_enabled:
        return counts
    client = get_redis()
    bucket = _bucket(cfg.detection_window_minutes) - 1  # the last window that's over
    try:
        if not client.set(f"{PREFIX}assessed:{bucket}:{cfg.detection_window_minutes}", "1", nx=True,
                          ex=cfg.detection_window_minutes * 60 * 4):  # fmt: skip
            return counts
        users = _users_in(bucket)
    except redis.RedisError:
        logger.warning("abnormal usage detection skipped: Redis unavailable")
        return counts
    ttl = cfg.detection_window_minutes * 60 * (cfg.detection_persistence + 2)
    for user_id in users:
        try:
            found = assess(cfg, user_id, bucket)
        except redis.RedisError:
            return counts
        if found is None:
            continue
        counts["assessed"] += 1
        flags_key = f"{PREFIX}flags:{user_id}"
        if found.score < cfg.detection_score:
            client.delete(flags_key)  # a calm window breaks the run
            continue
        counts["flagged"] += 1
        client.zadd(flags_key, {str(bucket): bucket})
        client.zremrangebyscore(flags_key, "-inf", bucket - cfg.detection_persistence)
        client.expire(flags_key, ttl)
        flagged = {int(str(b)) for b in client.zrange(flags_key, 0, -1)}
        run = all((bucket - i) in flagged for i in range(cfg.detection_persistence))
        if not run:
            continue
        if respond(db, cfg, found):
            counts["acted"] += 1
            client.delete(flags_key)
    return counts


def respond(db: Session, cfg: StorageProtectionSettings, found: Assessment) -> bool:
    """Take the configured responses for a flagged account (unless the same ones are already in force)."""
    user = db.get(User, found.user_id)
    if user is None:
        return False
    in_force = {a.action for a in active(db) if a.user_id == found.user_id}
    wanted = [r for r in cfg.responses if r not in in_force]
    if not wanted:
        return False
    names = ", ".join(i.replace("_", " ") for i in found.indicators)
    reason = (f"Unusual streaming in {cfg.detection_persistence} windows of {cfg.detection_window_minutes} minutes "
              f"in a row: {names}.")  # fmt: skip
    details = {"indicators": found.indicators, "values": found.values, "limits": found.limits,
               "devices": found.devices, "score": found.score}  # fmt: skip
    taken = []
    for response in wanted:
        take(db, user_id=found.user_id, action=response, minutes=cfg.response_minutes, reason=reason,
             source="detector", value=cfg.reduced_streams if response == "reduce_concurrency" else None,
             details=details)  # fmt: skip
        taken.append(response)
    from sonara.services import notifications

    labels = ", ".join(ACTION_LABELS[a].lower() for a in taken)
    notifications.notify_permission(
        db, "storage.manage", "system", f"Unusual streaming by {user.display_name or user.username}",
        f"{reason} Sonara took these actions for {cfg.response_minutes} minutes: {labels}. You can lift or extend "
        "them in Settings → Storage → Usage protection.",
        data={"kind": "storage_abnormal_usage", "user_id": str(user.id)}, group_key=f"storage-abuse:{user.id}")  # fmt: skip
    emit(db, "storage.abnormal_usage_detected", {"user_id": str(user.id), "indicators": found.indicators,
                                                 "score": found.score, "actions": taken})  # fmt: skip
    return True


def emit(db: Session, event_type: str, payload: dict[str, Any]) -> None:
    """Emit a Phase 34 event when it's registered (the background builder, 34d, registers the new storage events
    in ``HOOK_EVENTS``; until then nothing is emitted). Never raises."""
    from sonara.services import hooks
    from sonara.services.modules.manifest import HOOK_EVENTS

    if event_type not in HOOK_EVENTS:
        return
    try:
        hooks.emit(db, event_type, payload)
    except Exception:
        logger.warning("storage event not emitted", extra={"event": event_type}, exc_info=True)


def recent_alerts(db: Session, *, limit: int = 20) -> list[dict[str, Any]]:
    """Abnormal usage alerts for Cloud Usage: what the detector did (newest first), then accounts flagged in the
    current run of windows that no response has followed yet."""
    rows = db.scalars(select(StorageProtectiveAction).where(StorageProtectiveAction.source == "detector")
                      .order_by(StorageProtectiveAction.created_at.desc()).limit(limit))  # fmt: skip
    items: list[dict[str, Any]] = []
    acted: set[uuid.UUID] = set()
    for row in rows:
        entry = out(db, row)
        who = entry["user"]["display_name"] or entry["user"]["username"] if entry["user"] else "Everyone"
        state = "active" if entry["active"] else "ended"
        entry["summary"] = (
            f"{who}: {entry['label']} until {row.until:%Y-%m-%d %H:%M} UTC ({state}). {row.reason}"
        )
        items.append(entry)
        if row.user_id is not None:
            acted.add(row.user_id)
    for flag in recent_flags(db):
        if len(items) >= limit or flag["user_id"] in acted:
            continue
        user = db.get(User, flag["user_id"])
        who = (user.display_name or user.username) if user is not None else str(flag["user_id"])
        items.append({"id": f"flag:{flag['user_id']}", "user_id": flag["user_id"], "windows": flag["windows"],
                      "summary": f"{who}: unusual usage in {flag['windows']} window(s) in a row, no action yet."})  # fmt: skip
    return items[:limit]


def recent_flags(db: Session, user_ids: Iterable[uuid.UUID] | None = None) -> list[dict[str, Any]]:
    """Accounts flagged in the current run of windows (for the Usage protection page)."""
    cfg = settings(db)
    if not cfg.detection_enabled:
        return []
    out = []
    try:
        client = get_redis()
        bucket = _bucket(cfg.detection_window_minutes) - 1
        candidates = list(user_ids) if user_ids is not None else _users_in(bucket)
        for user_id in candidates:
            flags = client.zrange(f"{PREFIX}flags:{user_id}", 0, -1)
            if flags:
                out.append({"user_id": user_id, "windows": len(flags)})
    except redis.RedisError:
        return []
    return out


__all__ = [
    "ACTION_LABELS",
    "AccountState",
    "Observation",
    "active",
    "assess",
    "budget_suspended",
    "detect",
    "extend",
    "invalidate",
    "lift",
    "listing",
    "observe",
    "recent_alerts",
    "resume_cloud_playback",
    "settings",
    "state_for",
    "suspend_cloud_playback",
    "take",
]
