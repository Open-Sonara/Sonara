"""Sonara Blend (Phase 42), people: who can be invited, invitations and links, joining, leaving, privacy, who is in a Blend,
roles and handing over.

Joining always sends complete choices (``schemas.blend.ChoicesIn``). Nobody can read or change someone else's switches here:
``/privacy`` is always the caller's own, and ``/members`` says nothing about what people share.

**Audit** holds membership and settings (``blend.invite``, ``blend.join``, ``blend.leave``, ``blend.member.role``…), never switches. What
someone does who takes part without a name is written without a name there too (:func:`_audit`).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Query, Response

from sonara.api.blend_common import (
    BlendCreator,
    BlendUser,
    blend_out,
    blends_router,
    limit_invitations,
    limit_join,
    participant_out,
    refuse_demo,
)
from sonara.api.deps import DB, ClientIP, Limiter
from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso
from sonara.models import Blend, BlendMember, User
from sonara.schemas.blend_people import (
    InvitationIn,
    InvitationRenew,
    JoinIn,
    LeaveIn,
    MemberUpdate,
    People,
    PersonOut,
    PreviewIn,
    PrivacyIn,
    TransferIn,
)
from sonara.services import audit
from sonara.services.blend import access, config, consent, invitations, members, naming, preview, service

router = blends_router()


def _mine(db: DB, blend: Blend, user: User) -> BlendMember:
    """The caller's own membership (``access.get_blend`` made sure there is one)."""
    member = access.member_of(db, blend.id, user)
    if member is None:
        raise NotFound("This Blend doesn't exist or you're not in it.")
    return member


def _audit(db: DB, blend: Blend, action: str, user: User, member: BlendMember | None, **details: Any) -> None:
    """``member``: the actor's membership. Someone anonymous in this Blend isn't named in its audit entries either."""
    named = None if member is not None and member.anonymous else user
    audit.record(db, action, actor=named, target_type="blend", target_id=blend.id, details=details)


# --- before the routes with an id -----------------------------------------------------------------------------------


@router.get("/people")
def blends_people(
    db: DB,
    user: BlendCreator,
    q: str = Query(default="", max_length=64),
    blend_id: uuid.UUID | None = None,
    limit: int = Query(default=20, ge=1, le=50),
) -> People:
    """People of this server you can invite. With ``blend_id`` (needs ``invite`` there) without those who can't be invited to
    it; why someone is missing isn't said."""
    blend = access.get_blend(db, user, blend_id, "invite")[0] if blend_id is not None else None
    found = invitations.find_people(db, user, q, blend=blend, limit=limit)
    return People(items=[PersonOut(id=p.id, username=p.username, name=p.display_name) for p in found])


@router.get("/invitations")
def blends_invitations(db: DB, user: BlendUser) -> dict[str, Any]:
    """Your open invitations: what each Blend is and who asks you. Nothing about you is read for it."""
    return {
        "items": [invitations.overview(db, user, blend, row) for blend, row in invitations.mine(db, user)]
    }


@router.get("/invitations/{token}")
def blends_invitation(token: str, db: DB, user: BlendUser, limiter: Limiter, ip: ClientIP) -> dict[str, Any]:
    """What a link leads to: the Blend, who proposes it, and what joining would share, with a preview of your own data."""
    refuse_demo(user)
    limit_join(limiter, ip)
    blend, row = invitations.open_for(db, user, token=token)
    member = access.member_of(db, blend.id, user) if row is None else None
    return invitations.offer(db, user, blend, row, member)


@router.post("/invitations/{invitation_id}/decline", status_code=204)
def blends_invitation_decline(invitation_id: uuid.UUID, db: DB, user: BlendUser) -> Response:
    """Say no. Whoever invited you isn't told, and you aren't notified of invitations to this Blend for 30 days."""
    refuse_demo(user)
    invitations.decline(db, user, invitation_id)
    return Response(status_code=204)


@router.post("/privacy/preview")
def blends_privacy_preview(body: PreviewIn, db: DB, user: BlendUser) -> dict[str, Any]:
    """What a Blend would get from you with these choices. For you only: nothing is stored or shared."""
    return preview.own(db, user, body.choices.choices())


