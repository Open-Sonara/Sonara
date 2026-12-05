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
    # Phase 35 (Sonara Collections): catalog work. Catalog availability is never permission to download.
    ARTIST_DISCOGRAPHY = "artist_discography"  # an artist's releases (release groups, or albums as editions)
    RELEASE_GROUPS = "release_groups"  # a release group and its editions
    RELEASE_TRACKLISTS = "release_tracklists"  # an edition's full tracklist with disc numbers and positions
    UPCOMING_RELEASES = "upcoming_releases"  # announced releases with a future date
    # Phase 37 (Sonara Watch). A listing is never availability for download, and never permission to acquire.
    CATALOG_CHANGES = "catalog_changes"  # what changed since a point in time (edits, additions, removals)
    RELEASE_AVAILABILITY = (
        "release_availability"  # whether a release is out on the service (pre-order, available)
    )
    REGIONAL_AVAILABILITY = "regional_availability"  # per-country release dates or availability
    EVENT_NOTIFICATIONS = (
        "event_notifications"  # the service pushes changes (Sonara still polls within its rules)
    )
    LABEL_RELEASES = "label_releases"  # a record label's releases
    CATALOG_SEARCH = (
        "catalog_search"  # structured search (tag, type, label, date, country) for discovery searches
    )
    WATCH_TARGETS = "watch_targets"  # modules: their own monitoring target types (watch_check)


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
    # Phase 35: the position on a release's tracklist (release_tracklists), and the MusicBrainz recording when known
    disc_number: int | None = None
    position: int | None = None
    musicbrainz_recording_id: str | None = None
    # Phase 35 (B1), filled by the built-in MusicBrainz and Deezer adapters (not part of the module protocol): every
    # ISRC of the recording, MusicBrainz's release-track id (tags sometimes carry it as a recording id: trap T1), the
    # position as printed ("A1", "1-03")
    isrcs: list[str] = field(default_factory=list)
    musicbrainz_track_id: str | None = None
    number_text: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {f: getattr(self, f) for f in self.__slots__}


@dataclass(slots=True)
class ExternalCollection:
    """An album, artist (top tracks) or playlist with its tracks. Phase 35: also a release group (``kind``
    ``release_group``, ``editions`` listed) or a release (``kind`` ``album``) with what the catalog says about it."""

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
    # Phase 35 (catalog work): dates are YYYY, YYYY-MM or YYYY-MM-DD; release_type is album, single, ep, broadcast
    # or other; secondary_types use the provider's words in lower case (compilation, soundtrack, live, remix…);
    # status is official, promotion, bootleg, pseudo, withdrawn or cancelled; country an ISO 3166 code
    release_date: str | None = None
    release_type: str | None = None
    secondary_types: list[str] = field(default_factory=list)
    status: str | None = None
    country: str | None = None
    barcode: str | None = None
    release_group_id: str | None = None  # the provider's id of its release group, for a release
    disc_count: int | None = None
    edition_label: str | None = None  # "Deluxe Edition", a disambiguation
    editions: list[ExternalCollection] = field(default_factory=list)  # a release group's editions (no tracks)
    # Phase 37 (Sonara Watch, built-in providers only; not part of the module protocol's collection fields): an
    # edition's label and catalog number, its release events as (region, date) pairs (ISO 3166-1 alpha-2 or
    # MusicBrainz's XW/XE; date None when the event has none) and the genres the provider gives (lower case)
    label: str | None = None
    catalog_number: str | None = None
    release_events: list[tuple[str, str | None]] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {f: getattr(self, f) for f in self.__slots__ if f not in ("tracks", "editions")}
        out["tracks"] = [t.to_json() for t in self.tracks]
        out["editions"] = [e.to_json() for e in self.editions]
        return out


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

    # --- Phase 35 (Sonara Collections): catalog work. Every call costs provider requests: callers budget them
    # (settings group ``collections``) and store what they learn; nothing here is called while serving a page.

    def get_artist_discography(self, artist_id: str, *, release_types: list[str] | None = None,
                               limit: int = 100, offset: int = 0) -> list[ExternalCollection]:  # fmt: skip
        """An artist's releases (``artist_discography``): release groups (``kind`` ``release_group``) where the service
        has them, otherwise releases (``kind`` ``album``, each its own edition), without tracks. ``release_types``
        filters by ``release_type`` / ``secondary_types``; paged with ``limit`` and ``offset``."""
        raise self._unsupported("get_artist_discography")

    def get_release_group(self, group_id: str) -> ExternalCollection:
        """A release group with its editions in ``editions`` (``release_groups``), without tracklists."""
        raise self._unsupported("get_release_group")

    def get_release(self, release_id: str) -> ExternalCollection:
        """An edition with its whole tracklist (``release_tracklists``): every track has ``disc_number`` and
        ``position``, and ISRCs and MusicBrainz recording ids where the service knows them."""
        raise self._unsupported("get_release")

    def get_upcoming_releases(self, artist_id: str, *, limit: int = 50) -> list[ExternalCollection]:
        """Releases of an artist announced with a future date (``upcoming_releases``), without tracks. Announced
        releases are never treated as available recordings."""
        raise self._unsupported("get_upcoming_releases")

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
