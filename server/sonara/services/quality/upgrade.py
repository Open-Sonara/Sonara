"""QL: the safe quality upgrade pipeline (§52.19, §52.20, §52.43) as an ``upgrade`` job (``quality_jobs``, job key
``base.track_key(track_id)``: one active upgrade or rollback per track).

Steps (``JOB_STEPS``; ``jobs.set_step`` writes ``intent`` before each irreversible part so ``jobs.reconcile`` resumes
or undoes after a crash): ``validating`` → ``acquiring`` (a download job with origin kind ``quality_upgrade`` through
the existing acquisition engine: permissions, authorized sources and the shared limiter intact; it lands in staging and
returns here via :func:`on_download_finished`, never ``track.imported``) → ``staged`` → ``verifying`` (QA
``integrity.verify_staged``, ``full_decode``) → ``analyzing`` (QA ``analysis.analyze_path``) → ``matching`` (QU
``verify.staged``) → ``comparing`` (QP ``improve.compare``) → ``awaiting_approval`` (when required; job ``waiting``,
``waiting_for`` "approval") → ``backing_up`` (``backups.create``; none configured → ``waiting_for``
"backup_location") → ``registering`` (``assets.attach_file``) → ``switching`` (``assets.promote``, ``assets.retire``)
→ ``refreshing`` (QS ``variants.on_promotion``) → ``finishing`` (retention, history ``asset_replaced`` with
``verified`` true, ``quality.upgrade_completed``). ``undoing`` on cancel or failure after a change. A failure leaves
the current asset and every link exactly as before; outages pause or defer, never count as corruption.

Strategies (``settings.replacement`` of the effective profile, or the server's ``replacement_default``):
:data:`STRATEGIES`. ``replace_without_backup`` only when ``replace_without_backup_allowed``.

* ``keep_both``: the new file becomes another asset; it becomes the preferred one only when QU says it's the same
  recording *and* the same mastering (another mastering is never preferred automatically) and the profile is a shared
  one; the previous file stays in the library.
* ``never_replace``: the new file is added; the preferred file doesn't change.
* ``replace_with_backup`` (the default): a verified backup of the current file, then the new file is registered,
  preferred and the previous one retired (its bytes leave the library only after the backup verified).
* ``replace_after_retention`` / ``manual_cleanup``: the same with the backup's retention set by the strategy.
* ``replace_without_backup``: only while the administrator allows it: the previous file is deleted.

The previous file sits in a read-only (or disabled) library: replacing strategies keep both there (QM27). The
effective profile is a personal one (``shared`` false): keep both only (decisions 3).

Crash safety: every step is idempotent and its effects are in ``intent`` (the download, the backup, the new asset and
its temporary file, whether the current file was pinned, whether the switch happened). A job started again resumes;
:func:`sweep` undoes what failed or cancelled jobs left behind (also when a job was cancelled while it waited, which
never runs its handler again). Nothing is undone once the new file is preferred: a rollback is the way back.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, Forbidden, SonaraError, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioBackup,
    AudioFile,
    DownloadJob,
    QualityJob,
    QualityUpgradeCandidate,
    RecordingQualityStatus,
    Track,
    User,
)
from sonara.models.quality import JOB_ACTIVE
from sonara.services.quality import assets, events, history, jobs
from sonara.services.quality.base import NotSupported, QualityConflict, settings, track_key
from sonara.services.quality.types import AnalysisOutcome, IntegrityOutcome, MatchResult

logger = logging.getLogger("sonara.quality.upgrade")

STRATEGIES = ("keep_both", "replace_with_backup", "replace_after_retention", "manual_cleanup", "never_replace",
              "replace_without_backup")  # fmt: skip
# The download job origin kind an upgrade's acquisition carries (acquisition branches on it).
ORIGIN_KIND = "quality_upgrade"
REPLACING = ("replace_with_backup", "replace_after_retention", "manual_cleanup", "replace_without_backup")
WITH_BACKUP = ("replace_with_backup", "replace_after_retention", "manual_cleanup")
POLL_DOWNLOAD = timedelta(minutes=5)
RETRY_STORAGE = timedelta(minutes=15)
RETRY_BACKUP = timedelta(hours=1)
RETRY_BUDGET = timedelta(hours=1)
DOWNLOAD_ACTIVE = (
    "queued",
    "awaiting_approval",
    "resolving",
    "downloading",
    "paused",
    "verifying",
    "importing",
)


class _Wait(Exception):
    def __init__(self, waiting_for: str, retry_after: timedelta | None, detail: str) -> None:
        super().__init__(detail)
        self.waiting_for, self.retry_after, self.detail = waiting_for, retry_after, detail


class _Fail(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason, self.message = reason, message


class _Stopped(Exception):
    """The job was paused or cancelled at a checkpoint (a cancel was undone already)."""


# --- starting and cancelling --------------------------------------------------------------------------------------


def _check_strategy(db: Session, strategy: str | None) -> None:
    if strategy is None:
        return
    if strategy not in STRATEGIES:
        raise ValidationFailed({"strategy": [f"one of {', '.join(STRATEGIES)}"]})
    if strategy == "replace_without_backup" and not settings(db).replace_without_backup_allowed:
        raise QualityConflict("Replacing files without a backup isn't allowed on this server.",
                              details={"reason": "backup_required"})  # fmt: skip


def _preview_strategy(db: Session, strategy: str | None, track_id: uuid.UUID) -> str:
    """The strategy the upgrade will most likely use (for the started event; the comparing step decides)."""
    if strategy:
        return strategy
    from sonara.services.quality import profiles

    with contextlib.suppress(NotSupported, Exception):
        profile = profiles.effective(db, [track_id]).get(track_id)
        if profile is not None and not profile.shared:
            return "keep_both"
        chosen = _profile_strategy(profile.settings if profile is not None else {})
        if chosen:
            return chosen
    return settings(db).replacement_default


def start(db: Session, candidate: QualityUpgradeCandidate, *, user: User | None, strategy: str | None = None,
          origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Start (or return the active) upgrade job for an approved candidate. ``user`` None: an automatic upgrade
    (``auto_upgrade_enabled``, counted against the shared automatic-acquisition limiter). Raises ``QualityConflict``
    (reason ``track_busy``) when another upgrade or rollback of the track is active. History ``upgrade_started``;
    ``quality.upgrade_started``.

    When the track's active job is this candidate's upgrade waiting for an approval, a backup location or room, this
    records the approval (and a new strategy, e.g. "keep_both" instead of waiting for a backup location) and wakes it."""
    cfg = settings(db)
    if user is None and not cfg.auto_upgrade_enabled:
        raise QualityConflict("Automatic upgrades are turned off.", details={"reason": "automatic_off"})
    if user is not None:
        if not user.has_permission("quality.manage"):
            raise Forbidden("You do not have permission to do that.", details={"missing": ["quality.manage"]})
        if candidate.source in ("provider", "module") and not user.has_permission("acquisition.request"):
            raise Forbidden("Upgrades that download a file need permission to request downloads.",
                            details={"missing": ["acquisition.request"]})  # fmt: skip
    _check_strategy(db, strategy)
    if candidate.source == "duplicate":
        raise QualityConflict("Duplicates are resolved in duplicate review, not by an upgrade.",
                              details={"reason": "duplicate_review"})  # fmt: skip
    if candidate.state in ("rejected", "expired", "promoted"):
        raise QualityConflict(
            "This candidate can't be used any more.",
            details={"reason": "candidate_closed", "state": candidate.state},
        )
    if candidate.source in ("provider", "module") and not candidate.url:
        raise QualityConflict("This candidate has no source to download.", details={"reason": "no_source"})
    key = track_key(candidate.track_id)
    existing = jobs.active(db, key)
    if existing is None:
        job, created = jobs.create(db, "upgrade", user=user, track_id=candidate.track_id, candidate_id=candidate.id,
                                   params={"strategy": strategy, "automatic": user is None}, job_key=key,
                                   origin=origin)  # fmt: skip
        if created:
            now = utcnow()
            candidate.state, candidate.reason = "approved", None
            if user is not None and candidate.decided_by_id is None:
                candidate.decided_by_id, candidate.decided_at = user.id, now
            db.flush()
            history.record(db, "upgrade_started", track=candidate.track_id, actor=user, origin=origin,
                           details={"candidate_id": candidate.id, "quality_job_id": job.id, "strategy": strategy,
                                    "automatic": user is None})  # fmt: skip
            events.emit(db, "quality.upgrade_started", {
                "track_id": candidate.track_id, "candidate_id": candidate.id, "quality_job_id": job.id,
                "strategy": _preview_strategy(db, strategy, candidate.track_id), "automatic": user is None,
            })  # fmt: skip
            return job
        existing = job
    if existing.kind == "upgrade" and existing.candidate_id == candidate.id:
        if existing.state == "waiting" and existing.waiting_for in (
            "approval",
            "backup_location",
            "backup_capacity",
        ):
            params = dict(existing.params or {})
            if existing.waiting_for == "approval" and user is not None:
                params["approved_staged"] = True
                params["approved_by_id"] = str(user.id)
                candidate.state, candidate.decided_by_id, candidate.decided_at = "approved", user.id, utcnow()
            if strategy is not None and strategy != params.get("strategy"):
                params["strategy"] = strategy
                existing.step = (
                    "comparing"  # the plan is made again with the new strategy (nothing changed yet)
                )
            existing.params = params
            db.flush()
            jobs.wake(db, existing)
            events.publish(db, "quality.review_changed", {"count": _review_count(db)})
        return existing
    raise QualityConflict("Another upgrade or rollback of this recording is in progress.",
                          details={"reason": "track_busy", "job_id": str(existing.id)})  # fmt: skip


