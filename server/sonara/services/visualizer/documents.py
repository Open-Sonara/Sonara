"""Checking a preset document (``sonara.visualizer.preset``, version 1) before the server keeps it or hands it to somebody.

Presets are untrusted data: uploaded, pasted, installed from the registry, shipped by modules, restored from a backup.
All of them go through :func:`check`, against the engine's own catalog (``catalog.json``):

* **Refused** (422, a path and a sentence per problem): what has the wrong type, is out of its range, too long, too many
  or too large, names something that isn't there (a layer type, a parameter's choice, a mapping's target), or was written
  by a newer Sonara.
* **Dropped with a note**: keys this version doesn't know. Nothing unknown is stored.
* **Filled in**: what a scene and its layers always have (opacity, blend, position). Parameters stay as they were
  written; one that is left out has the catalog's default.

Code is only in parameters of the type ``code`` (shader text for the graphics driver, never run here); nothing else is
executed anywhere. No value is an address: colors are colors, pictures are ``asset:<id>``. The browser's ``normalize`` is
the second line, not the only one: it repairs what this refuses.

**The accessibility floor** (:func:`floor`, the same rule as the engine's ``floor.ts``; both are tested against
``tests/data/visualizer_floor.json``): what a preset really does. A document can say more, never less: a claim below the
floor is raised, with a note.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from sonara.core.errors import ValidationFailed
from sonara.core.text import plain_text, storable
from sonara.models.visualizer import FLASHING, MOTION
from sonara.services.visualizer import catalog as catalog_module
from sonara.services.visualizer.catalog import Catalog, Kind, Spec

FORMAT, VERSION = "sonara.visualizer.preset", 1
Assets = Literal["refs", "embedded"]
Object = dict[str, Any]
MAX_PROBLEMS, MAX_NOTES = 20, 50
PALETTE_COLORS = (2, 6)
SPEED = (0.1, 3.0)
MULTIPLY = (-100.0, 100.0)
PLACE = 100_000.0  # where the editor shows a node
RATE = (0.0, 10_000.0)  # attack and release in ms
SENSITIVITY, THRESHOLD, TRANSITION = 4.0, 0.95, 10.0
AMOUNT = 1_000_000.0  # any number that has no range of its own
HERTZ = (20.0, 20_000.0)
EVENT, SMOOTH, FAST_ATTACK_MS = "event", "smooth", 80
ATTACK, RELEASE = 80, 300
MILD_AT, STRONG_AT, FAST_SPEED = 0.25, 0.6, 1.5
MODES = ("set", "add", "multiply")
IMAGE_TYPES = ("image/webp", "image/png", "image/jpeg")
CONTRASTS = ("normal", "high")
# what a control can be → the parameters it can change
CONTROLS = {"number": ("number", "integer"), "boolean": ("boolean",), "choice": ("choice",), "color": ("color",),
            "gradient": ("gradient",), "text": ("text",), "image": ("image",)}  # fmt: skip

ID = re.compile(r"[a-z][a-z0-9_-]{0,39}")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?|transparent|palette:(?:[0-5]|bg|text)")
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
_SEMVER = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}")
_ASSET_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

__all__ = [
    "FORMAT",
    "MAX_PROBLEMS",
    "VERSION",
    "Checked",
    "Note",
    "Spec",
    "asset_ids",
    "check",
    "code_of",
    "control_spec",
    "floor",
    "replace_assets",
    "requirements",
    "target_spec",
    "value",
]


@dataclass(frozen=True, slots=True)
class Note:
    """Something that was changed or left out: ``dropped`` (an unknown key), ``raised`` (an accessibility claim)."""

    path: str
    code: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(slots=True)
class Checked:
    """A document that may be stored, with what is kept beside it."""

    document: Object
    notes: list[Note]
    flashing: str
    motion: str
    requirements: Object

    @property
    def meta(self) -> Object:
        return dict(self.document["meta"])


class _Refused(Exception):
    """This value can't be used; the problem is already noted."""


