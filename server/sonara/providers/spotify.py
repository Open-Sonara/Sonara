"""Spotify Web API client (metadata only — Sonara never downloads or decrypts Spotify audio).

Uses the Authorization Code flow with PKCE, so only a *client ID* is needed. Only two fixed hosts are
ever contacted. Since February 2026 the API returns playlist contents only for playlists the
signed-in user owns or collaborates on, via ``/playlists/{id}/items``.
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

ACCOUNTS = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"
SCOPES = ("playlist-read-private", "playlist-read-collaborative")
# asked for only when a person starts a Spotify migration (incremental consent; Phase 38): saved tracks and albums,
# followed artists and the last 50 plays
LIBRARY_SCOPES = ("user-library-read", "user-follow-read", "user-read-recently-played")
_PLAYLIST_ID = re.compile(r"^[A-Za-z0-9]{22}$")

# Tests replace this with an httpx.MockTransport.
transport: httpx.BaseTransport | None = None


class SpotifyError(Exception):
    def __init__(self, message: str, *, status: int | None = None, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class SpotifyAuthError(SpotifyError):
    """The connection is no longer valid (revoked or expired refresh token)."""


@dataclass(slots=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: float
    scope: str = ""

    def expired(self, margin: int = 60) -> bool:
        return time.time() > self.expires_at - margin


@dataclass(slots=True)
class SpotifyTrack:
    id: str
    title: str
    artists: list[str]
    album: str | None
    duration_ms: int | None
    isrc: str | None
    explicit: bool | None
    url: str


@dataclass(slots=True)
class SpotifyPlaylist:
    id: str
    name: str
    owner_id: str
    owner_name: str
    collaborative: bool
    public: bool | None
    track_count: int | None
    image_url: str | None
    url: str
    tracks: list[SpotifyTrack] = field(default_factory=list)


def parse_playlist_id(url: str) -> str:
    """Accept ``https://open.spotify.com/playlist/<id>`` (optionally /intl-xx/) or ``spotify:playlist:<id>``."""
    text = (url or "").strip()
    if text.startswith("spotify:playlist:"):
        candidate = text.split(":")[-1]
    else:
        if not text.lower().startswith(("https://", "http://")):
            text = "https://" + text
        try:
            parts = urlsplit(text)
        except ValueError as exc:
            raise ValueError("not a valid Spotify link") from exc
        if (parts.hostname or "").lower() != "open.spotify.com":
            raise ValueError("not a Spotify link")
        segments = [s for s in parts.path.split("/") if s]
        if segments and segments[0].startswith("intl-"):
            segments = segments[1:]
        if len(segments) != 2 or segments[0] != "playlist":
            raise ValueError("link a Spotify playlist (open.spotify.com/playlist/…)")
        candidate = segments[1]
    if not _PLAYLIST_ID.fullmatch(candidate):
        raise ValueError("invalid Spotify playlist id")
    return candidate


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    )
    return verifier, challenge


def authorize_url(client_id: str, redirect_uri: str, state: str, challenge: str,
                  scopes: tuple[str, ...] = SCOPES) -> str:  # fmt: skip
    query = urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "scope": " ".join(scopes),
            "state": state,
        }
    )
    return f"{ACCOUNTS}/authorize?{query}"


def parse_redirect(url: str) -> tuple[str | None, str | None, str | None]:
    """Extract ``(code, state, error)`` from the URL Spotify redirected to (used by the paste flow)."""
    query = parse_qs(urlsplit(url.strip()).query)

    def first(key: str) -> str | None:
        values = query.get(key)
        return values[0] if values else None

    return first("code"), first("state"), first("error")


def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(20.0), transport=transport, follow_redirects=False)


def _token_request(data: dict[str, str]) -> Tokens:
    with _client() as client:
        response = client.post(f"{ACCOUNTS}/api/token", data=data)
    if response.status_code == 400:
        body = (
            response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        )
        if body.get("error") == "invalid_grant":
            raise SpotifyAuthError(
                "Spotify rejected the authorization. Connect your account again.", status=400
            )
        raise SpotifyError(
            f"Spotify token request failed: {body.get('error_description') or body.get('error')}", status=400
        )
    if response.status_code >= 400:
        raise SpotifyError(
            f"Spotify token request failed (HTTP {response.status_code}).", status=response.status_code
        )
    body = response.json()
    return Tokens(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token") or data.get("refresh_token", ""),
        expires_at=time.time() + int(body.get("expires_in", 3600)),
        scope=body.get("scope", ""),
    )


def exchange_code(client_id: str, redirect_uri: str, code: str, verifier: str) -> Tokens:
    return _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": verifier,
        }
    )


def refresh(client_id: str, tokens: Tokens) -> Tokens:
    return _token_request(
        {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token, "client_id": client_id}
    )


