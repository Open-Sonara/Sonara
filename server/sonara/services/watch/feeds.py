"""WS: announcement feeds (§53.22). RSS/Atom items without audio enclosures become change events of type
``announcement`` with confidence ``unconfirmed`` — never release groups until a catalog provider confirms. Deduped by
guid (or link hash); titles and summaries through ``core/text.plain_text`` with length caps; conditional requests
(ETag/Last-Modified kept on the reference); every fetch through ``core/outbound`` (administrator network rules,
private addresses and redirects refused); nothing in an item is executed or followed. Parsing is stdlib only and safe
against entity expansion (``providers/catalog/feeds.py``, WS).

Feeds are shared between the people who watch them, so private and reserved networks are always refused (unlike an
administrator's own webhooks), both when the address is entered (its host is resolved and checked) and on every fetch
and redirect (at most three, each checked). A fetch is at most :data:`MAX_BYTES` and :data:`MAX_ITEMS` items; an
unchanged answer (304, or the same bytes) costs nothing more. Items keep a plain-text title (:data:`TITLE_MAX`) and
summary (:data:`SUMMARY_MAX`) and their date; their links are never fetched and never stored (change events carry no
addresses): the feed itself is the source people see. The first fetch of a feed takes its items as known and only
offers those published within :data:`NEW_DAYS`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.errors import ValidationFailed
from sonara.core.text import plain_text
from sonara.models import ExternalCatalogReference, MonitoringTarget, User
from sonara.providers.catalog.base import ProviderError
from sonara.services.watch import changes, clock, events, targets
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import ReferenceKey, RequestBudget, item_key

MAX_ITEMS = 50
MAX_BYTES = 5 * 1024 * 1024
TITLE_MAX, SUMMARY_MAX = 300, 1000
MAX_URL = 2000
MAX_KEYWORDS, KEYWORD_MAX = 10, 50
NEW_DAYS = 14


@dataclass(slots=True, frozen=True)
class FeedItem:
    """One parsed item (plain text, capped)."""

    guid: str
    title: str
    summary: str | None
    link: str | None  # shown as text with the source; never fetched
    published: str | None  # ISO date when given


def validate_url(url: str) -> str:
    """A feed URL as stored (https or http, no credentials, allowed by ``core/outbound``); ValidationFailed
    otherwise."""
    text = (url or "").strip()
    if not text or len(text) > MAX_URL:
        raise ValidationFailed({"subject.url": [f"a feed address of at most {MAX_URL} characters"]})
    try:
        outbound.validate_url(text, allow_private=False, allow_http=True)
    except outbound.UnsafeDestination as exc:
        raise ValidationFailed({"subject.url": [str(exc)]}) from exc
    parts = urlsplit(text)
    host = (parts.hostname or "").lower()
    port = parts.port
    if port is not None and not 1 <= port <= 65535:
        raise ValidationFailed({"subject.url": ["not a valid port"]})
    default = 443 if parts.scheme.lower() == "https" else 80
    netloc = host if port in (None, default) else f"{host}:{port}"
    if ":" in host and not host.startswith("["):
        netloc = f"[{host}]" if port in (None, default) else f"[{host}]:{port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))


def _check_host(url: str) -> None:
    """Resolve the host now and refuse private, loopback and reserved addresses (each fetch checks again)."""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        outbound.resolve(parts.hostname or "", port, allow_private=False)
    except outbound.UnsafeDestination as exc:
        raise ValidationFailed({"subject.url": [str(exc)]}) from exc


def _published(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    when: datetime | date | None = None
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            when = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                when = date.fromisoformat(text[:10])
            except ValueError:
                return None
    return when.date().isoformat() if isinstance(when, datetime) else when.isoformat()


def _link(value: str | None) -> str | None:
    if not value or len(value) > MAX_URL:
        return None
    parts = urlsplit(value.strip())
    return value.strip() if parts.scheme in ("http", "https") and parts.hostname else None


def parse(content: bytes, *, max_items: int = 50) -> list[FeedItem]:
    """Items of an RSS or Atom document (audio enclosures skipped); raises ValueError for anything else."""
    return _parse(content, max_items=max_items)[1]


def _parse(content: bytes, *, max_items: int) -> tuple[str | None, list[FeedItem]]:
    from sonara.providers.catalog import feeds as feed_provider

    try:
        title, entries = feed_provider.entries(content, max_items=max(1, min(max_items, MAX_ITEMS)))
    except ProviderError as exc:
        raise ValueError(str(exc)) from exc
    items: list[FeedItem] = []
    for entry in entries:
        if entry.audio:
            continue  # a podcast episode or a track: not an announcement
        heading = plain_text(entry.title, TITLE_MAX)
        summary = plain_text(entry.summary, SUMMARY_MAX) or None
        if not heading and not summary:
            continue
        link = _link(entry.link)
        identity = (entry.guid or "").strip() or link or f"{heading}|{summary or ''}"
        items.append(FeedItem(guid=identity[:1000], title=heading or plain_text(summary, TITLE_MAX), summary=summary,
                              link=link, published=_published(entry.published)))  # fmt: skip
    return (plain_text(title, TITLE_MAX) or None), items


def clean_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """``{"keywords": [text]}`` (optional): an item must contain one of them (title or summary)."""
    unknown = sorted(set(filters) - {"keywords"})
    if unknown:
        raise ValidationFailed({f"filters.{k}": ["not a feed filter"] for k in unknown})
    words = filters.get("keywords") or []
    if not isinstance(words, list) or len(words) > MAX_KEYWORDS:
        raise ValidationFailed({"filters.keywords": [f"at most {MAX_KEYWORDS} keywords"]})
    clean: dict[str, str] = {}  # matching ignores case: one spelling of each word, the first given
    for word in words:
        text = plain_text(word, KEYWORD_MAX) if isinstance(word, str) else ""
        if not text:
            raise ValidationFailed({"filters.keywords": [f"words of 1 to {KEYWORD_MAX} characters"]})
        clean.setdefault(text.casefold(), text)
    return {"keywords": [clean[k] for k in sorted(clean)]} if clean else {}


def reference_id(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"url"}``; ``filters``: optional keywords that an item must contain."""
    from sonara.providers.catalog import feeds as feed_provider

    clean = clean_filters(filters)
    url = validate_url(str(subject.get("url") or ""))
    key = ReferenceKey("feed", "feed", reference_id(url))
    ref = db.get(ExternalCatalogReference, (key.provider, key.kind, key.external_id))
    title = ref.name if ref is not None else None
    if ref is None:
        _check_host(url)
        try:
            answer = feed_provider.fetch_conditional(url, max_bytes=MAX_BYTES)
            title, _ = _parse(answer.content, max_items=MAX_ITEMS)
        except ProviderError as exc:
            raise ValidationFailed({"subject.url": [plain_text(exc, 200)]}) from exc
        except ValueError as exc:
            raise ValidationFailed(
                {"subject.url": [plain_text(exc, 200) or "not an RSS or Atom feed"]}
            ) from exc
    name = plain_text(title, 300) or urlsplit(url).hostname or "Feed"
    return TargetDraft(
        kind="feed", name=name, reference=key, filters=clean, reference_name=name, reference_url=url
    )


