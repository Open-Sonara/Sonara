"""The Migration center's overview and job metrics (builder MX; spec §54.41).

Contract: :func:`dashboard` counts for the overview page (personal: one's own; managers: everyone's with
``everyone``); :func:`job_metrics` per job: source platform, mode, stage, progress, processed/imported/matched,
duplicates prevented, review, failed, bytes, speed, remaining work, quota restrictions, and an ETA **only** with
enough samples (MX55).

**Measured, never extrapolated.** Speed comes from samples of a running job's measured counts (records the job read
and handled, bytes it transferred) taken at most every :data:`SAMPLE_EVERY_S` seconds while someone looks at it (the
job page refreshes on each throttled ``migration.progress`` event) and kept in Redis for a day; a job that stops
running loses its samples, so time spent paused or waiting never counts. A speed is shown once at least
:data:`MIN_SAMPLES` samples span :data:`MIN_SPAN_S` seconds with work done in at least :data:`MIN_ADVANCES` of the
intervals, and an estimated time left only then and only when the remaining work is known: the preview counted every
category it runs (a source that didn't say how much it has gives no estimate) and, for transfers, bytes were measured
too. The first batch alone never makes an estimate.
"""

from __future__ import annotations

import itertools
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, true
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.models import MigrationJob, MigrationJobStage, MigrationPlan, MigrationSource, User
from sonara.models.migrate import JOB_ACTIVE, JOB_FINISHED
from sonara.services.migrate.base import NotSupported
from sonara.services.migrate.categories import INFO, position
from sonara.services.migrate.views import open_reviews

logger = logging.getLogger("sonara.migrate.overview")

SAMPLE_EVERY_S = 2.0
SAMPLES_KEPT = 120
SAMPLE_TTL_S = 24 * 3600
WINDOW_S = 600.0  # speed over the last ten minutes of samples
MIN_SAMPLES = 5
MIN_SPAN_S = 30.0
MIN_ADVANCES = 3
ACTIVE_SHOWN = 20
RECENT_SHOWN = 8
_RUNNING = ("running",)
_STAGE_DONE = ("completed", "completed_with_errors", "failed", "skipped", "cancelled")
_QUOTA_TEXT = {
    "quota": "Waiting: a storage allowance is used up. It continues when there is room again.",
    "budget": "Waiting: the cloud spending budget is reached. It continues when the budget allows.",
    "window": "Waiting for the transfer window Sonara Storage allows.",
    "storage": "Waiting for Sonara Storage to finish copying files.",
}


# --- samples ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Sample:
    at: float  # seconds (epoch)
    processed: int
    bytes: int


@dataclass(frozen=True, slots=True)
class Measurement:
    records_per_s: float | None
    bytes_per_s: float | None
    samples: int
    span_s: float


def _key(job_id: uuid.UUID) -> str:
    return f"migration:samples:{job_id}"


def _redis() -> Any:
    from sonara.core.redis import get_redis

    return get_redis()


def record_sample(job_id: uuid.UUID, processed: int, bytes_: int, *, at: float | None = None) -> None:
    """Keep a measurement of a running job (at most one per :data:`SAMPLE_EVERY_S`; best effort)."""
    now = time.time() if at is None else at
    try:
        client = _redis()
        last = client.lindex(_key(job_id), -1)
        if last:
            previous_at, previous_processed = json.loads(last)[:2]
            if int(previous_processed) > processed:  # the counters started over (a retry): measure again
                client.delete(_key(job_id))
            elif now - float(previous_at) < SAMPLE_EVERY_S:
                return
        pipe = client.pipeline()
        pipe.rpush(_key(job_id), json.dumps([round(now, 3), int(processed), int(bytes_)]))
        pipe.ltrim(_key(job_id), -SAMPLES_KEPT, -1)
        pipe.expire(_key(job_id), SAMPLE_TTL_S)
        pipe.execute()
    except Exception:  # Redis down: measurements are best-effort, the job page still works
        logger.debug("could not keep a migration sample", exc_info=True)


