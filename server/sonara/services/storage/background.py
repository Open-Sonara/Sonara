"""The background transfer manager (Phase 34, spec §50.21.12): limits per kind of background work on remote
storage, so background transfers don't disrupt playback or run up costs.

Kinds (:data:`KINDS`): library replication, storage migration, remote library scanning, metadata extraction (tags
read while scanning), fingerprinting (and recognition), audio analysis (and waveforms), backups and cache warming
(the cache's prefetching). Code doing such work runs inside ``with background.transfer("<kind>"):``; adapters built
in that context apply the kind's limits to the bytes they move.

What can be limited (``storage_background`` settings; which setting applies to which kind: :data:`KIND_OPTIONS`):

* **Bandwidth** (``mbps`` per kind and ``total_mbps`` for all of them): a token bucket in Redis shared by every
  worker (GCRA: each transfer reserves its bytes and waits until the bucket allows them). Streams are paced per
  chunk; whole-file uploads wait for their size before they start, so the average stays within the limit.
* **Jobs at once** (``max_jobs``, replication, migration and backups): checked when a worker claims a job (an
  advisory lock makes the count exact across workers). A job that has to wait stays queued and starts when a slot
  frees. Sonara Vault's backup jobs ask :func:`vault_job_slot` when they start (Phase 40).
* **Transfer windows** (``window_start``/``window_end`` in ``timezone``): outside its window a kind doesn't start
  new work. Jobs pause after the file in progress and resume by themselves when the window opens again
  (``storage.jobs``, every minute), like jobs paused by a cost restriction.
* **Pause while remote streams are active**: the active streams registry
  (``sonara.services.storage.streams.active_streams(remote_only=True)``) says whether anyone streams from outside
  the home network; while someone does, the kind waits. Without that registry the setting has no effect.
* **Pauses** made by a person or a workflow (``pause``/``resume``, the Flow actions "Pause background transfers" and
  "Resume background transfers"), until a time, the next billing period or until resumed. These work whether the
  manager is switched on or not.

Local, SMB and NFS locations aren't limited (their bytes don't cross the internet), except for Sonara Vault's
transfers to and from them: ``transfer(kind, include_local=True)`` paces those too, so a backup to a NAS doesn't
compete with playback at full disk and network speed (Phase 40).

Off by default: with ``enabled`` off and no pause, every check here returns at once (one cached settings read), so a
server without remote storage behaves exactly as before. With the manager on, the per-location rate and
concurrency limits of background calls are hard: a call waits for its turn instead of going ahead after a timeout
(after :data:`HARD_WAIT_S` it gives up with :class:`BackgroundBusy` and the job waits). Playback is never limited.
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import threading
import time
import uuid
import zlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import StorageMigrationJob, StorageReplicationJob, User
from sonara.services.settings import (
    BackgroundPause,
    StorageBackgroundSettings,
    StorageBackgroundState,
    TransferLimits,
    get_group,
    put_group,
)
from sonara.services.storage.base import StorageError

logger = logging.getLogger("sonara.storage.background")

KINDS = (
    "replication",
    "migration",
    "scanning",
    "metadata",
    "fingerprinting",
    "analysis",
    "backups",
    "restores",
    "cache_warming",
)
KIND_LABELS = {
    "replication": "Library replication",
    "migration": "Storage migration",
    "scanning": "Remote library scanning",
    "metadata": "Metadata extraction",
    "fingerprinting": "Fingerprinting and recognition",
    "analysis": "Audio analysis and waveforms",
    "backups": "Backups",
    "restores": "Restores from backups",
    "cache_warming": "Cache warming (prefetching)",
}
# What each kind honours: mbps, max_jobs (durable jobs), window and pause_streams (work that can wait).
KIND_OPTIONS: dict[str, frozenset[str]] = {
    "replication": frozenset({"mbps", "max_jobs", "window", "pause_streams"}),
    "migration": frozenset({"mbps", "max_jobs", "window", "pause_streams"}),
    "scanning": frozenset({"mbps", "window", "pause_streams"}),
    "metadata": frozenset({"mbps"}),
    "fingerprinting": frozenset({"mbps", "window", "pause_streams"}),
    "analysis": frozenset({"mbps", "window", "pause_streams"}),
    # Phase 40 (Sonara Vault): backups gained windows, jobs at once and pausing for remote streams (Quality's backups
    # honour the window and the pause; Vault's backup jobs also take a slot with vault_job_slot)
    "backups": frozenset({"mbps", "max_jobs", "window", "pause_streams"}),
    # Phase 40 (Sonara Vault): downloads from backup destinations (restores, verification, restore tests)
    "restores": frozenset({"mbps"}),
    "cache_warming": frozenset({"mbps", "window", "pause_streams"}),
}
# ``media.local_file`` purposes and the kind of background transfer they are.
# Phase 36 (Sonara Quality): "quality" (the native-rate analysis pass), "integrity" (decode verification) and
# "spectrogram" are analysis work.
PURPOSE_KINDS = {"analysis": "analysis", "waveform": "analysis", "fingerprint": "fingerprinting",
                 "recognition": "fingerprinting", "prefetch": "cache_warming", "quality": "analysis",
                 "integrity": "analysis", "spectrogram": "analysis"}  # fmt: skip
WAIT_PREFIX = "Waiting: "
HARD_WAIT_S = 900.0  # the longest a background call waits for a rate or concurrency slot with the manager on
BURST_S = 1.0  # how far ahead of the limit a transfer may run (one second of bytes)
_TTL_S = 15.0

current_kind: ContextVar[str | None] = ContextVar("storage_transfer_kind", default=None)
# Phase 40: whether transfers of the current kind are paced on local, SMB and NFS locations too (Sonara Vault's)
throttle_local: ContextVar[bool] = ContextVar("storage_transfer_throttle_local", default=False)


class BackgroundBusy(StorageError):
    """A background call waited :data:`HARD_WAIT_S` for a rate or concurrency slot of its location (with the manager
    on). Not a provider failure: the job waits and tries again."""

    status_code, code = 503, "storage_background_busy"


@contextlib.contextmanager
def transfer(kind: str | None, *, include_local: bool = False) -> Iterator[None]:
    """Run a block as background work of ``kind`` (None: not background work). ``include_local``: pace its bytes on
    local, SMB and NFS locations too (Sonara Vault's transfers; others only pace bytes that leave the server)."""
    token = current_kind.set(kind if kind in KINDS else None)
    local = throttle_local.set(include_local and kind in KINDS)
    try:
        yield
    finally:
        throttle_local.reset(local)
        current_kind.reset(token)


# --- settings and state -------------------------------------------------------------------------------------------

_lock = threading.Lock()
_cached: dict[str, tuple[float, Any]] = {}


def _group(db: Session, name: str, schema: Any) -> Any:
    with _lock:
        found = _cached.get(name)
        if found is not None and time.monotonic() - found[0] < _TTL_S:
            return found[1]
    value = get_group(db, name, schema)
    with _lock:
        _cached[name] = (time.monotonic(), value)
    return value


def settings(db: Session) -> StorageBackgroundSettings:
    value: StorageBackgroundSettings = _group(db, "storage_background", StorageBackgroundSettings)
    return value


def state(db: Session) -> StorageBackgroundState:
    value: StorageBackgroundState = _group(db, "storage_background_state", StorageBackgroundState)
    return value


def invalidate() -> None:
    """Forget the cached settings and pauses (after a change; tests)."""
    with _lock:
        _cached.clear()


def kind_limits(cfg: StorageBackgroundSettings, kind: str) -> TransferLimits:
    return cfg.kinds.get(kind) or TransferLimits()  # type: ignore[call-overload]


# --- bandwidth ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Limits:
    """What an adapter applies to background calls: bytes per second per kind and for all kinds together, and
    whether rate and concurrency waits are hard (the manager is on)."""

    rates: dict[str, float] = field(default_factory=dict)
    total: float | None = None
    hard: bool = True

    def applies(self, kind: str | None) -> bool:
        return kind is not None and (kind in self.rates or self.total is not None)


def _bytes_per_s(mbps: float | None) -> float | None:
    return float(mbps) * 1_000_000 / 8 if mbps else None


def limits(db: Session) -> Limits | None:
    """The limits background adapters apply now (None while the manager is off)."""
    cfg = settings(db)
    if not cfg.enabled:
        return None
    rates = {kind: rate for kind in KINDS
             if "mbps" in KIND_OPTIONS[kind] and (rate := _bytes_per_s(kind_limits(cfg, kind).mbps)) is not None}  # fmt: skip
    return Limits(rates=rates, total=_bytes_per_s(cfg.total_mbps), hard=True)


def _reserve(key: str, nbytes: int, rate: float) -> float:
    """Reserve ``nbytes`` in the bucket ``key`` (GCRA: the stored value is when the bucket is next empty). Returns
    how long to wait before sending them."""
    import redis

    r = get_redis()
    for _attempt in range(50):
        with r.pipeline() as pipe:
            try:
                pipe.watch(key)  # type: ignore[no-untyped-call]
                now = time.time()
                raw = pipe.get(key)
                tat = max(float(raw) if raw else now, now)
                new_tat = tat + nbytes / rate
                pipe.multi()
                pipe.set(key, repr(new_tat), px=max(1000, int((new_tat - now + 60) * 1000)))
                pipe.execute()
                return max(0.0, new_tat - now - BURST_S)
            except redis.WatchError:
                continue
    return nbytes / rate  # heavy contention: wait as long as these bytes take at the limit


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def consume(kind: str | None, nbytes: int, lim: Limits | None) -> float:
    """Take ``nbytes`` from the buckets of ``kind`` and of all kinds, waiting as long as they say. Returns the
    seconds waited. Without Redis nothing is limited."""
    if lim is None or nbytes <= 0 or not lim.applies(kind):
        return 0.0
    assert kind is not None
    wait = 0.0
    try:
        rate = lim.rates.get(kind)
        if rate:
            wait = max(wait, _reserve(f"storage:bg:bucket:{kind}", nbytes, rate))
        if lim.total:
            wait = max(wait, _reserve("storage:bg:bucket:all", nbytes, lim.total))
    except Exception:
        logger.debug("background bandwidth limit unavailable", exc_info=True)
        return 0.0
    if wait > 0:
        _sleep(wait)
    return wait


def rate_mbps(db: Session, kind: str) -> float | None:
    """The bandwidth limit that applies to ``kind`` (the lower of its own and the total), in Mbps."""
    cfg = settings(db)
    if not cfg.enabled:
        return None
    values = [v for v in (kind_limits(cfg, kind).mbps if "mbps" in KIND_OPTIONS.get(kind, ()) else None,
                          cfg.total_mbps) if v]  # fmt: skip
    return min(values) if values else None


def duration_s(db: Session, kind: str, nbytes: int) -> int | None:
    """How long moving ``nbytes`` takes at the kind's bandwidth limit (None without a limit)."""
    mbps = rate_mbps(db, kind)
    if not mbps:
        return None
    return int(nbytes * 8 / (mbps * 1_000_000)) + 1


# --- windows ------------------------------------------------------------------------------------------------------


def _clock(value: str) -> clock:
    hours, minutes = value.split(":")
    return clock(int(hours), int(minutes))


def in_window(lim: TransferLimits, now: datetime, zone: str) -> bool:
    """Whether ``now`` is inside the kind's transfer window (always, without one). A window whose end is earlier
    than its start runs past midnight."""
    if not lim.window_start or not lim.window_end:
        return True
    local = now.astimezone(ZoneInfo(zone)).time().replace(second=0, microsecond=0)
    start, end = _clock(lim.window_start), _clock(lim.window_end)
    if start < end:
        return start <= local < end
    return local >= start or local < end


def window_text(lim: TransferLimits, zone: str) -> str | None:
    if not lim.window_start or not lim.window_end:
        return None
    return f"between {lim.window_start} and {lim.window_end} ({zone})"


# --- remote streams -----------------------------------------------------------------------------------------------


def remote_streams_active() -> int | None:
    """How many streams from outside the home network are active now (the active streams registry); None when
    this server doesn't have the registry."""
    try:
        streams = importlib.import_module("sonara.services.storage.streams")
    except ModuleNotFoundError:
        return None
    counter = getattr(streams, "active_streams", None)
    if counter is None:
        return None
    try:
        return int(counter(remote_only=True))
    except Exception:
        logger.debug("active streams unknown", exc_info=True)
        return None


# --- pauses -------------------------------------------------------------------------------------------------------


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def active_pause(db: Session, kind: str, *, now: datetime | None = None) -> BackgroundPause | None:
    """The pause that applies to ``kind`` now (its own, or one of every kind), if any."""
    paused = state(db).paused
    if not paused:
        return None
    now = now or utcnow()
    for key in (kind, "all"):
        entry = paused.get(key)
        if entry is None:
            continue
        until = _parse(entry.until)
        if until is None or until > now:
            return entry
    return None


def _pause_text(entry: BackgroundPause) -> str:
    until = _parse(entry.until)
    text_ = "background transfers are paused"
    if until is not None:
        text_ += f" until {until.strftime('%Y-%m-%d %H:%M')} UTC"
    if entry.reason:
        text_ += f" ({entry.reason.rstrip('.')})"
    return text_


def pause(db: Session, kinds: list[str] | None, *, until: datetime | None, reason: str,
          actor: User | None = None) -> StorageBackgroundState:  # fmt: skip
    """Pause background transfers of ``kinds`` (None: every kind) until ``until`` (None: until resumed). Jobs pause
    after the file in progress; work that would start waits."""
    from sonara.services import audit

    keys = ["all"] if not kinds else [k for k in kinds if k in KINDS]
    current = get_group(db, "storage_background_state", StorageBackgroundState)
    paused = dict(current.paused)
    entry = BackgroundPause(
        until=until.isoformat() if until else None, reason=reason[:300], at=utcnow().isoformat()
    )
    for key in keys:
        paused[key] = entry
    value = StorageBackgroundState(paused=paused)
    put_group(db, "storage_background_state", value, actor=actor)
    invalidate()
    audit.record(db, "storage.background.pause", actor=actor, target_type="settings", target_id="storage_background",
                 details={"kinds": keys, "until": entry.until, "reason": entry.reason})  # fmt: skip
    return value


def resume(db: Session, kinds: list[str] | None, *, actor: User | None = None) -> int:
    """End pauses of ``kinds`` (None: all of them) and resume jobs that were waiting only for them. Returns how many
    jobs resumed."""
    from sonara.services import audit

    current = get_group(db, "storage_background_state", StorageBackgroundState)
    paused = dict(current.paused)
    keys = list(paused) if not kinds else [k for k in [*kinds, "all"] if k in paused]
    for key in keys:
        paused.pop(key, None)
    put_group(db, "storage_background_state", StorageBackgroundState(paused=paused), actor=actor)
    invalidate()
    audit.record(db, "storage.background.resume", actor=actor, target_type="settings", target_id="storage_background",
                 details={"kinds": keys})  # fmt: skip
    return resume_waiting(db)


def prune(db: Session) -> int:
    """Drop pauses whose time has passed (``storage.jobs``)."""
    current = state(db)
    if not current.paused:
        return 0
    now = utcnow()
    left = {k: v for k, v in current.paused.items() if (until := _parse(v.until)) is None or until > now}
    if len(left) == len(current.paused):
        return 0
    put_group(db, "storage_background_state", StorageBackgroundState(paused=left))
    invalidate()
    return len(current.paused) - len(left)


# --- the checks ---------------------------------------------------------------------------------------------------


def blocked_reason(db: Session, kind: str, *, now: datetime | None = None) -> str | None:
    """Why background work of ``kind`` must wait now (a pause, its transfer window, remote streams), starting with
    :data:`WAIT_PREFIX`; None when it may go ahead. Cheap while the manager is off and nothing is paused."""
    now = now or utcnow()
    label = KIND_LABELS.get(kind, kind)
    entry = active_pause(db, kind, now=now)
    if entry is not None:
        return f"{WAIT_PREFIX}{_pause_text(entry)}."
    cfg = settings(db)
    if not cfg.enabled or kind not in KINDS:
        return None
    lim = kind_limits(cfg, kind)
    options = KIND_OPTIONS[kind]
    if "window" in options and not in_window(lim, now, cfg.timezone):
        return f"{WAIT_PREFIX}{label} runs {window_text(lim, cfg.timezone)}."
    if "pause_streams" in options and lim.pause_during_remote_streams:
        active = remote_streams_active()
        if active:
            return f"{WAIT_PREFIX}{label} pauses while someone streams from outside the home network."
    return None


def _kind_of_job(model: Any) -> str:
    return "migration" if model is StorageMigrationJob else "replication"


def job_slot(db: Session, model: Any, job_id: uuid.UUID) -> str | None:
    """Whether a worker may claim job ``job_id`` now: None, or why it waits (``max_jobs`` of its kind are running).
    Takes a transaction-scoped advisory lock so two workers can't both take the last slot."""
    cfg = settings(db)
    if not cfg.enabled:
        return None
    kind = _kind_of_job(model)
    max_jobs = kind_limits(cfg, kind).max_jobs
    if not max_jobs:
        return None
    db.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :key)"),
        {"ns": 34, "key": zlib.crc32(kind.encode()) & 0x7FFFFFFF},
    )
    from sonara.services.storage.jobs.common import STALE_AFTER, WORKING_STATES

    running = int(db.scalar(select(func.count()).select_from(model).where(
        model.state.in_(WORKING_STATES), model.worker_id.is_not(None), model.heartbeat_at >= utcnow() - STALE_AFTER,
        model.id != job_id)) or 0)  # fmt: skip
    if running >= max_jobs:
        jobs = "job runs" if max_jobs == 1 else "jobs run"
        return f"{WAIT_PREFIX}at most {max_jobs} {KIND_LABELS[kind].lower()} {jobs} at once; this one starts next."
    return None


