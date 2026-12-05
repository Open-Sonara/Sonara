"""WM: music video monitoring (§53.20). Channel targets (kind ``channel``) for selected artist channels read the
public YouTube channel Atom feed through ``core/outbound`` ("latest uploads only, about 15"; existing yt-dlp channel
subscriptions stay); monitored artists' videos come from the existing matching (MusicBrainz url-rels, modules, a
bounded yt-dlp search — never bulk per-artist searching, WC26). Classification (:data:`KINDS`) and filters
(:data:`EXCLUDED`: duration, ``#shorts``, keywords; configurable). Verified videos are linked to recordings
(``track_video_links``). Policies (:data:`POLICIES`) per target or profile; never auto-acquire every upload; local
acquisition within ``video_room`` and the video storage cap. Change events of type ``video`` +
``watch.music_video_discovered``. Videos have no reliable release dates: they appear by discovery date, labelled.

Details:

* **Channels.** One shared reference per channel (``youtube``/``channel``/``UC…``), fetched once per check for
  everyone watching it, conditionally (``ETag``/``Last-Modified``); the last entries are kept on the reference
  (``details.entries``) so a person who starts watching a channel others already watch gets its recent uploads too.
  A person's target sees uploads from :data:`BASELINE_DAYS` days before they started watching on. The feed has no
  durations: duration filters apply when a duration is known (artist discovery), ``#shorts`` and Shorts links always.
* **Filters** (``monitoring_targets.filters``): ``kinds`` (only these kinds; empty: any, unclassified included),
  ``exclude`` (default every :data:`EXCLUDED`), ``exclude_words`` (the person's own words), ``min_duration`` /
  ``max_duration`` (seconds), ``policy``.
* **Policies**: ``notify`` (a ``music_video`` notification), ``external`` (it plays from YouTube in Sonara, nothing
  else), ``wishlist`` (saved for later on the Music videos page), ``acquire`` (an authorized local copy), ``replicate``
  (an authorized local copy that the server's Storage rules then copy to another location; only offered while an
  ``on_import`` replication rule for videos exists). The target's ``policy`` filter wins, then the profile's
  ``video_policy`` (WP), then the target's acquisition mode (``auto`` → acquire, ``wishlist``), else ``notify``.
  Automatic copies: only kinds the person chose (official ones when they chose none), never an unclassified video, at
  most :data:`ACQUIRE_PER_CHECK` per target and check, only with ``acquisition.request``, within the video storage
  quota, Collections' video cap (``video_room``) and the shared acquisition limiter; when a limit is reached the
  discovery waits (``deferred``, one notice a day) and is tried again at a later check.
* **Recordings.** A new video is compared with the recordings of the channel's artist (the target's artist, or the
  artist the title names) with the video system's own score: linked ``confirmed`` only when it is clearly the official
  video of a recording that has none yet, otherwise ``suggested`` for Music video review.
* **Artists** (:func:`discover_for_artists`): owned recordings of artists someone monitors with videos on, newest
  first, each looked up at most once a month (the same marker as the video system's automatic matching), at most
  ``limit`` per pass and only while the budget lasts: one search per recording, never a search per artist.
* Per person: ``watch_video_discoveries`` (one row per person and video). Nothing here deletes a video, a link or a
  file.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.text import plain_text
from sonara.models import (
    Artist,
    DownloadJob,
    ExternalCatalogReference,
    FollowedArtist,
    MonitoringTarget,
    MusicVideo,
    Track,
    TrackArtist,
    TrackVideoLink,
    User,
    WatchVideoDiscovery,
)
from sonara.services.watch import base, changes, clock, events, history, notify, profiles, usage
from sonara.services.watch.base import NotSupported, Page
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import InboxItem, InboxReason, ReferenceKey, RequestBudget, item_key

logger = logging.getLogger(__name__)

KINDS = ("official", "lyric", "acoustic", "live", "visualizer", "alternate")
EXCLUDED = ("interview", "promo", "teaser", "reaction", "short")
POLICIES = ("notify", "external", "wishlist", "acquire", "replicate")
VideoAction = Literal["link", "unlink", "wishlist", "acquire", "dismiss"]
STATES = ("new", "notified", "external", "wishlisted", "acquiring", "acquired", "deferred", "dismissed")
OPEN_STATES = ("new", "notified", "external", "deferred")
FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
CHANNEL_URL = "https://www.youtube.com/channel/{}"
FEED_LABEL = "Latest uploads only, about 15"
BASELINE_DAYS = 14
ACQUIRE_PER_CHECK = 3
MAX_ENTRIES = 30
MAX_WORDS = 20
SHORT_SECONDS = 60
MATCH_MARKER = "videos:matched:{}"  # shared with the video system's automatic matching
MATCH_EVERY = timedelta(days=30)
_CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
       "media": "http://search.yahoo.com/mrss/"}  # fmt: skip
_SHORTS_TAG = re.compile(r"(?<![\w#])#shorts?\b", re.I)
_EXCLUDE_PATTERNS = (
    ("reaction", re.compile(r"\b(reaction|reacts?|reacting)\b", re.I)),
    ("interview", re.compile(r"\b(interview|q\s*&\s*a|in conversation|talks about|podcast|press conference)\b", re.I)),
    ("teaser", re.compile(r"\b(teaser|trailer|snippet|sneak peek|coming soon|preview)\b", re.I)),
    ("promo", re.compile(r"\b(promo|commercial|advert|unboxing|merch|behind the scenes|making of|documentary|"
                         r"announcement|giveaway|tour dates)\b", re.I)),
)  # fmt: skip
_KIND_PATTERNS = (
    ("lyric", re.compile(r"\blyrics?\b", re.I)),
    ("visualizer", re.compile(r"\bvisuali[sz]er\b", re.I)),
    ("acoustic", re.compile(r"\b(acoustic|unplugged)\b", re.I)),
    ("live", re.compile(r"[(\[]\s*live\b|\blive\s+(at|from|in|on|session|performance|version|video)\b|"
                        r"\bconcert\b|\s[-|]\s*live\b|\blive\s*[)\]]", re.I)),
    ("alternate", re.compile(r"\b(alternate|alternative|alt\.?)\s+(music\s+)?video\b|\bdirector'?s cut\b|"
                             r"\bvertical video\b", re.I)),
    ("official", re.compile(r"\bofficial\s+(music\s+)?video\b|\bmusic\s+video\b|\bofficial\s+mv\b|[(\[]\s*m/?v\s*[)\]]",
                            re.I)),
)  # fmt: skip


class ChannelFeedError(Exception):
    """The channel's feed couldn't be read (the reference is marked failed by the caller)."""


@dataclass(slots=True)
class VideoView:
    """A discovered music video for the person (by discovery date)."""

    id: uuid.UUID  # music_videos.id
    title: str
    channel: str | None
    kind: str | None  # KINDS, None when unclassified
    duration: float | None
    discovered_at: datetime
    artist_id: uuid.UUID | None
    track_ids: list[uuid.UUID] = field(default_factory=list)  # linked recordings
    policy: str | None = None  # the policy that applied
    state: str | None = None  # notified, wishlisted, acquiring, acquired, dismissed
    source: str | None = None  # youtube, module …
    origin: str | None = None  # channel (a channel the person watches) or artist (an artist they monitor)
    target_id: uuid.UUID | None = None
    message: str | None = None
    url: str | None = None  # the video's page on its service
    link_statuses: dict[str, str] = field(default_factory=dict)  # track id -> confirmed | suggested
    actions: list[str] = field(default_factory=list)  # what this person may do with it now
    dated_by: str = "discovery"  # videos are dated by when Sonara found them, never by a release date


@dataclass(slots=True)
class FeedEntry:
    video_id: str
    title: str
    published: datetime | None = None
    description: str | None = None
    short: bool = False  # the feed links it as a Short

    def cached(self) -> dict[str, Any]:
        return {"id": self.video_id, "title": self.title,
                "published": self.published.isoformat() if self.published else None,
                "description": (self.description or "")[:500] or None, "short": self.short}  # fmt: skip

    @classmethod
    def from_cache(cls, raw: dict[str, Any]) -> FeedEntry | None:
        video_id = str(raw.get("id") or "")
        if not _VIDEO_ID.fullmatch(video_id):
            return None
        published = None
        if raw.get("published"):
            try:
                published = datetime.fromisoformat(str(raw["published"]))
            except ValueError:
                published = None
        return cls(video_id, str(raw.get("title") or "")[:500], published, raw.get("description") or None,
                   bool(raw.get("short")))  # fmt: skip


@dataclass(slots=True)
class ChannelFeed:
    channel_id: str
    title: str
    entries: list[FeedEntry] = field(default_factory=list)


# --- classification -------------------------------------------------------------------------------------------------


def classify(
    title: str, *, duration: float | None, description: str | None = None
) -> tuple[str | None, str | None]:
    """``(kind, excluded)``: a kind from :data:`KINDS` (None when unclear) and an exclusion from :data:`EXCLUDED`
    (None when included)."""
    text = title or ""
    if (
        _SHORTS_TAG.search(text)
        or (description and _SHORTS_TAG.search(description))
        or (duration is not None and 0 < duration <= SHORT_SECONDS)
    ):
        excluded: str | None = "short"
    else:
        excluded = next((name for name, pattern in _EXCLUDE_PATTERNS if pattern.search(text)), None)
    kind = next((name for name, pattern in _KIND_PATTERNS if pattern.search(text)), None)
    return kind, excluded


def _filters(raw: dict[str, Any] | None) -> dict[str, Any]:
    """A target's filters, normalized (unknown values refused)."""
    raw = dict(raw or {})
    out: dict[str, Any] = {}
    problems: dict[str, list[str]] = {}
    kinds = raw.get("kinds")
    if kinds is not None:
        if not isinstance(kinds, list) or any(k not in KINDS for k in kinds):
            problems["filters.kinds"] = [f"a list of {', '.join(KINDS)}"]
        else:
            out["kinds"] = sorted(set(kinds), key=KINDS.index)
    exclude = raw.get("exclude")
    if exclude is not None:
        if not isinstance(exclude, list) or any(k not in EXCLUDED for k in exclude):
            problems["filters.exclude"] = [f"a list of {', '.join(EXCLUDED)}"]
        else:
            out["exclude"] = sorted(set(exclude), key=EXCLUDED.index)
    words = raw.get("exclude_words")
    if words is not None:
        if (
            not isinstance(words, list)
            or len(words) > MAX_WORDS
            or any(not isinstance(w, str) or not w.strip() or len(w) > 40 for w in words)
        ):
            problems["filters.exclude_words"] = [f"at most {MAX_WORDS} words of up to 40 characters"]
        else:
            out["exclude_words"] = sorted({plain_text(w, 40).lower() for w in words if plain_text(w, 40)})
    for key in ("min_duration", "max_duration"):
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 6 * 3600:
            problems[f"filters.{key}"] = ["seconds, from 0 to 21600"]
        else:
            out[key] = value
    if out.get("min_duration") and out.get("max_duration") and out["min_duration"] >= out["max_duration"]:
        problems["filters.max_duration"] = ["must be longer than the minimum duration"]
    policy = raw.get("policy")
    if policy is not None:
        if policy not in POLICIES:
            problems["filters.policy"] = [f"one of {', '.join(POLICIES)}"]
        else:
            out["policy"] = policy
    unknown = sorted(
        set(raw) - {"kinds", "exclude", "exclude_words", "min_duration", "max_duration", "policy"}
    )
    if unknown:
        problems["filters"] = [f"unknown filter {', '.join(unknown)}"]
    if problems:
        raise ValidationFailed(problems)
    return out


