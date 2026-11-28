"""SoundCloud (https://developers.soundcloud.com).

**With your own app** (``SONARA_SOUNDCLOUD_CLIENT_ID`` / ``SONARA_SOUNDCLOUD_CLIENT_SECRET``; SoundCloud issues app
credentials to Artist Pro subscribers): track, playlist and artist search, link import (tracks, playlists and sets,
artists' tracks) and metadata through the official API with the client-credentials flow. Tracks whose artist made
them downloadable can be acquired once an administrator authorized SoundCloud.

**Without an app**, SoundCloud's public oEmbed endpoint still describes a pasted track link (title, artist,
artwork), so a single track can be matched against the library or added to the wishlist.

Sonara never uses SoundCloud's private web API.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

import httpx

from sonara import __version__
from sonara.core.config import get_settings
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
    Unavailable,
)

API = "https://api.soundcloud.com"
TOKEN_URL = "https://secure.soundcloud.com/oauth/token"  # noqa: S105 - an address, not a secret
OEMBED = "https://soundcloud.com/oembed"
URL = re.compile(
    r"^https?://(?:(?:www|m)\.)?soundcloud\.com/([\w-]+)(?:/(sets/)?([\w-]+))?/?(?:[?#].*)?$", re.I
)
SHORT = re.compile(r"^https?://on\.soundcloud\.com/[\w-]+/?$", re.I)
RESERVED = {"discover", "stream", "you", "search", "upload", "charts", "pages", "terms-of-use", "pro", "messages",
            "settings", "notifications", "people", "jobs", "imprint", "mobile", "popular", "tags"}  # fmt: skip
MAX_TRACKS = 1000
_token: tuple[float, str] | None = None
_lock = threading.Lock()


def credentials() -> tuple[str, str] | None:
    cfg = get_settings()
    secret = cfg.soundcloud_client_secret.get_secret_value() if cfg.soundcloud_client_secret else ""
    client = (cfg.soundcloud_client_id or "").strip()
    return (client, secret.strip()) if client and secret.strip() else None


def token(force: bool = False) -> str:
    global _token
    pair = credentials()
    if pair is None:
        raise AuthRequired(
            "SoundCloud needs SONARA_SOUNDCLOUD_CLIENT_ID and SONARA_SOUNDCLOUD_CLIENT_SECRET."
        )
    with _lock:
        if not force and _token and _token[0] > time.monotonic():
            return _token[1]
    try:
        with httpx.Client(transport=http.transport, timeout=httpx.Timeout(15.0, connect=8.0),
                          headers={"User-Agent": f"Sonara/{__version__}", "Accept": "application/json"}) as client:  # fmt: skip
            response = client.post(TOKEN_URL, data={"grant_type": "client_credentials"}, auth=pair)
    except httpx.HTTPError as exc:
        http.record("soundcloud", ok=False, error=f"unreachable ({type(exc).__name__})")
        raise Unavailable("SoundCloud is unreachable") from exc
    if response.status_code in (400, 401, 403):
        http.record("soundcloud", ok=False, error="credentials rejected")
        raise AuthRequired("SoundCloud rejected the app credentials.")
    if response.status_code >= 400:
        raise Unavailable(f"SoundCloud's sign-in service answered HTTP {response.status_code}")
    data = response.json()
    value, lifetime = str(data.get("access_token") or ""), int(data.get("expires_in") or 3600)
    if not value:
        raise ProviderError("SoundCloud returned no access token")
    with _lock:
        _token = (time.monotonic() + max(60, lifetime - 120), value)
    return value


def forget_token() -> None:
    global _token
    with _lock:
        _token = None


def urn_id(value: Any) -> str | None:
    """``soundcloud:tracks:123`` (or ``123``) → ``123``."""
    text = str(value or "")
    tail = text.rsplit(":", 1)[-1]
    return tail if tail.isdigit() else None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _year(item: dict[str, Any]) -> int | None:
    year = item.get("release_year")
    if isinstance(year, int) and 1000 < year < 3000:
        return year
    created = str(item.get("created_at") or "")
    return int(created[:4]) if created[:4].isdigit() else None


def _artwork(url: Any) -> str | None:
    text = str(url or "")
    return text.replace("-large.", "-t500x500.") if text.startswith("https://") else None


def track_of(item: dict[str, Any]) -> ExternalTrack:
    user = _mapping(item.get("user"))
    track_id = urn_id(item.get("urn")) or str(item.get("id") or "")
    artist = item.get("metadata_artist") or user.get("username")
    duration = item.get("duration")
    return ExternalTrack(
        provider="soundcloud", id=track_id, title=str(item.get("title") or ""), artists=[str(artist)] if artist else [],
        album=item.get("release") or None, duration_ms=int(duration) if isinstance(duration, int) and duration > 0 else None,
        isrc=item.get("isrc") or None, release_year=_year(item), url=item.get("permalink_url") or None,
        artwork_url=_artwork(item.get("artwork_url") or user.get("avatar_url")),
    )  # fmt: skip


class SoundCloud(Provider):
    id = "soundcloud"
    name = "SoundCloud"
    description = (
        "Search SoundCloud and import tracks, playlists and artists' tracks; download tracks their artists made "
        "downloadable. Without app credentials, single track links are still described (oEmbed)."
    )
    capabilities = frozenset({Capability.TRACK_SEARCH, Capability.ALBUM_SEARCH, Capability.ARTIST_SEARCH,
                              Capability.PLAYLIST_IMPORT, Capability.CATALOG_METADATA, Capability.ARTWORK,
                              Capability.AUTHORIZED_ACQUISITION})  # fmt: skip
    requires = (
        "For search, playlists and downloads: SONARA_SOUNDCLOUD_CLIENT_ID and SONARA_SOUNDCLOUD_CLIENT_SECRET "
        "(an app registered at developers.soundcloud.com, which needs SoundCloud Artist Pro)"
    )
    terms = "SoundCloud API Terms of Use. Downloads only where the artist enabled them."
    url_hosts = ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com")

    def available(self) -> bool:
        return True  # links are described through oEmbed even without credentials

    def get_capabilities(self) -> list[str]:
        if credentials() is None:
            return sorted({Capability.CATALOG_METADATA.value, Capability.ARTWORK.value})
        return super().get_capabilities()

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in range(2):
            headers = {
                "Authorization": f"OAuth {token(force=attempt > 0)}",
                "Accept": "application/json; charset=utf-8",
            }
            try:
                return http.get_json(self.id, f"{API}{path}", params, interval_ms=100, headers=headers)
            except NotFoundError:
                raise
            except ProviderError as exc:
                if "HTTP 401" not in str(exc) or attempt:
                    raise
                forget_token()
        raise ProviderError("SoundCloud refused the request")  # pragma: no cover

    def parse_url(self, url: str) -> Ref | None:
        text = url.strip()
        if SHORT.match(text):
            return Ref(self.id, "track", text, text)  # resolved when fetched
        m = URL.match(text)
        if not m or m[1].lower() in RESERVED:
            return None
        if m[3] is None:
            return Ref(self.id, "artist", text, text)
        if m[3].lower() in (
            "tracks",
            "albums",
            "sets",
            "likes",
            "reposts",
            "followers",
            "following",
            "popular-tracks",
        ):
            return Ref(self.id, "artist", text, text) if not m[2] else None
        return Ref(self.id, "playlist" if m[2] else "track", text, text)

    def _resolve(self, url: str) -> dict[str, Any]:
        data = self.get("/resolve", {"url": url})
        if not isinstance(data, dict) or not data.get("kind"):
            raise NotFoundError("SoundCloud has no such page")
        return data

    def fetch(self, ref: Ref) -> ExternalCollection:
        if credentials() is None:
            if ref.kind != "track":
                raise AuthRequired(
                    "Importing SoundCloud playlists and artists needs SoundCloud app credentials."
                )
            track = self.oembed_track(ref.url)
            return ExternalCollection(
                self.id, "track", track.id, track.title, url=ref.url, tracks=[track], total=1
            )
        item = self._resolve(ref.url)
        kind = str(item.get("kind"))
        if kind == "track":
            track = track_of(item)
            return ExternalCollection(
                self.id, "track", track.id, track.title, url=track.url, tracks=[track], total=1
            )
        if kind == "playlist":
            return self.get_playlist(urn_id(item.get("urn")) or str(item.get("id")))
        if kind == "user":
            return self.get_artist(urn_id(item.get("urn")) or str(item.get("id")))
        raise self._unsupported(f"importing SoundCloud {kind} links")

    def oembed_track(self, url: str) -> ExternalTrack:
        data = http.get_json(self.id, OEMBED, {"format": "json", "url": url})
        if not isinstance(data, dict) or not data.get("title"):
            raise NotFoundError("SoundCloud has no such track")
        author = str(data.get("author_name") or "").strip()
        title = str(data["title"]).strip()
        if author and title.endswith(f" by {author}"):
            title = title[: -len(f" by {author}")].strip()
        return ExternalTrack(provider=self.id, id=url.split("?", 1)[0], title=title, artists=[author] if author else [],
                             url=url.split("?", 1)[0], artwork_url=_artwork(data.get("thumbnail_url")))  # fmt: skip

    def _page(self, path: str, params: dict[str, Any], limit: int) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        data = self.get(path, {**params, "linked_partitioning": "true", "limit": min(200, limit)})
        while isinstance(data, dict) and len(items) < limit:
            items += [i for i in data.get("collection") or [] if isinstance(i, dict)]
            nxt = str(data.get("next_href") or "")
            if not nxt.startswith(API + "/") or len(items) >= limit:
                break
            data = self.get(nxt[len(API) :].split("?", 1)[0], dict(httpx.URL(nxt).params))
        return items[:limit]

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        return [track_of(i) for i in self._page("/tracks", {"q": query, "access": "playable,preview"}, limit)]

    def search_albums(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        return [ExternalCollection(self.id, "playlist", urn_id(p.get("urn")) or str(p.get("id")), str(p.get("title") or ""),
                                   owner=(p.get("user") or {}).get("username"), url=p.get("permalink_url"),
                                   artwork_url=_artwork(p.get("artwork_url")), total=p.get("track_count"))
                for p in self._page("/playlists", {"q": query, "show_tracks": "false"}, limit)]  # fmt: skip

    def search_artists(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        return [ExternalCollection(self.id, "artist", urn_id(u.get("urn")) or str(u.get("id")), str(u.get("username") or ""),
                                   url=u.get("permalink_url"), artwork_url=_artwork(u.get("avatar_url")))
                for u in self._page("/users", {"q": query}, limit)]  # fmt: skip

    def track_item(self, track_id: str) -> dict[str, Any]:
        data = self.get(f"/tracks/soundcloud:tracks:{int(track_id)}")
        if not isinstance(data, dict):
            raise NotFoundError("SoundCloud has no such track")
        return data

    def get_track(self, track_id: str) -> ExternalTrack:
        if not track_id.isdigit():
            return self.oembed_track(track_id) if credentials() is None else track_of(self._resolve(track_id))
        return track_of(self.track_item(track_id))

    def get_playlist(self, playlist_id: str) -> ExternalCollection:
        data = self.get(f"/playlists/soundcloud:playlists:{int(playlist_id)}", {"show_tracks": "true"})
        if not isinstance(data, dict):
            raise NotFoundError("SoundCloud has no such playlist")
        tracks = [track_of(t) for t in data.get("tracks") or [] if isinstance(t, dict) and t.get("title")]
        if len(tracks) < int(data.get("track_count") or 0):
            tracks = [track_of(t) for t in self._page(f"/playlists/soundcloud:playlists:{int(playlist_id)}/tracks", {},
                                                      MAX_TRACKS)]  # fmt: skip
        return ExternalCollection(self.id, "playlist", playlist_id, str(data.get("title") or "SoundCloud playlist"),
                                  owner=(data.get("user") or {}).get("username"), description=str(data.get("description") or ""),
                                  url=data.get("permalink_url"), artwork_url=_artwork(data.get("artwork_url")),
                                  tracks=tracks[:MAX_TRACKS], total=data.get("track_count"))  # fmt: skip

    def get_artist(self, artist_id: str) -> ExternalCollection:
        user = self.get(f"/users/soundcloud:users:{int(artist_id)}")
        if not isinstance(user, dict):
            raise NotFoundError("SoundCloud has no such artist")
        tracks = [
            track_of(t) for t in self._page(f"/users/soundcloud:users:{int(artist_id)}/tracks", {}, 200)
        ]
        name = str(user.get("username") or "Artist")
        return ExternalCollection(self.id, "artist", artist_id, f"{name}: tracks", owner=name, url=user.get("permalink_url"),
                                  artwork_url=_artwork(user.get("avatar_url")), tracks=tracks)  # fmt: skip

    def check_health(self) -> dict[str, Any]:
        if credentials() is None:
            return {"ok": True, "note": "Only single track links (oEmbed) without app credentials"}
        try:
            self.get("/tracks", {"q": "test", "limit": 1})
        except ProviderError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}
