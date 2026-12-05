"""Music services added by modules: the standard provider interface, answered by a module over HTTP.

A module whose manifest has a ``provider`` section (and a provider capability) appears with the other music
services: in Settings → Integrations, in universal link import (its ``url_patterns``), and wherever catalog search
or recommendations are used. Each operation is ``POST /sonara/v1/provider/<operation>`` on the module; answers
are checked field by field and anything malformed is dropped. A module that is down or slow raises
``Unavailable`` like any other service — it never breaks the page that asked.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from sonara.providers.catalog.base import (
    Capability,
    ExternalCollection,
    ExternalTrack,
    NotFoundError,
    Provider,
    Ref,
    Unavailable,
)

_HTTPS = re.compile(r"^https://[^\s]{1,2000}$")
_ISRC = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_WORD = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
MAX_VIDEOS = 10
VIDEO_KINDS = ("official", "lyric", "live", "acoustic", "visualizer", "user", "alternate")
# Phase 35 (Sonara Collections): what catalog answers may say about a release
RELEASE_TYPES = ("album", "single", "ep", "broadcast", "other")
RELEASE_STATUSES = ("official", "promotion", "bootleg", "pseudo", "withdrawn", "cancelled")
MAX_EDITIONS, MAX_DISCOGRAPHY = 200, 500


def provider_id(module_id: str) -> str:
    """A short, stable provider id (provider ids are stored with external identifiers)."""
    return "mod_" + hashlib.sha256(module_id.encode()).hexdigest()[:12]


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:limit]


def _int(value: Any, low: int, high: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high else None


def _url(value: Any) -> str | None:
    return value if isinstance(value, str) and _HTTPS.fullmatch(value) else None


def parse_track(provider: str, data: Any) -> ExternalTrack | None:
    if not isinstance(data, dict):
        return None
    track_id, title = _text(data.get("id"), 200), _text(data.get("title"), 500)
    if not track_id or not title:
        return None
    artists = [a for a in (_text(x, 300) for x in (data.get("artists") or [])[:20]) if a]
    isrc = _text(data.get("isrc"), 15)
    mbid = _text(data.get("musicbrainz_recording_id"), 36)
    return ExternalTrack(provider=provider, id=track_id, title=title, artists=artists, album=_text(data.get("album"), 500),
                         duration_ms=_int(data.get("duration_ms"), 1, 24 * 3600 * 1000),
                         isrc=isrc.upper() if isrc and _ISRC.fullmatch(isrc.upper()) else None,
                         explicit=data.get("explicit") if isinstance(data.get("explicit"), bool) else None,
                         release_year=_int(data.get("release_year"), 1000, 2200), url=_url(data.get("url")),
                         artwork_url=_url(data.get("artwork_url")), preview_url=_url(data.get("preview_url")),
                         disc_number=_int(data.get("disc_number"), 1, 999), position=_int(data.get("position"), 1, 9999),
                         musicbrainz_recording_id=mbid.lower() if mbid and _UUID.fullmatch(mbid.lower()) else None)  # fmt: skip


def _choice(value: Any, allowed: tuple[str, ...]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def parse_collection(
    provider: str, kind: str, data: Any, *, editions: bool = True
) -> ExternalCollection | None:
    if not isinstance(data, dict):
        return None
    ident, name = _text(data.get("id"), 200), _text(data.get("name"), 500)
    if not ident or not name:
        return None
    tracks = [t for t in (parse_track(provider, x) for x in (data.get("tracks") or [])[:10_000]) if t]
    date = _text(data.get("release_date"), 10)
    raw_secondary = data.get("secondary_types")
    secondary: list[Any] = raw_secondary if isinstance(raw_secondary, list) else []
    found = [e for e in (parse_collection(provider, "album", x, editions=False)
                         for x in (data.get("editions") or [])[:MAX_EDITIONS]) if e] if editions else []  # fmt: skip
    country = _text(data.get("country"), 8)
    return ExternalCollection(provider=provider, kind=_text(data.get("kind"), 16) or kind, id=ident, name=name,
                              owner=_text(data.get("owner"), 300), description=_text(data.get("description"), 2000) or "",
                              url=_url(data.get("url")), artwork_url=_url(data.get("artwork_url")), tracks=tracks,
                              total=_int(data.get("total"), 0, 10_000_000),
                              release_date=date if date and _DATE.fullmatch(date) else None,
                              release_type=_choice(data.get("release_type"), RELEASE_TYPES),
                              secondary_types=[s for s in secondary[:10] if isinstance(s, str) and _WORD.fullmatch(s)],
                              status=_choice(data.get("status"), RELEASE_STATUSES),
                              country=country.upper() if country else None, barcode=_text(data.get("barcode"), 32),
                              release_group_id=_text(data.get("release_group_id"), 200),
                              disc_count=_int(data.get("disc_count"), 1, 999),
                              edition_label=_text(data.get("edition_label"), 200), editions=found)  # fmt: skip


def parse_video(data: Any) -> dict[str, Any] | None:
    """A music video a module found: it must be a YouTube, Vimeo or Dailymotion video (Sonara plays those in the
    service's own embedded player), with a title. Returns ``{source_kind, source_ref, url, title, channel,
    duration_ms, official, kind, confidence}`` or None."""
    from sonara.providers.catalog.registry import get
    from sonara.services.videos.service import embed_source

    if not isinstance(data, dict):
        return None
    url, title = _url(data.get("url")), _text(data.get("title"), 500)
    if not url or not title:
        return None
    found = embed_source(url)
    if found is None:
        youtube = get("youtube")
        ref = youtube.parse_url(url) if youtube else None
        found = ("youtube", ref.id) if ref is not None and ref.kind == "track" else None
    if found is None:
        return None
    confidence = data.get("confidence")
    kind = data.get("kind")
    return {"source_kind": found[0], "source_ref": found[1], "url": url, "title": title,
            "channel": _text(data.get("channel"), 200), "duration_ms": _int(data.get("duration_ms"), 1, 6 * 3600 * 1000),
            "official": data.get("official") is True, "kind": kind if kind in VIDEO_KINDS else None,
            "confidence": float(confidence) if isinstance(confidence, int | float) and not isinstance(confidence, bool)
            and 0 <= confidence <= 1 else None}  # fmt: skip


def parse_watch_item(data: Any) -> dict[str, Any] | None:
    """One item a module's ``watch_check`` returned, as Sonara keeps it: ``kind`` one of the manifest's
    ``WATCH_ITEM_KINDS`` and an ``id`` and ``title`` are required; text becomes plain text (markup removed, lengths
    capped); dates, MusicBrainz ids, ISRCs, an https ``url`` and a 0-1 ``confidence`` are kept only when well formed.
    Nothing in an item is executed or followed; ``watch.module_targets.check`` doesn't store the ``url``."""
    from sonara.core.text import plain_text
    from sonara.services.modules.manifest import WATCH_ITEM_KINDS

    if not isinstance(data, dict) or data.get("kind") not in WATCH_ITEM_KINDS:
        return None
    ident = _text(data.get("id"), 200)
    title = plain_text(data.get("title"), 300) if isinstance(data.get("title"), str) else ""
    if not ident or not title:
        return None

    def words(key: str, limit: int) -> str | None:
        value = data.get(key)
        return (plain_text(value, limit) or None) if isinstance(value, str) else None

    def mbid(key: str) -> str | None:
        value = _text(data.get(key), 36)
        return value.lower() if value and _UUID.fullmatch(value.lower()) else None

    date = _text(data.get("release_date"), 10)
    published = _text(data.get("published_at"), 40)
    isrc = (_text(data.get("isrc"), 15) or "").upper()
    confidence = data.get("confidence")
    return {"id": ident, "kind": data["kind"], "title": title, "artist": words("artist", 300),
            "release_title": words("release_title", 300),
            "release_date": date if date and _DATE.fullmatch(date) else None,
            "published_at": published if published and re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ][0-9:.+\-Z]{0,29})?", published) else None,
            "musicbrainz_artist_id": mbid("musicbrainz_artist_id"),
            "musicbrainz_release_group_id": mbid("musicbrainz_release_group_id"),
            "isrc": isrc if _ISRC.fullmatch(isrc) else None, "url": _url(data.get("url")),
            "confidence": float(confidence) if isinstance(confidence, int | float) and not isinstance(confidence, bool)
            and 0 <= confidence <= 1 else None}  # fmt: skip


