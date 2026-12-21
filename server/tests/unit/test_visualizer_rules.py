"""Sonara Visualizer (Phase 44), rules without a database: how conditions are read, when they fit and how they are said."""

from __future__ import annotations

import uuid
from typing import Any, get_args

import pytest

from sonara.core.errors import ValidationFailed
from sonara.schemas import visualizer_rules as shapes
from sonara.services.visualizer import collections, picking, rules
from sonara.services.visualizer.rules import Condition, Facts

METAL, ROCK, POP = (str(uuid.UUID(int=n)) for n in (1, 2, 3))
NAMES: rules.Names = {("genre", METAL): "Metal", ("genre", ROCK): "Rock", ("version", "live"): "Live"}


def _c(field: str, value: Any, op: str = "is") -> dict[str, Any]:
    return {"field": field, "op": op, "value": value}


def _fits(tree: dict[str, Any], facts: Facts) -> bool:
    return rules.trace(rules.read_conditions(tree), facts)[0]


def _song(**known: Any) -> Facts:
    return Facts(song=True, **known)


def test_the_lists_agree() -> None:
    assert set(rules.DEVICE_TYPES) == set(collections.DEVICE_TYPES)
    assert set(rules._NAMED) == {f.of for f in rules.FIELDS.values() if f.of}
    assert set(rules._OPS) == set(rules._VALUES) == {f.kind for f in rules.FIELDS.values()}
    assert set(get_args(shapes.Screen)) == set(rules.SCREENS) and list(get_args(shapes.Weekday)) == list(
        rules.WEEKDAYS
    )
    of = shapes.VisualizerRuleField.model_fields["of"].annotation
    assert set(get_args(get_args(of)[0])) == set(rules._NAMED)
    assert set(rules._PALETTES) == set(
        get_args(shapes.VisualizerPickPalette.model_fields["source"].annotation)
    )
    assert {f.name for f in rules.FIELDS.values() if f.song} >= picking._SONG


@pytest.mark.parametrize(
    ("tree", "at"),
    [
        (None, "conditions"),
        ([], "conditions"),
        ({}, "conditions"),
        ({"all": [], "any": []}, "conditions"),
        ({"none": []}, "conditions"),
        ({"any": []}, "conditions.any"),
        ({"all": {}}, "conditions.all"),
        ({"all": ["genre"]}, "conditions.all.0"),
        ({"all": [{"any": []}]}, "conditions.all.0.any"),
        ({"all": [{"all": [{"all": [{"all": [_c("bpm", 1)]}]}]}]}, "conditions.all.0.all.0.all.0"),
        ({"all": [_c("shoe_size", 44)]}, "conditions.all.0.field"),
        ({"all": [_c(["genre"], METAL)]}, "conditions.all.0.field"),  # type: ignore[arg-type]
        ({"all": [_c("genre", METAL, "at_least")]}, "conditions.all.0.op"),
        ({"all": [{**_c("genre", METAL), "or": 1}]}, "conditions.all.0.or"),
        ({"all": [_c("genre", [])]}, "conditions.all.0.value"),
        ({"all": [_c("genre", None)]}, "conditions.all.0.value"),
        ({"all": [_c("genre", "Metal")]}, "conditions.all.0.value"),
        ({"all": [_c("genre", [METAL] * 51)]}, "conditions.all.0.value"),
        ({"all": [_c("weekday", "someday")]}, "conditions.all.0.value"),
        ({"all": [_c("decade", "1995s")]}, "conditions.all.0.value"),
        ({"all": [_c("bpm", "fast", "at_least")]}, "conditions.all.0.value"),
        ({"all": [_c("bpm", True, "at_least")]}, "conditions.all.0.value"),
        ({"all": [_c("bpm", float("nan"), "at_least")]}, "conditions.all.0.value"),
        ({"all": [_c("energy", 1.5, "at_least")]}, "conditions.all.0.value"),
        ({"all": [_c("bpm", 120, "between")]}, "conditions.all.0.value"),
        ({"all": [_c("bpm", [140, 120], "between")]}, "conditions.all.0.value"),
        ({"all": [_c("has_video", "yes")]}, "conditions.all.0.value"),
        ({"all": [_c("time", ["25:00", "06:00"], "between")]}, "conditions.all.0.value"),
        ({"all": [_c("time", ["\u0660\u0666:\u0660\u0660", "07:00"], "between")]}, "conditions.all.0.value"),
        ({"all": [_c("time", ["06:00", "06:00"], "between")]}, "conditions.all.0.value"),
        ({"all": [_c("has_video", True)] * 21}, "conditions"),
        ({"any": [{"all": [_c("has_video", True)] * 10}] * 3}, "conditions"),
    ],
)
def test_what_no_condition_is(tree: Any, at: str) -> None:
    with pytest.raises(ValidationFailed) as caught:
        rules.read_conditions(tree)
    found = (caught.value.details or {})["fields"]
    assert at in found, found
    assert all(len(said) < 400 for messages in found.values() for said in messages)