@dataclass(slots=True)
class _Walk:
    """One pass over a document: collects problems and notes."""

    catalog: Catalog
    assets: Assets
    problems: dict[str, list[str]] = field(default_factory=dict)
    notes: list[Note] = field(default_factory=list)
    known_assets: set[str] | None = None  # ids of the pictures inside the file (assets="embedded")
    named_assets: set[str] = field(default_factory=set)  # the stored pictures it names (assets="refs")
    code_bytes: int = 0

    def refuse(self, path: str, message: str) -> _Refused:
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.setdefault(path[:200], []).append(message)
        return _Refused()

    def note(self, path: str, code: str, message: str) -> None:
        if len(self.notes) < MAX_NOTES:
            self.notes.append(Note(path[:200], code, message))

    # --- plain values -----------------------------------------------------------------------------------------------

    def object(self, raw: Any, path: str, known: Iterable[str]) -> Object:
        """An object with the keys that are known; the others are dropped with a note."""
        if not isinstance(raw, dict):
            raise self.refuse(path, "is missing" if raw is None else "has to be an object")
        names = set(known)
        for key in raw:
            if key not in names:
                at = f"{path}.{str(key)[:40]}" if path else str(key)[:40]
                self.note(at, "dropped", "isn't something this version of Sonara knows, and was left out")
        return {k: v for k, v in raw.items() if k in names}

    def items(self, raw: Any, path: str, most: int, read: Callable[[Any, str], Any]) -> list[Any]:
        """A list whose items are read one by one, so every broken one is reported."""
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise self.refuse(path, "has to be a list")
        if len(raw) > most:
            raise self.refuse(path, f"at most {most}, there are {len(raw)}")
        found = []
        for index, item in enumerate(raw):
            try:
                found.append(read(item, f"{path}.{index}"))
            except _Refused:
                continue
        return found

    def once(self, items: list[Object], path: str) -> list[Object]:
        """Ids are unique in their list: targets name them."""
        seen: set[str] = set()
        for item in items:
            if item["id"] in seen:
                self.refuse(path, f"the id {item['id']!r} is used twice")
            seen.add(item["id"])
        return items

    def number(self, raw: Any, path: str, low: float, high: float, *, whole: bool = False) -> float | int:
        kind = "a whole number" if whole else "a number"
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            raise self.refuse(path, f"has to be {kind}")
        # (an int can be too large for a float: compared first, converted afterwards)
        if (isinstance(raw, float) and not math.isfinite(raw)) or (whole and raw != raw // 1):
            raise self.refuse(path, f"has to be {kind}")
        if not low <= raw <= high:
            raise self.refuse(path, f"has to be between {low:g} and {high:g}")
        # six decimals like the engine, so a document that went through it is still the same one
        return int(raw) if whole else round(raw, 6)

    def boolean(self, raw: Any, path: str) -> bool:
        if not isinstance(raw, bool):
            raise self.refuse(path, "has to be true or false")
        return raw

    def one_of(self, raw: Any, path: str, values: Iterable[str], what: str = "one of the choices") -> str:
        known = sorted(values)
        if not isinstance(raw, str) or raw not in known:
            shown = f"{raw!r} " if isinstance(raw, str) and ID.fullmatch(raw) else ""
            listed = f" (there are {', '.join(known)})" if 0 < len(known) <= 12 else ""
            raise self.refuse(path, f"{shown}isn't {what}{listed}")
        return raw

    def text(self, raw: Any, path: str, most: int, *, needed: bool = False, lines: bool = False) -> str:
        """Words without markup or characters that disguise others; on one line unless ``lines``."""
        if raw is not None and not isinstance(raw, str):
            raise self.refuse(path, "has to be text")
        if raw is not None and len(raw) > most:
            raise self.refuse(path, f"is too long (at most {most} characters)")
        if lines:
            value = "\n".join(plain_text(line, most) for line in (raw or "").splitlines()).strip("\n")
        else:
            value = plain_text(raw, most)
        if needed and not value:
            raise self.refuse(path, "is missing")
        return value

    def ident(self, raw: Any, path: str) -> str:
        if not isinstance(raw, str) or not ID.fullmatch(raw):
            raise self.refuse(path, "has to be an id of small letters, digits, - and _ (at most 40)")
        return raw

    def color(self, raw: Any, path: str) -> str:
        if not isinstance(raw, str) or not _COLOR.fullmatch(raw):
            raise self.refuse(
                path,
                "has to be a color: #1f7a6d, palette:0 to palette:5, palette:bg, palette:text or transparent",
            )
        return raw.lower()

    def image(self, raw: Any, path: str) -> str:
        """``""`` for none, ``artwork`` for the song's cover, or ``asset:<id>``."""
        if raw is None or raw == "":
            return ""
        if raw == "artwork":
            return "artwork"
        ident = raw.removeprefix("asset:") if isinstance(raw, str) and raw.startswith("asset:") else ""
        if not _ASSET_ID.fullmatch(ident):
            raise self.refuse(
                path,
                "has to be a picture of the preset (asset:<id>), artwork or empty: addresses aren't opened",
            )
        if self.known_assets is not None:
            if ident not in self.known_assets:
                raise self.refuse(path, f"there is no picture {ident!r} in this file")
            return f"asset:{ident}"
        try:
            ref = f"asset:{uuid.UUID(ident)}"
        except ValueError:
            raise self.refuse(path, "names a picture that isn't on this server") from None
        # As many as a file may carry: every export and copy of the preset has to fit them.
        most = self.catalog.limits["assets"]
        if ref not in self.named_assets and len(self.named_assets) >= most:
            raise self.refuse(
                path, f"is one picture too many: a preset uses at most {most} pictures of its own"
            )
        self.named_assets.add(ref)
        return ref

    def code(self, raw: Any, path: str) -> str:
        if raw is None:
            return ""
        if not isinstance(raw, str):
            raise self.refuse(path, "has to be text")
        most, together = self.catalog.limits["code_bytes"], self.catalog.limits["code_total_bytes"]
        size = len(raw.encode("utf-8", "replace"))
        if size > most:
            raise self.refuse(path, f"is too long (at most {most // 1024} KB)")
        if _CONTROL.search(raw):
            raise self.refuse(path, "has characters that can't be in shader code")
        self.code_bytes += size
        if self.code_bytes > together:
            raise self.refuse(path, f"all code of a preset together is at most {together // 1024} KB")
        return str(raw).replace("\r\n", "\n").replace("\r", "\n")

    # --- values the catalog describes ---------------------------------------------------------------------------------

    def value(self, spec: Spec, raw: Any, path: str) -> Any:
        kind = str(spec["type"])
        if kind in ("number", "integer"):
            low, high = float(spec.get("min", -AMOUNT)), float(spec.get("max", AMOUNT))
            return self.number(raw, path, low, high, whole=kind == "integer")
        if kind == "boolean":
            return self.boolean(raw, path)
        if kind == "choice":
            return self.one_of(raw, path, [str(c["value"]) for c in spec.get("choices") or ()])
        if kind == "color":
            return self.color(raw, path)
        if kind == "gradient":
            return self.gradient(raw, path)
        if kind == "text":
            most = int(spec.get("max_length") or self.catalog.limits["text"])
            return self.text(raw, path, most, lines=True)
        if kind == "image":
            return self.image(raw, path)
        if kind == "band":
            return self.band(raw, path)
        if kind == "code":
            return self.code(raw, path)
        raise self.refuse(path, "can't be set in this version of Sonara")  # a type only a newer catalog has

    def gradient(self, raw: Any, path: str) -> list[Any]:
        """One to eight stops, ``{at: 0 to 1, color}``, from left to right."""

        def stop(item: Any, at: str) -> Object:
            found = self.object(item, at, ("at", "color"))
            return {
                "at": self.number(found.get("at"), f"{at}.at", 0, 1),
                "color": self.color(found.get("color"), f"{at}.color"),
            }

        stops = self.items(raw, path, self.catalog.limits["gradient_stops"], stop)
        if not raw:
            raise self.refuse(path, "needs a color at least")
        return sorted(stops, key=lambda item: float(item["at"]))

    def band(self, raw: Any, path: str) -> dict[str, int]:
        found = self.object(raw, path, ("from", "to"))
        start = round(self.number(found.get("from"), f"{path}.from", *HERTZ))
        end = round(self.number(found.get("to"), f"{path}.to", *HERTZ))
        if end <= start:
            raise self.refuse(path, "has to go from a lower to a higher frequency")
        return {"from": start, "to": end}

    def params(self, raw: Any, path: str, specs: Mapping[str, Spec]) -> Object:
        found: Object = {}
        for key, value in self.object({} if raw is None else raw, path, specs).items():
            try:
                found[key] = self.value(specs[key], value, f"{path}.{key}")
            except _Refused:
                continue
        return found

    # --- the scene ----------------------------------------------------------------------------------------------------

    def kind(self, raw: Object, path: str, kinds: Mapping[str, Kind], what: str) -> Kind:
        found = raw.get("type")
        if not isinstance(found, str) or found not in kinds:
            shown = f" {found!r}" if isinstance(found, str) and ID.fullmatch(found) else " like this"
            raise self.refuse(f"{path}.type", f"this version of Sonara has no {what}{shown}")
        return kinds[found]

    def effect(self, raw: Any, path: str) -> Object:
        found = self.object(raw, path, ("type", "enabled", "params"))
        kind = self.kind(found, path, self.catalog.effects, "effect")
        return {
            "type": kind.type,
            "enabled": self.boolean(found.get("enabled", True), f"{path}.enabled"),
            "params": self.params(found.get("params"), f"{path}.params", kind.params),
        }

    def mask(self, raw: Any, path: str) -> Object:
        found = self.object(raw, path, ("type", "layer", "feather", "invert", "size"))
        mask: Object = {
            "type": self.one_of(found.get("type"), f"{path}.type", self.catalog.masks),
            "feather": self.number(found.get("feather", 0.05), f"{path}.feather", 0, 1),
            "invert": self.boolean(found.get("invert", False), f"{path}.invert"),
            "size": self.number(found.get("size", 0.8), f"{path}.size", 0, 2),
        }
        if mask["type"] == "layer":
            mask["layer"] = self.ident(found.get("layer"), f"{path}.layer")
        return mask

    def layer(self, raw: Any, path: str) -> Object:
        found = self.object(
            raw,
            path,
            ("id", "type", "name", "visible", "opacity", "blend", "transform", "mask", "params", "effects"),
        )
        kind = self.kind(found, path, self.catalog.layers, "layer")
        blend = found.get("blend", "normal")
        layer: Object = {
            "id": self.ident(found.get("id"), f"{path}.id"),
            "type": kind.type,
            "visible": self.boolean(found.get("visible", True), f"{path}.visible"),
            "opacity": self.number(found.get("opacity", 1), f"{path}.opacity", 0, 1),
            "blend": self.one_of(blend, f"{path}.blend", self.catalog.blends, "a way of blending"),
            "transform": {
                **{
                    k: s["default"] for k, s in self.catalog.transform.items() if s.get("default") is not None
                },
                **self.params(found.get("transform"), f"{path}.transform", self.catalog.transform),
            },
            "params": self.params(found.get("params"), f"{path}.params", kind.params),
        }
        if found.get("name"):
            layer["name"] = self.text(found["name"], f"{path}.name", self.catalog.limits["label"])
        if found.get("mask") is not None:
            layer["mask"] = self.mask(found["mask"], f"{path}.mask")
        if found.get("effects"):
            most = self.catalog.limits["layer_effects"]
            layer["effects"] = self.items(found["effects"], f"{path}.effects", most, self.effect)
        return layer

    def hex(self, raw: Any, path: str) -> str:
        if not isinstance(raw, str) or not _HEX.fullmatch(raw):
            raise self.refuse(path, "has to be a color like #1f7a6d")
        return raw.lower()

    def palette(self, raw: Any, path: str) -> Object:
        keys = (
            "source",
            "behavior",
            "colors",
            "background",
            "text",
            "shift",
            "speed",
            "monochrome",
            "contrast",
        )
        found = self.object({} if raw is None else raw, path, keys)
        cat = self.catalog
        palette: Object = {
            "source": self.one_of(found.get("source", "preset"), f"{path}.source", cat.palette_sources),
            "behavior": self.one_of(
                found.get("behavior", "fixed"), f"{path}.behavior", cat.palette_behaviors
            ),
            "shift": self.value(cat.palette["shift"], found.get("shift", 0), f"{path}.shift"),
            "speed": self.value(
                cat.palette["speed"], found.get("speed", cat.palette["speed"]["default"]), f"{path}.speed"
            ),
            "monochrome": self.boolean(found.get("monochrome", False), f"{path}.monochrome"),
            "contrast": self.one_of(found.get("contrast", "normal"), f"{path}.contrast", CONTRASTS),
        }
        least, most = PALETTE_COLORS
        if found.get("colors") is not None:
            palette["colors"] = self.items(found["colors"], f"{path}.colors", most, self.hex)
            if len(found["colors"]) < least:
                raise self.refuse(f"{path}.colors", f"needs {least} to {most} colors")
        for key in ("background", "text"):
            if found.get(key) is not None:
                palette[key] = self.hex(found[key], f"{path}.{key}")
        return palette

    def mapping(self, raw: Any, path: str, scene: Object) -> Object:
        keys = ("id", "enabled", "source", "band", "target", "mode", "min", "max", "sensitivity", "threshold",
                "invert", "curve", "attack", "release")  # fmt: skip
        found = self.object(raw, path, keys)
        source = self.one_of(
            found.get("source"), f"{path}.source", self.catalog.sources, "something that is measured"
        )
        target = self.target(found.get("target"), f"{path}.target", scene)
        mode = self.one_of(found.get("mode", "set"), f"{path}.mode", MODES)
        low, high = _range(target_spec(scene, target, self.catalog) or {}, mode)
        start, end = (1.0, 1.0) if mode == "multiply" else (low, high)
        mapping: Object = {
            "id": self.ident(found.get("id"), f"{path}.id"),
            "enabled": self.boolean(found.get("enabled", True), f"{path}.enabled"),
            "source": source,
            "target": target,
            "mode": mode,
            "min": self.number(found.get("min", start), f"{path}.min", low, high),
            "max": self.number(found.get("max", end), f"{path}.max", low, high),
            "sensitivity": self.number(found.get("sensitivity", 1), f"{path}.sensitivity", 0, SENSITIVITY),
            "threshold": self.number(found.get("threshold", 0), f"{path}.threshold", 0, THRESHOLD),
            "invert": self.boolean(found.get("invert", False), f"{path}.invert"),
            "curve": self.one_of(found.get("curve", "linear"), f"{path}.curve", self.catalog.curves),
            "attack": self.number(found.get("attack", ATTACK), f"{path}.attack", *RATE),
            "release": self.number(found.get("release", RELEASE), f"{path}.release", *RATE),
        }
        if found.get("band") is not None:
            mapping["band"] = self.band(found["band"], f"{path}.band")
        elif source == "band":
            raise self.refuse(f"{path}.band", "is missing: which frequencies?")
        return mapping

    def target(self, raw: Any, path: str, scene: Object, *, moving: bool = True) -> str:
        """Something a mapping, a node or a control changes: it has to exist and, for ``moving``, be something the
        sound may move."""
        spec = target_spec(scene, raw, self.catalog) if isinstance(raw, str) and len(raw) <= 160 else None
        if spec is None:
            raise self.refuse(path, "names something that isn't in this preset")
        if moving and spec.get("animatable") is not True:
            raise self.refuse(path, f"{spec.get('label', raw)} can't be moved by the sound")
        return str(raw)

    def node(self, raw: Any, path: str) -> Object:
        found = self.object(raw, path, ("id", "type", "x", "y", "params"))
        kind = self.kind(found, path, self.catalog.nodes, "node")
        return {
            "id": self.ident(found.get("id"), f"{path}.id"),
            "type": kind.type,
            "x": self.number(found.get("x", 0), f"{path}.x", -PLACE, PLACE),
            "y": self.number(found.get("y", 0), f"{path}.y", -PLACE, PLACE),
            "params": self.params(found.get("params"), f"{path}.params", kind.params),
        }

    def graph(self, raw: Any, path: str, scene: Object) -> Object:
        """The node editor's graph: nodes, and edges ``{from: "<node>.<output>", to: "<node>.<input>"}`` between ports of
        the same kind. Every input has one source, and there are no circles. A node with a parameter ``target`` moves
        what a mapping could move; one that gives a color, any color."""
        found = self.object(raw, path, ("nodes", "edges"))
        limits = self.catalog.limits
        nodes = self.once(self.items(found.get("nodes"), f"{path}.nodes", limits["nodes"], self.node), path)
        kinds = {n["id"]: self.catalog.nodes[n["type"]] for n in nodes}
        taken: set[str] = set()

        for node in nodes:
            if target := node["params"].get(TARGET):
                at = f"{path}.nodes.{node['id']}.params.{TARGET}"
                colors = any(p.get("type") == "color" for p in kinds[node["id"]].inputs.values())
                with suppress(_Refused):  # it's noted: the others are still looked at
                    self.target(target, at, scene, moving=not colors)
                    if colors and (target_spec(scene, target, self.catalog) or {}).get("type") != "color":
                        raise self.refuse(at, "isn't a color")

        def port(item: Any, at: str, side: str) -> tuple[str, str]:
            name, _, ident = item.partition(".") if isinstance(item, str) else ("", "", "")
            kind = kinds.get(name)
            if kind is None:
                raise self.refuse(at, "names a node that isn't there")
            ports = kind.inputs if side == "input" else kind.outputs
            if ident not in ports:
                raise self.refuse(at, f"{kind.label} has no such {side}")
            return f"{name}.{ident}", str(ports[ident].get("type", "number"))

        def edge(item: Any, at: str) -> Object:
            given = self.object(item, at, ("from", "to"))
            start, gives = port(given.get("from"), f"{at}.from", "output")
            end, takes = port(given.get("to"), f"{at}.to", "input")
            if gives != takes:
                raise self.refuse(at, f"connects a {gives} to a {takes}")
            if end in taken:
                raise self.refuse(f"{at}.to", "already gets its value from another node")
            taken.add(end)
            return {"from": start, "to": end}

        edges = self.items(found.get("edges"), f"{path}.edges", limits["edges"], edge)
        if _circular(edges):
            raise self.refuse(f"{path}.edges", "go round in a circle: a node can't depend on itself")
        return {"nodes": nodes, "edges": edges}

    def scene(self, raw: Any, path: str) -> Object:
        """``fallback``: the scene for browsers without WebGL 2, so everything in it has to work without."""
        keys = (
            "background",
            "layers",
            "effects",
            "camera",
            "palette",
            "mappings",
            "graph",
            "transition",
            "speed",
        )
        found = self.object(raw, path, keys)
        cat, limits = self.catalog, self.catalog.limits
        if found.get("layers") is None:
            raise self.refuse(f"{path}.layers", "is missing")
        background = self.params(found.get("background"), f"{path}.background", cat.background)
        scene: Object = {
            "background": {"color": "palette:bg", **background},
            "layers": self.items(found["layers"], f"{path}.layers", limits["layers"], self.layer),
            "effects": self.items(found.get("effects"), f"{path}.effects", limits["effects"], self.effect),
            "palette": self.palette(found.get("palette"), f"{path}.palette"),
            "speed": self.number(found.get("speed", 1), f"{path}.speed", *SPEED),
        }
        self.once(scene["layers"], f"{path}.layers")
        for layer in scene["layers"] if path == "fallback" else ():
            kind = cat.layers[layer["type"]]
            if "canvas2d" not in kind.backends:
                self.refuse(
                    f"{path}.layers.{layer['id']}.type",
                    f"{kind.label} needs WebGL 2, so it can't be in the replacement for browsers without",
                )
        names = {layer["id"] for layer in scene["layers"]}
        for layer in scene["layers"]:
            other = (layer.get("mask") or {}).get("layer")
            if other is not None and (other not in names or other == layer["id"]):
                self.refuse(f"{path}.layers.{layer['id']}.mask.layer", "names a layer that isn't there")
        if found.get("camera") is not None:
            scene["camera"] = self.params(found["camera"], f"{path}.camera", cat.camera)
        scene["mappings"] = self.once(
            self.items(
                found.get("mappings"),
                f"{path}.mappings",
                limits["mappings"],
                lambda item, at: self.mapping(item, at, scene),
            ),
            f"{path}.mappings",
        )
        if found.get("graph") is not None:
            graph = self.graph(found["graph"], f"{path}.graph", scene)
            if graph["nodes"]:
                scene["graph"] = graph
        if found.get("transition") is not None:
            scene["transition"] = self.transition(found["transition"], f"{path}.transition")
        return scene

    def transition(self, raw: Any, path: str) -> Object:
        """How this preset comes in when nothing else says so."""
        found = self.object(raw, path, ("type", "duration"))
        return {
            "type": self.one_of(found.get("type"), f"{path}.type", self.catalog.transitions, "a transition"),
            "duration": self.number(found.get("duration", 1.5), f"{path}.duration", 0, TRANSITION),
        }

    # --- the rest of the document -------------------------------------------------------------------------------------

    def meta(self, raw: Any) -> Object:
        limits = self.catalog.limits
        keys = (
            "name",
            "description",
            "author",
            "version",
            "license",
            "category",
            "tags",
            "homepage",
            "based_on",
        )
        found = self.object(raw, "meta", keys)
        meta: Object = {}

        def put(key: str, read: Callable[[Any, str], Any]) -> None:
            with suppress(_Refused):  # it's noted: the others are still looked at
                meta[key] = read(found.get(key), f"meta.{key}")

        def version(value: Any, at: str) -> str:
            if value is None:
                return "1.0.0"
            if not isinstance(value, str) or not _SEMVER.fullmatch(value):
                raise self.refuse(at, "has to be a version like 1.0.0")
            return value

        def tags(value: Any, at: str) -> list[str]:
            found = self.items(
                value, at, limits["tags"], lambda t, i: self.text(t, i, limits["tag"], needed=True)
            )
            return list({tag.lower(): tag for tag in reversed(found)}.values())[::-1]

        def homepage(value: Any, at: str) -> str:
            """Where its author is found: only shown as a link, never opened by Sonara."""
            if not isinstance(value, str) or len(value) > limits["homepage"] or not _web_address(value):
                raise self.refuse(at, "has to be an address that starts with https:// or http://")
            return value.strip()

        def based_on(value: Any, at: str) -> Object:
            given = self.object(value, at, ("name", "author"))
            return {k: self.text(given.get(k), f"{at}.{k}", limits[k]) for k in ("name", "author")}

        put("name", lambda v, at: self.text(v, at, limits["name"], needed=True))
        put("description", lambda v, at: self.text(v, at, limits["description"], lines=True))
        put("author", lambda v, at: self.text(v, at, limits["author"]))
        put("version", version)
        put("license", lambda v, at: self.text(v, at, limits["license"]))
        put("category", lambda v, at: self.one_of(v, at, self.catalog.categories, "a category"))
        put("tags", tags)
        if found.get("homepage"):
            put("homepage", homepage)
        if found.get("based_on") is not None:
            put("based_on", based_on)
        return meta

    def control(self, raw: Any, path: str, scene: Object) -> Object:
        """What somebody who only listens sees: one slider, switch or choice that changes one or more things. A number
        goes from 0 to 1, the way from each target's ``min`` to its ``max``; the others are the value itself."""
        found = self.object(raw, path, ("id", "label", "help", "type", "targets", "default"))
        limits = self.catalog.limits
        kind = self.one_of(found.get("type", "number"), f"{path}.type", CONTROLS)

        def target(item: Any, at: str) -> Object:
            given = self.object(item, at, ("path", "min", "max"))
            out: Object = {"path": self.target(given.get("path"), f"{at}.path", scene, moving=False)}
            spec = target_spec(scene, out["path"], self.catalog) or {}
            if spec.get("type") not in CONTROLS[kind]:
                raise self.refuse(
                    f"{at}.path", f"a control of the type {kind} can't change {spec.get('label')}"
                )
            if kind == "number":
                low, high = _range(spec, "set")
                for key, end in (("min", low), ("max", high)):
                    out[key] = self.number(given.get(key, end), f"{at}.{key}", low, high)
            return out

        control: Object = {
            "id": self.ident(found.get("id"), f"{path}.id"),
            "label": self.text(found.get("label"), f"{path}.label", limits["label"], needed=True),
            "type": kind,
            "targets": self.items(found.get("targets"), f"{path}.targets", limits["control_targets"], target),
        }
        if not found.get("targets"):
            raise self.refuse(f"{path}.targets", "is missing: what does it change?")
        if found.get("help"):
            control["help"] = self.text(found["help"], f"{path}.help", limits["note"])
        if control["targets"]:  # what a file says of it doesn't count: it follows from the scene
            control["default"] = control_default(scene, control, self.catalog)
        return control

    def pictures(self, raw: Any) -> list[Object]:
        """Pictures inside a file. Only their size and shape are checked here; who stores them decodes them."""
        limits, total = self.catalog.limits, 0

        def picture(item: Any, at: str) -> Object:
            nonlocal total
            found = self.object(item, at, ("id", "name", "mime", "data"))
            ident = found.get("id")
            if not isinstance(ident, str) or not _ASSET_ID.fullmatch(ident):
                raise self.refuse(f"{at}.id", "has to be an id of letters, digits, - and _ (at most 64)")
            mime = self.one_of(found.get("mime"), f"{at}.mime", IMAGE_TYPES, "a kind of picture Sonara takes")
            data = found.get("data")
            if not isinstance(data, str) or not data:
                raise self.refuse(f"{at}.data", "is missing")
            total += len(data) * 3 // 4
            if total > limits["asset_bytes"]:
                most = f"{limits['asset_bytes'] / 1_000_000:g} MB"
                raise self.refuse(f"{at}.data", f"all pictures together are at most {most}")
            try:
                base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError):
                raise self.refuse(f"{at}.data", "isn't a picture in base64") from None
            name = self.text(found.get("name"), f"{at}.name", limits["name"])
            return {"id": ident, "name": name, "mime": mime, "data": data}

        return self.once(self.items(raw, "assets", limits["assets"], picture), "assets")

    def accessibility(self, raw: Any, document: Object) -> Object:
        found = self.object({} if raw is None else raw, "accessibility", ("flashing", "motion", "note"))
        least = dict(zip(("flashing", "motion"), floor(document, self.catalog), strict=True))
        says: Object = {}
        for key, order in (("flashing", FLASHING), ("motion", MOTION)):
            claimed = order[0]
            if found.get(key) is not None:
                claimed = self.one_of(found[key], f"accessibility.{key}", order)
            says[key] = max(claimed, least[key], key=order.index)
            if found.get(key) is not None and says[key] != claimed:
                what = "It flashes" if key == "flashing" else "It moves"
                self.note(
                    f"accessibility.{key}", "raised", f"{what} more than it says: marked {says[key]!r} now"
                )
        if found.get("note"):
            says["note"] = self.text(found["note"], "accessibility.note", self.catalog.limits["note"])
        return says

    def document(self, raw: Any) -> Object:
        if not isinstance(raw, dict):
            raise self.refuse("", "has to be an object")
        if raw.get("format") != FORMAT:
            raise self.refuse(
                "format", f"this isn't a Sonara Visualizer preset (its format has to be {FORMAT!r})"
            )
        version = raw.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise self.refuse("version", "is missing")
        if version > VERSION:
            raise self.refuse(
                "version", "was made with a newer version of Sonara: update this server to use it"
            )
        keys = ("format", "version", "meta", "accessibility", "scene", "controls", "fallback", "assets")
        found = self.object(raw, "", keys)
        pictures: list[Object] = []
        if found.get("assets"):
            if self.assets == "refs":
                raise self.refuse("assets", "pictures are uploaded on their own, or come in with an import")
            pictures = self.pictures(found["assets"])
        if self.assets == "embedded":
            self.known_assets = {p["id"] for p in pictures}
        document: Object = {"format": FORMAT, "version": VERSION, "meta": {}, "accessibility": {}}
        with suppress(_Refused):  # it's noted: the scene is still looked at
            document["meta"] = self.meta(found.get("meta"))
        scene = document["scene"] = self.scene(found.get("scene"), "scene")
        document["controls"] = self.once(
            self.items(
                found.get("controls"),
                "controls",
                self.catalog.limits["controls"],
                lambda item, at: self.control(item, at, scene),
            ),
            "controls",
        )
        if found.get("fallback") is not None:
            fallback = self.scene(found["fallback"], "fallback")
            if fallback["layers"]:
                document["fallback"] = fallback
        if pictures:
            document["assets"] = pictures
        document["accessibility"] = self.accessibility(found.get("accessibility"), document)
        return document


