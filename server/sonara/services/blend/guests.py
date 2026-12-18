"""Guests without an account (decisions §8.5; builder BQ): their links, their tokens and their way in and out. What they
enter and see is in ``guest_page``. A guest is a member of kind ``guest`` with a ``blend_guests`` row; their consent goes
through ``consent.record`` like anyone's.

**Links.** Who runs a Blend makes one (``blend_invitations`` with ``for_guests``): a random token shown once and stored as
its SHA-256, with one date that is both the last moment to join and the end of everybody's access who joined with it. It
lets people in only while whoever made it may still make links (:func:`_check_maker`). Links for people with an account
and guest links are never interchangeable.

**Tokens.** Joining gives the guest a token of their own (``sbg_…``, header ``X-Blend-Guest``), also shown once and stored
as its hash. :func:`enter` decides whether it still opens anything: maintenance, the server's switches, the token, the
Blend's status and switch, its owner, in this order. Unknown, expired and revoked tokens get one and the same answer.

**What a guest reads** from the library is read with the owner's restrictions and the Blend's own content rule
(:func:`viewer_of`), whatever the guest is shown.

**The way out.** Everything a guest gave goes with ``members.erase``: when they ask (:func:`leave`, also while guests or
Blend are turned off), when someone removes them (:func:`revoke`), when the Blend stops taking guests, when their time
is over (``blend.tick``, also while Blend is turned off), and when a restore or the recycle bin would bring them back
(:func:`end`, for ``blend/vault.py``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import (
    BlendArchived,
    BlendConsentRequired,
    BlendInvitationInvalid,
    BlendsDisabled,
    Conflict,
    GuestsDisabled,
    MaintenanceMode,
    NotFound,
    Unauthenticated,
    ValidationFailed,
)
from sonara.core.security import hash_token, new_token
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendFeedback, BlendGuest, BlendInvitation, BlendMember, User
from sonara.services import audit, restrictions
from sonara.services.blend import access, config, consent, feedback, members, service, signals, tick
from sonara.services.blend.config import Sharing
from sonara.services.blend.taste.document import GuestInput, GuestRating

__all__ = [
    "Guest",
    "Link",
    "Preview",
    "check_server",
    "create_link",
    "end",
    "enter",
    "find",
    "get_member",
    "guests_of",
    "join",
    "leave",
    "open_links",
    "preview",
    "publish_ratings",
    "rated",
    "ref",
    "revoke",
    "revoke_link",
    "update_details",
    "viewer_of",
]

TOKEN_PREFIX = "sbg_"  # noqa: S105 - a marker, not a secret
PAGE = "/blend-guest"  # the website's page; the token is the fragment, which browsers don't send
DEFAULT_HOURS = 7 * 24
OPEN_LINKS = 10  # per Blend
KEEP_CLOSED_LINKS = timedelta(days=30)
SEEN_EVERY = timedelta(minutes=5)

# Stands behind a guest's name wherever people are listed or named, so nobody can pass for a participant.
SUFFIX = " (guest)"
NAME_LENGTH = 40 - len(SUFFIX)
NO_NAME = "Guest"

# A guest has no account, so there is nothing about them to read: these switches can never be on.
_NOTHING = {
    "history": False,
    "statistics": False,
    "historical": False,
    "private_sessions": False,
    "modules": False,
}

_GONE = "This link doesn't work anymore. Ask the person who invited you for a new one."
_NO_LINK = "This guest link doesn't exist, was used up or taken back, or has expired."


# --- links (for the people who run a Blend) --------------------------------------------------------------------------


@dataclass(frozen=True)
class Link:
    """A new guest link. ``token`` exists only now."""

    row: BlendInvitation
    token: str

    @property
    def path(self) -> str:
        return f"{PAGE}#{self.token}"


def _open(now: datetime) -> tuple[Any, ...]:
    return (
        BlendInvitation.for_guests.is_(True),
        BlendInvitation.revoked_at.is_(None),
        BlendInvitation.expires_at > now,
        or_(BlendInvitation.max_uses.is_(None), BlendInvitation.uses < BlendInvitation.max_uses),
    )


def open_links(db: Session, blend: Blend, *, now: datetime | None = None) -> list[BlendInvitation]:
    """The guest links that still work, newest first."""
    return list(
        db.scalars(
            select(BlendInvitation)
            .where(BlendInvitation.blend_id == blend.id, *_open(now or utcnow()))
            .order_by(BlendInvitation.created_at.desc(), BlendInvitation.id)
        )
    )


def create_link(
    db: Session,
    blend: Blend,
    *,
    made_by: uuid.UUID | None,
    hours: int | None = None,
    max_uses: int | None = None,
    now: datetime | None = None,
) -> Link:
    """A new guest link (the Blend's row is locked; the need ``guest_links`` was checked). ``made_by``: the membership of
    who makes it."""
    now = now or utcnow()
    limits = config.settings(db)
    if not limits.guests_enabled:
        raise GuestsDisabled("Guests are turned off on this server.", details={"by": "server"})
    if not blend.allow_guests:
        raise GuestsDisabled("This Blend doesn't take guests.", details={"by": "blend"})
    if blend.type == "duo":
        raise Conflict("A Duo is for two people. Change its type to let guests in.")
    longest = limits.guest_max_days * 24
    hours = min(DEFAULT_HOURS, longest) if hours is None else hours
    if not 1 <= hours <= longest:
        raise ValidationFailed(
            {"expires_in_hours": [f"Choose between 1 hour and {limits.guest_max_days} days."]}
        )
    if len(open_links(db, blend, now=now)) >= OPEN_LINKS:
        raise Conflict(
            f"A Blend can have {OPEN_LINKS} open guest links. Take one back first.",
            details={"limit": OPEN_LINKS},
        )
    ends = now + timedelta(hours=hours)
    token = new_token()
    row = BlendInvitation(
        blend_id=blend.id, token_hash=hash_token(token), role="guest", for_guests=True, created_by_member_id=made_by,
        expires_at=min(ends, blend.expires_at) if blend.expires_at is not None else ends, max_uses=max_uses,
    )  # fmt: skip
    db.add(row)
    db.flush()
    db.refresh(row)
    return Link(row, token)


def revoke_link(db: Session, blend: Blend, link_id: uuid.UUID, *, now: datetime | None = None) -> None:
    """Take a guest link back (the Blend's row is locked): nobody joins with it anymore. Guests who came with it stay."""
    row = db.scalar(
        select(BlendInvitation)
        .where(BlendInvitation.id == link_id, BlendInvitation.blend_id == blend.id,
               BlendInvitation.for_guests.is_(True))
        .with_for_update()
    )  # fmt: skip
    if row is None:
        raise NotFound("This guest link doesn't exist.")
    row.revoked_at = row.revoked_at or now or utcnow()
    db.flush()


def guests_of(
    db: Session, blend: Blend, *, now: datetime | None = None
) -> list[tuple[BlendMember, BlendGuest]]:
    """The guests who are in a Blend now, in the order they joined."""
    rows = db.execute(
        select(BlendMember, BlendGuest)
        .join(BlendGuest, BlendGuest.member_id == BlendMember.id)
        .where(BlendMember.blend_id == blend.id, BlendMember.status == "active", BlendGuest.revoked_at.is_(None),
               BlendGuest.expires_at > (now or utcnow()))
        .order_by(BlendMember.joined_at, BlendMember.id)
    ).all()  # fmt: skip
    return [(member, guest) for member, guest in rows]


def get_member(db: Session, blend: Blend, member_id: uuid.UUID) -> BlendMember:
    """A guest of this Blend, also one whose time is over but who wasn't cleared away yet. Raises NotFound."""
    member = db.scalar(
        select(BlendMember).where(BlendMember.id == member_id, BlendMember.blend_id == blend.id,
                                  BlendMember.kind == "guest", BlendMember.status == "active")
    )  # fmt: skip
    if member is None:
        raise NotFound("This guest isn't in the Blend.")
    return member


def revoke(db: Session, blend: Blend, member: BlendMember, *, actor: User | None = None) -> None:
    """End a guest's access now (the Blend's row is locked): ``members.erase``, ``member_removed``,
    ``mark_dirty("leave")``. (Guests whose time is over are ended by ``blend.tick``.) A guest with a name who hadn't entered
    anything changes nothing in the playlist, so nothing is marked for them."""
    if member.kind != "guest":
        raise ValueError("only a guest's access is revoked")
    if member.status == "active":
        _end(db, blend, member, "removed", actor=actor)


def end(
    db: Session, blend: Blend, member: BlendMember, *, refresh: bool = True, now: datetime | None = None
) -> None:
    """End a guest's part the way it ends when they leave (the Blend's row is locked): everything they entered, voted and
    rated goes (``members.erase``), and ``member_left`` lets what was made of it go too. For ``blend.tick`` when a guest's
    time is over or their access was taken back, and for the Vault: a Blend that goes into the recycle bin, and guests a
    restore brought back. ``refresh`` False: the caller plans the next playlist itself (a restore), or there won't be one
    (a Blend that is being deleted); no clean-up job is queued either, as no job from before is still at work."""
    if member.kind != "guest":
        raise ValueError("only a guest's part is ended here")
    if member.status == "active":
        _end(db, blend, member, "left", refresh=refresh, now=now)


def _end(
    db: Session, blend: Blend, member: BlendMember, status: str, *, actor: User | None = None, refresh: bool = True,
    now: datetime | None = None,
) -> None:  # fmt: skip
    row = db.get(BlendGuest, member.id)
    said = select(BlendFeedback.id).where(BlendFeedback.member_id == member.id).limit(1)
    counted = (
        # for a guest without a name always: otherwise it would tell whether they had entered or rated anything
        feedback.hidden(member) or (row is not None and not stored(row).empty) or db.scalar(said) is not None
    )
    members.erase(db, blend, member, status=status, now=now)
    signals.send(
        db, blend, "member_removed" if status == "removed" else "member_left",
        actor_id=actor.id if actor is not None else None, member_id=member.id,
        participants=members.count(db, blend),
    )  # fmt: skip
    if counted and refresh:
        service.mark_dirty(db, [blend.id], "leave", now=now)
    if refresh:  # the Vault's ways: nothing that ran before a restore, or for a Blend being deleted, runs on
        members.clean_up_later(db, blend, member)


def stored(row: BlendGuest) -> GuestInput:
    """What a guest entered, as it counts now (nothing when it can't be read anymore)."""
    return _read(row.taste or {})


def rated(row: BlendGuest) -> list[GuestRating]:
    """A guest's ratings as they gave them, for themselves: also those that count with the next tick."""
    return stored(row).ratings if row.next_ratings is None else _read({"ratings": row.next_ratings}).ratings


def _read(values: dict[str, Any]) -> GuestInput:
    try:
        return GuestInput.model_validate(values)
    except ValueError:
        return GuestInput()


def publish_ratings(db: Session, blend: Blend) -> bool:
    """Let what guests without a name rated count from now on (the tick; the Blend's row is locked). Whether anything
    changed."""
    rows = db.scalars(
        select(BlendGuest)
        .join(BlendMember, BlendMember.id == BlendGuest.member_id)
        .where(BlendMember.blend_id == blend.id, BlendGuest.next_ratings.is_not(None))
        .with_for_update(of=BlendGuest)
    ).all()
    changed = False
    for row in rows:
        before, ratings = stored(row), rated(row)
        changed |= ratings != before.ratings
        row.taste = before.model_copy(update={"ratings": ratings}).model_dump(mode="json")
        row.next_ratings = None
    db.flush()
    return changed


# --- the guest who is asking ----------------------------------------------------------------------------------------


@dataclass
class Guest:
    """The guest behind a token, for one request. ``viewer``: whose eyes the library is read with (:func:`viewer_of`)."""

    blend: Blend
    member: BlendMember
    row: BlendGuest
    settings: config.BlendConfig
    viewer: User

    @property
    def name(self) -> str:
        """As they typed it (empty for an anonymous guest)."""
        return "" if self.member.anonymous else self.row.display_name.removesuffix(SUFFIX)

    @property
    def can_vote(self) -> bool:
        """Whether what they say counts: their ratings as likes and dislikes."""
        return self.settings.voting.enabled and access.allowed("guest", "vote", self.settings.permissions)

    @property
    def can_decide(self) -> bool:
        """Whether they vote on what the Blend decides by vote."""
        return _decide(self.settings)

    @property
    def unnamed(self) -> bool:
        """Whether nothing they do may show their name."""
        return self.member.anonymous or not Sharing.read(self.member.sharing).on("attribution")


Found = tuple[BlendGuest, BlendMember, Blend]


def _decide(settings: config.BlendConfig) -> bool:
    """Whether guests have a vote on suggestions and tracks (under the rule ``host`` only the host has)."""
    voting = settings.voting
    return voting.enabled and voting.rule != "host" and access.allowed("guest", "vote", settings.permissions)


def find(db: Session, token: str | None) -> Found | None:
    """Whose token this is, also one that doesn't work anymore (:func:`enter` decides)."""
    if not token or len(token) > 200 or not token.startswith(TOKEN_PREFIX):
        return None
    row = db.execute(
        select(BlendGuest, BlendMember, Blend)
        .join(BlendMember, BlendMember.id == BlendGuest.member_id)
        .join(Blend, Blend.id == BlendMember.blend_id)
        .where(BlendGuest.token_hash == hash_token(token), BlendMember.status == "active")
    ).one_or_none()
    return (row[0], row[1], row[2]) if row is not None else None


def check_server(db: Session) -> None:
    """Raise unless the server lets guests in now: maintenance, Blend itself, guests."""
    _check_maintenance(db)
    limits = config.settings(db)
    if not limits.enabled:
        raise BlendsDisabled("Sonara Blend is turned off on this server.")
    if not limits.guests_enabled:
        raise GuestsDisabled("Guests are turned off on this server.", details={"by": "server"})


def _check_maintenance(db: Session) -> None:
    from sonara.services import maintenance

    state = maintenance.settings(db)
    if state.maintenance_mode:
        raise MaintenanceMode(state.message or "Sonara is down for maintenance. Please try again later.")


def _check_blend(blend: Blend, now: datetime) -> None:
    if blend.status not in access.OPEN_STATUSES or (blend.expires_at is not None and blend.expires_at <= now):
        raise BlendArchived("This Blend has ended.")
    if not blend.allow_guests:
        raise GuestsDisabled("This Blend doesn't take guests.", details={"by": "blend"})


def enter(db: Session, found: Found | None, *, change: bool = False, now: datetime | None = None) -> Guest:
    """The guest of this request, or the reason why not (see the module). ``change``: they are about to change something;
    the Blend's row is then locked first, like for everyone, and the token checked again under the lock."""
    now = now or utcnow()
    check_server(db)
    if change and found is not None:
        found = _again(db, found)
    if found is None or found[0].revoked_at is not None or found[0].expires_at <= now:
        raise Unauthenticated(_GONE)
    row, member, blend = found
    _check_blend(blend, now)
    settings = config.load(blend)
    viewer = viewer_of(db, blend, settings, member.id)
    restrictions.apply(db, viewer)  # whatever else this request reads from the library
    if row.last_seen_at is None or row.last_seen_at < now - SEEN_EVERY:
        row.last_seen_at = now
        db.flush()
    return Guest(blend, member, row, settings, viewer)


def _again(db: Session, found: Found) -> Found | None:
    """The same rows with the Blend locked (None: the guest is gone meanwhile)."""
    blend = _lock(db, found[2].id)
    row = db.get(BlendGuest, found[0].member_id, populate_existing=True) if blend is not None else None
    member = db.get(BlendMember, found[1].id, populate_existing=True) if row is not None else None
    if blend is None or row is None or member is None or member.status != "active":
        return None
    return row, member, blend


def _lock(db: Session, blend_id: uuid.UUID) -> Blend | None:
    return db.scalar(
        select(Blend).where(Blend.id == blend_id).with_for_update().execution_options(populate_existing=True)
    )


def viewer_of(db: Session, blend: Blend, settings: config.BlendConfig, as_id: uuid.UUID) -> User:
    """The eyes of a guest: what the Blend's owner may see of the library, without explicit tracks when the Blend leaves
    them out. Not an account: nobody has the id ``as_id``, so no likes, ratings or permissions come along."""
    owner = db.scalar(
        select(User)
        .join(BlendMember, BlendMember.user_id == User.id)
        .where(BlendMember.blend_id == blend.id, BlendMember.role == "owner", BlendMember.status == "active",
               User.is_active.is_(True))
    )  # fmt: skip
    if owner is None:
        raise GuestsDisabled("This Blend isn't available right now.", details={"by": "blend"})
    rules = restrictions.of(owner)
    clean = rules.hide_explicit or settings.rules.content.explicit == "clean_only"
    return User(id=as_id, username="", restrictions=replace(rules, hide_explicit=clean).out())


# --- opaque references ----------------------------------------------------------------------------------------------


@lru_cache
def _key() -> bytes:
    from sonara.core.crypto import derive_key

    return derive_key("blend-guest")


def ref(owner: uuid.UUID, kind: str, value: object) -> str:
    """What a guest gets instead of an id: an HMAC over ``owner`` (their membership), so it can't be guessed, means
    nothing to anybody else and can't be tried out on the server. It's resolved by working it out again for everything the
    guest may see."""
    message = f"{owner}\x00{kind}\x00{value}".encode()
    return base64.urlsafe_b64encode(hmac.new(_key(), message, hashlib.sha256).digest()[:18]).decode()


def blend_ref(blend: Blend) -> str:
    """The same for everyone who has a link to this Blend: how the page knows that someone is in it already."""
    return ref(blend.id, "blend", "")


# --- joining --------------------------------------------------------------------------------------------------------


def _link(db: Session, token: str, now: datetime, *, lock: bool = False) -> BlendInvitation:
    """The open guest link with this token. Raises BlendInvitationInvalid without saying why."""
    query = select(BlendInvitation).where(BlendInvitation.token_hash == hash_token(token), *_open(now))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(query)
    if row is None:
        raise BlendInvitationInvalid(_NO_LINK)
    return row


def _check_maker(db: Session, blend: Blend, link: BlendInvitation) -> None:
    """Raise BlendInvitationInvalid unless whoever made the link may still make one: someone who lost the right (the
    Blend's permissions, their server permissions, a turned-off account) may still know the links they made."""
    maker = db.get(BlendMember, link.created_by_member_id) if link.created_by_member_id is not None else None
    person = db.get(User, maker.user_id) if maker is not None and maker.user_id is not None else None
    if maker is None or person is None or not person.is_active:
        raise BlendInvitationInvalid(_NO_LINK)
    if not access.access_of(blend, maker, person.permission_codes).guest_links:
        raise BlendInvitationInvalid(_NO_LINK)


def _until(link: BlendInvitation, blend: Blend) -> datetime:
    return min(link.expires_at, blend.expires_at) if blend.expires_at is not None else link.expires_at


@dataclass(frozen=True)
class Preview:
    """What someone with a link sees before they agree to anything. ``attribution`` and ``compatibility``: what the host
    asks for (nothing is on until the guest says so)."""

    ref: str
    name: str
    cover: list[str]
    until: datetime
    full: bool
    votes: bool
    consent_version: int
    attribution: bool
    compatibility: bool


def preview(db: Session, token: str, *, now: datetime | None = None) -> Preview:
    """What a guest link leads to."""
    from sonara.core.errors import BlendFull

    now = now or utcnow()
    check_server(db)
    link = _link(db, token, now)
    blend = db.get(Blend, link.blend_id)
    if blend is None:
        raise BlendInvitationInvalid(_NO_LINK)
    _check_blend(blend, now)
    settings = config.load(blend)
    restrictions.apply(db, viewer_of(db, blend, settings, link.id))
    _check_maker(db, blend, link)  # after the owner: a Blend without one says so first
    try:
        service.check_room(db, blend, "guest")
        full = False
    except BlendFull:
        full = True
    asked = settings.sharing_request
    return Preview(
        ref=blend_ref(blend), name=blend.name, cover=cover(db, blend), until=_until(link, blend), full=full,
        votes=_decide(settings),
        consent_version=blend.consent_version, attribution=asked.attribution, compatibility=asked.compatibility,
    )  # fmt: skip


def cover(db: Session, blend: Blend) -> list[str]:
    """The Blend's cover, or up to four album covers of its playlist (those the guest may see), as signed links."""
    if blend.artwork_id is not None:
        ids = [blend.artwork_id]
    else:
        ids = service.cover_artwork_ids(db, [blend]).get(blend.id, [])
    return [link for i in ids if (link := artwork(i)) is not None]


def artwork(artwork_id: uuid.UUID | None) -> str | None:
    """A signed link to one cover, on the address the guest is at (not the configured public one)."""
    from sonara.services import now_playing

    link = now_playing.artwork_link(artwork_id, public=True)
    return link[link.index("/api/v1/public/artwork/") :] if link is not None else None


_ADDRESS = re.compile(r"://|\bwww\.|\S@\S+\.\S", re.IGNORECASE)


def is_address(text: str) -> bool:
    return _ADDRESS.search(text) is not None


def clean_name(value: str) -> str:
    """A guest's name as it's stored: one line of plain text, no addresses, marked as a guest's."""
    name = plain_text(value, 200)
    mark = SUFFIX.strip()
    while name.casefold().endswith(mark):
        name = name[: -len(mark)].rstrip()
    if not any(ch.isalnum() for ch in name):
        raise ValidationFailed({"name": ["Enter a name."]})
    if len(name) > NAME_LENGTH:
        raise ValidationFailed({"name": [f"Use at most {NAME_LENGTH} characters."]})
    if is_address(name):
        raise ValidationFailed({"name": ["Enter a name, not an address."]})
    return name + SUFFIX


def _sharing(*, attribution: bool, compatibility: bool) -> Sharing:
    """A guest's switches: what they enter counts (that's what joining is for), their name and the comparison are their
    choice, and everything that needs an account stays off."""
    return Sharing(artists=True, tracks=True, genres=True, explicit_preference=True, attribution=attribution,
                   compatibility=compatibility, **_NOTHING)  # fmt: skip


def join(
    db: Session,
    token: str,
    *,
    name: str,
    attribution: bool,
    compatibility: bool,
    anonymous: bool,
    consent_version: int,
    now: datetime | None = None,
) -> tuple[Guest, str]:
    """Take part as a guest: the link is used once more, and the guest gets a token of their own (returned once). Nothing is
    generated yet: there is nothing to count before they entered something."""
    now = now or utcnow()
    check_server(db)
    shown_as = NO_NAME if anonymous else clean_name(name)
    blend = _lock(db, _link(db, token, now).blend_id)  # the Blend first, like everywhere
    if blend is None:
        raise BlendInvitationInvalid(_NO_LINK)
    link = _link(db, token, now, lock=True)
    _check_blend(blend, now)
    if consent_version != blend.consent_version:
        raise BlendConsentRequired("This Blend changed what it asks for. Read it again before you join.",
                                   details={"consent_version": blend.consent_version})  # fmt: skip
    service.check_room(db, blend, "guest")
    settings = config.load(blend)
    member = BlendMember(blend_id=blend.id, kind="guest", role="guest", color=members.next_color(db, blend.id),
                         joined_at=now)  # fmt: skip
    if anonymous:
        member.id = uuid.uuid4()  # a UUIDv7 would say when they joined
    db.add(member)
    db.flush()
    viewer = viewer_of(db, blend, settings, member.id)
    _check_maker(db, blend, link)
    own = TOKEN_PREFIX + new_token()
    row = BlendGuest(member_id=member.id, invitation_id=link.id, display_name=shown_as, token_hash=hash_token(own),
                     taste=GuestInput().model_dump(mode="json"), consent_at=now, expires_at=_until(link, blend),
                     last_seen_at=now)  # fmt: skip
    db.add(row)
    link.uses += 1
    db.flush()
    sharing = _sharing(attribution=attribution, compatibility=compatibility)
    consent.record(db, blend, member, consent.Choices(sharing=sharing, anonymous=anonymous), now=now)
    # Without an address or a name: the audit log stays when the guest has everything of theirs deleted.
    audit.record(db, "blend.guest.join", target_type="blend", target_id=blend.id)
    signals.send(db, blend, "member_joined", member_id=member.id, participants=members.count(db, blend))
    restrictions.apply(db, viewer)
    return Guest(blend, member, row, settings, viewer), own


def update_details(
    db: Session,
    guest: Guest,
    *,
    name: str | None = None,
    attribution: bool | None = None,
    compatibility: bool | None = None,
    anonymous: bool | None = None,
) -> None:
    """Change the guest's name or choices (what isn't given stays). An anonymous guest's name isn't kept."""
    before = consent.current(guest.member)
    hidden = before.anonymous if anonymous is None else anonymous
    if hidden:
        guest.row.display_name = NO_NAME
    elif name is not None or before.anonymous:
        guest.row.display_name = clean_name(name or "")
    sharing = _sharing(
        attribution=before.sharing.attribution if attribution is None else attribution,
        compatibility=before.sharing.compatibility if compatibility is None else compatibility,
    )
    db.flush()
    if sharing != before.sharing or hidden != before.anonymous:
        guest.row.consent_at = utcnow()
        consent.change(db, guest.blend, guest.member, consent.Choices(sharing=sharing, anonymous=hidden))


def leave(db: Session, found: Found | None) -> None:
    """Delete everything a guest gave, now. Works with every token whose guest is still there: also while Blend or guests
    are turned off, after the Blend ended and when the access has run out (only not during maintenance)."""
    _check_maintenance(db)
    found = _again(db, found) if found is not None else None
    if found is None:
        raise Unauthenticated(_GONE)
    _end(db, found[2], found[1], "left")


# --- what follows from elsewhere ------------------------------------------------------------------------------------


@signals.on("updated", order=100)
def _no_more_guests(db: Session, blend: Blend, data: signals.Updated) -> None:
    """The Blend doesn't take guests anymore: its links close, and the guests go with everything they gave."""
    if "allow_guests" not in data.fields or blend.allow_guests:
        return
    _close_links(db, blend)
    for member in db.scalars(
        select(BlendMember).where(BlendMember.blend_id == blend.id, BlendMember.kind == "guest",
                                  BlendMember.status == "active")
    ).all():  # fmt: skip
        revoke(db, blend, member)


@signals.on("member_left", "member_removed", "role_changed", order=100)
def _links_of(db: Session, blend: Blend, data: signals.MemberLeft | signals.RoleChanged) -> None:
    """Links made by someone who left, was removed or may not make any now stop working: they may still know them."""
    if isinstance(data, signals.RoleChanged) and access.allowed(
        data.after, "guest_links", config.load(blend).permissions
    ):
        return
    _close_links(db, blend, made_by=data.member_id)


def _close_links(db: Session, blend: Blend, *, made_by: uuid.UUID | None = None) -> None:
    where = [BlendInvitation.blend_id == blend.id, BlendInvitation.for_guests.is_(True),
             BlendInvitation.revoked_at.is_(None)]  # fmt: skip
    if made_by is not None:
        where.append(BlendInvitation.created_by_member_id == made_by)
    db.execute(update(BlendInvitation).where(*where).values(revoked_at=utcnow()))


@tick.step("guests.links", every=timedelta(days=1), order=800)
def _forget_links(db: Session, now: datetime) -> int:
    """Delete guest links that have been closed for a month."""
    before = now - KEEP_CLOSED_LINKS
    gone = db.execute(
        delete(BlendInvitation)
        .where(BlendInvitation.for_guests.is_(True),
               or_(BlendInvitation.expires_at < before, BlendInvitation.revoked_at < before))
        .returning(BlendInvitation.id)
        .execution_options(synchronize_session=False)
    ).all()  # fmt: skip
    return len(gone)
