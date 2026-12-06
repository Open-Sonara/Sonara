"""Lidarr (``lidarr``; builder MS fetches, MC translates; decisions §12, §13).

Contract: ``X-Api-Key``, ``/api/v1/system/status``, artists (``monitored``, ``monitorNewItems``, ``qualityProfileId``,
``metadataProfileId``, ``rootFolderPath``, ``foreignArtistId``), albums (``monitored``, ``foreignAlbumId``), quality and
metadata profiles, root folders (path mapping suggestions), tags; ``history/since`` incremental. Never reads download
clients, indexers or anything holding credentials. Monitoring is imported paused; profiles for review.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, full, partial


class LidarrAdapter(BaseAdapter):
    id: ClassVar[str] = "lidarr"
    name: ClassVar[str] = "Lidarr"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    supported_versions: ClassVar[str | None] = "Lidarr API v1"
    categories: ClassVar[dict[str, Support]] = {
        "monitoring": full(incremental=True),
        "quality_profiles": partial(
            "Profiles are imported for review: rules Sonara can't express are listed, never guessed."
        ),
        "collections": partial("Monitoring defaults become a suggested monitoring profile."),
    }
    limitations: ClassVar[tuple[str, ...]] = (
        "Download clients, indexers and their credentials are never read.",
    )
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (LidarrAdapter(),)
