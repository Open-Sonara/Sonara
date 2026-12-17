"""Blends themselves (decisions §5.1): list, create, change, archive, restore, delete; what makes a Blend's playlist out
of date; and the state a generation leaves behind.

Callers check access first (``access.get_blend(db, user, id, need, lock=True)``); functions that take a ``blend`` and
change it expect its row to be locked. They flush but don't commit. Every change says what happened through
``signals``, and the routers write the audit entries (settings' names and counts, never what anyone shares).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.orm import Session

from sonara.core.errors import BlendFull, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    Album,
    Blend,
    BlendConsent,
    BlendEntry,
    BlendGuest,
    BlendJob,
    BlendMember,
    BlendSnapshot,
    Notification,
    Track,
    User,
)
from sonara.services.blend import access, config, consent, ledger, refresh, registry, signals
from sonara.services.settings import BlendSettings

__all__ = [
    "AdminBlend",
    "administration",
    "archive",
    "capacity",
    "check_room",
    "clean_name",
    "cover_artwork_ids",
    "create",
    "delete",
    "earliest_automatic",
    "expire",
    "list_for",
    "mark_dirty",
    "next_regular",
    "note_dirty",
    "participant_counts",
    "plan",
    "record_failure",
    "record_generated",
    "restore",
    "search",
    "update_settings",
]

OPEN = ("active", "paused")
CLOSED = ("archived", "expired")
# What a change of these settings means for the playlist: it no longer follows the rules.
_REMAKES = frozenset({"mode", "weighting", "rules", "voting", "type"})
_PLAIN = ("name", "description", "timezone", "expires_at", "allow_guests", "paused", "type")


def clean_name(value: str) -> str:
    """A Blend's name on one line; ValidationFailed when nothing is left."""
    cleaned = " ".join("".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in value).split())[:200]
    if not cleaned:
        raise ValidationFailed({"name": ["Give the Blend a name."]})
    return cleaned


# --- reading --------------------------------------------------------------------------------------------------------


def list_for(
    db: Session,
    user: User,
    *,
    status: str = "open",
    limit: int = 50,
    before: tuple[datetime, uuid.UUID] | None = None,
) -> list[Blend]:
    """The Blends the person is in, newest first. ``status``: ``open``, ``archived`` (ended ones too) or ``all``."""
    query = select(Blend).where(access.visible(user))
    if status == "open":
        query = query.where(Blend.status.in_(OPEN))
    elif status == "archived":
        query = query.where(Blend.status.in_(CLOSED))
    if before is not None:
        query = query.where(tuple_(Blend.created_at, Blend.id) < before)
    return list(db.scalars(query.order_by(Blend.created_at.desc(), Blend.id.desc()).limit(limit)))


def search(db: Session, user: User, text: str, *, limit: int = 10) -> list[Blend]:
    """The person's own Blends whose name contains ``text`` (open ones first)."""
    text = text.strip()
    if not text:
        return []
    pattern = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return list(
        db.scalars(
            select(Blend)
            .where(access.visible(user), Blend.name.ilike(pattern, escape="\\"))
            .order_by(Blend.status.in_(OPEN).desc(), func.lower(Blend.name), Blend.id)
            .limit(limit)
        )
    )


def participant_counts(db: Session, blend_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, dict[str, int]]:
    """``{blend id: {"participants": n, "guests": g, "viewers": v}}`` of who is in each Blend now (active accounts and
    valid guests). ``participants`` counts everyone whose taste may count, guests included; ``viewers`` only listen."""
    ids = list(blend_ids)
    if not ids:
        return {}
    rows = db.execute(
        select(BlendMember.blend_id, BlendMember.role, func.count())
        .outerjoin(User, User.id == BlendMember.user_id)
        .outerjoin(BlendGuest, BlendGuest.member_id == BlendMember.id)
        .where(BlendMember.blend_id.in_(ids), BlendMember.status == "active", access.present())
        .group_by(BlendMember.blend_id, BlendMember.role)
    ).all()
    out = {i: {"participants": 0, "guests": 0, "viewers": 0} for i in ids}
    for blend_id, role, count in rows:
        if role == "viewer":
            out[blend_id]["viewers"] += count
        else:
            out[blend_id]["participants"] += count
            if role == "guest":
                out[blend_id]["guests"] += count
    return out


