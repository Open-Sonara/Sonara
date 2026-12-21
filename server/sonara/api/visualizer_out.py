"""Answers that several of the Visualizer's routers give the same way: a preset in short, where something comes from, what
changed, and a file to keep."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from fastapi import Response

from sonara.schemas.visualizer import (
    VisualizerChangeOut,
    VisualizerNoteOut,
    VisualizerPackageOut,
    VisualizerPresetBrief,
)
from sonara.services.visualizer import documents, packages, portable, presets

__all__ = ["attachment", "brief_out", "changes_out", "notes_out", "package_out"]


def brief_out(found: presets.Brief) -> VisualizerPresetBrief:
    return VisualizerPresetBrief.model_validate(found, from_attributes=True)


def package_out(
    ref: str | None, version: str | None, origin: str, known: Mapping[str, str]
) -> VisualizerPackageOut | None:
    """``known``: ``packages.latest()``, read once per answer."""
    ident = packages.package_of(ref)
    if ident is None:
        return None
    newer = packages.newer(ref, version, known) if origin == "template" else None
    return VisualizerPackageOut(
        id=ident, version=version, update=newer, part_of_collection="#" in (ref or "")
    )


def changes_out(found: Iterable[Mapping[str, str]]) -> list[VisualizerChangeOut]:
    return [VisualizerChangeOut.model_validate(c) for c in found]


def notes_out(found: Iterable[documents.Note]) -> list[VisualizerNoteOut]:
    return [VisualizerNoteOut(path=n.path, code=n.code, message=n.message) for n in found]


def attachment(file: portable.File) -> Response:
    """A file the browser saves. Its name is letters, digits, dots and dashes (``portable.filename``)."""
    return Response(file.data, media_type=file.media_type, headers={
        "Content-Disposition": f'attachment; filename="{file.name}"',
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    })  # fmt: skip
