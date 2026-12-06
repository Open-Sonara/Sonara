"""Smart playlists (builder ML; decisions §8, spec §54.20): translators where rules are actually available (Sonara
bundles and Navidrome ``.nsp`` files), snapshots everywhere else, untranslatable conditions kept for review. ML
registers ``smart_playlists``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import BatchResult, StageContext


@dataclass(slots=True)
class Translation:
    """Rules in Sonara's format (None when nothing translated) and the conditions that couldn't be."""

    rules: dict[str, Any] | None
    untranslated: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.rules is not None and not self.untranslated


def translate_nsp(document: dict[str, Any]) -> Translation:
    """A Navidrome ``.nsp`` smart playlist in Sonara's rule format (validated by the existing rule validator)."""
    not_built("Translating Navidrome smart playlists")


def write_smart_playlists(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Write ``SmartPlaylistRecord`` s: translated rules, or the snapshot labelled "smart rules not available"."""
    not_built("Migrating smart playlists")


__all__ = ["Translation", "translate_nsp", "write_smart_playlists"]
