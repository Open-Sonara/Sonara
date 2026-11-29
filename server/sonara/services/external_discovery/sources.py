"""Discovery sources: what each enabled provider can tell about music outside the library.

A source offers some of: similar artists, an artist's top tracks, an artist's recent releases and albums, top tracks
of a genre or tag, tracks similar to a track, and recommendations for a seed. Only public, documented APIs are used,
within their terms:

* **Deezer** (public API): similar ("related") artists, top tracks, releases and albums, genre charts.
* **Last.fm** (the operator's key): similar artists, top tracks, similar tracks (``track.getSimilar``) and tag charts,
  which also answer decades ("80s"), languages ("japanese") and moods ("chill").
* **ListenBrainz** (public API, no account): similar artists from listening data (``/1/lb-radio/artist``) and an
  artist's most listened recordings (``/1/popularity/top-recordings-for-artist``). Artists are named by MusicBrainz ids.
* **MusicBrainz** (public API): artist relationships, i.e. members, bands, collaborations and side projects.
* **Modules** with the ``recommendations`` capability answer seeds.

YouTube, Spotify, SoundCloud, Apple Music, TIDAL, Jamendo and the Internet Archive offer no recommendations Sonara
may use (see :data:`NOT_FOR_DISCOVERY`). Spotify's recommendation endpoint is not needed or used. Every call is
bounded and failures only leave a section out.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sonara.providers.catalog.base import Capability, ExternalTrack, Provider, ProviderError

logger = logging.getLogger(__name__)

LISTENBRAINZ_API = "https://api.listenbrainz.org/1"
LISTENBRAINZ_INTERVAL_MS = 1000  # "never more than one call per second" (ListenBrainz API docs)

# What each kind of source can supply, in words for the settings page.
OFFERS: dict[str, tuple[str, ...]] = {
    "deezer": ("similar artists", "top tracks", "new releases", "albums", "genre charts", "previews"),
    "lastfm": (
        "similar artists",
        "similar tracks",
        "top tracks",
        "tag charts (genres, decades, languages, moods)",
    ),
    "listenbrainz": ("similar artists from listening data", "most listened recordings"),
    "musicbrainz": ("artist relationships (members, bands, collaborations)",),
    "module": ("the module's own recommendations",),
}
NOT_FOR_DISCOVERY: dict[str, str] = {
    "spotify": "Spotify is used for playlists and metadata only; Sonara doesn't use its recommendation API.",
    "youtube": "YouTube has no public recommendation API Sonara may use; it is used for authorized acquisition and videos.",
    "soundcloud": "SoundCloud's public API has no recommendations; it is used for search, imports and authorized downloads.",
    "apple_music": "Apple Music recommendations need a subscriber's account; its catalog is only searched for originals.",
    "tidal": "TIDAL's public API has no recommendations; it is used for playlist imports.",
    "jamendo": "Jamendo is used for search, listening and authorized downloads, not for suggestions.",
    "internet_archive": "The Internet Archive has no recommendations; it is used for imports and authorized downloads.",
    "feeds": "Feeds only list what their publishers post; follow them from Subscriptions.",
    "local": "Your library is Discover's other half: its shelves come from what you already have.",
}


@dataclass(slots=True)
class ExtArtist:
    name: str
    provider: str
    external_id: str | None = None
    fans: int | None = None
    artwork_url: str | None = None
    url: str | None = None
    relation: str | None = None  # how it relates to the seed, e.g. "A member of" (MusicBrainz)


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

    def albums(
        self, artist: ExtArtist, limit: int = 3, skip: set[str] | None = None
    ) -> list[tuple[dict[str, Any], ExternalTrack]]:
        """The artist's albums and EPs, newest first, each with one track to stand for it (``skip``: folded titles)."""
        return []

    def genre_tracks(self, genre: str, limit: int = 20) -> list[ExternalTrack]:
        return []

    def tag_tracks(self, tag: str, limit: int = 20) -> list[ExternalTrack]:
        """Top tracks of a free-form tag (a decade, a language, a mood); only Last.fm has tags."""
        return []

    def similar_tracks(self, artist: str, title: str, limit: int = 10) -> list[ExternalTrack]:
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

    def _artist_albums(self, artist_id: str) -> list[dict[str, Any]]:
        cache: dict[str, list[dict[str, Any]]] = self.__dict__.setdefault("_albums", {})
        if artist_id not in cache:
            data = self._get(f"/artist/{int(artist_id)}/albums", {"limit": 25}) or {}
            cache[artist_id] = sorted(
                (a for a in data.get("data") or [] if isinstance(a, dict) and a.get("id")),
                key=lambda a: str(a.get("release_date") or ""),
                reverse=True,
            )
        return cache[artist_id]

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

    def _album_tracks(self, album: dict[str, Any], count: int) -> list[ExternalTrack]:
        from sonara.providers.catalog.deezer import _track

        detail = self._get(f"/album/{int(album['id'])}") or {}
        meta = {
            "title": detail.get("title") or album.get("title"),
            "cover_big": detail.get("cover_big") or album.get("cover_big"),
        }
        year = (
            int(str(album["release_date"])[:4])
            if str(album.get("release_date") or "")[:4].isdigit()
            else None
        )
        items = sorted(
            ((detail.get("tracks") or {}).get("data") or []), key=lambda i: -int(i.get("rank") or 0)
        )
        out = []
        for item in items[:count]:
            track = _track(item, meta)
            track.release_year = track.release_year or year
            out.append(track)
        return out

    def new_releases(self, artist: ExtArtist, days: int = 30) -> list[ExternalTrack]:
        artist_id = self._artist_id(artist)
        if artist_id is None:
            return []
        since = (date.today() - timedelta(days=days)).isoformat()
        out: list[ExternalTrack] = []
        for album in self._artist_albums(artist_id):
            if str(album.get("release_date") or "") < since:
                break
            out += self._album_tracks(album, 3)
        return out

    def albums(
        self, artist: ExtArtist, limit: int = 3, skip: set[str] | None = None
    ) -> list[tuple[dict[str, Any], ExternalTrack]]:
        from sonara.services.library.text import fold

        artist_id = self._artist_id(artist)
        if artist_id is None:
            return []
        out: list[tuple[dict[str, Any], ExternalTrack]] = []
        for album in self._artist_albums(artist_id):
            if len(out) >= limit:
                break
            if str(album.get("record_type") or "album") not in ("album", "ep"):
                continue
            if skip and fold(str(album.get("title") or "")) in skip:
                continue
            tracks = self._album_tracks(album, 1)
            if tracks:
                out.append((album, tracks[0]))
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

    def _tracks(self, data: dict[str, Any], key: str, limit: int) -> list[ExternalTrack]:
        items = ((data.get(key) or {}).get("track")) or []
        if isinstance(items, dict):
            items = [items]
        return [t for t in (self._track(i) for i in items if isinstance(i, dict)) if t][:limit]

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
        return self._tracks(data, "toptracks", limit)

    def genre_tracks(self, genre: str, limit: int = 20) -> list[ExternalTrack]:
        return self.tag_tracks(genre, limit)

    def tag_tracks(self, tag: str, limit: int = 20) -> list[ExternalTrack]:
        data = self._get({"method": "tag.gettoptracks", "tag": tag, "limit": str(limit)})
        return self._tracks(data, "tracks", limit)

    def similar_tracks(self, artist: str, title: str, limit: int = 10) -> list[ExternalTrack]:
        data = self._get(
            {"method": "track.getsimilar", "artist": artist, "track": title, "limit": str(limit)}
        )
        return self._tracks(data, "similartracks", limit)


