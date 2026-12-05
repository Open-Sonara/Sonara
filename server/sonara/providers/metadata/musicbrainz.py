"""MusicBrainz Web Service v2 (JSON) and Cover Art Archive client.

MusicBrainz asks clients to identify themselves with a descriptive User-Agent and to send at most one
request per second; it answers 503 otherwise. Requests are throttled across all workers through Redis,
retried on 503/429/5xx honoring ``Retry-After``, and successful lookups are cached in Redis for a day.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from sonara import __version__
from sonara.core.redis import get_redis

logger = logging.getLogger(__name__)

API = "https://musicbrainz.org/ws/2"
CAA = "https://coverartarchive.org"
PROJECT_URL = "https://github.com/Open-Sonara/Sonara"
MIN_INTERVAL_MS = 1100  # a little over MusicBrainz's 1 request/second
CACHE_TTL_S = 86400
MAX_IMAGE_BYTES = 20 * 1024 * 1024
_THROTTLE_KEY = "mb:throttle"
_BACKGROUND_KEY = "mb:throttle:background"
CATALOG_PAGE = 100  # MusicBrainz's largest browse page
_LUCENE_SPECIAL = set('+-&|!(){}[]^"~*?:\\/')

# Tests replace this with httpx.MockTransport.
transport: httpx.BaseTransport | None = None


class MusicBrainzError(Exception):
    """A request failed for a reason worth recording (bad response, unreachable service…)."""


class Unavailable(MusicBrainzError):
    """MusicBrainz or the Cover Art Archive is busy or unreachable; try again later."""


def user_agent(contact: str | None = None) -> str:
    return f"Sonara/{__version__} ( {contact or PROJECT_URL} )"


def _background_slot() -> None:
    """Catalog work (Sonara Collections) ranks below interactive lookups: it waits for a second, longer slot as well,
    so at most every other MusicBrainz request of the server is a catalog request."""
    if MIN_INTERVAL_MS <= 0:
        return
    client = get_redis()
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            if client.set(_BACKGROUND_KEY, "1", nx=True, px=2 * MIN_INTERVAL_MS):
                return
        except Exception:  # Redis down: the shared throttle still applies
            return
        time.sleep(0.2)
    raise Unavailable("timed out waiting for a MusicBrainz request slot for catalog work")


def _throttle() -> None:
    if MIN_INTERVAL_MS <= 0:
        return
    client = get_redis()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if client.set(_THROTTLE_KEY, "1", nx=True, px=MIN_INTERVAL_MS):
                return
        except Exception:  # Redis down: fall back to a local pause
            time.sleep(MIN_INTERVAL_MS / 1000)
            return
        time.sleep(0.1)
    raise Unavailable("timed out waiting for a MusicBrainz request slot")


def _client(contact: str | None) -> httpx.Client:
    return httpx.Client(
        transport=transport,
        timeout=httpx.Timeout(20.0, connect=10.0),
        headers={"User-Agent": user_agent(contact), "Accept": "application/json"},
        follow_redirects=True,
    )


def _cache_get(key: str) -> Any | None:
    try:
        raw = get_redis().get(key)
    except Exception:
        return None
    return json.loads(raw) if raw else None


def _cache_put(key: str, value: Any) -> None:
    try:
        get_redis().set(key, json.dumps(value), ex=CACHE_TTL_S)
    except Exception:
        logger.debug("musicbrainz cache write failed", exc_info=True)


def get_json(path: str, params: dict[str, str], *, contact: str | None = None, cache: bool = True,
             background: bool = False) -> Any | None:  # fmt: skip
    """GET a ws/2 resource as JSON. Returns None for 404 (unknown id). ``background``: catalog work, which yields
    every other request slot to interactive lookups (see :func:`_background_slot`)."""
    query = {**params, "fmt": "json"}
    key = "mb:cache:" + path + "?" + "&".join(f"{k}={query[k]}" for k in sorted(query))
    if cache and (hit := _cache_get(key)) is not None:
        return hit
    delay = 1.0
    with _client(contact) as http:
        for attempt in range(4):
            if background:
                _background_slot()
            _throttle()
            try:
                response = http.get(f"{API}/{path}", params=query)
            except httpx.HTTPError as exc:
                if attempt == 3:
                    raise Unavailable(f"MusicBrainz is unreachable ({type(exc).__name__})") from exc
                time.sleep(delay)
                delay *= 2
                continue
            if response.status_code == 404:
                return None
            if response.status_code in (429, 500, 502, 503, 504):
                if attempt == 3:
                    raise Unavailable(f"MusicBrainz is busy (HTTP {response.status_code}); will retry later")
                retry_after = response.headers.get("Retry-After", "")
                time.sleep(min(float(retry_after), 30.0) if retry_after.isdigit() else delay)
                delay *= 2
                continue
            if response.status_code >= 400:
                raise MusicBrainzError(f"MusicBrainz rejected the request (HTTP {response.status_code})")
            try:
                data = response.json()
            except ValueError as exc:
                raise MusicBrainzError("MusicBrainz returned an unreadable response") from exc
            if cache:
                _cache_put(key, data)
            return data
    return None  # pragma: no cover


# --- parsed shapes --------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Credit:
    name: str
    artist_id: str | None
    joinphrase: str = ""


@dataclass(slots=True)
class ReleaseRef:
    id: str
    title: str
    status: str | None
    date: str | None
    country: str | None
    release_group_id: str | None
    primary_type: str | None
    secondary_types: list[str]
    credits: list[Credit]
    track_count: int | None
    disc_number: int | None
    disc_count: int | None
    track_number: int | None


@dataclass(slots=True)
class Recording:
    id: str
    title: str
    length_ms: int | None
    credits: list[Credit]
    isrcs: list[str]
    genres: list[tuple[str, int]]
    tags: list[tuple[str, int]]
    first_release_date: str | None
    releases: list[ReleaseRef] = field(default_factory=list)
    score: int | None = None

    @property
    def artists(self) -> list[str]:
        return [c.name for c in self.credits]


@dataclass(slots=True)
class ReleaseInfo:
    id: str
    title: str
    date: str | None
    status: str | None
    labels: list[str]
    release_group_id: str | None
    primary_type: str | None
    secondary_types: list[str]
    first_release_date: str | None
    language: str | None
    script: str | None
    has_front_cover: bool | None
    credits: list[Credit]
    genres: list[tuple[str, int]]


def _credits(items: Any) -> list[Credit]:
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        artist = item.get("artist") or {}
        name = item.get("name") or artist.get("name")
        if name:
            out.append(Credit(str(name), artist.get("id"), str(item.get("joinphrase") or "")))
    return out


def _counted(items: Any) -> list[tuple[str, int]]:
    out = []
    for item in items or []:
        if isinstance(item, dict) and item.get("name"):
            out.append((str(item["name"]), int(item.get("count") or 0)))
    return sorted(out, key=lambda x: -x[1])


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and str(value).strip() != "" else None
    except (TypeError, ValueError):
        return None


def _release_ref(obj: dict[str, Any], recording_id: str | None) -> ReleaseRef:
    group = obj.get("release-group") or {}
    media = obj.get("media") or []
    disc_number = track_number = None
    for medium in media:
        tracks = medium.get("tracks", medium.get("track")) or []
        for track in tracks:
            recording = track.get("recording") or {}
            if recording_id is None or recording.get("id") in (None, recording_id):
                disc_number = _int(medium.get("position"))
                track_number = _int(track.get("position")) or _int(track.get("number"))
                break
        if track_number is not None:
            break
    return ReleaseRef(
        id=str(obj.get("id")),
        title=str(obj.get("title") or ""),
        status=obj.get("status"),
        date=obj.get("date") or None,
        country=obj.get("country"),
        release_group_id=group.get("id"),
        primary_type=group.get("primary-type"),
        secondary_types=list(group.get("secondary-types") or []),
        credits=_credits(obj.get("artist-credit")),
        track_count=_int(obj.get("track-count")),
        disc_number=disc_number,
        disc_count=len(media) or None,
        track_number=track_number,
    )


def parse_recording(obj: dict[str, Any]) -> Recording:
    recording_id = str(obj.get("id"))
    return Recording(
        id=recording_id,
        title=str(obj.get("title") or ""),
        length_ms=_int(obj.get("length")),
        credits=_credits(obj.get("artist-credit")),
        isrcs=[str(i) for i in obj.get("isrcs") or []],
        genres=_counted(obj.get("genres")),
        tags=_counted(obj.get("tags")),
        first_release_date=obj.get("first-release-date") or None,
        releases=[_release_ref(r, recording_id) for r in obj.get("releases") or [] if isinstance(r, dict)],
        score=_int(obj.get("score")),
    )


def parse_release(obj: dict[str, Any]) -> ReleaseInfo:
    group = obj.get("release-group") or {}
    text = obj.get("text-representation") or {}
    cover = obj.get("cover-art-archive") or {}
    labels = []
    for info in obj.get("label-info") or []:
        label = (info or {}).get("label") or {}
        if label.get("name") and label["name"] not in labels:
            labels.append(str(label["name"]))
    return ReleaseInfo(
        id=str(obj.get("id")),
        title=str(obj.get("title") or ""),
        date=obj.get("date") or None,
        status=obj.get("status"),
        labels=labels,
        release_group_id=group.get("id"),
        primary_type=group.get("primary-type"),
        secondary_types=list(group.get("secondary-types") or []),
        first_release_date=group.get("first-release-date") or None,
        language=text.get("language"),
        script=text.get("script"),
        has_front_cover=cover.get("front") if isinstance(cover.get("front"), bool) else None,
        credits=_credits(obj.get("artist-credit")),
        genres=_counted(obj.get("genres")) or _counted(group.get("genres")),
    )


_EVENT_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_REGION = re.compile(r"^(?:[A-Z]{2}|XW|XE)$")


def label_info(obj: dict[str, Any]) -> tuple[str | None, str | None]:
    """A release's first label and catalog number (``label-info``, present with ``inc=labels``); a "[no label]"
    entry gives no label. Plain strings, cut to the stored lengths."""
    label: str | None = None
    number: str | None = None
    for info in obj.get("label-info") or []:
        if not isinstance(info, dict):
            continue
        name = str(((info.get("label") or {}).get("name")) or "").strip()
        if name and name.lower() != "[no label]" and label is None:
            label = name[:300]
        catalog = str(info.get("catalog-number") or "").strip()
        if catalog and catalog.lower() != "[none]" and number is None:
            number = catalog[:100]
    return label, number


def release_events(obj: dict[str, Any]) -> list[tuple[str, str | None]]:
    """A release's release events as (region, date) pairs: the area's ISO 3166-1 code (MusicBrainz's XW for
    worldwide, XE for Europe), the date as given (YYYY, YYYY-MM or YYYY-MM-DD) or None. Events without a coded
    area are left out (an unknown region stays unknown)."""
    out: list[tuple[str, str | None]] = []
    for event in obj.get("release-events") or []:
        if not isinstance(event, dict):
            continue
        area = event.get("area") or {}
        codes = area.get("iso-3166-1-codes") if isinstance(area, dict) else None
        when = str(event.get("date") or "").strip()
        for code in codes or []:
            region = str(code or "").strip().upper()
            if _REGION.fullmatch(region) and all(r != region for r, _ in out):
                out.append((region, when if _EVENT_DATE.fullmatch(when) else None))
    return out[:300]


def genre_names(obj: dict[str, Any]) -> list[str]:
    """Genre names of an object fetched with ``inc=genres`` (lower case, most voted first), empty otherwise."""
    return [name.lower()[:64] for name, _ in _counted(obj.get("genres"))][:10]


# --- requests -------------------------------------------------------------------------------------------------

RECORDING_INC = "artists+releases+release-groups+media+isrcs+genres+tags"


def _lucene(value: str) -> str:
    escaped = "".join(f"\\{ch}" if ch in _LUCENE_SPECIAL else ch for ch in value)
    return f'"{escaped}"'


def search_recordings(
    title: str, artist: str | None, *, limit: int = 10, contact: str | None = None
) -> list[Recording]:
    query = f"recording:{_lucene(title)}"
    if artist:
        query += f" AND artist:{_lucene(artist)}"
    data = get_json("recording", {"query": query, "limit": str(limit)}, contact=contact)
    return [parse_recording(r) for r in (data or {}).get("recordings") or [] if isinstance(r, dict)]


def lookup_recording(recording_id: str, *, contact: str | None = None) -> Recording | None:
    data = get_json(f"recording/{recording_id}", {"inc": RECORDING_INC}, contact=contact)
    return parse_recording(data) if isinstance(data, dict) else None


_YOUTUBE_ID = re.compile(
    r"(?:youtube\.com/watch\?(?:.*&)?v=|youtu\.be/|youtube\.com/embed/)([A-Za-z0-9_-]{11})"
)


def youtube_videos(recording_id: str, *, contact: str | None = None, limit: int = 5) -> list[str]:
    """YouTube videos MusicBrainz links to a recording: its own URL relationships, and those of the recordings
    related to it as its ``music video``."""
    data = get_json(f"recording/{recording_id}", {"inc": "url-rels+recording-rels"}, contact=contact)
    if not isinstance(data, dict):
        return []
    found: list[str] = []

    def collect(obj: dict[str, Any]) -> None:
        for rel in obj.get("relations") or []:
            resource = str((rel.get("url") or {}).get("resource") or "")
            m = _YOUTUBE_ID.search(resource)
            if m and m[1] not in found:
                found.append(m[1])

    collect(data)
    for rel in data.get("relations") or []:
        other = rel.get("recording") or {}
        if rel.get("type") == "music video" and other.get("id") and len(found) < limit:
            linked = get_json(f"recording/{other['id']}", {"inc": "url-rels"}, contact=contact)
            if isinstance(linked, dict):
                collect(linked)
    return found[:limit]


def lookup_isrc(isrc: str, *, contact: str | None = None) -> list[Recording]:
    data = get_json(f"isrc/{isrc}", {"inc": "artists+releases+release-groups+media"}, contact=contact)
    return [parse_recording(r) for r in (data or {}).get("recordings") or [] if isinstance(r, dict)]


def lookup_release(release_id: str, *, contact: str | None = None) -> ReleaseInfo | None:
    data = get_json(
        f"release/{release_id}", {"inc": "labels+release-groups+artist-credits+genres"}, contact=contact
    )
    return parse_release(data) if isinstance(data, dict) else None


def front_cover(
    release_id: str, release_group_id: str | None = None, *, contact: str | None = None
) -> bytes | None:
    """The front cover (500 px) of a release, falling back to its release group. None when there is none."""
    candidates = [f"{CAA}/release/{release_id}/front-500"]
    if release_group_id:
        candidates.append(f"{CAA}/release-group/{release_group_id}/front-500")
    with _client(contact) as http:
        for url in candidates:
            try:
                with http.stream("GET", url) as response:
                    if response.status_code == 404:
                        continue
                    if response.status_code in (429, 500, 502, 503, 504):
                        raise Unavailable(f"the Cover Art Archive is busy (HTTP {response.status_code})")
                    if response.status_code >= 400:
                        continue
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_IMAGE_BYTES:
                            raise MusicBrainzError("cover image is too large")
                    return bytes(data)
            except httpx.HTTPError as exc:
                raise Unavailable(f"the Cover Art Archive is unreachable ({type(exc).__name__})") from exc
    return None


# --- catalog work (Sonara Collections, Phase 35) ----------------------------------------------------------------
# Browse and lookup calls for discographies, editions and tracklists. Callers store the answers in the database
# (release groups, editions, tracklists), so these skip the Redis cache and run as background requests.

# Our release-type words -> MusicBrainz's ``type`` filter values (primary and secondary types)
_MB_TYPES = {"album": "album", "single": "single", "ep": "ep", "broadcast": "broadcast", "other": "other",
             "live": "live", "compilation": "compilation", "soundtrack": "soundtrack", "remix": "remix",
             "dj_mix": "dj-mix", "mixtape": "mixtape/street", "demo": "demo", "spokenword": "spokenword",
             "interview": "interview", "audiobook": "audiobook", "audio_drama": "audio drama",
             "field_recording": "field recording"}  # fmt: skip


def int_or_none(value: Any) -> int | None:
    return _int(value)


def credit_text(items: Any) -> str:
    """An artist credit as printed ("A feat. B")."""
    return "".join(f"{c.name}{c.joinphrase}" for c in _credits(items)).strip()


def type_word(value: Any) -> str:
    """A MusicBrainz type ("DJ-mix", "Mixtape/Street", "Audio drama") as a lower-case word with underscores."""
    text = str(value or "").strip().lower()
    if text == "mixtape/street":
        return "mixtape"
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")[:24]


def browse_release_groups(artist_mbid: str, *, release_types: list[str] | None = None, offset: int = 0,
                          limit: int = CATALOG_PAGE, contact: str | None = None) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
    """One page of an artist's release groups (raw MusicBrainz objects) and the total count. One request."""
    params = {"artist": artist_mbid, "limit": str(max(1, min(limit, CATALOG_PAGE))), "offset": str(max(0, offset)),
              "inc": "artist-credits+genres"}  # fmt: skip
    types = [_MB_TYPES[t] for t in release_types or () if t in _MB_TYPES]
    if types:
        params["type"] = "|".join(dict.fromkeys(types))
    data = get_json("release-group", params, contact=contact, cache=False, background=True)
    if not isinstance(data, dict):
        return [], 0
    items = [g for g in data.get("release-groups") or [] if isinstance(g, dict) and g.get("id")]
    return items, _int(data.get("release-group-count")) or len(items)