# --- what a path names --------------------------------------------------------------------------------------------------

TARGET = "target"  # the parameter of a node that says what it moves


def target_spec(scene: Mapping[str, Any], path: str, catalog: Catalog | None = None) -> Spec | None:
    """What a target path of a scene names, as a ``ParamSpec`` (None: nothing). Paths: ``layers.<id>.params.<key>``,
    ``layers.<id>.transform.<key>``, ``layers.<id>.opacity`` or ``.visible``, ``layers.<id>.effects.<n>.<key>``,
    ``effects.<n>.<key>``, ``camera.<key>``, ``background.color``, ``palette.shift`` or ``.speed``, ``scene.speed``.
    Mappings, nodes, controls and the keyframes of a timeline use the same ones."""
    cat = catalog or catalog_module.catalog()
    head, *rest = path.split(".")
    groups = {"scene": cat.scene, "palette": cat.palette, "camera": cat.camera, "background": cat.background}
    if head in groups:
        return groups[head].get(rest[0]) if len(rest) == 1 else None
    if head == "effects" and len(rest) == 2:
        return _effect_spec(scene.get("effects"), rest[0], rest[1], cat)
    if head != "layers" or len(rest) < 2:
        return None
    layer = next((item for item in scene.get("layers") or () if item.get("id") == rest[0]), None)
    if layer is None:
        return None
    part, *names = rest[1:]
    if not names:
        return cat.layer.get(part)
    if part == "transform" and len(names) == 1:
        return cat.transform.get(names[0])
    if part == "params" and len(names) == 1:
        kind = cat.layers.get(layer.get("type", ""))
        return kind.params.get(names[0]) if kind is not None else None
    if part == "effects" and len(names) == 2:
        return _effect_spec(layer.get("effects"), names[0], names[1], cat)
    return None