class SpotifyClient:
    """Authenticated API calls. ``on_refresh`` persists rotated tokens."""

    def __init__(self, client_id: str, tokens: Tokens, on_refresh: Any = None) -> None:
        self.client_id = client_id
        self.tokens = tokens
        self.on_refresh = on_refresh

    def _refresh(self) -> None:
        self.tokens = refresh(self.client_id, self.tokens)
        if self.on_refresh:
            self.on_refresh(self.tokens)

    def get(self, path_or_url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = path_or_url if path_or_url.startswith(API) else f"{API}{path_or_url}"
        if not url.startswith(API + "/"):
            raise SpotifyError("refusing to call a non-Spotify URL")
        if self.tokens.expired():
            self._refresh()
        for attempt in range(2):
            with _client() as client:
                response = client.get(
                    url, params=params, headers={"Authorization": f"Bearer {self.tokens.access_token}"}
                )
            if response.status_code == 401 and attempt == 0:
                self._refresh()
                continue
            if response.status_code == 429:
                raise SpotifyError("Spotify rate limit reached; try again later.", status=429,
                                   retry_after=int(response.headers.get("Retry-After", "30")))  # fmt: skip
            if response.status_code == 403:
                raise SpotifyError(
                    "Spotify refused access to this playlist. Since 2026 only playlists you own or collaborate on "
                    "can be read.",
                    status=403,
                )
            if response.status_code == 404:
                raise SpotifyError("Playlist not found (it may be private or deleted).", status=404)
            if response.status_code >= 400:
                raise SpotifyError(
                    f"Spotify API error (HTTP {response.status_code}).", status=response.status_code
                )
            data: dict[str, Any] = response.json()
            return data
        raise SpotifyAuthError("Spotify rejected the access token.")

    def me(self) -> dict[str, Any]:
        return self.get("/me")

    def my_playlists(self, *, limit: int = 200) -> list[SpotifyPlaylist]:
        me = self.me()
        result: list[SpotifyPlaylist] = []
        url: str | None = f"{API}/me/playlists"
        params: dict[str, Any] | None = {"limit": 50}
        while url and len(result) < limit:
            page = self.get(url, params)
            for item in page.get("items") or []:
                if isinstance(item, dict):
                    result.append(_playlist(item, me.get("id", "")))
            url, params = page.get("next"), None
        return result[:limit]

    def playlist(self, playlist_id: str, *, max_tracks: int = 5000) -> SpotifyPlaylist:
        # No `fields` filter: field names changed in 2026 (tracks -> items) and unknown filters are rejected.
        meta = self.get(f"/playlists/{playlist_id}")
        playlist = _playlist(meta, "")
        url: str | None = f"{API}/playlists/{playlist_id}/items"
        params: dict[str, Any] | None = {"limit": 100, "additional_types": "track"}
        while url and len(playlist.tracks) < max_tracks:
            page = self.get(url, params)
            for item in page.get("items") or []:
                track = _track(item.get("item") or item.get("track") if isinstance(item, dict) else None)
                if track is not None:
                    playlist.tracks.append(track)
            url, params = page.get("next"), None
        return playlist


def _playlist(data: dict[str, Any], me_id: str) -> SpotifyPlaylist:
    owner = data.get("owner") or {}
    images = data.get("images") or []
    counts = data.get("items") or data.get("tracks") or {}
    return SpotifyPlaylist(
        id=str(data.get("id", "")),
        name=str(data.get("name") or "Untitled")[:200],
        owner_id=str(owner.get("id", "")),
        owner_name=str(owner.get("display_name") or owner.get("id") or ""),
        collaborative=bool(data.get("collaborative")),
        public=data.get("public"),
        track_count=counts.get("total") if isinstance(counts, dict) else None,
        image_url=images[0].get("url") if images and isinstance(images[0], dict) else None,
        url=f"https://open.spotify.com/playlist/{data.get('id', '')}",
    )


def _track(data: Any) -> SpotifyTrack | None:
    if not isinstance(data, dict) or data.get("type", "track") != "track" or data.get("is_local"):
        return None
    track_id = data.get("id")
    name = data.get("name")
    if not track_id or not name:
        return None
    album = data.get("album") or {}
    return SpotifyTrack(
        id=str(track_id),
        title=str(name)[:500],
        artists=[
            str(a.get("name"))[:500]
            for a in data.get("artists") or []
            if isinstance(a, dict) and a.get("name")
        ],
        album=str(album.get("name"))[:500] if album.get("name") else None,
        duration_ms=int(data["duration_ms"]) if isinstance(data.get("duration_ms"), int) else None,
        isrc=((data.get("external_ids") or {}).get("isrc") or None),
        explicit=data.get("explicit") if isinstance(data.get("explicit"), bool) else None,
        url=f"https://open.spotify.com/track/{track_id}",
    )
