"""What votes decide under each rule of a Blend (Phase 42, decisions §9.2), for groups of 2, 3 and 10 people."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from sonara.services.blend import config, voting


def decide(rule: str, size: int, *cast: str, **more: Any) -> str | None:
    """The verdict when the first people of a group of ``size`` (the host is the first) cast these votes."""
    ids = [uuid.UUID(int=n + 1) for n in range(size)]
    aspects = {"veto": "veto", "approve": "approval", "reject": "approval"}
    votes = {ids[n]: {aspects.get(v, "reaction"): v} for n, v in enumerate(cast) if v != "-"}
    return voting.verdict(config.Voting(rule=rule, **more), votes, voting.Voters(frozenset(ids), ids[0]))  # type: ignore[arg-type]


@pytest.mark.parametrize("size", [2, 3, 10])
def test_one_veto_is_enough(size: int) -> None:
    assert decide("any", size) is None
    assert decide("any", size, *["dislike"] * size) is None  # a dislike isn't a veto
    assert decide("any", size, "veto") == "vetoed"
    assert decide("any", size, "love", "veto") == "vetoed"


@pytest.mark.parametrize("size", [2, 3, 10])
def test_no_rule_and_voting_turned_off(size: int) -> None:
    assert decide("none", size, *["veto"] * size) is None
    for rule in ("any", "threshold", "majority", "unanimous", "host"):
        assert decide(rule, size, *["veto"] * size, enabled=False) is None


@pytest.mark.parametrize(("size", "enough"), [(2, 2), (3, 2), (10, 6)])
def test_majority_is_more_than_half(size: int, enough: int) -> None:
    assert voting.needed(config.Voting(rule="majority"), size) == enough
    assert decide("majority", size, *["approve"] * (enough - 1)) is None
    assert decide("majority", size, *["approve"] * enough) == "approved"
    # it is turned down as soon as more than half can't be reached anymore, not later and not before
    lost = size - enough + 1
    assert decide("majority", size, *["reject"] * (lost - 1)) is None
    assert decide("majority", size, *["reject"] * lost) == "rejected"
    assert decide("majority", size, *["love"] * size) is None  # liking a track isn't a vote for it


@pytest.mark.parametrize("size", [2, 3, 10])
def test_unanimous_needs_everyone(size: int) -> None:
    assert decide("unanimous", size, *["approve"] * (size - 1)) is None
    assert decide("unanimous", size, *["approve"] * size) == "approved"
    assert decide("unanimous", size, *["approve"] * (size - 1), "reject") == "rejected"
    assert decide("unanimous", size, "reject") == "rejected"


@pytest.mark.parametrize("size", [2, 3, 10])
def test_the_host_decides_alone(size: int) -> None:
    assert voting.needed(config.Voting(rule="host"), size) == 1
    assert decide("host", size, "-", *["approve"] * (size - 1)) is None
    assert decide("host", size, "approve", *["reject"] * (size - 1)) == "approved"
    assert decide("host", size, "reject", *["approve"] * (size - 1)) == "rejected"


@pytest.mark.parametrize(
    ("size", "unit", "value", "enough"),
    [
        (2, "votes", 1, 1), (2, "votes", 2, 2), (2, "votes", 5, 2),  # never more than there are people
        (3, "votes", 2, 2), (10, "votes", 4, 4),
        (2, "percent", 50, 1), (2, "percent", 51, 2), (3, "percent", 34, 2), (3, "percent", 100, 3),
        (10, "percent", 25, 3), (10, "percent", 1, 1),
    ],
)  # fmt: skip
def test_enough_negative_votes(size: int, unit: str, value: int, enough: int) -> None:
    threshold = {"threshold": {"unit": unit, "value": value}}
    assert voting.needed(config.Voting(rule="threshold", **threshold), size) == enough  # type: ignore[arg-type]
    assert decide("threshold", size, *["dislike"] * (enough - 1), **threshold) is None
    assert decide("threshold", size, *["dislike"] * enough, **threshold) == "vetoed"
    assert decide("threshold", size, "veto", *["dislike"] * (enough - 1), **threshold) == "vetoed"
    assert decide("threshold", size, *["skip"] * size, **threshold) is None  # skipping isn't disliking


def test_one_person_counts_once() -> None:
    who = voting.Voters(frozenset([uuid.UUID(int=1), uuid.UUID(int=2)]), uuid.UUID(int=1))
    both = {uuid.UUID(int=1): {"reaction": "dislike", "veto": "veto"}}
    assert voting.verdict(config.Voting(rule="threshold"), both, who) is None


def test_votes_of_people_who_may_not_vote_dont_count() -> None:
    who = voting.Voters(frozenset([uuid.UUID(int=1)]), None)
    gone = {uuid.UUID(int=9): {"veto": "veto"}}
    assert voting.verdict(config.Voting(rule="any"), gone, who) is None
    assert voting.verdict(config.Voting(rule="any"), gone, voting.Voters()) is None


def test_a_veto_from_an_earlier_rule_is_a_vote_against() -> None:
    assert decide("unanimous", 3, "veto") == "rejected"
    assert decide("majority", 3, "veto", "veto") == "rejected"
    assert decide("any", 3, "reject") is None  # but a vote against isn't a veto
