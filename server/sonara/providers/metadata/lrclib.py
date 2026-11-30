"""LRCLIB (lrclib.net): a free, open lyrics database that needs no API key.

Records carry LRC (timed by line) and a Lyricsfile, which may also time each word (``hasWordSync``).

Requests identify Sonara in the User-Agent (as LRCLIB requires), are made one at a time and spaced out
across workers through Redis (LRCLIB allows roughly 90 requests a minute for an identified client), honor
``Retry-After`` on 429 and back off on 5xx.
"""

from __future__ import annotations

import hashlib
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


def get_by_id(record_id: str) -> Record | None:
    """One record by its LRCLIB id (None when LRCLIB doesn't have it)."""
    if not record_id.isdigit():
        return None
    data = _get(f"get/{record_id}", {})
    return _record(data) if isinstance(data, dict) and data.get("id") is not None else None


def search(title: str, artist: str) -> list[Record]:
    """Up to 20 records matching the title and artist."""
    data = _get("search", {"track_name": title, "artist_name": artist})
    if not isinstance(data, list):
        return []
    return [_record(item) for item in data if isinstance(item, dict) and item.get("id") is not None][:20]


# --- publishing -------------------------------------------------------------------------------------------------
#
# Publishing and reporting are anonymous: each needs a fresh Publish Token, "{prefix}:{nonce}", where the nonce
# solves a proof-of-work challenge (SHA-256 of prefix + nonce, as raw bytes, at most the target).

SOLVE_BUDGET_S = 240.0  # a challenge expires after 5 minutes


class PublishRejected(LrclibError):
    """LRCLIB refused what was sent (a bad token, or a request it doesn't accept)."""


def _post(path: str, body: dict[str, Any] | None, token: str | None = None) -> httpx.Response:
    headers = {"User-Agent": user_agent(), "Accept": "application/json"}
    if token:
        headers["X-Publish-Token"] = token
    timeout = httpx.Timeout(30.0, connect=10.0)
    _throttle()
    try:
        with httpx.Client(transport=transport, timeout=timeout, headers=headers) as http:
            return http.post(f"{API}/{path}", json=body) if body is not None else http.post(f"{API}/{path}")
    except httpx.HTTPError as exc:
        raise Unavailable(f"LRCLIB is unreachable ({type(exc).__name__})") from exc


def request_challenge() -> tuple[str, str]:
    """A fresh ``(prefix, target)`` pair."""
    response = _post("request-challenge", None)
    if response.status_code in (429, 500, 502, 503, 504):
        raise Unavailable(f"LRCLIB is busy (HTTP {response.status_code})")
    try:
        data = response.json()
    except ValueError as exc:
        raise LrclibError("LRCLIB returned an unreadable challenge") from exc
    prefix = data.get("prefix") if isinstance(data, dict) else None
    target = data.get("target") if isinstance(data, dict) else None
    if response.status_code >= 400 or not isinstance(prefix, str) or not isinstance(target, str):
        raise LrclibError(f"LRCLIB didn't give a challenge (HTTP {response.status_code})")
    return prefix, target


def solve_challenge(prefix: str, target_hex: str, *, budget_s: float = SOLVE_BUDGET_S) -> str:
    """The smallest nonce whose SHA-256(prefix + nonce) is at most the target (LRCGET's algorithm)."""
    try:
        target = bytes.fromhex(target_hex)
    except ValueError as exc:
        raise LrclibError("LRCLIB's challenge target isn't hexadecimal") from exc
    if len(target) != 32:
        raise LrclibError("LRCLIB's challenge target has the wrong length")
    base = hashlib.sha256(prefix.encode())
    deadline = time.monotonic() + budget_s
    nonce = 0
    while True:
        for _ in range(50_000):
            digest = base.copy()
            digest.update(str(nonce).encode())
            if digest.digest() <= target:
                return str(nonce)
            nonce += 1
        if time.monotonic() > deadline:
            raise Unavailable("Solving LRCLIB's challenge took too long; try again later")


def publish_token() -> str:
    prefix, target = request_challenge()
    return f"{prefix}:{solve_challenge(prefix, target)}"


def _sent(response: httpx.Response, what: str) -> None:
    if response.status_code in (200, 201, 202):
        return
    if response.status_code in (429, 500, 502, 503, 504):
        raise Unavailable(f"LRCLIB is busy (HTTP {response.status_code})")
    message = ""
    try:
        data = response.json()
        message = str(data.get("message") or "") if isinstance(data, dict) else ""
    except ValueError:
        pass
    raise PublishRejected(
        f"LRCLIB didn't accept the {what} (HTTP {response.status_code}{': ' + message if message else ''})"
    )


def publish(body: dict[str, Any]) -> None:
    """Publish lyrics: ``{trackName, artistName, albumName, duration, plainLyrics?, syncedLyrics?, lyricsfile?}``."""
    _sent(_post("publish", body, publish_token()), "lyrics")


def flag(track_id: int, content: str | None) -> None:
    """Report LRCLIB's current lyrics of one of its tracks (wrong lyrics, wrong details…)."""
    body: dict[str, Any] = {"trackId": track_id}
    if content:
        body["content"] = content[:500]
    _sent(_post("flag", body, publish_token()), "report")
