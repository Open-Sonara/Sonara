"""Sonara Visualizer (Phase 44), documents: what is stored, what is refused, what is left out with a note, the accessibility
floor, and a person's changes on top of a published preset. The layers come from the engine's own catalog, so these hold for
whatever it draws."""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.visualizer import catalog, controls, documents, overrides, refs
from tests.visualizer_helpers import HOSTILE, document, foreign, layer_with, moving, picture, with_picture

VECTORS = Path(__file__).parents[1] / "data" / "visualizer_floor.json"


def _problems(value: Any, **kw: Any) -> dict[str, list[str]]:
    with pytest.raises(ValidationFailed) as failed:
        documents.check(value, **kw)
    found: dict[str, list[str]] = (failed.value.details or {})["fields"]
    return found


# --- what is taken --------------------------------------------------------------------------------------------------------


def test_every_built_in_preset_is_a_document_this_server_would_store() -> None:
    listed = [str(b["id"]) for b in catalog.catalog().builtin]
    assert listed and sorted(listed) == sorted(catalog.builtin_documents())
    for entry in catalog.catalog().builtin:
        found = documents.check(catalog.builtin_documents()[str(entry["id"])])
        assert not found.notes, (
            f"{entry['id']}: {found.notes}"
        )  # they say honestly how much they flash and move
        assert (found.flashing, found.motion) == (entry["flashing"], entry["motion"])
        assert found.meta["category"] == entry["category"] and found.meta["name"] == entry["name"]
        assert not any(True for _ in documents.asset_ids(found.document)), "a built-in one can't use uploads"


def test_a_checked_document_stays_the_same_when_checked_again() -> None:
    for value in [document(), *catalog.builtin_documents().values()]:
        once = documents.check(value)
        again = documents.check(json.loads(json.dumps(once.document)))
        assert again.document == once.document and not again.notes


def test_what_a_scene_always_has_is_filled_in() -> None:
    value = document()
    del value["accessibility"], value["scene"]["speed"], value["scene"]["background"]
    found = documents.check(value).document
    layer = found["scene"]["layers"][0]
    assert layer["visible"] is True and layer["opacity"] == 1 and layer["blend"] == "normal"
    assert set(layer["transform"]) == set(catalog.catalog().transform)
    assert found["scene"]["speed"] == 1 and found["scene"]["background"] == {"color": "palette:bg"}
    assert found["scene"]["mappings"][0]["enabled"] is True
    assert found["accessibility"]["flashing"] == "none"


def test_unknown_keys_are_left_out_and_told() -> None:
    found = documents.check(foreign())
    assert "exported_with" not in found.document and "camera2" not in found.document["scene"]
    assert "secret" not in found.document["scene"]["layers"][0] and "camera2" not in found.document["scene"]
    paths = {n.path for n in found.notes if n.code == "dropped"}
    assert {"exported_with", "meta.rating", "scene.layers.0.secret", "scene.camera2"} <= paths
    assert "example.com" not in json.dumps([n.as_dict() for n in found.notes])


# --- what isn't -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_documents_are_refused_with_a_place_and_a_reason(name: str) -> None:
    found = _problems(HOSTILE[name])
    assert found and len(found) <= documents.MAX_PROBLEMS
    for path, said in found.items():
        assert path.startswith("document") and len(path) <= 220
        assert said and all(len(text) < 400 for text in said)


@pytest.mark.parametrize("value", [None, 1, "text", [], [[]], True, {"format": None}, {"format": {"x": []}}])
def test_anything_else_is_refused_too(value: Any) -> None:
    assert _problems(value)


def test_numbers_no_computer_can_hold() -> None:
    _, spec = moving()
    for raw in (10**400, -(10**400), float("nan"), 1e308):
        value = document()
        value["scene"]["layers"][0]["params"][spec["key"]] = raw
        assert "document.scene.layers.0.params." + spec["key"] in _problems(value)
        value = document()
        value["scene"]["mappings"][0]["attack"] = raw
        assert "document.scene.mappings.0.attack" in _problems(value)