def _passes(filters: dict[str, Any], title: str, kind: str | None, excluded: str | None,
            duration: float | None) -> bool:  # fmt: skip
    """Whether a video gets through one person's filters."""
    if excluded is not None and excluded in filters.get("exclude", EXCLUDED):
        return False
    lowered = (title or "").lower()
    if any(word in lowered for word in filters.get("exclude_words") or []):
        return False
    kinds = filters.get("kinds") or []
    if kinds and kind not in kinds:
        return False
    if duration is not None:
        if filters.get("min_duration") and duration < filters["min_duration"]:
            return False
        if filters.get("max_duration") and duration > filters["max_duration"]:
            return False
    return True


# --- channel feeds --------------------------------------------------------------------------------------------------


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_feed(content: bytes) -> ChannelFeed:
    """A YouTube channel Atom feed (no DTDs, entities or external references)."""
    try:
        root = fromstring(content, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (ParseError, DefusedXmlException, ValueError) as exc:
        raise ChannelFeedError("The channel's feed isn't valid.") from exc
    if root.tag != f"{{{_NS['atom']}}}feed":
        raise ChannelFeedError("The channel's feed isn't valid.")
    channel_id = (root.findtext("yt:channelId", default="", namespaces=_NS) or "").strip()
    if not _CHANNEL_ID.fullmatch(channel_id):
        channel_id = ""
    title = plain_text(root.findtext("atom:title", default="", namespaces=_NS), 300)
    entries: list[FeedEntry] = []
    for node in root.findall("atom:entry", _NS)[:MAX_ENTRIES]:
        video_id = (node.findtext("yt:videoId", default="", namespaces=_NS) or "").strip()
        if not _VIDEO_ID.fullmatch(video_id):
            continue
        links = [link.get("href") or "" for link in node.findall("atom:link", _NS)]
        group = node.find("media:group", _NS)
        description = (
            group.findtext("media:description", default="", namespaces=_NS) if group is not None else ""
        )
        entries.append(FeedEntry(
            video_id=video_id, title=plain_text(node.findtext("atom:title", default="", namespaces=_NS), 500),
            published=_date(node.findtext("atom:published", default=None, namespaces=_NS)),
            description=plain_text(description, 500) or None,
            short=any("/shorts/" in href for href in links),
        ))  # fmt: skip
    return ChannelFeed(channel_id, title, entries)


def _record_usage(**counts: int) -> None:
    with contextlib.suppress(NotSupported):
        usage.record("youtube", **counts)


def fetch_feed(channel_id: str, *, etag: str | None = None,
               last_modified: str | None = None) -> tuple[ChannelFeed | None, httpx.Response]:  # fmt: skip
    """GET the channel's feed through ``core/outbound`` (checked addresses, size cap); ``(None, response)`` when it
    didn't change (304). Raises :class:`ChannelFeedError` (or ``outbound.UnsafeDestination``)."""
    headers = {"Accept": "application/atom+xml, application/xml;q=0.9"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    try:
        _url, response = outbound.fetch(FEED_URL.format(channel_id), headers=headers, allow_http=False,
                                        timeout=15.0, max_bytes=2 * 1024 * 1024)  # fmt: skip
    except httpx.HTTPError as exc:
        _record_usage(requests=1, errors=1)
        raise ChannelFeedError("YouTube didn't answer.") from exc
    if response.status_code == 304:
        _record_usage(requests=1)
        return None, response
    if response.status_code == 429:
        _record_usage(requests=1, throttled=1)
        raise ChannelFeedError("YouTube asked Sonara to slow down.")
    if response.status_code == 404:
        _record_usage(requests=1, errors=1)
        raise ChannelFeedError("YouTube has no channel with this id, or it has no public uploads.")
    if response.status_code != 200:
        _record_usage(requests=1, errors=1)
        raise ChannelFeedError(f"YouTube answered with HTTP {response.status_code}.")
    _record_usage(requests=1)
    return parse_feed(response.content), response


def _channel_from_subject(subject: dict[str, Any]) -> str:
    """The channel id of ``{"channel_id"}`` or ``{"channel_url"}`` (an ``@handle`` is looked up once)."""
    from sonara.providers.acquisition import registry
    from sonara.providers.acquisition.base import AcquisitionError, InvalidSource
    from sonara.providers.acquisition.youtube import parse_source

    raw_id = str(subject.get("channel_id") or "").strip()
    if raw_id:
        if not _CHANNEL_ID.fullmatch(raw_id):
            raise ValidationFailed(
                {"subject.channel_id": ["a YouTube channel id (UC followed by 22 characters)"]}
            )
        return raw_id
    url = str(subject.get("channel_url") or "").strip()
    if not url:
        raise ValidationFailed({"subject": ["give channel_url or channel_id"]})
    try:
        ref = parse_source(url)
    except InvalidSource as exc:
        raise ValidationFailed({"subject.channel_url": ["paste a YouTube channel link (youtube.com/channel/… or "
                                                        "youtube.com/@name)"]}) from exc  # fmt: skip
    if ref.kind != "channel":
        raise ValidationFailed(
            {"subject.channel_url": ["that's a link to a video or playlist, not a channel"]}
        )
    if _CHANNEL_ID.fullmatch(ref.id):
        return ref.id
    try:  # an @handle: the channel's id from its uploads (yt-dlp, once)
        found = registry.get("youtube").enumerate(ref, limit=1)
    except (AcquisitionError, OSError) as exc:
        raise ValidationFailed({"subject.channel_url": ["Sonara couldn't look up this channel; paste its "
                                                        "youtube.com/channel/UC… link instead"]}) from exc  # fmt: skip
    channel_id = next((e.channel_id for e in found.entries if e.channel_id and _CHANNEL_ID.fullmatch(e.channel_id)),
                      None)  # fmt: skip
    if channel_id is None:
        raise ValidationFailed({"subject.channel_url": ["Sonara couldn't find this channel's id; paste its "
                                                        "youtube.com/channel/UC… link instead"]})  # fmt: skip
    return channel_id


def replication_available(db: Session) -> bool:
    """Whether the server's Storage rules copy newly imported videos to another location."""
    from sonara.services.storage import routing

    return bool(routing.rules(db, "replicate", ("video",), schedule="on_import"))


def prepare_channel(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"channel_url"}`` or ``{"channel_id"}`` (validated); ``filters``: ``{"kinds", "exclude",
    "policy", "min_duration", "max_duration"}`` (and ``exclude_words``). ``subject.artist_id`` names the artist whose
    channel it is (optional)."""
    cfg = base.settings(db)
    if not cfg.channel_feeds_enabled:
        raise Conflict("Watching video channels is turned off on this server.",
                       details={"reason": "channel_feeds_disabled"})  # fmt: skip
    channel_id = _channel_from_subject(subject)
    normalized = _filters(filters)
    if normalized.get("policy") in ("acquire", "replicate") and not user.has_permission(
        "acquisition.request"
    ):
        raise Forbidden("You need permission to request acquisitions to keep copies of new videos.")
    if normalized.get("policy") == "replicate" and not replication_available(db):
        raise ValidationFailed({"filters.policy": ["no Storage rule copies new videos to another location; choose "
                                                   "acquire or ask an administrator"]})  # fmt: skip
    artist_id = None
    if subject.get("artist_id"):
        try:
            wanted = uuid.UUID(str(subject["artist_id"]))
        except ValueError as exc:
            raise ValidationFailed({"subject.artist_id": ["an artist id"]}) from exc
        artist_id = db.scalar(select(Artist.id).where(Artist.id == wanted))  # the person's restrictions apply
        if artist_id is None:
            raise NotFound("Artist not found.")
    try:
        feed, _response = fetch_feed(channel_id)
    except (ChannelFeedError, outbound.UnsafeDestination) as exc:
        raise ValidationFailed({"subject": [f"Sonara couldn't read this channel's feed: {exc}"]}) from exc
    title = (feed.title if feed is not None else "") or channel_id
    return TargetDraft(kind="channel", name=title[:300], reference=ReferenceKey("youtube", "channel", channel_id),
                       filters=normalized, artist_id=artist_id, reference_name=title[:300],
                       reference_url=CHANNEL_URL.format(channel_id),
                       min_interval_minutes=cfg.feed_interval_minutes)  # fmt: skip


def _cached_entries(ref: ExternalCatalogReference) -> list[FeedEntry]:
    raw = (ref.details or {}).get("entries") or []
    return [e for e in (FeedEntry.from_cache(r) for r in raw if isinstance(r, dict)) if e is not None]


def check_channel(db: Session, ref: ExternalCatalogReference, targets: list[MonitoringTarget],
                  budget: RequestBudget) -> int:  # fmt: skip
    """Read the channel's feed (conditionally) once; classify, filter and record new videos; apply each owner's
    policy. Returns new matches."""
    cfg = base.settings(db)
    if not cfg.channel_feeds_enabled or not _CHANNEL_ID.fullmatch(ref.external_id):
        return 0
    if not budget.spend("youtube"):
        return 0  # the budget is spent: the reference stays due
    now = clock.now()
    ref.last_attempt_at = now
    try:
        feed, response = fetch_feed(ref.external_id, etag=ref.etag, last_modified=ref.last_modified)
    except ChannelFeedError as exc:
        if "slow down" in str(exc):
            with contextlib.suppress(NotSupported):
                usage.block(db, "youtube", now + timedelta(hours=1))
        raise
    if feed is not None:
        ids = "|".join(e.video_id for e in feed.entries)
        ref.content_hash = hashlib.sha256(ids.encode()).hexdigest()
        ref.etag = (response.headers.get("etag") or "")[:200] or None
        ref.last_modified = (response.headers.get("last-modified") or "")[:64] or None
        if feed.title:
            ref.name = feed.title[:500]
        ref.details = {
            **(ref.details or {}),
            "entries": [e.cached() for e in feed.entries],
            "feed": FEED_LABEL,
        }
        ref.fetched_at = now
    ref.url = CHANNEL_URL.format(ref.external_id)
    ref.checked_at = now
    ref.state, ref.last_error, ref.failures = "ok", None, 0
    ref.next_refresh_at = now + timedelta(minutes=cfg.feed_interval_minutes)
    entries = feed.entries if feed is not None else _cached_entries(ref)
    found = 0
    told: list[uuid.UUID] = []
    for target in targets:
        if target.state != "active" or target.kind != "channel":
            continue
        owner = db.get(User, target.user_id)
        if owner is None or not owner.is_active or not owner.has_permission("collections.use"):
            continue  # monitoring targets need Collections (5.8), as targets.deliver checks for the other kinds
        new = _check_target(db, ref, target, owner, entries, cap=cfg.max_discoveries_per_refresh)
        if new:
            found += new
            told.append(owner.id)
            target.last_matched_at = now
    if told:
        events.publish(db, told, "watch.discoveries_changed", {"count": found, "kinds": ["music_video"]})
    db.flush()
    return found


def _check_target(db: Session, ref: ExternalCatalogReference, target: MonitoringTarget, owner: User,
                  entries: list[FeedEntry], *, cap: int) -> int:  # fmt: skip
    """One person's target against the channel's latest uploads: new discoveries (newest first, at most ``cap``)."""
    filters = _filters_or_empty(target.filters)
    policy, kinds = _policy(db, owner, target=target, filters=filters)
    since = (target.created_at or clock.now()) - timedelta(days=BASELINE_DAYS)
    known = set(db.scalars(
        select(MusicVideo.source_ref).join(WatchVideoDiscovery, WatchVideoDiscovery.music_video_id == MusicVideo.id)
        .where(WatchVideoDiscovery.user_id == owner.id, MusicVideo.source_kind == "youtube",
               MusicVideo.source_ref.in_([e.video_id for e in entries] or [""]))))  # fmt: skip
    acquiring = Acquiring(ACQUIRE_PER_CHECK)
    _retry_deferred(db, owner, acquiring, target=target)
    new = 0
    for entry in sorted(entries, key=lambda e: e.published or datetime.min.replace(tzinfo=clock.now().tzinfo),
                        reverse=True):  # fmt: skip
        if new >= cap:
            break
        if entry.video_id in known or (entry.published is not None and entry.published < since):
            continue
        kind, excluded = classify(entry.title, duration=None, description=entry.description)
        if entry.short:
            excluded = "short"
        if not _passes(filters, entry.title, kind, excluded, None):
            continue
        video = _video(db, entry.video_id, title=entry.title, channel=ref.name, channel_id=ref.external_id,
                       kind=kind, duration_ms=None)  # fmt: skip
        artist_id = target.artist_id
        track_id = _associate(db, video, artist_id=artist_id)
        _record_change(
            db, video, kind=kind, artist_id=artist_id, track_id=track_id, channel_id=ref.external_id
        )
        if _deliver(db, owner, video, kind=kind, source="channel", policy=policy, kinds=kinds, target=target,
                    artist_id=artist_id, track_id=track_id, acquiring=acquiring) is not None:  # fmt: skip
            new += 1
    return new


def _filters_or_empty(raw: dict[str, Any] | None) -> dict[str, Any]:
    try:
        return _filters(raw)
    except ValidationFailed:
        return {}  # filters stored before a vocabulary change: the defaults


def _policy(db: Session, owner: User, *, target: MonitoringTarget | None = None,
            follow: FollowedArtist | None = None, filters: dict[str, Any] | None = None) -> tuple[str, list[str]]:  # fmt: skip
    """The policy and the kinds kept automatically for one person's target or followed artist."""
    filters = filters or {}
    policy = filters.get("policy")
    kinds = list(filters.get("kinds") or [])
    if policy is None or not kinds:
        try:
            resolved = profiles.resolve(
                db, owner, follow=follow, target=target, keys=["video_policy", "video_kinds"]
            )
        except NotSupported:
            resolved = {}
        if policy is None and "video_policy" in resolved:
            policy = resolved["video_policy"].value
        if not kinds and "video_kinds" in resolved and isinstance(resolved["video_kinds"].value, list):
            kinds = [str(k) for k in resolved["video_kinds"].value]
    if policy is None and target is not None:
        policy = {"auto": "acquire", "wishlist": "wishlist"}.get(target.acquisition_mode)
    if policy not in POLICIES:
        policy = "notify"
    return str(policy), [k for k in kinds if k in KINDS]


def _video(db: Session, video_id: str, *, title: str, channel: str | None, channel_id: str | None, kind: str | None,
           duration_ms: int | None) -> MusicVideo:  # fmt: skip
    from sonara.providers.acquisition.youtube import guess_artist_title
    from sonara.services.videos import service as video_service

    artist, _title = guess_artist_title(title, channel)
    official = kind == "official"
    return video_service.video_for(db, source_kind="youtube", source_ref=video_id, title=title, artist=artist,
                                   kind=kind or video_service.kind_from_title(title, official=official),
                                   official=official, channel=(channel or "")[:200] or None, channel_id=channel_id,
                                   duration_ms=duration_ms)  # fmt: skip


def _associate(db: Session, video: MusicVideo, *, artist_id: uuid.UUID | None) -> uuid.UUID | None:
    """Link a newly found video to the recording it is a video of, when one stands out (confirmed only when it is
    clearly the official video of a recording without one; otherwise suggested). Returns that recording."""
    from sonara.providers.acquisition.youtube import artist_channel, guess_artist_title
    from sonara.services.videos import service as video_service

    linked = db.scalar(select(TrackVideoLink.track_id).where(TrackVideoLink.video_id == video.id,
                                                             TrackVideoLink.status != "rejected").limit(1))  # fmt: skip
    if linked is not None:
        return linked
    artist_ids: list[uuid.UUID] = [artist_id] if artist_id else []
    if not artist_ids:
        names = [
            n for n in (guess_artist_title(video.title, video.channel)[0], artist_channel(video.channel)) if n
        ]
        for name in names:
            artist_ids += list(db.scalars(select(Artist.id).where(func.lower(Artist.name) == name.strip().lower())
                                          .limit(3)))  # fmt: skip
    best: tuple[float, Track, bool, str] | None = None
    for aid in dict.fromkeys(artist_ids):
        artist = db.get(Artist, aid)
        if artist is None:
            continue
        tracks = db.scalars(select(Track).join(TrackArtist, TrackArtist.track_id == Track.id)
                            .where(TrackArtist.artist_id == aid, TrackArtist.role == "primary",
                                   Track.available.is_(True)).limit(500))  # fmt: skip
        duration = int(video.duration_ms / 1000) if video.duration_ms else None
        for track in tracks:
            confidence, kind, official = video_service.score(track, [artist.name], video.title, video.channel,
                                                             duration)  # fmt: skip
            if confidence >= video_service.SUGGEST and (best is None or confidence > best[0]):
                best = (confidence, track, official, kind)
    if best is None:
        return None
    confidence, track, official, kind = best
    sure = (confidence >= video_service.AUTO_CONFIRM and official and kind == "official"
            and not video_service.has_video(db, track.id))  # fmt: skip
    video_service.link(
        db, track.id, video, status="confirmed" if sure else "suggested", confidence=confidence
    )
    return track.id


def _record_change(db: Session, video: MusicVideo, *, kind: str | None, artist_id: uuid.UUID | None,
                   track_id: uuid.UUID | None, channel_id: str | None) -> uuid.UUID | None:  # fmt: skip
    """The shared change event (once per video) and ``watch.music_video_discovered``."""
    event_id = changes.record(
        db, change_type="video", subject_kind="video", key=changes.dedupe_key("video", video.source_kind, video.source_ref),
        title=video.title, provider=video.source_kind, source_kind="channel" if channel_id else None,
        source_id=channel_id, artist_id=artist_id, track_id=track_id, music_video_id=video.id,
        details={"kind": kind, "channel": video.channel},
    )  # fmt: skip
    if event_id is not None:
        events.emit_system(db, "watch.music_video_discovered", {
            "change_event_id": event_id, "music_video_id": video.id, "artist_id": artist_id, "track_id": track_id,
            "kind": kind, "title": video.title, "provider": video.source_kind,
        })  # fmt: skip
    return event_id


# --- policies -------------------------------------------------------------------------------------------------------


class Acquiring:
    """Automatic copies left in one check (per target)."""

    def __init__(self, allowed: int) -> None:
        self.left = allowed
        self.deferred: str | None = None  # the first limit that made one wait


def _limit_problem(db: Session, owner: User) -> str | None:
    """Why one more automatic video copy has to wait now (video quota, Collections' video cap, the shared limiter)."""
    from sonara.services.collections import limits
    from sonara.services.collections import videos as collection_videos

    room = collection_videos.limits(db)
    if room["used_bytes"] >= room["quota_bytes"]:
        return "The video storage quota is used up."
    cap = room["collections_cap_bytes"]
    if cap is not None and room["downloaded_bytes"] >= cap:
        return "Downloaded music videos reached the limit an administrator set."
    video = limits.video_room(db)
    if video is not None and video.allowed <= 0:
        return video.message or "Music videos reached their storage limit."
    counted = limits.count_room(db, user_id=owner.id)
    if counted.allowed <= 0:
        return counted.message or "Automatic acquisition reached its limit."
    return None


def _acquire(
    db: Session, owner: User, video: MusicVideo, row: WatchVideoDiscovery, acquiring: Acquiring
) -> None:
    """An automatic, authorized local copy within the limits (or the discovery waits)."""
    from sonara.services.videos import service as video_service

    if not owner.has_permission("acquisition.request"):
        row.message = "Not downloaded: you need permission to request acquisitions."
        return
    if video.source_kind != "youtube":
        row.message = "Only YouTube videos can be downloaded."
        return
    if not video_service.settings(db).enabled:
        row.message = "Not downloaded: music videos are turned off on this server."
        return
    if acquiring.left <= 0:
        row.state, row.message = (
            "deferred",
            f"Waiting: at most {ACQUIRE_PER_CHECK} videos are downloaded per check.",
        )
        return
    problem = _limit_problem(db, owner)
    if problem is not None:
        row.state, row.message = "deferred", problem
        acquiring.deferred = acquiring.deferred or problem
        return
    origin: dict[str, object] = {"kind": "watch_video", "automatic": True, "music_video_id": str(video.id)}
    if row.target_id is not None:
        origin["target_id"] = str(row.target_id)
    try:
        with db.begin_nested():
            result = video_service.request_download(db, owner, video, automatic=True, origin=origin)
    except Conflict as exc:
        row.state, row.message = "deferred", exc.message[:500]
        acquiring.deferred = acquiring.deferred or exc.message
        return
    except (Forbidden, ValidationFailed) as exc:
        row.message = f"Not downloaded: {exc.message}"[:500]
        return
    acquiring.left -= 1
    job = result.job
    row.download_job_id = job.id
    row.state = "acquired" if job.state in ("completed", "skipped") and job.result_video_id else "acquiring"
    row.message = None
    if row.policy == "replicate" and not replication_available(db):
        row.message = "Kept here only: no Storage rule copies new videos to another location now."


def _deliver(db: Session, owner: User, video: MusicVideo, *, kind: str | None, source: str, policy: str,
             kinds: list[str], target: MonitoringTarget | None = None, artist_id: uuid.UUID | None = None,
             track_id: uuid.UUID | None = None, acquiring: Acquiring) -> WatchVideoDiscovery | None:  # fmt: skip
    """Record that a video reached a person and apply their policy. None when they already had it."""
    row_id = db.execute(
        insert(WatchVideoDiscovery).values(
            id=uuid.uuid4(), user_id=owner.id, music_video_id=video.id, target_id=target.id if target else None,
            artist_id=artist_id, track_id=track_id, kind=kind if kind in KINDS else None, policy=policy, state="new",
            source=source, discovered_at=clock.now(),
        ).on_conflict_do_nothing(index_elements=["user_id", "music_video_id"]).returning(WatchVideoDiscovery.id)
    ).scalar_one_or_none()  # fmt: skip
    if row_id is None:
        return None
    row = db.get(WatchVideoDiscovery, row_id)
    assert row is not None
    if policy == "notify":
        try:
            sent = notify.send(db, owner, "music_video", subject_key=item_key("video", video.id),
                               title=f"New music video: {video.title}"[:300], body=video.channel,
                               link="/watch/videos", data={"music_video_id": str(video.id)})  # fmt: skip
        except NotSupported:
            sent = None
        if sent is not None:
            row.state = "notified"
    elif policy == "external":
        row.state = "external"
    elif policy == "wishlist":
        row.state, row.message = "wishlisted", "Saved for later."
    elif policy in ("acquire", "replicate"):
        wanted = kinds or ["official"]
        if kind is None:
            row.message = "Not downloaded automatically: Sonara couldn't tell what kind of video this is."
        elif kind not in wanted:
            row.message = f"Not downloaded automatically: only {', '.join(wanted)} videos are."
        else:
            _acquire(db, owner, video, row, acquiring)
    db.flush()
    history.record(db, "video_discovered", user_id=owner.id, details={
        "music_video_id": str(video.id), "title": video.title, "kind": kind, "policy": policy, "state": row.state,
        "source": source, "target_id": str(target.id) if target else None,
    })  # fmt: skip
    if acquiring.deferred:
        _deferred_notice(db, owner, acquiring.deferred)
    return row


def _deferred_notice(db: Session, owner: User, message: str) -> None:
    with contextlib.suppress(NotSupported):
        notify.send(db, owner, "monitoring_problem", subject_key="videos-deferred",
                    variant=clock.today_utc().isoformat(), title="New music video downloads are waiting",
                    body=f"{message} Sonara tries again at a later check.", link="/watch/videos")  # fmt: skip


def _retry_deferred(db: Session, owner: User, acquiring: Acquiring, *, target: MonitoringTarget | None = None,
                    limit: int = ACQUIRE_PER_CHECK) -> None:  # fmt: skip
    """Waiting copies of this target (or of the person's followed artists) get another try."""
    stmt = select(WatchVideoDiscovery).where(WatchVideoDiscovery.user_id == owner.id,
                                             WatchVideoDiscovery.state == "deferred")  # fmt: skip
    stmt = (
        stmt.where(WatchVideoDiscovery.target_id == target.id)
        if target is not None
        else stmt.where(WatchVideoDiscovery.source == "artist")
    )
    for row in db.scalars(stmt.order_by(WatchVideoDiscovery.discovered_at).limit(limit)):
        video = db.get(MusicVideo, row.music_video_id)
        if video is None or acquiring.left <= 0:
            break
        _acquire(db, owner, video, row, acquiring)
        if row.state == "deferred":
            break  # still waiting: the rest waits too


# --- videos of monitored artists ------------------------------------------------------------------------------------


def _may_see_track(db: Session, user: User, track_id: uuid.UUID) -> bool:
    """Whether the person's content restrictions let them see the library track a video was matched to."""
    from sonara.services import restrictions

    if not restrictions.of(user).active:
        return True
    with restrictions.scoped(db, user):
        return db.scalar(select(Track.id).where(Track.id == track_id)) is not None


def discover_for_artists(db: Session, budget: RequestBudget, *, limit: int = 20) -> int:
    """Videos for monitored artists through the existing matching, bounded per run. Returns new videos."""
    from sonara.core.redis import get_redis
    from sonara.services import providers
    from sonara.services.videos import service as video_service

    if not video_service.settings(db).enabled or "youtube" in providers.disabled(db):
        return 0
    follows = list(db.scalars(select(FollowedArtist).where(
        FollowedArtist.monitor_videos.is_(True), FollowedArtist.monitoring != "disabled",
        FollowedArtist.monitoring_paused_at.is_(None), FollowedArtist.artist_id.is_not(None))))  # fmt: skip
    artist_ids = list({f.artist_id for f in follows if f.artist_id is not None})
    if not artist_ids:
        return 0
    candidates = db.scalars(
        select(Track).where(
            Track.available.is_(True),
            exists(select(TrackArtist.track_id).where(TrackArtist.track_id == Track.id,
                                                      TrackArtist.artist_id.in_(artist_ids))),
            ~exists(select(TrackVideoLink.video_id).where(TrackVideoLink.track_id == Track.id)),
        ).order_by(Track.added_at.desc()).limit(limit * 4)
    )  # fmt: skip
    redis = get_redis()
    checked = found = 0
    for track in list(candidates):
        if checked >= limit:
            break
        marker = MATCH_MARKER.format(track.id)
        try:
            if redis.exists(marker):
                continue
        except Exception:
            logger.debug("could not read a video lookup marker", exc_info=True)
        if not budget.spend("youtube"):
            break  # the budget is spent: the rest waits for the next pass
        if track.musicbrainz_recording_id is not None and not budget.spend("musicbrainz"):
            break
        try:
            redis.set(marker, "1", ex=int(MATCH_EVERY.total_seconds()))
        except Exception:
            logger.debug("could not remember a video lookup", exc_info=True)
        checked += 1
        before = set(db.scalars(select(TrackVideoLink.video_id).where(TrackVideoLink.track_id == track.id)))
        try:
            with db.begin_nested():
                links = video_service.match_track(db, track)
        except Exception:
            logger.info("video lookup failed", extra={"track_id": str(track.id)}, exc_info=True)
            continue
        track_artists = set(db.scalars(select(TrackArtist.artist_id).where(TrackArtist.track_id == track.id)))
        for link in links:
            if link.video_id in before or link.status == "rejected":
                continue
            before.add(link.video_id)
            video = db.get(MusicVideo, link.video_id)
            if video is None:
                continue
            found += 1
            kind = video.kind if video.kind in KINDS else None
            artist_id = next((a for a in artist_ids if a in track_artists), None)
            _record_change(db, video, kind=kind, artist_id=artist_id, track_id=track.id, channel_id=None)
            _excluded_kind, excluded = classify(
                video.title, duration=video.duration_ms / 1000 if video.duration_ms else None
            )
            told: list[uuid.UUID] = []
            for follow in follows:
                if follow.artist_id not in track_artists:
                    continue
                owner = db.get(User, follow.user_id)
                if (owner is None or not owner.is_active or excluded is not None
                        or not owner.has_permission("collections.use")
                        or not _may_see_track(db, owner, track.id)):  # fmt: skip
                    continue  # monitoring needs Collections; nobody hears of a track their restrictions hide
                policy, kinds = _policy(db, owner, follow=follow)
                if policy in ("acquire", "replicate") and link.status != "confirmed":
                    policy = "notify"  # only verified videos are copied automatically
                acquiring = Acquiring(ACQUIRE_PER_CHECK)
                if _deliver(db, owner, video, kind=kind, source="artist", policy=policy, kinds=kinds,
                            artist_id=follow.artist_id, track_id=track.id, acquiring=acquiring) is not None:  # fmt: skip
                    told.append(owner.id)
            if told:
                events.publish(db, told, "watch.discoveries_changed", {"count": 1, "kinds": ["music_video"]})
    db.flush()
    return found


# --- the person's videos --------------------------------------------------------------------------------------------


def _refresh(db: Session, rows: list[WatchVideoDiscovery]) -> None:
    """Reflect download outcomes on discoveries being acquired."""
    for row in rows:
        if row.state != "acquiring":
            continue
        job = db.get(DownloadJob, row.download_job_id) if row.download_job_id else None
        if job is None:
            row.state, row.message = "new", "The download was cleared."
        elif job.state in ("completed", "skipped") and job.result_video_id:
            row.state, row.message = "acquired", None
        elif job.state == "failed":
            row.state, row.message = "new", (job.message or "The download failed.")[:500]
        elif job.state == "cancelled":
            row.state, row.message = "new", "The download was cancelled."
    db.flush()


def _url(video: MusicVideo) -> str | None:
    if video.source_kind == "youtube":
        return f"https://www.youtube.com/watch?v={video.source_ref}"
    if video.source_kind == "vimeo":
        return f"https://vimeo.com/{video.source_ref}"
    if video.source_kind == "dailymotion":
        return f"https://www.dailymotion.com/video/{video.source_ref}"
    return None


def _actions(user: User, video: MusicVideo, row: WatchVideoDiscovery) -> list[str]:
    out = ["view_source"] if _url(video) else []
    if row.state not in ("wishlisted", "acquiring", "acquired"):
        out.append("wishlist")
    if (video.source_kind == "youtube" and row.state not in ("acquiring", "acquired")
            and user.has_permission("acquisition.request")):  # fmt: skip
        out.append("acquire")
    if user.has_permission("metadata.edit"):
        out += ["link", "unlink"]
    if row.state != "dismissed":
        out.append("dismiss")
    return out


def _views(db: Session, user: User, rows: list[tuple[WatchVideoDiscovery, MusicVideo]]) -> list[VideoView]:
    video_ids = [video.id for _row, video in rows]
    links: dict[uuid.UUID, dict[uuid.UUID, str]] = {}
    if video_ids:
        found = db.execute(select(TrackVideoLink.video_id, TrackVideoLink.track_id, TrackVideoLink.status).where(
            TrackVideoLink.video_id.in_(video_ids), TrackVideoLink.status != "rejected")).all()  # fmt: skip
        track_ids = {t for _v, t, _s in found}
        visible = set(db.scalars(select(Track.id).where(Track.id.in_(track_ids)))) if track_ids else set()
        for video_id, track_id, link_status in found:
            if track_id in visible:
                links.setdefault(video_id, {})[track_id] = link_status
    out = []
    for row, video in rows:
        linked = links.get(video.id, {})
        out.append(VideoView(
            id=video.id, title=video.title, channel=video.channel, kind=row.kind,
            duration=video.duration_ms / 1000 if video.duration_ms else None, discovered_at=row.discovered_at,
            artist_id=row.artist_id, track_ids=list(linked), policy=row.policy, state=row.state,
            source=video.source_kind, origin=row.source, target_id=row.target_id, message=row.message,
            url=_url(video), link_statuses={str(k): v for k, v in linked.items()}, actions=_actions(user, video, row),
        ))  # fmt: skip
    return out


def _visible_artist(db: Session, artist_id: uuid.UUID | None) -> bool:
    return artist_id is None or db.scalar(select(Artist.id).where(Artist.id == artist_id)) is not None


def list_videos(db: Session, user: User, *, kind: str | None = None, state: str | None = None,
                artist_id: uuid.UUID | None = None, limit: int = 50,
                cursor: str | None = None) -> Page[VideoView]:  # fmt: skip
    """``GET /watch/videos``: the person's discovered videos, newest discovery first. ``kind``: one of
    :data:`KINDS` or ``unclassified``; ``state``: one of the states or ``all`` (default: all but dismissed)."""
    if kind is not None and kind not in (*KINDS, "unclassified"):
        raise ValidationFailed({"kind": [f"one of {', '.join(KINDS)} or unclassified"]})
    if state is not None and state not in (*STATES, "all", "open"):
        raise ValidationFailed({"state": [f"one of {', '.join(STATES)}, open or all"]})
    stmt = (select(WatchVideoDiscovery, MusicVideo)
            .join(MusicVideo, MusicVideo.id == WatchVideoDiscovery.music_video_id)
            .where(WatchVideoDiscovery.user_id == user.id))  # fmt: skip
    if kind == "unclassified":
        stmt = stmt.where(WatchVideoDiscovery.kind.is_(None))
    elif kind is not None:
        stmt = stmt.where(WatchVideoDiscovery.kind == kind)
    if state == "open":
        stmt = stmt.where(WatchVideoDiscovery.state.in_(OPEN_STATES))
    elif state is not None and state != "all":
        stmt = stmt.where(WatchVideoDiscovery.state == state)
    elif state is None:
        stmt = stmt.where(WatchVideoDiscovery.state != "dismissed")
    if artist_id is not None:
        if not _visible_artist(db, artist_id):
            raise NotFound("Artist not found.")
        stmt = stmt.where(WatchVideoDiscovery.artist_id == artist_id)
    if cursor:
        at, raw_id = decode_cursor(cursor, 2)
        try:
            moment, after = datetime.fromisoformat(str(at)), uuid.UUID(str(raw_id))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["invalid cursor"]}) from exc
        stmt = stmt.where(or_(WatchVideoDiscovery.discovered_at < moment,
                              and_(WatchVideoDiscovery.discovered_at == moment, WatchVideoDiscovery.id < after)))  # fmt: skip
    found = db.execute(stmt.order_by(WatchVideoDiscovery.discovered_at.desc(), WatchVideoDiscovery.id.desc())
                       .limit(limit + 1)).all()  # fmt: skip
    more = len(found) > limit
    rows = [(row, video) for row, video in found[:limit]]
    _refresh(db, [row for row, _video in rows])
    hidden = {row.artist_id for row, _video in rows if row.artist_id is not None and row.source == "artist"}
    allowed = set(db.scalars(select(Artist.id).where(Artist.id.in_(hidden)))) if hidden else set()
    shown = [(row, video) for row, video in rows if row.source != "artist" or row.artist_id in allowed
             or row.artist_id is None]  # fmt: skip
    next_cursor = (encode_cursor([found[limit - 1][0].discovered_at.isoformat(), str(found[limit - 1][0].id)])
                   if more else None)  # fmt: skip
    return Page(_views(db, user, shown), next_cursor)


