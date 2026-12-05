"""QL: rollback and restoration (§52.23) as a ``rollback`` job (job key ``base.track_key(track_id)``): copy the
retired asset back from its backup, flip statuses (the replacement stays an asset unless the person asks to retire
it), restore the preferred pin, refresh variants (QS), history ``rollback_completed``/``rollback_failed`` and
``quality.rollback_completed``. A retired asset whose backup is unreachable is reported as such (never guessed).

Steps: ``validating`` → ``restoring`` (the backup's checksum is verified, then ``assets.restore`` copies it back and
checks the copy against the original file's SHA-256) → ``switching`` (``assets.promote`` with reason "rollback";
with ``retire_current`` the replacement is backed up and retired like an upgrade retires, or kept when no backup
location is configured) → ``refreshing`` (QS ``variants.on_promotion``; QA's verification at
``quality.verification.restore`` when built: recorded, never a reason to refuse the original bytes back) →
``finishing``. A previous asset that is still in the library (keep both) is simply made preferred again. Outages wait
(``storage``); a damaged backup fails the rollback and the current file stays.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import AudioBackup, AudioFile, LibraryRoot, QualityHistory, QualityJob, Track, User
from sonara.services.quality import assets, backups, events, history, jobs
from sonara.services.quality.base import NotSupported, QualityConflict, settings, track_key

logger = logging.getLogger("sonara.quality.rollback")

RETRY_STORAGE = timedelta(minutes=15)


class _Wait(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _last_replaced(db: Session, track: Track) -> tuple[AudioFile | None, AudioBackup | None]:
    """The asset the track's last replacement took over from: the newest restorable backup of a retired asset, else
    the previous asset of the last ``asset_replaced`` entry that is still in the library (keep both)."""
    backup = db.scalar(select(AudioBackup).join(AudioFile, AudioFile.id == AudioBackup.audio_file_id).where(
        AudioBackup.track_id == track.id, AudioBackup.state.in_(backups.RESTORABLE_STATES),
        AudioFile.status == "retired").order_by(AudioBackup.created_at.desc()).limit(1))  # fmt: skip
    if backup is not None:
        return db.get(AudioFile, backup.audio_file_id), backup
    entry = db.scalar(select(QualityHistory).where(QualityHistory.track_id == track.id,
                                                   QualityHistory.action == "asset_replaced")
                      .order_by(QualityHistory.created_at.desc()).limit(1))  # fmt: skip
    previous = _uuid((entry.details or {}).get("previous_audio_file_id")) if entry is not None else None
    audio = db.get(AudioFile, previous) if previous else None
    if audio is not None and audio.track_id == track.id and audio.status in ("present", "retired"):
        return audio, backups.restorable(db, audio.id) if audio.status == "retired" else None
    return None, None


def _resolve(db: Session, *, track_id: uuid.UUID | None, backup_id: uuid.UUID | None,
             audio_file_id: uuid.UUID | None) -> tuple[Track, AudioFile, AudioBackup | None]:  # fmt: skip
    backup: AudioBackup | None = None
    audio: AudioFile | None = None
    if backup_id is not None:
        backup = db.get(AudioBackup, backup_id)
        if backup is None:
            raise NotFound("Backup not found.")
        audio = db.get(AudioFile, backup.audio_file_id) if backup.audio_file_id else None
        if audio is None:
            raise QualityConflict("The file this backup belongs to was removed from the library.",
                                  details={"reason": "gone"})  # fmt: skip
        if backup.state not in backups.RESTORABLE_STATES and audio.status == "retired":
            raise QualityConflict(
                "This backup can't restore anything.",
                details={"reason": "backup_unusable", "state": backup.state},
            )
    elif audio_file_id is not None:
        audio = db.get(AudioFile, audio_file_id)
        if audio is None:
            raise NotFound("Audio file not found.")
        if audio.status == "retired":
            backup = backups.restorable(db, audio.id)
    if audio is not None:
        if audio.track_id is None or (track_id is not None and audio.track_id != track_id):
            raise QualityConflict(
                "That file isn't an asset of this recording.", details={"reason": "other_track"}
            )
        track = db.get(Track, audio.track_id)
    else:
        track = db.get(Track, track_id) if track_id else None
        if track is None:
            raise NotFound("Track not found.")
        audio, backup = _last_replaced(db, track)
        if audio is None:
            raise QualityConflict("This recording has no previous file to restore.",
                                  details={"reason": "nothing_to_restore"})  # fmt: skip
    if track is None:
        raise NotFound("Track not found.")
    return track, audio, backup


def preview(db: Session, user: User, *, track_id: uuid.UUID | None = None, backup_id: uuid.UUID | None = None,
            audio_file_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """What a rollback would do: ``{"track_id", "restore_audio_file_id", "current_audio_file_id", "backup_id",
    "backup_state", "reachable", "before", "after"}`` (quality summaries, never paths)."""
    track, audio, backup = _resolve(db, track_id=track_id, backup_id=backup_id, audio_file_id=audio_file_id)
    current = track.primary_audio_file_id
    needs_restore = audio.status == "retired"
    reachable = (backup is not None and backups.reachable(db, backup)) if needs_restore else True
    after = assets.summary(db, audio.id) or (backup.original_quality if backup is not None else None)
    busy = assets.busy_job(db, track.id)
    return {"track_id": track.id, "restore_audio_file_id": audio.id, "current_audio_file_id": current,
            "backup_id": backup.id if backup is not None else None,
            "backup_state": backup.state if backup is not None else None, "reachable": reachable,
            "needs_restore": needs_restore, "already_preferred": current == audio.id,
            "busy_job_id": busy.id if busy is not None else None,
            "before": assets.summary(db, current), "after": after}  # fmt: skip


def start(db: Session, user: User | None, *, track_id: uuid.UUID | None = None, backup_id: uuid.UUID | None = None,
          audio_file_id: uuid.UUID | None = None, retire_current: bool = False,
          origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue a rollback (one of the ids: the track's last replacement, a backup or a retired asset). Raises
    ``QualityConflict`` (``track_busy``, ``backup_unreachable``)."""
    track, audio, backup = _resolve(db, track_id=track_id, backup_id=backup_id, audio_file_id=audio_file_id)
    if audio.status == "retired":
        if backup is None:
            raise QualityConflict(
                "This file has no backup to restore it from.", details={"reason": "no_backup"}
            )
        if not backups.reachable(db, backup):
            raise QualityConflict("The backup's storage location can't be reached right now.",
                                  details={"reason": "backup_unreachable", "backup_id": str(backup.id)})  # fmt: skip
    elif audio.status != "present":
        raise QualityConflict("That file isn't in the library right now.", details={"reason": "not_present"})
    elif track.primary_audio_file_id == audio.id:
        raise QualityConflict(
            "That file is already the preferred file.", details={"reason": "already_preferred"}
        )
    key = track_key(track.id)
    existing = jobs.active(db, key)
    if existing is not None:
        if existing.kind == "rollback" and existing.audio_file_id == audio.id:
            return existing
        raise QualityConflict("Another upgrade or rollback of this recording is in progress.",
                              details={"reason": "track_busy", "job_id": str(existing.id)})  # fmt: skip
    job, created = jobs.create(db, "rollback", user=user, track_id=track.id, audio_file_id=audio.id, job_key=key,
                               params={"backup_id": str(backup.id) if backup is not None else None,
                                       "retire_current": bool(retire_current)}, origin=origin)  # fmt: skip
    if not created and (job.kind != "rollback" or job.audio_file_id != audio.id):
        raise QualityConflict("Another upgrade or rollback of this recording is in progress.",
                              details={"reason": "track_busy", "job_id": str(job.id)})  # fmt: skip
    return job


