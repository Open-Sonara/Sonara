"""The Internet Archive's audio collections (https://archive.org): items as albums, their audio files as tracks.

No account is needed. Items are found by searching the archive (``mediatype:audio``) or from an
``archive.org/details/<item>`` link; each item's audio files become the tracks (originals first; MP3 copies only
when an item has no original audio). Every file can be heard in full from the archive. Sonara downloads a file only
when the item carries a Creative Commons or public-domain license and an administrator authorized the archive for
acquisition: being on the archive alone doesn't mean a recording may be copied.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from typing import Any
from urllib.parse import quote

from sonara.providers.catalog import http
from sonara.providers.catalog.base import (
    Capability,
    ExternalCollection,
    ExternalTrack,
    NotFoundError,
    Provider,
    ProviderError,
    Ref,
)

SEARCH = "https://archive.org/advancedsearch.php"
METADATA = "https://archive.org/metadata/"
# An item's page, its file list (/download/<item>, what the archive's "Download options" link to) or its player.
DETAILS = re.compile(
    r"^https?://(?:www\.)?archive\.org/(?:details|download|embed)/([A-Za-z0-9][A-Za-z0-9._-]{0,99})(?:[/?#]|$)",
    re.I,
)
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
ORIGINAL_AUDIO = {"flac", "24bit flac", "vbr mp3", "mp3", "128kbps mp3", "64kbps mp3", "ogg vorbis", "wave",
                  "aiff", "apple lossless audio", "m4a", "opus"}  # fmt: skip
COPY_AUDIO = ("vbr mp3", "128kbps mp3", "mp3", "ogg vorbis")
OPEN_LICENSE = re.compile(r"^https?://(?:www\.)?creativecommons\.org/(?:licenses|publicdomain)/", re.I)
MAX_FILES = 500
_CACHE_S = 600.0
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_lock = threading.Lock()


def file_url(identifier: str, name: str) -> str:
    return f"https://archive.org/download/{identifier}/{quote(name, safe='/')}"


def file_track_id(identifier: str, name: str) -> str:
    """``<item>/<file>``, or a short hash of the file name when that would be too long to store."""
    plain = f"{identifier}/{name}"
    return plain if len(plain) <= 200 else f"{identifier}/#{hashlib.sha1(name.encode()).hexdigest()[:20]}"  # noqa: S324


def _text(value: Any) -> str | None:
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value if v)
    return str(value).strip()[:500] if value not in (None, "") and str(value).strip() else None


def _seconds(value: Any) -> int | None:
    text = str(value or "").strip()
    try:
        if ":" in text:
            total = 0.0
            for part in text.split(":"):
                total = total * 60 + float(part)
            return int(total) if total > 0 else None
        return int(float(text)) if text and float(text) > 0 else None
    except ValueError:
        return None


def _year(value: Any) -> int | None:
    text = str(value or "")
    return int(text[:4]) if text[:4].isdigit() else None


def open_license(metadata: dict[str, Any]) -> str | None:
    """The item's Creative Commons / public-domain license URL, or None."""
    url = _text(metadata.get("licenseurl"))
    return url if url and OPEN_LICENSE.match(url) else None


def item(identifier: str) -> dict[str, Any]:
    """An item's metadata (cached for ten minutes in this process)."""
    if not IDENTIFIER.match(identifier):
        raise NotFoundError("That isn't an Internet Archive item")
    with _lock:
        cached = _cache.get(identifier)
        if cached and time.monotonic() - cached[0] < _CACHE_S:
            return cached[1]
    data = http.get_json("internet_archive", METADATA + identifier, interval_ms=250)
    if not isinstance(data, dict) or not data.get("metadata"):
        raise NotFoundError("The Internet Archive has no such item")
    with _lock:
        _cache[identifier] = (time.monotonic(), data)
    return data


