"""Who may do what in a Blend (decisions §2). The only place that decides it: routers, jobs, workflows and the website
(``access`` in every Blend answer) use this.

What someone may do follows from their role, the parts of the matrix the owner changed (``blends.permissions``), their
own server permissions (running a Blend needs ``blend.use``; joining, looking, voting and leaving don't) and the Blend's
status (an archived or ended Blend can be read, handed over and deleted, nothing else). No role and no server
permission ever opens what a participant doesn't share: that's ``taste.for_blend`` and ``reasons``.

People who aren't in a Blend get 404, also server administrators (their administration list is
``service.administration``). Deactivated accounts count as not there.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields

from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import BlendArchived, Forbidden, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendGuest, BlendMember, User
from sonara.services.blend import config, registry

__all__ = [
    "ALWAYS",
    "NEEDS_BLEND_USE",
    "Access",
    "access_map",
    "access_of",
    "allowed",
    "get_blend",
    "matrix",
    "member_ids",
    "member_of",
    "members",
    "present",
    "user_ids",
    "visible",
]

PERMISSION = "blend.use"
# What also needs the server permission ``blend.use`` (restricted accounts join, look, vote and suggest, but don't run
# anything).
NEEDS_BLEND_USE = frozenset(
    {"generate", "invite", "guest_links", "configure", "manage_members", "manage_admins"}
)
# What still works in an archived or ended Blend.
ALWAYS = frozenset({"view", "transfer", "delete"})
OPEN_STATUSES = ("active", "paused")

_EVERYTHING = frozenset(registry.NEEDS)
_FIXED: dict[str, frozenset[str]] = {
    "owner": _EVERYTHING,
    "administrator": _EVERYTHING - {"guest_links", "configure", "manage_admins", "transfer", "delete"},
    "curator": frozenset({"view", "vote", "suggest", "curate", "approve", "take_part"}),
    "participant": frozenset({"view", "take_part"}),
    "viewer": frozenset({"view"}),  # listens along: nothing about them is used
    "guest": frozenset(),  # guests come in through their own routes (blends_guests) and only ever vote
}


@dataclass(frozen=True)
class Access:
    """What one person may do in one Blend, now."""

    role: str
    member_id: uuid.UUID
    view: bool = False
    vote: bool = False
    suggest: bool = False
    curate: bool = False
    approve: bool = False
    take_part: bool = False
    generate: bool = False
    invite: bool = False
    guest_links: bool = False
    configure: bool = False
    manage_members: bool = False
    manage_admins: bool = False
    transfer: bool = False
    delete: bool = False

    def can(self, need: str) -> bool:
        if need not in registry.NEEDS:
            raise ValueError(f"unknown need {need!r}")
        return bool(getattr(self, need))

    def needs(self) -> dict[str, bool]:
        return {name: getattr(self, name) for name in registry.NEEDS}


assert {f.name for f in fields(Access)} - {"role", "member_id"} == set(registry.NEEDS)


def allowed(role: str, need: str, permissions: config.Permissions) -> bool:
    """The role matrix alone: whether ``role`` may do ``need`` in an open Blend with these permissions."""
    if need not in registry.NEEDS:
        raise ValueError(f"unknown need {need!r}")
    if need in _FIXED[role]:
        return True
    choices = getattr(permissions, role, None)
    return bool(getattr(choices, need, False)) if choices is not None else False


def access_of(
    blend: Blend,
    member: BlendMember,
    user_permissions: Iterable[str],
    *,
    permissions: config.Permissions | None = None,
) -> Access:
    """What ``member`` may do: the matrix, their server permissions and the Blend's status. Someone who left may
    nothing."""
    if member.status != "active":
        return Access(member.role, member.id)
    choices = permissions if permissions is not None else config.load(blend).permissions
    runs = PERMISSION in set(user_permissions)
    is_open = blend.status in OPEN_STATUSES
    return Access(
        member.role,
        member.id,
        **{
            need: allowed(member.role, need, choices)
            and (runs or need not in NEEDS_BLEND_USE)
            and (is_open or need in ALWAYS)
            for need in registry.NEEDS
        },
    )


def visible(user: User) -> ColumnElement[bool]:
    """SQL: the Blends this person is in (``select(Blend).where(access.visible(user))``)."""
    if not user.is_active:
        return Blend.id.is_(None)
    return exists().where(
        and_(BlendMember.blend_id == Blend.id, BlendMember.user_id == user.id, BlendMember.status == "active")
    )


def present() -> ColumnElement[bool]:
    """SQL: whether someone with an active membership counts as there now: an active account, or a guest whose access is
    valid. The query joins ``users`` and ``blend_guests`` (outer joins) to ``blend_members``."""
    return or_(
        (BlendMember.kind == "user") & User.is_active.is_(True),
        (BlendMember.kind == "guest")
        & BlendGuest.revoked_at.is_(None)
        & (BlendGuest.expires_at > func.now()),
    )


def member_of(db: Session, blend_id: uuid.UUID, user: User) -> BlendMember | None:
    """The person's active membership."""
    if not user.is_active:
        return None
    return db.scalar(
        select(BlendMember).where(
            BlendMember.blend_id == blend_id, BlendMember.user_id == user.id, BlendMember.status == "active"
        )
    )


