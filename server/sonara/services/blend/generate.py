"""Making a Blend's playlist (decisions §7; builder BG): job kind ``generate`` (started only by
``jobs.request_refresh``). :func:`current` is the one way to read the playlist as it stands.

The work is split up: ``generate_plan`` puts a playlist together (``generate_pools`` where tracks come from,
``generate_scoring`` how much each person would like them, ``generate_modes`` how opinions are combined,
``generate_fairness`` who gets which part, ``generate_filters`` what may be in it, ``generate_pick`` limits and turnover,
``generate_order``), and this module is the job around it: wait for taste profiles, plan, store.

A playlist is stored in one transaction under the Blend's row lock, so the last good one stays whatever goes wrong
before: someone joining or leaving, a rule that changes, a worker that stops. What people did in the meantime (a veto, a
track taken out, one added) is looked at once more before anything is stored.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendEntry, BlendMember, BlendSnapshot
from sonara.services.blend import config, generate_plan, jobs, registry, service, taste, voting
from sonara.services.blend.generate_filters import Filters
from sonara.services.blend.jobs import JobContext
from sonara.services.timemachine.strategies import seed_for

logger = logging.getLogger(__name__)

__all__ = ["add_entries", "current", "next_number", "prune", "run"]

PROFILE_WAIT = timedelta(seconds=15)
WAITS_MISSING = 20  # for people nothing is known about yet
WAITS_STALE = 4  # for people whose last plays aren't in their profile yet


def current(db: Session, blend: Blend) -> list[BlendEntry]:
    """The entries of the Blend's playlist now, in order (nothing before the first one; tracks taken out by hand since
    the last generation are left out). Show them through ``items.resolve``."""
    if blend.current_snapshot_id is None:
        return []
    return list(
        db.scalars(
            select(BlendEntry)
            .where(BlendEntry.snapshot_id == blend.current_snapshot_id, BlendEntry.removed_at.is_(None))
            .order_by(BlendEntry.position, BlendEntry.id)
        )
    )


@jobs.handler("generate")
def run(ctx: JobContext) -> dict[str, Any]:
    """The ``generate`` job: tastes, pools, scores, filters, order; then ``ctx.lock_blend()``, the snapshot with its entries
    and ``service.record_generated``, all committed together."""
    from sonara.services.blend import discover

    db = ctx.db
    wait_for_profiles(ctx)
    blend, now = ctx.blend, utcnow()
    settings = config.load(blend)
    discover.first(db, blend, settings, now=now)
    ctx.checkpoint(step="tastes", percent=10)
    try:
        plan = generate_plan.make(
            db, blend, settings, current(db, blend), seed=seed_for(0, str(blend.id), next_number(db, blend.id)),
            now=now, step=ctx.checkpoint,
        )  # fmt: skip
    except generate_plan.Cannot as exc:
        ctx.fail(exc.message, code=exc.code)
    ctx.checkpoint(step="writing", percent=90)
    blend = ctx.lock_blend()
    return _store(ctx, blend, settings, plan)


def wait_for_profiles(ctx: JobContext) -> None:
    """Have missing and outdated profiles built first, and wait for them for a while: someone who just joined should be
    in the playlist. If that takes too long the playlist is made without (``for_blend`` warns), unless nothing at all is
    known yet: then a later try is better than replacing a good playlist with a random one."""
    db = ctx.db
    tastes = taste.for_blend(db, ctx.blend, purpose="generation")
    if not taste.ensure(db, [t.user_id for t in tastes.values() if t.user_id is not None]):
        return
    missing = any(t.missing for t in tastes.values())
    waited = int(ctx.progress.get("waited") or 0)
    if waited < (WAITS_MISSING if missing else WAITS_STALE):
        ctx.checkpoint(step="profiles", percent=5, waited=waited + 1)
        ctx.wait("profiles", retry_in=PROFILE_WAIT)
    if missing and all(t.profile.empty for t in tastes.values()):
        ctx.retry("The participants' taste profiles aren't ready yet.", code="temporary_problem")


def next_number(db: Session, blend_id: uuid.UUID) -> int:
    """The number of the Blend's next snapshot (its row is locked when one is stored)."""
    last = db.scalar(select(func.max(BlendSnapshot.number)).where(BlendSnapshot.blend_id == blend_id))
    return (last or 0) + 1


def add_entries(db: Session, snapshot_id: uuid.UUID, rows: Iterable[generate_plan.Row]) -> None:
    for position, row in enumerate(rows):
        db.add(
            BlendEntry(
                snapshot_id=snapshot_id, position=position, section=row.section, pinned=row.pinned, reason=row.reason,
                sources=row.sources, first_added_at=row.since, recording_key=row.key, track_id=row.track_id,
                external_recording_id=row.external_recording_id, title=row.title, artist=row.artist, album=row.album,
                duration_ms=row.duration_ms,
            )
        )  # fmt: skip
    db.flush()


