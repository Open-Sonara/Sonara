"""Jellyfin and Emby (``jellyfin``, ``emby``; builder MS, decisions §13).

Contract: ``Authorization: MediaBrowser Token="…"`` (Emby: ``X-Emby-Token`` and ``/emby`` paths, best effort),
``/System/Info/Public`` (version, ``Id`` as installation id), ``/Users`` (every user with one administrator key),
``/Items`` (Audio, ``Path``, ``ProviderIds``, user data: ``IsFavorite``, ``Likes``, ``PlayCount``,
``LastPlayedDate``), playlists in order, incremental ``minDateLastSavedForUser``. Playback Reporting history isn't
read (undocumented API).
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import (
    BaseAdapter,
    Media,
    Scope,
    Support,
    full,
    partial,
    unsupported,
)


class JellyfinAdapter(BaseAdapter):
    id: ClassVar[str] = "jellyfin"
    name: ClassVar[str] = "Jellyfin"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    supported_versions: ClassVar[str | None] = "Jellyfin 10.9 and later"
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "media": partial("Files are adopted from the folders Jellyfin reads, through path mappings."),
        "playlists": full(),
        "favorites": full(incremental=True),
        "play_counts": full(incremental=True),
        "users": full(),
        "history": unsupported(
            "Jellyfin keeps play counts and last played, not individual plays (the Playback Reporting plugin "
            "has no documented API)."
        ),
        "ratings": unsupported(
            "Jellyfin's ratings aren't personal: likes and favorites are imported instead."
        ),
    }
    media: ClassVar[Media] = "paths"
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


class EmbyAdapter(BaseAdapter):
    id: ClassVar[str] = "emby"
    name: ClassVar[str] = "Emby"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    supported_versions: ClassVar[str | None] = "Emby Server 4.8 (best effort)"
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "media": partial("Files are adopted from the folders Emby reads, through path mappings."),
        "playlists": full(),
        "favorites": full(),
        "play_counts": full(),
        "users": full(),
        "history": unsupported("Emby keeps play counts and last played, not individual plays."),
    }
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = (
        "Built from Emby's documentation and not tested against a live Emby server.",
    )
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (JellyfinAdapter(), EmbyAdapter())