def test_a_tree_comes_back_the_way_it_was() -> None:
    tree = {
        "any": [
            _c("genre", [METAL, ROCK]),
            {"all": [_c("bpm", [120.0, 140.0], "between"), _c("has_video", False)]},
        ]
    }
    found = rules.read_conditions(tree)
    assert found.plain() == tree and [c.field for c in found.conditions()] == ["genre", "bpm", "has_video"]
    assert rules.read_conditions({"all": [_c("genre", METAL)]}).plain() == {"all": [_c("genre", [METAL])]}


def test_when_conditions_fit() -> None:
    song = _song(has={"genre": {METAL}, "version": {"live"}}, numbers={"bpm": 128, "energy": 0.8},
                 flags={"has_video": False})  # fmt: skip
    assert _fits({"all": []}, Facts())
    assert _fits({"all": [_c("genre", [ROCK, METAL])]}, song) and not _fits(
        {"all": [_c("genre", ROCK)]}, song
    )
    assert _fits({"all": [_c("genre", ROCK, "is_not")]}, song) and not _fits(
        {"all": [_c("genre", METAL, "is_not")]}, song
    )
    for op, value, fits in (("at_least", 128, True), ("at_least", 129, False), ("at_most", 128, True),
                            ("between", [120, 130], True), ("between", [130, 140], False)):  # fmt: skip
        assert _fits({"all": [_c("bpm", value, op)]}, song) is fits, (op, value)
    assert _fits({"all": [_c("has_video", False)]}, song) and not _fits(
        {"all": [_c("has_video", True)]}, song
    )
    both = [_c("genre", METAL), _c("bpm", 200, "at_least")]
    assert not _fits({"all": both}, song) and _fits({"any": both}, song)
    assert _fits({"all": [both[0], {"any": [both[1], _c("version", "live")]}]}, song)


def test_what_isnt_known_doesnt_fit() -> None:
    nothing_known = _song()
    for condition in (
        _c("bpm", 200, "at_most"),
        _c("bpm", 20, "at_least"),
        _c("has_video", False),
        _c("genre", METAL),
    ):
        assert not _fits({"all": [condition]}, nothing_known), condition
    assert _fits(
        {"all": [_c("genre", METAL, "is_not")]}, nothing_known
    )  # it has none, so not this one either
    # nothing plays: nothing about songs fits, whatever it says
    assert not _fits({"all": [_c("genre", METAL, "is_not")]}, Facts())
    assert not _fits({"all": [_c("time", ["00:00", "23:59"], "between")]}, Facts())


@pytest.mark.parametrize(
    ("clock", "day", "night"), [("06:00", True, False), ("05:59", False, True), ("12:00", True, False),
                                ("21:59", True, False), ("22:00", False, True), ("00:00", False, True)]
)  # fmt: skip
def test_times_go_past_midnight(clock: str, day: bool, night: bool) -> None:
    facts = Facts(minute=int(clock[:2]) * 60 + int(clock[3:]))
    assert _fits({"all": [_c("time", ["06:00", "22:00"], "between")]}, facts) is day
    assert _fits({"all": [_c("time", ["22:00", "06:00"], "between")]}, facts) is night