def _own(db: Session, user: User, video_id: uuid.UUID) -> tuple[WatchVideoDiscovery, MusicVideo]:
    row = db.scalar(select(WatchVideoDiscovery).where(WatchVideoDiscovery.user_id == user.id,
                                                      WatchVideoDiscovery.music_video_id == video_id))  # fmt: skip
    video = db.get(MusicVideo, video_id) if row is not None else None
    if row is None or video is None or not (row.source != "artist" or _visible_artist(db, row.artist_id)):
        raise NotFound("Video not found.")
    return row, video


def _track_param(
    db: Session, row: WatchVideoDiscovery, params: dict[str, Any], *, required: bool
) -> uuid.UUID:
    raw = params.get("track_id") or (None if required else row.track_id)
    if raw is None:
        raise ValidationFailed({"params.track_id": ["the recording to link"]})
    try:
        wanted = uuid.UUID(str(raw))
    except ValueError as exc:
        raise ValidationFailed({"params.track_id": ["a recording id"]}) from exc
    track_id = db.scalar(select(Track.id).where(Track.id == wanted))  # the person's restrictions apply
    if track_id is None:
        raise NotFound("Track not found.")
    return track_id


def act(db: Session, user: User, video_id: uuid.UUID, action: VideoAction,
        params: dict[str, Any] | None = None) -> VideoView:  # fmt: skip
    """``POST /watch/videos/{id}/action``: link to a recording, wishlist, acquire (``acquisition.manage`` or
    ``downloads.create`` per the existing video rules) or dismiss."""
    from sonara.services.videos import service as video_service

    params = dict(params or {})
    row, video = _own(db, user, video_id)
    now = clock.now()
    if action in ("link", "unlink"):
        if not user.has_permission("metadata.edit"):
            raise Forbidden("You need permission to edit metadata to link videos to recordings.")
        track_id = _track_param(db, row, params, required=action == "link")
        if action == "link":
            video_service.link(db, track_id, video, status="confirmed", confidence=1.0, actor=user)
            row.track_id = track_id
        else:
            video_service.unlink(db, track_id, video.id)
            if row.track_id == track_id:
                row.track_id = None
    elif action == "wishlist":
        if row.state in ("acquiring", "acquired"):
            raise Conflict("This video is already being kept.")
        row.state, row.message = "wishlisted", "Saved for later."
    elif action == "acquire":
        if not user.has_permission("acquisition.request"):
            raise Forbidden("You need permission to request acquisitions to keep a copy of a video.")
        if row.state in ("acquiring", "acquired"):
            raise Conflict("This video is already being kept.")
        from sonara.services.collections import videos as collection_videos

        room = collection_videos.limits(db)
        if room["used_bytes"] >= room["quota_bytes"]:
            raise Conflict("The video storage quota is used up.", details={"reason": "video_limit_reached",
                                                                           "limit": "videos.quota_gb"})  # fmt: skip
        result = video_service.request_download(db, user, video)
        row.download_job_id = result.job.id
        row.state = "acquired" if result.job.state in ("completed", "skipped") and result.job.result_video_id \
            else "acquiring"  # fmt: skip
        row.message = None
    elif action == "dismiss":
        row.state, row.message = "dismissed", None
    else:
        raise ValidationFailed({"action": ["link, unlink, wishlist, acquire or dismiss"]})
    row.decided_at = now
    db.flush()
    return _views(db, user, [(row, video)])[0]


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``videos`` (kind ``music_video``, key ``video:<id>``)."""
    stmt = (select(WatchVideoDiscovery, MusicVideo)
            .join(MusicVideo, MusicVideo.id == WatchVideoDiscovery.music_video_id)
            .where(WatchVideoDiscovery.user_id == user.id, WatchVideoDiscovery.state.in_(OPEN_STATES)))  # fmt: skip
    if since is not None:
        stmt = stmt.where(WatchVideoDiscovery.discovered_at > since)
    found = db.execute(stmt.order_by(WatchVideoDiscovery.discovered_at.desc()).limit(limit)).all()
    artist_ids = {row.artist_id for row, _video in found if row.artist_id is not None}
    names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(artist_ids))).all()) if artist_ids \
        else {}  # fmt: skip
    out = []
    for row, video in found:
        if row.source == "artist" and row.artist_id is not None and row.artist_id not in names:
            continue  # an artist the person may not see
        if row.source == "channel":
            reason = InboxReason(
                "watches_channel", f"From {video.channel or 'a channel'}, a channel you watch."
            )
        else:
            name = names.get(row.artist_id) if row.artist_id is not None else None
            reason = InboxReason(
                "follows_artist", f"A video of {name or 'an artist'}, an artist you monitor."
            )
        actions = [
            a for a in _actions(user, video, row) if a in ("view_source", "wishlist", "acquire", "dismiss")
        ]
        out.append(InboxItem(
            item_key=item_key("video", video.id), kind="music_video", title=video.title, subtitle=video.channel,
            source="videos", observed_at=row.discovered_at, reasons=[reason], actions=[*actions, "snooze"],
            artist_id=row.artist_id, track_id=row.track_id, music_video_id=video.id, target_id=row.target_id,
            details={"kind": row.kind, "policy": row.policy, "state": row.state, "channel": video.channel,
                     "dated_by": "discovery"},
        ))  # fmt: skip
    return out


__all__ = ["EXCLUDED", "KINDS", "POLICIES", "VideoView", "act", "check_channel", "classify", "discover_for_artists",
           "inbox_items", "list_videos", "prepare_channel"]  # fmt: skip
