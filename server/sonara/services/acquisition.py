"""Acquisition manager: authorized sources, durable download jobs and the import pipeline.

Pipeline: queued → resolving (metadata, authorization, limits, dedupe) → downloading (isolated work
dir) → verifying (readable audio) → importing (tag, organize, atomic move, catalog) → completed.
Transient failures retry with exponential backoff; unavailable media and policy violations fail
immediately with a typed reason so "unavailable" is never confused with "processing failed".
"""

from __future__ import annotations

import contextlib
import logging
import os
import random
import shutil
import socket
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import mutagen
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.ids import uuid7
from sonara.core.paths import safe_join
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import (
    AcquisitionSource,
    AudioFile,
    DownloadJob,
    ImportBatch,
    ImportEntry,
    LibraryRoot,
    Notification,
    Playlist,
    Track,
    User,
)
from sonara.models.acquisition import ACTIVE_JOB_STATES, TERMINAL_JOB_STATES
from sonara.providers.acquisition import registry
from sonara.providers.acquisition.base import (
    SINGLE_KINDS,
    AcquisitionError,
    InvalidSource,
    MediaInfo,
    Progress,
    SourceRef,
)
from sonara.providers.acquisition.youtube import guess_artist_title
from sonara.services import acquisition_log, audit
from sonara.services.library import organize
from sonara.services.library.tags import AudioUnavailable, UnreadableAudio, read_metadata
from sonara.services.settings import AcquisitionSettings, BackgroundSettings, LibrarySettings, get_group
from sonara.services.storage import media as storage_media
from sonara.services.storage import routing as storage_routing
from sonara.services.storage.base import ProviderUnavailable, QuotaExceeded, ReadOnlyLocation, StorageError
from sonara.services.versions import upload_source
from sonara.services.versions.upload_source import EditSource
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

RUNNING_STATES = ("resolving", "downloading", "verifying", "importing")
STALE_AFTER = timedelta(minutes=10)
REENQUEUE_AFTER = timedelta(minutes=2)
_UNAVAILABLE_AVAILABILITY = {"private", "needs_auth", "subscriber_only", "premium_only"}
_LOCK_KEY = 0x53_4F_4E_41_44_4C  # "SONADL"


def settings(db: Session) -> AcquisitionSettings:
    return get_group(db, "acquisition", AcquisitionSettings)


def destination_root(db: Session, cfg: AcquisitionSettings) -> LibraryRoot:
    root = None
    if cfg.destination_root_id:
        with contextlib.suppress(ValueError):
            root = db.get(LibraryRoot, uuid.UUID(cfg.destination_root_id))
    if root is None:
        root = db.scalar(
            select(LibraryRoot).where(LibraryRoot.managed.is_(True), LibraryRoot.enabled.is_(True)).limit(1)
        )
    if root is None or not root.managed or root.read_only or not root.enabled:
        raise ValidationFailed(
            {"destination_root_id": ["add an enabled, writable *managed* library to store acquired music"]}
        )
    return root


# --- authorized sources -----------------------------------------------------------------------------------------


def list_sources(db: Session) -> list[AcquisitionSource]:
    return list(
        db.scalars(
            select(AcquisitionSource)
            .where(AcquisitionSource.revoked_at.is_(None))
            .order_by(AcquisitionSource.created_at.desc())
        )
    )


def grant_source(
    db: Session, actor: User, *, url: str | None, scope_type: str, label: str, notes: str, ip: str | None,
    provider: str = "youtube",
) -> AcquisitionSource:  # fmt: skip
    if scope_type == "provider":
        try:
            provider_id, value = registry.get(provider).id, "*"
        except InvalidSource as exc:
            raise ValidationFailed({"provider": [str(exc)]}) from exc
    else:
        if not url:
            raise ValidationFailed(
                {"url": ["a link to the video, track, playlist, channel or feed is required"]}
            )
        try:
            found, ref = registry.parse(url)
        except InvalidSource as exc:
            if scope_type != "channel" or not url.strip().lower().startswith(("http://", "https://")):
                raise ValidationFailed({"url": [str(exc)]}) from exc
            from sonara.providers.acquisition.direct import FeedProvider

            try:  # a pasted feed address: authorize the feed's enclosures
                ref = FeedProvider.channel(url)
            except InvalidSource:
                raise ValidationFailed({"url": [str(exc)]}) from exc
            found = registry.get("feeds")
        provider = found.id
        if ref.kind != scope_type:
            raise ValidationFailed({"url": [f"this link is a {ref.kind}, not a {scope_type}"]})
        provider_id, value = provider, ref.id
    db.execute(
        insert(AcquisitionSource)
        .values(
            id=uuid7(),
            provider=provider_id,
            scope_type=scope_type,
            scope_value=value,
            label=label.strip()[:200]
            or (f"All of {registry.get(provider_id).name}" if value == "*" else value),
            notes=notes.strip()[:2000],
            granted_by_id=actor.id,
        )
        .on_conflict_do_nothing()
    )
    source = db.scalar(
        select(AcquisitionSource).where(
            AcquisitionSource.provider == provider_id,
            AcquisitionSource.scope_type == scope_type,
            AcquisitionSource.scope_value == value,
            AcquisitionSource.revoked_at.is_(None),
        )
    )
    assert source is not None
    audit.record(db, "acquisition.source_grant", actor=actor, target_type="acquisition_source", target_id=source.id,
                 ip_address=ip, details={"provider": provider_id, "scope": scope_type, "value": value})  # fmt: skip
    return source


def revoke_source(db: Session, actor: User, source_id: uuid.UUID, ip: str | None) -> None:
    source = db.get(AcquisitionSource, source_id)
    if source is None or source.revoked_at is not None:
        raise NotFound("Authorized source not found.")
    source.revoked_at = utcnow()
    audit.record(db, "acquisition.source_revoke", actor=actor, target_type="acquisition_source",
                 target_id=source.id, ip_address=ip)  # fmt: skip


def _grants(db: Session, provider: str) -> list[AcquisitionSource]:
    return list(
        db.scalars(
            select(AcquisitionSource).where(
                AcquisitionSource.provider == provider, AcquisitionSource.revoked_at.is_(None)
            )
        )
    )


def authorization(
    db: Session, ref: SourceRef, *, channel_id: str | None = None, via_playlist: str | None = None
) -> str | None:
    """Return the scope that authorizes ``ref`` ("video", "playlist", "channel", "provider") or None."""
    for grant in _grants(db, ref.provider):
        if grant.scope_type == "provider":
            return "provider"
        if grant.scope_type in ("video", "track") and grant.scope_value == ref.id:
            return grant.scope_type
        if grant.scope_type == "playlist" and via_playlist and grant.scope_value == via_playlist:
            return "playlist"
        if grant.scope_type == "channel" and channel_id and grant.scope_value == channel_id:
            return "channel"
    return None


def admin_any_source(db: Session, user: User | None) -> bool:
    """Whether ``user``'s own requests skip the authorized sources: someone who may authorize sources
    (``acquisition.manage``), while ``admins_any_source`` is on. Automatic requests (no person) never do."""
    return user is not None and user.has_permission("acquisition.manage") and settings(db).admins_any_source


