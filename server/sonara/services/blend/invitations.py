"""Inviting people to a Blend (decisions §8.1): to one person of this server, or with a link for people who have an
account here. Being invited shares nothing: people take part only when they join with their own choices
(:func:`accept` → ``members.join``).

**Checked again when it's used** (:func:`problem`): the invitation is open and not used up, the Blend isn't archived or
over, links are still allowed on the server, and whoever made it is still in the Blend, with an active account, and may
still invite with that role. To the person using it all of these are one answer: the invitation doesn't work.

**Neutral answers.** Whoever can't be invited (unknown, turned off, no music access, doesn't want to be invited, in the Blend
under their name, or with an invitation waiting) gives the same answer and isn't in :func:`find_people`.

**What the inviting side never learns**: that someone declined, or takes part without their name. For them all of these
look like an invitation nobody has answered yet. An invitation stays in their list until it runs out or is taken back
(:func:`_waiting`), unless the person joined under their name (``uses`` is 1 then). Inviting someone who is in the Blend
without their name works like inviting anybody: the row is real, the person just isn't told (:func:`_quiet`) and finds it
should they leave. The same for 30 days after they declined. Otherwise trying out names would find out who "Participant" is.

**Links** hold 32 random bytes; only their SHA-256 is stored, so a link is shown once, when it's made or renewed. They never
make an account. Links for guests (``for_guests``) are builder BQ's (``guests.py``) and don't work here.

Callers have the Blend's row locked for everything that changes something. The routers write the audit entries.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import (
    BlendFull,
    BlendInvitationInvalid,
    Conflict,
    Forbidden,
    NotFound,
    ValidationFailed,
)
from sonara.core.security import hash_token, new_token
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Blend, BlendInvitation, BlendMember, User, UserPreferences
from sonara.services.blend import access, config, consent, members, naming, preferences, service, signals

__all__ = [
    "DEFAULT_HOURS",
    "MAX_OPEN",
    "accept",
    "close_links",
    "decline",
    "find",
    "find_people",
    "invite",
    "invited_to",
    "link",
    "mine",
    "offer",
    "open_for",
    "overview",
    "pending",
    "pending_out",
    "problem",
    "renew",
    "revoke",
    "withdraw_from",
]

DEFAULT_HOURS = 7 * 24
MAX_OPEN = 100  # open invitations of one Blend (links for guests have their own limit: guests.py)
DECLINED_FOR = timedelta(days=30)  # who said no isn't notified of invitations to the same Blend for this long
TOKEN_PREFIX = "sbi_"  # noqa: S105 - what the token starts with, not a token
MAX_TOKEN = 200
_NOT_IN = "This Blend doesn't exist or you're not in it."
_INVALID = "This invitation doesn't work (anymore). Ask for a new one."
_NEUTRAL = "This person can't be invited."


def _neutral() -> ValidationFailed:
    return ValidationFailed({"user_id": [_NEUTRAL]}, message=_NEUTRAL)


def _open() -> Any:
    """SQL: for the person invited, not settled (it may still have run out or be used up)."""
    return (
        BlendInvitation.accepted_at.is_(None)
        & BlendInvitation.declined_at.is_(None)
        & BlendInvitation.revoked_at.is_(None)
    )


def _waiting(now: datetime) -> Any:
    """SQL: for the side that invites, waiting for an answer. Says nothing about one that was declined, or accepted by
    someone who takes part without their name: those wait like any other."""
    return (
        BlendInvitation.revoked_at.is_(None)
        & (BlendInvitation.expires_at > now)
        & (BlendInvitation.max_uses.is_(None) | (BlendInvitation.uses < BlendInvitation.max_uses))
    )


def _unanswered(row: BlendInvitation) -> bool:
    """:func:`_open` for a row at hand."""
    return row.accepted_at is None and row.declined_at is None and row.revoked_at is None


# --- who can be invited -----------------------------------------------------------------------------------------------


def _named(db: Session, blend: Blend, user_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Those of these people who are in the Blend for everyone in it to see."""
    rows = db.scalars(
        select(BlendMember.user_id).where(
            BlendMember.blend_id == blend.id,
            BlendMember.status == "active",
            BlendMember.anonymous.is_(False),
            BlendMember.user_id.in_(user_ids),
        )
    )
    return {i for i in rows if i is not None}