def artist_mbid(name: str) -> str | None:
    """The MusicBrainz id of an artist named exactly ``name`` (cached by the MusicBrainz client)."""
    from sonara.core.config import get_settings
    from sonara.providers.metadata import musicbrainz as mb
    from sonara.services.library.text import fold

    data = mb.get_json("artist", {"query": f"artist:{mb._lucene(name)}", "limit": "5"},
                       contact=get_settings().musicbrainz_contact)  # fmt: skip
    wanted = fold(name)
    for item in (data or {}).get("artists") or []:
        if isinstance(item, dict) and item.get("id") and fold(str(item.get("name") or "")) == wanted:
            score = item.get("score")
            if not isinstance(score, int) or score >= 90:
                return str(item["id"])
    return None


class MusicBrainzSource(Source):
    """Artist relationships from MusicBrainz (and search, for originals and versions). One request a second."""

    # (relationship type, direction seen from the seed) -> how the related artist relates to the seed
    # ("member of band": a person is entity 0, the band entity 1; "collaboration": a participant, the collaboration.)
    RELATIONS = {("member of band", "backward"): "A member of", ("member of band", "forward"): "A band featuring",
                 ("collaboration", "forward"): "A collaboration featuring", ("collaboration", "backward"): "Part of",
                 ("is person", "forward"): "Another name of", ("is person", "backward"): "Another name of"}  # fmt: skip

    def _mbid(self, name: str) -> str | None:
        from sonara.providers.metadata import musicbrainz as mb

        if not self._spend():
            return None
        try:
            return artist_mbid(name)
        except mb.MusicBrainzError as exc:
            self.errors.append(str(exc))
            return None

    def similar_artists(self, name: str, limit: int = 10) -> list[ExtArtist]:
        from sonara.core.config import get_settings
        from sonara.providers.metadata import musicbrainz as mb

        mbid = self._mbid(name)
        if mbid is None or not self._spend():
            return []
        try:
            data = mb.get_json(
                f"artist/{mbid}", {"inc": "artist-rels"}, contact=get_settings().musicbrainz_contact
            )
        except mb.MusicBrainzError as exc:
            self.errors.append(str(exc))
            return []
        out: list[ExtArtist] = []
        for rel in (data or {}).get("relations") or []:
            other = rel.get("artist") if isinstance(rel, dict) else None
            phrase = self.RELATIONS.get((str(rel.get("type")), str(rel.get("direction"))))
            if not isinstance(other, dict) or not other.get("name") or phrase is None:
                continue
            if any(a.external_id == other.get("id") for a in out):
                continue
            out.append(ExtArtist(name=str(other["name"])[:300], provider="musicbrainz", external_id=str(other.get("id") or "") or None,
                                 url=f"https://musicbrainz.org/artist/{other['id']}" if other.get("id") else None,
                                 relation=phrase))  # fmt: skip
        return out[:limit]


