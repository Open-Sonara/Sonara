"""RSS, Atom and podcast feeds: a feed is a playlist of its audio enclosures.

Feeds come from addresses people paste. They are fetched through :mod:`sonara.core.outbound` (private networks
refused, redirects followed and checked, at most 10 MB) and parsed with ``defusedxml`` (no external entities, no
entity expansion). Items with an audio enclosure become tracks: the item's title, its author (or the feed's), the
feed's title as the album, and the duration. Enclosures are the publisher's own downloads, so they can be acquired
once an administrator authorized the feed (or all feeds). There are no previews: enclosures live on any host, and
the web app's content policy only lets known hosts play.

References Sonara builds: ``<feed URL>#sonara-feed`` for a feed and ``<feed URL>#sonara-item=<key>`` for one item
(the fragment never reaches the publisher).
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element  # only the type; parsing uses defusedxml

import httpx
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

from sonara.core import outbound
from sonara.providers.catalog import http
from sonara.providers.catalog.base import (
    Capability,
    ExternalCollection,
    ExternalTrack,
    NotFoundError,
    Provider,
    ProviderError,
    Ref,
    Unavailable,
)

FEED = "#sonara-feed"
ITEM = "#sonara-item="
MAX_BYTES = 10 * 1024 * 1024
MAX_ITEMS = 2000
AUDIO_SUFFIXES = (".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav")
NS = {
    "itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd",
    "atom": "http://www.w3.org/2005/Atom",
    "media": "http://search.yahoo.com/mrss/",
    "dc": "http://purl.org/dc/elements/1.1/",
}
_HINT = re.compile(r"(\.(rss|atom|xml)$)|(/(feed|feeds|rss|podcast)(/|$))", re.I)
_CACHE_S = 300.0
_cache: dict[str, tuple[float, Feed]] = {}
_lock = threading.Lock()


@dataclass(slots=True)
class FeedItem:
    key: str
    title: str
    author: str | None
    enclosure: str
    mime: str | None
    duration_s: int | None
    year: int | None
    link: str | None
    description: str | None


@dataclass(slots=True)
class Feed:
    url: str
    title: str
    author: str | None
    image: str | None
    items: list[FeedItem] = field(default_factory=list)


def base(url: str) -> str:
    return url.strip().split("#", 1)[0]


def feed_id(url: str) -> str:
    return hashlib.sha1(base(url).encode()).hexdigest()[:16]  # noqa: S324 - an identifier, not a secret


def item_key(guid: str) -> str:
    return hashlib.sha1(guid.encode()).hexdigest()[:20]  # noqa: S324 - an identifier, not a secret


def item_url(feed_url: str, key: str) -> str:
    return f"{base(feed_url)}{ITEM}{key}"


def looks_like_feed(url: str) -> bool:
    parts = urlsplit(base(url))
    host = (parts.hostname or "").lower()
    return parts.scheme in ("http", "https") and bool(
        _HINT.search(parts.path) or host.startswith(("feeds.", "feed.", "rss.")) or url.endswith(FEED)
    )


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(node: Element, *names: str) -> Element | None:
    for name in names:
        found = node.find(name, NS)
        if found is not None:
            return found
    return None


def _text(node: Element | None, limit: int = 500) -> str | None:
    if node is None or node.text is None:
        return None
    text = re.sub(r"\s+", " ", node.text).strip()
    return text[:limit] or None


def _duration(value: str | None) -> int | None:
    if not value:
        return None
    try:
        total = 0.0
        for part in value.strip().split(":"):
            total = total * 60 + float(part)
    except ValueError:
        return None
    return int(total) if 0 < total < 86400 * 2 else None


def _year(value: str | None) -> int | None:
    if not value:
        return None
    if value[:4].isdigit():
        return int(value[:4])
    try:
        return parsedate_to_datetime(value).year
    except (TypeError, ValueError):
        return None


def _audio(url: str | None, mime: str | None) -> bool:
    if not url or not url.lower().startswith(("http://", "https://")):
        return False
    if mime:
        return mime.lower().startswith("audio/")
    return urlsplit(url).path.lower().endswith(AUDIO_SUFFIXES)


def parse(content: bytes, url: str) -> Feed:
    """An RSS 2.0 or Atom document's audio items. Raises ProviderError for anything else."""
    try:
        root = fromstring(content, forbid_dtd=False, forbid_entities=True, forbid_external=True)
    except (ParseError, DefusedXmlException, ValueError) as exc:
        raise ProviderError("That address isn't an RSS or Atom feed.") from exc
    kind = _local(root.tag)
    if kind == "rss":
        channel = root.find("channel")
        if channel is None:
            raise ProviderError("That RSS document has no channel.")
        image = _child(channel, "image/url")
        itunes_image = channel.find("itunes:image", NS)
        feed = Feed(url=base(url), title=_text(channel.find("title")) or "Feed",
                    author=_text(_child(channel, "itunes:author", "managingEditor", "dc:creator")),
                    image=_text(image) or (itunes_image.get("href") if itunes_image is not None else None))  # fmt: skip
        for node in channel.findall("item")[:MAX_ITEMS]:
            enclosure = node.find("enclosure")
            media = node.find("media:content", NS)
            target = enclosure if enclosure is not None else media
            href = target.get("url") if target is not None else None
            mime = target.get("type") if target is not None else None
            if not _audio(href, mime):
                continue
            assert href is not None
            guid = _text(node.find("guid"), 1000) or href
            feed.items.append(FeedItem(
                key=item_key(guid), title=_text(node.find("title")) or "Untitled",
                author=_text(_child(node, "itunes:author", "dc:creator", "author")) or feed.author, enclosure=href.strip(),
                mime=mime, duration_s=_duration(_text(node.find("itunes:duration", NS))),
                year=_year(_text(node.find("pubDate"))), link=_text(node.find("link"), 1000),
                description=_text(_child(node, "itunes:summary", "description"), 2000),
            ))  # fmt: skip
        return feed
    if kind == "feed":
        author = _text(_child(root, "atom:author/atom:name"))
        feed = Feed(url=base(url), title=_text(root.find("atom:title", NS)) or "Feed", author=author,
                    image=_text(_child(root, "atom:logo", "atom:icon")))  # fmt: skip
        for node in root.findall("atom:entry", NS)[:MAX_ITEMS]:
            link = next((e for e in node.findall("atom:link", NS) if e.get("rel") == "enclosure"
                         and _audio(e.get("href"), e.get("type"))), None)  # fmt: skip
            if link is None:
                continue
            href = str(link.get("href")).strip()
            page = next(
                (e.get("href") for e in node.findall("atom:link", NS) if e.get("rel") in (None, "alternate")),
                None,
            )
            feed.items.append(FeedItem(
                key=item_key(_text(node.find("atom:id", NS), 1000) or href), title=_text(node.find("atom:title", NS)) or "Untitled",
                author=_text(_child(node, "atom:author/atom:name")) or author, enclosure=href, mime=link.get("type"),
                duration_s=_duration(_text(node.find("itunes:duration", NS))),
                year=_year(_text(_child(node, "atom:published", "atom:updated"))), link=page,
                description=_text(_child(node, "atom:summary", "atom:content"), 2000),
            ))  # fmt: skip
        return feed
    raise ProviderError("That address isn't an RSS or Atom feed.")


