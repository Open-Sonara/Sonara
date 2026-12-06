"""TIDAL, connected (``tidal_api``; builder MS, decisions §13).

Contract: the existing TIDAL connection with ``collection.read`` (re-consent): favorite tracks, albums and artists with
``addedAt``, own playlists in order (``meta.itemId`` keeps duplicates), cursor paging.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, full, unsupported


class TidalApiAdapter(BaseAdapter):
    id: ClassVar[str] = "tidal_api"
    name: ClassVar[str] = "TIDAL (connected)"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("oauth",)
    supported_versions: ClassVar[str | None] = "TIDAL API v2"
    categories: ClassVar[dict[str, Support]] = {
        "playlists": full(),
        "favorites": full(),
        "follows": full(),
        "history": unsupported("TIDAL's API has no listening history."),
        "ratings": unsupported("TIDAL has no ratings."),
    }
    requirements: ClassVar[tuple[str, ...]] = (
        "Your TIDAL connection, allowed to read your collection (Sonara asks when you start).",
    )
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (TidalApiAdapter(),)
