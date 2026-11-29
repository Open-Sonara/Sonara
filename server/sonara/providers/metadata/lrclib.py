"""LRCLIB (lrclib.net): a free, open lyrics database that needs no API key.

Records carry LRC (timed by line) and a Lyricsfile, which may also time each word (``hasWordSync``).

Requests identify Sonara in the User-Agent (as LRCLIB requires), are made one at a time and spaced out
across workers through Redis (LRCLIB allows roughly 90 requests a minute for an identified client), honor
``Retry-After`` on 429 and back off on 5xx.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

from sonara import __version__
from sonara.core.redis import get_redis
from sonara.providers.metadata.musicbrainz import PROJECT_URL

API = "https://lrclib.net/api"
MIN_INTERVAL_MS = 700
MAX_RETRY_AFTER_S = 30
_THROTTLE_KEY = "lrclib:throttle"

transport: httpx.BaseTransport | None = None  # tests
sleep = time.sleep  # tests


class LrclibError(Exception):
    pass


class Unavailable(LrclibError):
    """LRCLIB is unreachable, busy or rate limiting us: stop for now and try again later."""


@dataclass(slots=True)
class Record:
    id: str
    title: str
    artist: str
    album: str | None
    duration_s: float | None
    instrumental: bool
    plain: str | None
    synced: str | None
    lyricsfile: str | None = None  # LRCLIB's Lyricsfile YAML (sonara.services.library.lyricsfile)
    word_synced: bool = False  # the Lyricsfile has word timings


def user_agent() -> str:
    return f"Sonara/{__version__} ( {PROJECT_URL} )"


def _throttle() -> None:
    if MIN_INTERVAL_MS <= 0:
        return
    client = get_redis()
    for _ in range(600):
        try:
            if client.set(_THROTTLE_KEY, "1", nx=True, px=MIN_INTERVAL_MS):
                return
        except Exception:
            sleep(MIN_INTERVAL_MS / 1000)
            return
        sleep(0.05)
    raise Unavailable("timed out waiting for an LRCLIB request slot")


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _record(item: dict[str, Any]) -> Record:
    duration = item.get("duration")
    return Record(
        id=str(item.get("id")),
        title=str(item.get("trackName") or item.get("name") or ""),
        artist=str(item.get("artistName") or ""),
        album=_text(item.get("albumName")),
        duration_s=float(duration) if isinstance(duration, int | float) else None,
        instrumental=bool(item.get("instrumental")),
        plain=_text(item.get("plainLyrics")),
        synced=_text(item.get("syncedLyrics")),
        lyricsfile=_text(item.get("lyricsfile")),
        word_synced=item.get("hasWordSync") is True,
    )


def _retry_after(response: httpx.Response, attempt: int) -> float:
    try:
        return max(0.0, float(response.headers.get("Retry-After", "")))
    except ValueError:
        return float(1 + attempt)


def _get(path: str, params: dict[str, str]) -> Any | None:
    headers = {"User-Agent": user_agent(), "Accept": "application/json"}
    timeout = httpx.Timeout(20.0, connect=10.0)
    with httpx.Client(transport=transport, timeout=timeout, headers=headers) as http:
        for attempt in range(3):
            _throttle()
            try:
                response = http.get(f"{API}/{path}", params=params)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise Unavailable(f"LRCLIB is unreachable ({type(exc).__name__})") from exc
                sleep(1 + attempt)
                continue
            if response.status_code == 404:
                return None
            if response.status_code in (429, 500, 502, 503, 504):
                wait = _retry_after(response, attempt) if response.status_code == 429 else 1 + attempt
                if attempt == 2 or wait > MAX_RETRY_AFTER_S:
                    raise Unavailable(f"LRCLIB is busy (HTTP {response.status_code})")
                sleep(wait)
                continue
            if response.status_code >= 400:
                raise LrclibError(f"LRCLIB rejected the request (HTTP {response.status_code})")
            try:
                return response.json()
            except ValueError as exc:
                raise LrclibError("LRCLIB returned an unreadable response") from exc
    return None  # pragma: no cover


def get(title: str, artist: str, album: str | None, duration_s: int | None) -> Record | None:
    """Look a track up by its signature. LRCLIB only answers when the duration is within about 2 seconds."""
    params = {"track_name": title, "artist_name": artist}
    if album:
        params["album_name"] = album
    if duration_s and 1 <= duration_s <= 3600:
        params["duration"] = str(duration_s)
    data = _get("get", params)
    return _record(data) if isinstance(data, dict) and data.get("id") is not None else None


def search(title: str, artist: str) -> list[Record]:
    """Up to 20 records matching the title and artist."""
    data = _get("search", {"track_name": title, "artist_name": artist})
    if not isinstance(data, list):
        return []
    return [_record(item) for item in data if isinstance(item, dict) and item.get("id") is not None][:20]
