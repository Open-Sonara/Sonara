"""What is said over ``/ws/visualizer``: names, close codes, limits, and reading what comes in. Everything a client sends goes
through here; what isn't described is left out, and nothing here needs the database (a document is checked by its caller).

Frames are relayed as the player's page encoded them (``web/src/lib/visualizer/analysis/codec.ts``): bytes as base64,
checked for length and alphabet, only decoded where the server itself wants the numbers (lights).
"""

from __future__ import annotations

import base64
import json
import re
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sonara.core.text import storable
from sonara.services.visualizer import refs

VERSION = 1
PATH = "/ws/visualizer"
SOURCE, DISPLAY, OVERLAY, READER, TAP = "source", "display", "overlay", "reader", "tap"
ROLES = (SOURCE, DISPLAY, OVERLAY, READER)
FOLLOWERS = (DISPLAY, OVERLAY, READER)

# --- streams --------------------------------------------------------------------------------------------------------------

FRAME_STREAMS = frozenset({"levels", "bands", "waveform"})  # what makes a receiver get frames
ANALYSIS_STREAMS = FRAME_STREAMS | {"beats"}
STREAMS = ANALYSIS_STREAMS | {"state", "preset", "palette", "performance"}
DEFAULT_STREAMS = STREAMS - {"waveform"}
# An overlay draws a preset of its own, and a waveform is the recording itself in small pieces
OVERLAY_STREAMS = STREAMS - {"waveform", "preset"}
BEATS_HZ = 20  # how often a player is asked for frames when somebody only wants beats: more would be late

# --- sizes and times ------------------------------------------------------------------------------------------------------

MAX_HZ = 30
MAX_MESSAGE = 8 * 1024  # characters
MAX_DOCUMENT_MESSAGE = 64 * 1024
MAX_PER_ROLE = 5
MAX_NAME = 60
MIN_BYTES_PER_S, DEFAULT_BYTES_PER_S, MAX_BYTES_PER_S = 1024, 64 * 1024, 256 * 1024
HELLO_S = 5.0
PING_S = 20
RECHECK_S = 60.0
SEND_S = 20.0  # a message that isn't taken for this long: nobody is there
TTL_S = 60  # of a player and of a receiver in Redis, refreshed every BEAT_S
BEAT_S = 20.0
STALE_S = 1.5  # an older frame says nothing about now
CLOCK_MS = 30_000  # a player's clock that is off by more than this isn't believed
DAY_S = 7 * 24 * 3600

# --- how a connection ends ------------------------------------------------------------------------------------------------

BAD_HELLO, UNAUTHENTICATED, FORBIDDEN, UNKNOWN_DEVICE, NO_HELLO = 4400, 4401, 4403, 4404, 4408
REPLACED, CUT_OFF, OFF, TOO_MANY, FLOOD = 4409, 4410, 4423, 4429, 1008

BASES = ("measured", "estimated", "stored", "simulated", "none")
MODES = ("off", "view", "immersive", "ambient")
OPEN_MODES = MODES[1:]
# why a player's picture isn't live
REASONS = ("embed", "device", "elsewhere", "ios", "no_web_audio", "not_started", "silent", "failed", "other")
CAUSES = ("person", "rule", "rotation", "flow", "theme", "timeline", "fallback")
BACKENDS = ("webgl2", "canvas2d", "lite")
PROFILES = ("battery", "minimal", "low", "balanced", "high", "ultra", "custom")
REPORTS = ("started", "ended", "preset", "fallback", "slow", "error", "context_lost")
CODE = re.compile(r"^[a-z0-9_]{1,40}$")
PALETTE_SOURCES = ("preset", "artwork", "playlist", "theme", "custom", "genre", "time", "procedural")

LEVEL_KEYS = ("bass", "mid", "treble", "energy", "rms", "peak", "flux", "centroid", "width", "balance", "lift",
              "loudness")  # fmt: skip
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_CONTROL = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_BASE64 = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
_BYTES = {"lv": 12, "bd": 32, "wf": 256}
_STREAM_OF = {"lv": "levels", "bd": "bands", "wf": "waveform"}


class Unreadable(ValueError):
    """What came in isn't a message: ``str()`` says why, without repeating it."""


def now_ms() -> int:
    """The server's clock as messages carry it."""
    return time.time_ns() // 1_000_000


# --- small pieces ---------------------------------------------------------------------------------------------------------


