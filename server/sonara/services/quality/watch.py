"""QU: the upgrade watchlist (``quality_watchlist``, §52.13, §52.16), the one queue of recordings Sonara looks for a
better asset of. One active or paused entry per track (partial unique). Requests come from the track page, temporary
fallbacks, Collections (QC calls :func:`request`) and Flow (QC). Without ``acquisition.request`` a request stays a
request (``request_only`` true: listed, never downloaded, decisions 8). Stopping conditions (52.13): the target tier
reached (``satisfied``), attempt caps (``exhausted``), a person stopping it or accepting the fallback (``stopped``,
``stopped_reason``).

A request made through a personal profile or a personal collection is a request too (decisions 3: only shared levels
drive shared replacement). Asking again for a recording already on the list keeps its one entry and makes it
stronger where the new request is: a person's request outranks a collection's, a collection's a workflow's, and so on
down to "below its target"; a better target tier replaces a worse one; a request that may download lifts
``request_only``; a paused entry becomes active. Monitoring (``recording_quality_status.monitoring``) is ``manual``
(search and offer what's found) or ``auto`` (Sonara may also start upgrades on its own, only while
``quality.auto_upgrade_enabled`` is on, within the shared automatic-acquisition limiter); ``auto`` needs
``quality.manage``.
"""

from __future__ import annotations

import contextlib
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.services.quality.base import QualityConflict

if TYPE_CHECKING:
    from sonara.models import QualityWatch, RecordingQualityStatus, Track, User

# which request wins when a recording is asked for twice (the stronger reason is kept)
REASON_STRENGTH = {"requested": 6, "collection": 5, "flow": 4, "mastering": 3, "temporary_fallback": 2,
                   "below_target": 1}  # fmt: skip
MODES = ("manual", "auto")
# entries a person ended: a temporary fallback doesn't put them back on its own
_PERSON_STOPPED = ("disabled", "accepted", "person")
# … nor a shared profile, and neither puts back a recording searched as often as allowed
_LEFT_ALONE = (*_PERSON_STOPPED, "max_attempts")


def _track(db: Session, track_id: uuid.UUID) -> Track:
    from sonara.models import Track

    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    return track


def _request_only(db: Session, user: User | None, profile_id: uuid.UUID | None,
                  collection_id: uuid.UUID | None) -> bool:  # fmt: skip
    """Whether a request may only be listed (decisions 3 and 8): the person can't request acquisitions, or a
    personal profile or a personal collection asked."""
    from sonara.models import Collection, QualityProfile

    personal = False
    if profile_id is not None:
        profile = db.get(QualityProfile, profile_id)
        if profile is None or (profile.scope != "system" and (user is None or profile.owner_id != user.id)):
            raise NotFound("Quality profile not found.")
        personal = profile.scope != "system"
    if collection_id is not None:
        collection = db.get(Collection, collection_id)
        if collection is None:
            raise NotFound("Collection not found.")
        personal = personal or collection.scope != "system"
    cannot = user is not None and not user.has_permission("acquisition.request")
    return personal or cannot