def _taken(db: Session, blend: Blend, user_ids: list[uuid.UUID], *, now: datetime) -> set[uuid.UUID]:
    """Those of these people who are in the Blend under their name or have an invitation to it waiting."""
    asked = db.scalars(
        select(BlendInvitation.invited_user_id).where(
            BlendInvitation.blend_id == blend.id, BlendInvitation.invited_user_id.in_(user_ids), _waiting(now)
        )
    )
    return _named(db, blend, user_ids) | {i for i in asked if i is not None}


def _quiet(db: Session, blend: Blend, person: User, *, now: datetime) -> bool:
    """Whether someone isn't told of an invitation: they're in the Blend (without their name), or said no lately. Nobody
    else may learn of it."""
    declined = db.scalar(
        select(BlendInvitation.id)
        .where(
            BlendInvitation.blend_id == blend.id,
            BlendInvitation.invited_user_id == person.id,
            BlendInvitation.declined_at > now - DECLINED_FOR,
        )
        .limit(1)
    )
    return declined is not None or access.member_of(db, blend.id, person) is not None


def _reachable(db: Session, people: list[User]) -> list[User]:
    """Those who can take part in Blends at all and want to be invited."""
    ids = [p.id for p in people]
    if ids:  # one query: ``preferences.get`` finds them in the session
        db.scalars(select(UserPreferences).where(UserPreferences.user_id.in_(ids))).all()
    return [
        p
        for p in people
        if p.kind == "person"
        and p.is_active
        and p.has_permission("library.stream")
        and preferences.get(db, p).allow_invites
    ]


def find_people(
    db: Session, user: User, q: str, *, blend: Blend | None = None, limit: int = 20
) -> list[User]:
    """People of this server who can be invited, by username or display name. ``blend``: without those who can't be
    invited to that one (see the module)."""
    from sonara.services import playlists

    wide = limit * 5
    while True:
        found = playlists.find_people(db, user, q, limit=wide)
        people = _reachable(db, found)
        if blend is not None and people:
            taken = _taken(db, blend, [p.id for p in people], now=utcnow())
            people = [p for p in people if p.id not in taken]
        if len(people) >= limit or len(found) < wide or wide >= 2000:
            return people[:limit]
        wide *= 4


# --- making them ------------------------------------------------------------------------------------------------------


def _message(text: str | None) -> str | None:
    cleaned = "".join(c for c in text or "" if c == "\n" or (ord(c) >= 32 and ord(c) != 127)).strip()
    return cleaned[:500] or None


def _until(db: Session, hours: int | None, *, now: datetime) -> datetime:
    """When it ends: 1 hour to the server's limit (default 7 days, or the limit when that is shorter)."""
    most = config.settings(db).invitation_max_days * 24
    if hours is None:
        hours = min(DEFAULT_HOURS, most)
    if not 1 <= hours <= most:
        days = most // 24
        raise ValidationFailed(
            {
                "expires_in_hours": [
                    f"Between 1 hour and {days} {'day' if days == 1 else 'days'} ({most} hours)."
                ]
            }
        )
    return now + timedelta(hours=hours)


def _check_role(granted: access.Access, role: str) -> None:
    if role not in members.JOIN_ROLES:
        raise ValidationFailed({"role": ["Choose administrator, curator, participant or viewer."]})
    if role not in members.roles_for(granted, inviting=True):
        raise Forbidden(
            "You can't invite someone with this role.", details={"need": _need(role), "role": granted.role}
        )