def _requester_any_source(db: Session, job: DownloadJob) -> bool:
    if job.automatic:  # requested by an automation: the authorized sources always apply
        return False
    requester = db.get(User, job.requested_by_id) if job.requested_by_id else None
    return admin_any_source(db, requester)


def _could_be_authorized(db: Session, ref: SourceRef, via_playlist: str | None) -> bool:
    """Before the channel is known: authorized now, or a channel grant might apply after resolving."""
    if authorization(db, ref, via_playlist=via_playlist):
        return True
    return any(g.scope_type == "channel" for g in _grants(db, ref.provider))


# --- requests ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RequestResult:
    job: DownloadJob
    created: bool


def existing_audio(db: Session, source_key: str) -> AudioFile | None:
    return db.scalar(
        select(AudioFile).where(AudioFile.source_key == source_key, AudioFile.status == "present").limit(1)
    )


def request(
    db: Session,
    user: User | None,
    url: str,
    *,
    target_playlist_id: uuid.UUID | None = None,
    import_entry_id: uuid.UUID | None = None,
    via_playlist_id: str | None = None,
    priority: int = 0,
    title_hint: str | None = None,
    artist_hint: str | None = None,
    force_approval: bool = False,
    subscription_entry_id: uuid.UUID | None = None,
    media: str = "audio",
    automatic: bool = False,
    origin: dict[str, object] | None = None,
    split: dict[str, bool] | None = None,
) -> RequestResult:
    """Queue (or bring back) the download of one video or track.

    ``automatic``: an automation (Sonara Flow) asks, not a person. The authorized sources then always apply, even
    when ``user`` (the workflow's owner) may skip them (:func:`admin_any_source`); the job remembers it, so the
    check at download time applies the list too. While Sonara Collections' automatic acquisition is on, automatic
    requests also count against its shared limiter (so a workflow can't go past a collection's caps).

    ``origin`` (Phase 35): who asked beyond the person, kept on the job (``download_jobs.origin``): a collection's
    ``{"kind": "collection", "collection_id", "missing_recording_id", "automatic"}``, plus a Sonara Flow step's origin
    when a workflow asked. An identical download already on its way keeps its own origin.

    ``split`` (Phase 35, ``{"replace_in_playlist", "same_artist"}``): it's a whole album or mix, split it into tracks
    once it's in the library (:mod:`sonara.services.compilations.downloads`)."""
    cfg = settings(db)
    if not cfg.enabled:
        raise Forbidden("Acquisition is disabled in the server settings.")
    if automatic:
        from sonara.services.collections import limits as collection_limits

        # an automatic quality upgrade is always counted against the shared limiter (Phase 36, QD12)
        problem = collection_limits.automatic_problem(db, user.id if user is not None else None,
                                                      kind=str((origin or {}).get("kind") or "") or None)  # fmt: skip
        if problem:
            raise Conflict(problem, details={"reason": "limit"})
    try:
        provider, ref = registry.parse(url)
    except InvalidSource as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    if ref.kind not in SINGLE_KINDS:
        raise ValidationFailed(
            {"url": ["link a single video or track; import playlists from the Imports page"]}
        )
    if not ((not automatic and admin_any_source(db, user)) or _could_be_authorized(db, ref, via_playlist_id)):
        raise Forbidden(
            "This source is not authorized for acquisition. An administrator can authorize the video, its "
            "playlist or channel under Settings → Acquisition → Authorized sources.",
            details={"reason": "not_authorized"},
        )
    if media == "audio":
        destination_root(db, cfg)  # fail early with a helpful message if nothing can store the file
    split_options = None
    if split is not None:  # without the compilation importer it stays a plain download, and the job says why
        from sonara.services.compilations import downloads as split_downloads

        split_options = split_downloads.request_options(
            db, user, media=media, playlist_id=target_playlist_id,
            replace_in_playlist=split.get("replace_in_playlist", True), same_artist=split.get("same_artist", False),
        )  # fmt: skip
    job_key = f"acquire:{ref.key}" if media == "audio" else f"acquire-video:{ref.key}"
    existing = db.scalar(
        select(DownloadJob).where(DownloadJob.job_key == job_key, DownloadJob.state.in_(ACTIVE_JOB_STATES))
    )
    if existing is not None:
        return RequestResult(existing, False)

    can_approve = user is not None and user.has_permission("acquisition.approve")
    needs_approval = force_approval or (cfg.require_approval and not can_approve)
    state = "awaiting_approval" if needs_approval else "queued"
    have = existing_audio(db, f"{ref.provider}:{ref.kind}:{ref.id}") if media == "audio" else None
    if media == "video":
        from sonara.models import VideoFile

        if db.scalar(select(VideoFile.id).where(VideoFile.source_key == f"{ref.provider}:{ref.kind}:{ref.id}",
                                                VideoFile.status == "present")) is not None:  # fmt: skip
            state = "skipped"
    if have is not None:
        state = "skipped"
    # One row per source: an earlier attempt (finished, failed or cancelled) is brought back instead of adding
    # another, so subscriptions and retries never pile up copies of the same download.
    earlier = list(db.scalars(
        select(DownloadJob).where(DownloadJob.job_key == job_key)
        .order_by(DownloadJob.created_at.desc(), DownloadJob.id.desc())
    ))  # fmt: skip
    if earlier:
        job = earlier[0]
        for duplicate in earlier[1:]:
            db.delete(duplicate)
        now = utcnow()
        values: dict[str, object] = {
            "state": state, "failure_kind": None, "provider": provider.id, "source_kind": ref.kind,
            "source_id": ref.id, "source_url": ref.canonical_url, "via_playlist_id": via_playlist_id,
            "requested_by_id": user.id if user else None, "import_entry_id": import_entry_id,
            "target_playlist_id": target_playlist_id, "subscription_entry_id": subscription_entry_id,
            "media": media, "priority": max(-10, min(10, priority)), "automatic": automatic, "origin": origin,
            "progress": None, "split": split_options, "bytes_done": None,
            "bytes_total": None, "speed_bps": None, "eta_s": None, "attempts": 0, "next_attempt_at": None,
            "worker_id": None, "heartbeat_at": now, "created_at": now, "started_at": None,
            "message": "Already in your library." if state == "skipped" else None,
            "result_track_id": have.track_id if have is not None else None,
            "finished_at": now if state == "skipped" else None,
        }  # fmt: skip
        if title_hint:
            values["title"] = title_hint[:500]
        if artist_hint:
            values["artist"] = artist_hint[:500]
        for key, value in values.items():
            setattr(job, key, value)
        db.flush()
        created = True
    else:
        job, created = _insert_job(
            db, job_key=job_key, state=state, provider_id=provider.id, ref=ref, title_hint=title_hint,
            artist_hint=artist_hint, via_playlist_id=via_playlist_id, user=user, import_entry_id=import_entry_id,
            target_playlist_id=target_playlist_id, subscription_entry_id=subscription_entry_id, media=media,
            priority=priority, have=have, automatic=automatic, origin=origin, split=split_options,
        )  # fmt: skip
        if not created:  # lost a race with an identical request
            return RequestResult(job, False)
    if have is not None and have.track_id:
        _link_result(db, job, have.track_id)
    _keep_flow_origin(job)
    acquisition_log.record(db, job, "requested")
    if state == "skipped":
        acquisition_log.record(db, job, "skipped")
    if state == "queued":
        dispatch.enqueue_after_commit(db, "acquisition.run", queue="acquisition", job_id=str(job.id))
    elif state == "awaiting_approval":
        notify_awaiting_approval(db)
    from sonara.services import hooks

    hooks.emit(db, "download.requested", {"job_id": str(job.id), "provider": provider.id, "state": state,
                                          "media": media, "title": job.title, "artist": job.artist})  # fmt: skip
    if state == "awaiting_approval":
        hooks.emit(db, "acquisition.approval_requested", {
            "job_id": str(job.id), "provider": provider.id, "media": media, "title": job.title,
            "artist": job.artist, "requested_by_id": str(user.id) if user else None,
        }, user_id=user.id if user else None)  # fmt: skip
    return RequestResult(job, created)


