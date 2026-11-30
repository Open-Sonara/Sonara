"""Recognition jobs: finding unidentified tracks, identifying them, and applying or reviewing the results.

Workflow for each unidentified track (see :mod:`sonara.services.recognition.base` for what counts):

1. use the file's Chromaprint fingerprint and checksum (computed now if the analysis runner hasn't yet),
2. ask Sonara's own fingerprint database, then AcoustID when the local answer isn't conclusive, then the
   recognition modules, then the optional paid services (AudD, ACRCloud; a short clip, within a daily limit)
   when that still isn't,
3. merge the candidates by recording, score them, and decide: a confident match with a clear lead over any
   different song is applied automatically (when allowed), anything plausible waits for review, the rest is
   recorded as not found and tried again in a month,
4. applying writes the identity as the track's ``recognition`` source (verified, so it outranks the file's
   own placeholder tags but never a locked field), re-categorizes the track, links the fingerprint to the
   recording and asks MusicBrainz enrichment for the full details.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import AudioFile, AudioFingerprint, DuplicateGroup, Track, TrackRecognition, User
from sonara.services import hooks, service_keys
from sonara.services.analysis import fingerprint as fp
from sonara.services.library.catalog import CatalogCache, prune_entities, resolve_and_apply, role_ids
from sonara.services.metadata import editor, history, sources
from sonara.services.recognition import store
from sonara.services.recognition.base import (
    Candidate,
    Provider,
    RecognitionError,
    RecognitionUnavailable,
    Sample,
    unidentified_condition,
    unidentified_reason,
)
from sonara.services.recognition.providers import AcoustIDProvider, LocalProvider
from sonara.services.recognition.remote import ACRCloudProvider, AudDProvider, listening, used_today

if TYPE_CHECKING:
    from sonara.services.settings import RecognitionSettings

logger = logging.getLogger(__name__)

SOURCE = "recognition"
FREE: list[Provider] = [LocalProvider(), AcoustIDProvider()]
PAID: list[Provider] = [AudDProvider(), ACRCloudProvider()]
PROVIDERS: list[Provider] = [*FREE, *PAID]
REVIEW_FLOOR = 0.5  # below this a candidate isn't worth showing
CLEAR_LEAD = 0.1  # how far ahead of a different song the best match must be to be applied automatically
RETRY_NO_MATCH = timedelta(days=30)
STATUSES = ("queued", "matched", "review", "no_match", "failed", "applied", "rejected")
_LOCK = "recognition:runner"
_PROBLEM = "recognition:last_problem"
_ALBUM_FIELDS = set(sources.ALBUM_GROUP) | {"track_number", "track_total", "disc_number", "disc_total"}


def settings(db: Session) -> RecognitionSettings:
    from sonara.services.settings import RecognitionSettings, get_group

    return get_group(db, "recognition", RecognitionSettings)


def last_problem() -> str | None:
    try:
        value = get_redis().get(_PROBLEM)
    except Exception:
        return None
    return value.decode() if isinstance(value, bytes) else (str(value) if value else None)


def _set_problem(message: str | None) -> None:
    try:
        if message:
            get_redis().set(_PROBLEM, message[:500], ex=7 * 86400)
        else:
            get_redis().delete(_PROBLEM)
    except Exception:
        logger.debug("could not record the recognition status", exc_info=True)


# --- queueing ---------------------------------------------------------------------------------------------------


def queue_unidentified(db: Session, *, limit: int = 1000, retry: bool = False) -> int:
    """Create jobs for unidentified tracks that have none (and with ``retry``, requeue unfinished ones)."""
    rows = db.execute(
        select(Track.id)
        .outerjoin(TrackRecognition, TrackRecognition.track_id == Track.id)
        .where(unidentified_condition(), TrackRecognition.id.is_(None))
        .order_by(Track.added_at.desc())
        .limit(limit)
    ).scalars().all()  # fmt: skip
    added = 0
    for track_id in rows:
        track = db.get(Track, track_id)
        reason = unidentified_reason(db, track) if track else None
        if reason is None:
            continue
        db.execute(insert(TrackRecognition).values(track_id=track_id, reason=reason).on_conflict_do_nothing())
        added += 1
        hooks.emit(db, "track.identification_requested", {"track_id": str(track_id), "reason": reason})
    if retry:
        result = db.execute(
            update(TrackRecognition)
            .where(TrackRecognition.status.in_(("no_match", "failed")))
            .values(status="queued", next_attempt_at=None, error=None, attempts=0, updated_at=utcnow())
        )
        added += int(result.rowcount or 0)  # type: ignore[attr-defined]
    db.flush()
    return added


def queue_tracks(db: Session, track_ids: list[uuid.UUID]) -> int:
    """Recognize these tracks (again) at the next run, whatever they look like."""
    found = list(db.scalars(select(Track).where(in_values(Track.id, track_ids))))
    for track in found:
        reason = unidentified_reason(db, track) or "requested"
        values = {"status": "queued", "reason": reason, "next_attempt_at": None, "error": None, "attempts": 0,
                  "updated_at": utcnow()}  # fmt: skip
        db.execute(insert(TrackRecognition).values(track_id=track.id, **values)
                   .on_conflict_do_update(index_elements=[TrackRecognition.track_id], set_=values))  # fmt: skip
        hooks.emit(db, "track.identification_requested", {"track_id": str(track.id), "reason": reason})
    db.flush()
    return len(found)


def due(db: Session, limit: int) -> list[uuid.UUID]:
    now = utcnow()
    return list(
        db.scalars(
            select(TrackRecognition.id)
            .where(or_(
                and_(TrackRecognition.status == "queued",
                     or_(TrackRecognition.next_attempt_at.is_(None), TrackRecognition.next_attempt_at <= now)),
                and_(TrackRecognition.status.in_(("no_match", "failed")), TrackRecognition.next_attempt_at <= now),
            ))
            .order_by(TrackRecognition.next_attempt_at.asc().nulls_first(), TrackRecognition.created_at)
            .limit(limit)
        )
    )  # fmt: skip


# --- identifying ------------------------------------------------------------------------------------------------


def sample_for(db: Session, track: Track) -> Sample:
    """What identifying the track needs. For a file in a remote library, ``path`` is a copy staged for the moment
    (``media.local_file``); call ``sample.close()`` when done. A remote file that can't be fetched now raises
    :class:`RecognitionUnavailable` (the job is tried again later)."""
    import contextlib

    from sonara.services.analysis import service as analysis
    from sonara.services.storage.media import MediaUnavailable

    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None or audio.status != "present":
        raise RecognitionError("The track's audio file is not available.")
    stack = contextlib.ExitStack()
    try:
        try:
            path = stack.enter_context(analysis.local_audio(db, audio, purpose="recognition"))
        except MediaUnavailable as exc:
            raise RecognitionUnavailable(exc.message) from exc
        row = db.get(AudioFingerprint, audio.id)
        fresh = row is not None and row.file_size == audio.size_bytes and row.file_mtime == audio.mtime
        if row is None or not fresh or row.status != "ok":
            if fp.fpcalc_binary() is None:
                raise RecognitionError("fpcalc (Chromaprint) is not installed, so audio can't be recognized.")
            row = analysis.fingerprint(db, audio, path=path)
        if row.status != "ok" or row.fingerprint is None:
            raise RecognitionError(row.error or "The file could not be fingerprinted.")
        if audio.content_hash is None:
            store.remember(db, audio, path, row.duration_s, fp.unpack(row.fingerprint))
    except BaseException:
        stack.close()
        raise
    return Sample(track_id=track.id, audio_file_id=audio.id, path=path, duration_s=float(row.duration_s or 0.0),
                  fingerprint=fp.unpack(row.fingerprint), content_hash=audio.content_hash,
                  cleanup=stack.close)  # fmt: skip


def merge_candidates(found: list[Candidate]) -> list[Candidate]:
    """One candidate per recording (or library track), keeping the best score and every provider that saw it."""
    merged: dict[str, Candidate] = {}
    for candidate in found:
        key = candidate.key
        current = merged.get(key)
        if current is None:
            candidate.providers = [candidate.provider]
            merged[key] = candidate
            continue
        if candidate.provider not in current.providers:
            current.providers.append(candidate.provider)
        if candidate.score > current.score or (candidate.track_id and not current.track_id):
            candidate.providers = current.providers
            candidate.score = max(candidate.score, current.score)
            merged[key] = candidate
    # A library track that is a known MusicBrainz recording absorbs that recording's remote candidate.
    return sorted(merged.values(), key=lambda c: (-c.score, -c.weight, c.title or ""))


def decide(candidates: list[Candidate], cfg: RecognitionSettings) -> str:
    if not candidates or candidates[0].score < REVIEW_FLOOR:
        return "no_match"
    best = candidates[0]
    rival = next((c for c in candidates[1:] if c.song != best.song), None)
    clear = rival is None or best.score - rival.score >= CLEAR_LEAD
    return "matched" if best.score >= cfg.auto_apply_score and clear else "review"


def recognize(db: Session, job: TrackRecognition, cfg: RecognitionSettings) -> TrackRecognition:
    """Identify one track (network calls may happen here) and apply the result when allowed."""
    track = db.get(Track, job.track_id)
    if track is None:
        raise NotFound("Track not found.")
    job.attempts += 1
    try:
        sample = sample_for(db, track)
    except RecognitionUnavailable as exc:  # a remote file that can't be fetched now: try again later
        job.status, job.error = "queued", str(exc)[:1000]
        job.next_attempt_at = utcnow() + timedelta(hours=min(24, 2 ** min(job.attempts, 5)))
        db.flush()
        return job
    except RecognitionError as exc:
        job.status, job.error = "failed", str(exc)[:1000]
        job.next_attempt_at = utcnow() + timedelta(days=min(30, 2 ** min(job.attempts, 5)))
        db.flush()
        hooks.emit(db, "track.identification_failed", {"track_id": str(track.id), "outcome": "failed",
                                                        "best_score": None, "providers": []})  # fmt: skip
        return job
    found: list[Candidate] = []
    used: list[str] = []
    errors: list[str] = []
    from sonara.services.recognition.modules import recognizers

    try:
        for provider in [*FREE, *recognizers(db), *PAID]:  # modules before the paid services
            if not provider.enabled(cfg):
                continue
            if provider.remote and any(c.score >= cfg.auto_apply_score for c in found):
                break  # the local answer is already conclusive
            try:
                found.extend(provider.identify(db, sample))
                used.append(provider.id)
            except RecognitionUnavailable as exc:
                job.status, job.error = "queued", str(exc)[:1000]
                job.next_attempt_at = utcnow() + timedelta(hours=min(24, 2 ** min(job.attempts, 5)))
                db.flush()
                return job
            except RecognitionError as exc:
                errors.append(f"{provider.name}: {exc}")
    finally:
        close = getattr(sample, "close", None)
        if close is not None:
            close()  # the staged copy of a remote file
    candidates = [c for c in merge_candidates(found) if c.score >= REVIEW_FLOOR * 0.8][:8]
    job.candidates = [c.to_json() for c in candidates]
    job.best_score = candidates[0].score if candidates else None
    job.providers = used
    job.error = "; ".join(errors)[:1000] or None
    outcome = decide(candidates, cfg)
    if outcome == "no_match" and errors and not used[1:]:
        job.status = "failed"  # a provider that should have been asked could not be
        job.next_attempt_at = utcnow() + timedelta(days=1)
    elif outcome == "no_match":
        job.status, job.next_attempt_at = "no_match", utcnow() + RETRY_NO_MATCH
    else:
        job.status, job.next_attempt_at = outcome, None
    job.attempts = 0 if job.status != "failed" else job.attempts
    db.flush()
    if job.status in ("failed", "no_match"):
        hooks.emit(db, "track.identification_failed", {"track_id": str(track.id), "outcome": job.status,
                                                        "best_score": _percent(job.best_score),
                                                        "providers": list(used)})  # fmt: skip
    if job.status == "matched" and cfg.auto_apply:
        apply(db, job, None, actor=None)
    return job


# --- applying ---------------------------------------------------------------------------------------------------


def _candidate(job: TrackRecognition, key: str | None) -> dict[str, Any]:
    if not job.candidates:
        raise Conflict("There is nothing to apply for this track.")
    if key is None:
        return dict(job.candidates[0])
    for candidate in job.candidates:
        if candidate.get("key") == key:
            return dict(candidate)
    raise ValidationFailed({"candidate": ["choose one of the suggested recordings"]})


def apply(db: Session, job: TrackRecognition, key: str | None, *, actor: User | None) -> TrackRecognition:
    """Write the chosen (or best) candidate's identity to the track."""
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.metadata import enrichment
    from sonara.worker import dispatch

    candidate = _candidate(job, key)
    track = db.get(Track, job.track_id)
    if track is None:
        raise NotFound("Track not found.")
    values = {k: v for k, v in dict(candidate.get("values") or {}).items() if v not in (None, "", [])}
    if track.album_id is not None and (track.field_sources or {}).get("album") not in (None, "filename"):
        values = {k: v for k, v in values.items() if k not in _ALBUM_FIELDS}  # keep the album the file names
    if not values:
        raise Conflict("This suggestion has no details to apply.")
    before = editor.track_snapshot(db, track)
    old_album = track.album_id
    old_artists = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))
    sources.save_source(db, track.id, SOURCE, values, verified=True)
    resolve_and_apply(db, track, cache=CatalogCache())
    db.flush()
    db.expire(track, ["album"])
    after = editor.track_snapshot(db, track)
    changed = [name for name in editor.TRACK_FIELDS if before[name] != after[name]]
    if changed:
        change_set = history.new_change_set(db, actor, action="recognize", entity_type="track", source=SOURCE,
                                            undoable=False, summary=f"Recognized “{track.title}”")  # fmt: skip
        locks = history.locked_fields(db, "track", track.id)
        for name in changed:
            history.record(db, change_set, "track", track.id, name, before[name], after[name],
                           old_locked=name in locks, new_locked=name in locks)  # fmt: skip
        history.finish(db, change_set)
    current = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))
    prune_entities(db, album_ids=[old_album] if old_album and old_album != track.album_id else [],
                   artist_ids=list(old_artists - current))  # fmt: skip
    recording = _uuid(candidate.get("recording_id"))
    job.status, job.applied_recording_id = "applied", recording
    job.decided_by_id, job.decided_at = (actor.id if actor else None), utcnow()
    job.next_attempt_at, job.error = None, None
    if recording is not None:
        audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
        store.link(db, audio.content_hash if audio else None, recording, float(candidate.get("score") or 0))
        if enrichment.config(db).musicbrainz:
            enrichment.request_refresh(db, [track.id])  # MusicBrainz fills album, genres and artwork by id
            dispatch.enqueue_after_commit(db, "metadata.enrich", queue="default")
    mark_dirty(db)
    db.flush()
    hooks.emit(db, "track.identified", {"track_id": str(track.id), "recording_id": str(recording) if recording else None,
                                        "score": _percent(candidate.get("score")), "providers": list(job.providers or []),
                                        "automatic": actor is None})  # fmt: skip
    if changed:
        hooks.emit(
            db, "track.metadata_updated", {"track_id": str(track.id), "source": SOURCE, "fields": changed}
        )
    return job