# --- the handler --------------------------------------------------------------------------------------------------


@jobs.handler("rollback")
def _run(db: Session, job: QualityJob) -> dict[str, Any]:
    try:
        return _advance(db, job)
    except _Wait as wait:
        jobs.wait(db, job, "storage", retry_at=utcnow() + RETRY_STORAGE, detail=wait.detail)
        return {}
    except SonaraError as exc:
        _failed(db, job.id, str((exc.details or {}).get("reason") or exc.code), exc.message)
        raise
    except Exception as exc:
        _failed(db, job.id, "internal", f"{type(exc).__name__}: {exc}")
        raise


def _advance(db: Session, job: QualityJob) -> dict[str, Any]:
    from sonara.services.storage.base import StorageError

    track = db.get(Track, job.track_id) if job.track_id else None
    audio = db.get(AudioFile, job.audio_file_id) if job.audio_file_id else None
    if track is None or audio is None or audio.track_id != track.id:
        raise QualityConflict("The recording or the file was removed.", details={"reason": "gone"})
    params = job.params or {}
    creator = db.get(User, job.created_by_id) if job.created_by_id else None
    if job.step in (None, "validating"):
        jobs.set_step(db, job, "restoring", previous_audio_file_id=track.primary_audio_file_id,
                      previous_pin=track.preferred_audio_file_id)  # fmt: skip
    if not jobs.heartbeat(db, job):
        return {}
    intent = dict(job.intent or {})
    if job.step == "restoring":
        if audio.status == "retired":
            backup = db.get(AudioBackup, _uuid(params.get("backup_id"))) if params.get("backup_id") else None
            backup = (
                backup
                if backup is not None and backup.audio_file_id == audio.id
                else backups.restorable(db, audio.id)
            )
            if backup is None:
                raise QualityConflict(
                    "This file has no backup to restore it from.", details={"reason": "no_backup"}
                )
            if backup.state == "restoring":
                backup.state = "verified"  # a restore that died midway: start it again
            outcome = backups.check(db, backup, job=job)
            db.commit()
            if outcome == "error" or not backups.reachable(db, backup):
                raise _Wait("The backup's storage location can't be reached right now.")
            if outcome in ("mismatch", "missing"):
                raise QualityConflict("The backup is damaged, so the current file stays.",
                                      details={"reason": "backup_damaged", "backup_id": str(backup.id)})  # fmt: skip
            try:
                assets.restore(db, audio, job=job, user=creator)
            except QualityConflict as exc:
                if (exc.details or {}).get("reason") == "backup_unreachable":
                    raise _Wait(exc.message) from None
                raise
            except (StorageError, OSError) as exc:
                db.rollback()
                raise _Wait("The backup or the library can't be reached right now.") from exc
            jobs.set_step(db, job, "switching", restored=True, backup_id=backup.id)
        else:
            # a restore that finished before the worker stopped: its backup says so
            restored = (
                db.get(AudioBackup, _uuid(params.get("backup_id"))) if params.get("backup_id") else None
            )
            if restored is not None and restored.audio_file_id == audio.id and restored.state == "restored":
                jobs.set_step(db, job, "switching", restored=True, backup_id=restored.id)
            else:
                jobs.set_step(db, job, "switching")
    intent = dict(job.intent or {})
    previous_id = _uuid(intent.get("previous_audio_file_id"))
    warnings: list[str] = []
    if job.step == "switching":
        db.refresh(audio)
        if not intent.get("promoted"):
            assets.promote(db, track, audio, job=job, user=creator, reason="rollback")
            jobs.set_step(db, job, "switching", promoted=True)
        if params.get("retire_current") and previous_id is not None and previous_id != audio.id:
            warnings += _retire_previous(db, job, previous_id, audio)
        jobs.set_step(db, job, "refreshing")
    if job.step == "refreshing":
        _refresh_after(db, job, audio, previous_id, warnings)
        jobs.set_step(db, job, "finishing")
    intent = dict(job.intent or {})
    backup_id = _uuid(intent.get("backup_id"))
    history.record(db, "rollback_completed", track=track, audio_file_id=audio.id, actor=creator, verified=True,
                   before=assets.summary(db, previous_id), after=assets.summary(db, audio.id),
                   details={"quality_job_id": job.id, "previous_audio_file_id": previous_id, "backup_id": backup_id,
                            "retired_current": bool(intent.get("retired_current"))})  # fmt: skip
    events.emit(db, "quality.rollback_completed", {"track_id": track.id, "quality_job_id": job.id,
                                                   "audio_file_id": audio.id, "previous_audio_file_id": previous_id,
                                                   "backup_id": backup_id})  # fmt: skip
    _notify(db, job, "quality.rollback_completed", "Previous file restored",
            f"“{track.title}” plays its previous file again.")  # fmt: skip
    return {"audio_file_id": str(audio.id), "previous_audio_file_id": str(previous_id) if previous_id else None,
            "backup_id": str(backup_id) if backup_id else None, "restored": bool(intent.get("restored")),
            "retired_current": bool(intent.get("retired_current")), "warnings": warnings}  # fmt: skip


