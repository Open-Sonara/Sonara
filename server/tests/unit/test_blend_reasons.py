"""Sonara Blend (Phase 42): why a track is there, in words, for one viewer (decisions §5.2): every reason code, the switches
it needs, and small groups where leaving out a name would give it away."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from sonara.services.blend import reasons, registry
from sonara.services.blend.naming import People, Person, attribution, join_names
from sonara.services.blend.reasons import Seed, sentence

ALL = frozenset(registry.SWITCHES)
SEED = Seed("artist", "Nina Simone")


def _person(
    name: str | None, *, you: bool = False, role: str = "participant", off: tuple[str, ...] = ()
) -> Person:
    return Person(uuid.uuid4(), name, name, 1, you, "user", role, ALL - set(off))


def _people(*people: Person, former: tuple[uuid.UUID, ...] = ()) -> People:
    count = [p for p in people if p.role != "viewer"]
    return People({p.member_id: p for p in people}, frozenset(former), len(count),
                  sum(not p.you and p.name is None for p in count))  # fmt: skip


def _text(
    code: str, people: People, *who: Person | uuid.UUID, seed: Seed | None = None, **sources: Any
) -> str:
    ids = [str(w.member_id if isinstance(w, Person) else w) for w in who]
    return sentence(code, {"members": ids, **sources}, people, seed).text


ANA, BEN, CLEO = _person("Ana", you=True), _person("Ben"), _person("Cleo")
OPEN = _people(ANA, BEN, CLEO)


def test_every_reason_names_those_who_want_it() -> None:
    expected = {
        "shared_favorite": "You, Ben and Cleo like this",
        "member_favorite": "You, Ben and Cleo like this a lot",
        "member_habits": "Fits what you, Ben and Cleo listen to",
        "recently_enjoyed": "You, Ben and Cleo played this a lot lately",
        "forgotten_favorite": "You, Ben and Cleo used to play this a lot",
        "nostalgia": "You, Ben and Cleo played this a lot in 2016",
        "similar_artist": "Similar to Nina Simone, which you, Ben and Cleo like",
        "related_recording": "Another version of Nina Simone, which you, Ben and Cleo like",
        "discovery": "A discovery, similar to Nina Simone",
        "bridge": "Connects what you, Ben and Cleo like through Nina Simone",
        "exploration": "Something different to try",
        "curated": "Added by you",
        "pinned": "Pinned by you",
        "suggested": "Suggested by you",
        "module": "Picked by Nina Simone",
    }
    assert set(expected) == set(registry.REASONS)
    for code, text in expected.items():
        assert _text(code, OPEN, ANA, BEN, CLEO, seed=SEED, year=2016) == text, code


def test_one_person_and_missing_seeds() -> None:
    assert _text("member_favorite", OPEN, BEN) == "One of Ben's favorites"
    assert _text("member_favorite", OPEN, ANA) == "One of your favorites"
    assert _text("member_favorite", _people(_person("Jonas"))) == reasons.GENERIC
    jonas = _person("Jonas")
    assert _text("member_favorite", _people(jonas), jonas) == "One of Jonas' favorites"
    assert _text("similar_artist", OPEN, BEN) == "Similar to music Ben likes"
    assert _text("similar_artist", OPEN, BEN, seed=SEED) == "Similar to Nina Simone, which Ben likes"
    assert _text("related_recording", OPEN, ANA) == "Another version of a song you like"
    assert _text("nostalgia", OPEN, BEN) == "Ben played this a lot years ago"
    assert _text("member_habits", OPEN, BEN) == "Fits what Ben listens to"
    assert _text("bridge", OPEN, BEN, CLEO) == "Connects what Ben and Cleo like"
    assert (
        _text("bridge", OPEN, BEN, seed=SEED) == "Connects different tastes in this Blend through Nina Simone"
    )
    assert _text("discovery", OPEN) == "A discovery for this Blend"
    assert _text("module", OPEN) == "Picked by an extension"
    # everyone else of the shared ones can't be mentioned anymore
    assert sentence("shared_favorite", {"members": [str(BEN.member_id)]}, OPEN).code == "member_favorite"


@pytest.mark.parametrize("code", sorted(reasons.NEEDS_SWITCHES))
def test_a_reason_needs_the_switches_as_they_are_now(code: str) -> None:
    """Someone turns a switch off after the playlist was made: the reason that rested on it isn't told anymore."""
    for switch in reasons.NEEDS_SWITCHES[code]:
        shy = _person("Shy", off=(switch,))
        people = _people(ANA, BEN, CLEO, shy)
        alone = sentence(code, {"members": [str(shy.member_id)]}, people, SEED)
        assert alone.text == reasons.GENERIC and alone.code == "shared" and alone.people == ()
        assert "Shy" not in _text(code, people, shy, BEN, seed=SEED)


