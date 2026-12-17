"""Blend's events (decisions §14): realtime events (channel ``blend``) and hook events (``blend.*``), both made from
signals. Nothing else publishes them.

* **Realtime** — ids, version and status only, to the people who are in the Blend now, after commit. They say "fetch
  this again"; what anyone gets to see is decided by the API. Who did something is never in them. Votes are announced
  at most once per Blend every few seconds; votes someone cast anonymously aren't announced at the moment they're cast
  but with the next batch (:func:`flush_held`, a step of ``blend.tick``), so nobody can tell from the timing.
* **Hook events** — one copy per participant with an account, all with the same ``occurrence_id``: user events reach
  that person's workflows and, when they share their activity with modules, modules. :func:`clean` refuses anything but
  ids, counts, short codes, recording keys and days. A copy for someone who may not see a track doesn't name it.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import Blend, Track, User
from sonara.services import events as realtime
from sonara.services import hooks, restrictions
from sonara.services.blend import access, ledger, registry, signals

logger = logging.getLogger(__name__)

FEEDBACK_EVERY_S = 5
JOB_PROGRESS_EVERY_S = 2
MAX_LIST = 100
_HELD = "blend:feedback:held"
_CODE = re.compile(r"^[a-z0-9_:.-]{1,64}$")
_RECORDING_KEY = re.compile(r"^(?:[tx]:[0-9a-f-]{36}|s:[0-9a-f]{32})$")

__all__ = ["clean", "emit", "flush_held", "job_changed", "job_progress", "publish"]


# --- what may leave the server ----------------------------------------------------------------------------------------


def _refuse(key: str) -> Any:
    raise ValueError(f"Blend event payloads carry ids, codes, days and counts only ({key!r})")


def _value(key: str, value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        raise ValueError(f"Blend event payloads carry days, never times ({key!r})")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return str(uuid.UUID(value))
        except ValueError:
            pass
        return value if _RECORDING_KEY.fullmatch(value) or _CODE.fullmatch(value) else _refuse(key)
    if isinstance(value, list | tuple | set | frozenset):
        if depth:
            raise ValueError(f"Blend event payloads are flat ({key!r})")
        return [_value(key, v, depth + 1) for v in list(value)[:MAX_LIST]]
    return _refuse(key)


def clean(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as it may leave the server. Raises ValueError for names, titles, times, text and nested objects."""
    return {str(k): _value(str(k), v) for k, v in payload.items()}


# --- realtime ---------------------------------------------------------------------------------------------------------


def publish(
    db: Session,
    blend: Blend,
    event_type: str,
    payload: dict[str, Any] | None = None,
    *,
    to: list[uuid.UUID] | None = None,
) -> None:
    """A realtime event to the people in the Blend (or only ``to``), after commit. ``blend_id`` is added."""
    if event_type not in registry.REALTIME_TYPES:
        raise ValueError(f"unknown Blend realtime event {event_type}")
    targets = access.user_ids(db, blend.id) if to is None else to
    if targets:
        realtime.after_commit(db, targets, event_type, clean({"blend_id": blend.id, **(payload or {})}))


def _status(blend: Blend) -> dict[str, Any]:
    return {"version": blend.version, "status": blend.status}


def _version(blend: Blend, **more: Any) -> dict[str, Any]:
    return {"version": blend.version, **more}


def _votes(db: Session, blend: Blend) -> None:
    """``blend.feedback.updated``, at most one per Blend every :data:`FEEDBACK_EVERY_S` seconds. A client that gets
    one fetches again now and once more after ``again_in_s``, so votes that came in between aren't missed."""
    try:
        if not get_redis().set(f"blend:feedback:{blend.id}", "1", nx=True, ex=FEEDBACK_EVERY_S):
            return
    except Exception:  # Redis down: realtime is best-effort anyway
        return
    publish(db, blend, "blend.feedback.updated", {"again_in_s": FEEDBACK_EVERY_S})


def flush_held(db: Session) -> int:
    """Announce Blends with anonymous votes since the last batch (a step of ``blend.tick``). Returns how many."""
    try:
        client = get_redis()
        held = {str(v) for v in client.smembers(_HELD)}
        if held:
            client.delete(_HELD)
    except Exception:
        return 0
    sent = 0
    for raw in sorted(held):
        blend = db.get(Blend, uuid.UUID(raw))
        if blend is not None:
            _votes(db, blend)
            sent += 1
    return sent


def job_payload(job: Any) -> dict[str, Any]:
    """``{job_id, kind, status, step, waiting_for, percent}`` of a ``BlendJob``: never its parameters or its error."""
    percent = (job.progress or {}).get("percent")
    return {"job_id": job.id, "kind": job.kind, "status": job.status, "step": job.step,
            "waiting_for": job.waiting_for,
            "percent": percent if isinstance(percent, int | float) else None}  # fmt: skip