def _insert_job(
    db: Session,
    *,
    job_key: str,
    state: str,
    provider_id: str,
    ref: SourceRef,
    title_hint: str | None,
    artist_hint: str | None,
    via_playlist_id: str | None,
    user: User | None,
    import_entry_id: uuid.UUID | None,
    target_playlist_id: uuid.UUID | None,
    subscription_entry_id: uuid.UUID | None,
    media: str,
    priority: int,
    have: AudioFile | None,
    automatic: bool = False,
    origin: dict[str, object] | None = None,
    split: dict[str, object] | None = None,
) -> tuple[DownloadJob, bool]:
    """Insert a new job; ``(the active job with this key, False)`` when an identical request won the race."""
    job_id = uuid7()
    db.execute(
        insert(DownloadJob)
        .values(
            id=job_id,
            job_key=job_key,
            state=state,
            provider=provider_id,
            source_kind=ref.kind,
            source_id=ref.id,
            source_url=ref.canonical_url,
            title=(title_hint or "")[:500] or None,
            artist=(artist_hint or "")[:500] or None,
            via_playlist_id=via_playlist_id,
            requested_by_id=user.id if user else None,
            import_entry_id=import_entry_id,
            target_playlist_id=target_playlist_id,
            subscription_entry_id=subscription_entry_id,
            media=media,
            priority=max(-10, min(10, priority)),
            automatic=automatic,
            origin=origin,
            split=split,
            heartbeat_at=utcnow(),
            message="Already in your library." if have is not None or state == "skipped" else None,
            result_track_id=have.track_id if have is not None else None,
            finished_at=utcnow() if have is not None else None,
        )
        .on_conflict_do_nothing()
    )
    job = db.get(DownloadJob, job_id)
    if job is not None:
        return job, True
    existing = db.scalar(
        select(DownloadJob).where(DownloadJob.job_key == job_key, DownloadJob.state.in_(ACTIVE_JOB_STATES))
    )
    assert existing is not None
    return existing, False


def get_job(db: Session, job_id: uuid.UUID) -> DownloadJob:
    job = db.get(DownloadJob, job_id)
    if job is None:
        raise NotFound("Download not found.")
    return job


def approve(db: Session, job: DownloadJob) -> DownloadJob:
    if job.state != "awaiting_approval":
        raise Conflict("Only downloads awaiting approval can be approved.")
    job.state, job.heartbeat_at = "queued", utcnow()
    dispatch.enqueue_after_commit(db, "acquisition.run", queue="acquisition", job_id=str(job.id))
    db.flush()
    return job


def cancel(db: Session, job: DownloadJob) -> DownloadJob:
    if job.state in ACTIVE_JOB_STATES:
        job.state, job.failure_kind, job.finished_at = "cancelled", "cancelled", utcnow()
        job.message = "Cancelled."
        db.flush()
        acquisition_log.record(db, job, "cancelled")
    return job


def retry(db: Session, job: DownloadJob, *, automatic: bool = False) -> DownloadJob:
    """Queue a failed or cancelled download again. ``automatic``: an automation re-queues it, so from now on the
    authorized sources apply to it whoever asked first (see :func:`request`)."""
    if job.state not in ("failed", "cancelled"):
        raise Conflict("Only failed or cancelled downloads can be retried.")
    if db.scalar(
        select(DownloadJob.id).where(
            DownloadJob.job_key == job.job_key, DownloadJob.state.in_(ACTIVE_JOB_STATES)
        )
    ):
        raise Conflict("This item is already queued.")
    acquisition_log.record(db, job, "retried", by_hand=True)
    job.state, job.failure_kind, job.message = "queued", None, None
    job.attempts, job.next_attempt_at, job.finished_at, job.heartbeat_at = 0, None, None, utcnow()
    job.automatic = job.automatic or automatic
    _keep_flow_origin(job)
    dispatch.enqueue_after_commit(db, "acquisition.run", queue="acquisition", job_id=str(job.id))
    db.flush()
    return job


def _keep_flow_origin(job: DownloadJob) -> None:
    """Phase 35 (B4): a download a Sonara Flow step requests (or re-queues) keeps the step's origin in
    ``download_jobs.origin``, so the events it causes when it finishes stay within Flow's chain limits."""
    from sonara.services.collections.flow import stamp_origin

    stamp_origin(job)


def retry_failed(db: Session) -> int:
    count = 0
    for job in db.scalars(
        select(DownloadJob).where(DownloadJob.state == "failed", DownloadJob.failure_kind != "unavailable")
    ):
        with contextlib.suppress(Conflict):
            retry(db, job)
            count += 1
    return count


def clear_finished(db: Session) -> int:
    result = db.execute(
        delete(DownloadJob).where(DownloadJob.state.in_(("completed", "skipped", "cancelled")))
    )
    return int(getattr(result, "rowcount", 0) or 0)


def bulk(db: Session, action: str, *, ids: list[uuid.UUID] | None, states: list[str] | None) -> int:
    """Apply ``action`` to the picked jobs (``ids``) or to every job in ``states``; returns how many it changed.

    ``cancel`` stops queued, waiting and running downloads; ``retry`` requeues failed and cancelled ones (one per
    source); ``remove`` takes them off the list (running ones are cancelled instead, and go with the next removal);
    ``approve`` starts downloads waiting for approval.
    """
    stmt = select(DownloadJob)
    stmt = (
        stmt.where(DownloadJob.id.in_(ids))
        if ids is not None
        else stmt.where(DownloadJob.state.in_(states or []))
    )
    jobs = list(
        db.scalars(stmt.order_by(DownloadJob.created_at, DownloadJob.id).with_for_update(skip_locked=True))
    )
    changed = 0
    for job in jobs:
        if action == "cancel" and job.state in ACTIVE_JOB_STATES:
            cancel(db, job)
        elif action == "retry" and job.state in ("failed", "cancelled"):
            try:
                retry(db, job)
            except Conflict:  # another job for this source is already queued
                continue
        elif action == "approve" and job.state == "awaiting_approval":
            approve(db, job)
        elif action == "remove":
            if job.state in RUNNING_STATES:
                cancel(db, job)  # its worker stops at the next progress report
            else:
                if job.state in ACTIVE_JOB_STATES:  # it never ran
                    acquisition_log.record(db, job, "cancelled")
                db.delete(job)
        else:
            continue
        changed += 1
    db.flush()
    return changed