class ListenBrainzSource(Source):
    """Similar artists and popular recordings from ListenBrainz's public API (no account, one call a second)."""

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        from sonara.providers.catalog import http

        if not self._spend():
            return None
        try:
            return http.get_json(
                "listenbrainz", f"{LISTENBRAINZ_API}{path}", params, interval_ms=LISTENBRAINZ_INTERVAL_MS
            )
        except ProviderError as exc:
            self.errors.append(str(exc))
            return None

    def _mbid(self, artist: ExtArtist) -> str | None:
        from sonara.providers.metadata import musicbrainz as mb

        if artist.provider in ("listenbrainz", "musicbrainz") and artist.external_id:
            return artist.external_id
        if not self._spend():
            return None
        try:
            found = artist_mbid(artist.name)
        except mb.MusicBrainzError as exc:
            self.errors.append(str(exc))
            return None
        if found:
            artist.external_id, artist.provider = found, "listenbrainz"
        return found

    def similar_artists(self, name: str, limit: int = 10) -> list[ExtArtist]:
        mbid = self._mbid(ExtArtist(name=name, provider="listenbrainz"))
        if mbid is None:
            return []
        data = self._get(f"/lb-radio/artist/{mbid}", {"mode": "easy", "max_similar_artists": limit,
                                                       "max_recordings_per_artist": 1, "pop_begin": 0, "pop_end": 100})  # fmt: skip
        rows: list[dict[str, Any]] = []
        if isinstance(data, dict):
            for value in data.values():
                rows += [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []
        elif isinstance(data, list):
            rows = [r for r in data if isinstance(r, dict)]
        out: list[ExtArtist] = []
        for row in sorted(rows, key=lambda r: -int(r.get("total_listen_count") or 0)):
            artist_id, artist_name = row.get("similar_artist_mbid"), row.get("similar_artist_name")
            if (
                not artist_id
                or not artist_name
                or artist_id == mbid
                or any(a.external_id == artist_id for a in out)
            ):
                continue
            out.append(ExtArtist(name=str(artist_name)[:300], provider="listenbrainz", external_id=str(artist_id),
                                 url=f"https://listenbrainz.org/artist/{artist_id}/"))  # fmt: skip
        return out[:limit]

    def top_tracks(self, artist: ExtArtist, limit: int = 5) -> list[ExternalTrack]:
        mbid = self._mbid(artist)
        if mbid is None:
            return []
        data = self._get(f"/popularity/top-recordings-for-artist/{mbid}")
        out: list[ExternalTrack] = []
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict) or not row.get("recording_mbid") or not row.get("recording_name"):
                continue
            caa_release, caa_id = row.get("caa_release_mbid"), row.get("caa_id")
            out.append(ExternalTrack(
                provider="listenbrainz", id=str(row["recording_mbid"])[:200], title=str(row["recording_name"])[:500],
                artists=[str(row.get("artist_name") or artist.name)[:300]], album=row.get("release_name") or None,
                duration_ms=int(row["length"]) if isinstance(row.get("length"), int) else None,
                url=f"https://musicbrainz.org/recording/{row['recording_mbid']}",
                artwork_url=f"https://coverartarchive.org/release/{caa_release}/{caa_id}-500.jpg" if caa_release and caa_id else None,
            ))  # fmt: skip
            if len(out) >= limit:
                break
        return out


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