def _store(
    ctx: JobContext, blend: Blend, settings: config.BlendConfig, plan: generate_plan.Plan
) -> dict[str, Any]:
    """The plan as the Blend's playlist (its row is locked: nothing that matters changes anymore)."""
    db, now = ctx.db, utcnow()
    rows = _still_wanted(db, blend, settings, plan, now)
    if not rows:
        ctx.fail("No track fits this Blend's rules and can be played by the people in it.", code="no_tracks")
    for row in rows:
        row.since = now if row.is_new else row.since  # "new" is what came with this playlist
    new = sum(1 for r in rows if r.is_new)
    counts = {**plan.counts, "tracks": len(rows), "new": new, "left": _left(db, blend, {r.key for r in rows})}
    snapshot = BlendSnapshot(
        blend_id=blend.id, number=next_number(db, blend.id), kind="generated", trigger=ctx.trigger,
        config=plan.config, seed=plan.seed, algorithm_version=registry.ALGORITHM_VERSIONS["generate"],
        participants=plan.participants, coverage=plan.coverage, counts=counts,
        warnings=[registry.warning(code) for code in plan.warnings], created_at=now,
    )  # fmt: skip
    db.add(snapshot)
    db.flush()
    add_entries(db, snapshot.id, rows)
    for member in db.scalars(
        select(BlendMember).where(BlendMember.blend_id == blend.id, BlendMember.status == "active")
    ):
        member.taste_mark = plan.marks.get(member.id) or None
    # (what people added, pinned, vetoed or left out meanwhile is put in line by ``curation`` on ``generated``)
    service.record_generated(db, blend, snapshot, job=ctx.job, tracks=len(rows), new_tracks=new, now=now)
    prune(db, blend, config.settings(db).snapshots_kept)
    return {"snapshot_id": str(snapshot.id), "tracks": len(rows), "new": new}


def _still_wanted(
    db: Session, blend: Blend, settings: config.BlendConfig, plan: generate_plan.Plan, now: datetime
) -> list[generate_plan.Row]:
    """The planned rows without what was vetoed, excluded or taken out by hand since the plan was made. What a voting
    extension decided holds for the generated part, without asking it again; what people added or pinned answers to
    the Blend's own rule, as ``curation`` applies it."""
    removed = set(
        db.scalars(
            select(BlendEntry.recording_key).where(
                BlendEntry.snapshot_id == blend.current_snapshot_id, BlendEntry.removed_at.is_not(None)
            )
        )
        if blend.current_snapshot_id is not None
        else ()
    )
    by_hand = {r.key for r in plan.hand}
    plain = voting.blocked(db, blend)
    held = plain if plan.votes is None else voting.blocked(db, blend, delegated=plan.votes)
    checks = {False: Filters(settings.rules, held, now), True: Filters(settings.rules, plain, now)}
    out = []
    for row in plan.rows:
        facts, mine = plan.facts.get(row.key), row.key in by_hand
        if row.key in removed and not mine:
            continue
        check = checks[mine]
        if row.key in check.blocked.recordings or (facts is not None and check.content(facts) is not None):
            continue
        out.append(row)
    return out


def _left(db: Session, blend: Blend, keys: set[str]) -> int:
    """How many tracks of the last playlist aren't in the new one."""
    return sum(1 for e in current(db, blend) if e.recording_key not in keys)


def prune(db: Session, blend: Blend, keep: int) -> int:
    """Delete old playlists beyond the newest ``keep``. The current one, kept ones and the last one of every month
    always stay, so what a Blend sounded like half a year ago can still be opened (reconstructions have limits of their
    own, ``reconstruct``). Returns how many went."""
    rows = db.execute(
        select(BlendSnapshot.id, BlendSnapshot.created_at)
        .where(BlendSnapshot.blend_id == blend.id, BlendSnapshot.keep.is_(False), BlendSnapshot.kind == "generated")
        .order_by(BlendSnapshot.number.desc())
    ).all()  # fmt: skip
    months: set[tuple[int, int]] = set()
    gone: list[uuid.UUID] = []
    for n, row in enumerate(rows):
        month = (row.created_at.year, row.created_at.month)
        if n >= keep and month in months and row.id != blend.current_snapshot_id:
            gone.append(row.id)
        months.add(month)
    if gone:
        db.execute(delete(BlendSnapshot).where(BlendSnapshot.id.in_(gone)))
    return len(gone)


def forget_marks(db: Session, member_ids: Iterable[uuid.UUID]) -> None:
    """Forget how these people's taste looked to the last playlist (``taste.marks``)."""
    db.execute(update(BlendMember).where(BlendMember.id.in_(list(member_ids))).values(taste_mark=None))