def vault_job_slot(db: Session, job_id: uuid.UUID) -> str | None:
    """Whether Sonara Vault backup job ``job_id`` may start transferring now (Phase 40): None, or why it waits
    (``max_jobs`` of the ``backups`` kind are already running). Counts the other running Vault backup jobs with a
    fresh heartbeat, under the same advisory lock as :func:`job_slot` so two workers can't both take the last slot.
    The Vault job waits (``waiting_for="transfer"``) and tries again."""
    cfg = settings(db)
    if not cfg.enabled:
        return None
    max_jobs = kind_limits(cfg, "backups").max_jobs
    if not max_jobs:
        return None
    db.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :key)"),
        {"ns": 34, "key": zlib.crc32(b"backups") & 0x7FFFFFFF},
    )
    from sonara.models import VaultJob
    from sonara.services.vault.jobs import STALE_AFTER as VAULT_STALE_AFTER

    running = int(db.scalar(select(func.count()).select_from(VaultJob).where(
        VaultJob.kind == "backup", VaultJob.status == "running", VaultJob.id != job_id,
        VaultJob.heartbeat_at >= utcnow() - VAULT_STALE_AFTER)) or 0)  # fmt: skip
    if running >= max_jobs:
        jobs = "job runs" if max_jobs == 1 else "jobs run"
        label = KIND_LABELS["backups"].lower()
        return f"{WAIT_PREFIX}at most {max_jobs} {label} {jobs} at once; this one starts next."
    return None