def audio_files(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The item's audio files: originals, or MP3/Ogg copies when there is no original audio."""
    files = [f for f in data.get("files") or [] if isinstance(f, dict) and f.get("name")]
    originals = [
        f
        for f in files
        if f.get("source") == "original" and str(f.get("format", "")).lower() in ORIGINAL_AUDIO
    ]
    if not originals:
        for wanted in COPY_AUDIO:
            originals = [f for f in files if str(f.get("format", "")).lower() == wanted]
            if originals:
                break

    def order(f: dict[str, Any]) -> tuple[int, str]:
        number = str(f.get("track") or "").split("/")[0]
        return (int(number) if number.isdigit() else 10**6, str(f.get("name")))

    return sorted(originals, key=order)[:MAX_FILES]


def track_of(identifier: str, data: dict[str, Any], f: dict[str, Any]) -> ExternalTrack:
    meta = data.get("metadata") or {}
    name = str(f["name"])
    title = (
        _text(f.get("title"))
        or re.sub(r"^\d+[\s._-]+", "", name.rsplit("/", 1)[-1].rsplit(".", 1)[0])
        or name
    )
    artist = _text(f.get("artist")) or _text(f.get("creator")) or _text(meta.get("creator"))
    seconds = _seconds(f.get("length"))
    url = file_url(identifier, name)
    return ExternalTrack(
        provider="internet_archive", id=file_track_id(identifier, name), title=title, artists=[artist] if artist else [],
        album=_text(f.get("album")) or _text(meta.get("title")), duration_ms=seconds * 1000 if seconds else None,
        release_year=_year(meta.get("date") or meta.get("year")), url=url,
        artwork_url=f"https://archive.org/services/img/{identifier}", preview_url=url,
    )  # fmt: skip


class InternetArchive(Provider):
    id = "internet_archive"
    name = "Internet Archive"
    description = (
        "Audio collections on archive.org: search items, import an item as an album, listen to its files, and "
        "download those with Creative Commons or public-domain licenses."
    )
    capabilities = frozenset({Capability.ALBUM_SEARCH, Capability.PLAYLIST_IMPORT, Capability.CATALOG_METADATA,
                              Capability.ARTWORK, Capability.AUDIO_PREVIEWS, Capability.AUTHORIZED_ACQUISITION})  # fmt: skip
    terms = (
        "Internet Archive terms of use. Sonara downloads only items with a Creative Commons or public-domain "
        "license; everything else is listen-only."
    )
    url_hosts = ("archive.org", "www.archive.org")

    def parse_url(self, url: str) -> Ref | None:
        m = DETAILS.match(url.strip())
        return Ref(self.id, "album", m[1], f"https://archive.org/details/{m[1]}") if m else None

    def search_albums(self, query: str, *, limit: int = 20) -> list[ExternalCollection]:
        params = {"q": f"({query}) AND mediatype:(audio)", "fl[]": ["identifier", "title", "creator", "date"],
                  "rows": limit, "output": "json"}  # fmt: skip
        data = http.get_json(self.id, SEARCH, params, interval_ms=250)
        docs = ((data or {}).get("response") or {}).get("docs") or [] if isinstance(data, dict) else []
        return [ExternalCollection(self.id, "album", str(d["identifier"]), _text(d.get("title")) or str(d["identifier"]),
                                   owner=_text(d.get("creator")), url=f"https://archive.org/details/{d['identifier']}",
                                   artwork_url=f"https://archive.org/services/img/{d['identifier']}")
                for d in docs if isinstance(d, dict) and IDENTIFIER.match(str(d.get("identifier") or ""))]  # fmt: skip

    def get_album(self, album_id: str) -> ExternalCollection:
        data = item(album_id)
        meta = data.get("metadata") or {}
        tracks = [track_of(album_id, data, f) for f in audio_files(data)]
        license_url = open_license(meta)
        note = f"License: {license_url}" if license_url else "No open license: listen-only in Sonara."
        return ExternalCollection(self.id, "album", album_id, _text(meta.get("title")) or album_id,
                                  owner=_text(meta.get("creator")), description=note,
                                  url=f"https://archive.org/details/{album_id}",
                                  artwork_url=f"https://archive.org/services/img/{album_id}", tracks=tracks,
                                  total=len(tracks))  # fmt: skip

    def get_track(self, track_id: str) -> ExternalTrack:
        identifier, _, name = track_id.partition("/")
        data = item(identifier)
        for f in audio_files(data):
            if file_track_id(identifier, str(f["name"])) == track_id or str(f["name"]) == name:
                return track_of(identifier, data, f)
        raise NotFoundError("The item has no such file")

    def get_preview(self, track_id: str) -> str | None:
        return self.get_track(track_id).preview_url

    def check_health(self) -> dict[str, Any]:
        try:
            http.get_json(
                self.id, SEARCH, {"q": "mediatype:(audio)", "fl[]": "identifier", "rows": 1, "output": "json"}
            )
        except ProviderError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}
