"""Migration reports (builder MP; decisions §11, spec §54.42): the durable report document of a job assembled from its
stages, counters, journal, reviews and preview; a CSV form; a human-readable summary (``summary``: plain sentences
the report page shows); and a diagnostic export with credentials, tokens, signed URLs, URL credentials and absolute
paths removed (MX56).

The engine calls :func:`build` when a job settles (``engine._finalize``, inside a savepoint) and stores it in
``migration_jobs.report``; ``GET /jobs/{id}/report`` builds one on the fly for a job still running. A report never
calls partial results complete (MX62): ``outcome`` follows the job's state, and a finished job with failed items,
skipped categories or open reviews says so.

**Removed at the source** (decisions §15): when an import or sync of a source that was imported before finishes, every
category that completed without failures *and* read the whole source (a full reconciliation: the adapter has no change
detection, or the run had no checkpoint) marks the mappings it didn't see again as removed at the source
(``mappings.mark_removed``). Nothing in Sonara is deleted; the counts are listed in the report, the job's counters
(``removed_at_source``) and the cutover checklist.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    ImportedPlayStatistic,
    ListeningEvent,
    MigrationExport,
    MigrationJob,
    MigrationJobStage,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSource,
    MigrationSourceMapping,
)
from sonara.models.migrate import JOB_FINISHED, REVIEW_OPEN
from sonara.services.migrate import journal, mappings, plans
from sonara.services.migrate.base import safe_message
from sonara.services.migrate.categories import INFO

REPORT_VERSION = 1
FAILURES_IN_REPORT = 100
FAILURES_IN_DIAGNOSTICS = 50
COUNTERS = ("discovered", "imported", "matched", "merged", "skipped", "rejected", "review", "failed",
            "duplicates_prevented", "bytes")  # fmt: skip
# category → mapping entity type marked when the source no longer lists it (history is never "removed")
REMOVAL_TYPES = {"playlists": "playlist", "smart_playlists": "smart_playlist", "favorites": "favorite",
                 "ratings": "rating", "follows": "follow", "play_counts": "aggregate", "tags": "tag",
                 "collections": "monitor", "monitoring": "monitor", "quality_profiles": "quality_profile",
                 "library": "track"}  # fmt: skip
# types two categories write: each category marks only the mappings it wrote (``details.category``); mappings
# without one belong to the category named here (smart-playlist snapshots are ``playlist`` mappings written by
# ``smart_playlists``; Collections and monitoring both write ``monitor`` mappings)
SHARED_TYPES = {"playlist": "playlists", "monitor": "monitoring"}
_SECRET_KEYS = re.compile(r"(path|url|uri|token|secret|password|passwd|credential|api_?key|salt|authorization|"
                          r"cookie|key_hint|ip_address|user_agent|email|signature|session)", re.IGNORECASE)  # fmt: skip
_ALLOWED_KEYS = frozenset({"source_user_id", "upload_count"})


def _stages(db: Session, job: MigrationJob) -> list[MigrationJobStage]:
    return list(db.scalars(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id)
                           .order_by(MigrationJobStage.position, MigrationJobStage.stage)))  # fmt: skip


def _totals(rows: list[MigrationJobStage]) -> dict[str, int]:
    totals = dict.fromkeys(COUNTERS, 0)
    for row in rows:
        for key in COUNTERS:
            value = (row.counters or {}).get(key)
            if isinstance(value, int | float):
                totals[key] += int(value)
    return totals


def _open_reviews(db: Session, job: MigrationJob) -> dict[str, int]:
    rows = db.execute(select(MigrationReviewItem.kind, func.count()).where(
        MigrationReviewItem.job_id == job.id, MigrationReviewItem.state.in_(REVIEW_OPEN))
        .group_by(MigrationReviewItem.kind)).all()  # fmt: skip
    return {str(kind): int(n) for kind, n in rows}


def _outcome(job: MigrationJob, rows: list[MigrationJobStage], reviews: int) -> str:
    """What the job amounts to, never more than it did (MX62)."""
    if job.state not in JOB_FINISHED:
        return "in_progress"
    if job.state == "completed" and (reviews or any(r.state in ("failed", "completed_with_errors", "skipped")
                                                    for r in rows)):  # fmt: skip
        return "completed_with_errors"
    return job.state


def _categories(rows: list[MigrationJobStage], preview: dict[str, Any]) -> list[dict[str, Any]]:
    by_category: dict[str, list[MigrationJobStage]] = {}
    for row in rows:
        by_category.setdefault(row.category, []).append(row)
    planned = list((preview.get("categories") or {}).keys())
    names = list(dict.fromkeys(planned + list(by_category)))
    out = []
    for name in names:
        stage_rows = by_category.get(name, [])
        counts = _totals(stage_rows)
        states = [r.state for r in stage_rows]
        state = ("failed" if states and all(s == "failed" for s in states) else
                 "skipped" if states and all(s == "skipped" for s in states) else
                 "completed_with_errors" if any(s in ("failed", "completed_with_errors", "skipped") for s in states)
                 else "completed" if states and all(s == "completed" for s in states) else
                 "pending" if not states else "running")  # fmt: skip
        estimate = (preview.get("categories") or {}).get(name) or {}
        out.append({"category": name, "label": INFO[name].label if name in INFO else name, "state": state,
                    "counters": counts, "level": estimate.get("level"),
                    "unavailable": estimate.get("unavailable"),
                    "errors": [safe_message(r.error, 300) for r in stage_rows if r.error],
                    "failures": sum(len(r.failures or []) for r in stage_rows)})  # fmt: skip
    return out


def _failures(rows: list[MigrationJobStage], limit: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        for failure in row.failures or []:
            if len(out) >= limit:
                return out
            out.append({"category": row.category, "stage": row.stage,
                        "key": safe_message(failure.get("key", ""), 200),
                        "reason": safe_message(failure.get("reason", ""), 300), "type": failure.get("type")})  # fmt: skip
    return out


def _configuration(db: Session, plan: MigrationPlan | None) -> dict[str, Any]:
    if plan is None:
        return {}
    users = plans.user_mappings(db, plan)
    return {"plan_id": plan.id, "plan_name": plan.name, "categories": plans.enabled_categories(plan),
            "media_mode": plan.media_mode, "playlist_conflict": plan.playlist_conflict,
            "metadata_policy": (plan.metadata_policy or {}).get("mode"),
            "matching": sorted((plan.matching or {}).keys()),
            "automation_policy": (plan.automation_policy or {}).get("mode"),
            "sync": (plan.sync or {}).get("mode", "manual"), "cutover_at": plan.cutover_at,
            "user_mappings": len([u for u in users if u.action != "exclude"])}  # fmt: skip


def _estimates(preview: dict[str, Any]) -> dict[str, Any]:
    """Storage and cost estimates the preview made (MA's media estimates put them in a category's details)."""
    storage = cost = None
    for data in (preview.get("categories") or {}).values():
        details = (data or {}).get("details") or {}
        for key in ("storage_bytes", "bytes_needed"):
            if isinstance(details.get(key), int | float):
                storage = int(storage or 0) + int(details[key])
        for key in ("estimated_cost", "cost"):
            if isinstance(details.get(key), dict | int | float | str):
                cost = details[key]
    if storage is None and isinstance((preview.get("totals") or {}).get("bytes"), int | float):
        storage = int(preview["totals"]["bytes"])
    return {"estimated_bytes": storage, "estimated_cost": cost}


def _rollback_eligibility(db: Session, job: MigrationJob) -> dict[str, Any]:
    if job.kind not in ("import", "sync"):
        return {"available": False, "reason": "Only imports and synchronizations can be rolled back."}
    if job.state not in JOB_FINISHED:
        return {"available": False, "reason": "Available once the migration has finished."}
    if not journal.has_entries(db, job.id):
        reason = "Already rolled back." if job.state == "rolled_back" else "This migration changed nothing."
        return {"available": False, "reason": reason}
    return {"available": True, "reason": None}


def _summary(job: MigrationJob, outcome: str, totals: dict[str, int], reviews: int, events: int, aggregates: int,
             removed: dict[str, int]) -> list[str]:  # fmt: skip
    lines = {
        "in_progress": "This migration is still running; the numbers below are so far.",
        "completed": "Everything selected was imported.",
        "completed_with_errors": "The migration finished, but not everything was imported.",
        "failed": "The migration stopped with an error. What it imported before stays.",
        "cancelled": "The migration was cancelled. What it imported before it stopped stays.",
        "rolled_back": "The migration was rolled back.",
    }
    out = [lines.get(outcome, f"State: {outcome}.")]
    out.append(f"{totals['discovered']:,} records read, {totals['imported']:,} imported, {totals['matched']:,} matched "
               f"to what Sonara had, {totals['skipped']:,} skipped, {totals['failed']:,} failed.")  # fmt: skip
    if totals["duplicates_prevented"]:
        out.append(f"{totals['duplicates_prevented']:,} duplicates were prevented.")
    if reviews:
        out.append(f"{reviews:,} items wait for your decision in the review queue.")
    if events:
        out.append(f"{events:,} plays were added to your listening history, marked as imported.")
    if aggregates:
        out.append(f"{aggregates:,} play counts were imported as counts (no plays were invented from them).")
    if removed:
        out.append(f"{sum(removed.values()):,} items the source no longer lists were marked as removed at the source "
                   "(nothing was deleted in Sonara).")  # fmt: skip
    if job.error:
        out.append(f"Error: {safe_message(job.error, 300)}")
    return out


def _mark_removals(db: Session, job: MigrationJob, rows: list[MigrationJobStage]) -> dict[str, int]:
    """Mark what the source no longer lists (once per job, when it settles; see the module docstring)."""
    if job.kind not in ("import", "sync") or job.source_id is None or job.started_at is None:
        return {}
    earlier = db.scalar(select(MigrationJob.id).where(
        MigrationJob.source_id == job.source_id, MigrationJob.id != job.id, MigrationJob.kind.in_(("import", "sync")),
        MigrationJob.state.in_(("completed", "completed_with_errors")),
        MigrationJob.finished_at < job.started_at).limit(1))  # fmt: skip
    if earlier is None:
        return {}
    source = db.get(MigrationSource, job.source_id)
    levels = ((source.capabilities if source is not None else {}) or {}).get("categories") or {}
    checkpointed = set(((job.params or {}).get("sync") or {}).get("checkpointed") or [])
    users = [str(u.get("source_user_id") or "") for u in (job.params or {}).get("users") or []] or [""]
    out: dict[str, int] = {}
    for category, entity_type in REMOVAL_TYPES.items():
        mine = [r for r in rows if r.category == category]
        apply_row = next((r for r in mine if r.stage == "apply"), None)
        if apply_row is None or apply_row.state != "completed" or any(
                r.state not in ("completed", "skipped") for r in mine):  # fmt: skip
            continue
        if int((apply_row.counters or {}).get("failed", 0)):
            continue
        incremental = bool((levels.get(category) or {}).get("incremental"))
        if job.kind == "sync" and incremental and category in checkpointed:
            continue  # only changes were read: what wasn't seen wasn't removed
        shared = entity_type in SHARED_TYPES
        untagged = (
            SHARED_TYPES.get(entity_type) == category
        )  # mappings written before the category was recorded
        tag = MigrationSourceMapping.details["category"].astext
        touched_query = select(MigrationSourceMapping.id).where(
            MigrationSourceMapping.source_id == job.source_id, MigrationSourceMapping.entity_type == entity_type,
            MigrationSourceMapping.last_synced_at >= job.started_at)  # fmt: skip
        if shared:
            touched_query = touched_query.where(
                (tag == category) | tag.is_(None) if untagged else tag == category
            )
        if db.scalar(touched_query.limit(1)) is None:
            continue  # the writer didn't refresh its mappings: nothing can be told apart
        scopes = users if INFO.get(category) is None or INFO[category].personal else [""]
        count = 0
        for scope in scopes:
            count += mappings.mark_removed(db, job.source_id, entity_type, seen_since=job.started_at,
                                           source_user_id=scope, category=category if shared else None,
                                           untagged=untagged)  # fmt: skip
        if count:
            out[category] = count
    return out


def removed_at_source(db: Session, source_id: Any) -> dict[str, int]:
    """Mappings of a source marked removed at the source, per entity type."""
    rows = db.execute(select(MigrationSourceMapping.entity_type, func.count()).where(
        MigrationSourceMapping.source_id == source_id, MigrationSourceMapping.removed_at.isnot(None))
        .group_by(MigrationSourceMapping.entity_type)).all()  # fmt: skip
    return {str(t): int(n) for t, n in rows}


def build(db: Session, job: MigrationJob) -> dict[str, Any]:
    """The §54.42 report document of a job (any kind; for a running job, what happened so far)."""
    now = utcnow()
    # ``state`` and ``kind`` at the top too: the engine's basic report had them and readers may rely on that
    base = {"version": REPORT_VERSION, "generated_at": now.isoformat(), "state": job.state, "kind": job.kind,
            "job": {"id": str(job.id), "kind": job.kind, "state": job.state, "created_at": job.created_at,
                    "started_at": job.started_at, "finished_at": job.finished_at, "approved_at": job.approved_at,
                    "approved_by_id": job.approved_by_id, "rollback_of_id": job.rollback_of_id}}  # fmt: skip
    if job.kind == "rollback":
        intent = job.intent or {}
        counters = {k: int(v) for k, v in (job.counters or {}).items() if isinstance(v, int | float)}
        return _plain({**base, "outcome": job.state if job.state in JOB_FINISHED else "in_progress",
                                 "counters": counters, "complete": bool(intent.get("complete")),
                                 "notes": [safe_message(n, 300) for n in intent.get("notes", [])][:50],
                                 "summary": [f"{counters.get('removed', 0):,} rows removed, "
                                             f"{counters.get('restored', 0):,} restored, "
                                             f"{counters.get('kept_modified', 0) + counters.get('kept_referenced', 0):,}"
                                             f" kept, {counters.get('review', 0):,} for review. Source files were "
                                             "not touched."]})  # fmt: skip
    if job.kind == "export_bundle":
        export_id = (job.params or {}).get("export_id")
        export = db.get(MigrationExport, export_id) if export_id else None
        return _plain({**base, "outcome": job.state if job.state in JOB_FINISHED else "in_progress",
                                 "export": {"id": str(export.id), "format": export.format, "scope": export.scope,
                                            "state": export.state, "counts": export.counts,
                                            "size_bytes": export.size_bytes} if export else None,
                                 "summary": ["Export written." if export and export.state == "ready" else
                                             "The export isn't ready."]})  # fmt: skip
    rows = _stages(db, job)
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    preview = job.preview or {}
    previous = dict(job.report or {})
    removed: dict[str, int] = dict(previous.get("removed_at_source") or {})
    intent = dict(job.intent or {})
    if job.step == "finalize" and job.finished_at is not None and not intent.get("removals_marked"):
        removed = _mark_removals(db, job, rows)
        job.intent = {**intent, "removals_marked": True}
        counters = dict(job.counters or {})
        counters["removed_at_source"] = sum(removed.values())
        job.counters = counters
    totals = _totals(rows)
    reviews_by_kind = _open_reviews(db, job)
    reviews = sum(reviews_by_kind.values())
    events = int(db.scalar(select(func.count()).select_from(ListeningEvent)
                           .where(ListeningEvent.migration_job_id == job.id)) or 0)  # fmt: skip
    aggregates = int(db.scalar(select(func.count()).select_from(ImportedPlayStatistic)
                               .where(ImportedPlayStatistic.job_id == job.id)) or 0)  # fmt: skip
    outcome = _outcome(job, rows, reviews)
    verification = [{"category": r.category, "state": r.state, "counters": r.counters} for r in rows
                    if r.stage == "verify"]  # fmt: skip
    media_rows = [r for r in rows if r.stage == "media"]
    users = [{"source_user_id": u.get("source_user_id"), "user_id": u.get("user_id")}
             for u in (job.params or {}).get("users") or []]  # fmt: skip
    errors = ([safe_message(job.error, 300)] if job.error else []) + [
        f"{r.category}: {safe_message(r.error, 300)}" for r in rows if r.error]  # fmt: skip
    document = {
        **base, "outcome": outcome, "final": job.state in JOB_FINISHED,
        "source": {"id": str(source.id), "platform": source.adapter, "name": source.name, "scope": source.scope,
                   "version": source.detected_version} if source else (
            {"platform": preview.get("source", {}).get("adapter")} if preview else None),
        "configuration": _configuration(db, plan),
        "categories": _categories(rows, preview),
        "totals": totals,
        "unsupported": preview.get("unsupported") or [],
        "media": {"files": sum(int((r.counters or {}).get("imported", 0)) for r in media_rows),
                  "bytes": sum(int((r.counters or {}).get("bytes", 0)) for r in media_rows) or totals["bytes"]},
        "verification": verification,
        "history": {"events": events},
        "aggregates": {"statistics": aggregates},
        "user_mappings": users,
        "storage": _estimates(preview),
        "reviews": {"open": reviews, "by_kind": reviews_by_kind},
        "removed_at_source": removed,
        "errors": errors,
        "warnings": [safe_message((w or {}).get("text", ""), 300) for w in preview.get("warnings") or []][:100],
        "failures": _failures(rows, FAILURES_IN_REPORT),
        "journal": journal.summary(db, job.id),
        "rollback": {**_rollback_eligibility(db, job), **({"last": previous["rollback"]}
                                                           if isinstance(previous.get("rollback"), dict) else {})},
        "summary": _summary(job, outcome, totals, reviews, events, aggregates, removed),
    }  # fmt: skip
    if isinstance(previous.get("rollback"), dict):
        document["rollback_result"] = previous["rollback"]
    return _plain(document)


def _plain(value: Any) -> dict[str, Any]:
    out = journal.jsonable(value)
    assert isinstance(out, dict)
    return out


def report_of(db: Session, job: MigrationJob) -> dict[str, Any]:
    """The stored report of a finished job, else one built now."""
    return dict(job.report) if job.report and job.state in JOB_FINISHED else build(db, job)


def _csv_line(values: list[Any]) -> str:
    from sonara.services.migrate.exports import cell

    buffer = io.StringIO()
    csv.writer(buffer).writerow([cell(v) for v in values])
    return buffer.getvalue()


def to_csv(db: Session, job: MigrationJob) -> Iterator[str]:
    """The report as CSV lines: one row per stage, then the failed items (keys and reasons without paths). Everything
    is read from the database before the first line is returned: the route streams the lines after its session is
    closed, so nothing may query while streaming (at most 10,000 failures are listed)."""
    rows = _stages(db, job)
    lines = [_csv_line(["section", "category", "stage", "state", *COUNTERS, "key", "detail"])]
    for row in rows:
        counters = row.counters or {}
        lines.append(_csv_line(["stage", row.category, row.stage, row.state,
                                *[int(counters.get(k, 0)) for k in COUNTERS], "",
                                safe_message(row.error, 300) if row.error else ""]))  # fmt: skip
    for failure in _failures(rows, 10_000):
        lines.append(_csv_line(["failure", failure["category"], failure["stage"], "failed", *[""] * len(COUNTERS),
                                failure["key"], failure["reason"]]))  # fmt: skip
    report = report_of(db, job)
    for category, count in (report.get("removed_at_source") or {}).items():
        lines.append(_csv_line(["removed_at_source", category, "", "", *[""] * len(COUNTERS), "", count]))
    return iter(lines)


def redact(value: Any, key: str = "", depth: int = 0) -> Any:
    """A document without anything secret: keys that name credentials, URLs, paths or contact details are dropped;
    every string goes through ``safe_message`` (URL credentials, absolute paths and token-looking values removed)."""
    if depth > 12:
        return None
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            name = str(k)
            if name not in _ALLOWED_KEYS and _SECRET_KEYS.search(name):
                continue
            out[name] = redact(v, name, depth + 1)
        return out
    if isinstance(value, list | tuple):
        return [redact(v, key, depth + 1) for v in list(value)[:500]]
    if isinstance(value, str):
        return safe_message(value, 2000)
    return value


def diagnostics(db: Session, job: MigrationJob) -> dict[str, Any]:
    """A diagnostic export for support: states, counters, errors and capability levels, with credentials, tokens,
    signed URLs, URL credentials, absolute paths and personal details removed (MX56)."""
    from sonara import __version__

    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    rows = _stages(db, job)
    caps = (source.capabilities if source is not None else {}) or {}
    document = {
        "generated_at": utcnow().isoformat(), "sonara_version": __version__,
        "job": {"id": str(job.id), "kind": job.kind, "state": job.state, "step": job.step,
                "waiting_for": job.waiting_for, "attempts": job.attempts, "error": job.error,
                "created_at": job.created_at, "started_at": job.started_at, "finished_at": job.finished_at,
                "counters": job.counters, "automation_policy": (job.automation_policy or {}).get("mode")},
        "source": {"adapter": source.adapter, "scope": source.scope, "state": source.state,
                   "version": source.detected_version, "has_address": bool(source.base_url),
                   "upload_count": len(source.upload_ids or []), "last_error": source.last_error,
                   "capabilities": {k: (v or {}).get("level") for k, v in (caps.get("categories") or {}).items()}}
        if source else None,
        "plan": {"categories": plans.enabled_categories(plan), "media_mode": plan.media_mode,
                 "playlist_conflict": plan.playlist_conflict, "sync": (plan.sync or {}).get("mode")} if plan else None,
        "stages": [{"category": r.category, "stage": r.stage, "state": r.state, "counters": r.counters,
                    "error": r.error, "started_at": r.started_at, "finished_at": r.finished_at}
                   for r in rows],
        "failures": _failures(rows, FAILURES_IN_DIAGNOSTICS),
        "journal": journal.summary(db, job.id),
        "reviews": _open_reviews(db, job),
        "preview": {"generated_at": (job.preview or {}).get("generated_at"),
                    "totals": (job.preview or {}).get("totals"),
                    "unsupported": [u.get("category") for u in (job.preview or {}).get("unsupported") or []]},
    }  # fmt: skip
    return _plain(redact(journal.jsonable(document)))


__all__ = ["REMOVAL_TYPES", "REPORT_VERSION", "build", "diagnostics", "redact", "removed_at_source", "report_of",
           "to_csv"]  # fmt: skip
