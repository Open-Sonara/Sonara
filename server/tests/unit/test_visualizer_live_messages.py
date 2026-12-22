"""Reading what comes in over ``/ws/visualizer`` (Phase 44): only what is described gets through, whatever somebody sends."""

from __future__ import annotations

import json
import math
import random
import uuid
from typing import Any

import pytest

from sonara.services.visualizer.live import messages as m
from tests.visualizer_live_helpers import encoded

NOW = 1_800_000_000_000
ALL = m.ANALYSIS_STREAMS

ODD: list[Any] = [None, True, False, 0, -1, 1.5, 1e308, "", "x", "\x00", "\ud800", "9" * 500, [], [[]], {}, {"a": 1},
                  ["a"] * 1000, float("nan"), float("inf"), 10**400]  # fmt: skip


def _hello(**more: Any) -> dict[str, Any]:
    return {"type": "hello", "version": 1, "role": "display", **more}


# --- hello ----------------------------------------------------------------------------------------------------------------


def test_what_a_hello_becomes() -> None:
    session = uuid.uuid4()
    out = m.hello(_hello(id=str(session), session=str(session), name="  TV\n in the\thall  ", streams=["state", "nonsense"],
                         hz=500, max_bytes_per_s=5))  # fmt: skip
    assert out.id == out.session == session and out.name == "TV in the hall"
    assert out.streams == {"state"} and out.hz == 30 and out.max_bytes_per_s == 1024
    plain = m.hello(_hello())
    assert plain.streams is None and plain.hz == 30 and plain.client == "web" and plain.session is None
    assert m.hello(_hello(client="curl")).client == "other"


def test_a_secret_isnt_repeated() -> None:
    out = m.hello(_hello(role="overlay", token="viz_secret", key="snr_secret"))
    assert out.token == "viz_secret" and "secret" not in repr(out)


@pytest.mark.parametrize("key", ["id", "session", "streams", "hz", "max_bytes_per_s", "name", "client", "token", "key",
                                 "user_id", "device_id", "role", "version", "type"])  # fmt: skip
def test_odd_values_in_a_hello(key: str) -> None:
    for value in ODD:
        try:
            out = m.hello({**_hello(), key: value})
        except m.Unreadable:
            continue
        assert 1 <= out.hz <= 30 and 1024 <= out.max_bytes_per_s <= m.MAX_BYTES_PER_S
        assert out.name is None or 0 < len(out.name) <= m.MAX_NAME
        assert out.streams is None or out.streams <= m.STREAMS


def test_names_are_one_short_line() -> None:
    assert m.label("a" * 500) == "a" * 60
    assert m.label("Kitchen\u202e\u0007 TV") == "Kitchen TV"
    for value in (None, 3, "", "   ", "\n\n", "\u200b"):
        assert m.label(value) is None
    assert m.label("<b>Bold</b>") == "<b>Bold</b>"  # text: who shows it writes it as text


# --- messages -------------------------------------------------------------------------------------------------------------


def test_what_isnt_a_message() -> None:
    for text, why in (("", "bad_message"), ("[]", "bad_message"), ("nope", "bad_message"), ("[" * 60_000, "bad_message"),
                      (json.dumps({"type": "state", "x": "y" * 9000}), "too_large"), ("x" * 70_000, "too_large"),
                      (json.dumps({"type": "preset", "x": "y" * 9000}), "too_large")):  # fmt: skip
        with pytest.raises(m.Unreadable, match=why):
            m.message_of(text)
    large = {"type": "preset", "document": {"x": "y" * 20_000}}
    assert m.message_of(json.dumps(large)) == large