def test_words_carry_no_markup() -> None:
    value = document("<b>Loud</b><script>alert(1)</script> \u202eedoc")
    value["meta"]["description"] = "One<br>two\n<img src=x onerror=alert(1)>three"
    meta = documents.check(value).meta
    assert "<" not in meta["name"] and "alert" not in meta["name"] and "\u202e" not in meta["name"]
    assert "<" not in meta["description"] and "onerror" not in meta["description"]


def test_the_homepage_of_its_author_is_kept_as_words() -> None:
    value = document(homepage="https://example.com/presets?by=ana")
    assert documents.check(value).document["meta"]["homepage"] == "https://example.com/presets?by=ana"


def test_pictures_are_named_never_addressed() -> None:
    kind, spec = layer_with("image")
    value = document()
    value["scene"]["layers"].append({"id": "p", "type": kind.type, "params": {}})
    params = value["scene"]["layers"][1]["params"]
    own = uuid.uuid4()
    for raw, kept in (("", ""), ("artwork", "artwork"), (f"asset:{own}", f"asset:{own}")):
        params[spec["key"]] = raw
        found = documents.check(value)
        assert found.document["scene"]["layers"][1]["params"][spec["key"]] == kept
    assert documents.asset_ids(found.document) == {own}
    for raw in ("https://example.com/a.png", "//example.com/a.png", "data:image/png;base64,AAAA", "asset:../../x",
                "file:///etc/passwd", "asset:photo", {"url": "x"}, 5):  # fmt: skip
        params[spec["key"]] = raw
        assert _problems(value), raw


def test_code_is_only_where_the_catalog_says_so_and_never_repeated() -> None:
    kind, spec = layer_with("code")
    value = document()
    value["scene"]["layers"].append(
        {"id": "code", "type": kind.type, "params": {spec["key"]: "void main() {}\r\n"}}
    )
    found = documents.check(value)
    assert found.requirements["code"] is True
    assert dict(documents.code_of(found.document)) == {
        f"scene.layers.code.params.{spec['key']}": "void main() {}\n"
    }
    most = catalog.catalog().limits["code_bytes"]
    value["scene"]["layers"][1]["params"][spec["key"]] = "secret_word" + "x" * most
    said = _problems(value)
    assert "secret_word" not in json.dumps(said)
    value["scene"]["layers"][1]["params"][spec["key"]] = "a\x00b"
    assert _problems(value)
    # each of them fits, all together don't
    value = document()
    value["scene"]["layers"] += [{"id": f"c{n}", "type": kind.type, "params": {spec["key"]: "x" * (most - 10)}}
                                 for n in range(3)]  # fmt: skip
    assert any("together" in text for said in _problems(value).values() for text in said)


def test_a_document_has_a_largest_size_without_its_pictures() -> None:
    kind, spec = layer_with("text")
    value, cat = document(), catalog.catalog()
    long = "ü" * int(spec.get("max_length") or cat.limits["text"])
    value["scene"]["layers"] += [
        {"id": f"t{n}", "type": kind.type, "params": {spec["key"]: long}} for n in range(10)
    ]
    documents.check(value)  # a normal one is far below it
    small = type(cat)(**{f: getattr(cat, f) for f in cat.__dataclass_fields__ if f != "limits"},
                      limits={**cat.limits, "document_bytes": 2000})  # fmt: skip
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(documents.catalog_module, "catalog", lambda: small)
        assert "too large" in _problems(value)["document"][0]


# --- files with pictures inside ----------------------------------------------------------------------------------------------


def test_a_file_brings_its_pictures() -> None:
    value = with_picture()
    found = documents.check(value, assets="embedded")
    assert [a["id"] for a in found.document["assets"]] == ["photo"] and found.document["assets"][0][
        "name"
    ] == "Photo"
    stored = uuid.uuid4()
    renamed = documents.replace_assets(found.document, {"photo": str(stored)})
    assert documents.asset_ids(renamed) == {stored}
    del renamed["assets"]
    assert documents.check(renamed).document["scene"] == renamed["scene"]
    gone = documents.replace_assets(found.document, {"photo": None})
    assert not documents.asset_ids(gone)


