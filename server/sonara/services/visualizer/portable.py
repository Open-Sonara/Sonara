"""Presets on their way in and out: copies, files, and looking at a file before it's kept.

**A file** (``application/json``, ``<name>.sonara-visualizer.json``) is the document itself (``format``
``sonara.visualizer.preset``) with its pictures inside: names and numbers, no id of anything on this server, nobody's account.
It says what it's based on, by whom, and under which license; ``overrides`` a person made are simply part of it.

**From another program** (MilkDrop, Butterchurn, Shadertoy, ISF): the browser reads such a file and sends the document it
made with the text it came from. The text is kept as it is and leaves as it is (``export(…, original=True)``); nothing here
reads it.

**A copy** is the person's own: it names what it's based on, keeps the license, and its pictures are copied with it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import User, VisualizerMark, VisualizerPreset
from sonara.models.visualizer import SOURCE_FORMATS
from sonara.services.library.text import fold
from sonara.services.visualizer import catalog, controls, documents, images, presets, refs, registry

__all__ = ["EXTENSIONS", "File", "check", "copy", "export", "filename", "import_file", "named"]

# What a file of these programs is called
EXTENSIONS = {"milkdrop": ("milk", "text/plain"), "butterchurn": ("json", "application/json"),
              "shadertoy": ("glsl", "text/plain"), "isf": ("fs", "text/plain")}  # fmt: skip
assert set(EXTENSIONS) == set(SOURCE_FORMATS)


@dataclass(frozen=True, slots=True)
class File:
    name: str
    media_type: str
    data: bytes


def filename(name: str, kind: str = "visualizer", extension: str = "json") -> str:
    """``night-drive.sonara-visualizer.json``: letters, digits and dashes only, so it needs no escaping in a header."""
    plain = re.sub(r"[^a-z0-9]+", "-", fold(name)).strip("-")[:60].strip("-") or "preset"
    return f"{plain}.sonara-{kind}.{extension}" if extension == "json" else f"{plain}.{extension}"


def as_file(value: Mapping[str, Any], name: str) -> File:
    text = json.dumps(value, ensure_ascii=False, indent=2)
    return File(name, "application/json", (text + "\n").encode())


def named(document: Mapping[str, Any], name: str | None) -> dict[str, Any]:
    """The document under another name (checked with the rest of it)."""
    return {**document, "meta": {**document["meta"], "name": name}} if name else dict(document)


# --- a copy -----------------------------------------------------------------------------------------------------------------


def _copy_name(name: str) -> str:
    most = catalog.catalog().limits["name"]
    return f"{name[: most - 7].rstrip()} (copy)"


def copy(db: Session, user: User, ref: str, *, name: str | None = None) -> VisualizerPreset:
    """The person's own copy of any preset they can see, with the values they gave its controls."""
    found = presets.get(db, user, ref)
    meta = found.document["meta"]
    document = images.for_person(db, user, found.document)
    # by whom it is stays with what it's based on; the copy has no author until somebody writes one in
    document["meta"] = {**meta, "name": name or _copy_name(found.name), "author": "", "version": "1.0.0",
                        "based_on": {"name": meta["name"], "author": meta["author"]}}  # fmt: skip
    document["meta"].pop("homepage", None)
    row = found.row
    made, _ = presets.create(
        db, user, document, origin="copy",
        source_format=row.source_format if row is not None else None,
        source_text=row.source_text if row is not None else None,
    )  # fmt: skip
    if row is not None and row.preview_image_id is not None:
        made.preview_image_id = images.copy_to(db, user, [row.preview_image_id])[row.preview_image_id]
    if found.mark is not None and found.mark.overrides:
        kept = controls.fitting(made.document, found.mark.overrides)
        if kept:
            db.add(VisualizerMark(user_id=user.id, preset_ref=refs.to_row(made.id), overrides=kept))
    db.flush()
    return made


# --- files ------------------------------------------------------------------------------------------------------------------


def check(raw: Any) -> documents.Checked:
    """What a file is, without keeping anything: its pictures are only looked at when they're stored."""
    return documents.check(raw, assets="embedded")


def _source(source_format: str | None, source_text: str | None) -> dict[str, str]:
    if source_format is None and source_text is None:
        return {}
    if not source_format or not source_text:
        missing = "source_format" if not source_format else "source_text"
        raise ValidationFailed({missing: ["is missing: the original file goes with its format"]})
    size = len(source_text.encode())
    if size > registry.MAX_SOURCE_TEXT:
        most = registry.MAX_SOURCE_TEXT // 1024
        raise ValidationFailed({"source_text": [f"is too large ({size // 1024} KB, at most {most} KB)"]})
    return {"source_format": source_format, "source_text": source_text}


def import_file(
    db: Session, user: User, raw: Any, *, name: str | None = None, source_format: str | None = None,
    source_text: str | None = None,
) -> tuple[VisualizerPreset, list[documents.Note]]:  # fmt: skip
    """Keep a file as a preset of this person."""
    source = _source(source_format, source_text)
    if name and isinstance(raw, dict) and isinstance(raw.get("meta"), dict):
        raw = named(raw, name)
    checked = images.take_in(db, user, check(raw))
    return presets.create(db, user, None, checked=checked, origin="import", **source)


def same(db: Session, user: User, document: Mapping[str, Any]) -> VisualizerPreset | None:
    """One of the person's own presets that is exactly this document."""
    model = VisualizerPreset
    stmt = select(model).where(model.user_id == user.id, model.name == document["meta"]["name"])
    return db.scalars(stmt.where(model.document == dict(document)).limit(1)).first()


def export(db: Session, user: User, ref: str, *, original: bool = False) -> File:
    """A preset as a file: Sonara's own, or with ``original`` the file it was imported from, as it was."""
    found = presets.get(db, user, ref)
    if original:
        row = found.row
        if row is None or not row.source_text or not row.source_format:
            raise NotFound("This preset wasn't imported from another program.")
        extension, media_type = EXTENSIONS[row.source_format]
        kind = row.source_format if extension == "json" else "visualizer"
        return File(filename(row.name, kind, extension), media_type, row.source_text.encode())
    return as_file(images.put_in(db, found.document), filename(found.name))


def renamed(checked: documents.Checked, name: str) -> documents.Checked:
    """A checked document under a name that was checked elsewhere (a package's)."""
    most = catalog.catalog().limits["name"]
    return replace(checked, document=named(checked.document, name[:most]))