def cover_artwork_ids(db: Session, blends: Iterable[Blend]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Up to four album covers per Blend from the first tracks of its playlist, for a mosaic when it has no cover of its
    own. In a request only albums of tracks the caller may see count (the session's restrictions)."""
    current = {b.current_snapshot_id: b.id for b in blends if b.current_snapshot_id is not None}
    if not current:
        return {}
    rows = db.execute(
        select(BlendEntry.snapshot_id, Album.artwork_id, func.min(BlendEntry.position).label("first"))
        .join(Track, Track.id == BlendEntry.track_id)
        .join(Album, Album.id == Track.album_id)
        .where(BlendEntry.snapshot_id.in_(list(current)), BlendEntry.removed_at.is_(None),
               Album.artwork_id.is_not(None))
        .group_by(BlendEntry.snapshot_id, Album.artwork_id)
        .order_by(BlendEntry.snapshot_id, "first")
    ).all()  # fmt: skip
    covers: dict[uuid.UUID, list[uuid.UUID]] = {}
    for snapshot_id, artwork_id, _first in rows:
        found = covers.setdefault(current[snapshot_id], [])
        if artwork_id is not None and len(found) < 4:
            found.append(artwork_id)
    return covers


def capacity(blend: Blend, limits: BlendSettings) -> int:
    """How many may take part (a Duo: two). Viewers of a Duo come on top, up to the server's limit for everyone."""
    return 2 if blend.type == "duo" else limits.max_participants


def check_room(db: Session, blend: Blend, role: str) -> None:
    """Raise BlendFull when nobody (with this role) fits in anymore. Call it with the Blend's row locked."""
    limits = config.settings(db)
    rows = db.scalars(
        select(BlendMember.role).where(BlendMember.blend_id == blend.id, BlendMember.status == "active")
    ).all()
    if len(rows) >= limits.max_participants:
        raise BlendFull(f"This Blend is full: this server allows {limits.max_participants} people in one.")
    if role != "viewer" and sum(r != "viewer" for r in rows) >= capacity(blend, limits):
        raise BlendFull("A Duo is for two people. Change its type to let more people in.")
    if role == "guest" and sum(r == "guest" for r in rows) >= limits.guests_per_blend:
        raise BlendFull(f"This server allows {limits.guests_per_blend} guests in one Blend.")


# --- creating and changing ------------------------------------------------------------------------------------------


def _check_owned(db: Session, user: User, limits: BlendSettings) -> None:
    owned = db.scalar(
        select(func.count())
        .select_from(BlendMember)
        .join(Blend, Blend.id == BlendMember.blend_id)
        .where(BlendMember.user_id == user.id, BlendMember.role == "owner", BlendMember.status == "active",
               Blend.status.in_(OPEN))
    )  # fmt: skip
    if (owned or 0) >= limits.max_blends_per_person:
        raise Conflict(
            f"You can have {limits.max_blends_per_person} Blends of your own at a time. Archive or delete one first.",
            details={"limit": limits.max_blends_per_person},
        )


def _zone(value: str | None) -> str:
    if not value or not config.valid_zone(value):
        raise ValidationFailed({"timezone": ["Choose a time zone, such as Europe/Berlin."]})
    return value


def _store(blend: Blend, settings: config.BlendConfig) -> None:
    blend.mode, blend.weighting = settings.mode, settings.weighting
    for name in config.SECTIONS:
        setattr(blend, name, config.dump(getattr(settings, name)))


def create(
    db: Session,
    user: User,
    *,
    name: str,
    type_: str,
    choices: consent.Choices,
    description: str = "",
    settings: Mapping[str, Any] | None = None,
    timezone: str | None = None,
    expires_at: datetime | None = None,
    allow_guests: bool = False,
    now: datetime | None = None,
) -> Blend:
    """A new Blend with ``user`` as its owner and first participant (creating is joining: ``choices`` are what they
    share). ``settings``: changes to the type's defaults, in the shape of :class:`config.BlendConfig`. The first
    playlist is made when someone joins, or when a participant asks for it."""
    from sonara.services.timemachine.preferences import zone_name

    now = now or utcnow()
    limits = config.settings(db)
    if type_ not in registry.TYPES:
        raise ValidationFailed({"type": ["Choose one of the Blend types."]})
    _check_owned(db, user, limits)
    chosen = config.apply(config.defaults(type_, limits), dict(settings or {}))
    config.check(db, chosen, type_=type_, expires_at=expires_at, now=now)
    from sonara.services.blend import artwork

    artwork.check(db, None, chosen.artwork)
    blend = Blend(
        name=clean_name(name),
        description=description.strip()[:2000],
        type=type_,
        timezone=_zone(timezone) if timezone else zone_name(db, user),
        expires_at=expires_at,
        allow_guests=allow_guests,
        created_by_id=user.id,
        dirty_since=now,
        dirty_reasons=["created"],
    )
    _store(blend, chosen)
    db.add(blend)
    db.flush()
    blend.next_refresh_at = next_regular(blend, now)
    member = BlendMember(blend_id=blend.id, user_id=user.id, role="owner", color=0, joined_at=now)
    db.add(member)
    db.flush()
    consent.record(db, blend, member, choices, now=now)
    signals.send(db, blend, "created", actor_id=user.id)
    return blend


def update_settings(
    db: Session,
    blend: Blend,
    changes: Mapping[str, Any],
    *,
    actor: User,
    granted: access.Access,
    expected_version: int | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Change a Blend (its row is locked; ``granted.configure`` was checked). ``changes`` may hold ``name``,
    ``description``, ``type``, ``timezone``, ``expires_at``, ``allow_guests``, ``paused`` and the settings of
    :class:`config.BlendConfig` (objects are merged). Returns the names of what really changed.

    Only the owner changes ``permissions``. Asking participants for more than before (``sharing_request``) raises
    ``consent_version``: nobody shares more until they confirm. New rules make the playlist out of date."""
    now = now or utcnow()
    if expected_version is not None and expected_version != blend.version:
        raise Conflict(
            "Someone else changed this Blend. Reload it and try again.",
            details={"current_version": blend.version},
        )
    unknown = set(changes) - {*_PLAIN, *config.BlendConfig.model_fields}
    if unknown:
        raise ValidationFailed({name: ["Unknown setting."] for name in sorted(unknown)})
    if "permissions" in changes and granted.role != "owner":
        raise Forbidden("Only the owner can change what roles may do.", details={"need": "manage_admins"})
    limits = config.settings(db)
    before = config.load(blend)
    after = config.apply(before, {k: v for k, v in changes.items() if k in config.BlendConfig.model_fields})
    type_ = str(changes.get("type", blend.type))
    if type_ not in registry.TYPES:
        raise ValidationFailed({"type": ["Choose one of the Blend types."]})
    expires_at = changes.get("expires_at", blend.expires_at)
    changed: list[str] = []
    plain: dict[str, Any] = {}
    if "name" in changes:
        plain["name"] = clean_name(str(changes["name"]))
    if "description" in changes:
        plain["description"] = str(changes["description"] or "").strip()[:2000]
    if "timezone" in changes:
        plain["timezone"] = _zone(str(changes["timezone"] or ""))
    if "allow_guests" in changes:
        plain["allow_guests"] = bool(changes["allow_guests"])
    plain["type"], plain["expires_at"] = type_, expires_at
    for name, value in plain.items():
        if getattr(blend, name) != value:
            changed.append(name)
    changed += [n for n in config.BlendConfig.model_fields if getattr(after, n) != getattr(before, n)]
    paused = changes.get("paused")
    if paused is not None and blend.status in OPEN and bool(paused) != (blend.status == "paused"):
        changed.append("paused")
    if not changed:
        return []
    touched = {*changed} & {"type", "expires_at", *config.BlendConfig.model_fields}
    if touched:
        if {"type", "mode"} & touched:
            touched.add("rules")
        if "type" in touched:
            touched.add("expires_at")
        elif "expires_at" not in touched:  # an end that has passed meanwhile isn't this change's problem
            touched.discard("expires_at")
        config.check(db, after, type_=type_, expires_at=expires_at, now=now, only=touched, before=before)
    if "artwork" in changed:
        from sonara.services.blend import artwork

        artwork.check(db, blend, after.artwork)
    if "type" in changed and type_ == "duo":
        there = participant_counts(db, [blend.id])[blend.id]["participants"]
        if there > 2:
            raise ValidationFailed({"type": [f"A Duo is for two people. {there} take part in this Blend."]})
    for name, value in plain.items():
        setattr(blend, name, value)
    _store(blend, after)
    if "paused" in changed:
        blend.status = "paused" if paused else "active"
    if after.sharing_request.raised(before.sharing_request):
        blend.consent_version += 1
    blend.version += 1
    db.flush()
    if {*changed} & _REMAKES:
        mark_dirty(db, [blend.id], "rules", now=now)
    plan(blend, limits, now=now)
    db.flush()
    signals.send(db, blend, "updated", actor_id=actor.id, fields=tuple(changed))
    return changed


def _stop_work(db: Session, blend: Blend) -> None:
    from sonara.services.blend import jobs

    for job in db.scalars(
        select(BlendJob).where(
            BlendJob.blend_id == blend.id,
            BlendJob.kind.in_(jobs.STOP_WHEN_CLOSED),
            BlendJob.status.in_(registry.ACTIVE_JOB_STATUSES),
        )
    ).all():
        jobs.cancel(db, job)


def archive(db: Session, blend: Blend, *, actor: User, now: datetime | None = None) -> None:
    """Keep the Blend as it is: nothing refreshes, nobody changes anything until it's restored."""
    if blend.status in CLOSED:
        return
    _stop_work(db, blend)
    blend.status, blend.archived_at, blend.next_refresh_at = "archived", now or utcnow(), None
    blend.version += 1
    db.flush()
    signals.send(db, blend, "archived", actor_id=actor.id)


def expire(db: Session, blend: Blend, *, now: datetime | None = None) -> None:
    """The Blend's end date passed (``blend.tick``)."""
    if blend.status in CLOSED:
        return
    _stop_work(db, blend)
    blend.status, blend.archived_at, blend.next_refresh_at = "expired", now or utcnow(), None
    blend.version += 1
    db.flush()
    signals.send(db, blend, "archived", expired=True)


def restore(
    db: Session, blend: Blend, *, actor: User, expires_at: datetime | None = None, now: datetime | None = None
) -> None:
    """Open an archived or ended Blend again. One whose end passed gets ``expires_at`` as its new end (none: it
    doesn't end; a Temporary Blend needs one)."""
    if blend.status in OPEN:
        return
    now = now or utcnow()
    end = blend.expires_at if blend.expires_at is not None and blend.expires_at > now else None
    end = expires_at if expires_at is not None else end
    if blend.type == "temporary" and end is None:
        raise ValidationFailed({"expires_at": ["Choose when this Blend ends."]})
    if end is not None and end <= now:
        raise ValidationFailed({"expires_at": ["Choose an end in the future."]})
    owner = db.scalar(
        select(User)
        .join(BlendMember, BlendMember.user_id == User.id)
        .where(BlendMember.blend_id == blend.id, BlendMember.role == "owner", BlendMember.status == "active")
    )
    if owner is not None:
        _check_owned(db, owner, config.settings(db))
    blend.status, blend.archived_at, blend.expires_at = "active", None, end
    blend.version += 1
    plan(blend, config.settings(db), now=now)
    db.flush()
    signals.send(db, blend, "restored", actor_id=actor.id)


def delete(db: Session, blend: Blend, *, actor: User | None = None) -> None:
    """Delete a Blend with everything in it. People's own record of their consent stays with them (closed). The
    signal ``deleted`` goes out first, so kept playlists and collections can be settled. Someone who deletes one
    (``actor``) can bring it back from the owner's recycle bin; a Blend nobody can run anymore just goes."""
    from sonara.services import workspace
    from sonara.services.blend import kept
    from sonara.services.vault import recycle

    blend_id = blend.id
    if actor is not None:
        from sonara.services.blend import vault

        vault.end_guests(db, blend)  # nothing about them is kept
        recycle.bin_delete(db, "blend", blend, actor_id=actor.id)
    people = [
        u
        for u in db.scalars(
            select(BlendMember.user_id).where(
                BlendMember.blend_id == blend_id, BlendMember.status == "active"
            )
        )
        if u is not None
    ]
    signals.send(db, blend, "deleted", actor_id=actor.id if actor else None, user_ids=tuple(people))
    db.execute(
        update(BlendConsent)
        .where(BlendConsent.blend_id == blend_id, BlendConsent.withdrawn_at.is_(None))
        .values(withdrawn_at=utcnow())
    )
    kept.let_go(db, [p for p in db.scalars(
        select(BlendMember.playlist_id).where(BlendMember.blend_id == blend_id)) if p is not None])  # fmt: skip
    workspace.forget(db, f"blend:{blend_id}")
    forget_notifications(db, blend_id)
    db.flush()
    db.execute(sql_delete(Blend).where(Blend.id == blend_id))
    db.expunge(blend)


def forget_notifications(db: Session, blend_id: uuid.UUID, user_id: uuid.UUID | None = None) -> None:
    """Delete the notifications about a Blend (of one person who left, or of everybody)."""
    where = [Notification.category == "blend", Notification.data["blend_id"].astext == str(blend_id)]
    if user_id is not None:
        where.append(Notification.user_id == user_id)
    db.execute(sql_delete(Notification).where(*where))


# --- when the playlist is out of date -------------------------------------------------------------------------------


def next_regular(blend: Blend, now: datetime) -> datetime | None:
    """The next refresh by the Blend's schedule (None: it has none, or the Blend isn't active)."""
    if blend.status != "active":
        return None
    return refresh.next_regular(config.load(blend).refresh, blend.timezone, now)


def earliest_automatic(blend: Blend, limits: BlendSettings, *, now: datetime) -> datetime:
    """When the next automatic refresh may start: ``min_interval_hours`` after the last playlist."""
    if blend.last_generated_at is None:
        return now
    return max(now, blend.last_generated_at + timedelta(hours=limits.min_interval_hours))


def note_dirty(blend: Blend, reason: str, *, now: datetime) -> None:
    """Remember why the playlist is out of date."""
    if reason not in registry.TRIGGERS:
        raise ValueError(f"unknown Blend trigger {reason!r}")
    blend.dirty_since = blend.dirty_since or now
    if reason not in (blend.dirty_reasons or []):
        blend.dirty_reasons = [*(blend.dirty_reasons or []), reason]


def plan(blend: Blend, limits: BlendSettings, *, now: datetime) -> None:
    """Work out ``next_refresh_at``: the regular time, or sooner when something changed that this Blend refreshes for
    by itself."""
    if blend.status != "active":
        blend.next_refresh_at = None
        return
    due = next_regular(blend, now)
    rules = config.load(blend).refresh
    if any(refresh.automatic(rules, reason) for reason in blend.dirty_reasons or [] if reason != "created"):
        soon = earliest_automatic(blend, limits, now=now)
        due = soon if due is None else min(due, soon)
    blend.next_refresh_at = due


# These refresh at once (as soon as the minimum interval allows); others wait for ``blend.tick``, which spreads them.
_AT_ONCE = ("join", "leave", "rules")


def mark_dirty(
    db: Session, blend_ids: Iterable[uuid.UUID], reason: str, *, now: datetime | None = None
) -> int:
    """Something changed that the playlists of these Blends don't know yet: ``join``, ``leave``, ``rules`` (settings
    and people's switches), ``taste``, ``new_music`` or ``feedback``. Remembers it, plans the refresh the Blend's
    settings call for, and stops a generation that is running when people or rules changed (it would use what isn't
    allowed anymore). Archived and ended Blends are left alone. Returns how many were marked."""
    from sonara.services.blend import jobs

    now = now or utcnow()
    limits = config.settings(db)
    ids = sorted(set(blend_ids))
    if not ids:
        return 0
    db.flush()
    blends = list(
        db.scalars(
            select(Blend)
            .where(Blend.id.in_(ids), Blend.status.in_(OPEN))
            .order_by(Blend.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for blend in blends:
        note_dirty(blend, reason, now=now)
        plan(blend, limits, now=now)
        db.flush()
        if reason not in _AT_ONCE or not limits.enabled:
            continue
        running = jobs.active_generation(db, blend.id)
        if refresh.automatic(config.load(blend).refresh, reason) or (
            running is not None and running.status == "running"
        ):
            jobs.request_refresh(db, blend, reason, now=now)
    return len(blends)


# --- what a generation leaves behind --------------------------------------------------------------------------------


def record_generated(
    db: Session,
    blend: Blend,
    snapshot: BlendSnapshot,
    *,
    job: BlendJob | None = None,
    tracks: int = 0,
    new_tracks: int = 0,
    now: datetime | None = None,
) -> None:
    """Make a finished snapshot the Blend's playlist (its row and entries are written, the Blend's row is locked):
    the last one ends, errors are forgotten, the next refresh is planned, ``snapshot_created`` and ``generated`` are
    sent."""
    now = now or utcnow()
    if blend.current_snapshot_id is not None:
        db.execute(
            update(BlendSnapshot)
            .where(BlendSnapshot.id == blend.current_snapshot_id, BlendSnapshot.current_to.is_(None))
            .values(current_to=now)
        )
    snapshot.current_from, snapshot.current_to = now, None
    blend.current_snapshot_id = snapshot.id
    blend.last_generated_at, blend.last_error = now, None
    ledger.forget(db, blend.id, "generation_failed")
    plan(blend, config.settings(db), now=now)
    db.flush()
    signals.send(db, blend, "snapshot_created", snapshot_id=snapshot.id, kind=snapshot.kind)
    signals.send(
        db, blend, "generated", job_id=job.id if job is not None else None, snapshot_id=snapshot.id,
        trigger=snapshot.trigger, tracks=tracks, new_tracks=new_tracks,
        warnings=tuple(str(w.get("code")) for w in snapshot.warnings or []),
        actor_id=job.requested_by_id if job is not None else None,
    )  # fmt: skip


def record_failure(
    db: Session,
    blend: Blend,
    code: str,
    message: str,
    *,
    job: BlendJob | None = None,
    now: datetime | None = None,
) -> None:
    """A generation failed for good: the last playlist stays and the Blend says what happened and what to do. The next
    try is the next regular refresh, or when someone asks. ``generation_failed`` says whether this cause is new."""
    now = now or utcnow()
    if code == "internal_error":  # the job's own error (for the log) may hold anything
        message = "Something went wrong while making the playlist."
    blend.last_error = {
        "code": code,
        "message": message or "The playlist couldn't be made.",
        "hint": registry.FAILURE_HINTS.get(code, registry.FAILURE_HINTS["generation_failed"]),
        "at": utc_iso(now),
    }
    blend.next_refresh_at = next_regular(blend, now)
    db.flush()
    first = ledger.once(db, blend.id, "generation_failed", code[:120])
    signals.send(
        db, blend, "generation_failed", job_id=job.id if job is not None else None, code=code, first=first
    )


# --- the server administrator's list --------------------------------------------------------------------------------


@dataclass(frozen=True)
class AdminBlend:
    """What an administrator of the server sees of a Blend: that it exists, whose it is and how big. Nothing in it."""

    id: uuid.UUID
    name: str
    owner: str | None
    status: str
    participants: int
    snapshots: int
    created_at: datetime
    last_generated_at: datetime | None


def administration(
    db: Session, *, limit: int = 50, before: tuple[datetime, uuid.UUID] | None = None
) -> list[AdminBlend]:
    """Every Blend of the server, newest first (``system.manage``; checked by the router). ``owner``: None when they take
    part without their name, which holds for administrators as well."""
    query = select(Blend)
    if before is not None:
        query = query.where(tuple_(Blend.created_at, Blend.id) < before)
    blends = list(db.scalars(query.order_by(Blend.created_at.desc(), Blend.id.desc()).limit(limit)))
    ids = [b.id for b in blends]
    owners = {
        row.blend_id: row.display_name or row.username
        for row in db.execute(
            select(BlendMember.blend_id, User.username, User.display_name)
            .join(User, User.id == BlendMember.user_id)
            .where(BlendMember.blend_id.in_(ids), BlendMember.role == "owner", BlendMember.status == "active",
                   BlendMember.anonymous.is_(False))
        )
    }  # fmt: skip
    snapshots = {
        row[0]: row[1]
        for row in db.execute(
            select(BlendSnapshot.blend_id, func.count())
            .where(BlendSnapshot.blend_id.in_(ids))
            .group_by(BlendSnapshot.blend_id)
        )
    }
    counts = participant_counts(db, ids)
    return [
        AdminBlend(b.id, b.name, owners.get(b.id), b.status, counts[b.id]["participants"] + counts[b.id]["viewers"],
                   snapshots.get(b.id, 0), b.created_at, b.last_generated_at)
        for b in blends
    ]  # fmt: skip


def get_any(db: Session, blend_id: uuid.UUID) -> Blend:
    """A Blend by id, locked, without a membership check: for the administration list and for jobs only."""
    blend = db.scalar(select(Blend).where(Blend.id == blend_id).with_for_update())
    if blend is None:
        raise NotFound("This Blend doesn't exist.")
    return blend