def _entry(db: Session, user: User | None, track_id: uuid.UUID, *, reason: str, collection_id: uuid.UUID | None,
           profile_id: uuid.UUID | None, target_tier_rank: int | None, origin: dict[str, Any] | None,
           request_only: bool) -> tuple[QualityWatch, bool]:  # fmt: skip
    """The recording's one active entry, created or made stronger. (entry, created)."""
    from sonara.models import QualityWatch

    now = utcnow()
    existing = active_for(db, track_id)
    if existing is None:
        inserted = db.execute(
            insert(QualityWatch).values(
                track_id=track_id, status="active", reason=reason, target_tier_rank=target_tier_rank,
                requested_by_id=user.id if user is not None else None, requested_profile_id=profile_id,
                collection_id=collection_id, request_only=request_only, attempts=0, empty_searches=0,
                next_search_at=now, origin=origin,
            ).on_conflict_do_nothing(index_elements=["track_id"],
                                     index_where=text("status IN ('active', 'paused')"))
            .returning(QualityWatch.id)
        ).scalar()  # fmt: skip
        entry = db.get(QualityWatch, inserted) if inserted is not None else active_for(db, track_id)
        assert entry is not None
        if inserted is not None:
            return entry, True
        existing = entry
    entry = existing
    if REASON_STRENGTH.get(reason, 0) > REASON_STRENGTH.get(entry.reason, 0):
        entry.reason = reason
    if target_tier_rank is not None and (
        entry.target_tier_rank is None or target_tier_rank < entry.target_tier_rank
    ):
        entry.target_tier_rank = target_tier_rank
    if entry.request_only and not request_only:
        entry.request_only = False
        entry.requested_by_id = user.id if user is not None else entry.requested_by_id
        entry.requested_profile_id = profile_id or entry.requested_profile_id
    if collection_id is not None and entry.collection_id is None:
        entry.collection_id = collection_id
    if profile_id is not None and entry.requested_profile_id is None:
        entry.requested_profile_id = profile_id
    if entry.status == "paused":
        entry.status = "active"
    if reason == "requested" and user is not None:  # a person asked: look soon, whatever the backoff says
        entry.next_search_at = now
    if origin is not None and entry.origin is None:
        entry.origin = origin
    db.flush()
    return entry, False


def request(db: Session, user: User | None, track_id: uuid.UUID, *, reason: str = "requested",
            collection_id: uuid.UUID | None = None, profile_id: uuid.UUID | None = None,
            target_tier_rank: int | None = None, origin: dict[str, Any] | None = None) -> QualityWatch:  # fmt: skip
    """Put a recording on the watchlist (or return its active entry, updating the reason or target when stronger).
    ``user`` None: Sonara itself (a temporary fallback, a Flow step's service context). History ``upgrade_requested``.
    Raises ``QualityConflict`` (reason ``accepted_permanently``) when the fallback was accepted permanently."""
    from sonara.models.quality import WATCH_REASONS
    from sonara.services.quality import events, history, status

    if reason not in WATCH_REASONS:
        raise ValidationFailed({"reason": [f"one of {', '.join(WATCH_REASONS)}"]})
    if target_tier_rank is not None and not 0 <= target_tier_rank <= 20:
        raise ValidationFailed({"target_tier_rank": ["between 0 and 20"]})
    track = _track(db, track_id)
    row = status.ensure(db, track_id)
    if row.accepted_permanently:
        raise QualityConflict("Its current file was accepted permanently, so Sonara doesn't look for a better one. "
                              "Undo that on the recording's Quality section first.",
                              details={"reason": "accepted_permanently"})  # fmt: skip
    only = _request_only(db, user, profile_id, collection_id)
    entry, created = _entry(db, user, track_id, reason=reason, collection_id=collection_id, profile_id=profile_id,
                            target_tier_rank=target_tier_rank, origin=origin, request_only=only)  # fmt: skip
    if row.monitoring == "off":
        row.monitoring = "manual"
    history.record(db, "upgrade_requested", track=track, actor=user, origin=origin,
                   details={"watch_id": entry.id, "reason": reason, "request_only": entry.request_only,
                            "collection_id": collection_id, "target_tier_rank": target_tier_rank,
                            "created": created})  # fmt: skip
    db.flush()
    events.status_changed(db, [track_id])
    return entry


def fallback_acquired(db: Session, track_id: uuid.UUID, *, collection_id: uuid.UUID | None = None,
                      origin: dict[str, Any] | None = None) -> QualityWatch | None:  # fmt: skip
    """52.12, temporary fallback: an acquisition took a candidate below the preferred tier because the profile allows
    a temporary fallback (``candidates.select_for_acquisition`` said ``temporary``). The recording is marked
    temporary (QP's next assessment confirms or clears it) and enters the watchlist (reason ``temporary_fallback``).
    None when its fallback was accepted permanently."""
    from sonara.services.quality import status

    row = status.ensure(db, track_id)
    if row.accepted_permanently:
        return None
    row.temporary = True
    row.dirty = True
    with contextlib.suppress(NotFound):  # a personal collection's fallback is still the server's recording
        return request(
            db, None, track_id, reason="temporary_fallback", collection_id=collection_id, origin=origin
        )
    return None