def cancel(db: Session, user: User, candidate_id: uuid.UUID) -> QualityJob:
    """Cancel the candidate's active upgrade (``POST /quality/upgrades/{id}/cancel``; undoing what it started);
    history ``upgrade_cancelled``. 409 when no upgrade of it is active."""
    job = db.scalar(select(QualityJob).where(QualityJob.kind == "upgrade", QualityJob.candidate_id == candidate_id,
                                             QualityJob.state.in_(JOB_ACTIVE)))  # fmt: skip
    if job is None:
        raise Conflict("No upgrade of this candidate is in progress.")
    if (job.intent or {}).get("promoted"):
        raise Conflict("This upgrade has already switched to the new file: restore the previous file instead.",
                       details={"step": job.step})  # fmt: skip
    was_running = job.state in ("running", "pausing")
    job.state, job.finished_at = "cancelled", utcnow()
    db.flush()
    events.job_changed(db, job)
    candidate = db.get(QualityUpgradeCandidate, candidate_id)
    if candidate is not None and candidate.state not in ("promoted", "rejected"):
        candidate.state, candidate.reason = "found", "The upgrade was cancelled."
    history.record(db, "upgrade_cancelled", track=job.track_id, actor=user, outcome="cancelled",
                   details={"candidate_id": candidate_id, "quality_job_id": job.id, "step": job.step})  # fmt: skip
    if not was_running:  # a running handler undoes it at its next checkpoint
        _undo(db, job)
    return job


# --- the download -------------------------------------------------------------------------------------------------


def on_download_finished(db: Session, download: DownloadJob, *, path: Path | None = None) -> None:
    """Called by acquisition for a download job with origin kind :data:`ORIGIN_KIND` instead of ingesting: hand the
    staged file back to its upgrade job (``staged``) or fail it.

    The file moves out of the download's work folder into the upgrade's staging folder (never a library), the
    download job completes with "staged for a quality upgrade", and the upgrade job is woken. When the upgrade ended
    meanwhile the download is marked cancelled and the file goes with the work folder. Doesn't commit."""
    origin = download.origin or {}
    job = None
    with contextlib.suppress(ValueError, TypeError):
        job = db.get(QualityJob, uuid.UUID(str(origin.get("quality_job_id"))))
    now = utcnow()
    if job is None or job.kind != "upgrade" or job.state not in JOB_ACTIVE or path is None:
        download.state, download.finished_at, download.failure_kind = "cancelled", now, "cancelled"
        download.message = "The quality upgrade it belonged to has ended."
        db.flush()
        return
    folder = assets.staging_dir(job.id)
    folder.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()[:12] or ".audio"
    target = folder / f"candidate{suffix}"
    partial = folder / f"candidate{suffix}.partial"
    shutil.move(str(path), str(partial))
    os.replace(partial, target)
    download.state, download.finished_at, download.progress = "completed", now, 1.0
    download.message = "Staged for a quality upgrade."
    download.result_track_id = job.track_id
    download.speed_bps = download.eta_s = None
    if job.step in (None, "validating", "acquiring"):
        job.step = "staged"
    db.flush()
    jobs.wake(db, job)
    if download.requested_by_id is not None:
        from sonara.services import events as realtime

        realtime.after_commit(
            db,
            [download.requested_by_id],
            "download.completed",
            {"job_id": str(download.id), "track_id": str(job.track_id), "message": download.message},
        )