@pytest.mark.parametrize("change", [
    {"mime": "image/svg+xml"}, {"mime": "text/html"}, {"data": "not base64!"}, {"data": ""}, {"data": 5},
    {"id": "../x"}, {"id": "other"}, {"data": "A" * 4_000_000},
])  # fmt: skip
def test_pictures_inside_a_file_are_pictures(change: dict[str, Any]) -> None:
    value = with_picture()
    value["assets"][0].update(change)
    assert _problems(value, assets="embedded")


def test_at_most_so_many_pictures() -> None:
    value, most = with_picture(), catalog.catalog().limits["assets"]
    value["assets"] = [
        {"id": f"p{n}", "name": "", "mime": "image/png", "data": picture()} for n in range(most + 1)
    ]
    assert _problems(value, assets="embedded")


# --- what it does: the accessibility floor ---------------------------------------------------------------------------------


def _pushed(
    low: float,
    high: float,
    *,
    source: str = "beat",
    attack: int = 10,
    opacity: float = 1,
    visible: bool = True,
) -> dict[str, Any]:
    """A document whose sound moves the opacity of its only layer, which covers the picture: that is all of its
    brightness."""
    kind = next(k for k in catalog.catalog().layers.values() if k.coverage == 1)
    value = document()
    value["scene"]["layers"] = [{"id": "main", "type": kind.type, "opacity": opacity, "visible": visible}]
    value["controls"] = []
    value["scene"]["mappings"] = [{"id": "m", "source": source, "target": "layers.main.opacity", "min": low,
                                   "max": high, "attack": attack, "release": 100}]  # fmt: skip
    return value


@pytest.mark.parametrize(("value", "least"), [
    (_pushed(1, 1), "none"),
    (_pushed(0.9, 1), "none"),
    (_pushed(0.5, 1), "mild"),
    (_pushed(0, 1), "strong"),
    (_pushed(1, 0), "strong"),
    (_pushed(0, 1, source="bass", attack=20), "strong"),  # not on the beat, but as fast
    (_pushed(0, 1, source="bass", attack=300), "none"),
    (_pushed(0, 1, opacity=0), "strong"),  # it's the beat that shows it
    (_pushed(0, 1, visible=False), "none"),  # nobody sees it
])  # fmt: skip
def test_a_preset_cant_claim_to_flash_less_than_it_does(value: dict[str, Any], least: str) -> None:
    quiet = documents.FLASHING.index
    found = documents.check(value)
    layer = value["scene"]["layers"][0]
    shown = catalog.catalog().layers[layer["type"]].flashing if layer["visible"] else "none"
    assert found.flashing == max(least, shown, key=quiet)
    raised = [n for n in found.notes if n.code == "raised" and n.path == "accessibility.flashing"]
    assert bool(raised) == (found.flashing != "none")
    value["accessibility"]["flashing"] = "strong"
    assert documents.check(value).flashing == "strong"  # more is always allowed


def test_moving_faster_counts_as_more_motion() -> None:
    value = document()
    slow = documents.check(value).motion
    value["scene"]["speed"] = 2
    fast = documents.check(value).motion
    assert documents.MOTION.index(fast) == min(documents.MOTION.index(slow) + 1, len(documents.MOTION) - 1)


def test_the_floor_of_what_is_drawn_without_webgl_counts_too() -> None:
    value = document()
    value["fallback"] = _pushed(0, 1)["scene"]
    assert documents.check(value).flashing == "strong"


def _through(*nodes: dict[str, Any], edges: list[tuple[str, str]]) -> dict[str, Any]:
    """The same picture, moved by a graph."""
    value = _pushed(0, 0)
    value["scene"]["mappings"] = []
    value["scene"]["graph"] = {
        "nodes": list(nodes),
        "edges": [{"from": start, "to": end} for start, end in edges],
    }
    return value