def _retire_previous(db: Session, job: QualityJob, previous_id: uuid.UUID, restored: AudioFile) -> list[str]:
    """``retire_current``: back up the replacement and retire it, like an upgrade retires (kept when it can't be
    backed up)."""
    previous = db.get(AudioFile, previous_id)
    if previous is None or previous.status != "present":
        return []
    root = db.get(LibraryRoot, previous.library_root_id)
    if not assets.root_writable(root):
        return ["The replaced file stays: its library is read-only."]
    try:
        backup = backups.create(db, previous, reason="rollback_safety", job=job)
    except QualityConflict as exc:
        return [f"The replaced file stays in the library: {exc.message}"]
    jobs.set_step(db, job, "switching", safety_backup_id=backup.id)
    try:
        assets.retire(db, previous, superseded_by=restored, backup=backup, job=job)
    except QualityConflict as exc:
        db.rollback()
        return [f"The replaced file stays in the library: {exc.message}"]
    jobs.set_step(db, job, "switching", retired_current=True)
    return []


def _refresh_after(db: Session, job: QualityJob, audio: AudioFile, previous_id: uuid.UUID | None,
                   warnings: list[str]) -> None:  # fmt: skip
    from sonara.services.quality import integrity, status, variants
    from sonara.services.storage import routing as storage_routing

    try:
        variants.on_promotion(db, previous_id, audio.id, origin=job.origin)
    except NotSupported:
        pass
    except Exception:
        logger.exception("variants not refreshed after a rollback")
        db.rollback()
    if (job.intent or {}).get("restored"):
        try:
            outcome = integrity.verify(
                db, audio, level=settings(db).verification.restore, trigger="restore", job=job
            )
            if outcome.result == "failed":
                warnings.append("Sonara's integrity check found problems in the restored file (it's the original "
                                "file, byte for byte).")  # fmt: skip
        except NotSupported:
            pass
        except Exception:
            logger.exception("restored file not verified")
            db.rollback()
        try:
            storage_routing.after_import(db, audio)
        except Exception:
            logger.exception("replication rules not applied to a restored file")
            db.rollback()
    status.mark_dirty(db, [audio.track_id] if audio.track_id else [])


