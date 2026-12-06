"""Apple Music data export (``apple_export``; builder MH, decisions §13).

Contract: an uploaded ZIP or CSV from Apple's privacy portal, read tolerantly and header-driven (``parsing.CsvReader``
with extra aliases): Play Activity rows as ``ListenRecord``, Play History Daily Tracks as ``AggregateRecord``, Library
Tracks JSON loved flags as ``FavoriteRecord``. The preview lists recognized and unrecognized columns. Apple doesn't
document the format: the capability texts say so.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, partial


class AppleExportAdapter(BaseAdapter):
    id: ClassVar[str] = "apple_export"
    name: ClassVar[str] = "Apple Music data export"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = (
        "Apple Media Services data exports (community-documented files)"
    )
    categories: ClassVar[dict[str, Support]] = {
        "history": partial("Read from community-documented files: Apple doesn't document the export format."),
        "play_counts": partial("Daily play counts, from community-documented files."),
        "favorites": partial("Loved tracks, when the export includes the library file."),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip", "csv", "json")
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (AppleExportAdapter(),)
