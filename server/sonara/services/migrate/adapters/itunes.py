"""iTunes, Music for macOS and MusicBee library XML (``itunes_xml``; builder ML, decisions §13).

Contract: an uploaded XML property list (``Export Library``; MusicBee's iTunes-formatted XML), read with the
defusedxml-guarded streaming reader (``parsing.iter_xml``; ``plistlib`` only after ``parsing.check_xml``). Tracks
(Persistent ID as source id, ``Location`` file URLs mapped through ``paths.map``), Play Count/Skip Count/Play Date UTC
as ``AggregateRecord`` (never events), Rating 0-100 as ``RatingRecord(scale_max=100)``, Loved/Favorited as
``FavoriteRecord``, playlists with folders (Parent Persistent ID) as ``PlaylistRecord``, smart playlists as snapshots;
Master/Distinguished playlists skipped; cloud, DRM and remote entries are references only.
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


class ItunesXmlAdapter(BaseAdapter):
    id: ClassVar[str] = "itunes_xml"
    name: ClassVar[str] = "iTunes or Music library (XML)"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal", "server")
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = (
        "Music for macOS and iTunes XML exports; MusicBee's iTunes-formatted XML"
    )
    categories: ClassVar[dict[str, Support]] = {
        "library": partial("Tracks are references to files by path: the files come through path mappings."),
        "playlists": full(),
        "smart_playlists": partial(
            "Smart playlists come as their current tracks: this source doesn't expose the rules."
        ),
        "favorites": full(),
        "ratings": full(),
        "play_counts": full(),
        "history": unsupported("The library file keeps counts and last-played dates, not individual plays."),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("xml",)
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = (
        "Apple Music cloud and protected tracks are references only: no audio is imported.",
    )
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (ItunesXmlAdapter(),)