@pytest.mark.parametrize(
    ("tree", "said"),
    [
        ({"all": []}, "Always"),
        ({"all": [_c("genre", METAL)]}, "Genre is Metal"),
        ({"all": [_c("genre", [METAL, ROCK, POP], "is_not")]}, "Genre is not Metal, Rock or something that is gone"),
        ({"all": [_c("bpm", 140, "at_least")]}, "Tempo is at least 140 BPM"),
        ({"all": [_c("energy", [0.25, 0.5], "between")]}, "Energy is between 0.25 and 0.5"),
        ({"all": [_c("has_video", True)]}, "Has a music video"),
        ({"all": [_c("has_video", False)]}, "Has a music video: no"),
        ({"all": [_c("decade", ["1990s", "unknown"])]}, "Decade is 1990s or an unknown year"),
        ({"all": [_c("weekday", ["sat", "sun"]), _c("time", ["22:00", "06:00"], "between")]},
         "Day of the week is Saturday or Sunday and Time of day is between 22:00 and 06:00"),
        ({"any": [_c("version", "live"), {"all": [_c("genre", METAL), _c("screen", "tv")]}]},
         "Kind of version is Live or (Genre is Metal and Screen is Large, seen from afar (a television))"),
        ({"all": [_c("weekday", ["mon", "tue", "wed", "thu", "fri", "sat"])]},
         "Day of the week is Monday, Tuesday, Wednesday, Thursday or 2 more"),
    ],
)  # fmt: skip
def test_conditions_in_words(tree: dict[str, Any], said: str) -> None:
    assert rules.sentence(rules.read_conditions(tree), NAMES) == said


def test_why_it_fits() -> None:
    song = _song(has={"genre": {METAL}}, numbers={"bpm": 150})

    def why(tree: dict[str, Any], facts: Facts = song) -> str:
        fits, traces = rules.trace(rules.read_conditions(tree), facts)
        assert fits
        return rules.because(traces, NAMES)

    assert why({"all": [_c("genre", [ROCK, METAL])]}) == "genre Metal"
    assert why({"any": [_c("genre", ROCK), _c("bpm", 140, "at_least")]}) == "tempo at least 140 BPM"
    assert why({"all": [_c("genre", ROCK, "is_not"), _c("genre", METAL)]}) == "genre not Rock, genre Metal"
    assert why({"all": []}) == "it always fits"


@pytest.mark.parametrize(
    ("action", "at"),
    [
        ({}, "action"),
        ([], "action"),
        ({"preset": "builtin:a", "collection": str(uuid.uuid4())}, "action"),
        ({"preset": "<script>"}, "action.preset"),
        ({"palette": "custom"}, "action"),
        ({"palette": "artwork", "colors": ["#ffffff", "#000000"]}, "action"),
        ({"palette": "custom", "colors": ["red", "blue"]}, "action.colors.0"),
        ({"intensity": 2}, "action.intensity"),
        ({"brightness": 0}, "action.brightness"),
        ({"mode": "party"}, "action.mode"),
        ({"run": "rm -rf"}, "action.run"),
    ],
)
def test_what_no_rule_does(action: Any, at: str) -> None:
    with pytest.raises(ValidationFailed) as caught:
        rules.read_action(action)
    assert at in (caught.value.details or {})["fields"], caught.value.details


def test_what_a_rule_does_in_words() -> None:
    action = rules.read_action(
        {"preset": "builtin:a", "palette": "artwork", "intensity": 0.8, "mode": "ambient"}
    )
    assert rules.then(action, "Pulse", None) == "Pulse, ambient mode, colors of the cover, intensity 80 %"
    assert (
        rules.then(rules.read_action({"collection": str(uuid.uuid4())}), None, None)
        == "a collection that is gone"
    )
    assert Condition("genre", "is", [METAL]).plain() == _c("genre", [METAL])