def control_spec(
    scene: Mapping[str, Any], control: Mapping[str, Any], catalog: Catalog | None = None
) -> Spec:
    """What a control takes, as a ``ParamSpec``: 0 to 1 for a number, else what the first thing it changes takes."""
    named = {"key": control["id"], "label": control["label"], "type": control["type"]}
    if control["type"] == "number":
        return {**named, "min": 0, "max": 1, "step": 0.01}
    changed = target_spec(scene, control["targets"][0]["path"], catalog) or {}
    return {**{k: changed[k] for k in ("choices", "max_length") if k in changed}, **named}


def control_default(
    scene: Mapping[str, Any], control: Mapping[str, Any], catalog: Catalog | None = None
) -> Any:
    """Where a control stands while the scene is as it was written: worked out from the first thing it changes."""
    first = control["targets"][0]
    spec = target_spec(scene, first["path"], catalog) or {}
    now = _value_at(scene, first["path"], spec)
    if control["type"] != "number":
        return now
    low, high = float(first.get("min", spec.get("min", 0))), float(first.get("max", spec.get("max", 1)))
    return round(max(0.0, min(1.0, (float(now) - low) / (high - low))), 6) if high != low else 0.0


def _range(spec: Spec, mode: str) -> tuple[float, float]:
    """What a connection's ``min`` and ``max`` may be: values of what it moves, what is added to them, or a factor."""
    if mode == "multiply":
        return MULTIPLY
    if spec.get("type") not in ("number", "integer"):
        return 0.0, 1.0
    low, high = float(spec.get("min", -AMOUNT)), float(spec.get("max", AMOUNT))
    return (low - high, high - low) if mode == "add" else (low, high)