def number(value: Any, low: float, high: float) -> float | None:
    """``value`` when it's a finite number in this range, else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if low <= value <= high else None  # NaN isn't in any range


def one_of(value: Any, known: Iterable[str], default: str) -> str:
    return value if isinstance(value, str) and value in known else default


def ident(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def label(value: Any) -> str | None:
    """A name somebody gave a screen or a program: one line, not too long. None for none."""
    if not isinstance(value, str):
        return None
    try:
        text = " ".join(storable(value[: MAX_NAME * 4]).split())
    except ValueError:
        return None
    text = "".join(c for c in text if c.isprintable())
    return text[:MAX_NAME].strip() or None


def streams(value: Any) -> frozenset[str] | None:
    """The streams somebody asks for; None when they don't say. Unknown names are left out."""
    if value is None:
        return None
    if not isinstance(value, list | tuple | set | frozenset):
        raise Unreadable("streams: a list of names")
    return frozenset(s for s in list(value)[:20] if isinstance(s, str) and s in STREAMS)


def preset_ref(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return str(refs.parse(value))
    except ValueError:
        return None


def message_of(text: str) -> dict[str, Any]:
    """The JSON object of a message. Unreadable when it's something else or too large."""
    if len(text) > MAX_DOCUMENT_MESSAGE:
        raise Unreadable("too_large")
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        raise Unreadable("bad_message") from None
    if not isinstance(value, dict):
        raise Unreadable("bad_message")
    if len(text) > MAX_MESSAGE and not (value.get("type") == "preset" and "document" in value):
        raise Unreadable("too_large")
    return value


def dumps(message: dict[str, Any]) -> str:
    return json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


# --- hello ----------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Hello:
    role: str
    id: uuid.UUID
    device_id: uuid.UUID | None = None  # a player's own
    session: uuid.UUID | None = None  # whom a receiver follows; None: whatever plays
    streams: frozenset[str] | None = None
    hz: float = MAX_HZ
    max_bytes_per_s: int = DEFAULT_BYTES_PER_S
    name: str | None = None
    client: str = "web"
    token: str | None = field(default=None, repr=False)  # an overlay's
    key: str | None = field(default=None, repr=False)  # a program's
    user_id: uuid.UUID | None = None  # whom a module follows


def hello(raw: dict[str, Any]) -> Hello:
    """The first message. Unreadable when it isn't one."""
    role = raw.get("role")
    if raw.get("type") != "hello" or role not in ROLES:
        raise Unreadable("The first message has to be a hello with a role.")
    if raw.get("version") != VERSION:
        raise Unreadable(f"This server speaks version {VERSION}.")
    given = raw.get("id")
    own = ident(given)
    if given is not None and own is None:
        raise Unreadable("id: a UUID")
    session = ident(raw.get("session"))
    if raw.get("session") is not None and session is None:
        raise Unreadable("session: the id of a device")
    out = Hello(role=role, id=own or uuid.uuid4(), session=session, streams=streams(raw.get("streams")))
    out.hz, out.max_bytes_per_s = pace(raw)
    out.name = label(raw.get("name"))
    out.client = one_of(raw.get("client", "web"), ("web", "desktop", "module"), "other")
    if role == SOURCE:
        out.device_id = ident(raw.get("device_id"))
        if out.device_id is None:
            raise Unreadable("device_id: the id of your device")
    for name in ("token", "key"):
        value = raw.get(name)
        if isinstance(value, str) and 0 < len(value) <= 200:
            setattr(out, name, value)
    out.user_id = ident(raw.get("user_id"))
    if raw.get("user_id") is not None and out.user_id is None:
        raise Unreadable("user_id: the id of a person")
    return out


def pace(raw: dict[str, Any], hz: float = MAX_HZ, most: int = DEFAULT_BYTES_PER_S) -> tuple[float, int]:
    """How often and how much somebody wants, with what they had before for what they don't say."""
    asked = number(raw.get("hz"), 0, 1000)
    budget = number(raw.get("max_bytes_per_s"), 0, 1 << 40)
    return (
        hz if asked is None else max(1.0, min(float(MAX_HZ), asked)),
        most if budget is None else int(max(MIN_BYTES_PER_S, min(MAX_BYTES_PER_S, budget))),
    )


# --- what a player says ---------------------------------------------------------------------------------------------------


def _at(value: Any, now: int) -> int:
    """When something was, by the player's idea of our clock; our own when that can't be."""
    said = number(value, 0, 1e15)
    return int(said) if said is not None and abs(said - now) <= CLOCK_MS else now


def state(raw: Any, now: int | None = None) -> dict[str, Any]:
    """What a player plays, only what is described."""
    now = now_ms() if now is None else now
    if not isinstance(raw, dict):
        raise Unreadable("state: an object")
    track = raw.get("track_id")
    track_id = ident(track)
    if track is not None and track_id is None:
        raise Unreadable("track_id: the id of a track")
    basis = one_of(raw.get("basis"), BASES, "none")
    return {
        "track_id": str(track_id) if track_id else None,
        "position": round(number(raw.get("position"), 0, DAY_S) or 0.0, 3),
        "duration": round(number(raw.get("duration"), 0, DAY_S) or 0.0, 3),
        "playing": raw.get("playing") is True,
        "rate": number(raw.get("rate"), 0.1, 10) or 1,
        "at": _at(raw.get("at"), now),
        "basis": basis,
        "reason": None if basis == "measured" else one_of(raw.get("reason"), REASONS, "") or None,
        "mode": one_of(raw.get("mode"), MODES, "off"),
    }


def from_connect(raw: dict[str, Any], at: int, duration: float) -> dict[str, Any]:
    """The same from what a player told Sonara Connect: it knows neither the speed nor the picture."""
    return {
        "track_id": raw.get("track_id"),
        "position": round((number(raw.get("position_ms"), 0, DAY_S * 1000) or 0) / 1000, 3),
        "duration": round(duration, 3),
        "playing": raw.get("playing") is True,
        "rate": 1,
        "at": at,
        "basis": "none",
        "reason": "elsewhere",
        "mode": "off",
    }


def position_at(value: dict[str, Any], now: int) -> float:
    """Where a state is by now: played on at its speed, never beyond the end."""
    position = float(value["position"])
    if value["playing"]:
        position += max(0, now - value["at"]) / 1000 * value["rate"]
    return min(position, value["duration"]) if value["duration"] else position


def controls(raw: Any) -> dict[str, Any]:
    """Values of a preset's controls: numbers, switches and short words. Who draws checks them against the preset."""
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    for key, value in list(raw.items())[:40]:
        if not isinstance(key, str) or not _CONTROL.fullmatch(key):
            continue
        fits = isinstance(value, bool) or number(value, -1e9, 1e9) is not None
        if fits or (isinstance(value, str) and re.fullmatch(r"[\w#:.,-]{1,100}", value)):
            out[key] = value
    return out


def palette(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise Unreadable("palette: an object")
    colors = raw.get("colors")
    if not isinstance(colors, list) or not all(isinstance(c, str) and _HEX.fullmatch(c) for c in colors[:6]):
        raise Unreadable("colors: up to six, as #rrggbb")
    return {
        "colors": [c.lower() for c in colors[:6]],
        "source": one_of(raw.get("source"), PALETTE_SOURCES, "preset"),
    }


def performance(raw: dict[str, Any]) -> dict[str, Any]:
    """How the picture runs on a player (``visualizer.performance.updated``): numbers and codes only."""
    fps = number(raw.get("fps"), 0, 240)
    frame_ms = number(raw.get("frame_ms"), 0, 1000)
    scale = number(raw.get("scale"), 0.05, 4)
    return {
        "fps": None if fps is None else round(fps),
        "frame_ms": None if frame_ms is None else round(frame_ms, 1),
        "backend": one_of(raw.get("backend"), BACKENDS, "") or None,
        "profile": one_of(raw.get("profile"), PROFILES, "") or None,
        "scale": None if scale is None else round(scale, 2),
        "reduced": raw.get("reduced") is True,
    }


def companions(raw: Any) -> list[dict[str, Any]]:
    """Displays in the player's own browser."""
    out: dict[str, dict[str, Any]] = {}
    for item in raw[:MAX_PER_ROLE] if isinstance(raw, list) else []:
        found = ident(item.get("id")) if isinstance(item, dict) else None
        if found is not None:
            out[str(found)] = {"id": str(found), "name": label(item.get("name"))}
    return list(out.values())


def report(raw: dict[str, Any]) -> dict[str, Any]:
    """What became of the picture, in codes (``REPORTS``)."""
    kind = raw.get("event")
    if kind not in REPORTS:
        raise Unreadable(f"event: one of {', '.join(REPORTS)}")
    code = raw.get("code")
    seconds = number(raw.get("seconds"), 0, DAY_S)
    return {
        "event": kind,
        "preset_ref": preset_ref(raw.get("preset_ref")),
        "previous_preset_ref": preset_ref(raw.get("previous_preset_ref")),
        "mode": one_of(raw.get("mode"), OPEN_MODES, "view"),
        "backend": one_of(raw.get("backend"), BACKENDS, "") or None,
        "cause": one_of(raw.get("cause"), CAUSES, "person"),
        "code": code if isinstance(code, str) and CODE.fullmatch(code) else None,
        "seconds": None if seconds is None else int(seconds),
    }


# --- frames ---------------------------------------------------------------------------------------------------------------


class Frame:
    """One moment of the sound, as the player's page encoded it. Shared by everybody who gets it and never changed, so its
    text is made once per choice of streams."""

    __slots__ = ("_texts", "at", "basis", "bt", "data", "heard", "n", "p", "playing")

    def __init__(self, n: int, p: float, playing: bool, basis: str, at: int, data: dict[str, str],
                 bt: list[int] | None, heard: float) -> None:  # fmt: skip
        self.n, self.p, self.playing, self.basis, self.at = n, p, playing, basis, at
        self.data, self.bt, self.heard = data, bt, heard
        self._texts: dict[frozenset[str], str] = {}

    def message(self, wanted: frozenset[str]) -> dict[str, Any]:
        out: dict[str, Any] = {"type": "frame", "n": self.n, "at": self.at, "p": self.p,
                               "playing": self.playing, "basis": self.basis}  # fmt: skip
        out.update({key: text for key, text in self.data.items() if _STREAM_OF[key] in wanted})
        if self.bt is not None and "beats" in wanted:
            out["bt"] = self.bt
        return out

    def text(self, wanted: frozenset[str]) -> str:
        known = self._texts.get(wanted)
        if known is None:
            known = self._texts[wanted] = dumps(self.message(wanted))
        return known

    def beat(self) -> dict[str, Any]:
        """For who only wants beats: one happened."""
        _, _, bpm, confidence, _ = self.bt or [0, 0, 0, 0, 0]
        return {"type": "beat", "p": self.p, "at": self.at, "bpm": bpm / 10 if bpm else None,
                "confidence": round(confidence / 255, 2), "estimated": True}  # fmt: skip

    @property
    def levels(self) -> dict[str, float | None] | None:
        """The numbers in ``lv``: 0 to 1, balance and lift -1 to 1, loudness in LUFS or None."""
        raw = _bytes(self.data.get("lv"))
        if raw is None:
            return None
        out: dict[str, float | None] = {k: b / 255 for k, b in zip(LEVEL_KEYS, raw, strict=True)}
        for key, b in (("balance", raw[9]), ("lift", raw[10])):
            out[key] = max(-1.0, min(1.0, (b - 128) / 127))
        out["loudness"] = raw[11] / 255 * 70 - 70 if raw[11] else None
        return out

    @property
    def bands(self) -> tuple[float, ...] | None:
        raw = _bytes(self.data.get("bd"))
        return None if raw is None else tuple(b / 255 for b in raw)


def _bytes(text: str | None) -> bytes | None:
    return base64.b64decode(text) if text else None


def _encoded(value: Any, size: int) -> str | None:
    """Base64 of exactly ``size`` bytes, not decoded."""
    if not isinstance(value, str) or len(value) != (size + 2) // 3 * 4 or not _BASE64.fullmatch(value):
        return None
    padding = -size % 3
    return value if value.endswith("=" * padding) and value[-padding - 1] != "=" else None


def frame(raw: dict[str, Any], wanted: frozenset[str], now: int | None = None, *,
          heard: float | None = None) -> Frame | None:  # fmt: skip
    """A frame with only the streams somebody wants. None when it isn't one."""
    n, p = number(raw.get("n"), 0, 2**53), number(raw.get("p"), 0, DAY_S)
    if n is None or p is None:
        return None
    data: dict[str, str] = {}
    for key, size in _BYTES.items():
        if raw.get(key) is not None and _STREAM_OF[key] in wanted:
            text = _encoded(raw[key], size)
            if text is None:
                return None
            data[key] = text
    bt = None
    if raw.get("bt") is not None and "beats" in wanted:
        values = raw["bt"]
        most = (2**53, 2**53, 4000, 255, 255)
        if not isinstance(values, list) or len(values) != len(most):
            return None
        numbers = [number(v, 0, high) for v, high in zip(values, most, strict=True)]
        if any(v is None for v in numbers):
            return None
        bt = [int(v) for v in numbers if v is not None]
    return Frame(int(n), round(p, 3), raw.get("playing") is True, one_of(raw.get("basis"), BASES, "none"),
                 _at(raw.get("at"), now_ms() if now is None else now), data, bt,
                 time.monotonic() if heard is None else heard)  # fmt: skip