def clear_all(db: Session) -> int:
    """Empty the download list: running downloads are cancelled (they stop at their next progress report and
    disappear with the next clear), everything else is removed. Files already in the library stay."""
    now = utcnow()
    unfinished = db.scalars(select(DownloadJob).where(DownloadJob.state.in_(ACTIVE_JOB_STATES)))
    acquisition_log.record_many(db, unfinished, "cancelled")
    running = db.execute(
        update(DownloadJob)
        .where(DownloadJob.state.in_(RUNNING_STATES))
        .values(
            state="cancelled",
            message="Cancelled when the list was cleared.",
            finished_at=now,
            heartbeat_at=now,
            speed_bps=None,
            eta_s=None,
        )
    )
    removed = db.execute(delete(DownloadJob).where(DownloadJob.state.not_in((*RUNNING_STATES, "cancelled"))))
    db.execute(
        delete(DownloadJob).where(
            DownloadJob.state == "cancelled",
            DownloadJob.finished_at.is_(None) | (DownloadJob.finished_at < now),
        )
    )  # cancelled earlier; the ones just cancelled stay until their worker has noticed
    return int(getattr(running, "rowcount", 0) or 0) + int(getattr(removed, "rowcount", 0) or 0)


def set_priority(db: Session, job: DownloadJob, priority: int) -> DownloadJob:
    """Change a download's place in the queue: higher first (-10 to 10; the dispatcher orders by it)."""
    job.priority = max(-10, min(10, int(priority)))
    db.flush()
    return job


def set_paused(db: Session, actor: User | None, paused: bool) -> AcquisitionSettings:
    """Pause or resume the queue (``actor`` None: an automation of the system did it)."""
    from sonara.services.settings import put_group

    cfg = settings(db).model_copy(update={"paused": paused})
    put_group(db, "acquisition", cfg, actor=actor)
    if not paused:
        for job_id in db.scalars(select(DownloadJob.id).where(DownloadJob.state == "queued")):
            dispatch.enqueue_after_commit(db, "acquisition.run", queue="acquisition", job_id=str(job_id))
    return cfg


def list_jobs(db: Session, *, states: list[str] | None, limit: int) -> list[DownloadJob]:
    # Jobs queued together share created_at (the transaction's time): the id (time-ordered) keeps their order
    # stable, so the list doesn't reshuffle every time it refreshes.
    stmt = select(DownloadJob).order_by(
        (DownloadJob.state.in_(RUNNING_STATES)).desc(),
        DownloadJob.priority.desc(),
        DownloadJob.created_at.desc(),
        DownloadJob.id.desc(),
    )
    if states:
        stmt = stmt.where(DownloadJob.state.in_(states))
    return list(db.scalars(stmt.limit(limit)))


def counts(db: Session) -> dict[str, int]:
    return {
        state: int(n)
        for state, n in db.execute(select(DownloadJob.state, func.count()).group_by(DownloadJob.state))
    }


# --- execution ----------------------------------------------------------------------------------------------------


class _Stop(Exception):
    def __init__(self, state: str, kind: str | None, message: str) -> None:
        super().__init__(message)
        self.state, self.kind, self.message = state, kind, message


def _update(job_id: uuid.UUID, **values: object) -> str | None:
    """Short transaction for progress/state updates; returns the current state.

    A job the user cancelled is never moved out of ``cancelled`` by a late progress report.
    """
    with get_sessionmaker()() as db:
        state = db.execute(
            update(DownloadJob)
            .where(DownloadJob.id == job_id, DownloadJob.state != "cancelled")
            .values(heartbeat_at=utcnow(), **values)
            .returning(DownloadJob.state)
        ).scalar()
        db.commit()
        return state if state is not None else "cancelled"


def _backoff(attempt: int) -> timedelta:
    return timedelta(seconds=min(3600, 60 * 2 ** max(0, attempt - 1)) + random.randint(0, 30))  # noqa: S311


def run(job_id: uuid.UUID, worker_id: str | None = None) -> str:
    """``acquisition.run``: download one job. Phase 35 (B4): it runs inside the Sonara Flow origin the job keeps
    (``download_jobs.origin``, when a workflow asked for it), so ``download.started``, ``download.completed``,
    ``download.failed``, ``track.imported`` and whatever their import causes carry that origin and Flow's chain and
    depth limits apply: a workflow can't start a loop of downloads."""
    from sonara.services.collections.jobs import inside_origin

    with get_sessionmaker()() as db:
        origin = db.scalar(select(DownloadJob.origin).where(DownloadJob.id == job_id))
    with inside_origin(origin):
        return _run(job_id, worker_id)


def _run(job_id: uuid.UUID, worker_id: str | None = None) -> str:
    worker = (worker_id or socket.gethostname())[:128]
    session_factory = get_sessionmaker()
    with session_factory() as db:
        if _held(db):
            return "paused"
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
        limit = get_group(db, "background", BackgroundSettings).download_concurrency
        running = int(
            db.scalar(
                select(func.count()).select_from(DownloadJob).where(DownloadJob.state.in_(RUNNING_STATES))
            )
            or 0
        )
        if running >= limit:
            return "deferred"
        now = utcnow()
        claimed = db.execute(
            update(DownloadJob)
            .where(
                DownloadJob.id == job_id,
                DownloadJob.state == "queued",
                (DownloadJob.next_attempt_at.is_(None)) | (DownloadJob.next_attempt_at <= now),
            )
            .values(
                state="resolving",
                worker_id=worker,
                heartbeat_at=now,
                started_at=now,
                attempts=DownloadJob.attempts + 1,
                failure_kind=None,
                message=None,
            )
            .returning(
                DownloadJob.id,
                DownloadJob.provider,
                DownloadJob.media,
                DownloadJob.title,
                DownloadJob.artist,
                DownloadJob.attempts,
            )
        ).first()
        if claimed is not None:
            from sonara.services import hooks

            hooks.emit(db, "download.started", {"job_id": str(job_id), "provider": claimed.provider,
                                                "media": claimed.media, "title": claimed.title,
                                                "artist": claimed.artist, "attempt": claimed.attempts})  # fmt: skip
        db.commit()
        if claimed is None:
            return "skipped"
        # Sonara Storage: a routing rule may give downloads in progress a folder on a faster local disk
        from sonara.services.storage import routing

        temp_base = routing.local_dir(
            db, "acquisition_temp", default=get_settings().resolved_downloads_dir / ".sonara-tmp"
        )

    workdir = temp_base / str(job_id)
    try:
        outcome = _execute(job_id, workdir)
    except _Stop as stop:
        _finish(job_id, stop.state, stop.kind, stop.message)
        outcome = stop.state
    except AcquisitionError as exc:
        outcome = _handle_provider_error(job_id, exc)
    except Exception as exc:
        logger.exception("acquisition failed", extra={"job_id": str(job_id)})
        _finish(job_id, "failed", "internal", f"Unexpected error: {type(exc).__name__}")
        outcome = "failed"
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    _start_next()
    return outcome


