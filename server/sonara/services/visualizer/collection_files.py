"""Collections as files (``<name>.sonara-visualizer-collection.json``) and as packages of the registry::

    {"format": "sonara.visualizer.collection", "version": 1, "name": "Evenings", "description": "…",
     "items": [{"preset": "builtin:aurora", "weight": 1}, {"preset": "night-drive", "weight": 3}],
     "order": "weighted", "switch": {"on": "time", "seconds": 300}, "transition": {"type": "crossfade", "duration": 2},
     "device_types": ["tv"],
     "presets": {"night-drive": {…a preset document with its pictures inside…}}}

An item names a preset that comes with Sonara, or a key of ``presets``. No id of anything on a server is in it: which
devices and themes it played on stays behind. What this version doesn't have (a built-in preset of a newer one) is left out
and noted, everything else has to be right before anything is kept.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.text import storable
from sonara.models import User, VisualizerCollection, VisualizerPreset
from sonara.models.visualizer import FLASHING, MOTION
from sonara.services.library.text import fold
from sonara.services.visualizer import (
    catalog,
    collections,
    documents,
    images,
    portable,
    presets,
    refs,
    registry,
    templates,
    vault,
)
from sonara.services.visualizer.preferences import problems

__all__ = ["FORMAT", "MAX_PRESETS", "Read", "export", "import_file", "install", "read_file"]

FORMAT, VERSION = "sonara.visualizer.collection", 1
MAX_PRESETS = 60  # inside one file
_KEY = r"^[a-z0-9][a-z0-9_-]{0,39}$"
_ROOM = 64 * 1024  # of the largest body, for what is around the presets


class _Tolerant(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class _Item(_Tolerant):
    preset: str = Field(max_length=60)
    weight: int = Field(default=1, ge=1, le=10)


class _File(_Tolerant):
    format: Literal["sonara.visualizer.collection"]
    version: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    items: list[_Item] = Field(max_length=collections.MAX_ITEMS)
    order: Literal["sequential", "random", "weighted"] = "sequential"
    switch: collections.Switch = Field(default_factory=collections.Switch)
    transition: collections.Transition | None = None
    device_types: list[collections.DeviceType] = Field(default_factory=list, max_length=20)
    presets: dict[Annotated[str, Field(pattern=_KEY)], dict[str, Any]] = Field(
        default_factory=dict, max_length=MAX_PRESETS
    )

    @model_validator(mode="after")
    def _named(self) -> _File:
        seen: set[str] = set()
        for n, item in enumerate(self.items):
            if item.preset in seen:
                raise ValueError(f"items.{n} is there twice: give it a weight instead")
            seen.add(item.preset)
            if item.preset not in self.presets and not item.preset.startswith(refs.builtin("")):
                raise ValueError(f"items.{n} names {item.preset!r}, which isn't among its presets")
        return self


@dataclass(frozen=True, slots=True)
class Read:
    """A file that may be kept. ``presets``: checked, their pictures still inside."""

    name: str
    description: str
    items: list[tuple[str, int]]  # (built-in reference or key, weight)
    settings: dict[str, Any]  # what the config has besides
    presets: dict[str, documents.Checked]
    notes: list[documents.Note]


def read_file(raw: Any, at: str = "collection") -> Read:
    """ValidationFailed with a path per problem."""
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise ValidationFailed({f"{at}.format": [f"this isn't a collection of the Visualizer (its format has to be {FORMAT!r})"]})  # fmt: skip
    if isinstance(raw.get("version"), int) and raw["version"] > VERSION:
        raise ValidationFailed({f"{at}.version": ["was made with a newer version of Sonara: update this server to use it"]})  # fmt: skip
    try:
        storable(raw)
        file = _File.model_validate(raw)
    except ValidationError as exc:
        found = (problems(exc).details or {})["fields"]
        raise ValidationFailed({at if k == "settings" else f"{at}.{k}": v for k, v in found.items()}) from exc
    except ValueError as exc:
        raise ValidationFailed({at: [str(exc)]}) from exc
    notes = [documents.Note(str(k)[:60], "dropped", "isn't known here and was left out")
             for k in raw if k not in _File.model_fields][:20]  # fmt: skip
    items = []
    for n, item in enumerate(file.items):
        if item.preset not in file.presets and catalog.builtin(item.preset.partition(":")[2]) is None:
            notes.append(documents.Note(f"items.{n}", "dropped", f"{item.preset} doesn't come with this version of Sonara"))  # fmt: skip
            continue
        items.append((item.preset, item.weight))
    checked: dict[str, documents.Checked] = {}
    wrong: dict[str, list[str]] = {}
    used = {key for key, _ in items}
    for key, document in file.presets.items():
        if key not in used:
            continue  # nobody would ever see it
        try:
            checked[key] = documents.check(document, assets="embedded", at=f"{at}.presets.{key}")
        except ValidationFailed as exc:
            wrong |= (exc.details or {})["fields"]
    if wrong:
        raise ValidationFailed(dict(list(wrong.items())[: documents.MAX_PROBLEMS]))
    for key, found_ in checked.items():
        notes += [replace(n, path=f"presets.{key}.{n.path}") for n in found_.notes]
    if not items:
        raise ValidationFailed({f"{at}.items": ["has no preset this server can use"]})
    settings = file.model_dump(mode="json", include={"order", "switch", "transition", "device_types"})
    return Read(file.name, file.description, items, settings, checked, notes)


def _config(read: Read, named: Mapping[str, str]) -> dict[str, Any]:
    items = {named.get(name, name): weight for name, weight in read.items}
    return {**read.settings, "items": [{"ref": ref, "weight": weight} for ref, weight in items.items()]}


# --- files ------------------------------------------------------------------------------------------------------------------


def import_file(
    db: Session, user: User, raw: Any, *, name: str | None = None
) -> tuple[VisualizerCollection, list[documents.Note]]:
    """Keep a file: its presets become the person's own (one they have already isn't made twice), and the collection."""
    read = read_file(raw)
    named: dict[str, str] = {}
    for key, checked in read.presets.items():
        stored = images.take_in(db, user, checked, at=f"collection.presets.{key}")
        there = portable.same(db, user, stored.document)
        if there is None:
            there, _ = presets.create(db, user, None, checked=stored, origin="import")
        named[key] = refs.to_row(there.id)
    row = collections.create(db, user, name=name or read.name, description=read.description, origin="import",
                             known=True, config=_config(read, named))  # fmt: skip
    return row, read.notes


def _key(name: str, taken: Mapping[str, Any]) -> str:
    plain = re.sub(r"[^a-z0-9]+", "-", fold(name)).strip("-")[:36].strip("-") or "preset"
    key, n = plain, 2
    while key in taken:
        key, n = f"{plain}-{n}", n + 1
    return key


def export(db: Session, user: User, collection_id: uuid.UUID) -> portable.File:
    """A collection with the presets in it. Those this person can't see (any more) are left out. Conflict when it's too large
    to be taken in again anywhere."""
    seen = collections.get(db, user, collection_id)
    known = collections.look_up(db, user, seen.config.refs, whole=True)
    items: list[dict[str, Any]] = []
    inside: dict[str, Any] = {}
    # Counted before any picture is made smaller: that is the work, and a file this large can't be taken in anyway.
    stored = [
        found
        for item in seen.config.items
        if (found := known.get(item.ref)) is not None and found.row is not None
    ]
    if len(stored) > MAX_PRESETS:
        raise Conflict(
            f"A file holds at most {MAX_PRESETS} presets besides those that come with Sonara.",
            details={"reason": "too_large", "limit": MAX_PRESETS},
        )
    pictured = sum(bool(documents.asset_ids(f.document)) for f in known.values() if f.row is not None)
    room = min(catalog.catalog().limits["asset_bytes"], 2_000_000 // max(1, pictured))
    made: images.Made = {}  # presets that share pictures: each is made smaller once
    for item in seen.config.items:
        found = known.get(item.ref)
        if found is None:
            continue
        name = item.ref
        if found.row is not None:
            name = _key(found.name, inside)
            inside[name] = images.put_in(db, found.document, most=room, made=made)
        items.append({"preset": name, "weight": item.weight})
    settings = seen.config.model_dump(mode="json", include={"order", "switch", "transition", "device_types"})
    value = {"format": FORMAT, "version": VERSION, "name": seen.row.name, "description": seen.row.description,
             "items": items, **settings, "presets": inside}  # fmt: skip
    file = portable.as_file(value, portable.filename(seen.row.name, "visualizer-collection"))
    if len(file.data) > registry.BODY_IMPORT - _ROOM:
        raise Conflict("With its presets and their pictures this collection is too large for a file. Export its presets one "
                       "by one, or make a smaller collection.", details={"reason": "too_large"})  # fmt: skip
    return file


# --- packages ---------------------------------------------------------------------------------------------------------------


def _part(package_id: str, key: str) -> str:
    return f"{package_id}#{key}"


def _parts(db: Session, user: User, package_id: str) -> list[VisualizerPreset]:
    """The presets a package's collection brought."""
    model, start = VisualizerPreset, _part(package_id, "")
    stmt = select(model).where(model.user_id == user.id, model.ref.startswith(start, autoescape=True))
    return list(db.scalars(stmt.order_by(model.id)))


