"""AcoustID web service client (fingerprint lookups).

AcoustID is free for non-commercial use with your own application key and allows three requests a second;
requests are throttled across all workers through Redis and retried on 503/429/5xx. Lookups send only the
compressed Chromaprint fingerprint and the duration, never the audio. Results name MusicBrainz recordings.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from sonara import __version__
from sonara.core.redis import get_redis

logger = logging.getLogger(__name__)

API = "https://api.acoustid.org/v2/lookup"
MIN_INTERVAL_MS = 340  # AcoustID allows 3 requests/second
_THROTTLE_KEY = "acoustid:throttle"

# Tests replace this with httpx.MockTransport.
transport: httpx.BaseTransport | None = None


class AcoustIDError(Exception):
    """The lookup failed for a reason worth recording (rejected key, unreadable answer…)."""


class Unavailable(AcoustIDError):
    """AcoustID is busy or unreachable; try again later."""


@dataclass(slots=True)
class Artist:
    name: str
    id: str | None
    joinphrase: str = ""


@dataclass(slots=True)
class Recording:
    id: str
    title: str | None
    duration_s: float | None
    artists: list[Artist] = field(default_factory=list)
    release_groups: list[tuple[str, str, str | None]] = field(default_factory=list)  # (id, title, type)

    @property
    def artist(self) -> str:
        return "".join(a.name + a.joinphrase for a in self.artists).strip()


@dataclass(slots=True)
class Result:
    id: str
    score: float
    recordings: list[Recording] = field(default_factory=list)


def _throttle() -> None:
    if MIN_INTERVAL_MS <= 0:
        return
    client = get_redis()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if client.set(_THROTTLE_KEY, "1", nx=True, px=MIN_INTERVAL_MS):
                return
        except Exception:  # Redis down: fall back to a local pause
            time.sleep(MIN_INTERVAL_MS / 1000)
            return
        time.sleep(0.05)
    raise Unavailable("timed out waiting for an AcoustID request slot")


def parse(data: Any) -> list[Result]:
    if not isinstance(data, dict):
        raise AcoustIDError("AcoustID returned an unreadable response")
    if data.get("status") != "ok":
        raw_error = data.get("error")
        error: dict[str, Any] = raw_error if isinstance(raw_error, dict) else {}
        code, message = error.get("code"), str(error.get("message") or "unknown error")
        if code in (4, 5, 6):  # invalid API key, invalid format, rejected client
            raise AcoustIDError(f"AcoustID rejected the request: {message}")
        if code == 14:  # service temporarily unavailable / too many requests
            raise Unavailable(f"AcoustID is busy: {message}")
        raise AcoustIDError(f"AcoustID lookup failed: {message}")
    out = []
    for item in data.get("results") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        recordings = []
        for rec in item.get("recordings") or []:
            if not isinstance(rec, dict) or not rec.get("id"):
                continue
            artists = [Artist(str(a.get("name") or ""), a.get("id"), str(a.get("joinphrase") or ""))
                       for a in rec.get("artists") or [] if isinstance(a, dict) and a.get("name")]  # fmt: skip
            groups = [(str(g["id"]), str(g.get("title") or ""), g.get("type"))
                      for g in rec.get("releasegroups") or [] if isinstance(g, dict) and g.get("id")]  # fmt: skip
            duration = rec.get("duration")
            recordings.append(Recording(
                id=str(rec["id"]), title=rec.get("title"), artists=artists, release_groups=groups,
                duration_s=float(duration) if isinstance(duration, (int, float)) else None,
            ))  # fmt: skip
        out.append(Result(id=str(item["id"]), score=float(item.get("score") or 0.0), recordings=recordings))
    return sorted(out, key=lambda r: -r.score)


def lookup(fingerprint: str, duration_s: float, *, api_key: str) -> list[Result]:
    """Recordings whose fingerprints match, best first."""
    form = {
        "client": api_key,
        "duration": str(max(1, round(duration_s))),
        "fingerprint": fingerprint,
        "meta": "recordings releasegroups compress",
        "format": "json",
    }
    delay = 1.0
    with httpx.Client(transport=transport, timeout=httpx.Timeout(20.0, connect=10.0),
                      headers={"User-Agent": f"Sonara/{__version__}", "Accept": "application/json"}) as http:  # fmt: skip
        for attempt in range(3):
            _throttle()
            try:
                response = http.post(API, data=form)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise Unavailable(f"AcoustID is unreachable ({type(exc).__name__})") from exc
                time.sleep(delay)
                delay *= 2
                continue
            if response.status_code in (429, 500, 502, 503, 504):
                if attempt == 2:
                    raise Unavailable(f"AcoustID is busy (HTTP {response.status_code}); will retry later")
                time.sleep(delay)
                delay *= 2
                continue
            try:
                data = response.json()
            except ValueError as exc:
                raise AcoustIDError(
                    f"AcoustID returned an unreadable response (HTTP {response.status_code})"
                ) from exc
            return parse(data)
    return []  # pragma: no cover