def _need(role: str) -> str:
    return {"administrator": "manage_admins", "curator": "manage_members"}.get(role, "invite")


def _check_open(db: Session, blend: Blend, *, now: datetime) -> None:
    waiting = db.scalars(
        select(BlendInvitation.id)
        .where(BlendInvitation.blend_id == blend.id, BlendInvitation.for_guests.is_(False), _waiting(now))
        .limit(MAX_OPEN)
    ).all()
    if len(waiting) >= MAX_OPEN:
        raise Conflict(f"This Blend has {MAX_OPEN} open invitations. Take some back first.")


def invite(
    db: Session,
    blend: Blend,
    granted: access.Access,
    user: User,
    person_id: uuid.UUID,
    *,
    role: str = "participant",
    message: str | None = None,
    hours: int | None = None,
    now: datetime | None = None,
) -> BlendInvitation:
    """Invite one person (``granted.invite`` was checked). They're told, unless they said no lately or are in the Blend
    without their name (the answer is the same then); nothing about them is read."""
    now = now or utcnow()
    _check_role(granted, role)
    ends = _until(db, hours, now=now)
    service.check_room(db, blend, role)
    _check_open(db, blend, now=now)
    person = db.get(User, person_id)
    if person is None or person.id == user.id or not _reachable(db, [person]):
        raise _neutral()
    if person.id in _named(db, blend, [person.id]):
        raise _neutral()
    for old in db.scalars(
        select(BlendInvitation).where(
            BlendInvitation.blend_id == blend.id,
            BlendInvitation.invited_user_id == person.id,
            _open() | _waiting(now),
        )
    ).all():
        if problem(db, blend, old, now=now, answers=False) is None:
            raise _neutral()
        _end(db, blend, old, "expired" if old.expires_at <= now else "revoked", now=now)
    row = BlendInvitation(
        blend_id=blend.id, invited_user_id=person.id, role=role, message=_message(message),
        created_by_member_id=granted.member_id, expires_at=ends, max_uses=1,
    )  # fmt: skip
    db.add(row)
    db.flush()
    if not _quiet(db, blend, person, now=now):
        signals.send(
            db, blend, "invited", actor_id=user.id, invitation_id=row.id, user_id=person.id, role=role
        )
    return row


def link(
    db: Session,
    blend: Blend,
    granted: access.Access,
    *,
    role: str = "participant",
    message: str | None = None,
    hours: int | None = None,
    max_uses: int | None = 1,
    now: datetime | None = None,
) -> tuple[BlendInvitation, str]:
    """A link for people with an account (``granted.invite`` was checked), and its token: only its hash is kept.
    ``max_uses`` None: as often as there is room."""
    now = now or utcnow()
    if not config.settings(db).allow_links:
        raise Forbidden("Invitation links are turned off on this server. Invite people by name.")
    _check_role(granted, role)
    ends = _until(db, hours, now=now)
    service.check_room(db, blend, role)
    _check_open(db, blend, now=now)
    token = TOKEN_PREFIX + new_token()
    row = BlendInvitation(
        blend_id=blend.id, token_hash=hash_token(token), role=role, message=_message(message),
        created_by_member_id=granted.member_id, expires_at=ends, max_uses=max_uses,
    )  # fmt: skip
    db.add(row)
    db.flush()
    return row, token


# --- looking after them -----------------------------------------------------------------------------------------------


def _manages(granted: access.Access, invitation: BlendInvitation) -> bool:
    """Who sees and takes back an invitation: whoever made it, and those who manage people, up to the roles they may give
    themselves."""
    if invitation.created_by_member_id == granted.member_id:
        return True
    return granted.manage_members and invitation.role in members.roles_for(granted, inviting=True)


