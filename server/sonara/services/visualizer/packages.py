"""Installed packages: what somebody took from the registry or a file, which of it has a newer version, updating it, going
back to what was published, and taking it away again.

Whether there is a newer version is read from the directories as Sonara fetched them last (``modules/registry.cached``):
showing a list asks nobody. Only an update or a look at a package downloads it, checked like every release.

An update keeps what the person changed (``overrides``). :class:`Update` says what the new version brings (``changes``) and what
of theirs no longer fits (``lost``); with ``dry_run`` everything is worked out and nothing is kept.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.models import User, VisualizerCollection, VisualizerPreset
from sonara.services import templates as template_service
from sonara.services.modules import manifest as mf
from sonara.services.modules import registry as directories
from sonara.services.visualizer import (
    changes,
    collections,
    documents,
    overrides,
    presets,
    refs,
    templates,
    vault,
)

logger = logging.getLogger(__name__)

__all__ = ["Update", "check_file", "collection_changes", "install_file", "installed", "latest", "newer", "remove", "reset_preset",
           "update_collection", "update_preset"]  # fmt: skip


# --- which versions there are -------------------------------------------------------------------------------------------------


@lru_cache(maxsize=4)
def _read(raw: str) -> dict[str, str]:
    """Package id → the newest version of it this server can use."""
    found = {}
    for entry in directories.entries(json.loads(raw), "templates"):
        best = (
            directories.latest_compatible(entry)
            if str(entry.get("kind", "")).startswith("visualizer_")
            else None
        )
        if best is not None:
            found[str(entry["id"])] = str(best["version"])
    return found


def latest() -> Mapping[str, str]:
    """The newest usable version of each package, as the directories said last. Empty when nobody looked yet, or when
    no directory is configured."""
    try:
        states = {k: {"templates": v.get("templates") or []} for k, v in directories.cached().items()}
        return _read(json.dumps(states, sort_keys=True)) if states else {}
    except Exception:  # Redis is away, or it holds another version's answer: a list is worth more than a hint
        logger.warning("couldn't read the directories' last answer", exc_info=True)
        return {}


def package_of(ref: str | None) -> str | None:
    """The package of a ``ref``: ``io.github.ana.evening#night`` is a preset in the collection ``io.github.ana.evening``."""
    return ref.partition("#")[0] if ref else None


def newer(ref: str | None, version: str | None, known: Mapping[str, str]) -> str | None:
    """The version an installed one can be updated to."""
    there = known.get(package_of(ref) or "")
    if not there or not version:
        return None
    try:
        return there if mf.parse_version(there) > mf.parse_version(version) else None
    except ValueError:
        return None


def installed(db: Session, user: User) -> list[templates.Installed]:
    """Everything this person installed for the Visualizer."""
    found: list[templates.Installed] = []
    for name in templates.kinds():
        listed = templates.kind(name).installed
        found += listed(db, user) if listed is not None else []
    return found


# --- files without the registry -------------------------------------------------------------------------------------------------


def _manifest(raw: Any) -> template_service.TemplateManifest:
    manifest = template_service.validate(raw)
    if not manifest.kind.startswith("visualizer_"):
        raise Conflict("This template isn't for the Visualizer. You can use it on the Templates page.",
                       details={"reason": "other_kind", "kind": manifest.kind})  # fmt: skip
    return manifest


def check_file(db: Session, user: User, raw: Any) -> dict[str, Any]:
    """What a template file is and does, before anybody installs it."""
    manifest = _manifest(raw)
    here = next((i for i in installed(db, user) if (i.package, i.kind) == (manifest.id, manifest.kind)), None)
    return {
        **manifest.model_dump(mode="json", include={"id", "kind", "name", "version", "author", "license", "description",
                                                    "tags"}),
        "facts": templates.facts(manifest.kind, manifest.content),
        "installed_version": here.version if here is not None else None,
    }  # fmt: skip


def install_file(db: Session, user: User, raw: Any, *, name: str | None = None) -> dict[str, Any]:
    manifest = _manifest(raw)
    done = template_service.apply(db, user, manifest, name=name)
    return {"id": manifest.id, "version": manifest.version, **done}


def remove(db: Session, user: User, package_id: str) -> int:
    """Take away what a package installed for this person (it goes to the recycle bin). NotFound when there's nothing."""
    done = 0
    for name in templates.kinds():
        take = templates.kind(name).remove
        done += take(db, user, package_id) if take is not None else 0
    if not done:
        raise NotFound("You haven't installed this package.")
    return done


# --- updates ------------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Update:
    """``changes``: what is different from what was published before (``changes.between``). ``lost``: changes of the person
    that no longer fit. ``result``: whatever the caller made of the row while it was there."""

    previous_version: str | None
    version: str
    changes: list[dict[str, str]]
    lost: list[dict[str, str]]
    result: Any


def _release(
    ref: str | None, origin: str, version: str | None, kind: str
) -> template_service.TemplateManifest:
    what = "preset" if kind == "visualizer_preset" else "collection"
    if origin == "module":
        raise Conflict(f"This {what} is updated with its module.", details={"reason": "module"})
    if not ref or origin != "template":
        raise Conflict(f"This {what} wasn't installed from a package.", details={"reason": "not_installed"})
    if "#" in ref:
        raise Conflict("This preset belongs to a collection and is updated with it.",
                       details={"reason": "part_of_collection", "package": package_of(ref)})  # fmt: skip
    manifest: template_service.TemplateManifest = directories.template(ref, version)[0]
    if manifest.kind != kind:
        raise Conflict(f"The package {ref} isn't a {what} any more.", details={"reason": "other_kind"})
    return manifest


