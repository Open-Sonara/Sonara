"""Questions that take too long to wait for (job kind ``query``): :func:`submit` hands one to a job, which may count for two
minutes, and :func:`result` gives the stored answer back.

The answer is kept with the job for a few days. It is only given to the person who asked, while they still hold every
permission it needs and their library restrictions are the ones it was counted under. Deleting listening history deletes
it (``jobs.forget``) and has a running one start over (``jobs.start_over``).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.core import cache
from sonara.core.errors import Conflict, Forbidden, NotFound
from sonara.models import InsightsJob, User
from sonara.services.insights import jobs
from sonara.services.insights.query import engine
from sonara.services.insights.query.schema import InsightsQuery, parse
from sonara.services.insights.scope import as_person, restriction_signature

__all__ = ["KIND", "result", "submit"]

KIND = "query"


def submit(db: Session, user: User, query: InsightsQuery) -> tuple[InsightsJob, bool]:
    """Count ``query`` in the background. A question that makes no sense, or that this person may not ask, is refused
    now. The same question again finds the job that is already counting it: ``(job, created)``."""
    with as_person(db, user):
        engine.prepare(engine.context(db, user, background=True), query)
    asked = query.dump()
    return jobs.create_or_get(
        db, KIND, user_id=user.id, actor_id=user.id, origin="user", params={"query": asked},
        job_key=f"query:{user.id}:{cache.digest(asked)}", priority=10,
    )  # fmt: skip


@jobs.handler(KIND)
def _run(ctx: jobs.JobContext) -> dict[str, Any]:
    query = parse(InsightsQuery, ctx.params.get("query"), "query")
    user = ctx.user
    asking = engine.context(ctx.db, user, background=True)
    with ctx.as_person():
        permissions = engine.prepare(asking, query).permissions
        answer = engine.answer(asking, query)
    return {"result": answer, "permissions": permissions, "signature": restriction_signature(user)}


def result(db: Session, user: User, job_id: uuid.UUID) -> dict[str, Any]:
    """The stored answer. NotFound for somebody else's, Conflict while it isn't there (``details.status``) or when the
    person's library restrictions changed since, Forbidden without the permissions it needs."""
    job = jobs.visible(db, user, job_id)
    if job.kind != KIND or job.user_id != user.id:
        raise NotFound("Job not found.")
    stored = job.result or {}
    if job.status != "completed" or "result" not in stored:
        raise Conflict("This isn't counted yet.", details={"status": job.status})
    missing = [p for p in stored.get("permissions") or [] if not user.has_permission(p)]
    if missing:
        raise Forbidden("You no longer have permission to see this.", details={"missing": missing})
    if stored.get("signature") != restriction_signature(user):
        raise Conflict("What your account may see has changed. Ask again.", details={"status": "outdated"})
    return {**stored["result"], "cached": True}
