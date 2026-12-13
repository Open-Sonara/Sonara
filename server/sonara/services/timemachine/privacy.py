"""A person's Time Machine data in the privacy export and delete flows (decisions §10). **Owned by BP (personal).**

* :func:`export` — the ``time_machine`` section of ``GET /me/export`` (``services/privacy.py`` writes it before
  ``listening_history``): memories and life chapters with their references, the listening eras the person made,
  accepted or edited, exclusions, Time Machine preferences, images (by id: the export is JSON), shares they made
  (without the snapshots), soundtrack definitions, approved substitutions and dismissed forgotten favorites.
* ``DELETE /timemachine/data`` → the ``delete_data`` job (:func:`delete_all`): every Time Machine row of the person
  (memories, chapters, references, images and their files, listening eras and analyses, soundtracks and their
  snapshots, milestones, forgotten favorites, the missing-recordings list and the computation markers
  (``timemachine_runs``), comparisons, shares they made, exclusions, approved substitutions, the notification ledger,
  rollups and state) and their other finished Time Machine jobs. Preferences stay, so do
  playlists saved from soundtracks (ordinary playlists) and the listening history itself. Recorded as a Vault
  deletion (``timemachine_data``) so restoring an older backup deletes it again. The job runs even while Time
  Machine is off.
* :func:`history_deleted` — listening history was deleted (``privacy._delete_history``, or Vault re-applying that
  deletion): besides the rollups (``aggregates.forget``), what Time Machine derived from it goes: milestones (all, or
  those from ``since`` on), forgotten-favorite candidates (dismissed ones stay dismissed, their evidence cleared),
  the missing-recordings list and the computation markers (the next read computes them again), comparison caches, era analyses and proposed listening eras (eras the person accepted, edited or made stay; their
  measured signals are cleared when everything was deleted). What the person wrote stays; a reference to a session
  that is gone reads "No longer in your history". Saved soundtracks keep their entries, like stored Rewind reports.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select, text, true, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso
from sonara.models import (
    TimeMachineChapter,
    TimeMachineComparison,
    TimeMachineDay,
    TimeMachineDirty,
    TimeMachineEra,
    TimeMachineEraAnalysis,
    TimeMachineExclusion,
    TimeMachineForgotten,
    TimeMachineImage,
    TimeMachineJob,
    TimeMachineLedger,
    TimeMachineMemory,
    TimeMachineMilestone,
    TimeMachineMissing,
    TimeMachineMix,
    TimeMachineMixSnapshot,
    TimeMachineMonth,
    TimeMachineRef,
    TimeMachineRun,
    TimeMachineShare,
    TimeMachineState,
    TimeMachineSubstitution,
    Track,
    User,
)
from sonara.services.timemachine import jobs, registry

SNAPSHOT_BATCH = 200

__all__ = ["delete_all", "export", "history_deleted", "request_delete"]


def _iso(value: Any) -> str | None:
    """A day as ``YYYY-MM-DD``, a time in UTC with ``Z``."""
    if value is None:
        return None
    return utc_iso(value) if isinstance(value, datetime) else value.isoformat()


def _id(value: Any) -> str | None:
    return str(value) if value is not None else None


# --- export ---------------------------------------------------------------------------------------------------------


def _refs(db: Session, owner_kind: str, owner_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict[str, Any]]]:
    found: dict[uuid.UUID, list[dict[str, Any]]] = {i: [] for i in owner_ids}
    if not owner_ids:
        return found
    for ref in db.scalars(select(TimeMachineRef).where(TimeMachineRef.owner_kind == owner_kind,
                                                       TimeMachineRef.owner_id.in_(owner_ids))
                          .order_by(TimeMachineRef.owner_id, TimeMachineRef.position)):  # fmt: skip
        found[ref.owner_id].append({"kind": ref.ref_kind, "id": _id(ref.ref_id), "key": ref.ref_key,
                                    "saved": ref.ref_data or {}})  # fmt: skip
    return found


def export(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    """The person's Time Machine data for the personal export (JSON-serializable)."""
    from sonara.services.timemachine import approx, preferences

    memories = list(db.scalars(select(TimeMachineMemory).where(TimeMachineMemory.user_id == user_id)
                               .order_by(TimeMachineMemory.created_at)))  # fmt: skip
    chapters = list(db.scalars(select(TimeMachineChapter).where(TimeMachineChapter.user_id == user_id)
                               .order_by(TimeMachineChapter.start_day)))  # fmt: skip
    memory_refs = _refs(db, "memory", [m.id for m in memories])
    chapter_refs = _refs(db, "chapter", [c.id for c in chapters])
    eras = db.scalars(select(TimeMachineEra).where(
        TimeMachineEra.user_id == user_id,
        or_(TimeMachineEra.origin == "user", TimeMachineEra.user_edited.is_(True), TimeMachineEra.status != "proposed"),
    ).order_by(TimeMachineEra.start_day))  # fmt: skip
    images = db.scalars(select(TimeMachineImage).where(TimeMachineImage.user_id == user_id)
                        .order_by(TimeMachineImage.created_at))  # fmt: skip
    titles = dict(db.execute(select(Track.id, Track.title).where(Track.id.in_(
        select(TimeMachineSubstitution.track_id).where(TimeMachineSubstitution.user_id == user_id)))).all())  # fmt: skip
    return {
        "memories": [{
            "id": str(m.id), "title": m.title, "note": m.note, "image_id": _id(m.image_id),
            "date": {"start": _iso(m.date_start), "end": _iso(m.date_end), "precision": m.date_precision}
            if m.date_start else None,
            "tags": list(m.tags or []), "remind_on": _iso(m.remind_on), "refs": memory_refs[m.id],
            "created_at": _iso(m.created_at), "updated_at": _iso(m.updated_at)} for m in memories],
        "life_chapters": [{
            "id": str(c.id), "title": c.title, "description": c.description,
            "start": approx.text(c.start_day, c.start_precision),
            "end": approx.text(c.end_day, c.end_precision or "day") if c.end_day else None,
            "notes": c.notes, "tags": list(c.tags or []), "image_id": _id(c.image_id), "refs": chapter_refs[c.id],
            "created_at": _iso(c.created_at), "updated_at": _iso(c.updated_at)} for c in chapters],
        "listening_eras": [{
            "id": str(e.id), "title": e.title, "description": e.description, "start_day": _iso(e.start_day),
            "end_day": _iso(e.end_day), "origin": e.origin, "status": e.status, "edited": e.user_edited,
            "created_at": _iso(e.created_at)} for e in eras],
        "exclusions": [{
            "kind": x.kind, "id": _id(x.ref_id), "key": x.ref_key, "start": _iso(x.range_start),
            "end": _iso(x.range_end), "reason": x.reason, "label": x.label, "created_at": _iso(x.created_at)}
            for x in db.scalars(select(TimeMachineExclusion).where(TimeMachineExclusion.user_id == user_id)
                                .order_by(TimeMachineExclusion.created_at))],
        "preferences": preferences.get(db, user_id).model_dump(mode="json"),
        "images": [{"id": str(i.id), "mime": i.mime, "width": i.width, "height": i.height, "bytes": i.bytes,
                    "created_at": _iso(i.created_at)} for i in images],
        "shares": [{
            "subject_kind": s.subject_kind, "subject_id": _id(s.subject_id), "title": s.title,
            "recipient_user_id": _id(s.recipient_user_id), "recipient_role": s.recipient_role,
            "redactions": s.redactions, "created_at": _iso(s.created_at), "revoked_at": _iso(s.revoked_at)}
            for s in db.scalars(select(TimeMachineShare).where(TimeMachineShare.user_id == user_id)
                                .order_by(TimeMachineShare.created_at))],
        "soundtracks": [{
            "id": str(m.id), "name": m.name, "strategy": m.strategy, "periods": m.period, "config": m.config,
            "seed": m.seed, "preset": m.preset, "dynamic": m.dynamic, "refresh": m.refresh,
            "playlist_id": _id(m.playlist_id), "created_at": _iso(m.created_at)}
            for m in db.scalars(select(TimeMachineMix).where(TimeMachineMix.user_id == user_id)
                                .order_by(TimeMachineMix.created_at))],
        "approved_substitutions": [{
            "recording_key": s.recording_key, "track_id": str(s.track_id), "track": titles.get(s.track_id),
            "approved_at": _iso(s.approved_at)}
            for s in db.scalars(select(TimeMachineSubstitution).where(TimeMachineSubstitution.user_id == user_id)
                                .order_by(TimeMachineSubstitution.approved_at))],
        "dismissed_forgotten_favorites": [{
            "recording_key": f.recording_key, "title": f.title, "artist": f.artist, "dismissed_at": _iso(f.dismissed_at)}
            for f in db.scalars(select(TimeMachineForgotten).where(TimeMachineForgotten.user_id == user_id,
                                                                   TimeMachineForgotten.state == "dismissed")
                                .order_by(TimeMachineForgotten.dismissed_at))],
    }  # fmt: skip


