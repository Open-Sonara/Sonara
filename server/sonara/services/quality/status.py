"""``recording_quality_status``: one row per recording (track) with its assessed asset, effective profile, tier,
compliance, dimensions and the per-recording flags (accepted permanently, pinned mastering, monitoring,
upgrade available). QP keeps it current (:func:`refresh`, a batched ``classify`` job and ``dirty`` marking); other
areas read it and set their own flags through :func:`ensure`:

* QU sets ``monitoring`` ("off"/"manual"/"auto"), ``pinned_mastering`` and ``upgrade_available``;
* QP sets everything else.

The foundation implements :func:`ensure`, :func:`get`, :func:`mark_dirty` and :func:`mark_all_dirty`. Rows exist only
for recordings Quality has looked at: :func:`mark_dirty` touches existing rows; QP's refresher also assesses
recordings without a row when a profile applies to them.
"""

from __future__ import annotations

import contextlib
import uuid
from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, func, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import QualityJob, RecordingQualityStatus
from sonara.services.quality import events, history, jobs
from sonara.services.quality.base import NotSupported
from sonara.services.quality.base import settings as quality_settings
from sonara.services.quality.types import EffectiveProfile, Evaluation, FileFacts

if TYPE_CHECKING:
    from sonara.models import User


def get(db: Session, track_id: uuid.UUID) -> RecordingQualityStatus | None:
    """The recording's status row, if any."""
    return db.get(RecordingQualityStatus, track_id)


def ensure(db: Session, track_id: uuid.UUID) -> RecordingQualityStatus:
    """The recording's status row, created (dirty, ``not_assessable``) when missing. Safe under concurrency."""
    db.execute(
        insert(RecordingQualityStatus).values(track_id=track_id, dimensions={}).on_conflict_do_nothing()
    )
    row = db.get(RecordingQualityStatus, track_id)
    assert row is not None
    return row


def mark_dirty(db: Session, track_ids: Iterable[uuid.UUID]) -> int:
    """Mark recordings for re-assessment (their files, analysis, integrity or flags changed). Existing rows only;
    returns how many were marked."""
    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return 0
    result = db.execute(update(RecordingQualityStatus).where(RecordingQualityStatus.track_id.in_(ids),
                                                             RecordingQualityStatus.dirty.is_(False))
                        .values(dirty=True))  # fmt: skip
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def mark_all_dirty(db: Session, *, profile_id: uuid.UUID | None = None) -> int:
    """Mark every row (or every row assessed with ``profile_id``) dirty: a profile, an assignment or the server
    default changed."""
    stmt = update(RecordingQualityStatus).where(RecordingQualityStatus.dirty.is_(False))
    if profile_id is not None:
        stmt = stmt.where(RecordingQualityStatus.profile_id == profile_id)
    return int(db.execute(stmt.values(dirty=True)).rowcount or 0)  # type: ignore[attr-defined]


# --- assessing -----------------------------------------------------------------------------------------------------

CLASSIFY_KEY = "quality:classify"
BATCH = 200
HISTORY_EACH = (
    20  # up to this many changes per refresh get their own history entry; more get one summary entry
)
EVENTS_EACH = 20  # likewise for quality.profile_violation
_MEETS = ("preferred", "acceptable", "temporary")


def schedule(db: Session, user: User | None = None) -> None:
    """Start the batched ``classify`` job (one at a time, job key ``quality:classify``) after a profile or an
    assignment changed."""
    from sonara.services.quality import jobs

    jobs.create(db, "classify", user=user, job_key=CLASSIFY_KEY)