def pending(
    db: Session, blend: Blend, granted: access.Access, *, now: datetime | None = None
) -> list[BlendInvitation]:
    """The invitations of a Blend that wait for an answer, for someone who may look after them, newest first (no links
    for guests). See the module for what it doesn't tell."""
    rows = db.scalars(
        select(BlendInvitation)
        .where(BlendInvitation.blend_id == blend.id, BlendInvitation.for_guests.is_(False), _waiting(now or utcnow()))
        .order_by(BlendInvitation.created_at.desc(), BlendInvitation.id)
    ).all()  # fmt: skip
    named = _named(db, blend, [r.invited_user_id for r in rows if r.invited_user_id is not None])
    return [row for row in rows if _manages(granted, row) and row.invited_user_id not in named]


def find(db: Session, blend: Blend, granted: access.Access, invitation_id: uuid.UUID) -> BlendInvitation:
    """One of :func:`pending`, locked (NotFound otherwise)."""
    row = db.scalar(
        select(BlendInvitation)
        .where(BlendInvitation.id == invitation_id, BlendInvitation.blend_id == blend.id,
               BlendInvitation.for_guests.is_(False), _waiting(utcnow()))
        .with_for_update()
    )  # fmt: skip
    if row is None or not _manages(granted, row):
        raise NotFound("This invitation isn't open anymore.")
    return row


def _close(db: Session, blend: Blend, row: BlendInvitation, status: str, *, now: datetime) -> None:
    """Settle an invitation; the invited person (nobody for links) is told."""
    if status == "accepted":
        row.accepted_at = now
    elif status == "declined":
        row.declined_at = now
    else:
        row.revoked_at = now
    db.flush()
    if row.invited_user_id is not None:
        signals.send(
            db, blend, "invitation_closed", invitation_id=row.id, user_id=row.invited_user_id, status=status
        )


def _end(db: Session, blend: Blend, row: BlendInvitation, status: str, *, now: datetime) -> None:
    """End an invitation for both sides. One the person answered already ends only for the side that invites."""
    if _unanswered(row):
        _close(db, blend, row, status, now=now)
    else:
        row.revoked_at = now
        db.flush()


def revoke(db: Session, blend: Blend, row: BlendInvitation, *, now: datetime | None = None) -> None:
    """Take an invitation back."""
    _end(db, blend, row, "revoked", now=now or utcnow())


def renew(
    db: Session,
    blend: Blend,
    granted: access.Access,
    user: User,
    row: BlendInvitation,
    *,
    hours: int | None = None,
    now: datetime | None = None,
) -> tuple[BlendInvitation, str | None]:
    """Send an invitation again: the time starts anew and the person is told once more (unless :func:`_quiet`; then what
    they answered stays, and the answer here is the same). A link gets a new address (the old one isn't known anymore and
    stops working), and its uses start from nothing. It's the inviter's from now on, so it needs the same rights as
    making it."""
    now = now or utcnow()
    _check_role(granted, row.role)
    if row.token_hash is not None and not config.settings(db).allow_links:
        raise Forbidden("Invitation links are turned off on this server. Invite people by name.")
    service.check_room(db, blend, row.role)
    row.expires_at = _until(db, hours, now=now)
    row.created_by_member_id = granted.member_id
    token: str | None = None
    if row.token_hash is not None:
        token = TOKEN_PREFIX + new_token()
        row.token_hash, row.uses = hash_token(token), 0
    person = db.get(User, row.invited_user_id) if row.invited_user_id is not None else None
    tell = person is not None and not _quiet(db, blend, person, now=now)
    if tell:  # they declined long ago, or left since
        row.accepted_at, row.declined_at = None, None
    db.flush()
    if person is not None and tell:
        signals.send(
            db, blend, "invited", actor_id=user.id, invitation_id=row.id, user_id=person.id, role=row.role
        )
    return row, token


