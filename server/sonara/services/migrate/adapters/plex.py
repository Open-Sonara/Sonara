"""Plex Media Server (``plex``; builder MS, decisions §13).

Contract: the official PMS API (``X-Plex-Pms-Api-Version``, ``X-Plex-Client-Identifier``), the PIN flow, ``/identity``
machineIdentifier as installation id, music sections, tracks with ``Media/Part/file`` paths (``paths.map``), ``Guid``
ids, playlists and folders (``playlistItemID`` keeps duplicates; smart = snapshot), ``userRating`` 0-10,
``viewCount``/``lastViewedAt`` → aggregates, history from ``/status/sessions/history/all`` (``viewedAt>=``
incremental).
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Media, Scope, Support, full, partial


class PlexAdapter(BaseAdapter):
    id: ClassVar[str] = "plex"
    name: ClassVar[str] = "Plex Media Server"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("token",)
    supported_versions: ClassVar[str | None] = "Plex Media Server (official API)"
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "media": partial("Files are adopted from the folders Plex reads, through path mappings."),
        "playlists": full(),
        "smart_playlists": partial(
            "Smart playlists come as their current tracks: this source doesn't expose the rules."
        ),
        "ratings": partial("Your own ratings; other accounts' need their own connection."),
        "play_counts": full(),
        "history": full(incremental=True),
        "users": partial("Plex shows account ids: you map each one to a Sonara account."),
    }
    media: ClassVar[Media] = "paths"
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (PlexAdapter(),)