def _percent(score: Any) -> int | None:
    """A 0-1 match score as a whole percentage (what Flow conditions compare)."""
    try:
        return None if score is None else max(0, min(100, round(float(score) * 100)))
    except (TypeError, ValueError):
        return None


def reject(db: Session, job: TrackRecognition, *, actor: User) -> TrackRecognition:
    """None of the suggestions is right: keep the track as it is and don't try again automatically."""
    job.status, job.next_attempt_at = "rejected", None
    job.decided_by_id, job.decided_at = actor.id, utcnow()
    db.flush()
    return job


def approve(db: Session, ids: list[uuid.UUID], *, actor: User) -> dict[str, Any]:
    """Apply the best suggestion of each job (bulk approval)."""
    applied = 0
    found = list(
        db.scalars(select(TrackRecognition).where(in_values(TrackRecognition.id, ids)).with_for_update())
    )
    known = {j.id for j in found}
    skipped: list[uuid.UUID] = [i for i in ids if i not in known]
    for job in found:
        if job.status not in ("matched", "review") or not job.candidates:
            skipped.append(job.id)
            continue
        try:
            with db.begin_nested():
                apply(db, job, None, actor=actor)
            applied += 1
        except (Conflict, ValidationFailed):
            skipped.append(job.id)
    return {"applied": applied, "skipped": len(skipped), "skipped_ids": [str(i) for i in skipped]}