def forget_samples(job_id: uuid.UUID) -> None:
    try:
        _redis().delete(_key(job_id))
    except Exception:
        logger.debug("could not drop migration samples", exc_info=True)


def samples(job_id: uuid.UUID) -> list[Sample]:
    try:
        raw = _redis().lrange(_key(job_id), 0, -1)
    except Exception:
        return []
    out = []
    for item in raw or []:
        try:
            at, processed, size = json.loads(item)
            out.append(Sample(float(at), int(processed), int(size)))
        except (ValueError, TypeError):
            continue
    return out


def measure(points: list[Sample], *, now: float | None = None) -> Measurement:
    """The speed over the recent samples, or none when there aren't enough (MX55): at least :data:`MIN_SAMPLES`
    within :data:`WINDOW_S`, spanning :data:`MIN_SPAN_S`, with work done in :data:`MIN_ADVANCES` intervals."""
    now = time.time() if now is None else now
    recent = sorted((p for p in points if now - p.at <= WINDOW_S), key=lambda p: p.at)
    if len(recent) < MIN_SAMPLES:
        return Measurement(None, None, len(recent), 0.0)
    first, last = recent[0], recent[-1]
    span = last.at - first.at
    advances = sum(1 for a, b in itertools.pairwise(recent) if b.processed > a.processed)
    if span < MIN_SPAN_S or advances < MIN_ADVANCES or last.processed <= first.processed:
        return Measurement(None, None, len(recent), span)
    records = (last.processed - first.processed) / span
    moved = last.bytes - first.bytes
    byte_advances = sum(1 for a, b in itertools.pairwise(recent) if b.bytes > a.bytes)
    bytes_rate = moved / span if moved > 0 and byte_advances >= MIN_ADVANCES else None
    return Measurement(records, bytes_rate, len(recent), span)


def eta_seconds(
    measurement: Measurement, *, remaining_records: int | None, remaining_bytes: int | None
) -> int | None:
    """Seconds left, or None when the work left isn't known or wasn't measured."""
    if remaining_records is None or measurement.records_per_s is None or measurement.records_per_s <= 0:
        return None
    seconds = remaining_records / measurement.records_per_s
    if remaining_bytes:
        if measurement.bytes_per_s is None or measurement.bytes_per_s <= 0:
            return None  # a transfer is still ahead and hasn't been measured yet
        seconds += remaining_bytes / measurement.bytes_per_s
    return max(0, round(seconds))


# --- job metrics --------------------------------------------------------------------------------------------------


def _adapter_name(db: Session, adapter_id: str | None) -> str | None:
    if not adapter_id:
        return None
    from sonara.services.migrate.adapters import registry

    try:
        return registry.get(adapter_id, db).name
    except (NotSupported, NotFound):
        unavailable = registry.NOT_AVAILABLE.get(adapter_id)
        return unavailable.name if unavailable is not None else adapter_id


def _label(category: str) -> str:
    return INFO[category].label if category in INFO else category


def _category_state(rows: list[MigrationJobStage]) -> str:
    states = [r.state for r in rows]
    if any(s == "running" for s in states):
        return "running"
    if all(s == "pending" for s in states):
        return "pending"
    if all(s in _STAGE_DONE for s in states):
        for state in ("failed", "completed_with_errors", "cancelled"):
            if state in states:
                return state
        return "skipped" if all(s == "skipped" for s in states) else "completed"
    return "running"


def _counter(rows: list[MigrationJobStage], name: str, stage: str | None = None) -> int:
    total = 0
    for row in rows:
        if stage is not None and row.stage != stage:
            continue
        value = (row.counters or {}).get(name)
        if isinstance(value, int | float):
            total += int(value)
    return total


def _expected(preview: dict[str, Any] | None, category: str) -> int | None:
    data = ((preview or {}).get("categories") or {}).get(category) or {}
    value = data.get("records")
    return int(value) if isinstance(value, int) else None


