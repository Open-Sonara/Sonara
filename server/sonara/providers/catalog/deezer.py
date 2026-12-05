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
MAX_DISCOGRAPHY_PAGES = 10  # an artist's albums, a hundred per page
# Deezer's record_type -> (release type, secondary types)
_RECORD_TYPES = {
    "album": ("album", ()),
    "ep": ("ep", ()),
    "single": ("single", ()),
    "compile": ("album", ("compilation",)),
}
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


def _check(data: Any) -> Any:
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        code = data["error"].get("code")
        if code == 800:
            raise NotFoundError("Deezer has no such item")
        if code in (4, 700):
            raise Unavailable("Deezer is busy; try again in a moment")
        raise ProviderError(f"Deezer error: {data['error'].get('message', 'unknown')}")
    return data


def _date(value: Any) -> str | None:
    text = str(value or "").strip()
    return text if _DATE.fullmatch(text) and not text.startswith("0000") else None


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
    description = "Search the Deezer catalog, import and follow public playlists, albums and artists' top tracks, and hear 30-second previews."
    capabilities = frozenset({Capability.TRACK_SEARCH, Capability.ALBUM_SEARCH, Capability.ARTIST_SEARCH,
                              Capability.PLAYLIST_IMPORT, Capability.PLAYLIST_SYNC, Capability.CATALOG_METADATA,
                              Capability.ARTWORK,
                              Capability.AUDIO_PREVIEWS, Capability.ARTIST_DISCOGRAPHY,
                              Capability.RELEASE_TRACKLISTS})  # fmt: skip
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

    # --- catalog work (Phase 35): an artist's albums and tracklists with discs and positions. Deezer lists every
    # edition as its own album (no release groups); Sonara groups them by artist and title.

    def _release_summary(self, item: dict[str, Any]) -> ExternalCollection:
        release_type, secondary = _RECORD_TYPES.get(str(item.get("record_type") or "album"), ("other", ()))
        upc = str(item.get("upc") or "").strip()
        return ExternalCollection(self.id, "album", str(item.get("id")), str(item.get("title") or ""),
                                  owner=(item.get("artist") or {}).get("name"), url=item.get("link"),
                                  artwork_url=item.get("cover_big") or item.get("cover_medium"),
                                  total=item.get("nb_tracks"), release_date=_date(item.get("release_date")),
                                  release_type=release_type, secondary_types=list(secondary), status="official",
                                  barcode=upc[:32] or None)  # fmt: skip

    def get_artist_discography(self, artist_id: str, *, release_types: list[str] | None = None,
                               limit: int = 100, offset: int = 0) -> list[ExternalCollection]:  # fmt: skip
        """The artist's albums, EPs, singles and compilations, newest first, each its own edition. Without
        ``release_types``: one request per page. Deezer can't filter by type, so with ``release_types`` the list is
        walked from its start (a hundred per request, at most ten) and ``offset`` counts matching albums."""
        wanted = set(release_types or ())
        if not wanted:
            data = self._get(
                f"/artist/{int(artist_id)}/albums",
                {"limit": max(1, min(limit, 100)), "index": max(0, offset)},
            )
            return [
                self._release_summary(a)
                for a in data.get("data") or []
                if isinstance(a, dict) and a.get("id")
            ]
        found: list[ExternalCollection] = []
        skipped = index = 0
        for _ in range(MAX_DISCOGRAPHY_PAGES):
            data = self._get(f"/artist/{int(artist_id)}/albums", {"limit": 100, "index": index})
            items = [a for a in data.get("data") or [] if isinstance(a, dict) and a.get("id")]
            for item in items:
                release = self._release_summary(item)
                if release.release_type not in wanted and not wanted & set(release.secondary_types):
                    continue
                if skipped < offset:
                    skipped += 1
                    continue
                found.append(release)
                if len(found) >= limit:
                    return found
            if len(items) < 100 or not data.get("next"):
                break
            index += 100
        return found

    def get_release(self, release_id: str) -> ExternalCollection:
        """An album with its whole tracklist (``disk_number``, ``track_position``, ISRCs) and barcode (UPC). Two
        requests, one more per further hundred tracks."""
        data = self._get(f"/album/{int(release_id)}")
        album = {"title": data.get("title"), "cover_big": data.get("cover_big")}
        page = self._get(f"/album/{int(release_id)}/tracks", {"limit": 100})
        items = [i for i in page.get("data") or [] if isinstance(i, dict)]
        url = page.get("next")
        while url and len(items) < MAX_TRACKS:
            more = _check(http.get_json(self.id, str(url), interval_ms=110))
            items += [i for i in more.get("data") or [] if isinstance(i, dict)]
            url = more.get("next")
        found = self._release_summary({**data, "id": data.get("id") or release_id})
        # the full album names its label and genres (Phase 37); Deezer gives no catalog number or release events
        found.label = str(data.get("label") or "").strip()[:300] or None
        genres = (data.get("genres") or {}).get("data") if isinstance(data.get("genres"), dict) else None
        found.genres = [str(g["name"]).strip().lower()[:64] for g in genres or []
                        if isinstance(g, dict) and str(g.get("name") or "").strip()][:10]  # fmt: skip
        year = _year(data.get("release_date"))
        for order, item in enumerate(items[:MAX_TRACKS], start=1):
            track = _track(item, album)
            track.release_year = track.release_year or year
            track.disc_number = int(item.get("disk_number") or 1)
            track.position = int(item.get("track_position") or order)
            track.isrcs = [track.isrc.upper()] if track.isrc else []
            found.tracks.append(track)
        found.disc_count = max((t.disc_number or 1 for t in found.tracks), default=None)
        found.total = int(data.get("nb_tracks") or 0) or len(found.tracks)
        return found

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
