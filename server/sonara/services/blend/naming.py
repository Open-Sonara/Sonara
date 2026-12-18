"""Who is named to whom (decisions §5.2, §8.3). Everything that shows a person beside something in a Blend (reasons,
notes, suggestions, influence, notifications) asks here, for one viewer, when it's read.

:func:`people` loads the participants as one viewer may see them. A person is **named** when their ``attribution`` switch
is on and they aren't anonymous; the viewer is "you". Everyone else is "a participant", without an id or color, so two
tracks of the same person can't be connected. Someone who left is "a former participant"; one who wasn't named while
they were there isn't mentioned at all.

**Small groups.** With few people, leaving out a name gives it away: if Ana and Ben are named and Cleo isn't, "one
participant" is Cleo. So where tastes are the reason (``People.guarded``: someone isn't named and fewer than three take
part, or only one isn't named) nobody but the viewer is mentioned, not even the people who are named otherwise. What
someone did on purpose (adding or suggesting a track) is still shown with their name if they want that; the privacy page
says that small groups can guess.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendGuest, BlendMember, User
from sonara.services.blend import access, config

__all__ = ["NOT_LISTED", "People", "Person", "attribution", "faces", "join_names", "people"]

A_PARTICIPANT = "a participant"
FORMER = "a former participant"
NOT_LISTED = "Participant"


@dataclass(frozen=True)
class Person:
    """Someone who takes part, as the viewer may see them. ``name``: for writing beside things (None: not named);
    ``listed``: for the list of participants (None: anonymous, shown as "Participant")."""

    member_id: uuid.UUID
    name: str | None
    listed: str | None
    color: int
    you: bool
    kind: str
    role: str
    sharing: frozenset[str]


@dataclass(frozen=True)
class People:
    """The participants of one Blend for one viewer."""

    present: Mapping[uuid.UUID, Person] = field(default_factory=dict)
    unnamed_former: frozenset[uuid.UUID] = frozenset()
    contributing: int = 0  # whose taste counts (viewers don't)
    unnamed: int = 0  # of those, how many aren't named to this viewer

    @property
    def guarded(self) -> bool:
        """Whether a reason that rests on tastes may only mention the viewer (see the module)."""
        return self.unnamed > 0 and (self.contributing < 3 or self.unnamed == 1)

    def named(self, member_ids: Iterable[uuid.UUID]) -> list[Person]:
        """Those of these people who can be mentioned, the viewer first."""
        found = [p for i in dict.fromkeys(member_ids) if (p := self.present.get(i)) and (p.you or p.name)]
        return sorted(found, key=lambda p: not p.you)


def people(
    db: Session, blend: Blend, viewer: User | None = None, *, viewer_member_id: uuid.UUID | None = None,
    names: bool = True,
) -> People:  # fmt: skip
    """The people of a Blend for ``viewer`` (or the membership ``viewer_member_id``: guests). ``names=False``: nobody is
    named and nobody is "you" (API keys, exports, modules)."""
    rows = access.members(db, blend.id)
    users = {
        u.id: u.display_name
        for u in db.execute(
            select(User.id, User.display_name).where(User.id.in_([m.user_id for m in rows if m.user_id]))
        )
    }
    guests: dict[uuid.UUID, str] = {}
    if any(m.kind == "guest" for m in rows):
        guests = {
            row[0]: row[1]
            for row in db.execute(
                select(BlendGuest.member_id, BlendGuest.display_name).where(
                    BlendGuest.member_id.in_([m.id for m in rows if m.kind == "guest"])
                )
            )
        }
    present: dict[uuid.UUID, Person] = {}
    contributing = unnamed = 0
    for member in rows:
        sharing = config.Sharing.read(member.sharing)
        you = names and (
            member.id == viewer_member_id or (viewer is not None and member.user_id == viewer.id)
        )
        listed = users.get(member.user_id) if member.user_id is not None else guests.get(member.id)
        if member.anonymous or not names:
            listed = None
        name = listed if sharing.on("attribution") else None
        present[member.id] = Person(
            member.id, name, listed, member.color, you, member.kind, member.role, _switches(sharing)
        )
        if member.role != "viewer" and sharing.contributes:
            contributing += 1
            unnamed += not you and name is None
    former = db.scalars(
        select(BlendMember.id).where(
            BlendMember.blend_id == blend.id, BlendMember.status != "active", BlendMember.anonymous.is_(True)
        )
    ).all()
    return People(present, frozenset(former), contributing, unnamed)


def _switches(sharing: config.Sharing) -> frozenset[str]:
    from sonara.services.blend import registry

    return frozenset(name for name in registry.SWITCHES if sharing.on(name))


def faces(db: Session, blend_ids: Iterable[uuid.UUID], viewer: User) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Who is in several Blends, for lists of Blends (one query): ``{name, color, you, role}`` each, the owner first, then
    who is named in the order they joined, then the others (in no order that says anything). Anonymous people are
    "Participant" without a color."""
    ids = list(blend_ids)
    out: dict[uuid.UUID, list[dict[str, Any]]] = {i: [] for i in ids}
    if not ids:
        return out
    later: dict[uuid.UUID, list[tuple[str, dict[str, Any]]]] = {i: [] for i in ids}
    rows = db.execute(
        select(BlendMember, User.display_name, BlendGuest.display_name)
        .outerjoin(User, User.id == BlendMember.user_id)
        .outerjoin(BlendGuest, BlendGuest.member_id == BlendMember.id)
        .where(BlendMember.blend_id.in_(ids), BlendMember.status == "active", access.present())
        .order_by((BlendMember.role == "owner").desc(), BlendMember.joined_at, BlendMember.id)
    ).all()
    for member, name, guest_name in rows:
        you = member.user_id is not None and member.user_id == viewer.id
        hidden = member.anonymous and not you
        listed = NOT_LISTED if hidden else name if member.user_id is not None else guest_name
        face = {"name": "You" if you else listed or NOT_LISTED, "color": None if hidden else member.color, "you": you,
                "role": member.role}  # fmt: skip
        if hidden and member.role != "owner":
            later[member.blend_id].append((str(member.id), face))
        else:
            out[member.blend_id].append(face)
    for blend_id, faces_later in later.items():
        out[blend_id].extend(face for _, face in sorted(faces_later, key=lambda e: e[0]))
    return out


def attribution(
    people: People, member_id: uuid.UUID | None, *, hide_name: bool = False
) -> dict[str, Any] | None:
    """Who did something, for the API: ``{member_id, name, color, you}``, with a name only when the viewer may see it
    ("A participant", "A former participant" without id and color otherwise; ``hide_name``: this one thing is shown
    without it). None when nobody is recorded."""
    if member_id is None:
        return None
    person = people.present.get(member_id)
    if person is None:
        return {"member_id": None, "name": FORMER.capitalize(), "color": None, "you": False}
    if person.you:
        return {"member_id": str(person.member_id), "name": "You", "color": person.color, "you": True}
    if person.name is None or hide_name:
        return {"member_id": None, "name": A_PARTICIPANT.capitalize(), "color": None, "you": False}
    return {"member_id": str(person.member_id), "name": person.name, "color": person.color, "you": False}


def join_names(names: list[str]) -> str:
    """``"Ana"``, ``"Ana and Ben"``, ``"Ana, Ben and Cleo"``."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"
