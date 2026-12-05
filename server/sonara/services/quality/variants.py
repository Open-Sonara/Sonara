"""QS: the streaming variant lifecycle around a promotion (§52.27). QL calls :func:`on_promotion` in its
``refreshing`` step: request the variant profiles for the new asset (``audio_variants.origin`` "upgrade"), optionally
keep serving the previous asset's variants until the new ones are ready, retire the old ones after a grace period and
delete their objects through the existing paths; replication never copies outdated variants; reuse
``storage.variant_generated``; history ``variant_regenerated``.

Job kind registered here: ``variant_refresh`` (``params``: ``{"old_audio_file_id", "new_audio_file_id"}``; job key
``quality:variants:<new audio_file_id>``). It runs in three phases kept in ``result.phase``:

1. ``generating``: the profiles the previous asset had (and every enabled profile when ``variants_on_import`` is on)
   are requested for the new asset through ``storage.variants.request`` (which skips current variants, so a rollback
   to an asset whose variants still exist generates nothing again). The job waits (``waiting_for`` "storage", checked
   every :data:`POLL`) while they're made by Storage's own ``storage.variants`` task, within its daily limit, at most
   :data:`MAX_WAIT`. Meanwhile a stream of the new asset for a profile it has no current variant of may be sent the
   previous asset's current variant (:func:`previous_source`, unless ``serve_previous`` was false), instead of an
   on-demand transcode.
2. ``grace``: once the new variants are made (or failed), history ``variant_regenerated``; the previous variants are
   kept for :func:`grace_period` (at least an hour, and at least the longest signed-link lifetime of the locations
   holding them: a stream started on an old link can finish).
3. retirement: the variants of the previous asset (unless it's the track's preferred asset again, after a rollback)
   and of the track's retired assets are deleted with ``storage.variants.delete_variant``: their local files, their
   copies' objects (only ever variant objects) and their rows. Never an original.

A storage outage never raises out of :func:`on_promotion`; variants that can't be made now are made later by Storage's
own retries and sweep. A rollback supersedes a refresh that would retire the asset coming back.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, AudioVariant, MediaAssetLocation, QualityJob, StorageLocation, Track
from sonara.models.quality import JOB_ACTIVE
from sonara.services.quality import jobs

logger = logging.getLogger("sonara.quality.variants")

KIND = "variant_refresh"
POLL = timedelta(minutes=10)
MAX_WAIT = timedelta(days=7)
GRACE_MIN = timedelta(hours=1)
_LIVE = ("present", "outdated", "pending", "generating")


def job_key(audio_file_id: uuid.UUID | str) -> str:
    """``quality:variants:<audio_file_id>`` (the asset whose variants are being made)."""
    return f"quality:variants:{audio_file_id}"


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


# --- starting -------------------------------------------------------------------------------------------------------


def on_promotion(db: Session, old_file_id: uuid.UUID | None, new_file_id: uuid.UUID, *,
                 origin: dict[str, Any] | None = None, serve_previous: bool = True) -> None:  # fmt: skip
    """Called by QL after a new asset became preferred (``old_file_id`` None: there was none). Must not raise for a
    storage outage (variants are regenerated later); raises ``NotSupported`` until built, which QL treats as "no
    variant work" and goes on. ``serve_previous`` (default true): the previous asset's current variants may be sent
    while the new asset's are made. Nothing is generated or deleted here: a ``variant_refresh`` job does it."""
    try:
        with db.begin_nested():
            _start(db, old_file_id, new_file_id, origin=origin, serve_previous=serve_previous)
    except Exception:
        logger.warning("variant refresh not started; variants are made later", exc_info=True,
                       extra={"audio_file_id": str(new_file_id)})  # fmt: skip


