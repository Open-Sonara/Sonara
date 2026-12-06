"""Last.fm (``lastfm``; builder MH, decisions §13, §19).

Contract: ``user.getRecentTracks`` (200 per page, ``from`` incremental, ``nowplaying`` skipped, 5 requests/s average)
and ``user.getLovedTracks`` with the operator's API key. The live probe reports history ``needs_permission`` on error
33 ("the Last.fm API key's owner needs Last.fm Pro, since 1 December 2026") and points to importing Last.fm into
ListenBrainz first.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, full


class LastfmAdapter(BaseAdapter):
    id: ClassVar[str] = "lastfm"
    name: ClassVar[str] = "Last.fm"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("username",)
    supported_versions: ClassVar[str | None] = "Last.fm API 2.0"
    categories: ClassVar[dict[str, Support]] = {
        "history": full(incremental=True),
        "favorites": full(),
    }
    rate_limit: ClassVar[str | None] = "5 requests per second on average"
    requirements: ClassVar[tuple[str, ...]] = (
        "The server's Last.fm API key (Settings, Integrations).",
        "Since 1 December 2026 Last.fm answers these requests only when the key's owner has Last.fm Pro.",
    )
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (LastfmAdapter(),)