def fetch_feed(url: str) -> Feed:
    """Download and parse a feed (cached for five minutes in this process)."""
    address = base(url)
    with _lock:
        cached = _cache.get(address)
        if cached and time.monotonic() - cached[0] < _CACHE_S:
            return cached[1]
    try:
        final, response = outbound.fetch(address, max_bytes=MAX_BYTES, headers={
            "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.1"})  # fmt: skip
    except outbound.UnsafeDestination as exc:
        http.record("feeds", ok=False, error=str(exc))
        raise ProviderError(str(exc)) from exc
    except httpx.HTTPError as exc:
        http.record("feeds", ok=False, error=f"unreachable ({type(exc).__name__})")
        raise Unavailable("The feed's server is unreachable.") from exc
    if response.status_code in (404, 410):
        raise NotFoundError("The feed doesn't exist (any more).")
    if response.status_code in (429, 500, 502, 503, 504):
        raise Unavailable(f"The feed's server is busy (HTTP {response.status_code}).")
    if response.status_code >= 400:
        raise ProviderError(f"The feed's server refused the request (HTTP {response.status_code}).")
    feed = parse(response.content, address)
    feed.url = address
    http.record("feeds", ok=True)
    with _lock:
        _cache[address] = (time.monotonic(), feed)
        if final != address:
            _cache[final] = (time.monotonic(), feed)
    return feed