def test_people_who_are_not_named() -> None:
    hidden, other = _person(None), _person(None)
    people = _people(ANA, BEN, CLEO, hidden, other)
    assert not people.guarded
    assert _text("member_favorite", people, hidden) == "One participant likes this a lot"
    assert _text("member_favorite", people, BEN, hidden) == "Ben and one participant like this a lot"
    # both of them: "some participants" would tell on each
    assert _text("shared_favorite", people, ANA, hidden, other) == "You and one participant like this"
    three = _people(ANA, BEN, hidden, other, _person(None))
    assert _text("shared_favorite", three, hidden, other) == "Some participants like this"
    for reason in (
        sentence("shared_favorite", {"members": [str(hidden.member_id), str(BEN.member_id)]}, people),
    ):
        assert [p["name"] for p in reason.out()["people"]] == ["Ben"]  # neither id nor color of the other


@pytest.mark.parametrize("code", sorted(set(registry.REASONS) - set(reasons.BY_HAND)))
def test_small_groups_say_nothing_about_others(code: str) -> None:
    """Two people, or only one who isn't named: nobody but the viewer is mentioned, not even those who are named
    otherwise, and what's said is the same whoever it was."""
    hidden = _person(None)
    for people in (_people(ANA, hidden), _people(ANA, BEN, CLEO, hidden)):
        assert people.guarded
        told = {_text(code, people, *who, seed=SEED, year=2016) for who in
                ([hidden], [BEN], [hidden, BEN], [CLEO, hidden])}  # fmt: skip
        assert len(told) == 1 and not any(
            name in text for text in told for name in ("Ben", "Cleo", "participant,")
        )
        mine = _text(code, people, ANA, hidden, seed=SEED, year=2016)
        assert "Ben" not in mine and "one participant" not in mine


def test_what_someone_did_on_purpose() -> None:
    hidden = _person(None)
    small = _people(ANA, BEN, hidden)
    for code, verb in reasons.BY_HAND.items():
        assert _text(code, small, BEN) == f"{verb} by Ben"
        assert _text(code, small, BEN, hide_name=True) == f"{verb} by a participant"
        assert _text(code, small, hidden) == f"{verb} by a participant"
        assert _text(code, small, ANA, hide_name=True) == f"{verb} by you"
        assert _text(code, small, uuid.uuid4()) == f"{verb} by a former participant"
        assert _text(code, small) == f"{verb} by hand"


def test_former_participants() -> None:
    named, unnamed = uuid.uuid4(), uuid.uuid4()
    people = _people(ANA, BEN, CLEO, former=(unnamed,))
    assert _text("member_favorite", people, named) == "A former participant likes this a lot"
    assert (
        _text("member_favorite", people, unnamed) == reasons.GENERIC
    )  # never named while they were there either
    assert _text("shared_favorite", people, ANA, named) == "You and a former participant like this"
    assert _text("member_favorite", _people(ANA, _person(None)), named) == reasons.GENERIC
    viewer = _person("Vic", role="viewer")
    assert _text("member_favorite", _people(ANA, BEN, viewer), viewer) == reasons.GENERIC


def test_damaged_sources() -> None:
    for sources in ({}, {"members": None}, {"members": ["ana", 3]}, {"members": [], "seed": {}}):
        assert sentence("member_favorite", sources, OPEN).text == reasons.GENERIC


def test_attribution_and_lists_of_names() -> None:
    hidden = _person(None)
    people = _people(ANA, BEN, hidden)
    assert attribution(people, None) is None
    assert attribution(people, ANA.member_id) == {
        "member_id": str(ANA.member_id), "name": "You", "color": 1, "you": True}  # fmt: skip
    assert attribution(people, BEN.member_id, hide_name=True) == attribution(people, hidden.member_id) == {
        "member_id": None, "name": "A participant", "color": None, "you": False}  # fmt: skip
    former = attribution(people, uuid.uuid4())
    assert former is not None and former["name"] == "A former participant" and former["member_id"] is None
    assert [join_names(names) for names in ([], ["A"], ["A", "B"], ["A", "B", "C"])] == [
        "",
        "A",
        "A and B",
        "A, B and C",
    ]
    assert [p.name for p in people.named([BEN.member_id, hidden.member_id, ANA.member_id])] == ["Ana", "Ben"]