def browse_releases(release_group_id: str, *, offset: int = 0, limit: int = CATALOG_PAGE,
                    contact: str | None = None) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
    """One page of a release group's releases (editions, with media and the group) and the total count. One
    request; None-like ``([], 0)`` when the group doesn't exist."""
    params = {"release-group": release_group_id, "limit": str(max(1, min(limit, CATALOG_PAGE))),
              "offset": str(max(0, offset)), "inc": "media+release-groups+artist-credits+labels"}  # fmt: skip
    data = get_json("release", params, contact=contact, cache=False, background=True)
    if not isinstance(data, dict):
        return [], 0
    items = [r for r in data.get("releases") or [] if isinstance(r, dict) and r.get("id")]
    return items, _int(data.get("release-count")) or len(items)


def lookup_release_group(release_group_id: str, *, contact: str | None = None) -> dict[str, Any] | None:
    """A release group (raw), for groups that have no release yet (announced). One request."""
    data = get_json(f"release-group/{release_group_id}", {"inc": "artist-credits+genres"}, contact=contact,
                    cache=False, background=True)  # fmt: skip
    return data if isinstance(data, dict) else None


def lookup_release_tracklist(release_id: str, *, contact: str | None = None) -> dict[str, Any] | None:
    """A release with its whole tracklist: media with their positions, tracks with positions and release-track
    ids, recordings with ISRCs and artist credits, the release group. One request; None for an unknown id."""
    data = get_json(f"release/{release_id}", {"inc": "recordings+isrcs+media+artist-credits+release-groups+labels"},
                    contact=contact, cache=False, background=True)  # fmt: skip
    return data if isinstance(data, dict) else None