def remove(db: Session, job: TrackRecognition) -> None:
    """Forget a job (it comes back only if the track is still unidentified, or when queued by hand)."""
    db.delete(job)
    db.flush()


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


# --- reading ----------------------------------------------------------------------------------------------------


def get_job(db: Session, job_id: uuid.UUID) -> TrackRecognition:
    job = db.get(TrackRecognition, job_id)
    if job is None:
        raise NotFound("Recognition job not found.")
    return job


def list_jobs(
    db: Session, *, status: str | None, limit: int, offset: int
) -> tuple[list[TrackRecognition], int]:
    base = select(TrackRecognition)
    if status == "needs_review":
        base = base.where(TrackRecognition.status.in_(("matched", "review")))
    elif status:
        base = base.where(TrackRecognition.status == status)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    order = (TrackRecognition.best_score.desc().nulls_last(), TrackRecognition.updated_at.desc())
    return list(db.scalars(base.order_by(*order).limit(limit).offset(offset))), int(total)


def summary(db: Session) -> dict[str, Any]:
    by_status = dict(
        db.execute(select(TrackRecognition.status, func.count()).group_by(TrackRecognition.status)).all()
    )
    unidentified = db.scalar(select(func.count()).select_from(Track).where(unidentified_condition())) or 0
    duplicates = db.scalar(
        select(func.count()).select_from(DuplicateGroup).where(DuplicateGroup.status == "open", DuplicateGroup.tier <= 3)
    ) or 0  # fmt: skip
    counts = {status: int(by_status.get(status, 0)) for status in STATUSES}
    cfg = settings(db)
    return {
        "enabled": cfg.enabled,
        "unidentified": int(unidentified),
        "jobs": counts,
        "needs_review": counts["matched"] + counts["review"],
        "potential_duplicates": int(duplicates),
        "fingerprints": store.counts(db),
        "fpcalc_available": fp.fpcalc_binary() is not None,
        "acoustid_configured": bool(service_keys.get("acoustid_api_key")),
        "services": [
            {"id": p.id, "name": p.name, "configured": p.configured(), "enabled": p.enabled(cfg)}
            for p in (AudDProvider(), ACRCloudProvider())
        ],
        "paid_used_today": used_today(),
        "paid_daily_limit": cfg.paid_daily_limit,
        "microphone": listening(db),
        "problem": last_problem(),
    }


