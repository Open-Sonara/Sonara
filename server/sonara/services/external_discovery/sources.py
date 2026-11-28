"""Discovery sources: what each enabled provider can tell about music outside the library.

A source offers some of: similar artists, an artist's top tracks, an artist's recent releases, top tracks of a
genre, and recommendations for a seed. Deezer's public API offers all but the last; Last.fm (with the operator's
key) offers similar artists, top tracks and genre (tag) charts; modules with the ``recommendations`` capability
answer seeds. Spotify's recommendation endpoint is not needed or used. Every call is bounded and failures only
leave a section out.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sonara.providers.catalog.base import Capability, ExternalTrack, Provider, ProviderError

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ExtArtist:
    name: str
    provider: str
    external_id: str | None = None
    fans: int | None = None
    artwork_url: str | None = None
    url: str | None = None


@dataclass(slots=True)
class Source:
    id: str
    name: str
    provider: Provider | None = None
    budget: int = 40  # calls per generation
    used: int = 0
    errors: list[str] = field(default_factory=list)

    def _spend(self) -> bool:
        if self.used >= self.budget:
            return False
        self.used += 1
        return True

    # Each method returns [] when the source can't answer (never raises).
    def similar_artists(self, name: str, limit: int = 10) -> list[ExtArtist]:
        return []

    def top_tracks(self, artist: ExtArtist, limit: int = 5) -> list[ExternalTrack]:
        return []

    def new_releases(self, artist: ExtArtist, days: int = 30) -> list[ExternalTrack]:
        return []

    def genre_tracks(self, genre: str, limit: int = 20) -> list[ExternalTrack]:
        return []

    def recommendations(self, seed: str, limit: int = 20) -> list[ExternalTrack]:
        return []

    def search(self, query: str, limit: int = 10) -> list[ExternalTrack]:
        provider = self.provider
        if provider is None or not provider.supports(Capability.TRACK_SEARCH) or not self._spend():
            return []
        try:
            return provider.search_tracks(query, limit=limit)
        except ProviderError as exc:
            self.errors.append(str(exc))
            return []


class DeezerSource(Source):
    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        assert self.provider is not None
        if not self._spend():
            return None
        try:
            return self.provider._get(path, params)  # type: ignore[attr-defined]
        except ProviderError as exc:
            self.errors.append(str(exc))
            return None

    def _artist_id(self, artist: ExtArtist) -> str | None:
        if artist.provider == "deezer" and artist.external_id:
            return artist.external_id
        found = self._get("/search/artist", {"q": artist.name, "limit": 1})
        items = (found or {}).get("data") or []
        if items and str(items[0].get("name", "")).casefold() == artist.name.casefold():
            artist.external_id, artist.provider = str(items[0]["id"]), "deezer"
            return artist.external_id
        return None

    def similar_artists(self, name: str, limit: int = 10) -> list[ExtArtist]:
        artist_id = self._artist_id(ExtArtist(name=name, provider="deezer"))
        if artist_id is None:
            return []
        data = self._get(f"/artist/{int(artist_id)}/related", {"limit": limit}) or {}
        return [ExtArtist(name=a.get("name") or "", provider="deezer", external_id=str(a.get("id")), fans=a.get("nb_fan"),
                          artwork_url=a.get("picture_big"), url=a.get("link")) for a in data.get("data") or [] if a.get("name")]  # fmt: skip

    def top_tracks(self, artist: ExtArtist, limit: int = 5) -> list[ExternalTrack]:
        from sonara.providers.catalog.deezer import _track

        artist_id = self._artist_id(artist)
        if artist_id is None:
            return []
        data = self._get(f"/artist/{int(artist_id)}/top", {"limit": limit}) or {}
        return [_track(i) for i in data.get("data") or []][:limit]

    def new_releases(self, artist: ExtArtist, days: int = 30) -> list[ExternalTrack]:
        from sonara.providers.catalog.deezer import _track

        artist_id = self._artist_id(artist)
        if artist_id is None:
            return []
        data = self._get(f"/artist/{int(artist_id)}/albums", {"limit": 25}) or {}
        since = (date.today() - timedelta(days=days)).isoformat()
        out: list[ExternalTrack] = []
        for album in sorted(
            data.get("data") or [], key=lambda a: str(a.get("release_date") or ""), reverse=True
        ):
            if str(album.get("release_date") or "") < since:
                break
            detail = self._get(f"/album/{int(album['id'])}") or {}
            meta = {"title": detail.get("title"), "cover_big": detail.get("cover_big")}
            for item in ((detail.get("tracks") or {}).get("data") or [])[:3]:
                track = _track(item, meta)
                track.release_year = track.release_year or (
                    int(album["release_date"][:4]) if album.get("release_date") else None
                )
                out.append(track)
        return out

    def genre_tracks(self, genre: str, limit: int = 20) -> list[ExternalTrack]:
        from sonara.providers.catalog.deezer import _track

        genres = self._get("/genre") or {}
        wanted = genre.casefold()
        match = next(
            (g for g in genres.get("data") or [] if str(g.get("name", "")).casefold() == wanted), None
        )
        match = match or next(
            (g for g in genres.get("data") or [] if wanted in str(g.get("name", "")).casefold()), None
        )
        if match is None or not match.get("id"):
            return []
        data = self._get(f"/chart/{int(match['id'])}/tracks", {"limit": limit}) or {}
        return [_track(i) for i in data.get("data") or []][:limit]


class LastfmSource(Source):
    def __init__(self, key: str) -> None:
        super().__init__(id="lastfm", name="Last.fm", budget=30)
        self.key = key

    def _get(self, params: dict[str, str]) -> dict[str, Any]:
        from sonara.providers.metadata import lastfm

        if not self._spend():
            return {}
        try:
            return dict(lastfm._get(params, self.key))
        except Exception as exc:
            self.errors.append(str(exc))
            return {}

    @staticmethod
    def _track(item: dict[str, Any]) -> ExternalTrack | None:
        name = item.get("name")
        artist = item.get("artist")
        artist_name = artist.get("name") if isinstance(artist, dict) else artist
        if not name or not artist_name:
            return None
        url = (
            item.get("url")
            if isinstance(item.get("url"), str) and item["url"].startswith("https://")
            else None
        )
        raw = str(item.get("duration") or "")
        seconds = int(raw) if raw.isdigit() else 0
        duration_ms = (
            seconds if seconds > 10_000 else seconds * 1000
        ) or None  # Last.fm mixes seconds and ms
        return ExternalTrack(provider="lastfm", id=(url or f"{artist_name}|{name}")[:200], title=str(name)[:500],
                             artists=[str(artist_name)[:300]], url=url, duration_ms=duration_ms)  # fmt: skip

    def similar_artists(self, name: str, limit: int = 10) -> list[ExtArtist]:
        data = self._get({"method": "artist.getsimilar", "artist": name, "limit": str(limit)})
        items = ((data.get("similarartists") or {}).get("artist")) or []
        return [
            ExtArtist(name=str(a.get("name")), provider="lastfm", url=a.get("url"))
            for a in items
            if isinstance(a, dict) and a.get("name")
        ]

    def top_tracks(self, artist: ExtArtist, limit: int = 5) -> list[ExternalTrack]:
        data = self._get({"method": "artist.gettoptracks", "artist": artist.name, "limit": str(limit)})
        items = ((data.get("toptracks") or {}).get("track")) or []
        return [t for t in (self._track(i) for i in items if isinstance(i, dict)) if t][:limit]

    def genre_tracks(self, genre: str, limit: int = 20) -> list[ExternalTrack]:
        data = self._get({"method": "tag.gettoptracks", "tag": genre, "limit": str(limit)})
        items = ((data.get("tracks") or {}).get("track")) or []
        return [t for t in (self._track(i) for i in items if isinstance(i, dict)) if t][:limit]


class ProviderRecommendations(Source):
    """Any provider (modules included) that answers ``get_recommendations``."""

    def recommendations(self, seed: str, limit: int = 20) -> list[ExternalTrack]:
        if self.provider is None or not self._spend():
            return []
        try:
            return self.provider.get_recommendations(seed, limit=limit)
        except ProviderError as exc:
            self.errors.append(str(exc))
            return []


def available(db: Any, allowed: list[str] | None = None) -> list[Source]:
    """The sources this server can use (enabled integrations, configured keys, enabled modules)."""
    from sonara.core.config import get_settings
    from sonara.providers.catalog import registry
    from sonara.services.providers import disabled

    off = disabled(db)
    out: list[Source] = []
    for provider in registry.all_providers():
        if provider.id in off or not provider.available() or (allowed and provider.id not in allowed):
            continue
        if provider.id == "deezer":
            out.append(DeezerSource(id="deezer", name=provider.name, provider=provider))
        elif provider.supports(Capability.RECOMMENDATIONS):
            out.append(
                ProviderRecommendations(id=provider.id, name=provider.name, provider=provider, budget=10)
            )
        elif provider.supports(Capability.TRACK_SEARCH) and provider.id in ("apple_music", "musicbrainz"):
            out.append(
                Source(id=provider.id, name=provider.name, provider=provider, budget=10)
            )  # search only
    key = getattr(get_settings(), "lastfm_api_key", None)
    if key and "lastfm" not in off and (not allowed or "lastfm" in allowed):
        out.append(LastfmSource(key))
    return out
