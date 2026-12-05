"""QC: what Sonara Flow sees of Quality (§52.34-52.35). The hook events and their trigger descriptions are registered
by the foundation (``events.HOOK``, ``flow/nodes/triggers.py`` group "Quality"); QC adds entity fields, conditions
and the actions in ``flow/nodes/actions_quality.py`` (shared-asset actions declare ``permission="quality.manage"`` and
``scopes=("system",)``, QD18), delegating to the owning services. Quality jobs started by a step carry its origin
(``jobs.create`` takes it from ``flow_origin()``), so upgrades completing inside a workflow obey the recursion limits.

Everything here reads what the owning parts stored: the tier and compliance are QP's ``recording_quality_status``
(the evaluator's last assessment of the recording's best present asset under its effective profile), integrity is the
asset's ``integrity_status`` (QA), authenticity the analysis verdict (a manager's override wins), ``upgrade_available``
and ``monitoring`` are QU's flags. Unknown values are ``None`` (a condition's "does not exist"), never guessed.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from sonara.models import AudioBackup, QualityJob, QualityUpgradeCandidate, RecordingQualityStatus, User

KEYS = ("tier_key", "tier_kind", "compliance", "temporary", "accepted_permanently", "integrity_status",
        "authenticity", "lossless", "verified_lossless", "codec", "bitrate_kbps", "sample_rate_hz", "bit_depth",
        "effective_bit_depth", "upgrade_available", "monitoring", "watched", "verified_backup", "profile_id",
        "assessed_at")  # fmt: skip


def entity(db: Session, track_id: uuid.UUID) -> dict[str, Any]:
    """The quality fields of a recording for Flow conditions: ``{"tier_key", "tier_kind", "compliance", "temporary",
    "integrity_status", "authenticity", "lossless", "verified_lossless", "codec", "bitrate_kbps", "sample_rate_hz",
    "bit_depth", "upgrade_available", "monitoring"}``, plus ``accepted_permanently``, ``effective_bit_depth``
    (measured), ``watched`` (an active watchlist entry), ``verified_backup`` (a verified backup of one of its assets
    exists), ``profile_id`` and ``assessed_at``. A recording Quality never assessed has ``compliance`` None."""
    from sonara.models import AudioBackup, AudioFile, QualityWatch, RecordingQualityStatus, Track
    from sonara.services.quality import facts as quality_facts

    out: dict[str, Any] = dict.fromkeys(KEYS)
    track = db.get(Track, track_id)
    if track is None:
        return out
    status = _current_status(db, track_id, db.get(RecordingQualityStatus, track_id))
    if status is not None:
        out.update({"tier_key": status.tier_key, "tier_kind": status.tier_kind, "compliance": status.compliance,
                    "temporary": status.temporary, "accepted_permanently": status.accepted_permanently,
                    "upgrade_available": status.upgrade_available, "monitoring": status.monitoring,
                    "profile_id": str(status.profile_id) if status.profile_id else None,
                    "assessed_at": status.assessed_at.isoformat() if status.assessed_at else None})  # fmt: skip
    else:
        out.update({"temporary": False, "accepted_permanently": False, "upgrade_available": False,
                    "monitoring": "off"})  # fmt: skip
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is not None:
        facts = quality_facts.for_files(db, [audio.id]).get(audio.id)
        out.update({"integrity_status": audio.integrity_status or "unknown", "codec": audio.codec,
                    "bitrate_kbps": audio.bitrate_kbps, "sample_rate_hz": audio.sample_rate_hz,
                    "bit_depth": audio.bit_depth})  # fmt: skip
        if facts is not None:
            out.update({"lossless": facts.lossless.value, "authenticity": facts.authenticity.value,
                        "verified_lossless": quality_facts.verified_lossless(facts),
                        "effective_bit_depth": facts.effective_bit_depth.value
                        if facts.effective_bit_depth.provenance == "measured" else None})  # fmt: skip
    out["watched"] = bool(db.scalar(select(exists().where(QualityWatch.track_id == track_id,
                                                          QualityWatch.status == "active"))))  # fmt: skip
    out["verified_backup"] = bool(db.scalar(select(exists().where(AudioBackup.track_id == track_id,
                                                                  AudioBackup.state == "verified"))))  # fmt: skip
    return out


def _current_status(db: Session, track_id: uuid.UUID, row: RecordingQualityStatus | None,
                    ) -> RecordingQualityStatus | None:  # fmt: skip
    """The recording's status row, assessed again first when it's out of date the way ``GET /tracks/{id}/quality``
    does it (QP's ``status.refresh``): a dirty row (its files, analysis or profile changed), or no row yet while a
    shared profile applies (a track imported since the last housekeeping pass). In a savepoint, so a workflow's
    condition never leaves a half-written assessment behind."""
    from sonara.models import RecordingQualityStatus
    from sonara.services.quality import profiles
    from sonara.services.quality import status as quality_status
    from sonara.services.quality.base import NotSupported

    try:
        if row is None and profiles.effective(db, [track_id])[track_id].profile_id is None:
            return None
        if row is not None and not row.dirty:
            return row
        with db.begin_nested():
            quality_status.refresh(db, [track_id])
    except NotSupported:
        return row
    return db.get(RecordingQualityStatus, track_id)


def visible_to(db: Session, viewer: User | None, track_id: uuid.UUID | None) -> bool:
    """Whether a workflow's owner may see a quality row about this track: system workflows always; people need
    ``quality.use`` and must be able to see the track (content restrictions)."""
    from sonara.models import Track

    if viewer is None:
        return True
    if not viewer.has_permission("quality.use"):
        return False
    if track_id is None:
        return True
    return db.scalar(select(Track.id).where(Track.id == track_id)) is not None


def candidate_values(candidate: QualityUpgradeCandidate) -> dict[str, Any]:
    """The ``quality_candidate`` entity (``candidate_id``): a possible better asset QU found. Provider qualities are
    what the provider claims until the file is downloaded and measured."""
    improvement = candidate.improvement or {}
    return {"id": str(candidate.id), "track_id": str(candidate.track_id), "state": candidate.state,
            "source": candidate.source, "provider": candidate.provider, "title": candidate.title,
            "codec": (candidate.claimed or {}).get("codec"), "lossless": (candidate.claimed or {}).get("lossless"),
            "bitrate_kbps": (candidate.claimed or {}).get("bitrate_kbps"),
            "eligible": improvement.get("eligible"), "requires_approval": improvement.get("requires_approval"),
            "tier_steps": improvement.get("tier_steps"), "rejected_permanently": candidate.rejected_permanently,
            "created_at": candidate.created_at.isoformat() if candidate.created_at else None}  # fmt: skip


def backup_values(backup: AudioBackup, *, locations: bool = True) -> dict[str, Any]:
    """The ``quality_backup`` entity (``backup_id``): a protected copy of a replaced asset (no paths or keys).
    ``locations``: the location's name, only for viewers who see storage locations (``backups.sees_locations``)."""
    return {"id": str(backup.id), "track_id": str(backup.track_id) if backup.track_id else None,
            "audio_file_id": str(backup.audio_file_id) if backup.audio_file_id else None, "state": backup.state,
            "protection": backup.protection, "reason": backup.reason, "location_name": backup.location_name if locations else None,
            "size_bytes": backup.size_bytes, "original_tier": backup.original_tier, "verify_ok": backup.verify_ok,
            "verified_at": backup.verified_at.isoformat() if backup.verified_at else None,
            "retain_until": backup.retain_until.isoformat() if backup.retain_until else None,
            "created_at": backup.created_at.isoformat() if backup.created_at else None}  # fmt: skip


def job_values(job: QualityJob) -> dict[str, Any]:
    """The ``quality_job`` entity (``quality_job_id``)."""
    return {"id": str(job.id), "kind": job.kind, "state": job.state, "step": job.step, "waiting_for": job.waiting_for,
            "track_id": str(job.track_id) if job.track_id else None,
            "candidate_id": str(job.candidate_id) if job.candidate_id else None, "error": job.error,
            "created_at": job.created_at.isoformat() if job.created_at else None,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None}  # fmt: skip


def searches_left(db: Session) -> int | None:
    """Provider searches Quality's own budget still allows today (QU's ``monitor.budget``); None while it isn't
    built."""
    from sonara.services.quality import monitor
    from sonara.services.quality.base import NotSupported

    try:
        value = monitor.budget(db).get("searches_left")
    except NotSupported:
        return None
    return int(value) if isinstance(value, int | float) else None


def backup_room_bytes(db: Session) -> int | None:
    """Room left under the backup quota (``quality.backup_quota_gb``; None: no separate quota): the quota minus the
    size of live backups."""
    from sonara.models import AudioBackup
    from sonara.models.quality import BACKUP_LIVE
    from sonara.services.quality.base import settings

    quota = settings(db).backup_quota_gb
    if not quota:
        return None
    used = db.scalar(select(func.coalesce(func.sum(AudioBackup.size_bytes), 0))
                     .where(AudioBackup.state.in_(BACKUP_LIVE))) or 0  # fmt: skip
    return max(0, quota * 1024**3 - int(used))


__all__ = ["KEYS", "backup_room_bytes", "backup_values", "candidate_values", "entity", "job_values", "searches_left",
           "visible_to"]  # fmt: skip
