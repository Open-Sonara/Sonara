"""Spotify, connected (``spotify_api``; builder MS, decisions §13).

Contract: the existing Spotify connection (``provider_account_id``) with the extra scopes ``user-library-read
user-follow-read user-read-recently-played`` asked for only when a person starts a Spotify migration. Saved tracks and
albums (dated), followed artists, own and collaborative playlists with their tracks (others: metadata only), the last
50 plays as events.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, full, partial


class SpotifyApiAdapter(BaseAdapter):
    id: ClassVar[str] = "spotify_api"
    name: ClassVar[str] = "Spotify (connected)"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("oauth",)
    supported_versions: ClassVar[str | None] = "Spotify Web API"
    categories: ClassVar[dict[str, Support]] = {
        "favorites": full(),
        "follows": full(),
        "playlists": partial("Only the tracks of playlists you own or collaborate on."),
        "history": partial("Spotify returns only your last 50 plays: use the data export for the rest."),
    }
    limitations: ClassVar[tuple[str, ...]] = (
        "A Spotify app in development mode serves at most 5 people, and its owner needs Premium.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "Your Spotify connection, allowed to read your library (Sonara asks when you start).",
    )
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (SpotifyApiAdapter(),)