def sniff(url: str) -> Ref | None:
    """A feed reference when ``url`` serves a feed (this fetches it), otherwise None."""
    try:
        fetch_feed(url)
    except ProviderError:
        return None
    return Ref("feeds", "playlist", feed_id(url), base(url))


def track_of(feed: Feed, item: FeedItem) -> ExternalTrack:
    """A feed item as a track. No artwork link: feed images live on any host, which browsers aren't sent to."""
    return ExternalTrack(provider="feeds", id=item.key, title=item.title, artists=[item.author] if item.author else [],
                         album=feed.title, duration_ms=item.duration_s * 1000 if item.duration_s else None,
                         release_year=item.year, url=item_url(feed.url, item.key))  # fmt: skip


def find_item(url: str) -> tuple[Feed, FeedItem]:
    """The feed and item behind ``<feed URL>#sonara-item=<key>``."""
    if ITEM not in url:
        raise NotFoundError("That isn't a feed item.")
    key = url.rsplit(ITEM, 1)[1].strip()
    feed = fetch_feed(url)
    for item in feed.items:
        if item.key == key:
            return feed, item
    raise NotFoundError("The item is no longer in the feed.")


class Feeds(Provider):
    id = "feeds"
    name = "RSS and podcast feeds"
    description = (
        "Import the audio of any RSS, Atom or podcast feed as a playlist, subscribe to it for new items, and "
        "download its enclosures once an administrator authorized the feed."
    )
    capabilities = frozenset({Capability.PLAYLIST_IMPORT, Capability.PLAYLIST_SYNC, Capability.CATALOG_METADATA,
                              Capability.ARTWORK, Capability.AUTHORIZED_ACQUISITION})  # fmt: skip
    terms = "Each feed's own terms. Enclosures are the publisher's downloads; nothing else on the site is fetched."

    def parse_url(self, url: str) -> Ref | None:
        return Ref(self.id, "playlist", feed_id(url), base(url)) if looks_like_feed(url) else None

    def fetch(self, ref: Ref) -> ExternalCollection:
        if ref.kind != "playlist":
            raise self._unsupported(f"importing {ref.kind} links")
        feed = fetch_feed(ref.url)
        tracks = [track_of(feed, item) for item in feed.items]
        return ExternalCollection(self.id, "playlist", feed_id(feed.url), feed.title, owner=feed.author,
                                  url=feed.url, artwork_url=tracks[0].artwork_url if tracks else None, tracks=tracks,
                                  total=len(tracks))  # fmt: skip

    def check_health(self) -> dict[str, Any]:
        return {"ok": True}


# --- Sonara Watch (Phase 37, WS): announcement feeds -----------------------------------------------------------------
# Label news, artist blogs and "new release" posts: items without audio matter too. services/watch/feeds.py keeps them
# as unconfirmed announcements (plain text, never release records). Same protections as above (core/outbound, private
# networks refused, every redirect checked; defusedxml), plus conditional requests and a smaller size cap.

ANNOUNCEMENT_MAX_BYTES = 5 * 1024 * 1024
ANNOUNCEMENT_REDIRECTS = 3


@dataclass(slots=True, frozen=True)
class Entry:
    """One item of a feed as written (text may still hold markup: callers make it plain text)."""

    guid: str | None
    title: str | None
    summary: str | None
    link: str | None
    published: str | None  # the feed's date text (RFC 822 in RSS, ISO 8601 in Atom)
    audio: bool  # it has an audio enclosure (a podcast or music item, not an announcement)


@dataclass(slots=True)
class Conditional:
    """A conditional fetch: ``status`` 304 means nothing changed since ``etag``/``last_modified``."""

    status: int
    content: bytes
    etag: str | None
    last_modified: str | None


