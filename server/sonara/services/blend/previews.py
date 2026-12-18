"""Trying out other rules (decisions §13 ``POST /blends/{id}/generate`` with ``preview``; builder BG): job kind ``preview``, the
playlist a generation would make now, with changes that aren't saved. Nothing of the Blend changes.

A preview belongs to the person who asked: nobody else sees the job or its result. The result is kept in Redis for
:data:`KEPT_S` seconds and shown like any playlist (``snapshots.view``), compared with the one the Blend has. It is gone as
soon as someone leaves or changes what they share, since it was made with what they shared before.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.core.redis import get_redis
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Blend, BlendJob, User
from sonara.services.blend import (
    access,
    config,
    generate,
    generate_plan,
    items,
    jobs,
    naming,
    registry,
    snapshots,
)
from sonara.services.blend.jobs import JobContext
from sonara.services.timemachine.strategies import seed_for

__all__ = ["KEPT_S", "read", "run", "start"]

KEPT_S = 1800
PARTS = ("mode", "weighting", "rules")  # what can be tried out


def start(db: Session, blend: Blend, user: User, changes: Mapping[str, Any]) -> BlendJob:
    """Queue a preview with these changes to the Blend's settings (ValidationFailed for ones that can't be saved either).
    Another one this person is still waiting for is stopped. The caller checks who may."""
    wanted = {name: changes[name] for name in PARTS if changes.get(name) is not None}
    settings = config.apply(config.load(blend), wanted)
    if wanted:
        config.check(db, settings, type_=blend.type, only=set(wanted))
    digest = hashlib.sha256(json.dumps(wanted, sort_keys=True, default=str).encode()).hexdigest()[:16]
    key = f"preview:{blend.id}:{user.id}:{digest}"
    others = db.scalars(
        select(BlendJob).where(
            BlendJob.blend_id == blend.id, BlendJob.user_id == user.id, BlendJob.kind == "preview",
            BlendJob.status.in_(registry.ACTIVE_JOB_STATUSES), BlendJob.job_key != key,
        )
    ).all()  # fmt: skip
    for job in others:
        jobs.cancel(db, job)
    return jobs.create(
        db, "preview", blend_id=blend.id, user_id=user.id, actor_id=user.id, origin="user", job_key=key,
        params={"changes": json.loads(json.dumps(wanted, default=str))}, priority=5,
    )  # fmt: skip


@jobs.handler("preview")
def run(ctx: JobContext) -> dict[str, Any]:
    """The ``preview`` job."""
    db, blend, now = ctx.db, ctx.blend, utcnow()
    if access.member_of(db, blend.id, ctx.user) is None:
        ctx.fail("You're not in this Blend anymore.", code="generation_failed")
    settings = config.apply(config.load(blend), ctx.params.get("changes") or {})
    shared = generate_plan.who_shares(db, blend)
    ctx.checkpoint(step="tastes", percent=10)
    try:
        plan = generate_plan.make(
            db, blend, settings, generate.current(db, blend),
            seed=seed_for(0, str(blend.id), generate.next_number(db, blend.id)), now=now, step=ctx.checkpoint,
        )  # fmt: skip
    except generate_plan.Cannot as exc:
        ctx.fail(exc.message, code=exc.code)
    kept = {
        "shared": shared,
        "made_at": utc_iso(now),
        "rows": [
            {"key": r.key, "section": r.section, "reason": r.reason, "sources": r.sources, "pinned": r.pinned,
             "title": r.title, "artist": r.artist, "album": r.album, "duration_ms": r.duration_ms,
             "new": r.is_new, "since": r.since.isoformat()}
            for r in plan.rows
        ],
        "participants": plan.participants,
        "counts": plan.counts,
        "warnings": plan.warnings,
        "config": plan.config,
    }  # fmt: skip
    get_redis().set(_key(ctx.job.id), json.dumps(kept), ex=KEPT_S)
    return {"tracks": len(plan.rows), "new": plan.counts["new"]}


def _key(job_id: uuid.UUID) -> str:
    return f"blend:preview:{job_id}"


def job_of(db: Session, blend: Blend, user: User, job_id: uuid.UUID) -> BlendJob:
    """This person's preview job (NotFound for anyone else's)."""
    job = db.get(BlendJob, job_id)
    if job is None or job.kind != "preview" or job.blend_id != blend.id or job.user_id != user.id:
        raise NotFound("This preview doesn't exist.")
    return job


def read(
    db: Session, blend: Blend, user: User, job: BlendJob, *, configure: bool = False
) -> dict[str, Any] | None:
    """What a finished preview shows its person (None while it's being made). NotFound when it isn't kept anymore;
    Conflict when people share something else now. What an extension was given (``rules.extensions[].config``) only
    for people who may ``configure`` the Blend, as in its settings."""
    if job.status != "completed":
        return None
    stored = get_redis().get(_key(job.id))
    if stored is None:
        raise NotFound("This preview isn't kept anymore. Try it again.")
    kept = json.loads(stored)
    if kept["shared"] != generate_plan.who_shares(db, blend):
        get_redis().delete(_key(job.id))
        raise Conflict("The people in this Blend share something else now. Try it again.")
    people = naming.people(db, blend, user)
    rows = [
        items.EntryRow(
            key=r["key"], title=r["title"], artist=r["artist"], album=r["album"], duration_ms=r["duration_ms"],
            reason=r["reason"], sources=r["sources"], section=r["section"], pinned=r["pinned"],
            added_at=datetime.fromisoformat(r["since"]),
        )
        for r in kept["rows"]
    ]  # fmt: skip
    here = {r.key for r in rows}
    left = [e for e in generate.current(db, blend) if e.recording_key not in here]
    made_at = datetime.fromisoformat(kept["made_at"].replace("Z", "+00:00"))
    counts = kept["counts"]
    rules = kept["config"]["rules"]
    if not configure:  # what an extension was given (an address, a key) is for those who set it up
        rules = {**rules, "extensions": [{**e, "config": {}} for e in rules.get("extensions") or []]}
    return {
        "made_at": kept["made_at"],
        "mode": kept["config"]["mode"],
        "weighting": kept["config"]["weighting"],
        "rules": rules,
        "tracks": counts["tracks"],
        "new": counts["new"],
        "left": len(left),
        "duration_ms": counts["duration_ms"],
        "shares": snapshots.shares(kept["participants"], people),
        "made_warnings": [registry.warning(code) for code in kept["warnings"]],
        **snapshots.view(db, user, blend, rows, people=people, since=made_at).out(),
        "leaving": snapshots.view(db, user, blend, left, people=people).out()["items"],
    }