def _expected_bytes(preview: dict[str, Any] | None) -> int | None:
    total = 0
    for data in ((preview or {}).get("categories") or {}).values():
        value = (data or {}).get("bytes")
        if isinstance(value, int):
            total += value
    return total or None


def _quotas(job: MigrationJob) -> list[dict[str, Any]]:
    """Limits that apply: what the job waits for, and the allowances the preview listed (Sonara Storage's)."""
    out: list[dict[str, Any]] = []
    if job.state == "waiting" and job.waiting_for in _QUOTA_TEXT:
        out.append({"kind": job.waiting_for, "active": True, "text": _QUOTA_TEXT[job.waiting_for]})
    for category, data in ((job.preview or {}).get("categories") or {}).items():
        for quota in ((data or {}).get("details") or {}).get("quotas") or []:
            if isinstance(quota, dict) and isinstance(quota.get("text"), str):
                out.append({"kind": str(quota.get("kind") or "allowance"), "active": False, "category": category,
                            "text": quota["text"][:300]})  # fmt: skip
    return out[:20]


def _categories(db: Session, job: MigrationJob, plan: MigrationPlan | None,
                rows: list[MigrationJobStage]) -> list[dict[str, Any]]:  # fmt: skip
    by_category: dict[str, list[MigrationJobStage]] = {}
    for row in rows:
        by_category.setdefault(row.category, []).append(row)
    wanted = list(by_category)
    if not wanted and plan is not None:
        from sonara.services.migrate import plans

        wanted = plans.enabled_categories(plan)
    unavailable = {u.get("category"): u.get("reason") for u in (job.preview or {}).get("unsupported") or []}
    out = []
    for category in sorted(wanted, key=position):
        mine = by_category.get(category, [])
        error = next((r.error for r in mine if r.error), None)
        out.append({
            "category": category, "label": _label(category),
            "state": _category_state(mine) if mine else "pending",
            "discovered": _counter(mine, "discovered", "fetch"), "imported": _counter(mine, "imported"),
            "matched": _counter(mine, "matched"), "merged": _counter(mine, "merged"),
            "skipped": _counter(mine, "skipped"), "failed": _counter(mine, "failed"),
            "review": _counter(mine, "review"), "duplicates_prevented": _counter(mine, "duplicates_prevented"),
            "bytes": _counter(mine, "bytes"), "expected": _expected(job.preview, category),
            "unavailable": unavailable.get(category), "error": error,
            "stages": [{"stage": r.stage, "state": r.state} for r in sorted(mine, key=lambda r: r.position)],
        })  # fmt: skip
    return out


def _current(job: MigrationJob, categories: list[dict[str, Any]]) -> dict[str, Any] | None:
    if job.state not in JOB_ACTIVE:
        return None
    for item in categories:
        if item["state"] == "running":
            stage = next((s["stage"] for s in item["stages"] if s["state"] == "running"), None)
            return {"category": item["category"], "label": item["label"], "stage": stage}
    if job.state in ("queued", "running", "pausing", "paused", "waiting") and job.step == "apply":
        for item in categories:
            if item["state"] == "pending":
                return {"category": item["category"], "label": item["label"], "stage": None}
    return None


