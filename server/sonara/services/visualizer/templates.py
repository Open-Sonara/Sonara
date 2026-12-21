"""What the Visualizer takes from the registry: the template kinds ``visualizer_preset``, ``visualizer_collection``,
``visualizer_timeline`` and ``visualizer_overlay``. ``services/templates.py`` knows their names and permission and asks here
for the rest.

A kind registers itself with how a file is checked and how it's installed::

    templates.register("visualizer_collection", check=read_file, install=install)

``check(content)`` raises ValidationFailed for a file this server doesn't take (nothing is stored then), ``install(db, user,
content, package)`` makes or refreshes what the person gets and returns what it did (``{"collection_id": …, "name": …}``). A kind
nobody registered is refused with a sentence, so a package can't be installed halfway.

**Presets** (here): one row per person and package (``ref``). Installing again, or a newer version, replaces what was
published and puts the person's changes back on top (``overrides``); what no longer fits is told as ``lost``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed, VisualizerDisabled
from sonara.models import User, VisualizerPreset
from sonara.services.visualizer import config, documents, overrides, preferences, presets, refs, registry

__all__ = ["Package", "apply", "install_preset", "kinds", "register", "validate"]


@dataclass(frozen=True, slots=True)
class Package:
    """What is installed: the id and version of the package, and the name it gets here."""

    ref: str
    version: str
    name: str


Check = Callable[[dict[str, Any]], None]
Install = Callable[[Session, User, dict[str, Any], Package], dict[str, Any]]
_KINDS: dict[str, tuple[Check, Install]] = {}


def register(kind: str, *, check: Check, install: Install) -> None:
    if kind in _KINDS:
        raise RuntimeError(f"{kind} is registered twice")
    _KINDS[kind] = (check, install)


def kinds() -> list[str]:
    """The kinds that can be installed."""
    registry.load()
    return sorted(_KINDS)


def _kind(name: str) -> tuple[Check, Install]:
    registry.load()
    if name not in _KINDS:
        raise ValidationFailed({"template.kind": ["this version of Sonara can't install these yet"]})
    return _KINDS[name]


def validate(kind: str, content: dict[str, Any]) -> None:
    """ValidationFailed for a file this server doesn't take."""
    _kind(kind)[0](content)


def apply(db: Session, user: User, kind: str, content: dict[str, Any], *, name: str, ref: str,
          version: str) -> dict[str, Any]:  # fmt: skip
    """Install one. The permission was asked for already (``templates.PERMISSIONS``)."""
    if not config.enabled(db):
        raise VisualizerDisabled("The Visualizer is turned off on this server.", details={"reason": "server"})
    if not preferences.get(db, user).enabled:
        raise VisualizerDisabled("You turned the Visualizer off.", details={"reason": "person"})
    return {"kind": kind, **_kind(kind)[1](db, user, content, Package(ref, version, name))}


# --- presets --------------------------------------------------------------------------------------------------------------


def _bare(content: dict[str, Any], at: str) -> documents.Checked:
    """A published preset without pictures. Taking pictures in belongs to who stores them (images)."""
    checked = documents.check(content, assets="embedded", at=at)
    if checked.document.get("assets"):
        raise ValidationFailed({f"{at}.assets": ["presets with pictures can't be installed yet"]})
    return checked


def install_preset(
    db: Session, user: User, published: documents.Checked, package: Package, *, origin: str = "template"
) -> tuple[VisualizerPreset, list[str]]:
    """The person's row of a package, new or refreshed, and the paths of their changes that no longer fit. ``published``:
    checked, its pictures stored as this person's (``asset:<uuid>``)."""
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
    presets.check_images(db, user, checked.document)
    presets.fill(row, checked)
    row.base, row.ref_version, row.origin = published.document, package.version, origin
    row.overrides = overrides.diff(row.base, row.document) or None
    row.version += 1
    db.flush()
    db.refresh(row)
    presets.told(db, user.id, "presets", preset_ref=refs.to_row(row.id), version=row.version)
    return row, lost


def _check_preset(content: dict[str, Any]) -> None:
    _bare(content, "template.content")


def _install_preset(db: Session, user: User, content: dict[str, Any], package: Package) -> dict[str, Any]:
    published = _bare(content, "template.content")
    published.document["meta"]["name"] = package.name
    row, lost = install_preset(db, user, published, package)
    ident: uuid.UUID = row.id
    return {"preset_id": str(ident), "preset_ref": refs.to_row(ident), "name": row.name, "lost": lost}


register("visualizer_preset", check=_check_preset, install=_install_preset)