# --- Sonara Watch (Phase 37, WS): labels, discovery searches and an artist's credits --------------------------------
# Watch's monitoring targets (services/watch/labels.py, searches.py, collaborations.py) call these inside the
# monitoring pass, which budgets every request; answers are stored, so they skip the Redis cache and run as background
# requests like the rest of the catalog work. Searches are documented Lucene searches with page caps: nothing here
# walks a whole catalog.

SEARCH_RESULTS = {"label": "labels", "release": "releases", "release-group": "release-groups",
                  "recording": "recordings"}  # fmt: skip


def lucene(value: str) -> str:
    """``value`` as one quoted Lucene term (special characters escaped)."""
    return _lucene(value)


def search_entities(entity: str, query: str, *, limit: int = 25, offset: int = 0,
                    contact: str | None = None) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
    """One page of a search (``entity``: label, release, release-group or recording) and the total count. One
    request."""
    if entity not in SEARCH_RESULTS:
        raise ValueError(f"unsupported search entity {entity}")
    params = {"query": query, "limit": str(max(1, min(limit, CATALOG_PAGE))), "offset": str(max(0, offset))}
    data = get_json(entity, params, contact=contact, cache=False, background=True)
    if not isinstance(data, dict):
        return [], 0
    items = [x for x in data.get(SEARCH_RESULTS[entity]) or [] if isinstance(x, dict) and x.get("id")]
    return items, _int(data.get("count")) or len(items)