# --- background runner ------------------------------------------------------------------------------------------


def run_pending(*, max_tracks: int = 200, budget_s: float = 540.0) -> dict[str, int]:
    from sonara.services import notifications

    redis = get_redis()
    if not redis.set(_LOCK, "1", nx=True, ex=int(budget_s) + 120):
        return {"skipped": 1}
    session_factory = get_sessionmaker()
    started = time.monotonic()
    result: dict[str, int] = {}
    try:
        with session_factory() as db:
            cfg = settings(db)
            if not cfg.enabled:
                return {"disabled": 1}
            if cfg.auto_queue:
                result["queued"] = queue_unidentified(db)
            db.commit()
            ids = due(db, max_tracks)
        problems: list[str] = []
        for job_id in ids:
            if time.monotonic() - started > budget_s:
                break
            with session_factory() as db:
                job = db.get(TrackRecognition, job_id, with_for_update={"skip_locked": True})
                if job is None:
                    continue
                track = db.get(Track, job.track_id)
                if job.reason != "requested" and track is not None and unidentified_reason(db, track) is None:
                    db.delete(job)  # identified meanwhile (tags fixed, MusicBrainz match…)
                    db.commit()
                    continue
                try:
                    recognize(db, job, cfg)
                    db.commit()
                    result[job.status] = result.get(job.status, 0) + 1
                    if job.status in ("failed", "queued") and job.error:
                        problems.append(job.error)
                except Exception:
                    logger.exception("recognition failed", extra={"recognition_id": str(job_id)})
                    db.rollback()
                    result["error"] = result.get("error", 0) + 1
        _set_problem(problems[-1] if problems else None)
        applied, waiting = result.get("applied", 0), result.get("review", 0) + result.get("matched", 0)
        if applied or waiting:
            body = ", ".join(filter(None, [f"{applied} identified automatically" if applied else "",
                                           f"{waiting} waiting for review" if waiting else ""]))  # fmt: skip
            with session_factory() as db:
                notifications.notify_permission(db, "metadata.edit", "library", "Unidentified music recognized",
                                                body + ".", data={"kind": "recognition"}, group_key="recognition")  # fmt: skip
                db.commit()
    finally:
        redis.delete(_LOCK)
    if result:
        logger.info("recognition run finished", extra=result)
    return result