def lastfm_key(db: Any) -> str | None:
    """The operator's Last.fm key when Last.fm isn't turned off."""
    from sonara.core.config import get_settings
    from sonara.services.providers import disabled

    key = getattr(get_settings(), "lastfm_api_key", None)
    return key if key and "lastfm" not in disabled(db) else None


def available(db: Any, allowed: list[str] | None = None) -> list[Source]:
    """The sources this server can use (enabled integrations, configured keys, enabled modules). ``allowed`` (a
    listener's choice) only counts when it names a source that can suggest music; otherwise every source is used."""
    if allowed:
        chosen = _available(db, allowed)
        if any(discovery_capable(s) for s in chosen):
            return chosen
    return _available(db, None)


def _available(db: Any, allowed: list[str] | None) -> list[Source]:
    from sonara.providers.catalog import registry
    from sonara.services.providers import disabled

    off = disabled(db)
    out: list[Source] = []
    for provider in registry.all_providers():
        if provider.id in off or not provider.available() or (allowed and provider.id not in allowed):
            continue
        if provider.id == "deezer":
            out.append(DeezerSource(id="deezer", name=provider.name, provider=provider, budget=80))
        elif provider.id == "listenbrainz":
            out.append(
                ListenBrainzSource(id="listenbrainz", name=provider.name, provider=provider, budget=16)
            )
        elif provider.id == "musicbrainz":
            out.append(MusicBrainzSource(id="musicbrainz", name=provider.name, provider=provider, budget=12))
        elif provider.supports(Capability.RECOMMENDATIONS):
            out.append(
                ProviderRecommendations(id=provider.id, name=provider.name, provider=provider, budget=10)
            )
        elif provider.supports(Capability.TRACK_SEARCH) and provider.id == "apple_music":
            out.append(
                Source(id=provider.id, name=provider.name, provider=provider, budget=10)
            )  # search only (originals and versions)
    key = lastfm_key(db)
    if key and (not allowed or "lastfm" in allowed):
        out.append(LastfmSource(key))
    return out


def discovery_capable(source: Source) -> bool:
    """Whether a source can suggest new music (not just search for originals)."""
    return type(source) is not Source


def catalog(db: Any) -> list[dict[str, Any]]:
    """Every music service and whether it can feed Discover, with what it offers or why it can't."""
    from sonara.core.config import get_settings
    from sonara.providers.catalog import registry
    from sonara.services.providers import disabled

    off = disabled(db)
    out: list[dict[str, Any]] = []
    for provider in registry.all_providers():
        enabled = provider.id not in off and provider.available()
        if provider.id in ("deezer", "listenbrainz", "musicbrainz"):
            out.append({"id": provider.id, "name": provider.name, "discovery": True, "enabled": enabled,
                        "offers": list(OFFERS[provider.id]),
                        "reason": None if enabled else "An administrator turned it off in Settings → Integrations."})  # fmt: skip
        elif provider.supports(Capability.RECOMMENDATIONS):
            out.append({"id": provider.id, "name": provider.name, "discovery": True, "enabled": enabled,
                        "offers": list(OFFERS["module"]), "reason": None if enabled else "Not enabled."})  # fmt: skip
        else:
            out.append({"id": provider.id, "name": provider.name, "discovery": False, "enabled": enabled, "offers": [],
                        "reason": NOT_FOR_DISCOVERY.get(provider.id, f"{provider.name} offers no recommendations Sonara can use.")})  # fmt: skip
    has_key = bool(getattr(get_settings(), "lastfm_api_key", None))
    lastfm_on = has_key and "lastfm" not in off
    out.append({"id": "lastfm", "name": "Last.fm", "discovery": True, "enabled": lastfm_on, "offers": list(OFFERS["lastfm"]),
                "reason": None if lastfm_on else ("Needs the operator's key (SONARA_LASTFM_API_KEY)." if not has_key
                                                  else "An administrator turned it off in Settings → Integrations.")})  # fmt: skip
    return out