class ModuleProvider(Provider):
    def __init__(self, module_id: str, name: str, spec: dict[str, Any], description: str = "") -> None:
        self.module_id = module_id
        self.id = provider_id(module_id)
        self.name = spec.get("name") or name
        self.description = description or f"Provided by the {name} module."
        self.capabilities = frozenset(
            Capability(c) for c in spec.get("capabilities") or [] if c in Capability._value2member_map_
        )
        self.terms = "Provided by a module; its own terms apply."
        self.patterns = [(p["kind"], re.compile(p["pattern"])) for p in spec.get("url_patterns") or []]

    def parse_url(self, url: str) -> Ref | None:
        for kind, pattern in self.patterns:
            match = pattern.match(url.strip()[:2000])
            if match and match.group("id"):
                return Ref(self.id, kind, match.group("id")[:200], url.strip())
        return None

    def _call(self, operation: str, body: dict[str, Any]) -> dict[str, Any]:
        from sonara.db.session import session_scope
        from sonara.models import Module
        from sonara.services.modules import client

        with session_scope() as db:
            module = db.get(Module, self.module_id)
            if module is None:
                raise Unavailable(f"{self.name} is no longer installed.")
            try:
                return client.call(
                    db, module, "POST", f"/provider/{operation}", body, kind="call", timeout=8.0
                )
            except client.ModuleCallError as exc:
                if exc.status == 404:
                    raise NotFoundError(exc.message) from exc
                raise Unavailable(exc.message) from exc

    def _need(self, capability: Capability, operation: str) -> None:
        if capability not in self.capabilities:
            raise self._unsupported(operation)

    def _tracks(self, data: dict[str, Any]) -> list[ExternalTrack]:
        return [t for t in (parse_track(self.id, x) for x in (data.get("tracks") or [])[:500]) if t]

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        self._need(Capability.TRACK_SEARCH, "search_tracks")
        return self._tracks(self._call("search_tracks", {"query": query[:200], "limit": limit}))[:limit]

    def search_albums(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        self._need(Capability.ALBUM_SEARCH, "search_albums")
        data = self._call("search_albums", {"query": query[:200], "limit": limit})
        return [
            c
            for c in (parse_collection(self.id, "album", x) for x in (data.get("collections") or [])[:limit])
            if c
        ]

    def search_artists(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        self._need(Capability.ARTIST_SEARCH, "search_artists")
        data = self._call("search_artists", {"query": query[:200], "limit": limit})
        return [
            c
            for c in (parse_collection(self.id, "artist", x) for x in (data.get("collections") or [])[:limit])
            if c
        ]

    def get_track(self, track_id: str) -> ExternalTrack:
        self._need(Capability.CATALOG_METADATA, "get_track")
        track = parse_track(self.id, self._call("get_track", {"id": track_id}).get("track"))
        if track is None:
            raise NotFoundError(f"{self.name} has no such track.")
        return track

    def _collection(self, operation: str, kind: str, ident: str) -> ExternalCollection:
        found = parse_collection(self.id, kind, self._call(operation, {"id": ident}).get("collection"))
        if found is None:
            raise NotFoundError(f"{self.name} has no such {kind}.")
        return found

    def get_album(self, album_id: str) -> ExternalCollection:
        self._need(Capability.CATALOG_METADATA, "get_album")
        return self._collection("get_album", "album", album_id)

    def get_artist(self, artist_id: str) -> ExternalCollection:
        self._need(Capability.CATALOG_METADATA, "get_artist")
        return self._collection("get_artist", "artist", artist_id)

    def get_playlist(self, playlist_id: str) -> ExternalCollection:
        self._need(Capability.PLAYLIST_IMPORT, "get_playlist")
        return self._collection("get_playlist", "playlist", playlist_id)

    def get_recommendations(self, seed: str, *, limit: int = 20) -> list[ExternalTrack]:
        self._need(Capability.RECOMMENDATIONS, "get_recommendations")
        return self._tracks(self._call("get_recommendations", {"seed": seed[:500], "limit": limit}))[:limit]

    def get_preview(self, track_id: str) -> str | None:
        self._need(Capability.AUDIO_PREVIEWS, "get_preview")
        return _url(self._call("get_preview", {"id": track_id}).get("url"))

    def get_tracklist(self, *, url: str | None, title: str, duration_ms: int | None,
                      artist: str | None) -> list[dict[str, Any]]:  # fmt: skip
        """Chapters of a long recording (``tracklists``): ``{"chapters": [{start_ms | start, end_ms? | end?, title,
        artist?}]}``. Times are milliseconds (``*_ms``), seconds or "h:mm:ss"; the importer checks every one."""
        self._need(Capability.TRACKLISTS, "get_tracklist")
        body = {"url": url if url and _HTTPS.fullmatch(url) else None, "title": title[:500],
                "duration_ms": duration_ms, "artist": (artist or None) and artist[:300]}  # fmt: skip
        chapters = self._call("get_tracklist", body).get("chapters")
        if not isinstance(chapters, list):
            raise NotFoundError(f"{self.name} has no tracklist for this recording.")
        return [c for c in chapters[:1000] if isinstance(c, dict)]

    # --- Phase 35 (Sonara Collections): catalog work ----------------------------------------------------------

    def _collections(self, data: dict[str, Any], kind: str, limit: int) -> list[ExternalCollection]:
        found = (
            parse_collection(self.id, kind, x, editions=False)
            for x in (data.get("collections") or [])[:limit]
        )
        return [c for c in found if c]

    def get_artist_discography(self, artist_id: str, *, release_types: list[str] | None = None,
                               limit: int = 100, offset: int = 0) -> list[ExternalCollection]:  # fmt: skip
        """``{"collections": [release groups or releases, no tracks]}`` for ``{id, release_types, limit, offset}``."""
        self._need(Capability.ARTIST_DISCOGRAPHY, "get_artist_discography")
        limit = max(1, min(limit, MAX_DISCOGRAPHY))
        body = {"id": artist_id, "release_types": [t for t in release_types or [] if t in RELEASE_TYPES],
                "limit": limit, "offset": max(0, offset)}  # fmt: skip
        return self._collections(self._call("get_artist_discography", body), "release_group", limit)

    def get_release_group(self, group_id: str) -> ExternalCollection:
        """``{"collection": {…, "kind": "release_group", "editions": [releases without tracks]}}``."""
        self._need(Capability.RELEASE_GROUPS, "get_release_group")
        return self._collection("get_release_group", "release_group", group_id)

    def get_release(self, release_id: str) -> ExternalCollection:
        """``{"collection": {…, "kind": "album", "tracks": [{…, disc_number, position}]}}``."""
        self._need(Capability.RELEASE_TRACKLISTS, "get_release")
        return self._collection("get_release", "album", release_id)

    def get_upcoming_releases(self, artist_id: str, *, limit: int = 50) -> list[ExternalCollection]:
        """``{"collections": [announced releases, no tracks]}`` for ``{id, limit}``."""
        self._need(Capability.UPCOMING_RELEASES, "get_upcoming_releases")
        limit = max(1, min(limit, MAX_DISCOGRAPHY))
        return self._collections(
            self._call("get_upcoming_releases", {"id": artist_id, "limit": limit}), "album", limit
        )

    def get_music_videos(self, track: ExternalTrack, *, recording_id: str | None = None,
                         limit: int = 5) -> list[dict[str, Any]]:  # fmt: skip
        """Videos of a track the module knows (``music_videos``): YouTube, Vimeo or Dailymotion videos only."""
        self._need(Capability.MUSIC_VIDEOS, "get_music_videos")
        body = {"track": {"title": track.title, "artists": track.artists, "album": track.album,
                          "duration_ms": track.duration_ms, "isrc": track.isrc,
                          "musicbrainz_recording_id": recording_id}, "limit": min(limit, MAX_VIDEOS)}  # fmt: skip
        found = self._call("get_music_videos", body).get("videos") or []
        return [v for v in (parse_video(x) for x in found[: MAX_VIDEOS * 2]) if v][: min(limit, MAX_VIDEOS)]

    # --- Sonara Watch (Phase 37): the module's own kinds of monitoring targets (manifest ``watch_targets``) -------

    def watch_check(self, type_key: str, filters: dict[str, Any], *, since: str | None = None,
                    cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
        """Check one monitoring target of the module's type ``type_key``: ``POST /provider/watch_check`` with ``{type,
        filters, since, cursor}`` (never who watches it) → ``{items, cursor}``. At most ``MAX_WATCH_ITEMS`` items, each
        checked field by field (:func:`parse_watch_item`); anything malformed is dropped. Returns (items, cursor)."""
        from sonara.services.modules.manifest import MAX_WATCH_ITEMS

        self._need(Capability.WATCH_TARGETS, "watch_check")
        body = {
            "type": type_key[:32],
            "filters": filters,
            "since": since,
            "cursor": (cursor or None) and cursor[:500],
        }
        data = self._call("watch_check", body)
        raw = data.get("items")
        items = [
            i
            for i in (
                parse_watch_item(x) for x in (raw if isinstance(raw, list) else [])[: MAX_WATCH_ITEMS * 2]
            )
            if i
        ]
        next_cursor = data.get("cursor")
        return items[:MAX_WATCH_ITEMS], (
            next_cursor[:500] if isinstance(next_cursor, str) and next_cursor else None
        )

    def check_health(self) -> dict[str, Any]:
        from sonara.db.session import session_scope
        from sonara.models import Module

        with session_scope() as db:
            module = db.get(Module, self.module_id)
            return {"ok": bool(module and module.health in ("healthy", "unknown")),
                    "health": module.health if module else "removed"}  # fmt: skip