def _present_files(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    from sonara.models import AudioFile

    out: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for start in range(0, len(track_ids), 500):
        for file_id, track_id in db.execute(select(AudioFile.id, AudioFile.track_id).where(
                AudioFile.track_id.in_(track_ids[start : start + 500]), AudioFile.status == "present")
                .order_by(AudioFile.created_at, AudioFile.id)):  # fmt: skip
            if track_id is not None:
                out[track_id].append(file_id)
    return out


def assess(db: Session, track_ids: list[uuid.UUID], profiles_by_track: dict[uuid.UUID, EffectiveProfile]
           ) -> dict[uuid.UUID, tuple[FileFacts | None, Evaluation]]:  # fmt: skip
    """The best present asset of each recording and its evaluation under the given profile (pure over the facts;
    nothing is stored)."""
    from sonara.services.quality import facts as quality_facts
    from sonara.services.quality import tiers

    files = _present_files(db, track_ids)
    known = quality_facts.for_files(db, [f for ids in files.values() for f in ids])
    out: dict[uuid.UUID, tuple[FileFacts | None, Evaluation]] = {}
    for track_id in track_ids:
        profile = profiles_by_track.get(track_id) or EffectiveProfile.none()
        found = tiers.best([known[f] for f in files.get(track_id, []) if f in known], profile)
        if found is None:
            out[track_id] = (None, tiers.evaluate(FileFacts(track_id=track_id, status="missing"), profile))
        else:
            out[track_id] = found
    return out


def primaries(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """One ranking (QM30): the present file each recording should play when its effective shared profile decides
    (``tiers.best``), for recordings with several present files and no present pin. Recordings no profile governs
    keep ``catalog.refresh_availability``'s own order, so without Quality nothing changes (one indexed lookup)."""
    from sonara.models import AudioFile, QualityProfileAssignment, Track
    from sonara.services.quality import profiles

    ids = list(dict.fromkeys(track_ids))
    if not ids or not db.scalar(select(QualityProfileAssignment.id).where(
            QualityProfileAssignment.target_kind != "collection").limit(1)):  # fmt: skip
        return {}
    pinned = select(AudioFile.id).where(
        AudioFile.id == Track.preferred_audio_file_id, AudioFile.status == "present"
    )
    several = (select(AudioFile.track_id).where(AudioFile.track_id.in_(ids), AudioFile.status == "present")
               .group_by(AudioFile.track_id).having(func.count() > 1))  # fmt: skip
    candidates = list(db.scalars(select(Track.id).where(Track.id.in_(several), ~pinned.exists())))
    if not candidates:
        return {}
    governed = {t: p for t, p in profiles.effective(db, candidates).items() if p.profile_id is not None}
    if not governed:
        return {}
    return {track_id: facts.audio_file_id for track_id, (facts, _) in assess(db, list(governed), governed).items()
            if facts is not None and facts.audio_file_id is not None}  # fmt: skip


def _row_values(evaluation: Evaluation, facts: FileFacts | None, profile: EffectiveProfile) -> dict[str, Any]:
    tier, desired = evaluation.tier, evaluation.desired
    return {
        "assessed_audio_file_id": facts.audio_file_id if facts is not None else None,
        "profile_id": profile.profile_id,
        "profile_source": profile.source,
        "profile_version": profile.version,
        "tier_key": tier.key if tier else None,
        "tier_rank": tier.rank if tier else None,
        "tier_kind": tier.kind if tier else None,
        "desired_tier_rank": desired.rank if desired else None,
        "compliance": evaluation.compliance,
        "dimensions": evaluation.dimensions_json(),
        "temporary": evaluation.compliance == "temporary",
        "dirty": False,
        "assessed_at": utcnow(),
        "analysis_version": str(facts.analysis_version)
        if facts is not None and facts.analysis_version
        else None,
    }


def refresh(db: Session, track_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """Re-assess recordings now (effective profile, best present asset, ``tiers.evaluate``), clear ``dirty`` and
    return the ids whose tier or compliance changed (emitting ``quality.status_changed`` once, history
    ``classified``, and ``quality.profile_violation`` when compliance becomes ``below_minimum`` /
    ``quality.target_achieved`` when the desired tier is reached; ``quality.fallback_available`` is QU's, from
    candidates). A row is created for every recording given (``no_profile`` when nothing applies)."""
    from sonara.models import Track
    from sonara.services.quality import profiles

    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return []
    ids = list(db.scalars(select(Track.id).where(Track.id.in_(ids))))  # deleted meanwhile: skipped
    if not ids:
        return []
    effective = profiles.effective(db, ids)
    results = assess(db, ids, effective)
    rows = {r.track_id: r for r in db.scalars(select(RecordingQualityStatus).where(
        RecordingQualityStatus.track_id.in_(ids)).with_for_update(skip_locked=True))}  # fmt: skip
    missing = [i for i in ids if i not in rows]
    if missing:
        db.execute(insert(RecordingQualityStatus).values([{"track_id": i, "dimensions": {}} for i in missing])
                   .on_conflict_do_nothing())  # fmt: skip
        rows.update({r.track_id: r for r in db.scalars(select(RecordingQualityStatus).where(
            RecordingQualityStatus.track_id.in_(missing)).with_for_update(skip_locked=True))})  # fmt: skip
    changed: list[uuid.UUID] = []
    classified: list[tuple[uuid.UUID, dict[str, Any], dict[str, Any]]] = []
    violations: list[tuple[uuid.UUID, RecordingQualityStatus, str | None]] = []
    achieved: list[RecordingQualityStatus] = []
    for track_id in ids:
        row = rows.get(track_id)
        if row is None:  # another refresher holds it
            continue
        facts, evaluation = results[track_id]
        profile = effective[track_id]
        before = {"tier_key": row.tier_key, "compliance": row.compliance}
        same_profile = (row.assessed_at is not None and row.profile_id == profile.profile_id
                        and row.profile_version == profile.version)  # fmt: skip
        was_below_desired = row.tier_rank is None or row.desired_tier_rank is None \
            or row.tier_rank > row.desired_tier_rank  # fmt: skip
        previous = row.compliance if row.assessed_at is not None else None
        for key, value in _row_values(evaluation, facts, profile).items():
            setattr(row, key, value)
        after = {"tier_key": row.tier_key, "compliance": row.compliance}
        if before != after or previous is None:
            changed.append(track_id)
            classified.append((track_id, before if previous is not None else {}, after))
        if same_profile and previous in _MEETS and row.compliance == "below_minimum":
            violations.append((track_id, row, previous))
        if (same_profile and was_below_desired and row.compliance in _MEETS and row.tier_rank is not None
                and row.desired_tier_rank is not None and row.tier_rank <= row.desired_tier_rank):  # fmt: skip
            achieved.append(row)
    db.flush()
    _record(db, classified)
    _violations(db, violations)
    for row in achieved:
        _achieved(db, row)
    if changed:
        from sonara.services.discovery import smart

        events.status_changed(db, changed)
        smart.mark_dirty(db)  # the quality fields of smart playlists
    return changed


def _record(db: Session, classified: list[tuple[uuid.UUID, dict[str, Any], dict[str, Any]]]) -> None:
    if not classified:
        return
    if len(classified) <= HISTORY_EACH:
        for track_id, before, after in classified:
            history.record(db, "classified", track=track_id, before=before or None, after=after)
        return
    counts: dict[str, int] = defaultdict(int)
    for _, _, after in classified:
        counts[str(after["compliance"])] += 1
    history.record(db, "classified", count=len(classified),
                   details={"track_ids": [str(t) for t, _, _ in classified[: events.MAX_IDS]],
                            "compliance": dict(counts)})  # fmt: skip


def _violations(db: Session, found: list[tuple[uuid.UUID, RecordingQualityStatus, str | None]]) -> None:
    if not found:
        return
    if len(found) <= EVENTS_EACH:
        for track_id, row, previous in found:
            events.emit(db, "quality.profile_violation", {
                "track_id": track_id, "profile_id": row.profile_id, "compliance": row.compliance,
                "previous_compliance": previous, "tier_key": row.tier_key, "count": 1, "track_ids": [track_id]})  # fmt: skip
        return
    profile_ids = {row.profile_id for _, row, _ in found}
    events.emit(db, "quality.profile_violation", {
        "track_id": None, "profile_id": profile_ids.pop() if len(profile_ids) == 1 else None,
        "compliance": "below_minimum", "previous_compliance": None, "tier_key": None, "count": len(found),
        "track_ids": [t for t, _, _ in found][: events.MAX_IDS]})  # fmt: skip


def _achieved(db: Session, row: RecordingQualityStatus) -> None:
    from sonara.services.quality import watch

    events.emit(db, "quality.target_achieved", {"track_id": row.track_id, "profile_id": row.profile_id,
                                                "tier_key": row.tier_key,
                                                "audio_file_id": row.assessed_audio_file_id})  # fmt: skip
    entry = watch.active_for(db, row.track_id)
    if entry is not None:
        # the watchlist may not be built on this server: QU's monitor checks the status row itself then
        with contextlib.suppress(NotSupported):
            watch.stop(db, entry, "target_achieved", status="satisfied")


def _governed_without_row(db: Session, limit: int) -> list[uuid.UUID]:
    """Recordings an assignment may govern that have no status row yet."""
    from sonara.models import QualityProfileAssignment
    from sonara.services.quality import assign

    targets: list[tuple[str, uuid.UUID | None]] = [(kind, target) for kind, target in db.execute(select(
        QualityProfileAssignment.target_kind, QualityProfileAssignment.target_id).where(
        QualityProfileAssignment.target_kind != "collection"))]  # fmt: skip
    if not targets:
        return []
    if any(kind == "server" for kind, _ in targets):
        targets = [("server", None)]
    out: list[uuid.UUID] = []
    for kind, target in targets:
        query = assign.governed(db, kind, target)
        if query is None:
            continue
        sub = query.subquery()
        column = next(iter(sub.c))
        out.extend(db.scalars(select(column).where(~exists().where(RecordingQualityStatus.track_id == column),
                                                   column.notin_(out) if out else true())
                              .limit(limit - len(out))))  # fmt: skip
        if len(out) >= limit:
            break
    return list(dict.fromkeys(out))[:limit]


def refresh_dirty(db: Session, *, limit: int = 500) -> int:
    """Re-assess up to ``limit`` dirty recordings (the ``classify`` job and ``quality.reconcile`` call it), then
    recordings a profile governs that have no status row yet. Returns how many were assessed."""
    ids = list(db.scalars(select(RecordingQualityStatus.track_id).where(RecordingQualityStatus.dirty.is_(True))
                          .order_by(RecordingQualityStatus.updated_at, RecordingQualityStatus.track_id).limit(limit)))  # fmt: skip
    if len(ids) < limit:
        ids.extend(_governed_without_row(db, limit - len(ids)))
    if not ids:
        return 0
    refresh(db, ids)
    return len(ids)


def remaining(db: Session) -> int:
    """About how many recordings still wait for an assessment (dirty rows; governed recordings without a row are
    counted only when the server default applies, as every recording then)."""
    from sonara.models import QualityProfileAssignment, Track

    dirty = int(db.scalar(select(func.count()).select_from(RecordingQualityStatus)
                          .where(RecordingQualityStatus.dirty.is_(True))) or 0)  # fmt: skip
    if db.scalar(select(QualityProfileAssignment.id).where(QualityProfileAssignment.target_kind == "server")):
        dirty += int(db.scalar(select(func.count()).select_from(Track).where(
            ~exists().where(RecordingQualityStatus.track_id == Track.id))) or 0)  # fmt: skip
    return dirty


@jobs.handler("classify")
def _classify(db: Session, job: QualityJob) -> dict[str, Any]:
    """The batched refresher: assess dirty and unassessed recordings, :data:`BATCH` at a time, committing each batch
    (a heartbeat), until none is left. Stops when paused or cancelled."""
    total = max(1, remaining(db))
    done = int((job.result or {}).get("assessed") or 0)
    guard = total // BATCH + 50  # never loops forever, even if rows keep turning dirty
    while guard > 0:
        guard -= 1
        count = refresh_dirty(db, limit=BATCH)
        if count == 0:
            break
        done += count
        jobs.set_progress(db, job, min(0.99, done / max(total, done + 1)), assessed=done)
        if not jobs.heartbeat(db, job):  # paused or cancelled: jobs.run records which
            break
    return {"assessed": done}


# --- reading and decisions -----------------------------------------------------------------------------------------


def _tier_json(settings: dict[str, Any], key: str | None) -> dict[str, Any] | None:
    for rank, tier in enumerate(settings.get("tiers") or []):
        if tier.get("key") == key:
            return {"key": key, "label": tier.get("label"), "kind": tier.get("kind"), "rank": rank}
    return None


def _match_json(match: Any) -> dict[str, Any] | None:
    if match is None:
        return None
    return {"key": match.key, "label": match.label, "kind": match.kind, "rank": match.rank}


def _profile_json(profile: EffectiveProfile, row: Any = None) -> dict[str, Any] | None:
    if profile.profile_id is None:
        return None
    return {"id": profile.profile_id, "name": profile.name, "version": profile.version, "source": profile.source,
            "shared": profile.shared, "limited": list(profile.limited),
            "official_key": getattr(row, "official_key", None), "scope": getattr(row, "scope", None)}  # fmt: skip


def _evaluation_json(evaluation: Evaluation) -> dict[str, Any]:
    return {"tier": _match_json(evaluation.tier), "desired": _match_json(evaluation.desired),
            "compliance": evaluation.compliance, "assessable": evaluation.assessable,
            "reasons": list(evaluation.reasons),
            "dimensions": [{"key": d.key, **d.to_json()} for d in evaluation.dimensions]}  # fmt: skip


def _approval(db: Session, track_id: uuid.UUID, audio_file_id: uuid.UUID | None) -> dict[str, Any] | None:
    from sonara.models import QualityHistory

    if audio_file_id is None:
        return None
    entry = db.scalar(select(QualityHistory).where(QualityHistory.track_id == track_id,
                                                   QualityHistory.action == "fallback_approved",
                                                   QualityHistory.audio_file_id == audio_file_id)
                      .order_by(QualityHistory.created_at.desc()).limit(1))  # fmt: skip
    if entry is None:
        return None
    return {"at": entry.created_at, "by_id": entry.actor_id}


def view(db: Session, user: User, track_id: uuid.UUID) -> dict[str, Any]:
    """``GET /tracks/{id}/quality``: the status row (assessed asset, tier, desired tier, compliance, dimensions with
    reasons and provenance, flags) and the effective profile with its source, for display (the person's own profile
    when they have one)."""
    from sonara.models import QualityProfile, Track
    from sonara.services.quality import profiles, tiers

    if db.get(Track, track_id) is None:
        raise NotFound("Track not found.")
    shared = profiles.effective(db, [track_id])[track_id]
    row = get(db, track_id)
    if (row is not None and row.dirty) or (row is None and shared.profile_id is not None):
        refresh(db, [track_id])
        row = get(db, track_id)
    facts, evaluation = assess(db, [track_id], {track_id: shared})[track_id]
    shared_row = db.get(QualityProfile, shared.profile_id) if shared.profile_id else None
    own = profiles.personal(db, user)
    personal: dict[str, Any] | None = None
    if own is not None and own.id != shared.profile_id:
        mine = profiles.as_effective(own, "personal", shared=False,
                                     allowed=quality_settings(db).replace_without_backup_allowed)  # fmt: skip
        my_facts, my_eval = assess(db, [track_id], {track_id: mine})[track_id]
        personal = {"profile": _profile_json(mine, own), **_evaluation_json(my_eval),
                    "audio_file_id": my_facts.audio_file_id if my_facts else None}  # fmt: skip
    mode = tiers.fallback_mode(shared.settings) if shared.profile_id else None
    assessed = row.assessed_audio_file_id if row is not None else None
    approval = _approval(db, track_id, assessed)
    compliance = row.compliance if row is not None else evaluation.compliance
    needs_approval = mode == "ask" and compliance == "temporary" and approval is None
    manager = user.has_permission("quality.manage")
    accepted = bool(row is not None and row.accepted_permanently)
    return {
        "track_id": track_id,
        "profile": _profile_json(shared, shared_row),
        "status": {
            "assessed_audio_file_id": assessed,
            "assessed_file": facts.summary() if facts is not None else None,
            "compliance": compliance,
            "temporary": compliance == "temporary",
            "accepted_permanently": accepted,
            "accepted_at": row.accepted_at if row is not None else None,
            "accepted_by_id": row.accepted_by_id if row is not None else None,
            "monitoring": row.monitoring if row is not None else "off",
            "upgrade_available": bool(row is not None and row.upgrade_available),
            "pinned_mastering": row.pinned_mastering if row is not None else None,
            "assessed_at": row.assessed_at if row is not None else None,
            "dirty": bool(row is not None and row.dirty),
        },
        **_evaluation_json(evaluation),
        "fallback_mode": mode,
        "needs_approval": needs_approval,
        "approval": approval,
        "personal": personal,
        "actions": {
            "accept": manager and not accepted and compliance in ("acceptable", "temporary", "below_minimum"),
            "undo_accept": manager and accepted,
            "approve": manager and needs_approval,
            "assign": manager,
        },
    }


def _need_manager(user: User) -> None:
    if not user.has_permission("quality.manage"):
        raise Forbidden("Only quality managers can decide about the assets everyone shares.",
                        details={"missing": ["quality.manage"]})  # fmt: skip


def _current(db: Session, track_id: uuid.UUID) -> RecordingQualityStatus:
    from sonara.models import Track

    if db.get(Track, track_id) is None:
        raise NotFound("Track not found.")
    row = get(db, track_id)
    if row is None or row.dirty:
        refresh(db, [track_id])
        row = get(db, track_id)
    assert row is not None
    return row


def accept_permanently(
    db: Session, user: User, track_id: uuid.UUID, *, accepted: bool = True
) -> RecordingQualityStatus:
    """Accept the current (fallback) asset permanently: no more monitoring for a better one; history
    ``fallback_accepted``; ``quality.fallback_accepted``. ``accepted`` false undoes it. Needs ``quality.manage``
    (it changes what Sonara looks for on everyone's behalf)."""
    from sonara.services.quality import watch

    _need_manager(user)
    row = _current(db, track_id)
    if not accepted:
        if row.accepted_permanently:
            row.accepted_permanently, row.accepted_by_id, row.accepted_at = False, None, None
            db.flush()
            history.record(db, "fallback_accepted", track=track_id, audio_file_id=row.assessed_audio_file_id,
                           actor=user, before={"accepted_permanently": True},
                           after={"accepted_permanently": False})  # fmt: skip
            events.status_changed(db, [track_id])
        return row
    if row.compliance not in ("acceptable", "temporary", "below_minimum"):
        message = ("It already meets the profile's preferred tier." if row.compliance == "preferred"
                   else "There's no fallback asset to accept.")  # fmt: skip
        raise Conflict(message, details={"reason": "nothing_to_accept", "compliance": row.compliance})
    if row.accepted_permanently:
        return row
    row.accepted_permanently, row.accepted_by_id, row.accepted_at = True, user.id, utcnow()
    db.flush()
    entry = watch.active_for(db, track_id)
    if entry is not None:
        with contextlib.suppress(NotSupported):  # the watchlist may not be built on this server
            watch.stop(db, entry, "accepted_permanently")
    history.record(db, "fallback_accepted", track=track_id, audio_file_id=row.assessed_audio_file_id, actor=user,
                   before={"accepted_permanently": False}, after={"accepted_permanently": True},
                   details={"tier_key": row.tier_key, "compliance": row.compliance, "permanent": True})  # fmt: skip
    events.emit(db, "quality.fallback_accepted", {"track_id": track_id, "audio_file_id": row.assessed_audio_file_id,
                                                  "tier_key": row.tier_key, "permanent": True})  # fmt: skip
    events.status_changed(db, [track_id])
    return row


def approve_temporary(db: Session, user: User, track_id: uuid.UUID) -> RecordingQualityStatus:
    """Approve a temporary fallback (ask-before-fallback mode): it stays temporary and monitored; history
    ``fallback_approved``. Needs ``quality.manage``."""
    _need_manager(user)
    row = _current(db, track_id)
    if row.compliance != "temporary":
        raise Conflict("Only a temporary fallback can be approved.",
                       details={"reason": "not_temporary", "compliance": row.compliance})  # fmt: skip
    if _approval(db, track_id, row.assessed_audio_file_id) is not None:
        return row
    history.record(db, "fallback_approved", track=track_id, audio_file_id=row.assessed_audio_file_id, actor=user,
                   details={"tier_key": row.tier_key, "permanent": False})  # fmt: skip
    events.emit(db, "quality.fallback_accepted", {"track_id": track_id, "audio_file_id": row.assessed_audio_file_id,
                                                  "tier_key": row.tier_key, "permanent": False})  # fmt: skip
    events.status_changed(db, [track_id])
    return row


__all__ = ["accept_permanently", "approve_temporary", "assess", "ensure", "get", "mark_all_dirty", "mark_dirty",
           "primaries", "refresh", "refresh_dirty", "remaining", "schedule", "view"]  # fmt: skip
