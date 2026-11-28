"""Apple Music catalog through Apple's public iTunes Search API (no account needed).

Songs, albums and artists can be looked up and searched, with artwork and 30-second previews. Apple Music
playlists and libraries need a MusicKit developer token and the user's Apple Music account, which this build
does not use, so those links are reported as unsupported. Apple asks for about 20 requests a minute.
"""

from __future__ import annotations

import re
from typing import Any

from sonara.providers.catalog import http
from sonara.providers.catalog.base import (
    AuthRequired,
    Capability,
    ExternalCollection,
    ExternalTrack,
    NotFoundError,
    Provider,
    ProviderError,
    Ref,
)

API = "https://itunes.apple.com"
_URL = re.compile(
    r"^https?://(?:music|itunes)\.apple\.com/([a-z]{2})/(album|song|artist|playlist)/(?:[^/?#]+/)?([a-z0-9.\-]+)",
    re.I,
)


def _artwork(url: str | None) -> str | None:
    return url.replace("100x100bb", "600x600bb") if url else None


def _track(item: dict[str, Any]) -> ExternalTrack:
    released = str(item.get("releaseDate") or "")
    return ExternalTrack(
        provider="apple_music", id=str(item.get("trackId")), title=str(item.get("trackName") or ""),
        artists=[str(item["artistName"])] if item.get("artistName") else [], album=item.get("collectionName"),
        duration_ms=item.get("trackTimeMillis"), explicit=item.get("trackExplicitness") == "explicit",
        release_year=int(released[:4]) if released[:4].isdigit() else None, url=item.get("trackViewUrl"),
        artwork_url=_artwork(item.get("artworkUrl100")), preview_url=item.get("previewUrl"),
    )  # fmt: skip


class AppleMusic(Provider):
    id = "apple_music"
    name = "Apple Music"
    description = "Look up and search songs, albums and artists from the Apple Music catalog, with artwork and previews."
    capabilities = frozenset({Capability.TRACK_SEARCH, Capability.ALBUM_SEARCH, Capability.ARTIST_SEARCH,
                              Capability.CATALOG_METADATA, Capability.ARTWORK, Capability.AUDIO_PREVIEWS})  # fmt: skip
    terms = (
        "iTunes Search API terms: metadata, artwork and previews only. Playlists need MusicKit (not used)."
    )
    url_hosts = ("music.apple.com", "itunes.apple.com")

    def _get(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        data = http.get_json(self.id, f"{API}{path}", params, interval_ms=3000)
        if not isinstance(data, dict):
            raise ProviderError("Apple returned an unreadable response")
        return [r for r in data.get("results") or [] if isinstance(r, dict)]

    def parse_url(self, url: str) -> Ref | None:
        m = _URL.match(url.strip())
        if not m:
            return None
        kind, ident = m[2].lower(), m[3]
        track = re.search(r"[?&]i=(\d+)", url)
        if kind == "album" and track:
            return Ref(self.id, "track", f"{m[1]}:{track[1]}", url.strip())
        kind = "track" if kind == "song" else kind
        return Ref(self.id, kind, f"{m[1]}:{ident}", url.strip())

    @staticmethod
    def _split(value: str) -> tuple[str, str]:
        country, _, ident = value.partition(":")
        return (country or "us"), (ident or value)

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        return [_track(r) for r in self._get("/search", {"term": query, "entity": "song", "limit": limit})]

    def search_albums(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        return [ExternalCollection(self.id, "album", str(r.get("collectionId")), r.get("collectionName") or "",
                                   owner=r.get("artistName"), url=r.get("collectionViewUrl"),
                                   artwork_url=_artwork(r.get("artworkUrl100")), total=r.get("trackCount"))
                for r in self._get("/search", {"term": query, "entity": "album", "limit": limit})]  # fmt: skip

    def search_artists(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        return [ExternalCollection(self.id, "artist", str(r.get("artistId")), r.get("artistName") or "",
                                   url=r.get("artistLinkUrl"))
                for r in self._get("/search", {"term": query, "entity": "musicArtist", "limit": limit})]  # fmt: skip

    def get_track(self, track_id: str) -> ExternalTrack:
        country, ident = self._split(track_id)
        found = [
            r
            for r in self._get("/lookup", {"id": ident, "country": country})
            if r.get("wrapperType") == "track"
        ]
        if not found:
            raise NotFoundError("Apple Music has no such song")
        return _track(found[0])

    def get_preview(self, track_id: str) -> str | None:
        return self.get_track(track_id).preview_url

    def get_album(self, album_id: str) -> ExternalCollection:
        country, ident = self._split(album_id)
        results = self._get("/lookup", {"id": ident, "entity": "song", "country": country, "limit": 200})
        album = next((r for r in results if r.get("wrapperType") == "collection"), None)
        if album is None:
            raise NotFoundError("Apple Music has no such album")
        tracks = [_track(r) for r in results if r.get("wrapperType") == "track"]
        return ExternalCollection(self.id, "album", album_id, album.get("collectionName") or "", owner=album.get("artistName"),
                                  url=album.get("collectionViewUrl"), artwork_url=_artwork(album.get("artworkUrl100")),
                                  tracks=tracks, total=album.get("trackCount"))  # fmt: skip

    def get_artist(self, artist_id: str) -> ExternalCollection:
        country, ident = self._split(artist_id)
        results = self._get("/lookup", {"id": ident, "entity": "song", "country": country, "limit": 50})
        artist = next((r for r in results if r.get("wrapperType") == "artist"), None)
        if artist is None:
            raise NotFoundError("Apple Music has no such artist")
        return ExternalCollection(self.id, "artist", artist_id, f"{artist.get('artistName', 'Artist')}: top songs",
                                  owner=artist.get("artistName"), url=artist.get("artistLinkUrl"),
                                  tracks=[_track(r) for r in results if r.get("wrapperType") == "track"])  # fmt: skip

    def get_playlist(self, playlist_id: str) -> ExternalCollection:
        raise AuthRequired("Apple Music playlists need an Apple MusicKit developer token, which this build doesn't use. "
                           "Export the playlist to a file and import that instead.")  # fmt: skip
