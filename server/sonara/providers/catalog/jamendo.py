"""Jamendo: independent music under Creative Commons licenses (https://developer.jamendo.com).

Needs your own free client ID (Settings → Integrations → API keys, or ``SONARA_JAMENDO_CLIENT_ID``); the API is free for non-commercial use. Search,
metadata, artwork, albums, artists' top tracks and public playlists come from the API, and every track can be
heard in full (Jamendo's own stream). Tracks can be downloaded only where the artist allows downloads
(``audiodownload_allowed``) and an administrator authorized Jamendo for acquisition; the license link is kept.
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
from sonara.services import service_keys

API = "https://api.jamendo.com/v3.0"
URL = re.compile(r"^https?://(?:www\.)?jamendo\.com/(?:[a-z]{2}/)?(track|album|artist|playlist)/(\d+)", re.I)
MAX_TRACKS = 1000


def client_id() -> str | None:
    return service_keys.get("jamendo_client_id")


def year_of(value: Any) -> int | None:
    text = str(value or "")
    return int(text[:4]) if text[:4].isdigit() else None


def track_of(item: dict[str, Any], album: dict[str, Any] | None = None) -> ExternalTrack:
    album = album or {}
    track_id = str(item.get("id") or "")
    duration = item.get("duration")
    return ExternalTrack(
        provider="jamendo", id=track_id, title=str(item.get("name") or ""),
        artists=[str(item["artist_name"])] if item.get("artist_name") else ([album["artist"]] if album.get("artist") else []),
        album=item.get("album_name") or album.get("name"),
        duration_ms=int(duration) * 1000 if isinstance(duration, int | float) and duration > 0 else None,
        release_year=year_of(item.get("releasedate") or album.get("releasedate")),
        url=f"https://www.jamendo.com/track/{track_id}",
        artwork_url=item.get("album_image") or item.get("image") or album.get("image") or None,
        preview_url=str(item["audio"]) if str(item.get("audio") or "").startswith("https://") else None,
    )  # fmt: skip


class Jamendo(Provider):
    id = "jamendo"
    name = "Jamendo"
    description = (
        "Independent music under Creative Commons licenses: search, albums, artists, public playlists, full-length "
        "listening, and downloads where the artist allows them."
    )
    capabilities = frozenset({Capability.TRACK_SEARCH, Capability.ALBUM_SEARCH, Capability.ARTIST_SEARCH,
                              Capability.PLAYLIST_IMPORT, Capability.CATALOG_METADATA, Capability.ARTWORK,
                              Capability.AUDIO_PREVIEWS, Capability.AUTHORIZED_ACQUISITION})  # fmt: skip
    requires = "a free client ID from developer.jamendo.com, added in Settings → Integrations → API keys"
    terms = (
        "Jamendo API terms: free for non-commercial use with your own client ID. Music is under Creative Commons "
        "licenses; downloads only where the artist allows them, keeping the license."
    )
    url_hosts = ("jamendo.com", "www.jamendo.com")

    def available(self) -> bool:
        return client_id() is not None

    def get(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        key = client_id()
        if key is None:
            raise AuthRequired("Jamendo needs a client ID (Settings → Integrations → API keys).")
        data = http.get_json(
            self.id, f"{API}{path}", {"client_id": key, "format": "json", **params}, interval_ms=100
        )
        headers = data.get("headers") if isinstance(data, dict) else None
        if not isinstance(headers, dict) or headers.get("status") != "success":
            message = str((headers or {}).get("error_message") or "unknown error")[:200]
            if "client" in message.lower():
                raise AuthRequired(f"Jamendo rejected the client ID: {message}")
            raise ProviderError(f"Jamendo error: {message}")
        results = data.get("results")
        return [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []

    def parse_url(self, url: str) -> Ref | None:
        m = URL.match(url.strip())
        return Ref(self.id, m[1].lower(), m[2], url.strip()) if m else None

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        return [track_of(i) for i in self.get("/tracks/", {"search": query, "limit": limit})]

    def search_albums(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        return [ExternalCollection(self.id, "album", str(a.get("id")), str(a.get("name") or ""), owner=a.get("artist_name"),
                                   url=f"https://www.jamendo.com/album/{a.get('id')}", artwork_url=a.get("image") or None)
                for a in self.get("/albums/", {"namesearch": query, "limit": limit})]  # fmt: skip

    def search_artists(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        return [ExternalCollection(self.id, "artist", str(a.get("id")), str(a.get("name") or ""),
                                   url=f"https://www.jamendo.com/artist/{a.get('id')}", artwork_url=a.get("image") or None)
                for a in self.get("/artists/", {"namesearch": query, "limit": limit})]  # fmt: skip

    def track_item(self, track_id: str) -> dict[str, Any]:
        """The raw API item (with the download fields acquisition needs)."""
        found = self.get("/tracks/", {"id": int(track_id)})
        if not found:
            raise NotFoundError("Jamendo has no such track")
        return found[0]

    def get_track(self, track_id: str) -> ExternalTrack:
        return track_of(self.track_item(track_id))

    def get_preview(self, track_id: str) -> str | None:
        return self.get_track(track_id).preview_url

    def get_album(self, album_id: str) -> ExternalCollection:
        albums = self.get("/albums/", {"id": int(album_id)})
        if not albums:
            raise NotFoundError("Jamendo has no such album")
        album = albums[0]
        info = {"name": album.get("name"), "artist": album.get("artist_name"), "image": album.get("image"),
                "releasedate": album.get("releasedate")}  # fmt: skip
        tracks = [track_of(i, info) for i in self.get("/tracks/", {"album_id": int(album_id), "order": "position",
                                                                  "limit": 200})]  # fmt: skip
        return ExternalCollection(self.id, "album", album_id, str(album.get("name") or ""), owner=album.get("artist_name"),
                                  url=f"https://www.jamendo.com/album/{album_id}", artwork_url=album.get("image") or None,
                                  tracks=tracks, total=len(tracks))  # fmt: skip

    def get_artist(self, artist_id: str) -> ExternalCollection:
        artists = self.get("/artists/", {"id": int(artist_id)})
        if not artists:
            raise NotFoundError("Jamendo has no such artist")
        artist = artists[0]
        tracks = [track_of(i) for i in self.get("/tracks/", {"artist_id": int(artist_id), "order": "popularity_total",
                                                             "limit": 50})]  # fmt: skip
        return ExternalCollection(self.id, "artist", artist_id, f"{artist.get('name') or 'Artist'}: top tracks",
                                  owner=artist.get("name"), url=f"https://www.jamendo.com/artist/{artist_id}",
                                  artwork_url=artist.get("image") or None, tracks=tracks, total=len(tracks))  # fmt: skip

    def get_playlist(self, playlist_id: str) -> ExternalCollection:
        found = self.get("/playlists/tracks/", {"id": int(playlist_id), "limit": 200})
        if not found:
            raise NotFoundError("Jamendo has no such playlist")
        playlist = found[0]
        tracks = [track_of(i) for i in playlist.get("tracks") or [] if isinstance(i, dict)][:MAX_TRACKS]
        return ExternalCollection(self.id, "playlist", playlist_id, str(playlist.get("name") or "Jamendo playlist"),
                                  owner=playlist.get("user_name"), url=f"https://www.jamendo.com/playlist/{playlist_id}",
                                  tracks=tracks, total=len(tracks))  # fmt: skip

    def check_health(self) -> dict[str, Any]:
        if not self.available():
            return {"ok": False, "error": "No Jamendo client ID (Settings → Integrations → API keys)"}
        try:
            self.get("/tracks/", {"limit": 1})
        except ProviderError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}
