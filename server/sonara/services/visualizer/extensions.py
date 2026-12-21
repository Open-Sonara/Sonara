"""What modules add to the Visualizer (Phase 44).

* **Presets** (``visualizer_extensions`` of kind ``presets``, permission ``visualizer:extend``): documents among the module's
  files. Sonara checks each one when the module is enabled, updated, reloaded or gets the permission (:func:`sync`), and
  keeps it as a row that belongs to the module's service account and that everybody here can use. A new version of the
  module replaces them in place, so collections, rules and favorites that name one go on working. While the module is off
  nobody sees them; removing the module removes them with its account.
* **Importers** (kind ``importer``): the module reads a file of another program and answers with a preset
  (:func:`read_file`). It gets the file's name and text, not who asks. Its answer is checked like any file somebody imports,
  and nothing is kept: the person looks at it and saves it, or doesn't.
* **Module visualizers**: custom components with the target ``visualizer`` (``ui:custom_code``), which can fill the whole stage
  in their sandboxed frame. They aren't presets: no layers, no palette, no safety limits of the engine, so a page shows them
  apart and says whose they are.

A module's code never runs in the page or in the server.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from importlib import import_module
from importlib.util import find_spec
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.text import plain_text
from sonara.models import Module, ModuleAsset, User, VisualizerPreset
from sonara.models.visualizer import REF_LENGTH
from sonara.services.modules import client
from sonara.services.modules import extensions as module_extensions
from sonara.services.modules import manifest as mf
from sonara.services.modules.service import granted
from sonara.services.visualizer import documents, presets, registry

logger = logging.getLogger("sonara.visualizer.extensions")

__all__ = ["ORIGIN", "Importer", "Read", "importers", "read_file", "sync", "visualizers"]

ORIGIN = "module"  # of the rows
VERSION = 1  # of the request an importer gets; goes up when it changes in a way modules must know
PATH = "/visualizer/{key}/import"
MAX_NAME = 200
MAX_NOTES, NOTE_LENGTH = 30, 300
_IMAGES = "sonara.services.visualizer.images"  # builder S1's store of pictures


def _extensions(module: Module, kind: str) -> list[dict[str, Any]]:
    found = (module.manifest or {}).get("visualizer_extensions") or []
    return [e for e in found if e.get("kind") == kind]


def _allowed(db: Session, module: Module) -> bool:
    return module.status == "enabled" and mf.VISUALIZER_PERMISSION in granted(db, module.id)


# --- presets a module brings along ------------------------------------------------------------------------------------------


def _ref(module: Module, key: str, path: str) -> str:
    """Names the same preset in every version of the module."""
    name = f"module:{module.id}/{key}/{path}"
    return (
        name
        if len(name) <= REF_LENGTH
        else f"module:{module.id}/{key}/{sha256(path.encode()).hexdigest()[:40]}"
    )


def _with_pictures(db: Session, owner: User, checked: documents.Checked) -> documents.Checked:
    """A checked file with its pictures stored as this account's (``images.take_in``)."""
    if not checked.document.get("assets"):
        return checked
    if find_spec(_IMAGES) is None:
        raise ValidationFailed({"assets": ["this version of Sonara can't keep a module's pictures yet"]})
    stored: documents.Checked = import_module(_IMAGES).take_in(db, owner, checked)
    return stored


def _first(exc: ValidationFailed) -> str:
    """The first problem of a document, with where it is."""
    fields = (exc.details or {}).get("fields") or {}
    path, said = next(iter(fields.items()), ("", [str(exc)]))
    return plain_text(f"{path}: {said[0]}" if path else said[0], 300)


def _shipped(module: Module) -> Iterator[tuple[str, str]]:
    """(reference, path) of every preset the manifest names."""
    for extension in _extensions(module, "presets"):
        for path in extension.get("files") or []:
            yield _ref(module, str(extension["key"]), path), path


def sync(db: Session, module: Module) -> list[str]:
    """Bring the module's presets in line with its state, its manifest and its files. Returns what didn't fit, a sentence
    each, for the module's log. A file that couldn't be downloaded leaves its preset as it was."""
    model = VisualizerPreset
    stmt = select(model).where(model.user_id == module.service_user_id, model.origin == ORIGIN)
    rows = {str(r.ref): r for r in db.scalars(stmt.with_for_update())} if module.service_user_id else {}
    owner = db.get(User, module.service_user_id) if module.service_user_id else None
    if owner is None or not _allowed(db, module):
        for row in rows.values():
            row.visibility = "private"  # the module's account is nobody who looks, so nobody sees them
        db.flush()
        return []
    wanted = dict(_shipped(module))
    files = select(ModuleAsset.path, ModuleAsset.data).where(
        ModuleAsset.module_id == module.id, ModuleAsset.path.in_(set(wanted.values()))
    )
    data = dict(db.execute(files).tuples().all()) if wanted else {}
    problems: list[str] = []
    kept: set[str] = set()
    for ref, path in wanted.items():
        found = rows.get(ref)
        if path not in data or module.assets_error:
            if found is not None:
                found.visibility = "server"
                kept.add(ref)
            continue  # the download's own problem is in the log already
        try:
            checked = documents.check(json.loads(data[path]), assets="embedded", at="preset")
            checked = _with_pictures(db, owner, checked)
        except (ValueError, RecursionError):
            problems.append(f"{path} isn't a preset: it can't be read as JSON")
            continue
        except ValidationFailed as exc:
            problems.append(f"{path} isn't a preset this version of Sonara can use: {_first(exc)}")
            continue
        if found is None:
            found = VisualizerPreset(user_id=owner.id, origin=ORIGIN, ref=ref, visibility="server")
            presets.fill(found, checked)
            db.add(found)
        elif found.document != checked.document:
            presets.fill(found, checked)
            found.version += 1
        found.visibility, found.ref_version = "server", module.version
        kept.add(ref)
    for ref, row in rows.items():
        if ref not in kept:
            db.delete(row)
    db.flush()
    return problems