def enable_monitoring(db: Session, user: User, track_id: uuid.UUID, *, mode: str = "manual",
                      origin: dict[str, Any] | None = None) -> QualityWatch:  # fmt: skip
    """Monitoring on for a recording (``recording_quality_status.monitoring`` = ``mode``, an active entry); history
    ``monitoring_changed``. ``auto`` needs ``quality.manage``, and so does going back from ``auto`` to ``manual``:
    without it, asking for ``manual`` monitoring of a recording set to ``auto`` changes nothing (it's monitored
    already), so a request or a workflow never takes automatic upgrades away. ``origin``: a
    Sonara Flow step's, kept on the entry like :func:`request` does."""
    from sonara.services.quality import events, history, status

    if mode not in MODES:
        raise ValidationFailed({"mode": ["manual or auto"]})
    if mode == "auto" and not user.has_permission("quality.manage"):
        raise Forbidden("Automatic upgrades change a shared file: monitoring with automatic upgrades needs "
                        "permission to manage Quality.", details={"missing": ["quality.manage"]})  # fmt: skip
    track = _track(db, track_id)
    row = status.ensure(db, track_id)
    if row.accepted_permanently:
        raise QualityConflict("Its current file was accepted permanently, so Sonara doesn't look for a better one.",
                              details={"reason": "accepted_permanently"})  # fmt: skip
    if row.monitoring == "auto" and mode == "manual" and not user.has_permission("quality.manage"):
        current = active_for(db, track_id)
        if current is not None:
            return current
        mode = "auto"  # no entry to keep (an inconsistency): add one, still automatic
    only = _request_only(db, user, None, None)
    entry, created = _entry(db, user, track_id, reason="requested", collection_id=None, profile_id=None,
                            target_tier_rank=None, origin=origin, request_only=only)  # fmt: skip
    previous = row.monitoring
    row.monitoring = mode
    history.record(db, "monitoring_changed", track=track, actor=user, origin=origin,
                   details={"mode": mode, "previous": previous, "watch_id": entry.id, "created": created})  # fmt: skip
    db.flush()
    events.status_changed(db, [track_id])
    return entry


def disable_monitoring(db: Session, user: User, track_id: uuid.UUID) -> None:
    """Monitoring off (status ``monitoring`` "off"; the entry stopped with reason ``disabled``). Without
    ``quality.manage`` only for a person's own request, and not once automatic upgrades are allowed."""
    from sonara.services.quality import events, history, status

    track = _track(db, track_id)
    entry = active_for(db, track_id)
    manager = user.has_permission("quality.manage")
    if entry is not None and entry.requested_by_id != user.id and not manager:
        raise Forbidden("Someone else asked Sonara to watch this recording: stopping it needs permission to manage "
                        "Quality.", details={"missing": ["quality.manage"]})  # fmt: skip
    row = status.ensure(db, track_id)
    if row.monitoring == "auto" and not manager:
        raise Forbidden("Automatic upgrades were allowed for this recording by someone who manages Quality: "
                        "turning monitoring off needs permission to manage Quality.",
                        details={"missing": ["quality.manage"]})  # fmt: skip
    previous = row.monitoring
    if entry is not None:
        stop(db, entry, "disabled")
    row.monitoring = "off"
    if previous != "off" or entry is not None:
        history.record(db, "monitoring_changed", track=track, actor=user,
                       details={"mode": "off", "previous": previous, "watch_id": entry.id if entry else None})  # fmt: skip
    db.flush()
    events.status_changed(db, [track_id])


