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
    return ExternalTrack(provider=provider, id=track_id, title=title, artists=artists, album=_text(data.get("album"), 500),
                         duration_ms=_int(data.get("duration_ms"), 1, 24 * 3600 * 1000),
                         isrc=isrc.upper() if isrc and _ISRC.fullmatch(isrc.upper()) else None,
                         explicit=data.get("explicit") if isinstance(data.get("explicit"), bool) else None,
                         release_year=_int(data.get("release_year"), 1000, 2200), url=_url(data.get("url")),
                         artwork_url=_url(data.get("artwork_url")), preview_url=_url(data.get("preview_url")))  # fmt: skip


def parse_collection(provider: str, kind: str, data: Any) -> ExternalCollection | None:
    if not isinstance(data, dict):
        return None
    ident, name = _text(data.get("id"), 200), _text(data.get("name"), 500)
    if not ident or not name:
        return None
    tracks = [t for t in (parse_track(provider, x) for x in (data.get("tracks") or [])[:10_000]) if t]
    return ExternalCollection(provider=provider, kind=_text(data.get("kind"), 16) or kind, id=ident, name=name,
                              owner=_text(data.get("owner"), 300), description=_text(data.get("description"), 2000) or "",
                              url=_url(data.get("url")), artwork_url=_url(data.get("artwork_url")), tracks=tracks,
                              total=_int(data.get("total"), 0, 10_000_000))  # fmt: skip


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

    def check_health(self) -> dict[str, Any]:
        from sonara.db.session import session_scope
        from sonara.models import Module

        with session_scope() as db:
            module = db.get(Module, self.module_id)
            return {"ok": bool(module and module.health in ("healthy", "unknown")),
                    "health": module.health if module else "removed"}  # fmt: skip
