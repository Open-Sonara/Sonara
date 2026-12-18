"""What a person agrees to share with a Blend (decisions §8.2, §8.3). Joining, creating and every later change go
through :func:`record`: it writes the choices to the membership, where ``taste.for_blend`` and ``reasons`` read them,
and keeps the person's own record (``blend_consents``), which nobody else can open.

Nothing here says whether the person may: the caller has their own membership in hand. A change of the choices must also
make the Blend dirty (``service.mark_dirty(db, [blend.id], "rules")``: "rules", so nobody can tell that a person, let
alone who, lowered a switch), delete what was stored from more than the person shares now, and send ``consent_changed``;
:func:`change` does all of it. "My privacy" goes through :func:`update_choices`, which also looks at what the person was shown.

**Sharing less always works**, at once. Sharing more needs the version of what the Blend asks for that the person saw.

:func:`offer` is what someone sees before they join, and in "My privacy": what the Blend asks for, what each switch means,
their own defaults and a preview of their own data (``preview.py``). Looking at it changes nothing and shares nothing.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import BlendConsentRequired
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Blend, BlendConsent, BlendMember, User
from sonara.services.blend import config, registry, signals

__all__ = [
    "ANONYMOUS_FROM",
    "Choices",
    "change",
    "contributes",
    "current",
    "mine",
    "offer",
    "outdated",
    "record",
    "shares_less",
    "shares_more",
    "suggested",
    "update_choices",
    "withdraw",
]

ANONYMOUS_FROM = 3  # with fewer people whose taste counts, an anonymous one is easily guessed
# Turning one of these off takes something out of what was worked out from the person's listening and stored.
_DERIVED = frozenset(
    {
        "artists",
        "tracks",
        "genres",
        "history",
        "historical",
        "statistics",
        "compatibility",
        "private_sessions",
    }
)
# Of those, these two are about the person's own numbers only (their plays, share and scores): turning one off doesn't take
# back what their taste brought to others, which asks them for ``attribution`` and what it is about (``withdrawn``).
_OWN_NUMBERS = frozenset({"statistics", "compatibility"})


class Choices(BaseModel):
    """A person's choices for one Blend. ``history_from``: only listening from this day on counts."""

    model_config = ConfigDict(extra="forbid")

    sharing: config.Sharing = Field(default_factory=config.Sharing)
    anonymous: bool = False
    history_from: date | None = None


def current(member: BlendMember) -> Choices:
    """What a participant shares now (a switch that isn't stored is off)."""
    return Choices(
        sharing=config.Sharing.read(member.sharing),
        anonymous=member.anonymous,
        history_from=member.history_from,
    )


def outdated(blend: Blend, member: BlendMember) -> bool:
    """Whether the Blend asks for more than when the person agreed. Their switches stay as they are until they
    confirm."""
    return (
        member.kind == "user" and member.role != "viewer" and member.consent_version < blend.consent_version
    )


def contributes(member: BlendMember) -> bool:
    """Whether anything about this person's taste is used now: they take part (not as a viewer), agreed, and share
    something."""
    return (
        member.status == "active"
        and member.role != "viewer"
        and member.consented_at is not None
        and config.Sharing.read(member.sharing).contributes
    )


def shares_less(before: Choices, after: Choices) -> bool:
    """Whether ``after`` takes back something that was worked out from the person's listening: a switch, or days."""
    if _DERIVED & set(before.sharing.raised(after.sharing)):
        return True
    return after.history_from is not None and (
        before.history_from is None or after.history_from > before.history_from
    )


def _brought_less(before: Choices, after: Choices) -> bool:
    """Whether ``after`` takes back something of the person's taste that what they brought to others may rest on."""
    if (_DERIVED - _OWN_NUMBERS) & set(before.sharing.raised(after.sharing)):
        return True
    return after.history_from is not None and (
        before.history_from is None or after.history_from > before.history_from
    )


def shares_more(before: Choices, after: Choices) -> bool:
    """Whether ``after`` gives the Blend anything ``before`` didn't: a switch, earlier days, or their name."""
    if after.sharing.raised(before.sharing) or (before.anonymous and not after.anonymous):
        return True
    return before.history_from is not None and (
        after.history_from is None or after.history_from < before.history_from
    )


def record(
    db: Session,
    blend: Blend,
    member: BlendMember,
    choices: Choices,
    *,
    version: int | None = None,
    now: datetime | None = None,
) -> None:
    """Store the choices with the membership and, for people with an account, in their own record. ``version``: what they
    agreed to (default: what the Blend asks for now)."""
    now = now or utcnow()
    version = blend.consent_version if version is None else version
    member.sharing = config.dump(choices.sharing)
    member.anonymous = choices.anonymous
    member.history_from = config.history_from(choices.history_from, today=now.date())
    member.consent_version, member.consented_at = version, now
    db.flush()
    if member.user_id is None:
        return
    withdraw(db, blend.id, member.user_id, now=now)
    db.add(
        BlendConsent(
            user_id=member.user_id, blend_id=blend.id, blend_name=blend.name, version=version,
            given_at=now,
            sharing={**member.sharing, "anonymous": member.anonymous,
                     "history_from": member.history_from.isoformat() if member.history_from else None},
        )
    )  # fmt: skip
    db.flush()