def stop(db: Session, watch: QualityWatch, reason: str, *, status: str = "stopped") -> None:
    """End an entry (``status`` of ``WATCH_STATUSES`` other than active/paused, ``stopped_reason``)."""
    from sonara.models.quality import WATCH_ACTIVE, WATCH_STATUSES
    from sonara.services.quality import status as status_rows

    if status not in WATCH_STATUSES or status in WATCH_ACTIVE:
        raise ValueError(f"a watch entry can't stop as {status!r}")
    watch.status, watch.stopped_reason = status, reason[:48]
    watch.next_search_at, watch.deferred_reason = None, None
    row = status_rows.get(db, watch.track_id)
    if row is not None:
        row.monitoring = "off"
    db.flush()


def list_entries(db: Session, user: User, *, status: str | None = None, reason: str | None = None,
                 collection_id: uuid.UUID | None = None, before: tuple[datetime, uuid.UUID] | None = None,
                 limit: int = 50) -> list[QualityWatch]:  # fmt: skip
    """Watchlist entries, newest first (keyset on ``(created_at, id)``). Content restrictions apply (the join reads
    ``tracks``)."""
    from sonara.models import QualityWatch, Track

    del user  # recordings are shared: everyone with quality.use sees the one queue
    query = select(QualityWatch).join(Track, Track.id == QualityWatch.track_id)
    if status is not None:
        query = query.where(QualityWatch.status == status)
    if reason is not None:
        query = query.where(QualityWatch.reason == reason)
    if collection_id is not None:
        query = query.where(QualityWatch.collection_id == collection_id)
    if before is not None:
        created, ident = before
        query = query.where((QualityWatch.created_at < created)
                            | ((QualityWatch.created_at == created) & (QualityWatch.id < ident)))  # fmt: skip
    return list(
        db.scalars(query.order_by(QualityWatch.created_at.desc(), QualityWatch.id.desc()).limit(limit))
    )


def fallbacks(db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None,
              limit: int = 50) -> dict[str, Any]:  # fmt: skip
    """``GET /quality/fallbacks`` (Temporary Fallbacks): recordings whose status is temporary, with their tier,
    desired tier and monitoring state, ``{items, next_cursor}``."""
    from sonara.core.pagination import encode_cursor
    from sonara.models import QualityWatch, RecordingQualityStatus, Track
    from sonara.models.quality import WATCH_ACTIVE

    del user
    temporary = (RecordingQualityStatus.temporary.is_(True)
                 | RecordingQualityStatus.tier_kind.in_(("temporary", "emergency")))  # fmt: skip
    query = (select(RecordingQualityStatus, Track.title, QualityWatch.status)
             .join(Track, Track.id == RecordingQualityStatus.track_id)
             .outerjoin(QualityWatch, (QualityWatch.track_id == RecordingQualityStatus.track_id)
                        & QualityWatch.status.in_(WATCH_ACTIVE))
             .where(temporary, RecordingQualityStatus.accepted_permanently.is_(False)))  # fmt: skip
    if before is not None:
        created, ident = before
        query = query.where((RecordingQualityStatus.created_at < created)
                            | ((RecordingQualityStatus.created_at == created)
                               & (RecordingQualityStatus.track_id < ident)))  # fmt: skip
    rows = db.execute(query.order_by(RecordingQualityStatus.created_at.desc(),
                                     RecordingQualityStatus.track_id.desc()).limit(limit)).all()  # fmt: skip
    items = [{"track_id": row.track_id, "title": title, "tier_key": row.tier_key, "tier_rank": row.tier_rank,
              "tier_kind": row.tier_kind, "desired_tier_rank": row.desired_tier_rank, "compliance": row.compliance,
              "monitoring": row.monitoring, "watch_status": watch_status, "upgrade_available": row.upgrade_available,
              "assessed_audio_file_id": row.assessed_audio_file_id, "assessed_at": row.assessed_at,
              "created_at": row.created_at} for row, title, watch_status in rows]  # fmt: skip
    cursor = None
    if len(rows) == limit and rows:
        last = rows[-1][0]
        cursor = encode_cursor([last.created_at.isoformat(), str(last.track_id)])
    return {"items": items, "next_cursor": cursor}