def install(db: Session, user: User, content: dict[str, Any], package: templates.Package) -> dict[str, Any]:
    """The collection of a package, new or refreshed, with its presets. The person's changes to it stay."""
    read = read_file(content, "template.content")
    named, lost = {}, []
    for key, checked in read.presets.items():
        name = str(checked.meta["name"])
        made, gone = templates.install_preset(
            db, user, checked, templates.Package(_part(package.ref, key), package.version, name, name)
        )
        named[key] = refs.to_row(made.id)
        lost += [f"presets.{key}.{path}" for path in gone]
    for old in _parts(db, user, package.ref):  # what the new version no longer has is the person's now
        if old.ref not in {_part(package.ref, key) for key in read.presets}:
            old.ref, old.ref_version, old.base, old.overrides, old.origin = None, None, None, None, "import"
    # where it could play by itself is a suggestion (``facts``): nothing takes over somebody's television by being installed
    config = collections.read_config({**_config(read, named), "device_types": []}).model_dump(mode="json")
    published = collections.state_of(package.published, read.description, config)
    model = VisualizerCollection
    stmt = select(model).where(model.user_id == user.id, model.ref == package.ref)
    row = db.scalar(stmt.with_for_update())
    if row is None:
        row = collections.create(db, user, name=package.published, description=read.description, origin="template",
                                 known=True, config=config, ref=package.ref, ref_version=package.version,
                                 base=published)  # fmt: skip
    else:
        vault.captured(
            db, user, row, summary=f"Before version {package.version} was installed", significant=True
        )
        lost += collections.refresh(db, row, published, keep=collections.changed(row))
        row.ref_version, row.origin = package.version, "template"
        row.version += 1
        db.flush()
        db.refresh(row)
        collections._tell(db, row)
    if package.name not in (package.published, row.name):
        row = collections.update(db, user, row.id, version=None, name=package.name)
    return {"collection_id": str(row.id), "name": row.name, "presets": len(read.presets), "lost": lost,
            "notes": [n.as_dict() for n in read.notes]}  # fmt: skip


