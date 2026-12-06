"""Sonara migration bundles (``sonara_bundle``; builder MP, decisions §14).

Contract: an uploaded ``*.sonara-migration.zip`` validated (``manifest.json`` format and version, archive caps,
sha256 per member) and read member by member (JSONL per category) into normalized records handed to the other
builders' writers; Flow workflows imported turned off; source ids become mappings, destination ids are never copied.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Scope, Support, full


class SonaraBundleAdapter(BaseAdapter):
    id: ClassVar[str] = "sonara_bundle"
    name: ClassVar[str] = "Sonara migration bundle"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal", "server")
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = "Bundles from Sonara 1.10.0 and later (format version 1)"
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "playlists": full(),
        "smart_playlists": full(),
        "favorites": full(),
        "ratings": full(),
        "follows": full(),
        "history": full(),
        "play_counts": full(),
        "collections": full(),
        "monitoring": full(),
        "quality_profiles": full(),
        "tags": full(),
        "lyrics": full(),
        "automation": full(),
        "preferences": full(),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip",)
    limitations: ClassVar[tuple[str, ...]] = ("Bundles aren't encrypted: keep the file safe.",)
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (SonaraBundleAdapter(),)
