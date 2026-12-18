"""Sonara Blend (Phase 42): who may do what (decisions §2): every role with every need, restricted accounts, people who
aren't in the Blend, and what still works in an archived or ended one."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import BlendArchived, Forbidden, NotFound
from sonara.models import Blend
from sonara.services.blend import access, config, registry
from tests import blend_helpers as h

N = registry.NEEDS
# decisions §2, written out once more on purpose: role -> what it may do with the default permissions
EXPECTED: dict[str, set[str]] = {
    "owner": set(N),
    "administrator": {"view", "vote", "suggest", "curate", "approve", "take_part", "generate", "invite", "guest_links",
                      "configure", "manage_members"},
    "curator": {"view", "vote", "suggest", "curate", "approve", "take_part", "generate"},
    "participant": {"view", "vote", "suggest", "take_part"},
    "viewer": {"view"},  # listens along: takes part with nothing of theirs
    "guest": {"vote"},
}  # fmt: skip
# What the owner can change, and nothing else.
CHANGEABLE = {
    "administrator": {"guest_links", "configure"},
    "curator": {"generate", "invite"},
    "participant": {"vote", "suggest", "curate", "approve", "generate", "invite"},
    "guest": {"vote"},
}


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


def test_the_matrix_with_default_permissions() -> None:
    matrix = access.matrix(config.Permissions())
    assert {role: {n for n, ok in row.items() if ok} for role, row in matrix.items()} == EXPECTED


def _choices(role: str, value: bool) -> config.Permissions:
    part = dict.fromkeys(CHANGEABLE.get(role, ()), value)
    return config.Permissions(**({role: part} if part else {}))


@pytest.mark.parametrize("role", registry.ROLES)
def test_what_the_owner_can_change(role: str) -> None:
    for need in N:
        allowed, refused = (access.allowed(role, need, _choices(role, value)) for value in (True, False))
        if need in CHANGEABLE.get(role, set()):
            assert (allowed, refused) == (True, False), need
        else:
            assert allowed == refused == (need in EXPECTED[role]), need
    for other in set(registry.ROLES) - {role}:  # a role's switches are its own
        assert all(
            access.allowed(other, n, _choices(role, True)) == (n in EXPECTED[other])
            for n in N
            if other != role
        )


def test_unknown_needs_are_a_mistake(db: Session) -> None:
    ana = h.make_user(db, "ana")
    blend = h.make_blend(db, ana)
    with pytest.raises(ValueError, match="need"):
        access.allowed("owner", "dance", config.Permissions())
    with pytest.raises(ValueError, match="need"):
        access.get_blend(db, ana, blend.id, "dance")


@pytest.fixture
def crowd(db: Session) -> tuple[Blend, dict[str, Any]]:
    people = {"owner": h.make_user(db, "owner")}
    blend = h.make_blend(db, people["owner"])
    for role in ("administrator", "curator", "participant", "viewer"):
        people[role] = h.make_user(db, role)
        h.join(db, blend, people[role], role=role)
    people["restricted"] = h.make_user(db, "kid", role="restricted")
    h.join(db, blend, people["restricted"])
    people["outsider"] = h.make_user(db, "outsider")
    return blend, people


def test_every_role_with_every_need(db: Session, crowd: Any) -> None:
    blend, people = crowd
    for role, may in EXPECTED.items():
        if role == "guest":
            continue
        _, granted = access.get_blend(db, people[role], blend.id)
        assert granted.role == role and {n for n, ok in granted.needs().items() if ok} == may
        for need in N:
            if need in may:
                assert access.get_blend(db, people[role], blend.id, need, lock=True)[1].can(need)
            else:
                with pytest.raises(Forbidden):
                    access.get_blend(db, people[role], blend.id, need)


def test_restricted_accounts_join_and_vote_but_run_nothing(db: Session, crowd: Any) -> None:
    blend, people = crowd
    kid = people["restricted"]
    assert not kid.has_permission("blend.use")
    _, granted = access.get_blend(db, kid, blend.id)
    assert {n for n, ok in granted.needs().items() if ok} == {"view", "vote", "suggest", "take_part"}
    h.member(db, blend, kid).role = "administrator"  # also not by a role someone gave them
    db.commit()
    _, granted = access.get_blend(db, kid, blend.id)
    may = {n for n, ok in granted.needs().items() if ok}
    assert may == {"view", "vote", "suggest", "curate", "approve", "take_part"}
    assert h.member(db, blend, kid).id not in access.member_ids(db, blend.id, need="generate")


def test_people_who_are_not_in_it_learn_nothing(db: Session, crowd: Any) -> None:
    blend, people = crowd
    admin = h.make_user(db, "admin", role="admin")  # not even of the server
    for person in (people["outsider"], admin):
        with pytest.raises(NotFound):
            access.get_blend(db, person, blend.id)
        assert access.member_of(db, blend.id, person) is None
        assert access.access_map(db, person, [blend.id]) == {}
        assert db.scalars(select(Blend).where(access.visible(person))).all() == []
    h.leave(db, blend, people["curator"])
    with pytest.raises(NotFound):
        access.get_blend(db, people["curator"], blend.id)
    h.deactivate(db, people["participant"])
    with pytest.raises(NotFound):
        access.get_blend(db, people["participant"], blend.id)
    assert db.scalars(select(Blend).where(access.visible(people["participant"]))).all() == []


@pytest.mark.parametrize("status", ["archived", "expired"])
def test_closed_blends_can_be_read_handed_over_and_deleted(db: Session, crowd: Any, status: str) -> None:
    blend, people = crowd
    blend.status = status
    db.commit()
    owner = people["owner"]
    for need in N:
        if need in ("view", "transfer", "delete"):
            assert access.get_blend(db, owner, blend.id, need)[1].can(need)
            continue
        with pytest.raises(BlendArchived) as refused:
            access.get_blend(db, owner, blend.id, need)
        assert refused.value.details == {"status": status}
        assert access.get_blend(db, owner, blend.id, need, archived_ok=True)[0].id == blend.id
    with pytest.raises(Forbidden):  # what the role never allows isn't about the status
        access.get_blend(db, people["viewer"], blend.id, "curate", archived_ok=True)
    blend.status = "paused"
    db.commit()
    assert access.get_blend(db, owner, blend.id, "generate")[1].generate


def test_access_map_of_several(db: Session, crowd: Any) -> None:
    blend, people = crowd
    second = h.make_blend(db, people["curator"], name="Second")
    found = access.access_map(db, people["curator"], [blend.id, second.id])
    assert {i: a.role for i, a in found.items()} == {blend.id: "curator", second.id: "owner"}
    assert found[second.id] == access.get_blend(db, people["curator"], second.id)[1]
    assert access.access_map(db, people["curator"], []) == {}


def test_who_is_there(db: Session, crowd: Any) -> None:
    blend, people = crowd
    guest = h.guest(db, blend, "Gwen")
    late = h.guest(db, blend, "Gil", expires_in=timedelta(seconds=-1))
    there = access.member_ids(db, blend.id)
    assert guest.id in there and late.id not in there and len(there) == 7
    assert next(m.role for m in access.members(db, blend.id)) == "owner"  # in the order they joined
    assert access.user_ids(db, blend.id) == [
        people[r].id for r in ("owner", "administrator", "curator", "participant", "viewer", "restricted")]  # fmt: skip
    assert guest.id not in access.member_ids(db, blend.id, guests=False)
    voters = access.members(db, blend.id, need="vote")
    assert {m.role for m in voters} == {"owner", "administrator", "curator", "participant", "guest"}
    assert [m.role for m in access.members(db, blend.id, need="invite")] == ["owner", "administrator"]
    h.deactivate(db, people["administrator"])
    assert people["administrator"].id not in access.user_ids(db, blend.id)