def _web_address(value: str) -> bool:
    """An http(s) address without a name and password in it."""
    try:
        parts = urlsplit(value.strip())
        return (
            parts.scheme in ("http", "https")
            and bool(parts.hostname)
            and "@" not in parts.netloc
            and not re.search(r"[\s<>\"'`\\\x00-\x1f\x7f]", value.strip())
        )
    except ValueError:
        return False


def _value_at(scene: Mapping[str, Any], path: str, spec: Spec) -> Any:
    """What a target path has now, the catalog's default where nothing is written."""
    head, *rest = path.split(".")
    if head == "scene":
        return scene.get(rest[0], spec.get("default"))
    node: Any = scene.get(head)
    if head == "layers":
        node = next((item for item in node or () if item.get("id") == rest[0]), None)
        rest = rest[1:]
    if head == "effects" or rest[0] == "effects":  # effects.<n>.<key>: the key is one of its parameters
        rest = [*rest[:-1], "params", rest[-1]]
    for key in rest:
        if isinstance(node, list):
            node = node[int(key)]
        else:
            node = node.get(key) if isinstance(node, Mapping) else None
    return spec.get("default") if node is None else node


def _effect_spec(effects: Any, index: str, key: str, cat: Catalog) -> Spec | None:
    items = effects or ()
    if not re.fullmatch(r"\d{1,2}", index) or int(index) >= len(items):
        return None
    kind = cat.effects.get(items[int(index)].get("type", ""))
    return kind.params.get(key) if kind is not None else None