def test_a_state_holds_only_what_is_described() -> None:
    track = str(uuid.uuid4())
    out = m.state({"track_id": track, "position": 12.34567, "duration": 200, "playing": True, "rate": 1.5, "at": NOW - 40,
                   "basis": "measured", "reason": "silent", "mode": "view", "title": "secret"}, NOW)  # fmt: skip
    assert out == {"track_id": track, "position": 12.346, "duration": 200, "playing": True, "rate": 1.5, "at": NOW - 40,
                   "basis": "measured", "reason": None, "mode": "view"}  # fmt: skip
    assert m.position_at(out, NOW + 960) == pytest.approx(13.846)
    assert m.position_at({**out, "playing": False}, NOW + 5000) == 12.346
    assert m.position_at(out, NOW + 10**7) == 200  # never past the end
    assert m.state({"at": NOW - 10**6}, NOW)["at"] == NOW  # a clock that can't be right
    # the engine's words for a picture that isn't live travel as they are, others are dropped
    for reason in (
        "embed",
        "device",
        "elsewhere",
        "ios",
        "no_web_audio",
        "not_started",
        "silent",
        "failed",
        "other",
    ):
        assert m.state({"basis": "estimated", "reason": reason}, NOW)["reason"] == reason
    assert m.state({"basis": "estimated", "reason": "<b>"}, NOW)["reason"] is None


def test_odd_values_in_a_state() -> None:
    for key in ("track_id", "position", "duration", "playing", "rate", "at", "basis", "reason", "mode"):
        for value in ODD:
            try:
                out = m.state({key: value}, NOW)
            except m.Unreadable:
                assert key == "track_id"
                continue
            assert (
                math.isfinite(m.position_at(out, NOW)) and out["basis"] in m.BASES and out["mode"] in m.MODES
            )
            assert abs(out["at"] - NOW) <= m.CLOCK_MS and out["rate"] > 0
            json.loads(m.dumps(out))


def test_controls_palettes_and_references() -> None:
    values = {"amount": 0.5, "on": True, "look": "soft", "color": "#aabbcc", "<b>": 1, "a b": 2, "long": "x" * 500,
              "code": "url(javascript:1)", "deep": {"x": 1}, "nan": float("nan"), "big": 1e12}  # fmt: skip
    assert m.controls(values) == {"amount": 0.5, "on": True, "look": "soft", "color": "#aabbcc"}
    assert len(m.controls({f"c{n}": n for n in range(500)})) == 40
    assert m.controls("no") == {}
    assert m.palette({"colors": ["#AABBCC"] * 9, "source": "moon"}) == {
        "colors": ["#aabbcc"] * 6,
        "source": "preset",
    }
    for bad in (None, [], {"colors": "red"}, {"colors": ["red"]}, {"colors": [7]}, {"colors": ["#fff"]}):
        with pytest.raises(m.Unreadable):
            m.palette(bad)
    assert m.preset_ref("builtin:aurora") == "builtin:aurora"
    for value in ("https://example.com", "builtin:../x", "preset:1", 7, "<b>", None):
        assert m.preset_ref(value) is None


def test_performance_is_numbers_and_codes() -> None:
    said = {
        "fps": 58.6,
        "frame_ms": 4.236,
        "backend": "webgl2",
        "profile": "balanced",
        "scale": 0.754,
        "reduced": True,
    }
    assert m.performance(said) == {"fps": 59, "frame_ms": 4.2, "backend": "webgl2", "profile": "balanced", "scale": 0.75,
                                   "reduced": True}  # fmt: skip
    odd = {"fps": 9999, "frame_ms": float("nan"), "backend": "<b>", "profile": "turbo", "scale": "2", "reduced": "yes",
           "name": "Living room"}  # fmt: skip
    assert m.performance(odd) == {"fps": None, "frame_ms": None, "backend": None, "profile": None, "scale": None,
                                  "reduced": False}  # fmt: skip
    assert "performance" in m.DEFAULT_STREAMS and "performance" in m.OVERLAY_STREAMS


def test_companions() -> None:
    one = str(uuid.uuid4())
    assert m.companions([{"id": one, "name": "A"}, {"id": one, "name": "B"}, {"id": "x"}, 7]) == [
        {"id": one, "name": "B"}
    ]
    assert len(m.companions([{"id": str(uuid.uuid4())} for _ in range(50)])) == m.MAX_PER_ROLE
    assert m.companions("all") == []


