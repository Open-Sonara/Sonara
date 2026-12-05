"""ListenBrainz's fresh releases (Phase 37, Sonara Watch's batched detection; decisions 3).

``GET https://api.listenbrainz.org/1/explore/fresh-releases/`` lists releases dated within ``days`` (1-90) before
and after a day (default today), built from MusicBrainz data: each entry names its release group, release and
artist MBIDs, its title and date. The endpoint is public: it needs no token (verified against the ListenBrainz API
documentation and its source, ``listenbrainz/webserver/views/explore_api.py``: rate limited per IP and publicly
cached, no authorization), so one request a day can mark the monitored artists who have something new instead of
walking every discography.

Only what Watch uses is read; titles are plain text. The history import keeps using ``others.ListenBrainz``.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from sonara.core.text import plain_text
from sonara.providers.catalog import http
from sonara.providers.catalog.base import ProviderError

PROVIDER = "listenbrainz"
URL = "https://api.listenbrainz.org/1/explore/fresh-releases/"
MAX_DAYS = 90
INTERVAL_MS = 1000
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(slots=True, frozen=True)
class FreshEntry:
    release_group_mbid: uuid.UUID | None
    release_mbid: uuid.UUID | None
    artist_mbids: tuple[uuid.UUID, ...]
    title: str
    release_date: str | None
    primary_type: str | None


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def parse(data: Any) -> list[FreshEntry]:
    """The entries of a fresh-releases answer (entries without an artist MBID are left out)."""
    payload = data.get("payload") if isinstance(data, dict) else None
    releases = payload.get("releases") if isinstance(payload, dict) else None
    if not isinstance(releases, list):
        raise ProviderError("ListenBrainz returned an unexpected answer")
    out: list[FreshEntry] = []
    for item in releases:
        if not isinstance(item, dict):
            continue
        artists = tuple(
            a for a in (_uuid(v) for v in item.get("artist_mbids") or [] if isinstance(v, str)) if a
        )
        if not artists:
            continue
        when = item.get("release_date")
        out.append(FreshEntry(
            release_group_mbid=_uuid(item.get("release_group_mbid")), release_mbid=_uuid(item.get("release_mbid")),
            artist_mbids=artists, title=plain_text(item.get("release_name"), 500),
            release_date=when if isinstance(when, str) and _DAY.fullmatch(when) else None,
            primary_type=plain_text(item.get("release_group_primary_type"), 40) or None))  # fmt: skip
    return out


def fresh_releases(*, days: int, around: date | None = None) -> list[FreshEntry]:
    """Releases dated within ``days`` (1-90) before and after ``around`` (today), past and future. One request."""
    params: dict[str, Any] = {"days": max(1, min(int(days), MAX_DAYS)), "past": "true", "future": "true",
                              "sort": "release_date"}  # fmt: skip
    if around is not None:
        params["release_date"] = around.isoformat()
    return parse(http.get_json(PROVIDER, URL, params, interval_ms=INTERVAL_MS))


__all__ = ["MAX_DAYS", "PROVIDER", "URL", "FreshEntry", "fresh_releases", "parse"]
