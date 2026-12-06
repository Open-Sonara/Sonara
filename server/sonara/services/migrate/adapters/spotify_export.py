"""Spotify data export (``spotify_export``; builder MH, decisions §13).

Contract: an uploaded ZIP (account data or extended streaming history) read through ``archives.open_archive`` and
``parsing.iter_json_array`` per member. Extended history entries become ``ListenRecord`` (start = ``ts`` -
``ms_played``, ``played_ms`` from ``ms_played``, ``skipped``, ``spotify_track_uri`` as the ``spotify`` provider id;
episodes and audiobooks counted and skipped; IP address, user agent, country and username dropped); ``Playlist*.json`` and
``YourLibrary.json`` become ``PlaylistRecord``/``FavoriteRecord``/``FollowRecord`` for ML's writers.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, full, partial


class SpotifyExportAdapter(BaseAdapter):
    id: ClassVar[str] = "spotify_export"
    name: ClassVar[str] = "Spotify data export"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = "Account data and extended streaming history exports (ZIP)"
    categories: ClassVar[dict[str, Support]] = {
        "history": partial(
            "The extended streaming history has every play; the account data export has only the last year, by name."
        ),
        "playlists": full(),
        "favorites": full(),
        "follows": full(),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip", "json")
    limitations: ClassVar[tuple[str, ...]] = (
        "Spotify takes up to 30 days to prepare an extended streaming history.",
        "Podcast episodes and audiobooks aren't imported.",
    )
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (SpotifyExportAdapter(),)