def _node(end: str) -> str:
    """The node of an end of an edge (``<node>.<port>``)."""
    return end.partition(".")[0]


def _circular(edges: Iterable[Mapping[str, Any]]) -> bool:
    """Whether the nodes can't be put in an order: take away whatever waits for nothing until nothing is left."""
    waits: dict[str, set[str]] = {}
    for edge in edges:
        waits.setdefault(_node(edge["to"]), set()).add(_node(edge["from"]))
    while waits:
        ready = [node for node, before in waits.items() if not before & waits.keys()]
        if not ready:
            return True
        for node in ready:
            del waits[node]
    return False


# --- how much it flashes and moves ------------------------------------------------------------------------------------------


def _swing(scene: Mapping[str, Any], cat: Catalog, target: str, mode: str, start: float, end: float) -> float:
    """How much one quick connection can change the brightness of the whole picture, 0 to 1."""
    spec = target_spec(scene, target, cat)
    flash = float((spec or {}).get("flash") or 0)
    if spec is None or not flash:
        return 0.0
    parts = target.split(".")
    layer = next((i for i in scene["layers"] if parts[0] == "layers" and i["id"] == parts[1]), None)
    if layer is not None and not layer["visible"] and parts[2:] != ["visible"]:
        return 0.0
    share = 1.0
    if spec["type"] in ("number", "integer"):
        span = float(spec["max"]) - float(spec["min"])
        moved = abs(end - start) * (abs(float(_value_at(scene, target, spec))) if mode == "multiply" else 1.0)
        share = min(1.0, moved / span) if span > 0 else 0.0
    if layer is None:
        return share * flash
    # Opacity, visibility and size are the same for every layer: with a small one they change less of the picture.
    common = len(parts) == 3 or parts[2] == "transform"
    weight = cat.layers[layer["type"]].coverage if common else 1.0
    return share * flash * weight * (1.0 if parts[2] == "opacity" else float(layer["opacity"]))