def withdraw_from(db: Session, blend: Blend, member: BlendMember, *, now: datetime) -> None:
    """Someone leaves the Blend: the invitations they made end with their membership (:func:`problem` would refuse them
    anyway; the invited people shouldn't see them any longer)."""
    for row in db.scalars(
        select(BlendInvitation).where(
            BlendInvitation.created_by_member_id == member.id, _open() | _waiting(now)
        )
    ).all():
        _end(db, blend, row, "revoked", now=now)


def close_links(db: Session, blend: Blend, *, now: datetime | None = None) -> int:
    """End every open link of the Blend, also those for guests (someone was removed and may have one)."""
    rows = db.scalars(
        select(BlendInvitation).where(
            BlendInvitation.blend_id == blend.id, BlendInvitation.token_hash.is_not(None), _open()
        )
    ).all()
    for row in rows:
        _close(db, blend, row, "revoked", now=now or utcnow())
    return len(rows)


# --- using them -------------------------------------------------------------------------------------------------------


def problem(
    db: Session, blend: Blend, row: BlendInvitation, *, now: datetime | None = None, answers: bool = True
) -> str | None:
    """Why an invitation doesn't work now (None: it does). For this server's own use: whoever holds it only hears
    that it doesn't. ``answers=False``: for the side that invites, which doesn't learn what the person answered."""
    now = now or utcnow()
    if row.revoked_at is not None or (answers and row.declined_at is not None):
        return "closed"
    if (answers and row.accepted_at is not None) or (row.max_uses is not None and row.uses >= row.max_uses):
        return "used"
    if row.expires_at <= now:
        return "expired"
    if blend.status not in access.OPEN_STATUSES:
        return "blend_closed"
    if row.token_hash is not None and not config.settings(db).allow_links:
        return "links_off"
    maker = db.get(BlendMember, row.created_by_member_id) if row.created_by_member_id is not None else None
    person = db.get(User, maker.user_id) if maker is not None and maker.user_id is not None else None
    if maker is None or maker.status != "active" or person is None or not person.is_active:
        return "inviter_gone"
    granted = access.access_of(blend, maker, person.permission_codes)
    if not (granted.guest_links if row.for_guests else row.role in members.roles_for(granted, inviting=True)):
        return "inviter_not_allowed"
    return None