def _start(db: Session, old_file_id: uuid.UUID | None, new_file_id: uuid.UUID, *, origin: dict[str, Any] | None,
           serve_previous: bool) -> QualityJob | None:  # fmt: skip
    new = db.get(AudioFile, new_file_id)
    if new is None:
        return None
    # A rollback brings back an asset a refresh may be about to retire the variants of: that refresh stops.
    for stale in db.scalars(select(QualityJob).where(
            QualityJob.kind == KIND, QualityJob.state.in_(JOB_ACTIVE),
            QualityJob.params["old_audio_file_id"].astext == str(new_file_id))):  # fmt: skip
        stale.state, stale.finished_at = "cancelled", utcnow()
        stale.error = "Superseded: the asset whose variants it would retire is preferred again."
    old = old_file_id if old_file_id is not None and old_file_id != new_file_id else None
    if not _profiles_for(db, old) and not _has_variants(db, old):
        return None  # no variants to make and none to retire: no job
    params = {"old_audio_file_id": str(old) if old else None, "new_audio_file_id": str(new_file_id),
              "serve_previous": bool(serve_previous)}  # fmt: skip
    job, created = jobs.create(db, KIND, user=None, track_id=new.track_id, audio_file_id=new.id, params=params,
                               job_key=job_key(new.id), origin=origin)  # fmt: skip
    if not created and old is not None and str(old) != (job.params or {}).get("old_audio_file_id"):
        # promoted again while a refresh of it runs: the earlier previous asset is retired anyway (a retired asset
        # of the track), the newest previous one is what may still be served
        job.params = {**(job.params or {}), "old_audio_file_id": str(old)}
    return job


def _has_variants(db: Session, audio_file_id: uuid.UUID | None) -> bool:
    if audio_file_id is None:
        return False
    return (
        db.scalar(select(AudioVariant.id).where(AudioVariant.audio_file_id == audio_file_id).limit(1))
        is not None
    )


def _profiles_for(db: Session, old_id: uuid.UUID | None) -> list[str]:
    """The profiles the new asset needs: those the previous asset had (or was getting), plus every enabled profile
    when ``variants_on_import`` is on; only enabled ones, and none while variants are off."""
    from sonara.services.storage import variants as stored

    current = stored.settings(db)
    if not current.variants_enabled:
        return []
    enabled = [p.key for p in current.variant_profiles if p.enabled]
    wanted: set[str] = set(enabled) if current.variants_on_import else set()
    if old_id is not None:
        wanted |= set(db.scalars(select(AudioVariant.profile_key).where(AudioVariant.audio_file_id == old_id,
                                                                        AudioVariant.state.in_(_LIVE))))  # fmt: skip
    return [k for k in enabled if k in wanted]


# --- serving the previous variants ----------------------------------------------------------------------------------


def previous_source(db: Session, audio_file_id: uuid.UUID, profile_key: str) -> AudioFile | None:
    """While ``audio_file_id``'s refresh is making its variants: the previous asset when it has a current variant of
    ``profile_key`` (``streaming.respond`` sends that variant instead of an on-demand transcode); None otherwise. One
    indexed lookup (the active job key)."""
    job = jobs.active(db, job_key(audio_file_id))
    if job is None or job.kind != KIND or (job.result or {}).get("phase") not in (None, "generating"):
        return None
    params = job.params or {}
    old_id = _uuid(params.get("old_audio_file_id"))
    if old_id is None or not params.get("serve_previous", True):
        return None
    old = db.get(AudioFile, old_id)
    if old is None or old.track_id != job.track_id:
        return None
    from sonara.services.storage import variants as stored

    return old if stored.best_for(db, old.id, profile_key) is not None else None


# --- the job --------------------------------------------------------------------------------------------------------


def grace_period(db: Session, audio_file_ids: list[uuid.UUID]) -> timedelta:
    """How long old variants are kept once the new ones are ready: :data:`GRACE_MIN`, or the longest signed-link
    lifetime (``url_expiry_s``) among the locations holding copies of them."""
    if not audio_file_ids:
        return GRACE_MIN
    longest = db.scalar(
        select(StorageLocation.url_expiry_s)
        .join(MediaAssetLocation, MediaAssetLocation.location_id == StorageLocation.id)
        .join(AudioVariant, AudioVariant.id == MediaAssetLocation.asset_id)
        .where(MediaAssetLocation.asset_type == "variant", MediaAssetLocation.state != "deleted",
               AudioVariant.audio_file_id.in_(audio_file_ids))
        .order_by(StorageLocation.url_expiry_s.desc())
        .limit(1)
    )  # fmt: skip
    return max(GRACE_MIN, timedelta(seconds=int(longest or 0)))