def resume_waiting(db: Session) -> int:
    """Resume jobs paused by :func:`blocked_reason` (their error starts with :data:`WAIT_PREFIX`) whose kind may run
    again, and wake queued jobs that waited for a slot (``storage.jobs``, every minute)."""
    from sonara.core.errors import Conflict
    from sonara.services.storage.jobs import common

    resumed = 0
    for kind in common.KINDS.values():
        model = kind.model
        waiting = list(db.scalars(select(model).where(model.state == "paused", model.error.startswith(WAIT_PREFIX))
                                  .order_by(model.created_at)))  # fmt: skip
        for job in waiting:
            if blocked_reason(db, kind.name) is not None:
                break
            try:
                common.resume(db, job, actor=None)
                resumed += 1
            except Conflict:
                continue
    return resumed


# --- billing periods ----------------------------------------------------------------------------------------------


def next_period_start(
    db: Session, *, provider_id: uuid.UUID | None = None, today: date | None = None
) -> datetime:
    """When the next billing period starts (metering's billing cycle when this server has it, otherwise the first
    of next month), at midnight UTC."""
    today = today or utcnow().date()
    end: date | None = None
    try:
        metering = importlib.import_module("sonara.services.storage.metering")
        period = metering.billing_period(db, provider_id=provider_id, today=today)
        end = period[1]
    except ModuleNotFoundError:
        end = None
    except Exception:
        logger.debug("billing period unknown", exc_info=True)
        end = None
    if end is None:
        end = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    return datetime(end.year, end.month, end.day, tzinfo=UTC)