# --- importers ----------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Importer:
    module_id: str
    module_name: str
    key: str
    label: str
    description: str | None
    suffixes: tuple[str, ...]
    timeout_ms: int
    healthy: bool


def importers(db: Session) -> list[Importer]:
    """What enabled modules can read, by module and label."""
    found = []
    for module in module_extensions.enabled_modules(db):
        offered = _extensions(module, "importer")
        if not offered or not _allowed(db, module):
            continue
        for e in offered:
            found.append(Importer(module.id, module.name, str(e["key"]), str(e["label"]), e.get("description"),
                                  tuple(e.get("suffixes") or ()), int(e.get("timeout_ms") or mf.VISUALIZER_TIMEOUT_MS[2]),
                                  module.health != "unhealthy"))  # fmt: skip
    return sorted(found, key=lambda i: (i.module_name.lower(), i.label.lower()))


@dataclass(slots=True)
class Read:
    """What an importer made of a file. ``checked``: the preset, its pictures inside; nothing of it is stored. ``said``: what
    the module says about it (parts it couldn't take over)."""

    importer: Importer
    checked: documents.Checked
    said: list[str]


def _answer(raw: dict[str, Any]) -> tuple[Any, list[str]]:
    said = raw.get("notes")
    notes = [plain_text(n, NOTE_LENGTH) for n in said if isinstance(n, str)] if isinstance(said, list) else []
    return raw.get("document"), [n for n in notes if n][:MAX_NOTES]


def read_file(db: Session, module_id: str, key: str, *, name: str, text: str) -> Read:
    """Let a module read a file. NotFound for an importer that isn't there, ValidationFailed (``name``, ``text``) when the
    module doesn't take the file and says why, ``ModuleUnavailable`` when it can't be asked or its answer is of no use. The
    module may take up to half a minute, so the caller's transaction ends here and none is open while it works."""
    from sonara.db.session import get_sessionmaker

    importer = next((i for i in importers(db) if (i.module_id, i.key) == (module_id, key)), None)
    if importer is None:
        raise NotFound("This importer isn't there any more.")
    if not name.lower().endswith(importer.suffixes):
        raise ValidationFailed({"name": [f"{importer.label} reads {' and '.join(importer.suffixes)} files"]})
    if len(text.encode()) > registry.MAX_SOURCE_TEXT:
        raise ValidationFailed({"text": [f"is too large: at most {registry.MAX_SOURCE_TEXT // 1024} KB"]})
    db.commit()
    path = PATH.format(key=key)
    unavailable = module_extensions.ModuleUnavailable
    with get_sessionmaker()() as own:
        module = own.get(Module, module_id)
        if module is None:
            raise NotFound("This importer isn't there any more.")
        own.commit()  # nothing expires: what the call needs is read
        try:
            raw = client.call(own, module, "POST", path, {"version": VERSION, "name": name, "text": text},
                              kind="call", timeout=importer.timeout_ms / 1000, max_bytes=registry.BODY_IMPORT)  # fmt: skip
        except client.ModuleCallError as exc:
            own.commit()  # its log
            logger.info("Importer %s of %s failed: %s", key, module_id, exc.code)
            raise unavailable(f"{exc.message} The file wasn't imported.") from exc
        except RecursionError as exc:
            client.record(own, module, "call", "error", f"POST {path}: the answer goes too deep")
            own.commit()
            raise unavailable(f"{module.name} sent an answer Sonara can't read.") from exc
        refused = raw.get("error")
        if (
            isinstance(refused, str) and refused.strip()
        ):  # it looked at the file and says what is wrong with it
            own.commit()
            raise ValidationFailed({"text": [plain_text(refused, NOTE_LENGTH)]})
        document, said = _answer(raw)
        try:
            checked = documents.check(document, assets="embedded")
        except (ValidationFailed, RecursionError) as exc:
            problem = _first(exc) if isinstance(exc, ValidationFailed) else "it goes too deep"
            client.record(
                own, module, "call", "error", f"POST {path}: the answer isn't a preset ({problem[:120]})"
            )
            own.commit()
            raise unavailable(
                f"{module.name} read the file, but Sonara can't use what it made of it ({problem})."
            ) from exc
        own.commit()
        return Read(importer, checked, said)


# --- module visualizers ---------------------------------------------------------------------------------------------------------


def visualizers(db: Session, user: User) -> list[dict[str, Any]]:
    """The custom components of enabled modules that draw to the music, as this person may see them: the same entries as in
    ``GET /modules/extensions``, with what a list wants to know. ``hears``: ``analysis`` (everything the Visualizer hears),
    ``spectrum`` (64 bands) or null (it draws without the sound)."""
    found = []
    for entry in module_extensions.for_user(db, user):
        for component in entry.get("components") or []:
            if component.get("target") != "visualizer":
                continue
            caps = component.get("capabilities") or []
            hears = next((k for k in ("analysis", "spectrum") if f"audio.{k}" in caps), None)
            found.append({
                "ref": f"{entry['module']['id']}:{component['id']}", "module_id": entry["module"]["id"],
                "module_name": entry["module"]["name"], "component_id": component["id"], "title": component["title"],
                "description": component.get("description"), "hears": hears, "url": component["url"],
                "capabilities": list(caps),
            })  # fmt: skip
    return found