def _facts(content: dict[str, Any]) -> dict[str, Any]:
    read = read_file(content, "template.content")
    own = [(c.flashing, c.motion, c.requirements) for c in read.presets.values()]
    for name, _ in read.items:
        entry = None if name in read.presets else catalog.builtin(name.partition(":")[2])
        if entry is not None:
            found = presets.Found(name, entry=entry)
            own.append((found.flashing, found.motion, found.requirements))
    needs = [r for _, _, r in own]
    return {
        "flashing": max((f for f, _, _ in own), key=FLASHING.index),
        "motion": max((m for _, m, _ in own), key=MOTION.index),
        "requirements": {
            "backends": [b for b in ("webgl2", "canvas2d", "lite") if all(b in r["backends"] for r in needs)],
            "cost": max(r["cost"] for r in needs),
            "code": any(r["code"] for r in needs),
            "images": sum(r["images"] for r in needs),
            "sources": sorted({s for r in needs for s in r["sources"]}),
            "groups": sorted({g for r in needs for g in r["groups"]}),
        },
        "presets": [str(c.meta["name"]) for c in read.presets.values()],
        "device_types": read.settings["device_types"],
        "builtin": [name for name, _ in read.items if name not in read.presets],
        "notes": [n.as_dict() for n in read.notes],
    }


def _installed(db: Session, user: User) -> list[templates.Installed]:
    model = VisualizerCollection
    stmt = select(model).where(model.user_id == user.id, model.origin == "template", model.ref.is_not(None))
    return [templates.Installed(row.ref, row.ref_version, "visualizer_collection", row.name,
                                {"collection_id": str(row.id)}, bool(collections.changed(row)))
            for row in db.scalars(stmt.order_by(model.name, model.id)) if row.ref]  # fmt: skip


def _remove(db: Session, user: User, package_id: str) -> int:
    model = VisualizerCollection
    stmt = select(model.id).where(
        model.user_id == user.id, model.origin == "template", model.ref == package_id
    )
    found = list(db.scalars(stmt))
    if not found:
        return 0
    for ident in found:
        collections.delete(db, user, ident)
    parts = _parts(db, user, package_id)
    for preset in parts:
        presets.delete(db, user, refs.to_row(preset.id))
    return len(found) + len(parts)


def _check(content: dict[str, Any]) -> None:
    read_file(content, "template.content")


templates.register("visualizer_collection", check=_check, install=install, facts=_facts, installed=_installed,
                   remove=_remove)  # fmt: skip