def _free_slots(db: Session) -> int:
    limit = get_group(db, "background", BackgroundSettings).download_concurrency
    running = db.scalar(
        select(func.count()).select_from(DownloadJob).where(DownloadJob.state.in_(RUNNING_STATES))
    )
    return max(0, limit - int(running or 0))


def _dispatch_queued(db: Session, *, slots: int, idle_for: timedelta | None) -> int:
    """Send up to ``slots`` due queued jobs to the workers, highest priority first, then oldest.

    ``idle_for`` skips jobs sent more recently than that (their message may still be on its way).
    """
    if slots <= 0:
        return 0
    now = utcnow()
    stmt = select(DownloadJob).where(
        DownloadJob.state == "queued",
        (DownloadJob.next_attempt_at.is_(None)) | (DownloadJob.next_attempt_at <= now),
    )
    if idle_for is not None:
        stmt = stmt.where(DownloadJob.heartbeat_at < now - idle_for)
    jobs = list(db.scalars(
        stmt.order_by(DownloadJob.priority.desc(), DownloadJob.created_at, DownloadJob.id)
        .limit(slots).with_for_update(skip_locked=True)
    ))  # fmt: skip
    for job in jobs:
        job.heartbeat_at = now
        dispatch.enqueue_after_commit(db, "acquisition.run", queue="acquisition", job_id=str(job.id))
    return len(jobs)


def _held(db: Session) -> bool:
    """Downloads don't start while paused or while the server is in Vault recovery mode (nothing missing is
    re-acquired before an administrator approves production activation)."""
    from sonara.services.vault import recovery_mode

    return settings(db).paused or recovery_mode.is_active(db)


def _start_next() -> None:
    """A download ended: start the next queued ones now rather than at the next reconciliation."""
    with get_sessionmaker()() as db:
        if not _held(db):
            _dispatch_queued(db, slots=_free_slots(db), idle_for=None)
        db.commit()


def _finish(job_id: uuid.UUID, state: str, kind: str | None, message: str) -> None:
    with get_sessionmaker()() as db:
        changed = db.execute(
            update(DownloadJob)
            .where(DownloadJob.id == job_id, DownloadJob.state != "cancelled")
            .values(
                state=state,
                failure_kind=kind,
                message=message[:2000],
                finished_at=utcnow(),
                heartbeat_at=utcnow(),
                speed_bps=None,
                eta_s=None,
            )
            .returning(DownloadJob.id)
        ).first()
        job = db.get(DownloadJob, job_id) if changed is not None else None
        if job is not None and state in TERMINAL_JOB_STATES:
            acquisition_log.record(db, job, state)
        if job is not None and state == "failed":
            _notify_failed(db, job)
            _emit_failed(db, job)
        if job is not None and job.requested_by_id is not None and state in ("completed", "failed"):
            from sonara.services import events

            events.after_commit(db, [job.requested_by_id], f"download.{state}",
                                {"job_id": str(job.id), "message": job.message,
                                 "track_id": str(job.result_track_id) if job.result_track_id else None})  # fmt: skip
        db.commit()


def _emit_failed(db: Session, job: DownloadJob) -> None:
    from sonara.services import hooks

    hooks.emit(db, "download.failed", {"job_id": str(job.id), "provider": job.provider, "media": job.media,
                                       "title": job.title, "artist": job.artist, "failure_kind": job.failure_kind,
                                       "message": (job.message or "")[:500], "attempts": job.attempts},
               user_id=job.requested_by_id)  # fmt: skip


def _notify_failed(db: Session, job: DownloadJob) -> None:
    """Tell the requester; failures merge into one notification until it is read."""
    if job.requested_by_id is None:
        return
    from sonara.services import notifications

    key = f"downloads-failed:{job.requested_by_id}"
    previous = db.scalar(
        select(Notification).where(Notification.user_id == job.requested_by_id, Notification.group_key == key,
                                   Notification.read_at.is_(None))
    )  # fmt: skip
    count = (int(previous.data.get("failed", 1)) if previous is not None else 0) + 1
    what = " \u2014 ".join(x for x in (job.artist, job.title) if x) or job.source_url
    title = f"Download failed: {what}" if count == 1 else f"{count} downloads failed"
    notifications.notify(db, job.requested_by_id, "downloads", title[:200], job.message or "",
                         data={"job_id": str(job.id), "failed": count}, group_key=key)  # fmt: skip


def notify_awaiting_approval(db: Session) -> None:
    """Tell approvers how many downloads are waiting (one notification, kept up to date while unread)."""
    from sonara.services import notifications

    waiting = db.scalar(
        select(func.count()).select_from(DownloadJob).where(DownloadJob.state == "awaiting_approval")
    )
    if not waiting:
        return
    noun = "download is" if waiting == 1 else "downloads are"
    notifications.notify_permission(db, "acquisition.approve", "downloads", f"{waiting} {noun} waiting for approval",
                                    data={"waiting": int(waiting)}, group_key="downloads-approval")  # fmt: skip


def _integrity_gate(downloaded: Path) -> None:
    """Phase 36 (§52.5): Sonara Quality's integrity gate before a download is catalogued, at the
    ``quality.verification.acquisition`` level (``container`` by default). A damaged file fails the download
    ("invalid"); a file that couldn't be read right now retries like any local error."""
    from sonara.services.quality import integrity

    with get_sessionmaker()() as db:
        gate = integrity.gate_acquisition(downloaded, db=db)
    if gate.result == "failed":
        raise _Stop("failed", "invalid", f"The downloaded file failed its integrity check: {gate.detail}")
    if gate.result == "unavailable":
        raise AcquisitionError(
            f"The downloaded file couldn't be verified right now: {gate.detail}", "transient"
        )


def _handle_provider_error(job_id: uuid.UUID, exc: AcquisitionError) -> str:
    if exc.kind == "cancelled":
        return "cancelled"
    with get_sessionmaker()() as db:
        job = db.get(DownloadJob, job_id)
        assert job is not None
        if job.state == "cancelled":
            return "cancelled"
        if exc.kind == "transient" and job.attempts < job.max_attempts:
            job.state, job.failure_kind, job.message = "queued", "transient", f"{exc} Retrying."[:2000]
            job.next_attempt_at = utcnow() + _backoff(job.attempts)
            job.speed_bps = job.eta_s = None
            acquisition_log.record(db, job, "retried")
            db.commit()
            return "retrying"
        job.state, job.failure_kind, job.message, job.finished_at = (
            "failed",
            exc.kind,
            str(exc)[:2000],
            utcnow(),
        )
        db.flush()
        acquisition_log.record(db, job, "failed")
        _notify_failed(db, job)
        _emit_failed(db, job)
        db.commit()
        return "failed"