def _moved(scene: Mapping[str, Any], cat: Catalog) -> Iterator[tuple[bool, str, str, float, float]]:
    """(quick, target, mode, min, max) of every connection from the sound to something. Quick: it comes from something
    that happens (a beat, an onset), or follows within :data:`FAST_ATTACK_MS`. From a graph: unless the node before
    the last one is one that smooths."""
    for item in scene.get("mappings") or ():
        if item["enabled"]:
            kind = cat.sources.get(item["source"], {}).get("kind")
            quick = kind == EVENT or item["attack"] < FAST_ATTACK_MS
            yield quick, item["target"], item["mode"], float(item["min"]), float(item["max"])
    graph = scene.get("graph") or {}
    nodes = {n["id"]: n for n in graph.get("nodes") or ()}
    for edge in graph.get("edges") or ():
        node, before = nodes[_node(edge["to"])], nodes[_node(edge["from"])]
        target = node["params"].get(TARGET)
        if not target:
            continue
        smooth = before["type"] == SMOOTH and _node_value(before, "attack", cat) >= FAST_ATTACK_MS
        if any(port.get("type") == "color" for port in cat.nodes[node["type"]].inputs.values()):
            yield not smooth, target, "set", 0.0, 1.0
        else:
            low, high = (_node_value(node, key, cat) for key in ("min", "max"))
            yield not smooth, target, str(node["params"].get("mode", "set")), low, high


def _node_value(node: Mapping[str, Any], key: str, cat: Catalog) -> float:
    default = cat.nodes[node["type"]].params.get(key, {}).get("default", 0)
    return float(node["params"].get(key, default))


def _scene_floor(scene: Mapping[str, Any], cat: Catalog) -> tuple[int, int]:
    shown = [item for item in scene["layers"] if item["visible"]]
    effects = [*(scene.get("effects") or ()), *(e for item in shown for e in item.get("effects") or ())]
    kinds = [
        *(cat.layers[item["type"]] for item in shown),
        *(cat.effects[e["type"]] for e in effects if e["enabled"]),
    ]
    flashing = max((FLASHING.index(k.flashing) for k in kinds), default=0)
    motion = max((MOTION.index(k.motion) for k in kinds), default=0)
    total, shaken = 0.0, False
    for quick, target, mode, start, end in _moved(scene, cat):
        shaken = shaken or target == "camera.shake"
        total += _swing(scene, cat, target, mode, start, end) if quick else 0.0
    total = math.floor(total * 1e4 + 0.5) / 1e4  # rounded, so that both languages agree at the edge
    if total >= MILD_AT:
        flashing = max(flashing, FLASHING.index("strong" if total >= STRONG_AT else "mild"))
    if scene.get("speed", 1) > FAST_SPEED or shaken:
        motion = min(motion + 1, len(MOTION) - 1)
    return flashing, motion