def _lost(document: Mapping[str, Any], paths: list[str]) -> list[dict[str, str]]:
    return [changes._said(document, path, "lost") for path in paths[: changes.MAX]]


def update_preset(
    db: Session, user: User, ref: str, *, version: str | None = None, dry_run: bool = False, show: Any = None
) -> Update:
    """Take another version of an installed preset (the newest this server can use). ``show(db)`` makes the answer while the
    new version is there: after a dry run nothing of it is left."""
    row = presets.own(db, user, ref)
    manifest = _release(row.ref, row.origin, version, "visualizer_preset")
    before, mine, had = dict(row.base or row.document), dict(row.document), row.ref_version
    assert row.ref is not None
    package = templates.Package(row.ref, manifest.version, manifest.name, manifest.name)
    savepoint = db.begin_nested()
    done = templates.kind("visualizer_preset").install(db, user, manifest.content, package)
    fresh = db.get(VisualizerPreset, row.id, populate_existing=True)
    assert fresh is not None
    found = Update(had, manifest.version, changes.between(before, fresh.base or fresh.document),
                   _lost(mine, done["lost"]), show(db) if show is not None else None)  # fmt: skip
    if dry_run:
        savepoint.rollback()
    else:
        savepoint.commit()
    return found


def update_collection(
    db: Session, user: User, collection_id: uuid.UUID, *, version: str | None = None, dry_run: bool = False,
    show: Any = None,
) -> Update:  # fmt: skip
    """Take another version of an installed collection, with the presets it brings."""
    row = collections.own(db, user, collection_id)
    manifest = _release(row.ref, row.origin, version, "visualizer_collection")
    before, had = dict(row.base or {}), row.ref_version
    assert row.ref is not None
    package = templates.Package(row.ref, manifest.version, manifest.name, manifest.name)
    savepoint = db.begin_nested()
    done = templates.kind("visualizer_collection").install(db, user, manifest.content, package)
    fresh = db.get(VisualizerCollection, row.id, populate_existing=True)
    assert fresh is not None
    found = Update(had, manifest.version, _collection_changes(before, fresh.base or {}),
                   [{"path": p, "code": "lost", "label": _words(p)} for p in done["lost"]][: changes.MAX],
                   show(db) if show is not None else None)  # fmt: skip
    if dry_run:
        savepoint.rollback()
    else:
        savepoint.commit()
    return found


_PARTS = {"name": "Name", "description": "Description", "items": "Presets", "order": "Order", "switch": "When it changes",
          "transition": "Transition", "device_types": "Devices", "devices": "Devices", "themes": "Themes",
          "presets": "A preset in it"}  # fmt: skip


def _words(path: str) -> str:
    return _PARTS.get(path.removeprefix("config.").partition(".")[0], "Settings")


def _collection_changes(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[dict[str, str]]:
    if not before or not after:
        return []
    found = overrides.diff(collections._keyed(before), collections._keyed(after))
    old = {i["ref"] for i in before["config"].get("items") or ()}
    listed = []
    for path in found.get("set") or {}:
        ref = path.removeprefix("config.items.") if path.startswith("config.items.") else None
        code = "added" if ref is not None and ref not in old and not ref.endswith(".weight") else "changed"
        listed.append({"path": path, "code": code, "label": _words(path)})
    listed += [{"path": p, "code": "removed", "label": _words(p)} for p in found.get("unset") or ()]
    listed += [{"path": p, "code": "moved", "label": _words(p)} for p in found.get("order") or {}]
    return listed[: changes.MAX]


def collection_changes(row: VisualizerCollection) -> list[dict[str, str]]:
    """What the person changed on an installed one, in words."""
    if row.base is None:
        return []
    return _collection_changes(row.base, collections.state_of(row.name, row.description, row.config))


# --- back to what was published ---------------------------------------------------------------------------------------------------


def reset_preset(
    db: Session, user: User, ref: str, *, version: int | None = None, paths: list[str] | None = None
) -> tuple[VisualizerPreset, list[documents.Note]]:
    """An installed preset as it was published, or only some of what the person changed (``paths`` of its ``changes``). All of
    it also puts the controls back. The state before is kept as an earlier version."""
    row = presets.own(db, user, ref)
    presets.current(row, version)
    if row.base is None:
        raise Conflict("Only an installed preset has a published version to go back to.",
                       details={"reason": "not_installed"})  # fmt: skip
    keep: dict[str, Any] = {}
    if paths is not None:
        gone = tuple(paths)
        below = tuple(f"{p}." for p in gone)
        for part, value in (row.overrides or {}).items():
            if part == "unset":
                keep[part] = [p for p in value if p not in gone and not p.startswith(below)]
            else:
                keep[part] = {p: v for p, v in value.items() if p not in gone and not p.startswith(below)}
    document, _ = overrides.apply(row.base, keep)
    checked = documents.check(document)
    presets.check_images(db, user, checked.document)
    vault.captured(db, user, row, summary="Before it was put back to the published version", significant=True)
    presets.fill(row, checked)
    row.overrides = overrides.diff(row.base, row.document) or None
    row.version += 1
    if paths is None:
        mark = presets.marks_of(db, user, [ref]).get(ref)
        if mark is not None and mark.overrides is not None:
            mark.overrides = None
    db.flush()
    db.refresh(row)
    presets.told(db, user.id, "presets", preset_ref=refs.to_row(row.id), version=row.version)
    return row, checked.notes