def job_metrics(db: Session, job: MigrationJob) -> dict[str, Any]:
    """What the dashboard and the job page show about one job (§54.41)."""
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    rows = list(db.scalars(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id)
                           .order_by(MigrationJobStage.position)))  # fmt: skip
    categories = _categories(db, job, plan, rows)
    counters = dict(job.counters or {})
    processed = _counter(rows, "discovered", "fetch")
    moved = int(counters.get("bytes") or 0) if isinstance(counters.get("bytes"), int | float) else 0
    runnable = [c for c in categories if not c["unavailable"]]
    expected: int | None = None
    if job.preview and runnable and all(isinstance(c["expected"], int) for c in runnable):
        expected = sum(int(c["expected"]) for c in runnable)
    expected_bytes = _expected_bytes(job.preview)
    done = sum(1 for c in categories if c["state"] in _STAGE_DONE)
    remaining_records = max(expected - processed, 0) if expected is not None else None
    remaining_bytes = max(expected_bytes - moved, 0) if expected_bytes is not None else None
    measurement = Measurement(None, None, 0, 0.0)
    eta: int | None = None
    eta_reason: str | None = None
    if job.state in _RUNNING and job.step == "apply":
        record_sample(job.id, processed, moved)
        measurement = measure(samples(job.id))
        eta = eta_seconds(measurement, remaining_records=remaining_records, remaining_bytes=remaining_bytes)
        if measurement.records_per_s is None:
            eta_reason = "measuring"
        elif remaining_records is None:
            eta_reason = "unknown_total"
        elif eta is None:
            eta_reason = "transfer_not_measured"
    else:
        forget_samples(job.id)
        eta_reason = "not_running" if job.state in JOB_ACTIVE else None
    fraction = None
    if expected:
        fraction = round(min(processed / expected, 1.0), 4)
    elif job.state in JOB_FINISHED:
        fraction = 1.0
    return {
        "job_id": job.id, "kind": job.kind, "state": job.state, "step": job.step, "waiting_for": job.waiting_for,
        "plan": {"id": plan.id, "name": plan.name, "mode": plan.mode} if plan is not None else None,
        "source": ({"id": source.id, "name": source.name, "adapter": source.adapter,
                    "adapter_name": _adapter_name(db, source.adapter), "scope": source.scope}
                   if source is not None else None),
        "media_mode": plan.media_mode if plan is not None else None,
        "current": _current(job, categories),
        "progress": {"fraction": fraction, "processed": processed, "expected": expected,
                     "categories_done": done, "categories_total": len(categories)},
        "processed": processed,
        "imported": int(counters.get("imported") or 0), "matched": int(counters.get("matched") or 0),
        "merged": int(counters.get("merged") or 0), "skipped": int(counters.get("skipped") or 0),
        "duplicates_prevented": int(counters.get("duplicates_prevented") or 0),
        "failed": int(counters.get("failed") or 0), "review": open_reviews(db, job.id), "bytes": moved,
        "speed": ({"records_per_s": round(measurement.records_per_s, 3),
                   "bytes_per_s": round(measurement.bytes_per_s) if measurement.bytes_per_s is not None else None,
                   "samples": measurement.samples, "span_s": round(measurement.span_s, 1)}
                  if measurement.records_per_s is not None else None),
        "remaining": {"records": remaining_records, "bytes": remaining_bytes,
                      "categories": len(categories) - done},
        "eta_seconds": eta,
        "eta_at": (utcnow() + timedelta(seconds=eta)) if eta is not None else None,
        "eta_reason": eta_reason,
        "quotas": _quotas(job),
        "categories": categories,
        "created_at": job.created_at, "started_at": job.started_at, "finished_at": job.finished_at,
        "preview_expires_at": job.preview_expires_at, "error": job.error,
    }  # fmt: skip


# --- the dashboard --------------------------------------------------------------------------------------------------


def _summary(db: Session, job: MigrationJob, names: dict[uuid.UUID, MigrationSource],
             plans_by: dict[uuid.UUID, MigrationPlan]) -> dict[str, Any]:  # fmt: skip
    source = names.get(job.source_id) if job.source_id else None
    plan = plans_by.get(job.plan_id) if job.plan_id else None
    counters = dict(job.counters or {})
    return {"job_id": job.id, "kind": job.kind, "state": job.state, "waiting_for": job.waiting_for,
            "plan_name": plan.name if plan is not None else None,
            "source": ({"id": source.id, "name": source.name, "adapter": source.adapter,
                        "adapter_name": _adapter_name(db, source.adapter)} if source is not None else None),
            "imported": int(counters.get("imported") or 0), "matched": int(counters.get("matched") or 0),
            "failed": int(counters.get("failed") or 0), "review": open_reviews(db, job.id),
            "created_at": job.created_at, "finished_at": job.finished_at,
            "preview_expires_at": job.preview_expires_at}  # fmt: skip