def floor(document: Mapping[str, Any], catalog: Catalog | None = None) -> tuple[str, str]:
    """(flashing, motion): the least a checked document has to say about itself. The scene that is drawn without WebGL
    counts too."""
    cat = catalog or catalog_module.catalog()
    found = [_scene_floor(document[name], cat) for name in ("scene", "fallback") if document.get(name)]
    flashing = max((f for f, _ in found), default=0)
    return FLASHING[flashing], MOTION[max((m for _, m in found), default=0)]


# --- what it needs ------------------------------------------------------------------------------------------------------------


def requirements(document: Mapping[str, Any], catalog: Catalog | None = None) -> Object:
    """What a browser needs for all of it, and what it rests on. ``backends``: those that draw every visible layer;
    ``cost``: 100 is what the balanced profile allows at 1080p; ``code``: it has shader text of its own; ``images``;
    ``sources``: what of the sound moves it; ``groups``: the kinds of layers in it (text, artwork, video …). Worked out,
    never believed."""
    cat = catalog or catalog_module.catalog()
    scene = document["scene"]
    kinds = [cat.layers[item["type"]] for item in scene["layers"] if item.get("visible", True)]
    effects = [cat.effects[e["type"]] for e in scene.get("effects") or () if e.get("enabled", True)]
    drawn = [*kinds, *effects]
    backends = [b for b in ("webgl2", "canvas2d", "lite") if all(b in k.backends for k in drawn)]
    if document.get("fallback") and "canvas2d" not in backends:
        backends.append("canvas2d")
    sources = {m["source"] for m in scene.get("mappings") or () if m.get("enabled", True)}
    nodes = (scene.get("graph") or {}).get("nodes") or ()
    # nodes of a kind of sound are called like it (beat, onset, band), one for the others has it as its parameter
    sources |= {str(n["params"].get("source") or n["type"]) for n in nodes} & cat.sources.keys()
    return {
        "backends": backends,
        "cost": round(sum(k.cost for k in drawn), 1),
        "code": next(code_of(document), None) is not None,
        "images": len(_pictures(document)),
        "sources": sorted(sources),
        "groups": sorted({k.group for k in kinds if k.group}),
    }


def _params(document: Mapping[str, Any]) -> Iterator[tuple[str, Mapping[str, Spec], Object]]:
    """(path, specs, values) of every set of parameters in a checked document."""
    cat = catalog_module.catalog()
    for name in ("scene", "fallback"):
        scene = document.get(name)
        if not scene:
            continue
        yield f"{name}.background", cat.background, scene.get("background") or {}
        for i, effect in enumerate(scene.get("effects") or ()):
            yield f"{name}.effects.{i}.params", cat.effects[effect["type"]].params, effect["params"]
        for layer in scene.get("layers") or ():
            at = f"{name}.layers.{layer['id']}"
            yield f"{at}.params", cat.layers[layer["type"]].params, layer["params"]
            for i, effect in enumerate(layer.get("effects") or ()):
                yield f"{at}.effects.{i}.params", cat.effects[effect["type"]].params, effect["params"]


def code_of(document: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """(path, text) of the shader code in a checked document."""
    for path, specs, values in _params(document):
        for key, value in values.items():
            if value and specs[key]["type"] == "code":
                yield f"{path}.{key}", value


def _asset(spec: Spec, value: Any) -> str | None:
    """The id of the picture a value names."""
    found = spec["type"] == "image" and isinstance(value, str) and value.startswith("asset:")
    return value.removeprefix("asset:") if found else None


def _pictures(document: Mapping[str, Any]) -> set[str]:
    """What it calls the pictures it uses, also those inside a file."""
    named = (
        _asset(specs[key], value) for _, specs, values in _params(document) for key, value in values.items()
    )
    return {name for name in named if name}


def asset_ids(document: Mapping[str, Any]) -> set[uuid.UUID]:
    """The pictures (``visualizer_images``) a checked document uses. Of a file with pictures inside: none."""
    found = set()
    for name in _pictures(document):
        with suppress(ValueError):
            found.add(uuid.UUID(name))
    return found


def replace_assets(document: Mapping[str, Any], names: Mapping[str, str | None]) -> Object:
    """A copy with its pictures renamed (id → id; None: taken out): for an import that stores them, an export that puts
    them back in and a copy for somebody else. Ids that aren't in ``names`` stay."""
    copy = deepcopy(dict(document))
    for _, specs, values in _params(copy):
        for key, value in list(values.items()):
            ident = _asset(specs[key], value)
            if ident is not None and ident in names:
                values[key] = f"asset:{names[ident]}" if names[ident] else ""
    return copy


# --- the way in ----------------------------------------------------------------------------------------------------------------


def value(spec: Spec, raw: Any, path: str) -> Any:
    """One value checked against a ``ParamSpec``, outside a document (a control, a keyframe). ValidationFailed under
    ``path``."""
    walk = _Walk(catalog_module.catalog(), "refs")
    try:
        return walk.value(spec, raw, path)
    except _Refused:
        raise ValidationFailed(walk.problems) from None


def check(raw: Any, *, assets: Assets = "refs", at: str = "document") -> Checked:
    """A document that may be stored, or ValidationFailed with a path per problem (under ``at``). ``assets``: whether
    pictures are named (``asset:<uuid>``, in the app) or inside the document (a file): who takes a file stores them and
    calls :func:`replace_assets`. Whether the pictures it names are this person's isn't asked here."""
    walk = _Walk(catalog_module.catalog(), assets)
    document: Object = {}
    try:
        try:
            storable(raw)
        except ValueError as exc:
            raise walk.refuse("", str(exc)) from exc
        document = walk.document(raw)
        bare = {k: v for k, v in document.items() if k != "assets"}
        size = len(json.dumps(bare, ensure_ascii=False, separators=(",", ":")).encode())
        most = walk.catalog.limits["document_bytes"]
        if size > most:
            raise walk.refuse(
                "", f"is too large ({size // 1024} KB, at most {most // 1024} KB without pictures)"
            )
    except _Refused:
        pass
    if walk.problems:
        raise ValidationFailed({f"{at}.{path}" if path else at: said for path, said in walk.problems.items()})
    says = document["accessibility"]
    return Checked(document, walk.notes, says["flashing"], says["motion"], requirements(document))