def _when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


@jobs.handler(KIND)
def _refresh(db: Session, job: QualityJob) -> dict[str, Any]:
    from sonara.services.storage import variants as stored

    params = job.params or {}
    result = dict(job.result or {})
    new_id = _uuid(params.get("new_audio_file_id"))
    old_id = _uuid(params.get("old_audio_file_id"))
    new = db.get(AudioFile, new_id) if new_id else None
    now = utcnow()
    phase = result.get("phase")
    if phase is None:
        requested: dict[str, int] = {}
        if new is not None and new.status == "present":
            for key in _profiles_for(db, old_id):
                try:
                    with db.begin_nested():
                        requested[key] = stored.request(db, [new.id], key, origin="upgrade")
                except Exception as exc:  # variants switched off or the profile removed meanwhile
                    logger.info("variant not requested", extra={"profile": key, "error": str(exc)})
        result.update(phase="generating", profiles=sorted(requested), started_at=now.isoformat())
        phase = "generating"
    if phase == "generating":
        profiles = list(result.get("profiles") or [])
        rows = list(db.scalars(select(AudioVariant).where(AudioVariant.audio_file_id == new_id,
                                                          AudioVariant.profile_key.in_(profiles)))) if new_id else []  # fmt: skip
        busy = [v for v in rows if v.state in ("pending", "generating")]
        started = _when(result.get("started_at")) or now
        if busy and now - started < MAX_WAIT:
            jobs.wait(
                db, job, "storage", retry_at=now + POLL, detail="Making the new asset's streaming variants."
            )
            return result
        made = sorted(v.profile_key for v in rows if new is not None and stored.is_current(
            v, new, stored.profile(db, v.profile_key)))  # fmt: skip
        failed = sorted(set(profiles) - set(made))
        if new is not None and new.track_id is not None:
            from sonara.services.quality import history

            history.record(db, "variant_regenerated", track=new.track_id, audio_file_id=new.id, origin=job.origin,
                           outcome="failed" if failed and not made else "ok",
                           details={"profiles": made, "not_made": failed,
                                    "previous_audio_file_id": str(old_id) if old_id else None})  # fmt: skip
        until = now + grace_period(db, _retire_targets(db, job.track_id, old_id, new_id))
        result.update(phase="grace", made=made, not_made=failed, grace_until=until.isoformat())
        jobs.wait(
            db,
            job,
            "storage",
            retry_at=until,
            detail="Keeping the previous variants for streams in progress.",
        )
        return result
    if phase == "grace":
        until = _when(result.get("grace_until")) or now
        if now < until:
            jobs.wait(db, job, "storage", retry_at=until,
                      detail="Keeping the previous variants for streams in progress.")  # fmt: skip
            return result
        retired = 0
        for target in _retire_targets(db, job.track_id, old_id, new_id):
            for variant in list(db.scalars(select(AudioVariant).where(AudioVariant.audio_file_id == target))):
                stored.delete_variant(db, variant)
                retired += 1
        db.flush()
        result.update(phase="done", retired=retired)
    return result


def _retire_targets(db: Session, track_id: uuid.UUID | None, old_id: uuid.UUID | None,
                    new_id: uuid.UUID | None) -> list[uuid.UUID]:  # fmt: skip
    """Whose variants retire: the previous asset unless it's the track's preferred (primary) asset again, and the
    track's retired assets (never streamed; leftovers of earlier promotions). Never the new asset."""
    track = db.get(Track, track_id) if track_id else None
    primary = track.primary_audio_file_id if track is not None else None
    out: list[uuid.UUID] = []
    if old_id is not None and old_id not in (primary, new_id):
        out.append(old_id)
    if track is not None:
        for retired_id in db.scalars(select(AudioFile.id).where(AudioFile.track_id == track.id,
                                                                AudioFile.status == "retired")):  # fmt: skip
            if retired_id not in out and retired_id not in (primary, new_id):
                out.append(retired_id)
    return out


__all__ = [
    "GRACE_MIN",
    "KIND",
    "MAX_WAIT",
    "POLL",
    "grace_period",
    "job_key",
    "on_promotion",
    "previous_source",
]