def change(
    db: Session,
    blend: Blend,
    member: BlendMember,
    choices: Choices,
    *,
    version: int | None = None,
    now: datetime | None = None,
) -> None:
    """A participant changes their choices (the Blend's row is locked by the caller): they're in force at once, stored
    scores and influence that came from more are deleted, the running generation stops, and others learn only that
    something changed."""
    from sonara.services.blend import members, service

    before = current(member)
    record(db, blend, member, choices, version=version, now=now)
    after = current(member)
    if shares_less(before, after):
        members.drop_derived(db, blend.id, member.id, brought=_brought_less(before, after))
    signals.send(
        db, blend, "consent_changed", actor_id=member.user_id, member_id=member.id,
        lowered=tuple(before.sharing.raised(after.sharing)), raised=tuple(after.sharing.raised(before.sharing)),
    )  # fmt: skip
    service.mark_dirty(db, [blend.id], "rules", now=now)


def update_choices(
    db: Session,
    blend: Blend,
    member: BlendMember,
    choices: Choices,
    *,
    consent_version: int,
    now: datetime | None = None,
) -> None:
    """What "My privacy" does (the Blend's row is locked; also in an archived Blend). ``consent_version``: what the Blend asked for
    when the person chose. When it asks for more by now, sharing less still works and they stay marked as having to look
    again; sharing more raises BlendConsentRequired. A viewer shares nothing, whatever is sent."""
    from sonara.services.blend import members, taste

    if member.role == "viewer":
        choices = members.as_viewer(choices)
    before, version = current(member), None
    if consent_version != blend.consent_version:
        if shares_more(before, choices):
            raise BlendConsentRequired(
                "The Blend asks for something else by now. Look at it again before you share more.",
                details={"consent_version": blend.consent_version},
            )
        version = min(member.consent_version, blend.consent_version)
    change(db, blend, member, choices, version=version, now=now)
    if member.user_id is not None:
        if contributes(member):
            taste.ensure(db, [member.user_id])
        taste.drop_unused(db, member.user_id)


def withdraw(db: Session, blend_id: uuid.UUID, user_id: uuid.UUID, *, now: datetime | None = None) -> None:
    """Close the person's open record for a Blend (they left, changed their choices, or the Blend is gone)."""
    db.execute(
        update(BlendConsent)
        .where(
            BlendConsent.blend_id == blend_id,
            BlendConsent.user_id == user_id,
            BlendConsent.withdrawn_at.is_(None),
        )
        .values(withdrawn_at=now or utcnow())
    )


def mine(db: Session, user_id: uuid.UUID, blend_id: uuid.UUID | None = None) -> list[BlendConsent]:
    """The person's own record, newest first (of one Blend, or of all they were ever in)."""
    query = select(BlendConsent).where(BlendConsent.user_id == user_id)
    if blend_id is not None:
        query = query.where(BlendConsent.blend_id == blend_id)
    return list(db.scalars(query.order_by(BlendConsent.given_at.desc(), BlendConsent.id)))


# --- what someone sees before they agree ----------------------------------------------------------------------------


def suggested(db: Session, blend: Blend, user: User) -> Choices:
    """What the dialog starts with: the switches the Blend asks for that are also on in the person's own defaults
    (``preferences``). Nothing is agreed to by it."""
    from sonara.services.blend import preferences

    asked = config.load(blend).sharing_request
    own = preferences.get(db, user).sharing
    both = {name: getattr(asked, name) and getattr(own, name) for name in registry.SWITCHES}
    return Choices(sharing=config.Sharing(**both))


def choices_out(choices: Choices) -> dict[str, Any]:
    """Choices in the shape requests send them in (``schemas.blend.ChoicesIn``)."""
    return {
        "sharing": config.dump(choices.sharing),
        "anonymous": choices.anonymous,
        "history_from": choices.history_from.isoformat() if choices.history_from else None,
    }


def records_out(rows: list[BlendConsent]) -> list[dict[str, Any]]:
    """The person's own record, for themselves."""
    return [
        {
            "version": row.version,
            "sharing": {k: v for k, v in (row.sharing or {}).items() if k in registry.SWITCHES},
            "anonymous": bool((row.sharing or {}).get("anonymous")),
            "history_from": (row.sharing or {}).get("history_from"),
            "given_at": utc_iso(row.given_at),
            "withdrawn_at": utc_iso(row.withdrawn_at),
        }
        for row in rows
    ]


def offer(db: Session, blend: Blend, user: User, member: BlendMember | None = None) -> dict[str, Any]:
    """What ``user`` needs to decide, for someone invited (``member`` None) or in the Blend: what it asks for, what each
    switch means, their defaults, whether anonymity makes sense here, and what of their own music the choices would
    share."""
    from sonara.services.blend import naming, preview

    asked = config.load(blend).sharing_request
    start = current(member) if member is not None and member.role != "viewer" else suggested(db, blend, user)
    contributing = naming.people(db, blend, user).contributing
    if member is None or not contributes(member):
        contributing += 1  # with them
    return {
        "consent_version": blend.consent_version,
        "switches": [
            {**label.out(code), "requested": getattr(asked, code), "suggested": getattr(start.sharing, code)}
            for code, label in registry.SWITCHES.items()
        ],
        "suggested": choices_out(start),
        "anonymity": {
            "offered": contributing >= ANONYMOUS_FROM,
            "message": "Your name isn't shown anywhere. In a small group the others can still guess."
            if contributing >= ANONYMOUS_FROM
            else f"With fewer than {ANONYMOUS_FROM} people whose taste counts, the others would know it's you.",
        },
        "notes": [registry.warning("private_plays_unknown")],
        "preview": preview.own(db, user, start),
    }