def test_what_a_graph_moves_counts_unless_it_is_smoothed() -> None:
    shown = {"id": "out", "type": "output", "params": {"target": "layers.main.opacity"}}
    beat = {"id": "beat", "type": "beat"}
    smooth = {"id": "smooth", "type": "smooth", "params": {"attack": 200}}
    quick = documents.check(_through(beat, shown, edges=[("beat.pulse", "out.value")]))
    assert quick.flashing == "strong" and quick.requirements["sources"] == ["beat"]
    calm = _through(
        beat, smooth, shown, edges=[("beat.pulse", "smooth.value"), ("smooth.value", "out.value")]
    )
    assert documents.check(calm).flashing == "none"
    calm["scene"]["graph"]["nodes"][1]["params"]["attack"] = 20
    assert documents.check(calm).flashing == "strong"
    # nothing arrives there, or it moves by less
    assert documents.check(_through(beat, shown, edges=[])).flashing == "none"
    shown["params"].update(min=0.95, max=1)
    assert documents.check(_through(beat, shown, edges=[("beat.pulse", "out.value")])).flashing == "none"


def test_a_graph_only_connects_what_fits() -> None:
    color = {"id": "color", "type": "color"}
    paint = {"id": "paint", "type": "output_color", "params": {"target": "background.color"}}
    good = _through(color, paint, edges=[("color.color", "paint.color")])
    assert documents.check(good).document["scene"]["graph"]["edges"]
    paint["params"]["target"] = "layers.main.opacity"
    with pytest.raises(ValidationFailed):  # not a color
        documents.check(_through(color, paint, edges=[("color.color", "paint.color")]))
    beat = {"id": "beat", "type": "beat"}
    out = {"id": "out", "type": "output", "params": {"target": "layers.main.opacity"}}
    smooth = {"id": "smooth", "type": "smooth"}
    for edges in (
        [("beat.beat", "out.value")],  # a moment isn't a number
        [("beat.pulse", "out.nothing")],
        [("beat.pulse", "out.value"), ("smooth.value", "out.value")],
        [("smooth.value", "smooth.value")],
    ):
        with pytest.raises(ValidationFailed):
            documents.check(_through(beat, smooth, out, edges=edges))


def test_a_connection_that_multiplies_counts_with_what_is_there() -> None:
    value = _pushed(0, 2)
    value["scene"]["mappings"][0]["mode"] = "multiply"
    value["scene"]["layers"][0]["opacity"] = 0.1
    assert documents.check(value).flashing == "none"  # 0.1 to 0.2 at most: a fifth of the way
    value["scene"]["layers"][0]["opacity"] = 1
    assert documents.check(value).flashing == "strong"


@pytest.mark.skipif(not VECTORS.exists(), reason="written by the engine's export")
def test_the_same_floor_as_the_engine() -> None:
    """``{"catalog"?: {"layers": […], "effects": […]}, "cases": [{"name", "document", "flashing", "motion"}]}``: the
    documents are normalized; ``catalog`` has layers and effects of the vectors' own, else Sonara's count."""
    vectors = json.loads(VECTORS.read_text(encoding="utf-8"))
    cat = catalog.catalog()
    if own := vectors.get("catalog"):
        cat = catalog.with_kinds(cat, own.get("layers"), own.get("effects"))
    assert vectors["cases"]
    for case in vectors["cases"]:
        found = documents.floor(case["document"], cat)
        assert found == (case["flashing"], case["motion"]), case.get("name")


# --- controls ---------------------------------------------------------------------------------------------------------------


def test_controls_take_what_they_say_and_nothing_else() -> None:
    found = documents.check(document()).document
    assert found["controls"][0]["default"] == pytest.approx(found["controls"][0]["default"])
    assert 0 <= found["controls"][0]["default"] <= 1
    assert controls.merged(found, {}, {"amount": 0.25}) == {"amount": 0.25}
    assert controls.merged(found, {"amount": 0.25}, {"amount": None}) is None
    assert controls.merged(found, {"amount": 0.25}, None) is None
    for wrong in ({"amount": 2}, {"amount": "x"}, {"other": 1}, [1], "x"):
        with pytest.raises(ValidationFailed):
            controls.merged(found, {}, wrong)
    # an update took the control away, or it takes something else now: nothing breaks, the value is left out
    assert controls.fitting(found, {"amount": 0.5, "gone": 1}) == {"amount": 0.5}
    assert controls.fitting(found, {"amount": "text"}) == {}


