"""Last.fm tags (track.getTopTags with an artist fallback). Needs the operator's own API key.

Tags are community folksonomy: genre-like tags map onto the genre taxonomy and mood/activity-like tags onto
moods, each only when it matches an existing genre/mood or alias; everything else is ignored.

Since 1 December 2026 Last.fm answers its non-scrobbling methods (tags included) only for API keys whose owner has
Last.fm Pro; other keys get error 33. Sonara then stops asking for a day (:func:`mark_pro_required`, a Redis flag
every caller of :func:`_get` honours without a request) and Settings → Integrations → API keys shows
:func:`status_notice` instead of lookups failing silently.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from sonara import __version__
from sonara.core.redis import get_redis

API = "https://ws.audioscrobbler.com/2.0/"
MIN_INTERVAL_MS = 250  # Last.fm asks for no more than ~5 requests per second
_THROTTLE_KEY = "lastfm:throttle"
_PRO_KEY = "lastfm:pro_required"
PRO_PAUSE_S = 24 * 3600  # after error 33, no Last.fm request for a day
PRO_REQUIRED_MESSAGE = (
    "Last.fm now requires the API key's owner to have Last.fm Pro for tag lookups (since 1 December 2026)."
)

transport: httpx.BaseTransport | None = None  # tests


class LastfmError(Exception):
    pass


class Unavailable(LastfmError):
    pass


class ProRequired(Unavailable):
    """Error 33: the API key's owner needs Last.fm Pro for this method (since 1 December 2026)."""

    def __init__(self, message: str = PRO_REQUIRED_MESSAGE) -> None:
        super().__init__(message)


def mark_pro_required() -> None:
    """Remember error 33 for :data:`PRO_PAUSE_S`: until then :func:`_get` raises :class:`ProRequired` at once."""
    try:
        get_redis().set(_PRO_KEY, str(int(time.time())), ex=PRO_PAUSE_S)
    except Exception:  # Redis down: the next request just gets error 33 again
        return


def clear_pro_required() -> None:
    """Forget error 33 (a request worked again, for example after the key's owner subscribed)."""
    try:
        get_redis().delete(_PRO_KEY)
    except Exception:
        return


def pro_required() -> bool:
    """Whether Last.fm answered error 33 within the last :data:`PRO_PAUSE_S`."""
    try:
        return bool(get_redis().exists(_PRO_KEY))
    except Exception:
        return False


def status_notice() -> str | None:
    """What Settings → Integrations → API keys shows about Last.fm (None while nothing is wrong)."""
    if not pro_required():
        return None
    return f"{PRO_REQUIRED_MESSAGE} Sonara stopped asking Last.fm for a day and tries again after that."


def error_code(data: object) -> int | None:
    """The ``error`` number of a Last.fm answer (None when it isn't an error)."""
    if not isinstance(data, dict) or data.get("error") in (None, "", 0):
        return None
    try:
        return int(str(data.get("error")))
    except ValueError:
        return -1


@dataclass(slots=True)
class Tag:
    name: str
    count: int  # 0-100, relative weight on Last.fm


def _throttle() -> None:
    if MIN_INTERVAL_MS <= 0:
        return
    client = get_redis()
    for _ in range(600):
        try:
            if client.set(_THROTTLE_KEY, "1", nx=True, px=MIN_INTERVAL_MS):
                return
        except Exception:
            time.sleep(MIN_INTERVAL_MS / 1000)
            return
        time.sleep(0.05)
    raise Unavailable("timed out waiting for a Last.fm request slot")


def _get(params: dict[str, str], api_key: str) -> dict[str, object]:
    if pro_required():
        raise ProRequired()
    query = {**params, "api_key": api_key, "format": "json", "autocorrect": "1"}
    with httpx.Client(transport=transport, timeout=httpx.Timeout(15.0, connect=10.0),
                      headers={"User-Agent": f"Sonara/{__version__}"}) as http:  # fmt: skip
        for attempt in range(3):
            _throttle()
            try:
                response = http.get(API, params=query)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise Unavailable(f"Last.fm is unreachable ({type(exc).__name__})") from exc
                time.sleep(1 + attempt)
                continue
            if response.status_code in (429, 500, 502, 503, 504):
                if attempt == 2:
                    raise Unavailable(f"Last.fm is busy (HTTP {response.status_code})")
                time.sleep(1 + attempt)
                continue
            try:
                data = response.json()
            except ValueError as exc:
                raise LastfmError("Last.fm returned an unreadable response") from exc
            if not isinstance(data, dict):
                raise LastfmError("Last.fm returned an unexpected response")
            error = error_code(data)
            if error == 33:
                mark_pro_required()
                raise ProRequired()
            if error in (10, 26):
                raise LastfmError("the Last.fm API key is invalid or suspended")
            if error == 29:
                raise Unavailable("Last.fm rate limit exceeded")
            if error == 6:  # "track/artist not found"
                return {}
            if error:
                raise LastfmError(f"Last.fm error {error}: {data.get('message', '')}"[:300])
            return data
    return {}  # pragma: no cover


def _tags(data: dict[str, object]) -> list[Tag]:
    top = data.get("toptags")
    items = top.get("tag") if isinstance(top, dict) else None
    if isinstance(items, dict):
        items = [items]
    out = []
    for item in items or []:
        if isinstance(item, dict) and item.get("name"):
            try:
                count = int(item.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            out.append(Tag(str(item["name"]).strip(), count))
    return out


def top_tags(artist: str, title: str, api_key: str) -> tuple[list[Tag], str]:
    """Tags for a track, or the artist's tags when the track has none. Returns (tags, "track" | "artist")."""
    tags = _tags(_get({"method": "track.gettoptags", "artist": artist, "track": title}, api_key))
    if tags:
        return tags, "track"
    return _tags(_get({"method": "artist.gettoptags", "artist": artist}, api_key)), "artist"
