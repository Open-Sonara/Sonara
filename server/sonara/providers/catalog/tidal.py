"""TIDAL's developer platform (https://developer.tidal.com): catalog search and metadata, albums, artists' top
tracks and public playlists.

Needs your own app's credentials (``SONARA_TIDAL_CLIENT_ID`` / ``SONARA_TIDAL_CLIENT_SECRET``), used with the
client-credentials flow; ``SONARA_TIDAL_COUNTRY`` picks the catalog's country (default ``US``). The API speaks
JSON:API. TIDAL's audio is protected: Sonara never streams or downloads it, and only matches the metadata against
your library (then finds sources the usual, authorized way).

People can also connect their own TIDAL account (OAuth with PKCE, see :mod:`sonara.services.tidal_account`) so their
own playlists, including private ones, can be listed and imported.
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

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

API = "https://openapi.tidal.com/v2"
LOGIN = "https://login.tidal.com/authorize"
USER_SCOPES = ("playlists.read", "user.read")
TOKEN_URL = "https://auth.tidal.com/v1/oauth2/token"  # noqa: S105 - an address, not a secret
URL = re.compile(
    r"^https?://(?:(?:www|listen)\.)?tidal\.com/(?:browse/)?(track|album|artist|playlist)/([0-9A-Za-z-]{1,64})",
    re.I,
)
MAX_TRACKS = 1000
BATCH = 20
_ISO = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$")
_token: tuple[float, str] | None = None
_lock = threading.Lock()


def credentials() -> tuple[str, str] | None:
    cfg = get_settings()
    secret = cfg.tidal_client_secret.get_secret_value() if cfg.tidal_client_secret else ""
    client = (cfg.tidal_client_id or "").strip()
    return (client, secret.strip()) if client and secret.strip() else None


def country() -> str:
    value = (get_settings().tidal_country or "US").strip().upper()
    return value if re.fullmatch(r"[A-Z]{2}", value) else "US"


def duration_ms(value: Any) -> int | None:
    m = _ISO.match(str(value or ""))
    if not m:
        return None
    days, hours, minutes, seconds = (float(g) if g else 0.0 for g in m.groups())
    total = ((days * 24 + hours) * 60 + minutes) * 60 + seconds
    return int(total * 1000) or None


def _token_value(force: bool = False) -> str:
    global _token
    pair = credentials()
    if pair is None:
        raise AuthRequired("TIDAL needs SONARA_TIDAL_CLIENT_ID and SONARA_TIDAL_CLIENT_SECRET.")
    with _lock:
        if not force and _token and _token[0] > time.monotonic():
            return _token[1]
    try:
        with httpx.Client(transport=http.transport, timeout=httpx.Timeout(15.0, connect=8.0),
                          headers={"User-Agent": f"Sonara/{__version__}"}) as client:  # fmt: skip
            response = client.post(TOKEN_URL, data={"grant_type": "client_credentials"}, auth=pair)
    except httpx.HTTPError as exc:
        http.record("tidal", ok=False, error=f"unreachable ({type(exc).__name__})")
        raise Unavailable("TIDAL is unreachable") from exc
    if response.status_code in (400, 401, 403):
        http.record("tidal", ok=False, error="credentials rejected")
        raise AuthRequired("TIDAL rejected the client credentials.")
    if response.status_code >= 400:
        http.record("tidal", ok=False, error=f"HTTP {response.status_code}")
        raise Unavailable(f"TIDAL's sign-in service answered HTTP {response.status_code}")
    data = response.json()
    token, lifetime = str(data.get("access_token") or ""), int(data.get("expires_in") or 3600)
    if not token:
        raise ProviderError("TIDAL returned no access token")
    with _lock:
        _token = (time.monotonic() + max(60, lifetime - 120), token)
    return token


def forget_token() -> None:
    global _token
    with _lock:
        _token = None


@dataclass(slots=True)
class UserTokens:
    access_token: str
    refresh_token: str
    expires_at: float  # epoch seconds
    scope: str = ""

    def expired(self, margin: int = 60) -> bool:
        return time.time() > self.expires_at - margin


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    )
    return verifier, challenge


def authorize_url(redirect_uri: str, state: str, challenge: str) -> str:
    pair = credentials()
    if pair is None:
        raise AuthRequired("TIDAL needs SONARA_TIDAL_CLIENT_ID and SONARA_TIDAL_CLIENT_SECRET.")
    query = urlencode({"response_type": "code", "client_id": pair[0], "redirect_uri": redirect_uri,
                       "scope": " ".join(USER_SCOPES), "code_challenge_method": "S256", "code_challenge": challenge,
                       "state": state})  # fmt: skip
    return f"{LOGIN}?{query}"


def _user_token_request(data: dict[str, str], previous_refresh: str = "") -> UserTokens:
    pair = credentials()
    if pair is None:
        raise AuthRequired("TIDAL needs SONARA_TIDAL_CLIENT_ID and SONARA_TIDAL_CLIENT_SECRET.")
    try:
        with httpx.Client(transport=http.transport, timeout=httpx.Timeout(15.0, connect=8.0),
                          headers={"User-Agent": f"Sonara/{__version__}"}) as client:  # fmt: skip
            response = client.post(TOKEN_URL, data={**data, "client_id": pair[0]}, auth=pair)
    except httpx.HTTPError as exc:
        raise Unavailable("TIDAL is unreachable") from exc
    if response.status_code in (400, 401, 403):
        raise AuthRequired("TIDAL refused the sign-in; connect your TIDAL account again.")
    if response.status_code >= 400:
        raise Unavailable(f"TIDAL's sign-in service answered HTTP {response.status_code}")
    body = response.json()
    if not body.get("access_token"):
        raise ProviderError("TIDAL returned no access token")
    return UserTokens(str(body["access_token"]), str(body.get("refresh_token") or previous_refresh),
                      time.time() + int(body.get("expires_in") or 3600), str(body.get("scope") or ""))  # fmt: skip


def exchange_code(code: str, redirect_uri: str, verifier: str) -> UserTokens:
    return _user_token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                                "code_verifier": verifier})  # fmt: skip


def refresh_user(tokens: UserTokens) -> UserTokens:
    if not tokens.refresh_token:
        raise AuthRequired("The TIDAL sign-in expired; connect your TIDAL account again.")
    return _user_token_request({"grant_type": "refresh_token", "refresh_token": tokens.refresh_token},
                               previous_refresh=tokens.refresh_token)  # fmt: skip


class Document:
    """A JSON:API document: the primary data and the included resources by (type, id)."""

    def __init__(self, raw: Any) -> None:
        raw = raw if isinstance(raw, dict) else {}
        self.data = raw.get("data")
        self.links = _mapping(raw.get("links"))
        self.included: dict[tuple[str, str], dict[str, Any]] = {}
        for item in raw.get("included") or []:
            if isinstance(item, dict) and item.get("type") and item.get("id") is not None:
                self.included[(str(item["type"]), str(item["id"]))] = item
        for item in self.data if isinstance(self.data, list) else [self.data]:
            if isinstance(item, dict) and item.get("type") and item.get("id") is not None:
                self.included.setdefault((str(item["type"]), str(item["id"])), item)

    @staticmethod
    def linkage(resource: dict[str, Any] | None, relationship: str) -> list[tuple[str, str]]:
        rel = ((resource or {}).get("relationships") or {}).get(relationship) or {}
        data = rel.get("data") if isinstance(rel, dict) else None
        items = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
        return [
            (str(i.get("type")), str(i.get("id")))
            for i in items
            if isinstance(i, dict) and i.get("id") is not None
        ]

    def related(self, resource: dict[str, Any] | None, relationship: str) -> list[dict[str, Any]]:
        return [r for key in self.linkage(resource, relationship) if (r := self.included.get(key))]


def _attrs(resource: dict[str, Any] | None) -> dict[str, Any]:
    attrs = (resource or {}).get("attributes")
    return attrs if isinstance(attrs, dict) else {}


def _artwork(doc: Document, resource: dict[str, Any] | None, relationship: str = "coverArt") -> str | None:
    """The largest artwork file up to 1280 px wide (https only)."""
    best: tuple[int, str] | None = None
    for art in doc.related(resource, relationship):
        for f in _attrs(art).get("files") or []:
            href = str((f or {}).get("href") or "")
            width = int(((f or {}).get("meta") or {}).get("width") or 0)
            if href.startswith("https://") and width <= 1280 and (best is None or width > best[0]):
                best = (width, href)
    return best[1] if best else None


def next_cursor(links: Any) -> str | None:
    """The next page's cursor from a JSON:API ``links`` object (``meta.nextCursor`` or ``next``'s ``page[cursor]``)."""
    if not isinstance(links, dict):
        return None
    meta = _mapping(links.get("meta"))
    if meta.get("nextCursor"):
        return str(meta["nextCursor"])
    nxt = str(links.get("next") or "")
    m = re.search(r"page%5Bcursor%5D=([^&]+)|page\[cursor\]=([^&]+)", nxt)
    return (m[1] or m[2]) if m else None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _year(value: Any) -> int | None:
    text = str(value or "")
    return int(text[:4]) if text[:4].isdigit() else None


class Tidal(Provider):
    id = "tidal"
    name = "TIDAL"
    description = "Search the TIDAL catalog and import albums, artists' top tracks and public playlists (metadata only)."
    capabilities = frozenset({Capability.TRACK_SEARCH, Capability.ALBUM_SEARCH, Capability.ARTIST_SEARCH,
                              Capability.PLAYLIST_IMPORT, Capability.CATALOG_METADATA, Capability.ARTWORK})  # fmt: skip
    requires = (
        "SONARA_TIDAL_CLIENT_ID and SONARA_TIDAL_CLIENT_SECRET: an app registered at developer.tidal.com"
    )
    terms = (
        "TIDAL Developer Platform terms. Metadata only: TIDAL's audio is protected and never streamed or downloaded "
        "by Sonara."
    )
    url_hosts = ("tidal.com", "www.tidal.com", "listen.tidal.com")

    def __init__(self, user_token: Callable[[bool], str] | None = None) -> None:
        self.user_token = user_token  # a connected account's token (refreshed when asked with True)

    def available(self) -> bool:
        return credentials() is not None

    def _bearer(self, force: bool) -> str:
        return self.user_token(force) if self.user_token is not None else _token_value(force=force)

    def get(self, path: str, params: dict[str, Any] | None = None) -> Document:
        query = {"countryCode": country(), **(params or {})}
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self._bearer(attempt > 0)}",
                       "Accept": "application/vnd.api+json"}  # fmt: skip
            try:
                return Document(
                    http.get_json(self.id, f"{API}{path}", query, interval_ms=120, headers=headers)
                )
            except NotFoundError:
                raise
            except ProviderError as exc:
                if "HTTP 401" not in str(exc) or attempt:
                    raise
                if self.user_token is None:
                    forget_token()  # an expired token: ask for a new one once
        raise ProviderError("TIDAL refused the request")  # pragma: no cover

    def parse_url(self, url: str) -> Ref | None:
        m = URL.match(url.strip())
        return Ref(self.id, m[1].lower(), m[2], url.strip()) if m else None

    # --- tracks ----------------------------------------------------------------------------------------------------

    def _track(self, doc: Document, resource: dict[str, Any]) -> ExternalTrack:
        attrs = _attrs(resource)
        title = str(attrs.get("title") or "")
        version = str(attrs.get("version") or "").strip()
        if version and version.lower() not in title.lower():
            title = f"{title} ({version})"
        albums = doc.related(resource, "albums")
        album = albums[0] if albums else None
        track_id = str(resource.get("id"))
        return ExternalTrack(
            provider=self.id, id=track_id, title=title, artists=[str(_attrs(a).get("name")) for a in doc.related(resource, "artists")
                                                                 if _attrs(a).get("name")],
            album=_attrs(album).get("title") if album else None, duration_ms=duration_ms(attrs.get("duration")),
            isrc=attrs.get("isrc") or None, explicit=attrs.get("explicit"),
            release_year=_year(_attrs(album).get("releaseDate")) if album else None,
            url=f"https://tidal.com/browse/track/{track_id}", artwork_url=_artwork(doc, album) if album else None,
        )  # fmt: skip

    def tracks(self, ids: list[str]) -> list[ExternalTrack]:
        """Tracks by id, in the given order, with their artists, albums and cover art."""
        found: dict[str, ExternalTrack] = {}
        for start in range(0, len(ids), BATCH):
            chunk = ids[start : start + BATCH]
            doc = self.get("/tracks", {"filter[id]": chunk, "include": "artists,albums,albums.coverArt"})
            for resource in doc.data if isinstance(doc.data, list) else []:
                if isinstance(resource, dict) and resource.get("type") == "tracks":
                    found[str(resource.get("id"))] = self._track(doc, resource)
        return [found[i] for i in ids if i in found]

    def _item_ids(self, path: str) -> list[str]:
        """Track ids of an album's or playlist's items (videos are skipped), following the cursor pages."""
        ids: list[str] = []
        cursor: str | None = None
        while len(ids) < MAX_TRACKS:
            page = self.get(f"{path}/relationships/items", {"page[cursor]": cursor} if cursor else None)
            ids += [
                str(i.get("id")) for i in page.data or [] if isinstance(i, dict) and i.get("type") == "tracks"
            ]
            cursor = next_cursor(page.links)
            if not cursor:
                break
        return ids[:MAX_TRACKS]

    # --- operations ------------------------------------------------------------------------------------------------

    def _search(self, query: str, kind: str) -> Document:
        return self.get("/searchResults", {"filter[query]": query, "include": kind})

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        doc = self._search(query, "tracks")
        results = doc.data[0] if isinstance(doc.data, list) and doc.data else doc.data
        ids = [
            i
            for t, i in Document.linkage(results if isinstance(results, dict) else None, "tracks")
            if t == "tracks"
        ]
        return self.tracks(ids[:limit])

    def search_albums(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        doc = self._search(query, "albums")
        results = doc.data[0] if isinstance(doc.data, list) and doc.data else doc.data
        out = []
        for album in doc.related(results if isinstance(results, dict) else None, "albums")[:limit]:
            attrs = _attrs(album)
            owners = [
                str(_attrs(a).get("name")) for a in doc.related(album, "artists") if _attrs(a).get("name")
            ]
            out.append(ExternalCollection(self.id, "album", str(album.get("id")), str(attrs.get("title") or ""),
                                          owner=", ".join(owners) or None, url=f"https://tidal.com/browse/album/{album.get('id')}",
                                          artwork_url=_artwork(doc, album), total=attrs.get("numberOfItems")))  # fmt: skip
        return out

    def search_artists(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        doc = self._search(query, "artists")
        results = doc.data[0] if isinstance(doc.data, list) and doc.data else doc.data
        return [ExternalCollection(self.id, "artist", str(a.get("id")), str(_attrs(a).get("name") or ""),
                                   url=f"https://tidal.com/browse/artist/{a.get('id')}",
                                   artwork_url=_artwork(doc, a, "profileArt"))
                for a in doc.related(results if isinstance(results, dict) else None, "artists")[:limit]]  # fmt: skip

    def get_track(self, track_id: str) -> ExternalTrack:
        found = self.tracks([track_id])
        if not found:
            raise NotFoundError("TIDAL has no such track")
        return found[0]

    def get_album(self, album_id: str) -> ExternalCollection:
        doc = self.get(f"/albums/{album_id}", {"include": "artists,coverArt"})
        album = doc.data if isinstance(doc.data, dict) else None
        if album is None:
            raise NotFoundError("TIDAL has no such album")
        attrs = _attrs(album)
        tracks = self.tracks(self._item_ids(f"/albums/{album_id}"))
        owners = [str(_attrs(a).get("name")) for a in doc.related(album, "artists") if _attrs(a).get("name")]
        return ExternalCollection(self.id, "album", album_id, str(attrs.get("title") or ""), owner=", ".join(owners) or None,
                                  url=f"https://tidal.com/browse/album/{album_id}", artwork_url=_artwork(doc, album),
                                  tracks=tracks, total=attrs.get("numberOfItems") or len(tracks))  # fmt: skip

    def get_artist(self, artist_id: str) -> ExternalCollection:
        doc = self.get(f"/artists/{artist_id}", {"include": "profileArt"})
        artist = doc.data if isinstance(doc.data, dict) else None
        if artist is None:
            raise NotFoundError("TIDAL has no such artist")
        top = self.get(f"/artists/{artist_id}/relationships/tracks", {"collapseBy": "FINGERPRINT"})
        ids = [str(i.get("id")) for i in top.data or [] if isinstance(i, dict) and i.get("type") == "tracks"][
            :50
        ]
        name = str(_attrs(artist).get("name") or "Artist")
        return ExternalCollection(self.id, "artist", artist_id, f"{name}: top tracks", owner=name,
                                  url=f"https://tidal.com/browse/artist/{artist_id}",
                                  artwork_url=_artwork(doc, artist, "profileArt"), tracks=self.tracks(ids))  # fmt: skip

    def get_playlist(self, playlist_id: str) -> ExternalCollection:
        doc = self.get(f"/playlists/{playlist_id}", {"include": "coverArt"})
        playlist = doc.data if isinstance(doc.data, dict) else None
        if playlist is None:
            raise NotFoundError("TIDAL has no such playlist")
        attrs = _attrs(playlist)
        tracks = self.tracks(self._item_ids(f"/playlists/{playlist_id}"))
        return ExternalCollection(self.id, "playlist", playlist_id, str(attrs.get("name") or "TIDAL playlist"),
                                  description=str(attrs.get("description") or ""),
                                  url=f"https://tidal.com/browse/playlist/{playlist_id}", artwork_url=_artwork(doc, playlist),
                                  tracks=tracks, total=attrs.get("numberOfTrackItems") or len(tracks))  # fmt: skip

    # --- a connected account ------------------------------------------------------------------------------------------

    def me(self) -> dict[str, Any]:
        doc = self.get("/users/me")
        user = doc.data if isinstance(doc.data, dict) else {}
        attrs = _attrs(user)
        return {
            "id": str(user.get("id") or ""),
            "name": str(attrs.get("username") or attrs.get("firstName") or ""),
        }

    def my_playlists(self, limit: int = 500) -> list[ExternalCollection]:
        """The connected person's own playlists (private ones included)."""
        out: list[ExternalCollection] = []
        cursor: str | None = None
        while len(out) < limit:
            params: dict[str, Any] = {"filter[owners.id]": "me", "include": "coverArt"}
            if cursor:
                params["page[cursor]"] = cursor
            doc = self.get("/playlists", params)
            for playlist in doc.data if isinstance(doc.data, list) else []:
                if not isinstance(playlist, dict):
                    continue
                attrs = _attrs(playlist)
                out.append(ExternalCollection(self.id, "playlist", str(playlist.get("id")), str(attrs.get("name") or ""),
                                              description=str(attrs.get("description") or ""),
                                              url=f"https://tidal.com/browse/playlist/{playlist.get('id')}",
                                              artwork_url=_artwork(doc, playlist),
                                              total=attrs.get("numberOfTrackItems") or attrs.get("numberOfItems")))  # fmt: skip
            cursor = next_cursor(doc.links)
            if not cursor:
                break
        return out[:limit]

    def check_health(self) -> dict[str, Any]:
        if not self.available():
            return {"ok": False, "error": "SONARA_TIDAL_CLIENT_ID and SONARA_TIDAL_CLIENT_SECRET are not set"}
        try:
            self._search("test", "tracks")
        except ProviderError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}