# --- invitations of one Blend -----------------------------------------------------------------------------------------


@router.get("/{blend_id}/invitations")
def blends_invitations_list(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """The invitations waiting for an answer you may look after: your own, and everybody's when you manage people. One
    that was declined, or accepted by someone who takes part without their name, waits here like the others."""
    blend, granted = access.get_blend(db, user, blend_id, "invite")
    limits = config.settings(db)
    rows = invitations.pending(db, blend, granted)
    return {
        "items": invitations.pending_out(db, blend, user, rows),
        "roles": list(members.roles_for(granted, inviting=True)),
        "links": limits.allow_links,
        "max_hours": limits.invitation_max_days * 24,
        "default_hours": min(invitations.DEFAULT_HOURS, limits.invitation_max_days * 24),
    }


@router.post("/{blend_id}/invitations", status_code=201)
def blends_invite(
    blend_id: uuid.UUID, body: InvitationIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Invite someone by name, or make a link. The link's address is in this answer only."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id, "invite", lock=True)
    limit_invitations(limiter, user)
    token: str | None = None
    if body.user_id is not None:
        if "max_uses" in body.model_fields_set:
            raise ValidationFailed({"max_uses": ["An invitation to one person works once."]})
        row = invitations.invite(
            db, blend, granted, user, body.user_id, role=body.role, message=body.message,
            hours=body.expires_in_hours,
        )  # fmt: skip
    else:
        row, token = invitations.link(
            db, blend, granted, role=body.role, message=body.message, hours=body.expires_in_hours,
            max_uses=body.max_uses,
        )  # fmt: skip
    _audit(db, blend, "blend.invite", user, _mine(db, blend, user), role=row.role, link=token is not None)
    return _made(db, blend, user, row, token)


def _made(db: DB, blend: Blend, user: User, row: Any, token: str | None) -> dict[str, Any]:
    db.refresh(row)
    return {
        "invitation": invitations.pending_out(db, blend, user, [row])[0],
        "token": token,
        "path": f"/blends/join/{token}" if token is not None else None,
    }


@router.post("/{blend_id}/invitations/{invitation_id}/resend")
def blends_invitation_resend(
    blend_id: uuid.UUID,
    invitation_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    limiter: Limiter,
    body: InvitationRenew | None = None,
) -> dict[str, Any]:
    """Ask once more: the time starts anew. A link gets a new address and the old one stops working."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id, "invite", lock=True)
    limit_invitations(limiter, user)
    row = invitations.find(db, blend, granted, invitation_id)
    row, token = invitations.renew(
        db, blend, granted, user, row, hours=body.expires_in_hours if body else None
    )
    _audit(
        db,
        blend,
        "blend.invite",
        user,
        _mine(db, blend, user),
        role=row.role,
        link=token is not None,
        again=True,
    )
    return _made(db, blend, user, row, token)


@router.delete("/{blend_id}/invitations/{invitation_id}", status_code=204)
def blends_invitation_revoke(
    blend_id: uuid.UUID, invitation_id: uuid.UUID, db: DB, user: BlendUser
) -> Response:
    """Take an invitation back. Whoever joined with it stays."""
    blend, granted = access.get_blend(db, user, blend_id, "invite", lock=True)
    row = invitations.find(db, blend, granted, invitation_id)
    invitations.revoke(db, blend, row)
    _audit(db, blend, "blend.invite.revoke", user, _mine(db, blend, user), role=row.role,
           link=row.token_hash is not None)  # fmt: skip
    return Response(status_code=204)


# --- joining and leaving ----------------------------------------------------------------------------------------------


@router.get("/{blend_id}/consent")
def blends_consent(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """What joining would share, when you were invited by name; in a Blend you're in, what it asks for now."""
    if access.member_of(db, blend_id, user) is None:
        blend, row = invitations.invited_to(db, user, blend_id)
        return invitations.offer(db, user, blend, row)
    blend, _ = access.get_blend(db, user, blend_id, "view")
    return invitations.offer(db, user, blend, None, _mine(db, blend, user))


@router.post("/{blend_id}/join")
def blends_join(
    blend_id: uuid.UUID, body: JoinIn, db: DB, user: BlendUser, limiter: Limiter, ip: ClientIP
) -> dict[str, Any]:
    """Join with your own choices, by link or with the invitation addressed to you. Every switch has to be sent."""
    refuse_demo(user)
    limit_join(limiter, ip)
    blend, member = invitations.accept(
        db, user, blend_id, body.choices.choices(), consent_version=body.consent_version, token=body.token,
        viewer=body.viewer,
    )  # fmt: skip
    _audit(db, blend, "blend.join", user, member, role=member.role)
    db.refresh(blend)
    _, granted = access.get_blend(db, user, blend.id)
    return blend_out(db, user, blend, granted)


@router.post("/{blend_id}/leave", status_code=204)
def blends_leave(blend_id: uuid.UUID, db: DB, user: BlendUser, body: LeaveIn | None = None) -> Response:
    """Leave. Your votes, notes, scores and switches are deleted at once. The owner hands the Blend over first."""
    blend, _ = access.get_blend(db, user, blend_id, "view", lock=True)
    member = _mine(db, blend, user)
    choices = body or LeaveIn()
    unnamed, role = member.anonymous, member.role
    members.leave(db, blend, member, keep_playlist=choices.keep_playlist, remove_tracks=choices.remove_tracks)
    audit.record(db, "blend.leave", actor=None if unnamed else user, target_type="blend", target_id=blend.id,
                 details={"role": role})  # fmt: skip
    return Response(status_code=204)


# --- one's own privacy ------------------------------------------------------------------------------------------------


def _privacy_out(db: DB, blend: Blend, user: User) -> dict[str, Any]:
    member = _mine(db, blend, user)
    now = consent.current(member)
    return {
        "member_id": str(member.id),
        "role": member.role,
        **consent.choices_out(now),
        "in_use": consent.contributes(member) and blend.status in access.OPEN_STATUSES,
        "consented_at": utc_iso(member.consented_at),
        "consent_outdated": consent.outdated(blend, member),
        "consent": consent.offer(db, blend, user, member),
        "records": consent.records_out(consent.mine(db, user.id, blend.id)),
    }


@router.get("/{blend_id}/privacy")
def blends_privacy(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """What you share with this Blend, what it asks for, a preview of your own data and your record of every choice."""
    blend, _ = access.get_blend(db, user, blend_id, "view")
    return _privacy_out(db, blend, user)


@router.put("/{blend_id}/privacy")
def blends_privacy_update(blend_id: uuid.UUID, body: PrivacyIn, db: DB, user: BlendUser) -> dict[str, Any]:
    """Change it; it counts at once, also in an archived Blend. The others only see that the playlist is made again."""
    blend, _ = access.get_blend(db, user, blend_id, "view", lock=True)
    consent.update_choices(
        db, blend, _mine(db, blend, user), body.choices(), consent_version=body.consent_version
    )
    db.refresh(blend)
    return _privacy_out(db, blend, user)


# --- who is in it -------------------------------------------------------------------------------------------------------


def _members_out(db: DB, blend: Blend, user: User, granted: access.Access) -> dict[str, Any]:
    """The people of a Blend for one viewer: the owner, then who is named in the order they joined, then the others (in no
    order that says anything). Switches are nobody else's business, so they aren't in it."""
    people = naming.people(db, blend, user)
    rows = {m.id: m for m in access.members(db, blend.id)}
    accounts = {i: db.get(User, m.user_id) for i, m in rows.items() if m.user_id is not None}
    shown = [participant_out(p) for p in people.present.values()]
    if granted.manage_members:
        for member, name in members.away(db, blend):
            rows[member.id] = member
            person = naming.Person(member.id, None, None if member.anonymous else name, member.color, False,
                                   member.kind, member.role, frozenset())  # fmt: skip
            shown.append({**participant_out(person), "away": True})
    roles = members.roles_for(granted)
    items = []
    for entry in shown:
        member = rows[uuid.UUID(entry["member_id"])]
        hidden = entry["anonymous"] and not entry["you"]
        changeable = members.removable(granted, member) and member.kind == "user"
        items.append({
            "away": False, **entry,
            "joined_at": None if hidden else utc_iso(member.joined_at),
            "weight": member.weight if granted.configure or entry["you"] else None,
            "can": {
                "roles": list(roles) if changeable else [],
                "weight": granted.configure and member.role != "viewer",
                "remove": members.removable(granted, member),
                "take_over": granted.transfer and not entry["you"]
                and members.transferable(member, accounts.get(member.id)),
            },
        })  # fmt: skip
    items.sort(
        key=lambda e: (e["role"] != "owner", e["joined_at"] is None, e["joined_at"] or "", e["member_id"])
    )
    return {
        "items": items,
        **service.participant_counts(db, [blend.id])[blend.id],
        "capacity": service.capacity(blend, config.settings(db)),
    }


@router.get("/{blend_id}/members")
def blends_members(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """Who is in the Blend and what you may do about them. Anonymous people are "Participant", without a color or the day
    they joined."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    return _members_out(db, blend, user, granted)


@router.patch("/{blend_id}/members/{member_id}")
def blends_member_update(
    blend_id: uuid.UUID, member_id: uuid.UUID, body: MemberUpdate, db: DB, user: BlendUser
) -> dict[str, Any]:
    """Change someone's role or how much they count. What they share is theirs: nobody can change it here."""
    sent = body.model_fields_set
    needs = [need for field, need in (("role", "manage_members"), ("weight", "configure")) if field in sent]
    blend, granted = access.get_blend(db, user, blend_id, (needs or ["manage_members"])[0], lock=True)
    for need in needs[1:]:
        access.get_blend(db, user, blend_id, need)
    if not needs:
        raise ValidationFailed({"role": ["Send a role or a weight."]})
    if "role" in sent and body.role is None:
        raise ValidationFailed({"role": ["Choose administrator, curator, participant or viewer."]})
    member, mine = members.target(db, blend, member_id), _mine(db, blend, user)
    before = member.role
    if body.role is not None and members.change_role(db, blend, member, body.role, actor=user):
        _audit(
            db,
            blend,
            "blend.member.role",
            user,
            mine,
            member_id=str(member.id),
            before=before,
            after=body.role,
        )
    if "weight" in sent and members.set_weight(db, blend, member, body.weight, actor=user):
        _audit(db, blend, "blend.update", user, mine, fields=["weights"])
    db.refresh(blend)
    return _members_out(db, blend, user, granted)


@router.delete("/{blend_id}/members/{member_id}", status_code=204)
def blends_member_remove(
    blend_id: uuid.UUID, member_id: uuid.UUID, db: DB, user: BlendUser, remove_tracks: bool = False
) -> Response:
    """Remove someone (or a guest): what was theirs is deleted as when they leave, and the Blend's open links end."""
    blend, _ = access.get_blend(db, user, blend_id, "manage_members", lock=True)
    member = members.target(db, blend, member_id)
    role = member.role
    members.remove(db, blend, member, actor=user, remove_tracks=remove_tracks)
    _audit(
        db, blend, "blend.member.remove", user, _mine(db, blend, user), member_id=str(member_id), role=role
    )
    return Response(status_code=204)


@router.post("/{blend_id}/transfer")
def blends_transfer(blend_id: uuid.UUID, body: TransferIn, db: DB, user: BlendUser) -> dict[str, Any]:
    """Hand the Blend over to someone who takes part, at once. You stay in it as an administrator."""
    blend, _ = access.get_blend(db, user, blend_id, "transfer", lock=True)
    members.transfer(db, blend, members.target(db, blend, body.member_id), actor=user)
    _audit(db, blend, "blend.transfer", user, _mine(db, blend, user), member_id=str(body.member_id))
    db.refresh(blend)
    _, granted = access.get_blend(db, user, blend_id)
    return blend_out(db, user, blend, granted)