# --- helpers ------------------------------------------------------------------------------------------------------


def _profile_strategy(profile_settings: dict[str, Any]) -> str | None:
    value = profile_settings.get("replacement")
    if isinstance(value, dict):
        value = value.get("strategy")
    return value if isinstance(value, str) and value in STRATEGIES else None


def _review_count(db: Session) -> int:
    from sqlalchemy import func

    return int(db.scalar(select(func.count()).select_from(QualityUpgradeCandidate)
                         .where(QualityUpgradeCandidate.state == "review")) or 0)  # fmt: skip


def _creator(db: Session, job: QualityJob) -> User | None:
    return db.get(User, job.created_by_id) if job.created_by_id else None


def _intent(job: QualityJob) -> dict[str, Any]:
    return dict(job.intent or {})


def _uuid(value: Any) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _result(db: Session, job: QualityJob, **values: Any) -> None:
    job.result = {**(job.result or {}), **values}
    db.flush()


def _checkpoint(db: Session, job: QualityJob) -> None:
    """Between steps: stop for a pause (the job resumes from ``step``) or a cancel (undone now)."""
    if jobs.heartbeat(db, job):
        return
    if job.state == "cancelled":
        _undo(db, job)
        db.commit()
    raise _Stopped


@contextmanager
def _candidate_path(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate) -> Iterator[Path]:
    """The bytes the checks read: the staged file, or (a library candidate) the catalogued file through Storage."""
    if candidate.source == "library":
        from sonara.services.storage import media

        audio = db.get(AudioFile, candidate.audio_file_id) if candidate.audio_file_id else None
        if audio is None or audio.status != "present":
            raise _Fail("gone", "The candidate file is no longer in the library.")
        try:
            with media.pass_for(db, audio, ("integrity", "quality")) as path:
                yield path
        except media.MediaUnavailable as exc:
            raise _Wait("storage", RETRY_STORAGE, exc.message) from exc
        return
    staged = assets.staged_file(job.id)
    if staged is None:
        raise _Fail("staging_lost", "The downloaded file is gone from staging.")
    yield staged


def _scrub(text: str | None, path: str) -> str | None:
    """A message without the staged file's location (job results never carry paths)."""
    if not text:
        return text
    return text.replace(path, Path(path).name).replace(str(assets.staging_root()), "staging")[:2000]


def _integrity_from(data: dict[str, Any]) -> IntegrityOutcome:
    fields = {k: data.get(k) for k in ("level", "result", "failure", "detail", "decoder_messages",
                                       "measured_duration_ms", "header_duration_ms")}  # fmt: skip
    return IntegrityOutcome(**fields)  # type: ignore[arg-type]


def _analysis_from(data: dict[str, Any] | None) -> AnalysisOutcome | None:
    if not data:
        return None
    known = {k: data[k] for k in AnalysisOutcome.__dataclass_fields__ if k in data}
    return AnalysisOutcome(**known)


def _match_from(data: dict[str, Any]) -> MatchResult:
    return MatchResult(verdict=data.get("verdict", "review"), confidence=float(data.get("confidence") or 0.0),
                       mastering=data.get("mastering", "unknown"), method=data.get("method"),
                       reasons=tuple(data.get("reasons") or ()))  # fmt: skip


def _playable(db: Session, audio: AudioFile) -> bool:
    """§52.19 step 13: the new file can be read where it was put (its size as recorded)."""
    from sonara.core.paths import safe_join
    from sonara.models import LibraryRoot
    from sonara.services.storage import media, registry
    from sonara.services.storage.base import StorageError

    root = db.get(LibraryRoot, audio.library_root_id)
    if root is None or audio.status != "present":
        return False
    try:
        if media.is_remote_root(root):
            info = registry.adapter_for(db, media.root_location(db, root)).head(audio.relative_path)
            return int(info.size) == int(audio.size_bytes or 0)
        path = safe_join(Path(root.path), audio.relative_path)
        with path.open("rb") as fh:
            fh.read(4096)
        return path.stat().st_size == int(audio.size_bytes or 0)
    except (OSError, StorageError, SonaraError):
        return False


def _notify_starter(db: Session, job: QualityJob, event: str | None, title: str, body: str, *,
                    severity: str | None = None) -> None:  # fmt: skip
    """A notification for the person who started the upgrade, about ``event`` (their severity threshold and digest
    apply; ``event`` None: no hook event names it, so it's never held for a digest and ``severity`` says how much
    it matters)."""
    if job.created_by_id is None:
        return
    from sonara.services.quality import digest

    with contextlib.suppress(Exception):
        digest.notify(db, job.created_by_id, event, title[:200], body, track_id=job.track_id,
                      data={"quality_job_id": str(job.id)}, group_key=f"quality-upgrade:{job.id}",
                      severity=severity)  # fmt: skip


def _tier_key(db: Session, track_id: uuid.UUID, audio_id: uuid.UUID | None) -> str | None:
    """The tier the new asset reaches under the effective profile (None when unknown or not built)."""
    if audio_id is None:
        return None
    try:
        from sonara.services.quality import facts, profiles, tiers

        fact = facts.for_files(db, [audio_id]).get(audio_id)
        profile = profiles.effective(db, [track_id]).get(track_id)
        if fact is None or profile is None:
            return None
        evaluation = tiers.evaluate(fact, profile)
        return evaluation.tier.key if evaluation.tier is not None else None
    except Exception:  # QP not built, or nothing assessable: the event says unknown
        return None


# --- the handler --------------------------------------------------------------------------------------------------


