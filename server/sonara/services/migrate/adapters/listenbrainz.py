"""ListenBrainz (``listenbrainz``; builder MH, decisions §10, §13).

Contract: the public API (``/1/user/<name>/listens`` with ``max_ts`` backfill and ``min_ts`` incremental, 1,000 per
page, rate-limit headers, identifying User-Agent) with an optional user token (private playlists, the export flow),
and the export ZIP as an upload (``listens/<year>/<month>.jsonl``, ``feedback.jsonl``). Listens → ``ListenRecord``,
loves → ``FavoriteRecord`` (hates ignored unless configured), JSPF playlists → ``PlaylistRecord``. Replaces the old
``POST /me/history/import`` (a thin wrapper creating a personal job).
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, full, partial


class ListenBrainzAdapter(BaseAdapter):
    id: ClassVar[str] = "listenbrainz"
    name: ClassVar[str] = "ListenBrainz"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("username", "token", "upload")
    supported_versions: ClassVar[str | None] = "listenbrainz.org API v1 and export archives"
    categories: ClassVar[dict[str, Support]] = {
        "history": full(incremental=True),
        "favorites": partial("Loved recordings; hated ones are left out."),
        "playlists": partial("Private playlists need your ListenBrainz token."),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip", "jsonl", "jspf")
    rate_limit: ClassVar[str | None] = "As the API's rate-limit headers say"
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (ListenBrainzAdapter(),)
