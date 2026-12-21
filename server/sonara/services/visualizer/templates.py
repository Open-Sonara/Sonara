"""What the Visualizer takes from the registry or a file of a template: the kinds ``visualizer_preset``,
``visualizer_collection``, ``visualizer_timeline`` and ``visualizer_overlay``. ``services/templates.py`` knows their names and
permission and asks here for the rest; ``packages`` says what is installed, updates it and takes it away.

A kind registers itself with how a file is checked and how it's installed::

    templates.register("visualizer_timeline", check=read_file, install=install)

``check(content)`` raises ValidationFailed for a file this server doesn't take (nothing is stored then), ``install(db, user,
content, package)`` makes or refreshes what the person gets and returns what it did (``{"timeline_id": …, "name": …}``). A kind
nobody registered is refused with a sentence, so a package can't be installed halfway. More, when a kind has it:

* ``facts(content)``: what somebody wants to know before installing: ``{"flashing": …, "motion": …, "requirements": …}``.
* ``installed(db, user)``: what of this kind the person installed, as :class:`Installed`.
* ``remove(db, user, package_id)``: take away what a package installed; how many things that were.

**Presets**: one row per person and package (``ref``). Installing again, or a newer version, replaces what was published and
puts the person's changes back on top (``overrides``); what no longer fits is told as ``lost``. **Collections** come with
their own presets in the same file; these are rows named ``<package>#<key>`` that come, change and go with the collection.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed, VisualizerDisabled
from sonara.models import User, VisualizerPreset
from sonara.services.visualizer import (
    config,
    documents,
    images,
    overrides,
    preferences,
    presets,
    refs,
    registry,
    vault,
)

__all__ = [
    "Installed",
    "Kind",
    "Package",
    "apply",
    "facts",
    "install_preset",
    "kind",
    "kinds",
    "register",
    "validate",
]


@dataclass(frozen=True, slots=True)
class Package:
    """What is installed: the id and version of the package, the name it gets here and the one it was published under."""

    ref: str
    version: str
    name: str
    published: str = ""


@dataclass(frozen=True, slots=True)
class Installed:
    """Something a package made. ``ids`` name it for a client (``preset_ref``, ``collection_id`` …); ``changed``: the person
    changed it; ``part_of_module``: it comes and goes with a module."""

    package: str
    version: str | None
    kind: str
    name: str
    ids: Mapping[str, str] = field(default_factory=dict)
    changed: bool = False


Check = Callable[[dict[str, Any]], None]
Install = Callable[[Session, User, dict[str, Any], Package], dict[str, Any]]
Facts = Callable[[dict[str, Any]], dict[str, Any]]
Listed = Callable[[Session, User], list[Installed]]
Remove = Callable[[Session, User, str], int]


@dataclass(frozen=True, slots=True)
class Kind:
    check: Check
    install: Install
    facts: Facts | None = None
    installed: Listed | None = None
    remove: Remove | None = None


_KINDS: dict[str, Kind] = {}


def register(
    kind: str, *, check: Check, install: Install, facts: Facts | None = None, installed: Listed | None = None,
    remove: Remove | None = None,
) -> None:  # fmt: skip
    if kind in _KINDS:
        raise RuntimeError(f"{kind} is registered twice")
    _KINDS[kind] = Kind(check, install, facts, installed, remove)


def kinds() -> list[str]:
    """The kinds that can be installed."""
    registry.load()
    return sorted(_KINDS)


def kind(name: str) -> Kind:
    registry.load()
    if name not in _KINDS:
        raise ValidationFailed({"template.kind": ["this version of Sonara can't install these yet"]})
    return _KINDS[name]


def validate(kind_name: str, content: dict[str, Any]) -> None:
    """ValidationFailed for a file this server doesn't take."""
    kind(kind_name).check(content)


def facts(kind_name: str, content: dict[str, Any]) -> dict[str, Any] | None:
    """What a file of this kind says about itself, worked out from what is in it. None: the kind has nothing to say."""
    known = kind(kind_name).facts
    return known(content) if known is not None else None


