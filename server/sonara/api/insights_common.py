"""Shared pieces of Sonara Insights' routers (``api/v1/insights*.py``; Phase 43): who may call, rate limits and what
answers look like. Foundation-owned; builders import, never edit.

**Who.** Take one of these as a parameter; each answers 409 ``insights_disabled`` while Insights is off for the server
or for the person (``details.reason``: ``server``, ``person``):

* :data:`InsightsUser`: anyone signed in who may play music (``library.stream``): their own numbers.
* :data:`InsightsEditor`: who may also make things (``insights.use``): dashboards, reports, exports, shares.
* ``Annotated[User, Depends(holder("storage.manage"))]``: who holds the permission that guards an administrative page
  (several: all of them; ``holder_of_any`` for one of several). API keys never pass.
* :data:`InsightsPerson`: like the first, but also while Insights is off (its preferences).

Demo guests look around but save, share and export nothing: ``refuse_demo(user)`` first in such a route.

**Asking.** :data:`Asking` is the query engine's context for the caller, with their rate limit on it: questions that are
answered from the cache are free. ``query.answer(ctx, question)``.

**API keys** reach only what ``services/api_keys.py`` lists; :data:`ViaKey` says whether one is asking.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from sonara.api.deps import DB, Auth, Limiter, require
from sonara.api.timemachine_common import next_time_cursor, obj, out, time_cursor
from sonara.core.errors import Forbidden, InsightsDisabled
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.models import InsightsJob, User
from sonara.schemas.insights import InsightsJobAccepted, InsightsJobOut
from sonara.services import demo
from sonara.services.insights import config, jobs, preferences, registry
from sonara.services.insights.query import Context, context

__all__ = [
    "Asking",
    "InsightsEditor",
    "InsightsPerson",
    "InsightsUser",
    "ViaKey",
    "accepted",
    "check_enabled",
    "holder",
    "holder_of_any",
    "insights_router",
    "job_out",
    "limit_exports",
    "limit_public",
    "limit_reports",
    "next_time_cursor",
    "obj",
    "out",
    "refuse_demo",
    "time_cursor",
    "visible_job",
]

OFF_SERVER = "Sonara Insights is turned off on this server."
OFF_PERSON = "You turned Sonara Insights off. You can turn it on again in your settings."
READ, USE = "library.stream", "insights.use"


def insights_router() -> APIRouter:
    """An ``APIRouter`` under ``/insights`` (tag ``insights``)."""
    return APIRouter(prefix="/insights", tags=["insights"])


# --- who may call ----------------------------------------------------------------------------------------------------


def check_enabled(db: Session, user: User | None = None) -> None:
    """Raise InsightsDisabled (409) while Insights is off for the server or for ``user``. Routes without an account
    (``/public/insights``) call it themselves, with the owner of what they show."""
    if not config.enabled(db):
        raise InsightsDisabled(OFF_SERVER, details={"reason": "server"})
    if user is not None and not preferences.get(db, user).enabled:
        raise InsightsDisabled(OFF_PERSON, details={"reason": "person"})


def _reader(db: DB, user: Annotated[User, Depends(require(READ))]) -> User:
    check_enabled(db, user)
    return user


def _editor(db: DB, user: Annotated[User, Depends(require(READ, USE))]) -> User:
    check_enabled(db, user)
    return user


def holder(*permissions: str) -> Callable[..., User]:
    """Dependency: someone signed in (not an API key) who holds all of these permissions."""

    held = require(*permissions)

    def check(db: DB, ctx: Auth) -> User:
        _no_key(ctx)
        user = held(ctx)
        check_enabled(db, user)
        return user

    return check


def holder_of_any(*permissions: str) -> Callable[..., User]:
    """Dependency: someone signed in (not an API key) who holds at least one of these permissions. What they see then
    depends on which: ask ``user.has_permission``."""

    def check(db: DB, ctx: Auth) -> User:
        _no_key(ctx)
        if not any(ctx.user.has_permission(p) for p in permissions):
            raise Forbidden("You do not have permission to do that.", details={"missing": list(permissions)})
        check_enabled(db, ctx.user)
        return ctx.user

    return check


def _no_key(ctx: Auth) -> None:
    if ctx.api_key is not None:
        raise Forbidden("API keys can't read this. Sign in instead.", details={"api_key": True})


def _via_key(ctx: Auth) -> bool:
    return ctx.api_key is not None


InsightsPerson = Annotated[User, Depends(require(READ))]
InsightsUser = Annotated[User, Depends(_reader)]
InsightsEditor = Annotated[User, Depends(_editor)]
ViaKey = Annotated[bool, Depends(_via_key)]


def refuse_demo(user: User) -> None:
    """Demo guests save, share and export nothing (403 ``demo_restricted``)."""
    demo.refuse(user, "insights")


# --- rate limits (decisions §2) ---------------------------------------------------------------------------------------


def limit_exports(limiter: RateLimiter, user: User) -> None:
    """Making files: 10 an hour per person."""
    limiter.consume(Limit(f"insights-export:{user.id}", 10, 3600))


def limit_reports(limiter: RateLimiter, user: User) -> None:
    """Starting reports by hand: 20 an hour per person."""
    limiter.consume(Limit(f"insights-report:{user.id}", 20, 3600))


def limit_public(limiter: RateLimiter, ip: str | None) -> None:
    """Pages without an account: 120 a minute per address."""
    limiter.consume(Limit(f"insights-public:{ip or 'unknown'}", 120, 60))


def _asking(db: DB, user: InsightsUser, via_key: ViaKey, limiter: Limiter) -> Context:
    """Questions that have to be counted: ``insights.query_rate_per_minute`` per person. All questions: ten times as
    many, so a dashboard that is opened again and again from the cache isn't stopped, and a loop is."""
    per_minute = config.settings(db).query_rate_per_minute
    limiter.consume(Limit(f"insights-ask:{user.id}", per_minute * 10, 60))
    counted = Limit(f"insights-query:{user.id}", per_minute, 60)
    return context(db, user, via_key=via_key, before_counting=lambda: limiter.consume(counted))


Asking = Annotated[Context, Depends(_asking)]


# --- jobs ---------------------------------------------------------------------------------------------------------------

_INTERNAL = ("signature", "permissions", "result")


def job_out(job: InsightsJob) -> InsightsJobOut:
    """A job for who may see it: of its result only ids, counts and codes."""
    percent = (job.progress or {}).get("percent")
    found = job.result or {}
    plain = {k: v for k, v in found.items()
             if k not in _INTERNAL and not k.startswith("_") and (v is None or isinstance(v, str | int | float))}  # fmt: skip
    return InsightsJobOut(
        id=job.id, kind=job.kind, label=registry.JOB_LABELS.get(job.kind, job.kind), status=job.status,
        origin=job.origin, step=job.step, waiting_for=job.waiting_for,
        percent=percent if isinstance(percent, int | float) else None, result=plain,
        has_result=job.status == "completed" and "result" in found, error=job.error,
        cancel_requested=job.cancel_requested, next_attempt_at=job.next_attempt_at, created_at=job.created_at,
        started_at=job.started_at, finished_at=job.finished_at,
    )  # fmt: skip


def accepted(job: InsightsJob) -> InsightsJobAccepted:
    """The 202 answer of a route that started (or found) a job."""
    return InsightsJobAccepted(job=job_out(job))


def visible_job(db: Session, user: User, job_id: uuid.UUID) -> InsightsJob:
    """A job the caller may see (404 otherwise)."""
    return jobs.visible(db, user, job_id)
