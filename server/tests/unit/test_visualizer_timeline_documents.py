"""Phase 44, timelines without a database: what a document may hold, what is refused with its path, what is dropped, and which
recording a file says it's for."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.visualizer import catalog
from sonara.services.visualizer import timeline_documents as documents

LIMITS = catalog.catalog().limits
PRESET = catalog.default_ref()
SCENE = Path(__file__).parents[3] / "web" / "src" / "lib" / "visualizer" / "scene"


def timeline(**changes: Any) -> dict[str, Any]:
    return {
        "format": documents.FORMAT, "version": 1,
        "meta": {"name": "Night drive", "description": "Two lines\nof text", "author": "Ana", "license": "CC-BY-4.0"},
        "recording": {"title": "Song", "artist": "Band", "duration": 200.5},
        "markers": [
            {"id": "b", "time": 60, "end": 90.25, "kind": "drop", "label": "Here", "basis": "estimated"},
            {"id": "a", "time": 0, "kind": "intro", "label": "", "basis": "person"},
        ],
        "tracks": [
            {"id": "t1", "target": "preset", "enabled": True, "keys": [{"time": 0, "value": PRESET, "ease": "hold"}]},
            {"id": "t2", "target": "layers.sky.params.speed", "enabled": True,
             "keys": [{"time": 10, "value": 1, "ease": "linear"}, {"time": 0, "value": 0.5, "ease": "smoothstep"}]},
            {"id": "t3", "target": "palette", "enabled": False,
             "keys": [{"time": 1, "value": "artwork"}, {"time": 5, "value": "#1F7A6D,#59c9a5"}]},
        ],
        **changes,
    }  # fmt: skip


def refused(document: Any) -> dict[str, list[str]]:
    with pytest.raises(ValidationFailed) as caught:
        documents.check(document)
    details = caught.value.details or {}
    return dict(details["fields"])


def test_a_valid_one_comes_out_in_order() -> None:
    found = documents.check(timeline())
    assert found.notes == [] and found.name == "Night drive"
    document = found.document
    assert list(document) == [
        "format",
        "version",
        "meta",
        "markers",
        "tracks",
    ]  # no recording: the server says that
    assert document["meta"]["description"] == "Two lines\nof text"
    assert [m["id"] for m in document["markers"]] == ["a", "b"]
    assert "end" not in document["markers"][0] and document["markers"][1]["end"] == 90.25
    assert [k["time"] for k in document["tracks"][1]["keys"]] == [0, 10]
    assert document["tracks"][2]["keys"] == [
        {"time": 1, "value": "artwork", "ease": "hold"}, {"time": 5, "value": "#1f7a6d,#59c9a5", "ease": "hold"},
    ]  # fmt: skip
    # once more changes nothing
    assert documents.check(document).document == document


def test_a_name_when_there_is_none() -> None:
    bare = {"format": documents.FORMAT, "version": 1}
    assert documents.check(bare, name="Song").document == {
        **bare, "meta": {"name": "Song", "description": "", "author": "", "license": ""}, "markers": [], "tracks": [],
    }  # fmt: skip
    assert documents.check(bare).name == "Untitled"
    assert documents.empty("x" * 300)["meta"]["name"] == "x" * 100


def test_unknown_keys_are_dropped_with_a_note() -> None:
    given = timeline(lyrics=["la la la"], audio="UklGRg==")
    given["markers"][0]["html"] = "<b>x</b>"
    given["tracks"][0]["keys"][0]["code"] = "alert(1)"
    found = documents.check(given)
    text = json.dumps(found.document)
    assert "la la" not in text and "html" not in text and "alert" not in text and "UklG" not in text
    assert {n.path for n in found.notes} == {"lyrics", "audio", "markers.0.html", "tracks.0.keys.0.code"}
    assert all(n.code == "dropped" for n in found.notes)


def test_two_keys_at_the_same_time_the_later_one_counts() -> None:
    keys = [{"time": 1, "value": 1}, {"time": 1.0000001, "value": 2}, {"time": 0, "value": 3}]
    found = documents.check(timeline(tracks=[{"id": "t", "target": "scene.speed", "keys": keys}]))
    assert [(k["time"], k["value"]) for k in found.document["tracks"][0]["keys"]] == [(0, 3), (1, 2)]


@pytest.mark.parametrize(("path", "value", "where"), [
    (("format",), "sonara.visualizer.preset", "document.format"),
    (("version",), 2, "document.version"),
    (("version",), True, "document.version"),
    (("version",), None, "document.version"),
    (("meta",), [], "document.meta"),
    (("meta", "name"), 7, "document.meta.name"),
    (("meta", "name"), "x" * 101, "document.meta.name"),
    (("markers",), {}, "document.markers"),
    (("markers", 0), "now", "document.markers.0"),
    (("markers", 0, "id"), "A B", "document.markers.0.id"),
    (("markers", 0, "id"), "a", "document.markers"),
    (("markers", 0, "time"), -1, "document.markers.0.time"),
    (("markers", 0, "time"), 86_401, "document.markers.0.time"),
    (("markers", 0, "time"), "12", "document.markers.0.time"),
    (("markers", 0, "time"), True, "document.markers.0.time"),
    (("markers", 0, "time"), float("nan"), "document.markers.0.time"),
    (("markers", 0, "time"), 10**400, "document.markers.0.time"),
    (("markers", 0, "end"), 59, "document.markers.0.end"),
    (("markers", 0, "kind"), "climax", "document.markers.0.kind"),
    (("markers", 0, "label"), "x" * 61, "document.markers.0.label"),
    (("markers", 0, "basis"), "ai", "document.markers.0.basis"),
    (("tracks", 0, "target"), "layers.sky.params", "document.tracks.0.target"),
    (("tracks", 0, "target"), "layers.__proto__.opacity", "document.tracks.0.target"),
    (("tracks", 0, "target"), "layers.sky.params.x; DROP TABLE", "document.tracks.0.target"),
    (("tracks", 0, "target"), "effects.\u0663.amount", "document.tracks.0.target"),
    (("tracks", 0, "target"), None, "document.tracks.0.target"),
    (("tracks", 0, "enabled"), "yes", "document.tracks.0.enabled"),
    (("tracks", 0, "keys", 0, "value"), "https://example.org/x.json", "document.tracks.0.keys.0.value"),
    (("tracks", 0, "keys", 0, "value"), 3, "document.tracks.0.keys.0.value"),
    (("tracks", 0, "keys", 0, "ease"), "bounce", "document.tracks.0.keys.0.ease"),
    (("tracks", 1, "keys", 0, "value"), "fast", "document.tracks.1.keys.0.value"),
    (("tracks", 1, "keys", 0, "value"), 10_001, "document.tracks.1.keys.0.value"),
    (("tracks", 2, "keys", 0, "value"), "#1f7a6d", "document.tracks.2.keys.0.value"),
    (("tracks", 2, "keys", 0, "value"), "#12345g,#000000", "document.tracks.2.keys.0.value"),
    (("tracks", 2, "keys", 0, "value"), ",".join(["#000000"] * 7), "document.tracks.2.keys.0.value"),
])  # fmt: skip
def test_what_is_refused_says_where(path: tuple[Any, ...], value: Any, where: str) -> None:
    document = deepcopy(timeline())
    place: Any = document
    for step in path[:-1]:
        place = place[step]
    place[path[-1]] = value
    assert where in refused(document)


@pytest.mark.parametrize("document", [None, [], "text", 7, {}, {"format": documents.FORMAT}])
def test_what_is_no_timeline(document: Any) -> None:
    assert refused(document)


def test_how_many_of_each() -> None:
    markers = [{"id": f"m{n}", "time": n} for n in range(LIMITS["markers"] + 1)]
    assert "document.markers" in refused(timeline(markers=markers))
    assert len(documents.check(timeline(markers=markers[1:])).document["markers"]) == LIMITS["markers"]
    tracks = [
        {"id": f"t{n}", "target": "scene.speed", "keys": []} for n in range(LIMITS["timeline_tracks"] + 1)
    ]
    assert "document.tracks" in refused(timeline(tracks=tracks))
    # keys are counted over all tracks
    half = LIMITS["timeline_keys"] // 2
    keys = [{"time": n, "value": 1} for n in range(half + 1)]
    both = [{"id": f"t{n}", "target": "scene.speed", "keys": keys} for n in range(2)]
    assert "document.tracks.1.keys" in refused(timeline(tracks=both))
    both[1]["keys"] = keys[:-2]
    assert documents.check(timeline(tracks=both))


def test_how_large_it_may_be() -> None:
    """Counted in bytes of what is stored: the longest labels and lists of colors together are too much."""
    emoji = "\U0001f3b5" * 60
    markers = [
        {"id": f"m{n:0>39}", "time": 80_000.125 + n, "end": 86_000.125, "label": emoji}
        for n in range(LIMITS["markers"])
    ]
    keys = [
        {"time": 40_000.125 + n, "value": ",".join(["#1f7a6d"] * 6), "ease": "smoothstep"}
        for n in range(LIMITS["timeline_keys"])
    ]
    tracks = [{"id": "a", "target": "palette", "keys": keys}]
    said = refused(timeline(markers=markers, tracks=tracks))
    assert "too large" in said["document"][0]
    assert documents.check(timeline(markers=markers[:20], tracks=tracks))


def test_labels_are_words_only() -> None:
    found = documents.check(timeline(markers=[{"id": "a", "time": 0, "label": "<img src=x>\u202eevil"}]))
    label = found.document["markers"][0]["label"]
    assert "\u202e" not in label and "<img" not in label
    assert refused(timeline(markers=[{"id": "a", "time": 0, "label": "x\x00"}])) == {
        "document": ["has a character that can't be stored"]
    }


def test_the_names_are_the_engines() -> None:
    """Marker kinds, curves and targets are written in the engine too; both have to know the same ones."""
    source = (SCENE / "timeline.ts").read_text(encoding="utf-8")
    kinds = source[source.index("MARKER_KINDS") : source.index("] as const", source.index("MARKER_KINDS"))]
    assert tuple(re.findall(r'id: "([a-z]+)"', kinds)) == documents.MARKERS
    eases = source[source.index("TIMELINE_EASES") : source.index("] as const")]
    assert tuple(re.findall(r'"([a-z]+)"', eases)) == documents.EASES
    choices = re.search(r"CHOICE_TARGETS[^=]*= \[([^\]]+)\]", source)
    assert choices is not None and tuple(re.findall(r'"([a-z]+)"', choices.group(1))) == documents.CHOICES


# --- which recording --------------------------------------------------------------------------------------------------------


def test_what_a_file_says_about_its_recording() -> None:
    said = documents.claimed({"recording": {
        "title": "  Song \n (Live) ", "artist": "Band", "duration": 200.5, "isrc": "us-rc1-76-07839",
        "mbid": "B1A9C0E9-D987-4042-AE91-78D6A3267D69", "sha256": "AB" * 32}})  # fmt: skip
    assert said == documents.Claimed("Song (Live)", "Band", 200_500, "USRC17607839",
                                     "b1a9c0e9-d987-4042-ae91-78d6a3267d69", "ab" * 32)  # fmt: skip
    assert not said.nothing


@pytest.mark.parametrize("recording", [
    None, [], "x", {}, {"title": 7, "artist": None, "duration": "3:20", "isrc": "nope", "mbid": 5, "sha256": "xyz"},
    {"duration": float("nan")}, {"duration": -1}, {"duration": True}, {"duration": float("inf")}, {"duration": 10**400},
])  # fmt: skip
def test_nonsense_about_the_recording_is_nothing(recording: Any) -> None:
    said = documents.claimed({"recording": recording})
    assert said == documents.Claimed() and said.nothing


# --- what is in it ------------------------------------------------------------------------------------------------------------


def _moves(
    target: str, times: list[float], values: list[Any], ease: str = "hold", **more: Any
) -> dict[str, Any]:
    keys = [{"time": t, "value": x, "ease": ease} for t, x in zip(times, values, strict=True)]
    return documents.check(timeline(tracks=[{"id": "t", "target": target, "keys": keys, **more}])).document


def test_how_much_it_flashes() -> None:
    fast = [n * 0.1 for n in range(20)]
    blink = [n % 2 for n in range(20)]
    assert documents.flashing(_moves("layers.a.visible", fast, blink)) == "strong"
    assert documents.flashing(_moves("layers.a.opacity", fast, blink, ease="linear")) == "strong"
    assert documents.flashing(_moves("layers.a.visible", fast, blink, enabled=False)) == "none"
    assert documents.flashing(_moves("camera.zoom", fast, blink)) == "none"
    assert documents.flashing(_moves("layers.a.transform.x", fast, blink)) == "none"
    assert documents.flashing(_moves("layers.a.opacity", fast, [1] * 20)) == "none"
    slow = [float(n) for n in range(20)]
    assert documents.flashing(_moves("layers.a.visible", slow, blink)) == "none"
    assert documents.flashing(_moves("layers.a.visible", [0, 0.3, 0.6, 0.9], [0, 1, 0, 1])) == "mild"
    assert documents.flashing(documents.check(timeline()).document) == "none"


def test_its_presets() -> None:
    other = "preset:01a29a3b-f49d-701a-b4bf-7293c7cf0539"
    keys = [{"time": 9, "value": PRESET}, {"time": 1, "value": other}, {"time": 5, "value": PRESET}]
    document = documents.check(timeline(tracks=[
        {"id": "a", "target": "preset", "keys": keys}, {"id": "b", "target": "scene.speed", "keys": [{"time": 0, "value": 1}]},
    ])).document  # fmt: skip
    assert documents.preset_refs(document) == [other, PRESET]
    without = documents.without_presets(document, [other])
    assert documents.preset_refs(without) == [PRESET]
    assert without["tracks"][1] == document["tracks"][1]
    assert documents.preset_refs(document) == [other, PRESET]