def _notify(db: Session, job: QualityJob, event: str | None, title: str, body: str, *,
            severity: str | None = None) -> None:  # fmt: skip
    """A notification for the person who started the rollback, about ``event`` (their severity threshold and digest
    apply; ``event`` None: never held for a digest, ``severity`` says how much it matters)."""
    if job.created_by_id is None:
        return
    from sonara.services.quality import digest

    try:
        digest.notify(db, job.created_by_id, event, title, body, track_id=job.track_id,
                      data={"quality_job_id": str(job.id)}, group_key=f"quality-rollback:{job.id}",
                      severity=severity)  # fmt: skip
    except Exception:
        logger.debug("rollback notification not sent", exc_info=True)


def _failed(db: Session, job_id: uuid.UUID, reason: str, message: str) -> None:
    """Record a failed rollback (the current file stays preferred unless the switch already happened). A restored
    file that never became preferred stays in the library as another asset (its backup is kept too)."""
    db.rollback()
    job = db.get(QualityJob, job_id)
    if job is None:
        return
    backup_id = _uuid((job.intent or {}).get("backup_id") or (job.params or {}).get("backup_id"))
    backup = db.get(AudioBackup, backup_id) if backup_id else None
    if backup is not None and backup.state == "restoring":
        backup.state = "verified"
    history.record(db, "rollback_failed", track=job.track_id, audio_file_id=job.audio_file_id, outcome="failed",
                   origin=job.origin, details={"quality_job_id": job.id, "step": job.step, "reason": reason})  # fmt: skip
    title = db.scalar(select(Track.title).where(Track.id == job.track_id)) if job.track_id else None
    _notify(db, job, None, "A restore didn't finish",
            f"“{title or 'A recording'}” keeps its current file. {message}", severity="error")  # fmt: skip
    db.commit()


__all__ = ["preview", "start"]
