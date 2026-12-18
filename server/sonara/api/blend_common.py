"""Shared pieces of Sonara Blend's routers (``api/v1/blends*.py``; Phase 42): who may call, rate limits, cursors and what
answers look like. Foundation-owned; builders import, never edit.

**Who.** Every route needs a signed-in person with ``library.stream`` and answers 409 ``blends_disabled`` while Blend is
off for the server: take :data:`BlendUser`. What someone may do *in* a Blend is never a permission of the route: ask
``access.get_blend(db, user, blend_id, need, lock=True)`` (404 for people who aren't in it). Creating a Blend
needs ``blend.use`` (:data:`BlendCreator`), the administration list ``system.manage`` (:data:`BlendAdmin`). Demo guests
may look around but join nothing (:func:`refuse_demo`).

**API keys** reach only what ``services/api_keys.py`` lists (the list, one Blend, its tracks, snapshots and the options,
read-only) and get no names: pass :data:`WithNames` on to the encoders and to ``naming.people(names=…)``.

**Answers** are built for the person asking. Tracks go through ``items.resolve`` and :func:`tracks_out`, people through
``naming`` and :func:`participant_out`; nothing stored is sent as it is.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.api.deps import DB, Auth, require
from sonara.api.timemachine_common import next_time_cursor, obj, out, time_cursor
from sonara.core.errors import BlendsDisabled
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.core.ratelimit import Limit as RateLimit
from sonara.core.ratelimit import RateLimiter
from sonara.core.timeutil import utc_iso
from sonara.models import Artist, Blend, BlendJob, BlendSnapshot, Genre, User
from sonara.schemas.blend import BlendJobAccepted, BlendJobOut
from sonara.schemas.library import artwork_url
from sonara.services import demo, workspace
from sonara.services.blend import access, config, consent, jobs, naming, registry, service
from sonara.services.blend.access import Access
from sonara.services.blend.items import Resolved

__all__ = [
    "DEFAULT",
    "OFF",
    "BlendAdmin",
    "BlendCreator",
    "BlendUser",
    "Cursor",
    "Limit",
    "WithNames",
    "accepted",
    "blend_out",
    "blends_out",
    "blends_router",
    "check_enabled",
    "job_out",
    "limit_feedback",
    "limit_guest",
    "limit_invitations",
    "limit_join",
    "next_time_cursor",
    "obj",
    "out",
    "participant_out",
    "refuse_demo",
    "time_cursor",
    "tracks_out",
]

OFF = "Sonara Blend is turned off on this server."
DEFAULT = DEFAULT_LIMIT
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Cursor = Annotated[str | None, Query(max_length=500)]


def blends_router() -> APIRouter:
    """An ``APIRouter`` under ``/blends`` (tag ``blends``)."""
    return APIRouter(prefix="/blends", tags=["blends"])


# --- who may call ----------------------------------------------------------------------------------------------------


def check_enabled(db: Session) -> None:
    """Raise BlendsDisabled (409) while Blend is off. Routes without an account (``/public/blends``) call it
    themselves."""
    if not config.enabled(db):
        raise BlendsDisabled(OFF)


def _person(db: DB, user: Annotated[User, Depends(require("library.stream"))]) -> User:
    check_enabled(db)
    return user


def _creator(db: DB, user: Annotated[User, Depends(require("library.stream", access.PERMISSION))]) -> User:
    check_enabled(db)
    return user


def _admin(db: DB, user: Annotated[User, Depends(require("system.manage"))]) -> User:
    check_enabled(db)
    return user


def _with_names(ctx: Auth) -> bool:
    return ctx.api_key is None


BlendUser = Annotated[User, Depends(_person)]
BlendCreator = Annotated[User, Depends(_creator)]
BlendAdmin = Annotated[User, Depends(_admin)]
WithNames = Annotated[bool, Depends(_with_names)]


def refuse_demo(user: User) -> None:
    """Demo guests join, invite and share nothing (403 ``demo_restricted``)."""
    demo.refuse(user, "public_sharing")


# --- rate limits (decisions §2) ---------------------------------------------------------------------------------------


def limit_join(limiter: RateLimiter, ip: str | None) -> None:
    """Opening and accepting invitations: 30 in 10 minutes per address (codes can't be tried out)."""
    limiter.consume(RateLimit(f"blend-join:{ip or 'unknown'}", 30, 600))


def limit_invitations(limiter: RateLimiter, user: User) -> None:
    """Inviting people and making links: 50 an hour per person."""
    limiter.consume(RateLimit(f"blend-invite:{user.id}", 50, 3600))


def limit_feedback(limiter: RateLimiter, user: User) -> None:
    """Votes and vetoes: 120 a minute per person."""
    limiter.consume(RateLimit(f"blend-feedback:{user.id}", 120, 60))


def limit_guest(limiter: RateLimiter, ip: str | None, member_id: uuid.UUID | None = None) -> None:
    """Everything guests do: 240 a minute per address and, once it's known who it is, 60 a minute per guest."""
    limits = [RateLimit(f"blend-guest-ip:{ip or 'unknown'}", 240, 60)]
    if member_id is not None:
        limits.append(RateLimit(f"blend-guest:{member_id}", 60, 60))
    limiter.consume(*limits)


# --- jobs -----------------------------------------------------------------------------------------------------------

_INTERNAL = "Something went wrong."
_INTERNAL_RETRY = "Something went wrong. Sonara tries again by itself."


def _public(values: dict[str, Any] | None) -> dict[str, Any]:
    """Without internal keys (``_flow_origin``, what a run took over, who asks next)."""
    return {k: v for k, v in (values or {}).items() if not str(k).startswith("_")}


def job_out(job: BlendJob, user: User, granted: Access | None = None) -> BlendJobOut:
    """A job for someone who may see it (``jobs.visible``). ``granted``: their access to its Blend."""
    yours = job.requested_by_id is not None and job.requested_by_id == user.id
    result = _public(job.result)
    code = result.pop("code", None)
    error = job.error
    if error is not None and code == "internal_error":  # the exception's own words are for the log
        error = _INTERNAL if job.status not in registry.ACTIVE_JOB_STATUSES else _INTERNAL_RETRY
    if job.status == "failed" and code:
        result["code"] = code
    # a job that starts over (``jobs.start_over``) stops only to begin again: it isn't being cancelled
    stopping = job.cancel_requested and not (job.params or {}).get(jobs.AGAIN)
    running = job.status in registry.ACTIVE_JOB_STATUSES and not stopping
    return BlendJobOut(
        id=job.id, blend_id=job.blend_id, kind=job.kind, label=registry.JOB_LABELS[job.kind],
        status=job.status, trigger=(job.params or {}).get("trigger"), origin=job.origin, yours=yours,
        step=job.step, waiting_for=job.waiting_for, progress=_public(job.progress), result=result, error=error,
        cancel_requested=stopping,
        can_cancel=running and (yours or (granted is not None and granted.generate)),
        next_attempt_at=job.next_attempt_at, created_at=job.created_at, started_at=job.started_at,
        finished_at=job.finished_at,
    )  # fmt: skip


def accepted(job: BlendJob, user: User, granted: Access | None = None) -> BlendJobAccepted:
    """The 202 answer of a route that started (or found) a job."""
    return BlendJobAccepted(job=job_out(job, user, granted))


# --- Blends ---------------------------------------------------------------------------------------------------------


def blends_out(
    db: Session, user: User, blends: Sequence[Blend], *, names: bool = True
) -> list[dict[str, Any]]:
    """Blends for a list, as their participant sees them (one batch of queries): what it is, who is in it, the cover and
    what the person asking may do. Blends they aren't in are left out."""
    ids = [b.id for b in blends]
    granted = access.access_map(db, user, ids)
    counts = service.participant_counts(db, ids)
    covers = service.cover_artwork_ids(db, [b for b in blends if b.artwork_id is None])
    faces = naming.faces(db, ids, user) if names else {}
    busy = set(
        db.scalars(
            select(BlendJob.blend_id).where(
                BlendJob.blend_id.in_(ids),
                BlendJob.kind == "generate",
                BlendJob.status.in_(registry.ACTIVE_JOB_STATUSES),
            )
        )
    )
    return [
        {
            "id": str(b.id),
            "name": b.name,
            "description": b.description,
            "type": b.type,
            "status": b.status,
            "mode": b.mode,
            "weighting": b.weighting,
            "artwork_url": artwork_url(b.artwork_id),
            "cover_urls": [artwork_url(a) for a in covers.get(b.id, [])],
            **counts[b.id],
            "people": faces.get(b.id, [])[:8],
            "role": granted[b.id].role,
            "access": granted[b.id].needs(),
            "generating": b.id in busy,
            "has_playlist": b.current_snapshot_id is not None,
            "created_at": utc_iso(b.created_at),
            "updated_at": utc_iso(b.updated_at),
            "expires_at": utc_iso(b.expires_at),
            "archived_at": utc_iso(b.archived_at),
            "last_generated_at": utc_iso(b.last_generated_at),
            "next_refresh_at": utc_iso(b.next_refresh_at),
        }
        for b in blends
        if b.id in granted
    ]


def _labels(db: Session, settings: config.BlendConfig) -> dict[str, dict[str, str]]:
    """Names for the genre and artist ids in the settings (artists the person asking may see)."""
    content = settings.rules.content
    genres = [*content.genres.include, *content.genres.exclude]
    found: dict[str, dict[str, str]] = {"genres": {}, "artists": {}}
    if genres:
        found["genres"] = {str(g.id): g.name for g in db.scalars(select(Genre).where(Genre.id.in_(genres)))}
    if content.artists_exclude:
        artists = db.scalars(select(Artist).where(Artist.id.in_(content.artists_exclude)))
        found["artists"] = {str(a.id): a.name for a in artists}
    return found


def _settings_out(blend: Blend, granted: Access) -> tuple[config.BlendConfig, dict[str, Any]]:
    settings = config.load(blend)
    shown = config.dump(settings)
    shown["artwork"].pop("inputs_hash", None)
    if not granted.configure:  # what an extension was given (an address, a key) is for those who set it up
        for extension in shown["rules"]["extensions"]:
            extension["config"] = {}
    return settings, shown


def blend_out(
    db: Session, user: User, blend: Blend, granted: Access, *, names: bool = True
) -> dict[str, Any]:
    """One Blend for its page: the list's fields and its settings, the state of its playlist, the generation that is
    running and the person's own membership."""
    settings, shown = _settings_out(blend, granted)
    member = access.member_of(db, blend.id, user)
    snapshot = db.get(BlendSnapshot, blend.current_snapshot_id) if blend.current_snapshot_id else None
    running = jobs.active_generation(db, blend.id)
    limits = config.settings(db)
    error = blend.last_error
    return {
        **blends_out(db, user, [blend], names=names)[0],
        "version": blend.version,
        "timezone": blend.timezone,
        "allow_guests": blend.allow_guests,
        "guests_available": limits.guests_enabled,
        "settings": shown,
        "labels": _labels(db, settings),
        "roles": access.matrix(settings.permissions),
        "capacity": service.capacity(blend, limits),
        "min_participants": registry.MIN_PARTICIPANTS.get(blend.type, 2),
        "snapshot": None if snapshot is None else {
            "id": str(snapshot.id),
            "number": snapshot.number,
            "kind": snapshot.kind,
            "trigger": snapshot.trigger,
            "created_at": utc_iso(snapshot.created_at),
            "warnings": _warnings(snapshot.warnings),
        },
        # why the playlist is out of date, never since when: that would tell when someone cast an anonymous vote
        "outdated": list(blend.dirty_reasons or []) if blend.dirty_since is not None else [],
        "job": job_out(running, user, granted).model_dump(mode="json") if running is not None else None,
        "last_error": {k: error.get(k) for k in ("code", "message", "hint", "at")} if error else None,
        "me": None if member is None else {
            "member_id": str(member.id),
            "role": member.role,
            "color": member.color,
            "anonymous": member.anonymous,
            "joined_at": utc_iso(member.joined_at),
            "consent_outdated": consent.outdated(blend, member),
            "keep_playlist": member.keep_playlist,
            "playlist_id": str(member.playlist_id) if member.playlist_id else None,
            "in_library": not workspace.is_hidden(db, user, f"blend:{blend.id}"),
        },
    }  # fmt: skip


def _warnings(stored: Iterable[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Stored warnings with today's words (codes this version doesn't know are left out)."""
    found = []
    for warning in stored or []:
        try:
            found.append(registry.warning(str(warning.get("code"))))
        except ValueError:
            continue
    return found


# --- people and tracks ------------------------------------------------------------------------------------------------


def participant_out(person: naming.Person) -> dict[str, Any]:
    """A participant for the list of who is in a Blend (``naming.people``). Anonymous people are "Participant", without
    their color: nothing else in an answer that has one or the other leads back to this entry."""
    hidden = person.listed is None and not person.you
    return {
        "member_id": str(person.member_id),
        "name": "You" if person.you else person.listed or naming.NOT_LISTED,
        "color": None if hidden else person.color,
        "you": person.you,
        "anonymous": person.listed is None,
        "kind": person.kind,
        "role": person.role,
    }


def tracks_out(resolved: Resolved) -> dict[str, Any]:
    """``{items, hidden, skipped, warnings}`` for a list of tracks (``items.resolve``)."""
    return {
        "items": [item.out() for item in resolved.items],
        "hidden": resolved.hidden,
        "skipped": resolved.skipped,
        "warnings": resolved.warnings,
    }
