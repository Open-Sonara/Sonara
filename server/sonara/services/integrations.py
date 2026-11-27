"""Registry of optional integrations and their availability in this build.

An integration appears here as soon as it is planned, flagged ``available=False`` until its provider
ships, so the UI can show it honestly as unavailable instead of offering a fake "connect" button.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class IntegrationInfo:
    id: str
    name: str
    description: str
    available: bool
    available_in: str | None
    configured: bool = False

    @property
    def status(self) -> str:
        if not self.available:
            return "unavailable"
        return "configured" if self.configured else "not_configured"


_REGISTRY: tuple[IntegrationInfo, ...] = (
    IntegrationInfo(
        "spotify",
        "Spotify",
        "Import playlist metadata from Spotify (API or data export). Sonara never downloads Spotify audio.",
        available=False,
        available_in="Phase 4",
    ),
    IntegrationInfo(
        "youtube",
        "YouTube",
        "Import playlist references and acquire audio from sources you have authorized.",
        available=False,
        available_in="Phase 4",
    ),
    IntegrationInfo(
        "musicbrainz",
        "MusicBrainz",
        "Identify recordings and enrich metadata from the open MusicBrainz database.",
        available=False,
        available_in="Phase 6",
    ),
    IntegrationInfo(
        "coverartarchive",
        "Cover Art Archive",
        "Fetch album artwork linked to MusicBrainz releases.",
        available=False,
        available_in="Phase 6",
    ),
    IntegrationInfo(
        "lrclib",
        "LRCLIB",
        "Download synced and plain lyrics from the free LRCLIB database and keep them for offline use.",
        available=False,
        available_in="Phase 8",
    ),
    IntegrationInfo(
        "lastfm",
        "Last.fm",
        "Optional tags and artist information; scrobbling later.",
        available=False,
        available_in="Phase 6",
    ),
)


def list_integrations() -> list[IntegrationInfo]:
    return list(_REGISTRY)