def _by_token(db: Session, token: str, *, lock: bool = False) -> BlendInvitation | None:
    if not token or len(token) > MAX_TOKEN:
        return None
    query = select(BlendInvitation).where(
        BlendInvitation.token_hash == hash_token(token), BlendInvitation.for_guests.is_(False)
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _direct(db: Session, blend_id: uuid.UUID, user: User, *, lock: bool = False) -> BlendInvitation | None:
    """The person's own open invitation to a Blend."""
    query = select(BlendInvitation).where(
        BlendInvitation.blend_id == blend_id, BlendInvitation.invited_user_id == user.id, _open()
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def open_for(db: Session, user: User, *, token: str) -> tuple[Blend, BlendInvitation | None]:
    """The Blend a link leads to, and the invitation (None: they're in the Blend already, so the link has nothing to
    give them). Raises BlendInvitationInvalid."""
    row = _by_token(db, token)
    blend = db.get(Blend, row.blend_id) if row is not None else None
    if row is None or blend is None:
        raise BlendInvitationInvalid(_INVALID)
    if access.member_of(db, blend.id, user) is not None:
        return blend, None
    if problem(db, blend, row) is not None:
        raise BlendInvitationInvalid(_INVALID)
    return blend, row


def invited_to(db: Session, user: User, blend_id: uuid.UUID) -> tuple[Blend, BlendInvitation]:
    """The Blend someone was invited to by name. NotFound as for any Blend they aren't in when nobody invited them;
    BlendInvitationInvalid when the invitation stopped working."""
    row = _direct(db, blend_id, user)
    blend = db.get(Blend, blend_id) if row is not None else None
    if row is None or blend is None:
        raise NotFound(_NOT_IN)
    if problem(db, blend, row) is not None:
        raise BlendInvitationInvalid(_INVALID)
    return blend, row


def mine(db: Session, user: User) -> list[tuple[Blend, BlendInvitation]]:
    """The person's own open invitations that work, newest first."""
    rows = db.execute(
        select(BlendInvitation, Blend)
        .join(Blend, Blend.id == BlendInvitation.blend_id)
        .where(BlendInvitation.invited_user_id == user.id, _open(), BlendInvitation.expires_at > utcnow())
        .order_by(BlendInvitation.created_at.desc(), BlendInvitation.id)
        .limit(200)
    ).all()
    inside = set(
        db.scalars(
            select(BlendMember.blend_id).where(BlendMember.user_id == user.id, BlendMember.status == "active")
        )
    )
    return [(blend, row) for row, blend in rows if blend.id not in inside and problem(db, blend, row) is None]


def decline(db: Session, user: User, invitation_id: uuid.UUID, *, now: datetime | None = None) -> None:
    """Say no to one's own invitation. Whoever sent it isn't told: for them it waits for an answer until it runs out."""
    row = db.scalar(
        select(BlendInvitation)
        .where(BlendInvitation.id == invitation_id, BlendInvitation.invited_user_id == user.id, _open())
        .with_for_update()
    )
    blend = db.get(Blend, row.blend_id) if row is not None else None
    if row is None or blend is None:
        raise BlendInvitationInvalid(_INVALID)
    _close(db, blend, row, "declined", now=now or utcnow())


def accept(
    db: Session,
    user: User,
    blend_id: uuid.UUID,
    choices: consent.Choices,
    *,
    consent_version: int,
    token: str | None = None,
    viewer: bool = False,
    now: datetime | None = None,
) -> tuple[Blend, BlendMember]:
    """Join with one's own choices: by link (``token``) or with the invitation addressed to the person. ``viewer``: only
    listen, whatever the role of the invitation. Locks the Blend, then the invitation, and checks everything again, so a
    link with one use lets one person in and the last place goes to one."""
    now = now or utcnow()
    # looked up without a lock first: someone without an invitation locks nothing and learns nothing
    row = _by_token(db, token) if token is not None else _direct(db, blend_id, user)
    inside = access.member_of(db, blend_id, user) is not None
    if row is None or row.blend_id != blend_id:
        if inside:
            raise Conflict("You're already in this Blend.", details={"blend_id": str(blend_id)})
        raise BlendInvitationInvalid(_INVALID) if token is not None else NotFound(_NOT_IN)
    blend = db.scalar(
        select(Blend).where(Blend.id == blend_id).with_for_update().execution_options(populate_existing=True)
    )
    row = _by_token(db, token, lock=True) if token is not None else _direct(db, blend_id, user, lock=True)
    if blend is not None and access.member_of(db, blend_id, user) is not None:
        raise Conflict("You're already in this Blend.", details={"blend_id": str(blend_id)})
    if blend is None or row is None or problem(db, blend, row, now=now) is not None:
        raise BlendInvitationInvalid(_INVALID)
    member = members.join(
        db,
        blend,
        user,
        choices,
        role="viewer" if viewer else row.role,
        consent_version=consent_version,
        now=now,
    )
    if row.invited_user_id is None:
        row.uses += 1
    own = row if row.invited_user_id is not None else _direct(db, blend_id, user, lock=True)
    if own is not None:  # the one addressed to them is settled too, whichever they used
        if not member.anonymous:  # (otherwise whoever invited them would see who "Participant" is)
            own.uses = 1
        _close(db, blend, own, "accepted", now=now)
    db.flush()
    return blend, member


# --- what people see --------------------------------------------------------------------------------------------------


def _rules(settings: config.BlendConfig) -> dict[str, Any]:
    """What the playlist is made by, in short (the words for it are in ``GET /blends/options``)."""
    rules, voting = settings.rules, settings.voting
    return {
        "mode": settings.mode,
        "weighting": settings.weighting,
        "length": rules.length.model_dump(),
        "familiarity": rules.familiarity,
        "availability": rules.availability,
        "explicit": rules.content.explicit,
        "external_discoveries": rules.external_discoveries,
        "extensions": len(rules.extensions),
        "cadence": settings.refresh.cadence,
        "voting": {"enabled": voting.enabled, "rule": voting.rule, "applies_to": voting.applies_to},
    }


def _blend_out(db: Session, blend: Blend, people: naming.People, role: str | None) -> dict[str, Any]:
    from sonara.schemas.library import artwork_url

    counts = service.participant_counts(db, [blend.id])[blend.id]
    full = False
    if role is not None:
        try:
            service.check_room(db, blend, role)
        except BlendFull:
            full = True
    return {
        "id": str(blend.id),
        "name": blend.name,
        "description": blend.description,
        "type": blend.type,
        "status": blend.status,
        "artwork_url": artwork_url(blend.artwork_id),
        "expires_at": utc_iso(blend.expires_at),
        **counts,
        # only people who let their name be shown; the numbers say how many there are
        "people": sorted((p.name for p in people.present.values() if p.name and not p.you), key=str.casefold),
        "capacity": service.capacity(blend, config.settings(db)),
        "full": full,
        "rules": _rules(config.load(blend)),
    }


def _invitation_out(row: BlendInvitation, people: naming.People) -> dict[str, Any]:
    """An invitation for the person invited: never who else it is for."""
    return {
        "id": str(row.id) if row.invited_user_id is not None else None,  # to decline it
        "link": row.token_hash is not None,
        "role": row.role,
        "message": row.message,
        "from": naming.attribution(people, row.created_by_member_id),
        "expires_at": utc_iso(row.expires_at),
    }


def overview(db: Session, user: User, blend: Blend, row: BlendInvitation) -> dict[str, Any]:
    """``{invitation, blend}`` for someone invited: what the Blend is and who proposes it, before they share anything."""
    people = naming.people(db, blend, user)
    return {"invitation": _invitation_out(row, people), "blend": _blend_out(db, blend, people, row.role)}


def offer(
    db: Session, user: User, blend: Blend, row: BlendInvitation | None, member: BlendMember | None = None
) -> dict[str, Any]:
    """Everything the page for joining shows: :func:`overview` and what joining would share (``consent.offer``).
    ``member``: they're in the Blend already."""
    people = naming.people(db, blend, user)
    return {
        "member": member is not None,
        "invitation": _invitation_out(row, people) if row is not None else None,
        "blend": _blend_out(db, blend, people, row.role if row is not None else None),
        "consent": consent.offer(db, blend, user, member),
    }


def pending_out(db: Session, blend: Blend, viewer: User, rows: list[BlendInvitation]) -> list[dict[str, Any]]:
    """Waiting invitations for those who look after them. Who was invited by name is shown: they were named to invite
    them."""
    people = naming.people(db, blend, viewer)
    invited = {
        u.id: u for u in db.scalars(select(User).where(User.id.in_([r.invited_user_id for r in rows if r.invited_user_id])))
    }  # fmt: skip
    out: list[dict[str, Any]] = []
    for row in rows:
        person = invited.get(row.invited_user_id) if row.invited_user_id is not None else None
        out.append({
            "id": str(row.id),
            "link": row.token_hash is not None,
            "person": {"id": str(person.id), "username": person.username, "name": person.display_name}
            if person is not None else None,
            "role": row.role,
            "message": row.message,
            "by": naming.attribution(people, row.created_by_member_id),
            "uses": row.uses if row.token_hash is not None else None,
            "max_uses": row.max_uses if row.token_hash is not None else None,
            "works": problem(db, blend, row, answers=False) is None,
            "created_at": utc_iso(row.created_at),
            "expires_at": utc_iso(row.expires_at),
        })  # fmt: skip
    return out