def pin_mastering(
    db: Session, user: User, track_id: uuid.UUID, mastering: str | None
) -> RecordingQualityStatus:
    """Pin the mastering upgrades must match (``recording_quality_status.pinned_mastering``: a mastering key such as
    the current asset's fingerprint family or a release edition; None unpins); history ``mastering_pinned``.

    Keys: ``current`` (the current asset, stored as ``file:<its id>``), ``file:<audio file id>`` (one of the
    recording's files) or ``edition:<release edition id>``."""
    from sonara.models import AudioFile, ReleaseEdition
    from sonara.services.quality import events, history, status

    if not user.has_permission("quality.manage"):
        raise Forbidden("Pinning a mastering needs permission to manage Quality.",
                        details={"missing": ["quality.manage"]})  # fmt: skip
    track = _track(db, track_id)
    key: str | None = None
    if mastering is not None:
        value = mastering.strip()
        kind, _, ident = value.partition(":")
        if value == "current":
            if track.primary_audio_file_id is None:
                raise ValidationFailed({"mastering": ["the recording has no current file"]})
            key = f"file:{track.primary_audio_file_id}"
        elif kind in ("file", "edition"):
            try:
                target = uuid.UUID(ident)
            except ValueError as exc:
                raise ValidationFailed({"mastering": ["not a file or edition id"]}) from exc
            if kind == "file":
                audio = db.get(AudioFile, target)
                if audio is None or audio.track_id != track.id:
                    raise ValidationFailed({"mastering": ["not one of this recording's files"]})
            elif db.get(ReleaseEdition, target) is None:
                raise ValidationFailed({"mastering": ["no such release edition"]})
            key = f"{kind}:{target}"
        else:
            raise ValidationFailed({"mastering": ["current, file:<id> or edition:<id>"]})
    row = status.ensure(db, track_id)
    previous = row.pinned_mastering
    row.pinned_mastering = key
    history.record(db, "mastering_pinned", track=track, actor=user,
                   details={"mastering": key, "previous": previous})  # fmt: skip
    db.flush()
    events.status_changed(db, [track_id])
    return row


def active_for(db: Session, track_id: uuid.UUID) -> QualityWatch | None:
    """The recording's active or paused entry (implemented)."""
    from sonara.models import QualityWatch
    from sonara.models.quality import WATCH_ACTIVE

    return db.scalar(select(QualityWatch).where(QualityWatch.track_id == track_id,
                                                QualityWatch.status.in_(WATCH_ACTIVE)))  # fmt: skip


def left_alone_ids() -> Any:
    """A select of the recordings Sonara doesn't put back on the watchlist on its own (temporary fallbacks, shared
    profiles): a person ended their last entry (disabled monitoring, accepted the fallback) or it was searched as
    often as allowed. A person asking again puts any of them back."""
    from sqlalchemy import exists
    from sqlalchemy.orm import aliased

    from sonara.models import QualityWatch

    later = aliased(QualityWatch)
    return select(QualityWatch.track_id).where(
        QualityWatch.stopped_reason.in_(_LEFT_ALONE),
        ~exists().where(later.track_id == QualityWatch.track_id, later.updated_at > QualityWatch.updated_at),
    )


def person_stopped(db: Session, track_id: uuid.UUID) -> bool:
    """Whether a person ended the recording's last entry (disabled monitoring, accepted the fallback): Sonara doesn't
    put it back on the list on its own."""
    from sonara.models import QualityWatch

    last = db.scalar(select(QualityWatch.stopped_reason).where(QualityWatch.track_id == track_id)
                     .order_by(QualityWatch.updated_at.desc()).limit(1))  # fmt: skip
    return last in _PERSON_STOPPED


__all__ = ["MODES", "REASON_STRENGTH", "active_for", "disable_monitoring", "enable_monitoring", "fallback_acquired",
           "fallbacks", "left_alone_ids", "list_entries", "person_stopped", "pin_mastering", "request", "stop"]  # fmt: skip