def get_blend(
    db: Session,
    user: User,
    blend_id: uuid.UUID,
    need: str | None = None,
    *,
    lock: bool = False,
    archived_ok: bool = False,
) -> tuple[Blend, Access]:
    """The Blend and what the person may do in it. Raises NotFound for people who aren't in it, Forbidden when their
    role doesn't allow ``need``, BlendArchived when only the Blend's status forbids it (``archived_ok``: the caller
    handles archived Blends itself, such as restoring one).

    ``lock``: ``SELECT … FOR UPDATE`` on the Blend's row, taken before the membership is read. Everything that changes
    who is in a Blend, its settings or its playlist locks it first, in this order: Blend, then jobs, members,
    snapshots."""
    query = select(Blend).where(Blend.id == blend_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    blend = db.scalar(query)
    member = member_of(db, blend_id, user) if blend is not None else None
    if blend is None or member is None:
        raise NotFound("This Blend doesn't exist or you're not in it.")
    granted = access_of(blend, member, user.permission_codes)
    if need is not None and not granted.can(need):
        choices = config.load(blend).permissions
        by_role = allowed(member.role, need, choices) and (
            need not in NEEDS_BLEND_USE or user.has_permission(PERMISSION)
        )
        if not by_role:
            raise Forbidden("You can't do that in this Blend.", details={"need": need, "role": member.role})
        if not archived_ok:
            raise BlendArchived(
                "This Blend has ended. Its owner can restore it." if blend.status == "expired"
                else "This Blend is archived. Restore it to make changes.",
                details={"status": blend.status},
            )  # fmt: skip
    return blend, granted


def access_map(db: Session, user: User, blend_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Access]:
    """What the person may do in several Blends (Blends they aren't in are left out)."""
    ids = list(blend_ids)
    if not ids or not user.is_active:
        return {}
    rows = db.execute(
        select(Blend, BlendMember)
        .join(BlendMember, BlendMember.blend_id == Blend.id)
        .where(Blend.id.in_(ids), BlendMember.user_id == user.id, BlendMember.status == "active")
    ).all()
    codes = user.permission_codes
    return {blend.id: access_of(blend, member, codes) for blend, member in rows}


def members(
    db: Session, blend_id: uuid.UUID, *, need: str | None = None, guests: bool = True
) -> list[BlendMember]:
    """The active participants and viewers of a Blend, in the order they joined: people only while their account is
    active, guests only while their access hasn't expired or been taken back. ``need``: only those whose role (and, for
    people, server permissions) allows it. The Blend's status isn't looked at."""
    rows = db.execute(
        select(BlendMember, User, BlendGuest)
        .outerjoin(User, User.id == BlendMember.user_id)
        .outerjoin(BlendGuest, BlendGuest.member_id == BlendMember.id)
        .where(BlendMember.blend_id == blend_id, BlendMember.status == "active")
        .order_by(BlendMember.joined_at, BlendMember.id)
    ).all()
    now = utcnow()
    present: list[tuple[BlendMember, User | None]] = []
    for member, user, guest in rows:
        if member.kind == "guest":
            if guests and guest is not None and guest.revoked_at is None and guest.expires_at > now:
                present.append((member, None))
        elif user is not None and user.is_active:
            present.append((member, user))
    if need is None:
        return [member for member, _ in present]
    blend = db.get(Blend, blend_id)
    if blend is None:
        return []
    choices = config.load(blend).permissions
    return [
        member
        for member, user in present
        if allowed(member.role, need, choices)
        and (need not in NEEDS_BLEND_USE or (user is not None and user.has_permission(PERMISSION)))
    ]


def member_ids(
    db: Session, blend_id: uuid.UUID, *, need: str | None = None, guests: bool = True
) -> list[uuid.UUID]:
    """:func:`members`' ids."""
    return [m.id for m in members(db, blend_id, need=need, guests=guests)]


def user_ids(db: Session, blend_id: uuid.UUID, *, need: str | None = None) -> list[uuid.UUID]:
    """The accounts of the people in a Blend (active ones only): who events and notifications go to."""
    return [m.user_id for m in members(db, blend_id, need=need, guests=False) if m.user_id is not None]


def matrix(permissions: config.Permissions) -> Mapping[str, dict[str, bool]]:
    """The whole matrix with the owner's changes: ``{role: {need: allowed}}`` (the settings page shows it)."""
    return {
        role: {need: allowed(role, need, permissions) for need in registry.NEEDS} for role in registry.ROLES
    }