def check(
    db: Session, ref: ExternalCatalogReference, targets_: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Fetch (conditionally) and record new items; returns new matches."""
    from sonara.providers.catalog import feeds as feed_provider

    if not ref.url:
        raise ProviderError("The feed has no address.")
    if not budget.spend("feeds"):
        raise targets.Deferred()
    answer = feed_provider.fetch_conditional(ref.url, etag=ref.etag, last_modified=ref.last_modified,
                                             max_bytes=MAX_BYTES)  # fmt: skip
    if answer.status == 304:
        return 0
    digest = hashlib.sha256(answer.content).hexdigest()
    ref.etag, ref.last_modified = answer.etag, answer.last_modified
    if digest == ref.content_hash:
        return 0
    try:
        title, items = _parse(answer.content, max_items=MAX_ITEMS)
    except ValueError as exc:
        raise ProviderError(str(exc)) from exc
    ref.content_hash = digest
    if title and not ref.name:
        ref.name = title
    feed_name = plain_text(ref.name, 300) or None
    baseline = ref.checked_at is None
    new_after = (clock.today_utc() - timedelta(days=NEW_DAYS)).isoformat()
    found: list[targets.Match] = []
    for item in items:
        guid = hashlib.sha256(item.guid.encode("utf-8")).hexdigest()[:40]
        offered = not baseline or bool(item.published and item.published >= new_after)
        event_id = changes.record(
            db, change_type="announcement", subject_kind="feed_item",
            key=changes.dedupe_key("announcement", "feed", ref.external_id, guid), title=item.title, provider="feed",
            source_kind="feed", source_id=ref.external_id, confidence="unconfirmed",
            details={"summary": item.summary, "published": item.published, "feed": feed_name, "subtitle": feed_name,
                     **({} if offered else {"offered": False})},
        )  # fmt: skip
        if event_id is None or not offered:
            continue  # seen before, or the feed's back catalog: known, not news
        events.emit_system(db, "watch.catalog_changed", {"change_event_id": event_id, "change_type": "announcement",
                                                         "subject_kind": "feed_item", "provider": "feed",
                                                         "confidence": "unconfirmed", "is_new_release": False})  # fmt: skip
        found.append(targets.Match(event_id, item_key("change", event_id), "announcement", item.title,
                                   facets={"summary": item.summary}))  # fmt: skip
    db.flush()
    delivered = targets.deliver(db, targets_, found, discovery_type="announcement")
    return sum(len(v) for v in delivered.values())


__all__ = ["FeedItem", "check", "clean_filters", "parse", "prepare", "validate_url"]
