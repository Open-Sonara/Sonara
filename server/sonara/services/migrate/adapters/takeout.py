"""YouTube Music from Google Takeout (``takeout_youtube``; builder MH, decisions §13).

Contract: an uploaded Takeout ZIP: YouTube Music playlists (CSV, video ids as ``youtube`` provider ids), music library
songs, watch history JSON entries marked as YouTube Music (``ListenRecord`` with unknown duration). Community-documented
markers: the capability texts say so.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, partial


class TakeoutYoutubeAdapter(BaseAdapter):
    id: ClassVar[str] = "takeout_youtube"
    name: ClassVar[str] = "YouTube Music (Google Takeout)"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = "Google Takeout exports of YouTube and YouTube Music"
    categories: ClassVar[dict[str, Support]] = {
        "playlists": partial(
            "Entries are YouTube video ids: they match only recordings Sonara can identify."
        ),
        "favorites": partial("Songs in your YouTube Music library."),
        "history": partial(
            "From watch history entries marked YouTube Music; durations aren't in the export."
        ),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip",)
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (TakeoutYoutubeAdapter(),)