def _media_metadata(
    media: MediaInfo, job: DownloadJob, db: Session | None = None
) -> tuple[str, str, str | None, EditSource | None]:
    """(artist, title, album, the original of an edit). Structured music metadata wins; an edit upload (nightcore,
    sped up…) is credited to the song it was made from; otherwise the video title is split.

    The uploader never becomes the performing artist (§48.4) unless the channel is an artist's own ("- Topic",
    VEVO): with no artist named anywhere the track is "Unknown Artist", which sends it to recognition (metadata
    review) and version detection. The uploader is credited as such (:func:`upload_source.credit_uploader`)."""
    from sonara.services.library.catalog import UNKNOWN_ARTIST

    if media.track and media.artist:
        return media.artist.split(",")[0].strip(), media.track, media.album, None
    edit = upload_source.from_upload(media.title, media.description, media.uploader, db=db)
    # Hints that only repeat the video's own title and channel (playlists, subscriptions, entries listed before the
    # uploader rule) aren't curated details.
    raw_title = not job.title or job.title == media.title
    raw_artist = not job.artist or job.artist in (media.uploader, UNKNOWN_ARTIST)
    if edit is not None and raw_title:
        artist = (edit.artist or UNKNOWN_ARTIST) if raw_artist else str(job.artist)
        return artist, edit.track_title(), media.album, edit
    guessed, title = guess_artist_title(media.title, media.uploader, artist=media.artist)
    artist = (None if raw_artist else job.artist) or guessed or UNKNOWN_ARTIST
    return artist, job.title or title, media.album, None


def _demo_playlist_item(ref: SourceRef) -> bool:
    """Whether ``ref`` is a file of the Internet Archive item the operator chose as the demo playlist
    (``SONARA_DEMO_PLAYLIST``): choosing it is the operator's decision, so the open-license rule doesn't apply."""
    from sonara.providers.catalog.archive import DETAILS

    settings = get_settings()
    page = DETAILS.match((settings.demo_playlist or "").strip()) if settings.demo_mode else None
    return bool(page and ref.provider == "internet_archive" and ref.id.split("/", 1)[0] == page[1])


