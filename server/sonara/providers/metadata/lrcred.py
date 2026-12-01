"""lrc.red: a free synced-lyrics catalog with a public API (https://lrc.red/api), keyed by ISRC.

Its terms allow anyone to use the API on two conditions, which Sonara keeps:

1. **Identify yourself**: every request sends a User-Agent naming Sonara with a link and an email address to contact.
   The address is the server's (``lyrics.lrcred_contact``); without one, lrc.red is never asked.
2. **Credit lrc.red**: wherever its lyrics are shown, Sonara says they're from lrc.red and links to the song's page
   there (the web app does this for the source ``lrcred``). Its lyrics are never written to ``.lrc`` files or shared
   to LRCLIB, where that credit would be lost.

lrc.red applies rate limits without publishing them, so requests are made one at a time and spaced out across
workers through Redis (at most two a second), honor ``Retry-After`` on 429 and back off on 5xx.

Endpoints used: ``GET /search.json?q=`` (``{hits: [{isrc, title, artist, album, year, duration}], next}``),
``GET /s/{isrc}.json`` (the track, with ``sync``: how it's timed), ``GET /s/{isrc}.lyricsfile.yaml`` (Lyricsfile,
with word timings) and ``GET /s/{isrc}.lrc`` (LRC, only for timed tracks).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from sonara import __version__
from sonara.core.redis import get_redis
from sonara.providers.metadata.musicbrainz import PROJECT_URL

API = "https://lrc.red"
MIN_INTERVAL_MS = 500
MAX_RETRY_AFTER_S = 30
MAX_HITS = 20
MAX_TEXT_BYTES = 512 * 1024
_THROTTLE_KEY = "lrcred:throttle"
ISRC = re.compile(r"^[A-Z0-9]{12}$")
_EMAIL = re.compile(r"^[^@\s<>()]+@[^@\s<>()]+\.[^@\s<>()]+$")

transport: httpx.BaseTransport | None = None  # tests
sleep = time.sleep  # tests


class LrcredError(Exception):
    pass


class Unavailable(LrcredError):
    """lrc.red is unreachable, busy or rate limiting us: stop for now and try again later."""


@dataclass(slots=True)
class Hit:
    isrc: str
    title: str
    artist: str
    album: str | None
    duration_s: float | None


@dataclass(slots=True)
class Lyrics:
    """A track's lyrics as lrc.red has them: LRC (with word timings when it has them) and plain text."""

    isrc: str
    title: str
    artist: str
    album: str | None
    duration_s: float | None
    sync: str | None  # word | line | … as lrc.red says; None when it isn't timed
    synced: str | None
    plain: str | None
    lyricsfile: str | None = None

    @property
    def page(self) -> str:
        return page_url(self.isrc)


def page_url(isrc: str) -> str:
    """The song's page on lrc.red (the link its terms ask for wherever its lyrics are shown)."""
    return f"{API}/s/{isrc}"


def valid_contact(value: str | None) -> bool:
    return bool(value) and bool(_EMAIL.match((value or "").strip())) and len(value or "") <= 200


def user_agent(contact: str) -> str:
    return f"Sonara/{__version__} ( {PROJECT_URL}; {contact.strip()} )"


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
    raise Unavailable("timed out waiting for an lrc.red request slot")


def _retry_after(response: httpx.Response, attempt: int) -> float:
    try:
        return max(0.0, float(response.headers.get("Retry-After", "")))
    except ValueError:
        return float(1 + attempt)


def _get(path: str, params: dict[str, str], contact: str, *, json: bool = True) -> Any | None:
    if not valid_contact(contact):
        raise LrcredError("lrc.red needs a contact email address (lyrics settings)")
    headers = {"User-Agent": user_agent(contact), "Accept": "application/json" if json else "text/plain, */*"}
    timeout = httpx.Timeout(20.0, connect=10.0)
    with httpx.Client(transport=transport, timeout=timeout, headers=headers) as http:
        for attempt in range(3):
            _throttle()
            try:
                response = http.get(f"{API}{path}", params=params)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise Unavailable(f"lrc.red is unreachable ({type(exc).__name__})") from exc
                sleep(1 + attempt)
                continue
            if response.status_code == 404:
                return None
            if response.status_code in (429, 500, 502, 503, 504):
                wait = _retry_after(response, attempt) if response.status_code == 429 else 1 + attempt
                if attempt == 2 or wait > MAX_RETRY_AFTER_S:
                    raise Unavailable(f"lrc.red is busy (HTTP {response.status_code})")
                sleep(wait)
                continue
            if response.status_code >= 400:
                raise LrcredError(f"lrc.red rejected the request (HTTP {response.status_code})")
            if not json:
                return response.content[:MAX_TEXT_BYTES].decode("utf-8", "replace")
            try:
                return response.json()
            except ValueError as exc:
                raise LrcredError("lrc.red returned an unreadable response") from exc
    return None  # pragma: no cover


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _number(value: Any) -> float | None:
    return (
        float(value) if isinstance(value, int | float) and not isinstance(value, bool) and value > 0 else None
    )


def search(title: str, artist: str, contact: str) -> list[Hit]:
    """Up to 20 catalog entries for "artist title"."""
    data = _get("/search.json", {"q": f"{artist} {title}".strip()}, contact)
    hits = data.get("hits") if isinstance(data, dict) else None
    out: list[Hit] = []
    for item in hits if isinstance(hits, list) else []:
        if not isinstance(item, dict):
            continue
        isrc = str(item.get("isrc") or "").upper()
        if not ISRC.match(isrc) or not _text(item.get("title")):
            continue
        out.append(Hit(isrc=isrc, title=str(item["title"]).strip(), artist=_text(item.get("artist")) or "",
                       album=_text(item.get("album")), duration_s=_number(item.get("duration"))))  # fmt: skip
    return out[:MAX_HITS]


def lyrics(isrc: str, contact: str) -> Lyrics | None:
    """A track's lyrics by ISRC: the Lyricsfile when the track is timed word by word, else its LRC; the plain text
    from the Lyricsfile when it isn't timed. None when lrc.red doesn't have it."""
    from sonara.services.library import lyricsfile

    isrc = isrc.upper()
    if not ISRC.match(isrc):
        return None
    data = _get(f"/s/{isrc}.json", {}, contact)
    if not isinstance(data, dict):
        return None
    sync = _text(data.get("sync"))
    sync = sync.lower() if sync else None
    timed = sync not in (None, "none", "plain", "unsynced", "false")
    synced = plain = document_text = None
    if sync == "word" or not timed:
        document_text = _get(f"/s/{isrc}.lyricsfile.yaml", {}, contact, json=False)
        if isinstance(document_text, str) and document_text.strip():
            try:
                document = lyricsfile.parse(document_text)
            except lyricsfile.Invalid:
                document_text = None
            else:
                synced = lyricsfile.to_lrc(document) if timed else None
                plain = document.plain
        else:
            document_text = None
    if timed and not synced:
        text = _get(f"/s/{isrc}.lrc", {}, contact, json=False)
        synced = text if isinstance(text, str) and text.strip() else None
    if not (synced or plain):
        return None
    return Lyrics(isrc=isrc, title=_text(data.get("title")) or "", artist=_text(data.get("artist")) or "",
                  album=_text(data.get("album")), duration_s=_number(data.get("duration")), sync=sync if timed else None,
                  synced=synced, plain=plain, lyricsfile=document_text)  # fmt: skip