# --- status -------------------------------------------------------------------------------------------------------


def status(db: Session) -> dict[str, Any]:
    """``GET /storage/background``: the settings, which kind may run now and why not, pauses, remote streams and the
    jobs waiting."""
    cfg = settings(db)
    now = utcnow()
    kinds = []
    for kind in KINDS:
        lim = kind_limits(cfg, kind)
        kinds.append({"kind": kind, "label": KIND_LABELS[kind], "options": sorted(KIND_OPTIONS[kind]),
                      "limits": lim.model_dump(), "blocked": blocked_reason(db, kind, now=now),
                      "in_window": in_window(lim, now, cfg.timezone) if "window" in KIND_OPTIONS[kind] else True})  # fmt: skip
    waiting = 0
    for model in (StorageMigrationJob, StorageReplicationJob):
        waiting += int(db.scalar(select(func.count()).select_from(model).where(
            model.state.in_(("paused", "running")), model.error.startswith(WAIT_PREFIX))) or 0)  # fmt: skip
    pauses = [{"kind": key, **entry.model_dump()} for key, entry in state(db).paused.items()
              if (until := _parse(entry.until)) is None or until > now]  # fmt: skip
    return {"enabled": cfg.enabled, "timezone": cfg.timezone, "total_mbps": cfg.total_mbps, "kinds": kinds,
            "pauses": pauses, "remote_streams": remote_streams_active(), "waiting_jobs": waiting,
            "next_billing_period": next_period_start(db).isoformat()}  # fmt: skip


__all__ = [
    "KINDS",
    "KIND_LABELS",
    "KIND_OPTIONS",
    "PURPOSE_KINDS",
    "WAIT_PREFIX",
    "BackgroundBusy",
    "Limits",
    "blocked_reason",
    "consume",
    "current_kind",
    "duration_s",
    "job_slot",
    "limits",
    "next_period_start",
    "pause",
    "prune",
    "rate_mbps",
    "resume",
    "resume_waiting",
    "settings",
    "status",
    "throttle_local",
    "transfer",
    "vault_job_slot",
]