def dashboard(db: Session, user: User, *, everyone: bool = False) -> dict[str, Any]:
    """The overview page: counts per state, the active migrations with their metrics, those waiting for approval,
    recent results, the review queue, sources and saved configurations. Personal: one's own; administrators see
    everyone's with ``everyone``."""
    from sonara.services.migrate import reviews

    everyone = everyone and user.has_permission("migration.manage")

    def own(column: Any) -> Any:
        return true() if everyone else column == user.id

    by_state = dict(db.execute(select(MigrationJob.state, func.count()).where(own(MigrationJob.owner_id))
                               .group_by(MigrationJob.state)).tuples().all())  # fmt: skip
    active = list(db.scalars(select(MigrationJob).where(own(MigrationJob.owner_id), MigrationJob.state.in_(JOB_ACTIVE))
                             .order_by(MigrationJob.created_at.desc()).limit(ACTIVE_SHOWN)))  # fmt: skip
    recent = list(db.scalars(select(MigrationJob).where(own(MigrationJob.owner_id),
                                                        MigrationJob.state.in_(JOB_FINISHED))
                             .order_by(MigrationJob.finished_at.desc().nulls_last(), MigrationJob.created_at.desc())
                             .limit(RECENT_SHOWN)))  # fmt: skip
    source_ids = {j.source_id for j in [*active, *recent] if j.source_id}
    plan_ids = {j.plan_id for j in [*active, *recent] if j.plan_id}
    names = {s.id: s for s in db.scalars(select(MigrationSource).where(MigrationSource.id.in_(source_ids)))} \
        if source_ids else {}  # fmt: skip
    plans_by = {p.id: p for p in db.scalars(select(MigrationPlan).where(MigrationPlan.id.in_(plan_ids)))} \
        if plan_ids else {}  # fmt: skip
    source_states = dict(db.execute(select(MigrationSource.state, func.count())
                                    .where(own(MigrationSource.owner_id))
                                    .group_by(MigrationSource.state)).tuples().all())  # fmt: skip
    plan_states = dict(db.execute(select(MigrationPlan.state, func.count()).where(own(MigrationPlan.owner_id))
                                  .group_by(MigrationPlan.state)).tuples().all())  # fmt: skip
    running = [j for j in active if j.state != "ready"]
    return {
        "everyone": everyone,
        "counts": {
            "active": sum(int(by_state.get(s, 0)) for s in JOB_ACTIVE if s != "ready"),
            "awaiting_approval": int(by_state.get("ready", 0)),
            "paused": int(by_state.get("paused", 0)), "waiting": int(by_state.get("waiting", 0)),
            "completed": int(by_state.get("completed", 0)),
            "completed_with_errors": int(by_state.get("completed_with_errors", 0)),
            "failed": int(by_state.get("failed", 0)), "cancelled": int(by_state.get("cancelled", 0)),
            "rolled_back": int(by_state.get("rolled_back", 0)),
        },
        "active": [job_metrics(db, j) for j in running],
        "awaiting_approval": [_summary(db, j, names, plans_by) for j in active if j.state == "ready"],
        "recent": [_summary(db, j, names, plans_by) for j in recent],
        "reviews": reviews.counts(db, user, everyone=everyone),
        "sources": {"active": int(source_states.get("active", 0)), "error": int(source_states.get("error", 0)),
                    "disconnected": int(source_states.get("disconnected", 0))},
        "plans": {"draft": int(plan_states.get("draft", 0)), "ready": int(plan_states.get("ready", 0))},
    }  # fmt: skip


__all__ = ["MIN_ADVANCES", "MIN_SAMPLES", "MIN_SPAN_S", "Measurement", "Sample", "dashboard", "eta_seconds",
           "forget_samples", "job_metrics", "measure", "record_sample", "samples"]  # fmt: skip