def _execute(job_id: uuid.UUID, workdir: Path) -> str:
    session_factory = get_sessionmaker()
    with session_factory() as db:
        job = db.get(DownloadJob, job_id)
        assert job is not None
        if job.media == "video":
            return _execute_video(job_id, workdir)
        requester = job.requested_by_id
        cfg = settings(db)
        provider = registry.get(job.provider)
        ref = provider.parse(job.source_url)
        root = destination_root(db, cfg)
        root_path, root_id = Path(root.path), root.id
        template = (
            root.organization_template or get_group(db, "library", LibrarySettings).organization_template
        )

        media = provider.describe(ref)
        if media.availability in _UNAVAILABLE_AVAILABILITY:
            raise _Stop(
                "failed", "unavailable", f"Unavailable: this item is {media.availability.replace('_', ' ')}."
            )
        if media.is_live:
            raise _Stop("failed", "invalid", "Live streams cannot be acquired.")
        if media.duration_s is not None and not cfg.min_duration_s <= media.duration_s <= cfg.max_duration_s:
            raise _Stop("failed", "policy", f"Duration {media.duration_s}s is outside the configured limits.")
        scope = authorization(db, ref, channel_id=media.channel_id, via_playlist=job.via_playlist_id)
        if scope is None and not _requester_any_source(db, job):
            raise _Stop("failed", "policy", "This source is not authorized for acquisition.")
        # To be split into tracks (Phase 35): keep what the source says of its chapters.
        if job.split and job.split.get("state") == "waiting":
            from sonara.services.compilations import downloads as split_downloads

            job.split = split_downloads.remember_source(job.split, media)
        artist, title, album, edit = _media_metadata(media, job, db)
        # Phase 31: storage routing may place it in another library (a remote one included)
        routed = storage_routing.choose_root(
            db,
            storage_routing.RouteContext(content_type="audio", artists=[artist], album=album),
            default=root,
        )
        if routed.id != root.id and routed.managed and not routed.read_only and routed.enabled:
            root = routed
            root_path, root_id = Path(root.path), root.id
            template = (
                root.organization_template or get_group(db, "library", LibrarySettings).organization_template
            )
        job.title, job.artist, job.uploader, job.duration_s = (
            title[:500],
            artist[:500],
            (media.uploader or "")[:500] or None,
            media.duration_s,
        )
        source_key = f"{ref.provider}:{ref.kind}:{ref.id}"
        have = existing_audio(db, source_key)
        if have is not None and have.track_id:
            _link_result(db, job, have.track_id)
            job.state, job.message, job.finished_at, job.result_track_id = (
                "skipped",
                "Already in your library.",
                utcnow(),
                have.track_id,
            )
            acquisition_log.record(db, job, "skipped")
            db.commit()
            return "skipped"
        over = _automatic_quota_problem(db, job_id)
        if over:
            raise _Stop("failed", "policy", over)
        waiting = _room_problem(db, root, cfg)
        if waiting is not None:
            job.state, job.failure_kind = "queued", "disk_full"
            job.message = waiting
            job.next_attempt_at = utcnow() + timedelta(minutes=15)
            job.attempts = max(0, job.attempts - 1)
            db.commit()
            return "deferred"
        rate_bps = _download_rate(db, job)
        job.state = "downloading"
        acquisition_log.record(db, job, "started")
        db.commit()

    last = 0.0

    def on_progress(p: Progress) -> bool:
        nonlocal last
        now = time.monotonic()
        if now - last < 2:
            return True
        last = now
        fraction = (p.downloaded_bytes / p.total_bytes) if p.downloaded_bytes and p.total_bytes else None
        state = _update(job_id, bytes_done=p.downloaded_bytes, bytes_total=p.total_bytes, speed_bps=p.speed_bps,
                        eta_s=p.eta_s, progress=round(fraction, 4) if fraction is not None else None)  # fmt: skip
        if requester is not None:
            from sonara.services import events

            events.publish(requester, "download.progress", {
                "job_id": str(job_id), "progress": round(fraction, 4) if fraction is not None else None,
                "bytes_done": p.downloaded_bytes, "bytes_total": p.total_bytes, "speed_bps": p.speed_bps, "eta_s": p.eta_s,
            })  # fmt: skip
        return state != "cancelled"

    from sonara.providers.acquisition.base import DOWNLOAD_RATE_BPS
    from sonara.providers.acquisition.direct import ARCHIVE_OPEN_LICENSE_ONLY

    license_rule = ARCHIVE_OPEN_LICENSE_ONLY.set(
        cfg.archive_open_license_only and not _demo_playlist_item(ref)
    )
    rate_rule = DOWNLOAD_RATE_BPS.set(rate_bps)
    try:
        downloaded = provider.acquire(ref, workdir, on_progress, max_bytes=cfg.max_file_size_mb * 1024 * 1024)
    finally:
        DOWNLOAD_RATE_BPS.reset(rate_rule)
        ARCHIVE_OPEN_LICENSE_ONLY.reset(license_rule)
    with session_factory() as db:
        over = _automatic_quota_problem(db, job_id, downloaded.stat().st_size)
    if over:
        raise _Stop("failed", "policy", over)
    if _update(job_id, state="verifying", progress=1.0, speed_bps=None, eta_s=None) == "cancelled":
        return "cancelled"
    try:
        meta = read_metadata(downloaded)
    except UnreadableAudio as exc:
        raise _Stop("failed", "invalid", f"The downloaded file is not readable audio: {exc}") from exc
    except AudioUnavailable as exc:  # the disk didn't answer: not the download's fault (Phase 36, QM6)
        raise AcquisitionError(
            f"The downloaded file couldn't be read: {exc.strerror or exc}.", "transient"
        ) from exc
    if not meta.duration_ms:
        raise _Stop("failed", "invalid", "The downloaded file has no audio duration.")
    _integrity_gate(downloaded)
    # Phase 36 (QL): a quality upgrade's download goes to the upgrade's staging folder, untouched (no tags written,
    # never ingested, no track.imported): the upgrade job verifies it and decides what happens to it.
    with session_factory() as db:
        staged_for = db.get(DownloadJob, job_id)
        if staged_for is not None and (staged_for.origin or {}).get("kind") == "quality_upgrade":
            from sonara.services.quality import upgrade as quality_upgrade

            size = downloaded.stat().st_size  # it moves to the upgrade's staging folder
            quality_upgrade.on_download_finished(db, staged_for, path=downloaded)
            if staged_for.state in TERMINAL_JOB_STATES:
                staged = staged_for.state == "completed"
                acquisition_log.record(db, staged_for, staged_for.state, size=size if staged else None,
                                       quality=acquisition_log.quality_of(meta) if staged else None)  # fmt: skip
            db.commit()
            return str(staged_for.state)
    _write_tags(downloaded, title=title, artist=artist, album=album, url=ref.canonical_url)
    if _update(job_id, state="importing") == "cancelled":
        return "cancelled"

    with session_factory() as db:
        job = db.get(DownloadJob, job_id)
        assert job is not None
        dest_root = db.get(LibraryRoot, root_id)
        assert dest_root is not None
        # the edit's original artist and its channel (the editor) are known now, before the track exists
        versions = organize.upload_values(title, artist, edit, media.uploader)
        values = organize.template_values(artist=artist, album_artist=artist, album=album, title=title,
                                          year=media.release_year, versions=versions)  # fmt: skip
        template = organize.template_for_version(
            get_group(db, "library", LibrarySettings).version_templates, versions["version_slug"], template
        )
        if storage_media.is_remote_root(dest_root):
            # a verified upload; tags are read from the downloaded copy, which goes with the work folder
            try:
                stored = storage_media.store_new(db, dest_root, organize.render(template, values, downloaded.suffix),
                                                 downloaded, move=False)  # fmt: skip
            except (QuotaExceeded, ProviderUnavailable) as exc:
                raise _Stop(
                    "failed", "disk_full", f"The library's storage can't take the file: {exc.message}"
                ) from exc
            relative = stored.relative_path
            audio = _ingest(
                db, dest_root, relative, downloaded, overrides=(title, artist, album), stored=stored
            )
        else:
            relative = organize.unique_path(root_path, organize.render(template, values, downloaded.suffix))
            target = safe_join(root_path, relative)
            _atomic_move(downloaded, target)
            audio = _ingest(db, dest_root, relative, target, overrides=(title, artist, album))
        audio.source_key = source_key
        audio.acquired_at = utcnow()
        track_id = audio.track_id
        assert track_id is not None
        source_title = (getattr(media, "title", None) or "").strip()
        acquired = db.get(Track, track_id)
        if acquired is not None and source_title and source_title != acquired.title:
            acquired.source_title = source_title[:500]  # e.g. the video title, kept for version detection
            acquired.versions_checked_at = None
        description = (getattr(media, "description", None) or "").strip()
        if acquired is not None and description:
            acquired.source_description = description[:2000]  # read again by version detection (Phase 33)
        job.result_track_id, job.result_path = track_id, relative
        if edit is not None:
            upload_source.credit(
                db, track_id, edit, media.uploader
            )  # the original artist; the channel as editor
        if ref.provider in upload_source.UPLOADER_PROVIDERS:
            upload_source.credit_uploader(
                db, track_id, media.uploader
            )  # who uploaded it, never the performer
        _link_result(db, job, track_id)
        job.state, job.finished_at, job.message = "completed", utcnow(), None
        db.flush()
        acquisition_log.record(db, job, "completed", audio=audio)
        from sonara.services import events

        if job.requested_by_id is not None:
            events.after_commit(db, [job.requested_by_id], "download.completed",
                                {"job_id": str(job.id), "track_id": str(track_id), "message": None})  # fmt: skip
        events.after_commit(db, events.library_users(db), "library.track_added",
                            {"count": 1, "track_id": str(track_id), "source": "acquisition"})  # fmt: skip
        from sonara.services import hooks

        hooks.emit(
            db, "track.imported", {"track_id": str(track_id), "source": "download", "job_id": str(job.id)}
        )
        hooks.emit(db, "download.completed", {"job_id": str(job.id), "track_id": str(track_id)})
        from sonara.services.external_discovery import wishlist

        wishlist.on_track_imported(
            db, track_id
        )  # entries and playlist slots waiting for it resolve right away
        from sonara.services.collections import missing as collection_missing

        collection_missing.on_tracks_imported(
            db, [track_id], job_id=job.id
        )  # verified against what was wanted
        from sonara.services.blend import acquire as blend_acquire

        blend_acquire.on_tracks_imported(
            db, [track_id]
        )  # Phase 42: a worker looks whether a Blend waited for it
        storage_routing.after_import(db, audio)  # replication rules that run on import
        audio_id = audio.id
        db.commit()
    if ref.provider == "youtube":
        from sonara.services.videos import sources as video_sources

        # The video it came from becomes its video, and its thumbnail its cover when it has none.
        video_sources.after_download(track_id, audio_id, ref.id, title=source_title or None, uploader=media.uploader,
                                     channel_id=media.channel_id, duration_s=media.duration_s)  # fmt: skip
    return "completed"


def _automatic_quota_problem(db: Session, job_id: uuid.UUID, extra_bytes: int = 0) -> str | None:
    """Phase 27: a download an automatic discovery rule requested must stay within its storage quota."""
    from sonara.services.external_discovery import quota

    return quota.job_problem(db, job_id, extra_bytes)