# --- deleting everything --------------------------------------------------------------------------------------------

Checkpoint = Callable[..., None]


def _count(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def _lock(db: Session, user_id: uuid.UUID) -> None:
    db.execute(
        text("SELECT pg_advisory_xact_lock(:c, :k)"), {"c": jobs.LOCK_CLASS, "k": jobs.lock_key(user_id)}
    )


def delete_all(db: Session, user_id: uuid.UUID, *, before: datetime | None = None,
               checkpoint: Checkpoint | None = None) -> dict[str, int]:  # fmt: skip
    """Delete the person's Time Machine data (see the module docstring); ``before``: only rows created up to then
    (Vault re-applying a deletion after a restore; the restored rollups and state stay: they match the restored
    history, so applying twice changes nothing). ``checkpoint(**counts)``
    runs between batches (a job's ``ctx.checkpoint``: it commits). Image files go after commit. Returns rows deleted
    per kind."""
    from sonara.services.timemachine import images

    counts: dict[str, int] = {}

    def step(name: str, n: int) -> None:
        counts[name] = counts.get(name, 0) + n
        if checkpoint is not None:
            checkpoint(**{f"deleted_{name}": counts[name]})

    def when(column: Any) -> Any:
        return column <= before if before is not None else true()

    step("shares", _count(db.execute(delete(TimeMachineShare).where(
        TimeMachineShare.user_id == user_id, when(TimeMachineShare.created_at)))))  # fmt: skip
    step("memories", _count(db.execute(delete(TimeMachineMemory).where(
        TimeMachineMemory.user_id == user_id, when(TimeMachineMemory.created_at)))))  # fmt: skip
    step("chapters", _count(db.execute(delete(TimeMachineChapter).where(
        TimeMachineChapter.user_id == user_id, when(TimeMachineChapter.created_at)))))  # fmt: skip
    # references whose memory or chapter is gone (all of them when everything goes)
    memories = select(TimeMachineMemory.id).where(TimeMachineMemory.user_id == user_id)
    chapters = select(TimeMachineChapter.id).where(TimeMachineChapter.user_id == user_id)
    step("references", _count(db.execute(delete(TimeMachineRef).where(
        TimeMachineRef.user_id == user_id, TimeMachineRef.owner_id.not_in(memories),
        TimeMachineRef.owner_id.not_in(chapters)))))  # fmt: skip
    gone = list(db.scalars(select(TimeMachineImage).where(
        TimeMachineImage.user_id == user_id, when(TimeMachineImage.created_at),
        TimeMachineImage.id.not_in(select(TimeMachineMemory.image_id).where(
            TimeMachineMemory.user_id == user_id, TimeMachineMemory.image_id.is_not(None))),
        TimeMachineImage.id.not_in(select(TimeMachineChapter.image_id).where(
            TimeMachineChapter.user_id == user_id, TimeMachineChapter.image_id.is_not(None))),
    )))  # fmt: skip
    paths = [images.file_path(i) for i in gone]
    for row in gone:
        db.delete(row)
    db.flush()
    images._remove_later(db, paths)
    step("images", len(gone))
    for name, model, column in (
        ("exclusions", TimeMachineExclusion, TimeMachineExclusion.created_at),
        ("ledger", TimeMachineLedger, TimeMachineLedger.created_at),
        ("forgotten", TimeMachineForgotten, TimeMachineForgotten.computed_at),
        ("milestones", TimeMachineMilestone, TimeMachineMilestone.created_at),
        ("missing", TimeMachineMissing, TimeMachineMissing.computed_at),
        ("runs", TimeMachineRun, TimeMachineRun.computed_at),
        ("comparisons", TimeMachineComparison, TimeMachineComparison.created_at),
        ("eras", TimeMachineEra, TimeMachineEra.created_at),
        ("era_analyses", TimeMachineEraAnalysis, TimeMachineEraAnalysis.created_at),
        ("substitutions", TimeMachineSubstitution, TimeMachineSubstitution.approved_at),
    ):
        step(name, _count(db.execute(delete(model).where(model.user_id == user_id, when(column)))))
    while True:  # soundtrack snapshots in batches (their entries cascade)
        batch = list(db.scalars(select(TimeMachineMixSnapshot.id).where(
            TimeMachineMixSnapshot.user_id == user_id, when(TimeMachineMixSnapshot.generated_at),
        ).limit(SNAPSHOT_BATCH)))  # fmt: skip
        if not batch:
            break
        step("soundtrack_snapshots", _count(db.execute(delete(TimeMachineMixSnapshot)
                                                       .where(TimeMachineMixSnapshot.id.in_(batch)))))  # fmt: skip
    step("soundtracks", _count(db.execute(delete(TimeMachineMix).where(
        TimeMachineMix.user_id == user_id, when(TimeMachineMix.created_at),
        ~select(TimeMachineMixSnapshot.id).where(TimeMachineMixSnapshot.mix_id == TimeMachineMix.id).exists(),
    ))))  # fmt: skip
    if before is not None:  # re-applied after a restore: the restored rollups match the restored history
        return counts
    # rollups (a cache of the listening history), year by year under the person's rollup lock
    bounds = db.execute(select(func.min(TimeMachineMonth.month), func.max(TimeMachineMonth.month))
                        .where(TimeMachineMonth.user_id == user_id)).one()  # fmt: skip
    day_bounds = db.execute(select(func.min(TimeMachineDay.day), func.max(TimeMachineDay.day))
                            .where(TimeMachineDay.user_id == user_id)).one()  # fmt: skip
    years = {d.year for d in (*bounds, *day_bounds) if d is not None}
    for year in range(min(years), max(years) + 1) if years else ():
        _lock(db, user_id)
        first, last = date(year, 1, 1), date(year, 12, 31)
        n = _count(db.execute(delete(TimeMachineMonth).where(TimeMachineMonth.user_id == user_id,
                                                             TimeMachineMonth.month.between(first, last))))  # fmt: skip
        n += _count(db.execute(delete(TimeMachineDay).where(TimeMachineDay.user_id == user_id,
                                                            TimeMachineDay.day.between(first, last))))  # fmt: skip
        step("rollups", n)
    _lock(db, user_id)
    db.execute(delete(TimeMachineMonth).where(TimeMachineMonth.user_id == user_id))
    db.execute(delete(TimeMachineDay).where(TimeMachineDay.user_id == user_id))
    db.execute(delete(TimeMachineDirty).where(TimeMachineDirty.user_id == user_id))
    step("state", _count(db.execute(delete(TimeMachineState).where(TimeMachineState.user_id == user_id))))
    images.on_user_deleted(db, user_id)  # files a failed upload may have left behind go too
    return counts


def request_delete(db: Session, user: User) -> TimeMachineJob:
    """``DELETE /timemachine/data``: record the deletion (Vault re-applies it after a restore) and start the
    ``delete_data`` job (or answer the one already running)."""
    from sonara.services import audit
    from sonara.services.vault import deletions

    job, created = jobs.create_or_get(db, "delete_data", user_id=user.id, job_key=f"delete_data:{user.id}",
                                      origin="user", actor_id=user.id, priority=50)  # fmt: skip
    if created:
        deletions.timemachine_data_deleted(db, user, actor_id=user.id)
        audit.record(db, "timemachine.data.delete", actor=user, target_type="user", target_id=user.id,
                     details={"job_id": str(job.id)})  # fmt: skip
    return job


def _delete_job(ctx: jobs.JobContext) -> dict[str, Any]:
    db, user = ctx.db, ctx.user
    for other in db.scalars(select(TimeMachineJob).where(
            TimeMachineJob.user_id == user.id, TimeMachineJob.id != ctx.job.id,
            TimeMachineJob.status.in_(registry.ACTIVE_JOB_STATUSES))):  # fmt: skip
        jobs.cancel(db, other)
    ctx.checkpoint(step="deleting", publish=True)
    counts = delete_all(db, user.id, checkpoint=lambda **progress: ctx.checkpoint(**progress))
    finished = _count(db.execute(delete(TimeMachineJob).where(
        TimeMachineJob.user_id == user.id, TimeMachineJob.id != ctx.job.id,
        TimeMachineJob.status.in_(("completed", "failed", "cancelled")))))  # fmt: skip
    return {"deleted": {**counts, "jobs": finished}}


jobs.register("delete_data", _delete_job)


# --- listening history deleted --------------------------------------------------------------------------------------


def history_deleted(db: Session, user_id: uuid.UUID, *, since: datetime | None = None) -> dict[str, int]:
    """Listening history of the person was deleted (all of it, or from ``since`` on): delete what Time Machine
    derived from it (see the module docstring). Call it in the deleting transaction, next to ``aggregates.forget``.
    Returns rows changed per kind."""
    counts: dict[str, int] = {}
    milestones = delete(TimeMachineMilestone).where(TimeMachineMilestone.user_id == user_id)
    if since is not None:
        milestones = milestones.where(TimeMachineMilestone.occurred_at >= since)
    counts["milestones"] = _count(db.execute(milestones))
    counts["forgotten"] = _count(db.execute(delete(TimeMachineForgotten).where(
        TimeMachineForgotten.user_id == user_id, TimeMachineForgotten.state != "dismissed")))  # fmt: skip
    counts["dismissed_cleared"] = _count(db.execute(update(TimeMachineForgotten).where(
        TimeMachineForgotten.user_id == user_id, TimeMachineForgotten.state == "dismissed",
    ).values(evidence={}, score=0, uncertain=False, uncertain_reason=None)
        .execution_options(synchronize_session=False)))  # fmt: skip
    counts["missing"] = _count(
        db.execute(delete(TimeMachineMissing).where(TimeMachineMissing.user_id == user_id))
    )
    counts["runs"] = _count(db.execute(delete(TimeMachineRun).where(TimeMachineRun.user_id == user_id)))
    counts["comparisons"] = _count(db.execute(delete(TimeMachineComparison)
                                              .where(TimeMachineComparison.user_id == user_id)))  # fmt: skip
    counts["eras"] = _count(db.execute(delete(TimeMachineEra).where(
        TimeMachineEra.user_id == user_id, TimeMachineEra.origin == "detected", TimeMachineEra.status == "proposed",
        TimeMachineEra.user_edited.is_(False))))  # fmt: skip
    counts["era_analyses"] = _count(db.execute(delete(TimeMachineEraAnalysis)
                                               .where(TimeMachineEraAnalysis.user_id == user_id)))  # fmt: skip
    if since is None:
        counts["era_signals_cleared"] = _count(db.execute(update(TimeMachineEra).where(
            TimeMachineEra.user_id == user_id).values(signals={}).execution_options(synchronize_session=False)))  # fmt: skip
    return counts
