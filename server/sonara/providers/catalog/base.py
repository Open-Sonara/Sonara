"""The standard music-service provider interface.

Every provider declares its capabilities and implements only what the service's documented API, the user's
account and the service's terms allow. Calling anything else raises :class:`Unsupported` (a structured
capability error) instead of failing unexpectedly. Providers never assume media can be downloaded.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Capability(StrEnum):
    TRACK_SEARCH = "track_search"
    ALBUM_SEARCH = "album_search"
    ARTIST_SEARCH = "artist_search"
    PLAYLIST_IMPORT = "playlist_import"
    PLAYLIST_EXPORT = "playlist_export"
    PLAYLIST_SYNC = "playlist_sync"
    CATALOG_METADATA = "catalog_metadata"
    ARTWORK = "artwork"
    MUSIC_VIDEOS = "music_videos"
    AUDIO_PREVIEWS = "audio_previews"
    RECOMMENDATIONS = "recommendations"
    AUTHORIZED_STREAMING = "authorized_streaming"
    AUTHORIZED_ACQUISITION = "authorized_acquisition"
    LIBRARY_IMPORT = "library_import"
    HISTORY_IMPORT = "history_import"
    OAUTH = "oauth"
    TRACKLISTS = "tracklists"  # tracklists (chapters) of long recordings, for the compilation importer


class ProviderError(Exception):
    code = "provider_error"


class Unsupported(ProviderError):
    """The provider does not offer this operation (by design, not by failure)."""

    code = "unsupported"

    def __init__(self, provider: str, operation: str) -> None:
        super().__init__(f"{provider} does not support {operation}")
        self.provider, self.operation = provider, operation


class Unavailable(ProviderError):
    """The service is down, slow or rate limiting; try again later."""

    code = "unavailable"


class AuthRequired(ProviderError):
    """The user must connect an account (or the operator must configure credentials) first."""

    code = "auth_required"


class NotFoundError(ProviderError):
    code = "not_found"


@dataclass(slots=True)
class Ref:
    """A resource identified from a URL: which provider, what kind, which id."""

    provider: str
    kind: str  # track | album | artist | playlist
    id: str
    url: str


@dataclass(slots=True)
class ExternalTrack:
    provider: str
    id: str
    title: str
    artists: list[str] = field(default_factory=list)
    album: str | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    explicit: bool | None = None
    release_year: int | None = None
    url: str | None = None
    artwork_url: str | None = None
    preview_url: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {f: getattr(self, f) for f in self.__slots__}


@dataclass(slots=True)
class ExternalCollection:
    """An album, artist (top tracks) or playlist with its tracks."""

    provider: str
    kind: str
    id: str
    name: str
    owner: str | None = None
    description: str = ""
    url: str | None = None
    artwork_url: str | None = None
    tracks: list[ExternalTrack] = field(default_factory=list)
    total: int | None = None


class Provider:
    """Base class: every operation is unsupported until a provider implements it."""

    id = "provider"
    name = "Provider"
    description = ""
    capabilities: frozenset[Capability] = frozenset()
    requires: str | None = None  # what the operator or user must set up, in words
    terms: str = ""
    url_hosts: tuple[str, ...] = ()

    def available(self) -> bool:
        """Whether the provider can work in this installation (credentials present etc.)."""
        return True

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities

    def parse_url(self, url: str) -> Ref | None:
        return None

    def _unsupported(self, operation: str) -> Unsupported:
        return Unsupported(self.id, operation)

    def authenticate(self, **kwargs: Any) -> Any:
        raise self._unsupported("authenticate")

    def refresh_credentials(self, **kwargs: Any) -> Any:
        raise self._unsupported("refresh_credentials")

    def get_capabilities(self) -> list[str]:
        return sorted(c.value for c in self.capabilities)

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        raise self._unsupported("search_tracks")

    def search_albums(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        raise self._unsupported("search_albums")

    def search_artists(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        raise self._unsupported("search_artists")

    def get_track(self, track_id: str) -> ExternalTrack:
        raise self._unsupported("get_track")

    def get_album(self, album_id: str) -> ExternalCollection:
        raise self._unsupported("get_album")

    def get_artist(self, artist_id: str) -> ExternalCollection:
        raise self._unsupported("get_artist")

    def get_playlist(self, playlist_id: str) -> ExternalCollection:
        raise self._unsupported("get_playlist")

    def get_playlist_entries(self, playlist_id: str) -> list[ExternalTrack]:
        return self.get_playlist(playlist_id).tracks

    def get_recommendations(self, seed: str, *, limit: int = 20) -> list[ExternalTrack]:
        raise self._unsupported("get_recommendations")

    def get_music_videos(
        self, track: ExternalTrack, *, recording_id: str | None = None, limit: int = 5
    ) -> list[dict[str, Any]]:
        """Videos of a track (``music_videos``); module providers answer this (see the video matcher)."""
        raise self._unsupported("get_music_videos")

    def get_preview(self, track_id: str) -> str | None:
        raise self._unsupported("get_preview")

    def get_tracklist(self, *, url: str | None, title: str, duration_ms: int | None,
                      artist: str | None) -> list[dict[str, Any]]:  # fmt: skip
        """Chapters (start, end, title, artist) of a long recording, from a link or its title."""
        raise self._unsupported("get_tracklist")

    def resolve_playback(self, track_id: str) -> str:
        raise self._unsupported("resolve_playback")

    def resolve_authorized_acquisition(self, url: str) -> Any:
        raise self._unsupported("resolve_authorized_acquisition")

    def check_health(self) -> dict[str, Any]:
        return {"ok": self.available()}

    def fetch(self, ref: Ref) -> ExternalCollection:
        """The tracks behind a URL (one-track collections for track links)."""
        if ref.kind == "track":
            track = self.get_track(ref.id)
            return ExternalCollection(
                self.id, "track", ref.id, track.title, url=ref.url, tracks=[track], total=1
            )
        if ref.kind == "album":
            return self.get_album(ref.id)
        if ref.kind == "artist":
            return self.get_artist(ref.id)
        if ref.kind == "playlist":
            return self.get_playlist(ref.id)
        raise self._unsupported(f"importing {ref.kind} links")
