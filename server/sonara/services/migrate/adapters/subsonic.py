"""Subsonic and OpenSubsonic servers: Navidrome, gonic, Airsonic (``subsonic``; builder MS, decisions §13).

Contract: read-only REST calls (``ping``, ``getOpenSubsonicExtensions``, ``search3``/``getAlbumList2``,
``getPlaylists``/``getPlaylist``, ``getStarred2``, ``getUsers``), apiKey first (password only for one run unless
kept), tracks with OpenSubsonic MBIDs/ISRCs, ``path`` a hint (simulated by Navidrome unless "Report Real Path": the
probe reports media paths ``needs_setup``), stars → favorites, ``userRating`` 1-5, ``playCount``/``played`` →
aggregates. No history.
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


class SubsonicAdapter(BaseAdapter):
    id: ClassVar[str] = "subsonic"
    name: ClassVar[str] = "Subsonic or OpenSubsonic server"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key", "password")
    supported_versions: ClassVar[str | None] = (
        "Subsonic API 1.16.1 and OpenSubsonic (Navidrome, gonic, Airsonic-Advanced)"
    )
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "media": partial("Files are adopted from the folders the server reads, through path mappings."),
        "playlists": full(),
        "smart_playlists": partial(
            "Smart playlists come as their current tracks: this source doesn't expose the rules."
        ),
        "favorites": full(),
        "ratings": full(),
        "play_counts": partial("Play counts, and last played on OpenSubsonic servers."),
        "history": unsupported("The Subsonic API has no listening history."),
        "users": partial("Each account's own data needs that account's credentials."),
    }
    media: ClassVar[Media] = "paths"
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (SubsonicAdapter(),)