def job_changed(db: Session, job: Any) -> None:
    """``blend.job.updated``: to everyone in the Blend, or only to the person a private job is about."""
    blend = db.get(Blend, job.blend_id) if job.blend_id is not None else None
    if job.kind in registry.PRIVATE_JOB_KINDS or blend is None:
        person = job.user_id or job.requested_by_id
        if person is not None and job.kind != "member_cleanup":
            realtime.after_commit(db, [person], "blend.job.updated",
                                  clean({"blend_id": job.blend_id, **job_payload(job)}))  # fmt: skip
        return
    publish(db, blend, "blend.job.updated", job_payload(job))


def job_progress(db: Session, job: Any) -> bool:
    """:func:`job_changed`, at most once per job every 2 s. Returns whether it was sent."""
    try:
        if not get_redis().set(f"blend:progress:{job.id}", "1", nx=True, ex=JOB_PROGRESS_EVERY_S):
            return False
    except Exception:
        return False
    job_changed(db, job)
    return True


@signals.on("created", order=500)
def _created(db: Session, blend: Blend, data: signals.Created) -> None:
    publish(db, blend, "blend.created", _version(blend))


@signals.on("updated", "archived", "restored", "role_changed", "owner_changed", "consent_changed", "milestone",
            "recap_ready", "challenge_created", order=500)  # fmt: skip
def _updated(db: Session, blend: Blend, data: signals.Signal) -> None:
    publish(db, blend, "blend.updated", _status(blend))


@signals.on("deleted", order=500)
def _deleted(db: Session, blend: Blend, data: signals.Deleted) -> None:
    publish(db, blend, "blend.deleted", to=list(data.user_ids))


@signals.on("member_joined", order=500)
def _joined(db: Session, blend: Blend, data: signals.MemberJoined) -> None:
    publish(db, blend, "blend.member.joined", _version(blend, member_id=data.member_id))


@signals.on("member_left", "member_removed", order=500)
def _left(db: Session, blend: Blend, data: signals.MemberLeft) -> None:
    publish(db, blend, "blend.member.left", _version(blend, member_id=data.member_id))
    if data.user_id is not None:  # the person themselves: the Blend is gone for them
        publish(db, blend, "blend.deleted", to=[data.user_id])


@signals.on("generation_started", order=500)
def _generation_started(db: Session, blend: Blend, data: signals.GenerationStarted) -> None:
    publish(db, blend, "blend.generation.started", {"job_id": data.job_id})


@signals.on("generated", order=500)
def _generated(db: Session, blend: Blend, data: signals.Generated) -> None:
    payload = {"job_id": data.job_id, "snapshot_id": data.snapshot_id}
    publish(db, blend, "blend.generation.completed", payload)
    publish(db, blend, "blend.playlist.updated", {"snapshot_id": data.snapshot_id})


@signals.on("generation_failed", order=500)
def _generation_failed(db: Session, blend: Blend, data: signals.GenerationFailed) -> None:
    publish(db, blend, "blend.generation.failed", {"job_id": data.job_id, "code": data.code})


@signals.on("snapshot_created", order=500)
def _snapshot(db: Session, blend: Blend, data: signals.SnapshotCreated) -> None:
    publish(db, blend, "blend.snapshot.created", {"snapshot_id": data.snapshot_id, "kind": data.kind})


@signals.on("playlist_changed", order=500)
def _playlist(db: Session, blend: Blend, data: signals.PlaylistChanged) -> None:
    publish(db, blend, "blend.playlist.updated", {"snapshot_id": data.snapshot_id})


@signals.on("track_unavailable", "track_available", order=500)
def _availability(db: Session, blend: Blend, data: signals.Signal) -> None:
    publish(db, blend, "blend.playlist.updated", {"snapshot_id": blend.current_snapshot_id})


@signals.on("suggested", order=500)
def _suggested(db: Session, blend: Blend, data: signals.Suggested) -> None:
    publish(db, blend, "blend.track.suggested", {"suggestion_id": data.suggestion_id, "status": "pending"})


@signals.on("approved", order=500)
def _approved(db: Session, blend: Blend, data: signals.Approved) -> None:
    publish(db, blend, "blend.track.approved", {"suggestion_id": data.suggestion_id, "status": "approved"})


@signals.on("rejected", order=500)
def _rejected(db: Session, blend: Blend, data: signals.Rejected) -> None:
    publish(db, blend, "blend.track.suggested", {"suggestion_id": data.suggestion_id, "status": "rejected"})


@signals.on("feedback_changed", order=500)
def _feedback(db: Session, blend: Blend, data: signals.FeedbackChanged) -> None:
    if not data.anonymous:
        _votes(db, blend)
        return
    from sonara.worker.dispatch import after_commit

    def hold(blend_id: str = str(blend.id)) -> None:
        try:
            get_redis().sadd(_HELD, blend_id)
        except Exception:
            logger.debug("could not hold a Blend vote announcement", exc_info=True)

    after_commit(db, hold)


@signals.on("shared_favorite", "discovery_liked", order=500)
def _outcome(db: Session, blend: Blend, data: signals.Signal) -> None:
    _votes(db, blend)