def test_reports_are_codes() -> None:
    out = m.report({"event": "error", "code": "shader_compile", "message": "0:12: error", "preset_ref": "builtin:aurora",
                    "backend": "webgl2", "seconds": 12.7})  # fmt: skip
    assert out == {"event": "error", "preset_ref": "builtin:aurora", "previous_preset_ref": None, "mode": "view",
                   "backend": "webgl2", "cause": "person", "code": "shader_compile", "seconds": 12}  # fmt: skip
    for code in ("Line 3: void main()", "x" * 41, 7, ""):
        assert m.report({"event": "error", "code": code})["code"] is None
    for event in (None, "", "boom", ["started"], {"a": 1}):
        with pytest.raises(m.Unreadable):
            m.report({"event": event})


# --- frames ---------------------------------------------------------------------------------------------------------------


def _frame(**more: Any) -> dict[str, Any]:
    return {"type": "frame", "n": 1, "p": 3.2, "playing": True, "basis": "measured", "at": NOW, **more}


def test_a_frame_goes_through_as_it_came() -> None:
    raw = _frame(
        **encoded(bass=0.5, balance=-0.5, loudness=-14, beats=9, onsets=11, bpm=128.4, waveform=True),
        extra="x",
    )
    out = m.frame(raw, ALL, NOW)
    assert out is not None
    sent = json.loads(out.text(ALL))
    assert sent == {k: v for k, v in raw.items() if k != "extra"}
    assert set(json.loads(out.text(frozenset({"levels"})))) == {
        "type",
        "n",
        "at",
        "p",
        "playing",
        "basis",
        "lv",
    }
    levels = out.levels
    assert levels is not None and levels["bass"] == pytest.approx(0.5, abs=0.01)
    assert levels["balance"] == pytest.approx(-0.5, abs=0.01) and levels["loudness"] == pytest.approx(
        -14, abs=0.3
    )
    assert out.beat() == {
        "type": "beat",
        "p": 3.2,
        "at": NOW,
        "bpm": 128.4,
        "confidence": 0.8,
        "estimated": True,
    }
    # only what somebody wants is even looked at
    some = m.frame({**raw, "wf": "nonsense"}, frozenset({"levels"}), NOW)
    assert some is not None and set(some.data) == {"lv"} and some.bt is None


@pytest.mark.parametrize("bad", [
    {"n": -1}, {"n": "1"}, {"n": None}, {"p": -1}, {"p": float("nan")}, {"p": True}, {"lv": 7}, {"lv": "AAAA"}, {"lv": "A" * 17},
    {"lv": "!" * 16}, {"lv": "<script>alert(1)"}, {"bd": "A" * 43 + "\n"}, {"bd": "A" * 44}, {"wf": "x"},
    {"bt": [1, 2, 3]}, {"bt": [1, 2, 3, 4, 500]}, {"bt": [1, 2, 3, 4, "5"]}, {"bt": "beat"}, {"bt": [0, 0, -1, 0, 0]},
])  # fmt: skip
def test_what_isnt_a_frame(bad: dict[str, Any]) -> None:
    assert m.frame({**_frame(), **bad}, ALL, NOW) is None


def test_random_frames_never_break_it() -> None:
    dice = random.Random(44)
    keys = ["n", "p", "at", "playing", "basis", "lv", "bd", "wf", "bt"]
    good = _frame(**encoded(bass=1, waveform=True))
    for _ in range(3000):
        raw = dict(good)
        for key in dice.sample(keys, dice.randint(1, 4)):
            raw[key] = dice.choice(ODD)
        out = m.frame(raw, ALL, NOW)
        if out is not None:
            sent = json.loads(out.text(ALL))
            assert sent["basis"] in m.BASES and abs(sent["at"] - NOW) <= m.CLOCK_MS
            assert out.levels is None or len(out.levels) == 12