@jobs.handler("upgrade")
def _run(db: Session, job: QualityJob) -> dict[str, Any]:
    try:  # leftovers of upgrades that ended without undoing themselves first (never a reason to stop this one)
        sweep(db)
    except Exception:
        db.rollback()
        logger.exception("upgrade leftovers not swept")
    candidate = db.get(QualityUpgradeCandidate, job.candidate_id) if job.candidate_id else None
    track = db.get(Track, job.track_id) if job.track_id else None
    try:
        if candidate is None or track is None:
            raise _Fail("gone", "The recording or the candidate was removed.")
        return _advance(db, job, candidate, track)
    except _Wait as wait:
        jobs.wait(db, job, wait.waiting_for, retry_at=utcnow() + wait.retry_after if wait.retry_after else None,
                  detail=wait.detail)  # fmt: skip
        return {}
    except _Stopped:
        return {}
    except _Fail as fail:
        _failed(db, job.id, fail.reason, fail.message)
        raise QualityConflict(fail.message, details={"reason": fail.reason}) from None
    except SonaraError as exc:
        reason = (
            "not_supported"
            if isinstance(exc, NotSupported)
            else (exc.details or {}).get("reason") or exc.code
        )
        _failed(db, job.id, str(reason), exc.message)
        raise
    except Exception as exc:
        _failed(db, job.id, "internal", f"{type(exc).__name__}: {exc}")
        raise


def _advance(
    db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track
) -> dict[str, Any]:
    steps = {
        "validating": _validating, "acquiring": _acquiring, "staged": _staged, "verifying": _verifying,
        "analyzing": _analyzing, "matching": _matching, "comparing": _comparing,
        "awaiting_approval": _awaiting_approval, "backing_up": _backing_up, "registering": _registering,
        "switching": _switching, "confirming": _switching, "refreshing": _refreshing,
    }  # fmt: skip
    step = job.step or "validating"
    for _ in range(40):  # every step moves forward; the bound only guards against a bug looping forever
        if step == "finishing":
            return _finishing(db, job, candidate, track)
        if step == "undoing":
            raise _Fail("interrupted", "The upgrade was interrupted while it was being undone.")
        _checkpoint(db, job)
        step = steps[step](db, job, candidate, track)
    raise _Fail("internal", "The upgrade didn't make progress.")


