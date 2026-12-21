"""Checking a timeline (``sonara.visualizer.timeline``, version 1) before the server keeps it: markers and keyframes at places
in one recording (Phase 44, spec §59.26 and §59.27).

Like presets (``documents``) it's data somebody else may have written. What has the wrong type, is out of its range or names
something no engine knows is refused with its path; keys this version doesn't know are dropped with a note. The words and
numbers are the engine's (``web/src/lib/visualizer/scene/{normalize,timeline}.ts``); how many of each comes from its catalog.

* **Times** are seconds of the recording, up to a day. Whether they lie within the song is the player's concern: the file behind
  a song can be replaced.
* **A track** moves one thing: ``preset``, ``palette`` or ``transition`` (its keys say which one), or a value a mapping could
  move too (``layers.<id>.params.<key>`` …). Whether that exists depends on the preset that runs then, so only the shape of the
  path is checked. Two keys at the same time: the later one in the list counts.
* **The recording** a document names isn't believed: what is stored with a timeline is what the server knows about the song
  (``recordings``). It's only read from files, to find the song again (:func:`claimed`).

No text of a song and no sound has a place in it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from sonara.core.errors import ValidationFailed
from sonara.core.text import storable
from sonara.services.collections import keys as identities
from sonara.services.visualizer import catalog as catalog_module
from sonara.services.visualizer import refs
from sonara.services.visualizer.documents import Note, Object, _Refused, _Walk

FORMAT, VERSION = "sonara.visualizer.timeline", 1
DAY = 86_400.0
MOST = 10_000.0  # a key's number, either way
CHOICES = ("preset", "palette", "transition")
EASES = ("linear", "hold", "ease", "square", "sqrt", "exp", "smoothstep")
MARKERS = ("intro", "verse", "chorus", "bridge", "breakdown", "instrumental", "outro", "energy", "drop", "quiet",
           "section", "custom")  # fmt: skip
BASES = ("person", "estimated")
TITLE = 300  # characters of a song's title or artist

_ID, _KEY, _PLACE = r"[a-z][a-z0-9_-]{0,39}", r"[a-z][a-z0-9_]{0,39}", r"[a-z_]{1,20}"
_TARGET = re.compile(
    rf"layers\.{_ID}\.(?:opacity|visible|params\.{_KEY}|transform\.{_PLACE}|effects\.[0-9]\.{_KEY})"
    rf"|effects\.[0-9]\.{_KEY}|camera\.{_PLACE}|palette\.shift|scene\.speed"
)
_HEX = re.compile(r"#[0-9a-f]{6}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_STILL = ("camera.", "scene.speed")  # moving the picture isn't flashing

__all__ = ["CHOICES", "EASES", "FORMAT", "MARKERS", "VERSION", "Checked", "Claimed", "check", "claimed", "empty", "flashing",
           "preset_refs", "without_presets"]  # fmt: skip


@dataclass(slots=True)
class Checked:
    """A document that may be stored (without ``recording``: that is the server's), and what was left out."""

    document: Object
    notes: list[Note]

    @property
    def name(self) -> str:
        return str(self.document["meta"]["name"])


@dataclass(frozen=True, slots=True)
class Claimed:
    """Which recording a file says it was made for."""

    title: str = ""
    artist: str = ""
    duration_ms: int | None = None
    isrc: str | None = None
    mbid: str | None = None
    sha256: str | None = None

    @property
    def nothing(self) -> bool:
        return not (self.title or self.isrc or self.mbid or self.sha256)


@dataclass(slots=True)
class _Reader(_Walk):
    left: int = 0  # keys that may still come

    def text_of(self, found: Object, key: str, at: str, most: int, *, lines: bool = False) -> str:
        return self.text(found.get(key), f"{at}.{key}", most, lines=lines)

    def about(self, raw: Any, name: str) -> Object:
        limits, found = self.catalog.limits, self.object({} if raw is None else raw, "meta", ("name", "description", "author", "license"))  # fmt: skip
        return {
            "name": self.text_of(found, "name", "meta", limits["name"]) or name,
            "description": self.text_of(found, "description", "meta", limits["description"], lines=True),
            "author": self.text_of(found, "author", "meta", limits["author"]),
            "license": self.text_of(found, "license", "meta", limits["license"]),
        }

    def marker(self, raw: Any, path: str) -> Object:
        found = self.object(raw, path, ("id", "time", "end", "kind", "label", "basis"))
        marker: Object = {
            "id": self.ident(found.get("id"), f"{path}.id"),
            "time": self.number(found.get("time"), f"{path}.time", 0, DAY),
            "kind": self.one_of(found.get("kind", "custom"), f"{path}.kind", MARKERS),
            "label": self.text_of(found, "label", path, self.catalog.limits["label"]),
            "basis": self.one_of(found.get("basis", "person"), f"{path}.basis", BASES),
        }
        if found.get("end") is not None:
            end = self.number(found["end"], f"{path}.end", 0, DAY)
            if end < marker["time"]:
                raise self.refuse(f"{path}.end", "is before its beginning")
            if end > marker["time"]:
                marker["end"] = end
        return marker

    def choice(self, target: str, raw: Any, path: str) -> str:
        """What a key of a ``preset``, ``palette`` or ``transition`` track names."""
        if not isinstance(raw, str):
            raise self.refuse(path, "has to be text")
        if target == "preset":
            try:
                return str(refs.parse(raw))
            except ValueError as exc:
                raise self.refuse(path, f"isn't a preset: {exc}") from exc
        if target == "transition":
            return self.one_of(raw, path, self.catalog.transitions, "a transition")
        if raw in self.catalog.palette_sources:
            return raw
        colors = raw.lower().split(",")
        if not 2 <= len(colors) <= 6 or not all(map(_HEX.fullmatch, colors)):
            raise self.refuse(path, "has to be where the colors come from (artwork, theme …), or 2 to 6 colors like #1f7a6d,#59c9a5")  # fmt: skip
        return ",".join(colors)

    def track(self, raw: Any, path: str) -> Object:
        found = self.object(raw, path, ("id", "target", "enabled", "keys"))
        target = found.get("target")
        if not isinstance(target, str) or (target not in CHOICES and not _TARGET.fullmatch(target)):
            shown = (
                f" {target[:80]!r}"
                if isinstance(target, str) and target.isascii() and target.isprintable()
                else ""
            )
            raise self.refuse(f"{path}.target", f"nothing can be moved with{shown}: preset, palette, transition, or a path like layers.<id>.opacity")  # fmt: skip
        choice = target in CHOICES

        def key(item: Any, at: str) -> Object:
            one = self.object(item, at, ("time", "value", "ease"))
            value = one.get("value")
            return {
                "time": self.number(one.get("time"), f"{at}.time", 0, DAY),
                "value": self.choice(target, value, f"{at}.value") if choice
                else self.number(value, f"{at}.value", -MOST, MOST),
                "ease": self.one_of(one.get("ease", "hold" if choice else "linear"), f"{at}.ease", EASES),
            }  # fmt: skip

        listed = self.items(found.get("keys"), f"{path}.keys", self.left, key)
        self.left -= len(listed)
        at_once = {k["time"]: k for k in listed}
        return {
            "id": self.ident(found.get("id"), f"{path}.id"),
            "target": target,
            "enabled": self.boolean(found.get("enabled", True), f"{path}.enabled"),
            "keys": [at_once[t] for t in sorted(at_once)],
        }

    def timeline(self, raw: Any, name: str) -> Object:
        if not isinstance(raw, dict):
            raise self.refuse("", "has to be an object")
        if raw.get("format") != FORMAT:
            raise self.refuse(
                "format", f"this isn't a timeline of Sonara's Visualizer (its format has to be {FORMAT!r})"
            )
        version = raw.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise self.refuse("version", "is missing")
        if version > VERSION:
            raise self.refuse(
                "version", "was made with a newer version of Sonara: update this server to use it"
            )
        # ``recording`` and ``presets`` are known, and not kept: see the module
        found = self.object(
            raw, "", ("format", "version", "meta", "recording", "markers", "tracks", "presets")
        )
        limits = self.catalog.limits
        self.left = limits["timeline_keys"]
        document: Object = {"format": FORMAT, "version": VERSION, "meta": {}}
        with suppress(_Refused):  # it's noted: the rest is still looked at
            document["meta"] = self.about(found.get("meta"), name)
        for key, most, read in (
            ("markers", limits["markers"], self.marker),
            ("tracks", limits["timeline_tracks"], self.track),
        ):
            document[key] = self.once(self.items(found.get(key), key, most, read), key)
        document["markers"].sort(key=lambda m: m["time"])
        return document


def check(raw: Any, *, name: str = "Untitled", at: str = "document") -> Checked:
    """A timeline that may be stored, or ValidationFailed with a path per problem (under ``at``). ``name``: what it's called
    when it doesn't say."""
    walk = _Reader(catalog_module.catalog(), "refs")
    document: Object = {}
    try:
        try:
            storable(raw)
        except ValueError as exc:
            raise walk.refuse("", str(exc)) from exc
        document = walk.timeline(raw, name)
        size = len(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())
        most = walk.catalog.limits["document_bytes"]
        if size > most:
            raise walk.refuse("", f"is too large ({size // 1024} KB, at most {most // 1024} KB)")
    except _Refused:
        pass
    if walk.problems:
        raise ValidationFailed({f"{at}.{path}" if path else at: said for path, said in walk.problems.items()})
    return Checked(document, walk.notes)


def empty(name: str) -> Object:
    """A timeline nothing is in yet."""
    return check({"format": FORMAT, "version": VERSION, "meta": {"name": name[:100]}}).document


def claimed(raw: Mapping[str, Any]) -> Claimed:
    """What a file says about its recording. What isn't usable is as if it wasn't there: it's only a hint."""
    said = raw.get("recording")
    if not isinstance(said, Mapping):
        return Claimed()

    def words(key: str) -> str:
        value = said.get(key)
        return " ".join(value.split())[:TITLE] if isinstance(value, str) else ""

    seconds, sha = said.get("duration"), said.get("sha256")
    known = isinstance(seconds, int | float) and not isinstance(seconds, bool) and 0 < seconds <= DAY
    return Claimed(
        title=words("title"),
        artist=words("artist"),
        duration_ms=round(float(seconds) * 1000) if known and seconds is not None else None,
        isrc=identities.norm_isrc(said.get("isrc")),
        mbid=identities.norm_uuid(said.get("mbid")) if isinstance(said.get("mbid"), str) else None,
        sha256=sha.lower() if isinstance(sha, str) and _SHA256.fullmatch(sha.lower()) else None,
    )


# --- what is in one -------------------------------------------------------------------------------------------------------


def _tracks(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [t for t in document.get("tracks") or () if t.get("keys")]


def preset_refs(document: Mapping[str, Any]) -> list[str]:
    """The presets its keys name, in the order they come."""
    keys = [k for t in _tracks(document) if t["target"] == "preset" for k in t["keys"]]
    return list(dict.fromkeys(str(k["value"]) for k in sorted(keys, key=lambda k: float(k["time"]))))


def without_presets(document: Object, gone: Sequence[str]) -> Object:
    """The document without the keys that name one of ``gone``."""
    missing = set(gone)
    if not missing:
        return document
    return {**document, "tracks": [
        {**t, "keys": [k for k in t["keys"] if k["value"] not in missing]} if t["target"] == "preset" else t
        for t in document["tracks"]
    ]}  # fmt: skip


def flashing(document: Mapping[str, Any]) -> str:
    """How much the keys alone can make the picture flash (``none``, ``mild``, ``strong``), on top of what the presets do: how
    many sudden changes fall into one second. More than three is what WCAG 2.3.1 warns of. An estimate from the document,
    for people who want to know before it starts; the player limits flashing whatever this says."""
    changes: list[float] = []
    for track in _tracks(document):
        target, keys = str(track["target"]), track["keys"]
        if not track.get("enabled", True) or target.startswith(_STILL) or ".transform." in target:
            continue
        for before, now in pairwise(keys):
            sudden = target in CHOICES or now["ease"] == "hold" or now["time"] - before["time"] < 0.35
            if sudden and before["value"] != now["value"]:
                changes.append(float(now["time"]))
    changes.sort()
    most, first = 0, 0
    for last, time in enumerate(changes):
        while time - changes[first] >= 1:
            first += 1
        most = max(most, last - first + 1)
    return "strong" if most > 3 else "mild" if most == 3 else "none"
