"""Registry of optional integrations and their availability in this build.

An integration appears here as soon as it is planned, flagged ``available=False`` until its provider
ships, so the UI can show it honestly as unavailable instead of offering a fake "connect" button.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from sqlalchemy.orm import Session

from sonara.services import service_keys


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
        "Import and monitor your Spotify playlists (metadata only); missing songs are found on YouTube. "
        "Sonara never downloads Spotify audio.",
        available=True,
        available_in=None,
    ),
    IntegrationInfo(
        "youtube",
        "YouTube",
        "Import and monitor playlists and acquire audio from sources you have authorized.",
        available=True,
        available_in=None,
        configured=True,
    ),
    IntegrationInfo(
        "musicbrainz",
        "MusicBrainz",
        "Identify recordings and fill in missing or better metadata from the open MusicBrainz database. "
        "No account needed.",
        available=True,
        available_in=None,
    ),
    IntegrationInfo(
        "coverartarchive",
        "Cover Art Archive",
        "Fetch album artwork for releases identified on MusicBrainz.",
        available=True,
        available_in=None,
    ),
    IntegrationInfo(
        "lrclib",
        "LRCLIB",
        "Download synced and plain lyrics from the free LRCLIB database and keep them for offline use. "
        "No account needed.",
        available=True,
        available_in=None,
    ),
    IntegrationInfo(
        "lastfm",
        "Last.fm",
        "Community tags that fill in genres and suggest moods and activities. Needs your own Last.fm API key "
        "(Settings → Integrations → API keys) and the lastfm enrichment provider turned on.",
        available=True,
        available_in=None,
    ),
)


def list_integrations(db: Session | None = None) -> list[IntegrationInfo]:
    items = list(_REGISTRY)
    if db is not None:
        from sonara.services.settings import IntegrationSettings, LibrarySettings, LyricsSettings, get_group

        spotify_ready = bool(get_group(db, "integrations", IntegrationSettings).spotify_client_id)
        enrichment = get_group(db, "library", LibrarySettings).enrichment
        ready = {
            "spotify": spotify_ready,
            "musicbrainz": enrichment.enabled and "musicbrainz" in enrichment.providers,
            "coverartarchive": enrichment.enabled
            and enrichment.fetch_artwork
            and "coverartarchive" in enrichment.providers,
            "lrclib": get_group(db, "lyrics", LyricsSettings).lrclib_enabled,
            "lastfm": bool(service_keys.get("lastfm_api_key"))
            and enrichment.enabled
            and "lastfm" in enrichment.providers,
        }
        items = [replace(i, configured=ready[i.id]) if i.id in ready else i for i in items]
    return items
