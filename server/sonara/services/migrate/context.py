"""The migration context (decisions §9, MX2): which job's work is running, and its automation policy.

``flow.context.current_migration`` holds a :class:`~sonara.services.flow.context.MigrationContext` while a job's work
runs. It is built from ``migration_jobs.context`` (written when the job is approved) and restored by every migration
task with :func:`inside`, so events a worker causes are marked and held back exactly as in the request that approved
the job. :func:`historical` marks a stretch of work as imported listening history (never reaches automation, under
any policy). :func:`flush` moves what was held back into the job's counters (``counters.suppressed`` and
``counters.deferred``, per event type).

Policies (``migration_jobs.automation_policy``: ``{mode, workflow_ids, approved}``): ``suppress`` (default),
``defer``, ``allow_selected`` (with ``workflow_ids``) and ``allow_all``. ``allow_all`` counts only when the person who
approved the job chose it explicitly (``approved: true``, set by the approval); otherwise it falls back to
``suppress``. Flow can never approve a migration, so it can never widen a policy.
"""

from __future__ import annotations

import contextlib
import dataclasses
import uuid
from collections.abc import Iterator
from typing import Any

from sonara.models import MigrationJob
from sonara.services.flow.context import MIGRATION_POLICIES, MigrationContext, current_migration

DEFAULT_POLICY = "suppress"


def policy_of(raw: dict[str, Any] | None) -> tuple[str, tuple[uuid.UUID, ...]]:
    """The effective (policy, workflow ids) of an ``automation_policy`` document."""
    raw = raw or {}
    mode = str(raw.get("mode") or DEFAULT_POLICY)
    if mode not in MIGRATION_POLICIES:
        mode = DEFAULT_POLICY
    if mode == "allow_all" and raw.get("approved") is not True:
        mode = DEFAULT_POLICY
    workflow_ids: list[uuid.UUID] = []
    for value in raw.get("workflow_ids") or []:
        with contextlib.suppress(ValueError, TypeError, AttributeError):
            workflow_ids.append(uuid.UUID(str(value)))
    if mode == "allow_selected" and not workflow_ids:
        mode = DEFAULT_POLICY
    return mode, tuple(workflow_ids)


def document(job: MigrationJob) -> dict[str, Any]:
    """What ``migration_jobs.context`` stores for a job (ids and the policy; no secrets)."""
    mode, workflow_ids = policy_of(job.automation_policy)
    return {"job_id": str(job.id), "source_id": str(job.source_id) if job.source_id else None,
            "user_id": str(job.owner_id) if job.owner_id else None, "policy": mode,
            "workflow_ids": [str(w) for w in workflow_ids], "bulk": True}  # fmt: skip


def from_document(raw: dict[str, Any] | None, *, job_id: uuid.UUID | None = None) -> MigrationContext | None:
    """A context from a stored document (None when it names no job)."""
    raw = raw or {}
    try:
        jid = uuid.UUID(str(raw.get("job_id") or job_id))
    except (ValueError, TypeError):
        return None

    def _uuid(value: Any) -> uuid.UUID | None:
        try:
            return uuid.UUID(str(value)) if value else None
        except (ValueError, TypeError):
            return None

    mode, workflow_ids = policy_of({"mode": raw.get("policy"), "workflow_ids": raw.get("workflow_ids"),
                                    "approved": raw.get("policy") == "allow_all"})  # fmt: skip
    return MigrationContext(job_id=jid, source_id=_uuid(raw.get("source_id")), user_id=_uuid(raw.get("user_id")),
                            bulk=bool(raw.get("bulk", True)), policy=mode, workflow_ids=workflow_ids)  # fmt: skip


def for_job(job: MigrationJob) -> MigrationContext:
    """The context of a job: its stored document, or one built from the job (before approval: ``suppress``)."""
    ctx = from_document(job.context, job_id=job.id) if job.context else None
    if ctx is None:
        ctx = from_document(document(job), job_id=job.id)
    assert ctx is not None
    return ctx


@contextlib.contextmanager
def inside(job_or_context: MigrationJob | MigrationContext) -> Iterator[MigrationContext]:
    """Run the block as the job's work: events it causes are marked and follow the job's policy."""
    ctx = job_or_context if isinstance(job_or_context, MigrationContext) else for_job(job_or_context)
    token = current_migration.set(ctx)
    try:
        yield ctx
    finally:
        current_migration.reset(token)


@contextlib.contextmanager
def historical() -> Iterator[MigrationContext | None]:
    """Inside :func:`inside`: mark the block as imported listening history (shares the job's counters)."""
    ctx = current_migration.get()
    if ctx is None:
        yield None
        return
    token = current_migration.set(dataclasses.replace(ctx, historical=True))
    try:
        yield current_migration.get()
    finally:
        current_migration.reset(token)


def active() -> MigrationContext | None:
    """The running migration's context, if any (scanner and other direct gates read this)."""
    return current_migration.get()


def flush(job: MigrationJob, ctx: MigrationContext) -> None:
    """Add what the context held back to the job's counters and reset the context's tallies (no commit)."""
    if not ctx.suppressed and not ctx.deferred:
        return
    counters = dict(job.counters or {})
    for key, tally in (("suppressed", ctx.suppressed), ("deferred", ctx.deferred)):
        if not tally:
            continue
        merged = dict(counters.get(key) or {})
        for event_type, n in tally.items():
            merged[event_type] = int(merged.get(event_type, 0)) + n
        counters[key] = merged
        tally.clear()
    job.counters = counters


__all__ = ["DEFAULT_POLICY", "active", "document", "flush", "for_job", "from_document", "historical", "inside",
           "policy_of"]  # fmt: skip