def lookup_label(label_id: str, *, contact: str | None = None) -> dict[str, Any] | None:
    """A label (raw: name, country, type, disambiguation). One request; None for an unknown id."""
    data = get_json(f"label/{label_id}", {}, contact=contact, cache=False, background=True)
    return data if isinstance(data, dict) else None


def artist_relations(artist_id: str, *, contact: str | None = None) -> dict[str, Any] | None:
    """An artist with its relationships to recordings, releases, release groups and works (producer, remixer,
    composer, vocals …). One request; None for an unknown id."""
    data = get_json(f"artist/{artist_id}", {"inc": "recording-rels+release-rels+release-group-rels+work-rels"},
                    contact=contact, cache=False, background=True)  # fmt: skip
    return data if isinstance(data, dict) else None


def browse_track_artist_releases(artist_id: str, *, offset: int = 0, limit: int = CATALOG_PAGE,
                                 contact: str | None = None) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
    """One page of the releases an artist appears on as a track artist (their own and other people's, with the
    release group and the release's artist credit) and the total count. One request."""
    params = {"track_artist": artist_id, "limit": str(max(1, min(limit, CATALOG_PAGE))),
              "offset": str(max(0, offset)), "inc": "release-groups+artist-credits"}  # fmt: skip
    data = get_json("release", params, contact=contact, cache=False, background=True)
    if not isinstance(data, dict):
        return [], 0
    items = [r for r in data.get("releases") or [] if isinstance(r, dict) and r.get("id")]
    return items, _int(data.get("release-count")) or len(items)