def apply(db: Session, user: User, kind_name: str, content: dict[str, Any], *, name: str, ref: str, version: str,
          published: str = "") -> dict[str, Any]:  # fmt: skip
    """Install one. The permission was asked for already (``templates.PERMISSIONS``)."""
    if not config.enabled(db):
        raise VisualizerDisabled("The Visualizer is turned off on this server.", details={"reason": "server"})
    if not preferences.get(db, user).enabled:
        raise VisualizerDisabled("You turned the Visualizer off.", details={"reason": "person"})
    package = Package(ref, version, name, published or name)
    return {"kind": kind_name, **kind(kind_name).install(db, user, content, package)}


# --- presets --------------------------------------------------------------------------------------------------------------


def read_preset(content: Any, at: str = "template.content") -> documents.Checked:
    """A published preset, its pictures still inside."""
    return documents.check(content, assets="embedded", at=at)


def install_preset(
    db: Session, user: User, published: documents.Checked, package: Package, *, origin: str = "template"
) -> tuple[VisualizerPreset, list[str]]:
    """The person's row of a package, new or refreshed, and the paths of their changes that no longer fit. ``published``:
    checked; pictures inside it are stored as this person's."""
    published = images.take_in(db, user, published)
    presets.lock_person(db, user.id)
    stmt = select(VisualizerPreset).where(
        VisualizerPreset.user_id == user.id, VisualizerPreset.ref == package.ref
    )
    row = db.scalar(stmt.with_for_update())
    if row is None:
        row, _ = presets.create(db, user, None, checked=published, origin=origin, ref=package.ref,
                                ref_version=package.version, base=published.document)  # fmt: skip
        return row, []
    wanted = row.overrides
    document, lost = overrides.apply(published.document, wanted)
    try:
        checked = documents.check(document)
    except ValidationFailed:
        # together they make no valid preset: the published one wins, and the person is told what is gone
        checked, lost = published, overrides.paths(wanted)
    if (checked.document, published.document) == (
        row.document,
        row.base,
    ) and row.ref_version == package.version:
        return row, []
    presets.check_images(db, user, checked.document)
    vault.captured(db, user, row, summary=f"Before version {package.version} was installed", significant=True)
    presets.fill(row, checked)
    row.base, row.ref_version, row.origin = published.document, package.version, origin
    row.overrides = overrides.diff(row.base, row.document) or None
    row.version += 1
    db.flush()
    db.refresh(row)
    presets.told(db, user.id, "presets", preset_ref=refs.to_row(row.id), version=row.version)
    return row, lost


def _check_preset(content: dict[str, Any]) -> None:
    read_preset(content)


def _preset_facts(content: dict[str, Any]) -> dict[str, Any]:
    checked = read_preset(content)
    return {"category": checked.meta["category"], "flashing": checked.flashing, "motion": checked.motion,
            "requirements": checked.requirements}  # fmt: skip


def _install_preset(db: Session, user: User, content: dict[str, Any], package: Package) -> dict[str, Any]:
    published = read_preset(content)
    published.document["meta"]["name"] = package.published
    row, lost = install_preset(db, user, published, package)
    if package.name not in (package.published, row.name):  # a name of their own is a change of theirs
        row, _ = presets.update(
            db, user, refs.to_row(row.id), version=row.version, meta={"name": package.name}
        )
    ident: uuid.UUID = row.id
    return {"preset_id": str(ident), "preset_ref": refs.to_row(ident), "name": row.name, "lost": lost}


def _installed_presets(db: Session, user: User) -> list[Installed]:
    model = VisualizerPreset
    stmt = select(model.id, model.ref, model.ref_version, model.name, model.overrides.is_not(None)).where(
        model.user_id == user.id,
        model.origin == "template",
        model.ref.is_not(None),
        model.ref.not_like("%#%"),
    )
    return [Installed(ref, version, "visualizer_preset", name, {"preset_ref": refs.to_row(ident)}, changed)
            for ident, ref, version, name, changed in db.execute(stmt.order_by(model.name, model.id)) if ref]  # fmt: skip


def _remove_preset(db: Session, user: User, package_id: str) -> int:
    model = VisualizerPreset
    stmt = select(model.id).where(
        model.user_id == user.id, model.origin == "template", model.ref == package_id
    )
    found = list(db.scalars(stmt))
    for ident in found:
        presets.delete(db, user, refs.to_row(ident))
    return len(found)


register("visualizer_preset", check=_check_preset, install=_install_preset, facts=_preset_facts,
         installed=_installed_presets, remove=_remove_preset)  # fmt: skip
