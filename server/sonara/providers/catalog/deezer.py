"""Deezer's public API (no account needed): catalog search and metadata, public playlists, 30-second previews.

Deezer allows about 50 requests per five seconds. Full tracks are never downloaded or streamed: Deezer offers
no authorized way to do that for third parties.
"""

from __future__ import annotations

import re
from typing import Any

from sonara.providers.catalog import http
from sonara.providers.catalog.base import (
    Capability,
    ExternalCollection,
    ExternalTrack,
    NotFoundError,
    Provider,
    ProviderError,
    Ref,
    Unavailable,
)

API = "https://api.deezer.com"
_URL = re.compile(
    r"^https?://(?:www\.)?deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?(track|album|artist|playlist)/(\d+)", re.I
)
MAX_TRACKS = 2000


def _check(data: Any) -> Any:
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        code = data["error"].get("code")
        if code == 800:
            raise NotFoundError("Deezer has no such item")
        if code in (4, 700):
            raise Unavailable("Deezer is busy; try again in a moment")
        raise ProviderError(f"Deezer error: {data['error'].get('message', 'unknown')}")
    return data


def _year(date: Any) -> int | None:
    text = str(date or "")
    return int(text[:4]) if text[:4].isdigit() else None


def _track(item: dict[str, Any], album: dict[str, Any] | None = None) -> ExternalTrack:
    album = item.get("album") or album or {}
    artists = [
        c["name"] for c in item.get("contributors") or [] if c.get("role", "Main") == "Main" and c.get("name")
    ]
    if not artists and (item.get("artist") or {}).get("name"):
        artists = [item["artist"]["name"]]
    return ExternalTrack(
        provider="deezer", id=str(item.get("id")), title=str(item.get("title") or ""), artists=artists,
        album=album.get("title"), duration_ms=int(item["duration"]) * 1000 if item.get("duration") else None,
        isrc=item.get("isrc"), explicit=item.get("explicit_lyrics"), release_year=_year(item.get("release_date")),
        url=item.get("link"), artwork_url=album.get("cover_big") or album.get("cover_medium"),
        preview_url=item.get("preview") or None,
    )  # fmt: skip


class Deezer(Provider):
    id = "deezer"
    name = "Deezer"
    description = "Search the Deezer catalog, import public playlists, albums and artists' top tracks, and hear 30-second previews."
    capabilities = frozenset({Capability.TRACK_SEARCH, Capability.ALBUM_SEARCH, Capability.ARTIST_SEARCH,
                              Capability.PLAYLIST_IMPORT, Capability.CATALOG_METADATA, Capability.ARTWORK,
                              Capability.AUDIO_PREVIEWS})  # fmt: skip
    terms = "Deezer API terms; metadata and previews only, no full-track streaming or downloads."
    url_hosts = ("deezer.com", "www.deezer.com")

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return _check(http.get_json(self.id, f"{API}{path}", params, interval_ms=110))

    def parse_url(self, url: str) -> Ref | None:
        m = _URL.match(url.strip())
        return Ref(self.id, m[1].lower(), m[2], url.strip()) if m else None

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        data = self._get("/search", {"q": query, "limit": limit})
        return [_track(i) for i in data.get("data") or []]

    def search_albums(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        data = self._get("/search/album", {"q": query, "limit": limit})
        return [ExternalCollection(self.id, "album", str(a["id"]), a.get("title") or "", owner=(a.get("artist") or {}).get("name"),
                                   url=a.get("link"), artwork_url=a.get("cover_big"), total=a.get("nb_tracks"))
                for a in data.get("data") or []]  # fmt: skip

    def search_artists(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        data = self._get("/search/artist", {"q": query, "limit": limit})
        return [ExternalCollection(self.id, "artist", str(a["id"]), a.get("name") or "", url=a.get("link"),
                                   artwork_url=a.get("picture_big")) for a in data.get("data") or []]  # fmt: skip

    def get_track(self, track_id: str) -> ExternalTrack:
        return _track(self._get(f"/track/{int(track_id)}"))

    def get_preview(self, track_id: str) -> str | None:
        return self.get_track(track_id).preview_url

    def _paged(self, first: dict[str, Any], album: dict[str, Any] | None = None) -> list[ExternalTrack]:
        tracks = [_track(i, album) for i in first.get("data") or []]
        url = first.get("next")
        while url and len(tracks) < MAX_TRACKS:
            page = _check(http.get_json(self.id, str(url), interval_ms=110))
            tracks += [_track(i, album) for i in page.get("data") or []]
            url = page.get("next")
        return tracks[:MAX_TRACKS]

    def get_album(self, album_id: str) -> ExternalCollection:
        data = self._get(f"/album/{int(album_id)}")
        album = {"title": data.get("title"), "cover_big": data.get("cover_big")}
        tracks = self._paged(data.get("tracks") or {}, album)
        year = _year(data.get("release_date"))
        for t in tracks:
            t.release_year = t.release_year or year
        return ExternalCollection(self.id, "album", album_id, data.get("title") or "", owner=(data.get("artist") or {}).get("name"),
                                  url=data.get("link"), artwork_url=data.get("cover_big"), tracks=tracks, total=data.get("nb_tracks"))  # fmt: skip

    def get_artist(self, artist_id: str) -> ExternalCollection:
        artist = self._get(f"/artist/{int(artist_id)}")
        top = self._get(f"/artist/{int(artist_id)}/top", {"limit": 50})
        return ExternalCollection(self.id, "artist", artist_id, f"{artist.get('name', 'Artist')}: top tracks", owner=artist.get("name"),
                                  url=artist.get("link"), artwork_url=artist.get("picture_big"),
                                  tracks=[_track(i) for i in top.get("data") or []])  # fmt: skip

    def get_playlist(self, playlist_id: str) -> ExternalCollection:
        data = self._get(f"/playlist/{int(playlist_id)}")
        return ExternalCollection(self.id, "playlist", playlist_id, data.get("title") or "Deezer playlist",
                                  owner=(data.get("creator") or {}).get("name"), description=data.get("description") or "",
                                  url=data.get("link"), artwork_url=data.get("picture_big"),
                                  tracks=self._paged(data.get("tracks") or {}), total=data.get("nb_tracks"))  # fmt: skip

    def check_health(self) -> dict[str, Any]:
        try:
            self._get("/search", {"q": "test", "limit": 1})
        except ProviderError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}