def _execute_video(job_id: uuid.UUID, workdir: Path) -> str:
    """Download an authorized video into the videos folder and make it the local copy of its YouTube video."""
    from sonara.services.videos import service as videos

    session_factory = get_sessionmaker()
    with session_factory() as db:
        job = db.get(DownloadJob, job_id)
        assert job is not None
        cfg = settings(db)
        provider = registry.get(job.provider)
        ref = provider.parse(job.source_url)
        if not (_could_be_authorized(db, ref, job.via_playlist_id) or _requester_any_source(db, job)):
            raise _Stop("failed", "policy", "This source is no longer authorized for acquisition.")
        job.state = "downloading"
        acquisition_log.record(db, job, "started")
        db.commit()
    acquire_video = getattr(provider, "acquire_video", None)
    if acquire_video is None:
        raise _Stop("failed", "invalid", "This provider can't download videos.")

    def on_progress(p: Progress) -> bool:
        fraction = (p.downloaded_bytes / p.total_bytes) if p.downloaded_bytes and p.total_bytes else None
        state = _update(job_id, bytes_done=p.downloaded_bytes, bytes_total=p.total_bytes, speed_bps=p.speed_bps,
                        eta_s=p.eta_s, progress=round(fraction, 4) if fraction is not None else None)  # fmt: skip
        return state != "cancelled"

    downloaded = acquire_video(ref, workdir, on_progress, max_bytes=cfg.max_file_size_mb * 1024 * 1024 * 4)
    with session_factory() as db:
        job = db.get(DownloadJob, job_id)
        assert job is not None
        file = videos.store_acquired(db, downloaded, ref.id, title=job.title)
        job.result_video_id, job.result_path = file.video_id, file.relative_path
        job.state, job.finished_at, job.message = "completed", utcnow(), None
        acquisition_log.record(db, job, "completed", size=file.size_bytes, quality={
            "codec": file.video_codec, "width": file.width, "height": file.height})  # fmt: skip
        if job.requested_by_id is not None:
            from sonara.services import events

            events.after_commit(db, [job.requested_by_id], "download.completed",
                                {"job_id": str(job.id), "video_id": str(file.video_id), "message": None})  # fmt: skip
        db.commit()
    return "completed"


def _write_tags(path: Path, *, title: str, artist: str, album: str | None, url: str) -> None:
    from sonara.services.library.tags import write_tags

    values = {"title": title, "artist": artist, "website": url} | ({"album": album} if album else {})
    try:
        write_tags(path, values)
    except (mutagen.MutagenError, OSError, ValueError, KeyError, TypeError):
        # Tags are a courtesy: the track is imported with Sonara's own metadata either way.
        logger.info("could not write tags", extra={"path": path.name}, exc_info=True)


def _atomic_move(source: Path, target: Path) -> None:
    """Move into the library without ever exposing a partial file at the final path."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, target)  # same filesystem: atomic
        return
    except OSError:
        pass
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.partial")
    try:
        shutil.copy2(source, temp)
        with open(temp, "r+b") as fh:  # Windows can only flush handles opened for writing
            os.fsync(fh.fileno())
        os.replace(temp, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
    source.unlink(missing_ok=True)


def _download_rate(db: Session, job: DownloadJob) -> int | None:
    """Sonara Collections' bandwidth cap for automatic downloads (``collections.max_download_mbps``; bytes/s), for jobs
    an automation asked for; None for a person's own downloads and when there's no cap."""
    automatic = job.automatic or bool((job.origin or {}).get("automatic"))
    if not automatic:
        from sonara.services.external_discovery import quota

        automatic = quota.is_automatic(db, job.id)
    if not automatic:
        return None
    from sonara.services.collections import limits as collection_limits

    return collection_limits.download_rate_bps(db)


def _ingest(
    db: Session, root: LibraryRoot, relative: str, path: Path, *, overrides: tuple[str, str, str | None],
    stored: storage_media.StoredObject | None = None,
) -> AudioFile:  # fmt: skip
    """Catalog a freshly acquired file (the scanner would find it later too; this makes it immediate). For a remote
    library ``stored`` is the uploaded object and ``path`` the local copy it came from."""
    from sonara.services.library.ingest import ingest_file

    return ingest_file(db, root, relative, path, fallback=overrides, stored=stored)


def _room_problem(db: Session, root: LibraryRoot, cfg: AcquisitionSettings) -> str | None:
    """Why the destination can't take a download now (None: it can). A folder library needs the minimum free disk
    space; a remote library needs its storage to be reachable and room left in its quota."""
    if not storage_media.is_remote_root(root):
        free = shutil.disk_usage(root.path).free
        if free < cfg.min_free_space_gb * 1024**3:
            return "Waiting: the managed library is low on disk space."
        return None
    try:
        storage_media.check_writable(db, root)
    except ReadOnlyLocation as exc:
        raise _Stop("failed", "policy", exc.message) from exc
    except StorageError as exc:
        return f"Waiting: the library's storage can't take files right now ({exc.message})"
    left = storage_media.free_bytes(db, root)
    if left is not None and left <= 0:
        return "Waiting: the library's storage location reached its quota."
    return None


def _link_result(db: Session, job: DownloadJob, track_id: uuid.UUID) -> None:
    """Attach the acquired (or already present) track to its import entry, subscription and playlist."""
    if job.subscription_entry_id:
        from sonara.services import subscriptions

        subscriptions.link_acquired(db, job.subscription_entry_id, track_id)
    if job.import_entry_id:
        entry = db.get(ImportEntry, job.import_entry_id)
        if entry is not None:
            entry.track_id, entry.status, entry.decision, entry.score = track_id, "matched", "acquired", 100
            batch = db.get(ImportBatch, entry.batch_id)
            if batch is not None:
                from sonara.services.imports import service as import_service

                import_service.recount(db, batch)
                import_service._sync_playlist(db, batch)
    if job.target_playlist_id:
        from sonara.services import playlists as playlist_service

        playlist = db.get(Playlist, job.target_playlist_id)
        requester = db.get(User, job.requested_by_id) if job.requested_by_id else None
        # Only the requester's own manual playlists: adding to a smart or source-managed one is refused, and that
        # must not fail a download whose file is already in the library.
        if (
            playlist is not None
            and requester is not None
            and playlist.owner_id == requester.id
            and playlist.kind in playlist_service.MANUAL_KINDS
        ):
            playlist_service.add_tracks(db, playlist, requester, track_ids=[track_id], skip_duplicates=True)
    db.flush()
    from sonara.services.compilations import downloads as split_downloads

    split_downloads.after_link(db, job)  # "it's a whole album or mix": split it now that it's in the library


# --- reconciliation ----------------------------------------------------------------------------------------------


def reconcile(db: Session) -> int:
    """Requeue jobs whose worker died; (re)send due queued jobs whose message may be lost or deferred."""
    now = utcnow()
    actions = 0
    for job in db.scalars(
        select(DownloadJob)
        .where(DownloadJob.state.in_(RUNNING_STATES), DownloadJob.heartbeat_at < now - STALE_AFTER)
        .with_for_update(skip_locked=True)
    ):
        actions += 1
        if job.attempts >= job.max_attempts:
            job.state, job.failure_kind, job.finished_at = "failed", "internal", now
            job.message = "The worker stopped responding too many times."
            acquisition_log.record(db, job, "failed")
        else:
            job.failure_kind = "internal"
            acquisition_log.record(db, job, "retried")
            job.state, job.heartbeat_at, job.failure_kind = "queued", now, None
            job.message = "Requeued after the worker stopped responding."
            dispatch.enqueue_after_commit(db, "acquisition.run", queue="acquisition", job_id=str(job.id))
    if not _held(db):
        # Only as many as can start: sending every queued job just to have it wait for a slot again flooded the
        # worker log with "deferred". A finished download starts the next one itself (_start_next).
        db.flush()
        actions += _dispatch_queued(db, slots=min(50, _free_slots(db)), idle_for=REENQUEUE_AFTER)
    from sonara.services.compilations import downloads as split_downloads

    actions += split_downloads.reconcile(db)  # finished downloads whose split was lost with a worker
    db.flush()
    return actions