@signals.on("discovery_created", order=500)
def _discoveries(db: Session, blend: Blend, data: signals.DiscoveryCreated) -> None:
    publish(db, blend, "blend.discovery.created", {"count": len(data.discovery_ids)})


@signals.on("compatibility_updated", order=400)
def _compatibility(db: Session, blend: Blend, data: signals.CompatibilityUpdated) -> None:
    publish(db, blend, "blend.compatibility.updated")
    if data.score is None:
        return
    for threshold in registry.REACHED_SCORES:
        if data.score >= threshold and ledger.once(db, blend.id, "compatibility_reached", threshold):
            signals.send(db, blend, "compatibility_reached", threshold=threshold, score=data.score)


@signals.on("invited", order=500)
def _invited(db: Session, blend: Blend, data: signals.Invited) -> None:
    publish(db, blend, "blend.invitation.updated", {"invitation_id": data.invitation_id, "status": "open"},
            to=[data.user_id])  # fmt: skip


@signals.on("invitation_closed", order=500)
def _invitation_closed(db: Session, blend: Blend, data: signals.InvitationClosed) -> None:
    publish(db, blend, "blend.invitation.updated", {"invitation_id": data.invitation_id, "status": data.status},
            to=[data.user_id])  # fmt: skip


# --- hook events ------------------------------------------------------------------------------------------------------


def _may_see(db: Session, user_id: uuid.UUID, track_id: uuid.UUID) -> bool:
    user = db.get(User, user_id)
    if user is None:
        return False
    with restrictions.scoped(db, user):
        return db.scalar(select(Track.id).where(Track.id == track_id)) is not None


def emit(
    db: Session, blend: Blend, name: str, *, to: list[uuid.UUID] | None = None, **payload: Any
) -> uuid.UUID:
    """A ``blend.*`` hook event, one copy for each person in the Blend (or ``to``), delivered after commit. Only keys
    the registry declares; missing ones are null. Returns the shared ``occurrence_id``."""
    info = registry.event(name)
    unknown = sorted(set(payload) - set(info.payload))
    if unknown:
        raise ValueError(f"{name} doesn't declare {', '.join(unknown)}")
    occurrence = uuid.uuid4()
    body = clean(
        {**dict.fromkeys(info.payload), **payload, "blend_id": blend.id, "occurrence_id": occurrence}
    )
    track_id = payload.get("track_id")
    for user_id in access.user_ids(db, blend.id) if to is None else to:
        mine = dict(body)
        if track_id is not None and not _may_see(db, user_id, track_id):
            mine.update(track_id=None, recording_key=None)
        hooks.emit(db, name, mine, user_id=user_id)
    return occurrence


def _track(data: Any) -> dict[str, Any]:
    return {"recording_key": data.recording_key, "track_id": data.track_id}


@signals.on("created", "member_joined", "member_left", "member_removed", "generated", "generation_failed", "suggested",
            "approved", "shared_favorite", "compatibility_reached", "discovery_liked", "track_unavailable",
            "track_available", "milestone", "recap_ready", order=550)  # fmt: skip
def _hooks(db: Session, blend: Blend, data: Any) -> None:
    match data:
        case signals.Created():
            emit(db, blend, "blend.created", type=blend.type)
        case signals.MemberJoined():
            emit(db, blend, "blend.member_joined", participants=data.participants)
        case signals.MemberLeft():
            emit(db, blend, "blend.member_left", participants=data.participants)
        case signals.Generated():
            emit(db, blend, "blend.refreshed", snapshot_id=data.snapshot_id, trigger=data.trigger,
                 tracks=data.tracks, new_tracks=data.new_tracks)  # fmt: skip
        case signals.GenerationFailed():
            emit(db, blend, "blend.generation_failed", code=data.code)
        case signals.Approved():  # before Suggested: an approval is one too
            emit(db, blend, "blend.track_approved", suggestion_id=data.suggestion_id, **_track(data))
        case signals.Suggested():
            emit(db, blend, "blend.track_suggested", suggestion_id=data.suggestion_id, kind=data.kind,
                 **_track(data))  # fmt: skip
        case signals.SharedFavorite():
            emit(db, blend, "blend.shared_favorite", participants=data.participants, **_track(data))
        case signals.CompatibilityReached():
            emit(db, blend, "blend.compatibility_reached", threshold=data.threshold, score=data.score)
        case signals.DiscoveryLiked():
            emit(db, blend, "blend.discovery_liked", discovery_id=data.discovery_id, likes=data.likes,
                 participants=data.participants, state=data.state, **_track(data))  # fmt: skip
        case signals.TrackUnavailable():
            emit(db, blend, "blend.track_unavailable", state=data.state, **_track(data))
        case signals.TrackAvailable():
            emit(db, blend, "blend.track_available", **_track(data))
        case signals.Milestone():
            emit(db, blend, "blend.milestone_reached", kind=data.kind, value=data.value, date=data.day)
        case signals.RecapReady():
            emit(db, blend, "blend.recap_ready", recap_id=data.recap_id, kind=data.kind,
                 period_key=data.period_key)  # fmt: skip