# --- a person's changes on top of what was published ---------------------------------------------------------------------------


def _published() -> dict[str, Any]:
    value = document("Published")
    kind, _ = moving()
    value["scene"]["layers"].append({"id": "second", "type": kind.type, "params": {}})
    return documents.check(value).document


def test_changes_come_back_exactly() -> None:
    base = _published()
    mine = deepcopy(base)
    mine["meta"]["name"] = "Mine"
    mine["scene"]["layers"][0]["opacity"] = 0.5
    mine["scene"]["layers"].reverse()
    mine["scene"]["mappings"] = []
    mine["scene"]["palette"]["colors"] = ["#000000", "#ffffff"]
    mine["controls"][0]["label"] = "More"
    changes = overrides.diff(base, mine)
    assert json.loads(json.dumps(changes)) == changes
    assert {"meta.name", "scene.layers.main.opacity", "scene.mappings.m1", "scene.palette.colors",
            "controls.amount.label"} <= set(overrides.paths(changes))  # fmt: skip
    assert overrides.apply(base, changes) == (mine, [])
    assert overrides.diff(base, deepcopy(base)) == {} and overrides.empty({}) and overrides.empty(None)


def test_changes_survive_an_update_and_tell_what_is_lost() -> None:
    base = _published()
    mine = deepcopy(base)
    mine["scene"]["layers"][0]["opacity"] = 0.5
    mine["scene"]["layers"][1]["opacity"] = 0.25
    changes = overrides.diff(base, mine)
    newer = deepcopy(base)
    newer["meta"]["version"], newer["meta"]["description"] = "2.0.0", "Better."
    newer["scene"]["layers"] = [newer["scene"]["layers"][0]]  # the second layer is gone
    newer["scene"]["layers"].insert(0, {**deepcopy(newer["scene"]["layers"][0]), "id": "fresh"})
    document_, lost = overrides.apply(newer, changes)
    assert lost == ["scene.layers.second.opacity"]
    assert [layer["id"] for layer in document_["scene"]["layers"]] == ["fresh", "main"]
    assert document_["scene"]["layers"][1]["opacity"] == 0.5 and document_["meta"]["description"] == "Better."
    documents.check(document_)


def test_where_a_control_stands_isnt_a_change_of_its_own() -> None:
    base = documents.check(document()).document
    changed = deepcopy(base)
    path = changed["controls"][0]["targets"][0]["path"]
    spec = documents.target_spec(changed["scene"], path) or {}
    changed["scene"]["layers"][0]["params"][path.rpartition(".")[2]] = spec["max"]
    changed = documents.check(changed).document
    assert changed["controls"][0]["default"] == 1 != base["controls"][0]["default"]
    assert overrides.paths(overrides.diff(base, changed)) == [f"scene.{path}"]


def test_the_publishers_words_stay_the_publishers() -> None:
    base = _published()
    mine = deepcopy(base)
    mine["meta"]["author"], mine["meta"]["license"], mine["meta"]["version"] = "Me", "Mine", "9.9.9"
    assert overrides.empty(overrides.diff(base, mine))
    document_, lost = overrides.apply(base, {"set": {"meta.author": "Me", "scene.nothing.here": 1}})
    assert document_["meta"]["author"] == "Ana" and lost == ["meta.author", "scene.nothing.here"]


# --- references ---------------------------------------------------------------------------------------------------------------


def test_references() -> None:
    ident = uuid.uuid4()
    assert str(refs.parse(f"PRESET:{str(ident).upper()}")) == refs.to_row(ident)
    assert refs.preset_id(refs.to_row(ident)) == ident and refs.preset_id("builtin:aurora") is None
    assert refs.preset_id("nonsense") is None
    for wrong in (
        "",
        "aurora",
        "builtin:",
        "builtin:../x",
        "preset:1",
        f"preset:{ident}x",
        "module:x",
        None,
        5,
    ):
        with pytest.raises(ValueError, match="reference"):
            refs.parse(wrong)