def _all_text(node: Element | None, limit: int) -> str | None:
    if node is None:
        return None
    text = "".join(node.itertext()).strip()
    return text[:limit] or None


def entries(content: bytes, *, max_items: int = 50) -> tuple[str | None, list[Entry]]:
    """The feed's title and its first ``max_items`` items, audio or not. Raises ProviderError for anything that
    isn't an RSS or Atom document (external entities and entity expansion are refused)."""
    try:
        root = fromstring(content, forbid_dtd=False, forbid_entities=True, forbid_external=True)
    except (ParseError, DefusedXmlException, ValueError) as exc:
        raise ProviderError("That address isn't an RSS or Atom feed.") from exc
    kind = _local(root.tag)
    out: list[Entry] = []
    if kind == "rss":
        channel = root.find("channel")
        if channel is None:
            raise ProviderError("That RSS document has no channel.")
        for node in channel.findall("item")[:max_items]:
            target = node.find("enclosure")
            target = target if target is not None else node.find("media:content", NS)
            audio = target is not None and _audio(target.get("url"), target.get("type"))
            out.append(Entry(guid=_text(node.find("guid"), 1000), title=_all_text(node.find("title"), 2000),
                             summary=_all_text(_child(node, "description", "itunes:summary"), 20_000),
                             link=_text(node.find("link"), 2000), published=_text(_child(node, "pubDate", "dc:date"), 100),
                             audio=audio))  # fmt: skip
        return _all_text(channel.find("title"), 2000), out
    if kind == "feed":
        for node in root.findall("atom:entry", NS)[:max_items]:
            links = node.findall("atom:link", NS)
            audio = any(e.get("rel") == "enclosure" and _audio(e.get("href"), e.get("type")) for e in links)
            page = next((e.get("href") for e in links if e.get("rel") in (None, "alternate")), None)
            out.append(Entry(guid=_text(node.find("atom:id", NS), 1000), title=_all_text(node.find("atom:title", NS), 2000),
                             summary=_all_text(_child(node, "atom:summary", "atom:content"), 20_000),
                             link=(str(page).strip()[:2000] or None) if page else None,
                             published=_text(_child(node, "atom:published", "atom:updated"), 100), audio=audio))  # fmt: skip
        return _all_text(root.find("atom:title", NS), 2000), out
    raise ProviderError("That address isn't an RSS or Atom feed.")


def fetch_conditional(url: str, *, etag: str | None = None, last_modified: str | None = None,
                      max_bytes: int = ANNOUNCEMENT_MAX_BYTES) -> Conditional:  # fmt: skip
    """GET a feed with ``If-None-Match``/``If-Modified-Since`` through :mod:`sonara.core.outbound` (private networks
    refused, at most three redirects, each checked; at most ``max_bytes``). Raises ProviderError for a refused address
    or answer, Unavailable when the server is down or busy, NotFoundError when the feed is gone."""
    headers = {
        "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.1"
    }
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    try:
        _, response = outbound.fetch(base(url), headers=headers, allow_private=False, allow_http=True, timeout=20.0,
                                     max_bytes=max_bytes, max_redirects=ANNOUNCEMENT_REDIRECTS)  # fmt: skip
    except outbound.UnsafeDestination as exc:
        http.record("feeds", ok=False, error=str(exc))
        raise ProviderError(str(exc)) from exc
    except httpx.HTTPError as exc:
        http.record("feeds", ok=False, error=f"unreachable ({type(exc).__name__})")
        raise Unavailable("The feed's server is unreachable.") from exc
    if response.status_code == 304:
        http.record("feeds", ok=True)
        return Conditional(304, b"", etag, last_modified)
    if response.status_code in (404, 410):
        raise NotFoundError("The feed doesn't exist (any more).")
    if response.status_code in (429, 500, 502, 503, 504):
        raise Unavailable(f"The feed's server is busy (HTTP {response.status_code}).")
    if response.status_code >= 400:
        raise ProviderError(f"The feed's server refused the request (HTTP {response.status_code}).")
    http.record("feeds", ok=True)
    return Conditional(response.status_code, response.content, (response.headers.get("etag") or "").strip()[:200] or None,
                       (response.headers.get("last-modified") or "").strip()[:64] or None)  # fmt: skip