def _validating(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    cfg = settings(db)
    creator = _creator(db, job)
    if candidate.track_id != track.id:
        raise _Fail("gone", "The candidate belongs to another recording now.")
    if candidate.source == "duplicate":
        raise _Fail("duplicate_review", "Duplicates are resolved in duplicate review, not by an upgrade.")
    if candidate.state in ("rejected", "expired"):
        raise _Fail("candidate_closed", "This candidate was rejected or expired.")
    if creator is None and (job.params or {}).get("automatic") and not cfg.auto_upgrade_enabled:
        raise _Fail("automatic_off", "Automatic upgrades were turned off.")
    if creator is not None and not creator.has_permission("quality.manage"):
        raise _Fail("forbidden", "The person who started the upgrade may no longer manage quality.")
    if candidate.source == "library":
        audio = db.get(AudioFile, candidate.audio_file_id) if candidate.audio_file_id else None
        if audio is None or audio.track_id != track.id or audio.status != "present":
            raise _Fail("gone", "The candidate file is no longer an asset of this recording.")
        jobs.set_step(db, job, "staged", source="library")
        return "staged"
    if candidate.source == "inbox":
        return _stage_inbox(db, job, candidate)
    if not candidate.url:
        raise _Fail("no_source", "This candidate has no source to download.")
    jobs.set_step(db, job, "acquiring")
    return "acquiring"


def _stage_inbox(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate) -> str:
    from sonara.core.paths import safe_join
    from sonara.models import InboxItem

    item = db.get(InboxItem, candidate.inbox_item_id) if candidate.inbox_item_id else None
    if item is None or not item.quarantine_path or item.status != "quarantined":
        raise _Fail("gone", "The Inbox file is no longer waiting in quarantine.")
    source = safe_join(get_settings().resolved_quarantine_dir, item.quarantine_path)
    folder = assets.staging_dir(job.id)
    folder.mkdir(parents=True, exist_ok=True)
    suffix = source.suffix.lower()[:12] or ".audio"
    partial = folder / f"candidate{suffix}.partial"
    try:
        shutil.copyfile(source, partial)
        os.replace(partial, folder / f"candidate{suffix}")
    except FileNotFoundError:
        raise _Fail("gone", "The Inbox file is no longer in quarantine.") from None
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise _Wait(
            "storage", RETRY_STORAGE, "The Inbox's quarantine folder can't be read right now."
        ) from exc
    jobs.set_step(db, job, "staged", source="inbox")
    return "staged"


def _acquiring(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.services import acquisition

    if assets.staged_file(job.id) is not None:
        return "staged"
    download_id = _uuid(_intent(job).get("download_job_id"))
    if download_id is not None:
        download = db.get(DownloadJob, download_id)
        if download is None or download.state in ("failed", "cancelled"):
            message = (
                download.message if download is not None and download.message else "The download failed."
            )
            raise _Fail("download_failed", f"The download didn't finish: {message}")
        if download.state == "skipped":
            raise _Fail("already_in_library", "This file is already in the library.")
        if download.state == "completed":
            raise _Fail("staging_lost", "The downloaded file is gone from staging.")
        raise _Wait("acquisition", POLL_DOWNLOAD, "Downloading the better file.")
    creator = _creator(db, job)
    # Sonara's own upgrade, or a workflow's (Flow's rule: every download a workflow asks for is automatic, so the
    # authorized sources always apply and it counts against the shared automatic limiter); approval follows the person
    automatic = creator is None or bool((job.origin or {}).get("execution_id"))
    if creator is not None and not creator.has_permission("acquisition.request"):
        raise _Fail("forbidden", "Upgrades that download a file need permission to request downloads.")
    artist = ", ".join(a.name for a in track.primary_artists) or None
    origin: dict[str, object] = {
        "kind": ORIGIN_KIND,
        "candidate_id": str(candidate.id),
        "quality_job_id": str(job.id),
        "track_id": str(track.id),
        "automatic": automatic,
    }
    try:
        requested = acquisition.request(db, creator, str(candidate.url), automatic=automatic, origin=origin,
                                        title_hint=track.title, artist_hint=artist)  # fmt: skip
    except Forbidden as exc:
        raise _Fail("not_authorized", exc.message) from None
    except Conflict as exc:
        if (exc.details or {}).get("reason") == "limit":
            raise _Wait("budget", RETRY_BUDGET, exc.message) from None
        raise _Fail("download_refused", exc.message) from None
    except ValidationFailed as exc:
        raise _Fail("invalid_source", exc.message) from None
    download = requested.job
    if (download.origin or {}).get("quality_job_id") != str(job.id):
        raise _Fail("download_in_progress", "The same file is already being downloaded for something else.")
    if download.state == "skipped":
        raise _Fail("already_in_library", "This file is already in the library.")
    candidate.download_job_id, candidate.state = download.id, "requested"
    jobs.set_step(db, job, "acquiring", download_job_id=download.id)
    db.refresh(job, ["step"])
    if job.step == "staged" or assets.staged_file(job.id) is not None:
        return "staged"
    raise _Wait("acquisition", POLL_DOWNLOAD, "Downloading the better file.")


def _staged(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    if candidate.source != "library" and assets.staged_file(job.id) is None:
        raise _Fail("staging_lost", "The downloaded file is gone from staging.")
    if candidate.state in ("found", "requested", "approved"):
        candidate.state = "staged"
    jobs.set_step(db, job, "verifying")
    return "verifying"


def _verifying(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.services.quality import integrity

    level = settings(db).verification.upgrade_candidate
    with _candidate_path(db, job, candidate) as path:
        try:
            outcome = integrity.verify_staged(path, level=level, claimed=candidate.claimed or None)
        except OSError as exc:
            raise _Wait("storage", RETRY_STORAGE, "The new file can't be read right now.") from exc
        where = str(path)
    if outcome.result == "unavailable":
        raise _Wait(
            "storage", RETRY_STORAGE, "The new file can't be read right now; the check runs again later."
        )
    data = {k: v for k, v in asdict(outcome).items() if k != "check_id"}
    data["detail"] = _scrub(data.get("detail"), where)
    _result(db, job, integrity=data)
    if not outcome.passed:
        detail = f": {data['detail']}" if data.get("detail") else ""
        raise _Fail("integrity", f"The new file failed its integrity check{detail}.")
    candidate.state = "verified"
    jobs.set_step(db, job, "analyzing")
    return "analyzing"


def _analyzing(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.services.quality import analysis

    with _candidate_path(db, job, candidate) as path:
        try:
            outcome = analysis.analyze_path(path)
        except OSError as exc:
            raise _Wait("storage", RETRY_STORAGE, "The new file can't be read right now.") from exc
        where = str(path)
    if outcome.status == "deferred":
        raise _Wait("storage", RETRY_STORAGE, "The analysis was deferred; it runs again later.")
    outcome.error = _scrub(outcome.error, where)
    _result(db, job, analysis=asdict(outcome))
    if outcome.status != "ok":
        raise _Fail(
            "analysis", f"The new file couldn't be analysed{': ' + outcome.error if outcome.error else ''}."
        )
    jobs.set_step(db, job, "matching")
    return "matching"


def _matching(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.services.quality import verify

    outcome = _analysis_from((job.result or {}).get("analysis"))
    with _candidate_path(db, job, candidate) as path:
        match = verify.staged(db, track.id, path, outcome, candidate=candidate)
    _result(db, job, match=match.to_json())
    jobs.set_step(db, job, "comparing")
    return "comparing"


def _strategy(db: Session, job: QualityJob, profile: Any) -> tuple[str, list[str]]:
    cfg = settings(db)
    notes: list[str] = []
    chosen = (
        (job.params or {}).get("strategy") or _profile_strategy(profile.settings) or cfg.replacement_default
    )
    if chosen not in STRATEGIES:
        chosen = "replace_with_backup"
    if chosen == "replace_without_backup" and (not cfg.replace_without_backup_allowed
                                               or "replace_without_backup" in profile.limited):  # fmt: skip
        chosen, notes = "replace_with_backup", [*notes, "replace_without_backup_not_allowed"]
    if not profile.shared and chosen != "keep_both":
        chosen, notes = "keep_both", [*notes, "personal_profile"]
    return chosen, notes


def _comparing(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.models import LibraryRoot
    from sonara.services.quality import facts, improve, profiles

    result = job.result or {}
    match = _match_from(result.get("match") or {})
    profile = profiles.effective(db, [track.id])[track.id]
    strategy, notes = _strategy(db, job, profile)
    current_id = track.primary_audio_file_id
    library_id = candidate.audio_file_id if candidate.source == "library" else None
    if library_id is not None and current_id == library_id:
        raise _Fail("already_preferred", "The candidate file is already the preferred file.")
    known = facts.for_files(db, [i for i in (current_id, library_id) if i is not None])
    current = known.get(current_id) if current_id else None
    if library_id is not None:
        staged = known[library_id]
    else:
        outcome = _analysis_from(result.get("analysis"))
        staged = facts.with_analysis(facts.from_claims(candidate.claimed or {}, track_id=track.id),
                                     measured=outcome.measured if outcome else None,
                                     spectral=outcome.spectral if outcome else None,
                                     authenticity=outcome.authenticity if outcome else None,
                                     authenticity_confidence=outcome.authenticity_confidence if outcome else None,
                                     ok=outcome is not None and outcome.status == "ok")  # fmt: skip
    improvement = improve.compare(current, staged, profile, match=match)
    candidate.measured = staged.to_json()
    _result(db, job, improvement=improvement.to_json(), strategy=strategy, strategy_notes=notes)
    if not improvement.eligible:
        why = "; ".join(improvement.reasons) or "it isn't better under the quality profile"
        raise _Fail("not_an_improvement", f"The new file isn't a real improvement: {why}.")
    needs: list[str] = []
    if (match.verdict != "same" or match.mastering in ("different", "unknown")) and not (
        strategy == "keep_both" and match.verdict == "same"
    ):
        needs.append("identity" if match.verdict != "same" else f"mastering_{match.mastering}")
    if improvement.requires_approval:
        needs.append("profile")
    if needs and not (job.params or {}).get("approved_staged"):
        reason = needs[0]
        candidate.state, candidate.reason = "review", f"Needs approval: {reason.replace('_', ' ')}."
        jobs.set_step(db, job, "awaiting_approval", approval_reason=reason)
        events.emit(db, "quality.approval_required", {"track_id": track.id, "candidate_id": candidate.id,
                                                      "quality_job_id": job.id, "reason": reason})  # fmt: skip
        events.publish(db, "quality.review_changed", {"count": _review_count(db)})
        _notify_starter(
            db,
            job,
            "quality.approval_required",
            "An upgrade needs your approval",
            f"“{track.title}”: the new file needs a person to approve it before it's used.",
        )
        raise _Wait("approval", None, "Waiting for a person to approve the new file.")
    current_audio = db.get(AudioFile, current_id) if current_id else None
    root = db.get(LibraryRoot, current_audio.library_root_id) if current_audio is not None else None
    if strategy in REPLACING and current_audio is not None and not assets.root_writable(root):
        strategy, notes = "keep_both", [*notes, "read_only_root"]
    same = match.verdict == "same" and match.mastering == "same"
    promote = strategy in REPLACING or (strategy == "keep_both" and same and profile.shared)
    retire = strategy in REPLACING and current_audio is not None
    status_row = db.get(RecordingQualityStatus, track.id)
    _result(db, job, strategy=strategy, strategy_notes=notes)
    jobs.set_step(db, job, "backing_up", strategy=strategy, promote=promote, retire=retire,
                  backup=retire and strategy in WITH_BACKUP, previous_audio_file_id=current_id,
                  previous_pin=track.preferred_audio_file_id,
                  previous_tier_key=status_row.tier_key if status_row is not None else None)  # fmt: skip
    return "backing_up"


def _awaiting_approval(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    if (job.params or {}).get("approved_staged"):
        return "comparing"
    raise _Wait("approval", None, "Waiting for a person to approve the new file.")


def _backing_up(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.services.quality import backups

    intent = _intent(job)
    if not intent.get("backup"):
        return "registering"
    existing = db.get(AudioBackup, _uuid(intent.get("backup_id"))) if intent.get("backup_id") else None
    if existing is not None and existing.state == "verified" and existing.verify_ok:
        return "registering"
    current = db.get(AudioFile, _uuid(intent.get("previous_audio_file_id")))
    if current is None or current.status != "present" or track.primary_audio_file_id != current.id:
        raise _Fail("current_changed", "The recording's current file changed while the upgrade ran.")
    try:
        backup = backups.create(db, current, reason="upgrade", job=job, strategy=str(intent.get("strategy")))
    except QualityConflict as exc:
        reason = (exc.details or {}).get("reason")
        if reason == "no_backup_location":
            _notify_starter(
                db,
                job,
                None,
                "An upgrade is waiting for a backup location",
                f"“{track.title}”: choose a backup location in Storage, or keep both files.",
                severity="warning",
            )
            raise _Wait("backup_location", RETRY_BACKUP, exc.message) from None
        if reason == "no_capacity":
            raise _Wait("backup_capacity", RETRY_BACKUP, exc.message) from None
        if reason == "location_unavailable":
            raise _Wait("storage", RETRY_STORAGE, exc.message) from None
        raise _Fail(str(reason or "backup_failed"), exc.message) from None
    jobs.set_step(db, job, "registering", backup_id=backup.id)
    return "registering"


def _registering(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.services.storage.base import StorageError

    intent = _intent(job)
    if candidate.source == "library":
        jobs.set_step(db, job, "switching", new_audio_file_id=candidate.audio_file_id)
        return "switching"
    new_id = _uuid(intent.get("new_audio_file_id"))
    if new_id is not None:
        audio = db.get(AudioFile, new_id)
        if audio is not None:
            try:
                ok = assets.resume_attach(db, audio, assets.staged_file(job.id))
            except (OSError, StorageError) as exc:
                db.rollback()
                raise _Wait("storage", RETRY_STORAGE, "The library can't be written right now.") from exc
            if not ok:
                raise _Fail("attach_failed", "The new file couldn't be put into the library.")
            jobs.set_step(db, job, "switching", attach_temp=None)
            return "switching"
    previous = _uuid(intent.get("previous_audio_file_id"))
    if previous is not None and not intent.get("pinned_current"):
        locked = assets.lock_track(db, track.id)
        if locked.preferred_audio_file_id is None and locked.primary_audio_file_id == previous:
            locked.preferred_audio_file_id = previous  # the ranking mustn't switch to the new file on its own
            jobs.set_step(db, job, "registering", pinned_current=True)
    staged = assets.staged_file(job.id)
    if staged is None:
        raise _Fail("staging_lost", "The downloaded file is gone from staging.")
    try:
        audio = assets.attach_file(db, track, staged, job=job, source_key=candidate.source_key, verified=True,
                                   record_history=not intent.get("promote"))  # fmt: skip
    except (OSError, StorageError) as exc:
        db.rollback()
        raise _Wait("storage", RETRY_STORAGE, "The library can't be written right now.") from exc
    jobs.set_step(db, job, "switching", new_audio_file_id=audio.id)
    return "switching"


def _switching(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.services.quality import backups

    intent = _intent(job)
    new = db.get(AudioFile, _uuid(intent.get("new_audio_file_id")))
    if new is None or new.status != "present":
        raise _Fail("attach_failed", "The new file isn't in the library.")
    previous_id = _uuid(intent.get("previous_audio_file_id"))
    if intent.get("promote") and not intent.get("promoted"):
        if candidate.state not in ("promoting", "promoted"):
            candidate.state = "promoting"
        assets.promote(db, track, new, job=job, reason="upgrade", verified=True)
        jobs.set_step(db, job, "confirming", promoted=True)  # one commit with the pin change
        intent = _intent(job)
        if not _playable(db, new):
            locked = assets.lock_track(db, track.id)
            locked.preferred_audio_file_id = _uuid(intent.get("previous_pin")) or previous_id
            assets._refresh(db, locked)
            jobs.set_step(db, job, "switching", promoted=False)
            raise _Fail("playback_check", "The new file couldn't be read back, so the previous file stays.")
    warnings: list[str] = list((job.result or {}).get("warnings") or [])
    if intent.get("retire") and previous_id is not None and not intent.get("retired"):
        old = db.get(AudioFile, previous_id)
        backup = db.get(AudioBackup, _uuid(intent.get("backup_id"))) if intent.get("backup_id") else None
        if backup is not None:
            backup.replacement_audio_file_id = new.id
        if old is not None and old.id != new.id and old.status in ("present", "retired"):
            jobs.set_step(db, job, "switching", retiring=True)
            try:
                assets.retire(db, old, superseded_by=new, backup=backup, job=job)
            except QualityConflict as exc:
                warnings.append(f"The previous file stays in the library: {exc.message}")
                db.rollback()
        if backup is not None:
            backups.publish_updated(db, backup)
        _result(db, job, warnings=warnings)
        jobs.set_step(db, job, "refreshing", retired=True)
        return "refreshing"
    jobs.set_step(db, job, "refreshing")
    return "refreshing"


def _refreshing(db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track) -> str:
    from sonara.services.quality import analysis, integrity, status, variants
    from sonara.services.storage import routing as storage_routing

    intent = _intent(job)
    new = db.get(AudioFile, _uuid(intent.get("new_audio_file_id")))
    if new is None:
        raise _Fail("attach_failed", "The new file isn't in the library.")
    previous_id = _uuid(intent.get("previous_audio_file_id"))
    result = job.result or {}
    if intent.get("promoted"):
        try:
            variants.on_promotion(db, previous_id, new.id, origin=job.origin)
        except NotSupported:
            pass  # QS isn't built: no variant work (the only seam where skipping is allowed)
        except Exception:
            logger.exception("variants not refreshed after a promotion", extra={"audio_file_id": str(new.id)})
            db.rollback()
    if result.get("integrity"):
        try:
            integrity.record(db, new, _integrity_from(result["integrity"]), trigger="upgrade", job=job)
        except NotSupported:
            pass
        except Exception:
            logger.exception("upgrade integrity check not recorded")
            db.rollback()
    outcome = _analysis_from(result.get("analysis"))
    if outcome is not None and candidate.source != "library":
        try:
            analysis.record(db, new, outcome)
        except NotSupported:
            pass
        except Exception:
            logger.exception("upgrade analysis not recorded")
            db.rollback()
    status.mark_dirty(db, [track.id])
    try:
        storage_routing.after_import(db, new)  # §52.19 step 16: the replication rules that run on import
    except Exception:
        logger.exception("replication rules not applied to an upgraded file")
        db.rollback()
    jobs.set_step(db, job, "finishing")
    return "finishing"


def _finishing(
    db: Session, job: QualityJob, candidate: QualityUpgradeCandidate, track: Track
) -> dict[str, Any]:
    from sonara.models import InboxItem

    intent = _intent(job)
    new_id = _uuid(intent.get("new_audio_file_id"))
    previous_id = _uuid(intent.get("previous_audio_file_id"))
    candidate.state, candidate.audio_file_id, candidate.reason = "promoted", new_id, None
    if candidate.source == "inbox" and candidate.inbox_item_id:
        item = db.get(InboxItem, candidate.inbox_item_id)
        if item is not None and item.status == "quarantined":
            item.status, item.track_id, item.audio_file_id = "imported", track.id, new_id
    promoted = bool(intent.get("promoted"))
    strategy = str(intent.get("strategy"))
    events.emit(db, "quality.upgrade_completed", {
        "track_id": track.id, "candidate_id": candidate.id, "quality_job_id": job.id, "audio_file_id": new_id,
        "previous_audio_file_id": previous_id, "strategy": strategy, "tier_key": _tier_key(db, track.id, new_id),
        "previous_tier_key": intent.get("previous_tier_key"), "verified": True, "promoted": promoted,
    })  # fmt: skip
    events.publish(db, "quality.candidates_changed", {"track_ids": [track.id]})
    _notify_starter(db, job, "quality.upgrade_completed", "Upgrade finished", f"“{track.title}” " + (
        "plays the better file now." if promoted else "has the better file as another version."))  # fmt: skip
    job.intent = {**intent, "done": True}
    db.flush()
    db.commit()
    assets.remove_staging(job.id)
    return {"audio_file_id": str(new_id) if new_id else None,
            "previous_audio_file_id": str(previous_id) if previous_id else None, "strategy": strategy,
            "promoted": promoted, "retired": bool(intent.get("retired")),
            "backup_id": intent.get("backup_id")}  # fmt: skip


# --- failing, undoing, sweeping -----------------------------------------------------------------------------------


def _failed(db: Session, job_id: uuid.UUID, reason: str, message: str) -> None:
    """Undo what the upgrade changed, mark its candidate failed and record why (committed before ``jobs.run`` marks
    the job failed)."""
    db.rollback()
    job = db.get(QualityJob, job_id)
    if job is None:
        return
    step = job.step
    try:
        _undo(db, job)
    except Exception:
        db.rollback()
        logger.exception("upgrade not fully undone", extra={"job_id": str(job_id)})
        job = db.get(QualityJob, job_id)
        if job is None:
            return
    candidate = db.get(QualityUpgradeCandidate, job.candidate_id) if job.candidate_id else None
    promoted = bool((job.intent or {}).get("promoted"))
    if candidate is not None and candidate.state not in ("promoted", "rejected") and not promoted:
        candidate.state, candidate.reason = "failed", message[:500]
    history.record(db, "upgrade_failed", track=job.track_id, outcome="failed", origin=job.origin,
                   details={"candidate_id": job.candidate_id, "quality_job_id": job.id, "step": step,
                            "reason": reason})  # fmt: skip
    events.emit(db, "quality.upgrade_failed", {"track_id": job.track_id, "candidate_id": job.candidate_id,
                                               "quality_job_id": job.id, "step": step, "reason": reason})  # fmt: skip
    title = db.scalar(select(Track.title).where(Track.id == job.track_id)) if job.track_id else None
    _notify_starter(db, job, "quality.upgrade_failed", "An upgrade didn't finish",
                    f"“{title or 'A recording'}” keeps its current file. {message}")  # fmt: skip
    db.commit()


def _undo(db: Session, job: QualityJob) -> None:
    """Undo an upgrade that hasn't switched (idempotent): the download, the new asset and its temporary file, the
    pin it set, the backup it made (the current file is still in the library) and its staging folder. Commits."""
    from sonara.services import acquisition
    from sonara.services.quality import backups

    intent = _intent(job)
    if intent.get("promoted") or intent.get("done") or intent.get("undone"):
        if not intent.get("promoted"):
            assets.remove_staging(job.id)
        return
    if job.state in ("running", "pausing"):
        job.step = "undoing"
        db.flush()
    candidate = db.get(QualityUpgradeCandidate, job.candidate_id) if job.candidate_id else None
    download = (
        db.get(DownloadJob, _uuid(intent.get("download_job_id"))) if intent.get("download_job_id") else None
    )
    if download is not None and download.state in DOWNLOAD_ACTIVE:
        acquisition.cancel(db, download)
    new_id = _uuid(intent.get("new_audio_file_id"))
    library_id = candidate.audio_file_id if candidate is not None and candidate.source == "library" else None
    new = db.get(AudioFile, new_id) if new_id is not None and new_id != library_id else None
    if new is not None or intent.get("attach_temp"):
        assets.discard_attached(db, new, temp=intent.get("attach_temp"),  # type: ignore[arg-type]
                                root_id=_uuid(intent.get("attach_root_id")))  # fmt: skip
    previous = _uuid(intent.get("previous_audio_file_id"))
    if intent.get("pinned_current") and job.track_id is not None:
        track = db.get(Track, job.track_id)
        if track is not None and track.preferred_audio_file_id == previous:
            track.preferred_audio_file_id = _uuid(intent.get("previous_pin"))
            from sonara.services.library import catalog

            catalog.refresh_availability(db, [track.id])
    backup = db.get(AudioBackup, _uuid(intent.get("backup_id"))) if intent.get("backup_id") else None
    if backup is not None and backup.job_id == job.id and backup.state in ("verified", "failed"):
        audio = db.get(AudioFile, backup.audio_file_id) if backup.audio_file_id else None
        if audio is not None and audio.status == "present":
            try:
                backups._remove_copy(db, backup, actor=None, reason="The upgrade it was made for was undone")
                backup.state, backup.deleted_at = "deleted", utcnow()
                history.record(db, "backup_deleted", track=backup.track_id, audio_file_id=backup.audio_file_id,
                               details={"backup_id": backup.id, "reason": "upgrade_undone"})  # fmt: skip
                backups.publish_updated(db, backup)
            except Exception:  # the copy stays (an outage): harmless, a cleanup removes it later
                logger.info("undone upgrade: backup kept", extra={"backup_id": str(backup.id)})
    job.intent = {**intent, "undone": True, "attach_temp": None}
    db.flush()
    db.commit()
    assets.remove_staging(job.id)


def _ended_long_ago(state: str, finished_at: Any, updated_at: Any, before: Any) -> bool:
    """Whether no worker can still be inside the job: failed (its handler returned, or reconcile gave up on a dead
    worker), or cancelled longer ago than a worker goes without a checkpoint (a running handler undoes a cancel
    itself at its next one)."""
    return state == "failed" or (finished_at or updated_at) < before


def _abandoned(before: Any) -> tuple[Any, ...]:
    """Upgrade jobs that ended without undoing what they started (failed, or cancelled before ``before``)."""
    from sqlalchemy import func

    return (QualityJob.kind == "upgrade", QualityJob.state.in_(("failed", "cancelled")),
            QualityJob.intent["undone"].is_(None), QualityJob.intent["promoted"].is_(None),
            QualityJob.intent["done"].is_(None),
            (QualityJob.state == "failed") | (func.coalesce(QualityJob.finished_at, QualityJob.updated_at) < before))  # fmt: skip


def leftovers(db: Session) -> bool:
    """Whether :func:`sweep` has anything to do: an abandoned upgrade job, a backup a rollback left ``restoring`` or
    a staging folder. The cheap guard the ``quality.reconcile`` pass checks (indexed lookups and one folder listing)."""
    from sqlalchemy import exists

    if db.scalar(select(exists().where(*_abandoned(utcnow() - jobs.STALE_AFTER)))):
        return True
    if db.scalar(select(exists().where(AudioBackup.state == "restoring"))):
        return True
    with contextlib.suppress(OSError):
        root = assets.staging_root()
        return root.is_dir() and any(root.iterdir())
    return False


def sweep(db: Session, *, limit: int = 50) -> int:
    """Undo what failed or cancelled upgrades left behind (a job cancelled while it waited never runs its handler
    again; a job reconcile gave up on never undid itself), reset backups a dead rollback left ``restoring``, and remove
    staging folders of jobs that ended. Returns how many jobs were cleaned up. Commits (called by the upgrade handler,
    the ``quality.reconcile`` pass when :func:`leftovers` says so, and the ``quality.backups`` pass, never inside
    someone else's transaction)."""
    cleaned = 0
    before = utcnow() - jobs.STALE_AFTER
    for job in db.scalars(select(QualityJob).where(*_abandoned(before))
                          .order_by(QualityJob.finished_at.desc().nulls_last()).limit(limit)):  # fmt: skip
        try:
            _undo(db, job)
            cleaned += 1
        except Exception:
            db.rollback()
            logger.exception("upgrade leftovers not cleaned", extra={"job_id": str(job.id)})
    for backup in db.scalars(select(AudioBackup).where(AudioBackup.state == "restoring").limit(limit)):
        if backup.audio_file_id is not None and jobs.active(db, track_key(backup.track_id)) is None:
            audio = db.get(AudioFile, backup.audio_file_id)
            backup.state = "restored" if audio is not None and audio.status == "present" else "verified"
    db.commit()
    root = assets.staging_root()
    with contextlib.suppress(OSError):
        if root.exists():
            for folder in root.iterdir():
                try:
                    job_id = uuid.UUID(hex=folder.name)
                except ValueError:
                    continue
                row = db.execute(select(QualityJob.state, QualityJob.finished_at, QualityJob.updated_at)
                                 .where(QualityJob.id == job_id)).first()  # fmt: skip
                if row is None or (row.state not in JOB_ACTIVE
                                   and _ended_long_ago(row.state, row.finished_at, row.updated_at, before)):  # fmt: skip
                    shutil.rmtree(folder, ignore_errors=True)
    return cleaned


__all__ = ["ORIGIN_KIND", "STRATEGIES", "cancel", "leftovers", "on_download_finished", "start", "sweep"]
