"""Acquisition from services that offer the files themselves: Jamendo, the Internet Archive and feed enclosures.

These providers download one authorized file over HTTP (through :mod:`sonara.core.outbound`: private networks
refused, every redirect checked, the size limit enforced while streaming). Each one adds its own rule on top of the
administrator's authorization:

* **Jamendo** only downloads tracks whose artist allows downloads (``audiodownload_allowed``).
* **Internet Archive** only downloads files of items with a Creative Commons or public-domain license (unless an
  administrator turned that rule off, or the item is the operator's demo playlist), and never access-restricted items.
* **Feeds** only download an item's enclosure, the file the publisher distributes for download.
* **SoundCloud** only downloads tracks their artist made downloadable, through the official API (app credentials).

References are canonical URLs built by Sonara (see each ``parse``), never raw user input passed elsewhere.
Scopes for grants: a single ``track``, a ``channel`` (a Jamendo artist, an archive item, a feed) or the whole provider.
"""

from __future__ import annotations

import mimetypes
import re
from contextvars import ContextVar
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from sonara.core import outbound
from sonara.providers.acquisition.base import (
    AcquisitionError,
    CollectionInfo,
    FailureKind,
    InvalidSource,
    MediaInfo,
    Progress,
    ProgressSink,
    SourceRef,
)
from sonara.providers.catalog import archive, feeds, jamendo, soundcloud
from sonara.providers.catalog.base import AuthRequired, NotFoundError, ProviderError, Unavailable

AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav", ".aif", ".aiff"}
_TYPES = {"audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "audio/aac": ".aac",
          "audio/ogg": ".ogg", "audio/opus": ".opus", "audio/flac": ".flac", "audio/x-flac": ".flac",
          "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/aiff": ".aiff", "audio/x-aiff": ".aiff"}  # fmt: skip


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _provider_error(exc: ProviderError) -> AcquisitionError:
    if isinstance(exc, NotFoundError):
        return AcquisitionError(str(exc), "unavailable")
    if isinstance(exc, Unavailable):
        return AcquisitionError(str(exc), "transient")
    if isinstance(exc, AuthRequired):
        return AcquisitionError(str(exc), "policy")
    return AcquisitionError(str(exc), "internal")


def _suffix(url: str, content_type: str | None, fallback: str = ".mp3") -> str:
    kind = (content_type or "").split(";")[0].strip().lower()
    if kind in _TYPES:
        return _TYPES[kind]
    suffix = PurePosixPath(unquote(urlsplit(url).path)).suffix.lower()
    if suffix in AUDIO_SUFFIXES:
        return suffix
    guessed = mimetypes.guess_extension(kind) if kind.startswith("audio/") else None
    return guessed if guessed in AUDIO_SUFFIXES else fallback


def fetch_file(url: str, workdir: Path, progress: ProgressSink, *, max_bytes: int,
               headers: dict[str, str] | None = None) -> Path:  # fmt: skip
    """Download one file into ``workdir`` with progress and cancellation; returns the path with a fitting suffix."""
    workdir.mkdir(parents=True, exist_ok=True)
    temp = workdir / "download.part"

    def report(done: int, total: int | None) -> bool:
        return progress(Progress(downloaded_bytes=done, total_bytes=total))

    try:
        final, content_type = outbound.download(
            url, temp, max_bytes=max_bytes, progress=report, headers=headers
        )
    except InterruptedError as exc:
        raise AcquisitionError("Cancelled.", "cancelled") from exc
    except outbound.UnsafeDestination as exc:
        kind: FailureKind = "policy" if "larger than" in str(exc) else "invalid"
        raise AcquisitionError(str(exc), kind) from exc
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in (401, 403, 404, 410, 451):
            raise AcquisitionError(f"The file isn't available (HTTP {code}).", "unavailable") from exc
        raise AcquisitionError(f"The server answered HTTP {code}.", "transient") from exc
    except httpx.HTTPError as exc:
        raise AcquisitionError(f"The download failed ({type(exc).__name__}).", "transient") from exc
    except OSError as exc:
        raise AcquisitionError(
            f"The file couldn't be saved: {exc}", "disk_full" if exc.errno == 28 else "internal"
        ) from exc
    if content_type and content_type.split(";")[0].strip().lower().startswith(
        ("text/html", "application/json")
    ):
        temp.unlink(missing_ok=True)
        raise AcquisitionError("The address returned a web page, not audio.", "invalid")
    target = workdir / f"download{_suffix(final, content_type)}"
    temp.replace(target)
    return target


class _Direct:
    id = "direct"
    name = "Direct"

    def search(self, query: str, *, limit: int) -> list[MediaInfo]:
        raise AcquisitionError(f"{self.name} can't be searched for sources.", "invalid")

    def health(self) -> dict[str, object]:
        return {"provider": self.id, "name": self.name, "available": True, "reason": None}


# --- Jamendo -----------------------------------------------------------------------------------------------------------


class JamendoProvider(_Direct):
    id = "jamendo"
    name = "Jamendo"
    _URL = re.compile(
        r"^https?://(?:www\.)?jamendo\.com/(?:[a-z]{2}/)?(track|album|artist|playlist)/(\d+)", re.I
    )

    def parse(self, url: str) -> SourceRef:
        m = self._URL.match(url.strip())
        if not m:
            raise InvalidSource("not a Jamendo link")
        kind = {"track": "track", "artist": "channel"}.get(m[1].lower(), "playlist")
        path = {"track": "track", "channel": "artist"}.get(kind, m[1].lower())
        return SourceRef(self.id, kind, m[2], f"https://www.jamendo.com/{path}/{m[2]}")  # type: ignore[arg-type]

    def _item(self, ref: SourceRef) -> dict[str, Any]:
        if ref.kind != "track":
            raise AcquisitionError("Choose one Jamendo track.", "invalid")
        try:
            return jamendo.Jamendo().track_item(ref.id)
        except ProviderError as exc:
            raise _provider_error(exc) from exc

    def describe(self, ref: SourceRef) -> MediaInfo:
        item = self._item(ref)
        duration = item.get("duration")
        return MediaInfo(
            ref=ref, title=str(item.get("name") or ""), uploader=item.get("artist_name"),
            channel_id=str(item.get("artist_id") or "") or None,
            duration_s=int(duration) if isinstance(duration, int | float) else None, availability="public",
            artist=item.get("artist_name"), track=item.get("name"), album=item.get("album_name"),
            release_year=jamendo.year_of(item.get("releasedate")),
            description=f"License: {item['license_ccurl']}" if item.get("license_ccurl") else None,
        )  # fmt: skip

    def enumerate(self, ref: SourceRef, *, limit: int) -> CollectionInfo:
        provider = jamendo.Jamendo()
        try:
            if ref.kind == "channel":
                collection = provider.get_artist(ref.id)
            elif ref.kind == "playlist":
                collection = provider.get_album(ref.id)
            else:
                raise AcquisitionError("Choose an artist or album.", "invalid")
        except ProviderError as exc:
            raise _provider_error(exc) from exc
        entries = [MediaInfo(ref=self.parse(t.url or ""), title=t.title, uploader=", ".join(t.artists) or None,
                             duration_s=t.duration_ms // 1000 if t.duration_ms else None, artist=", ".join(t.artists) or None,
                             track=t.title, album=t.album, release_year=t.release_year) for t in collection.tracks[:limit]]  # fmt: skip
        return CollectionInfo(ref=ref, title=collection.name, uploader=collection.owner, entries=entries)

    def acquire(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path:
        item = self._item(ref)
        if not item.get("audiodownload_allowed"):
            raise AcquisitionError("The artist doesn't allow downloads of this track on Jamendo.", "policy")
        url = str(item.get("audiodownload") or "")
        if not url.startswith("https://"):
            raise AcquisitionError("Jamendo offers no download for this track.", "unavailable")
        return fetch_file(url, workdir, progress, max_bytes=max_bytes)

    def health(self) -> dict[str, object]:
        ready = jamendo.client_id() is not None
        return {"provider": self.id, "name": self.name, "available": ready,
                "reason": None if ready else "Not set up: needs a Jamendo client ID (Settings → Integrations → API keys)"}  # fmt: skip


# --- Internet Archive --------------------------------------------------------------------------------------------------

# Whether this download needs an open license; the acquisition job sets it from Settings → Acquisition.
ARCHIVE_OPEN_LICENSE_ONLY: ContextVar[bool] = ContextVar("archive_open_license_only", default=True)


class ArchiveProvider(_Direct):
    id = "internet_archive"
    name = "Internet Archive"
    _FILE = re.compile(
        r"^https?://(?:www\.)?archive\.org/download/([A-Za-z0-9][A-Za-z0-9._-]{0,99})/(.+)$", re.I
    )

    def parse(self, url: str) -> SourceRef:
        text = url.strip().split("#", 1)[0].split("?", 1)[0]
        m = self._FILE.match(text)
        if m:
            identifier, name = m[1], unquote(m[2])
            if ".." in PurePosixPath(name).parts:
                raise InvalidSource("not an Internet Archive file")
            key = archive.file_track_id(identifier, name)
            if len(key) > 200:
                raise InvalidSource("the file name is too long")
            return SourceRef(self.id, "track", key, archive.file_url(identifier, name))
        page = archive.DETAILS.match(text)
        if page:
            return SourceRef(self.id, "channel", page[1], f"https://archive.org/details/{page[1]}")
        raise InvalidSource("not an Internet Archive link")

    @staticmethod
    def _file(ref: SourceRef) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
        m = ArchiveProvider._FILE.match(ref.canonical_url)
        if ref.kind != "track" or not m:
            raise AcquisitionError("Choose one file of an Internet Archive item.", "invalid")
        identifier, name = m[1], unquote(m[2])
        try:
            data = archive.item(identifier)
        except ProviderError as exc:
            raise _provider_error(exc) from exc
        found = next(
            (f for f in data.get("files") or [] if isinstance(f, dict) and f.get("name") == name), None
        )
        if found is None:
            raise AcquisitionError("The item has no such file.", "unavailable")
        return identifier, name, data, found

    def describe(self, ref: SourceRef) -> MediaInfo:
        identifier, _, data, found = self._file(ref)
        track = archive.track_of(identifier, data, found)
        license_url = archive.open_license(data.get("metadata") or {})
        artist = ", ".join(track.artists) or None
        return MediaInfo(ref=ref, title=track.title, uploader=artist, channel_id=identifier,
                         duration_s=track.duration_ms // 1000 if track.duration_ms else None, availability="public",
                         artist=artist, track=track.title, album=track.album, release_year=track.release_year,
                         description=f"License: {license_url}" if license_url else None)  # fmt: skip

    def enumerate(self, ref: SourceRef, *, limit: int) -> CollectionInfo:
        if ref.kind != "channel":
            raise AcquisitionError("Choose an Internet Archive item.", "invalid")
        try:
            collection = archive.InternetArchive().get_album(ref.id)
        except ProviderError as exc:
            raise _provider_error(exc) from exc
        entries = [MediaInfo(ref=self.parse(t.url or ""), title=t.title, uploader=", ".join(t.artists) or None,
                             channel_id=ref.id, duration_s=t.duration_ms // 1000 if t.duration_ms else None,
                             artist=", ".join(t.artists) or None, track=t.title, album=t.album,
                             release_year=t.release_year) for t in collection.tracks[:limit]]  # fmt: skip
        return CollectionInfo(ref=ref, title=collection.name, uploader=collection.owner, entries=entries)

    def acquire(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path:
        identifier, name, data, _ = self._file(ref)
        meta = data.get("metadata") or {}
        if str(meta.get("access-restricted-item", "")).lower() == "true" or data.get("is_dark"):
            raise AcquisitionError("This item is access-restricted.", "unavailable")
        if ARCHIVE_OPEN_LICENSE_ONLY.get() and archive.open_license(meta) is None:
            raise AcquisitionError(
                "This item has no Creative Commons or public-domain license, so Sonara won't download it. An "
                "administrator can allow unlicensed Internet Archive items in Settings → Acquisition.",
                "policy",
            )
        return fetch_file(archive.file_url(identifier, name), workdir, progress, max_bytes=max_bytes)


# --- Feeds -------------------------------------------------------------------------------------------------------------


class FeedProvider(_Direct):
    id = "feeds"
    name = "Feeds"

    def parse(self, url: str) -> SourceRef:
        text = url.strip()
        if not text.lower().startswith(("http://", "https://")):
            raise InvalidSource("not a feed reference")
        if feeds.ITEM in text:
            address, key = text.rsplit(feeds.ITEM, 1)
            if not re.fullmatch(r"[0-9a-f]{20}", key):
                raise InvalidSource("not a feed item")
            return SourceRef(
                self.id, "track", f"{feeds.feed_id(address)}:{key}", feeds.item_url(address, key)
            )
        if text.endswith(feeds.FEED):
            address = feeds.base(text)
            return SourceRef(self.id, "channel", feeds.feed_id(address), address + feeds.FEED)
        raise InvalidSource("not a feed reference")

    @staticmethod
    def channel(url: str) -> SourceRef:
        """The feed reference for a pasted feed address (fetched to check it is a feed)."""
        try:
            feed = feeds.fetch_feed(url)
        except ProviderError as exc:
            raise InvalidSource(str(exc)) from exc
        return SourceRef("feeds", "channel", feeds.feed_id(feed.url), feeds.base(feed.url) + feeds.FEED)

    def _item(self, ref: SourceRef) -> tuple[feeds.Feed, feeds.FeedItem]:
        if ref.kind != "track":
            raise AcquisitionError("Choose one item of the feed.", "invalid")
        try:
            return feeds.find_item(ref.canonical_url)
        except ProviderError as exc:
            raise _provider_error(exc) from exc

    @staticmethod
    def _media(ref: SourceRef, feed: feeds.Feed, item: feeds.FeedItem) -> MediaInfo:
        return MediaInfo(ref=ref, title=item.title, uploader=item.author, channel_id=feeds.feed_id(feed.url),
                         duration_s=item.duration_s, availability="public", artist=item.author, track=item.title,
                         album=feed.title, release_year=item.year, description=item.description)  # fmt: skip

    def describe(self, ref: SourceRef) -> MediaInfo:
        feed, item = self._item(ref)
        return self._media(ref, feed, item)

    def enumerate(self, ref: SourceRef, *, limit: int) -> CollectionInfo:
        if ref.kind != "channel":
            raise AcquisitionError("Choose a feed.", "invalid")
        try:
            feed = feeds.fetch_feed(ref.canonical_url)
        except ProviderError as exc:
            raise _provider_error(exc) from exc
        entries = [
            self._media(self.parse(feeds.item_url(feed.url, i.key)), feed, i) for i in feed.items[:limit]
        ]
        return CollectionInfo(ref=ref, title=feed.title, uploader=feed.author, entries=entries)

    def acquire(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path:
        _, item = self._item(ref)
        return fetch_file(item.enclosure, workdir, progress, max_bytes=max_bytes)


# --- SoundCloud --------------------------------------------------------------------------------------------------------


class SoundCloudProvider(_Direct):
    id = "soundcloud"
    name = "SoundCloud"
    _API_TRACK = re.compile(r"^https://api\.soundcloud\.com/tracks/(?:soundcloud:tracks:)?(\d{1,20})$")

    def parse(self, url: str) -> SourceRef:
        text = url.strip().split("#", 1)[0]
        m = self._API_TRACK.match(text)
        if m:
            return SourceRef(self.id, "track", m[1], f"https://api.soundcloud.com/tracks/{m[1]}")
        ref = soundcloud.SoundCloud().parse_url(text)
        if ref is None:
            raise InvalidSource("not a SoundCloud link")
        if soundcloud.credentials() is None:
            raise InvalidSource("SoundCloud downloads need SoundCloud app credentials")
        try:
            item = soundcloud.SoundCloud()._resolve(text)
        except ProviderError as exc:
            raise InvalidSource(str(exc)) from exc
        item_id = soundcloud.urn_id(item.get("urn")) or str(item.get("id") or "")
        kind = str(item.get("kind"))
        if kind == "track" and item_id:
            return SourceRef(self.id, "track", item_id, f"https://api.soundcloud.com/tracks/{item_id}")
        if kind == "user" and item_id:
            return SourceRef(self.id, "channel", item_id, str(item.get("permalink_url") or text))
        if kind == "playlist" and item_id:
            return SourceRef(self.id, "playlist", item_id, str(item.get("permalink_url") or text))
        raise InvalidSource("that SoundCloud link isn't a track, playlist or artist")

    def _item(self, ref: SourceRef) -> dict[str, Any]:
        if ref.kind != "track":
            raise AcquisitionError("Choose one SoundCloud track.", "invalid")
        try:
            return soundcloud.SoundCloud().track_item(ref.id)
        except ProviderError as exc:
            raise _provider_error(exc) from exc

    def describe(self, ref: SourceRef) -> MediaInfo:
        item = self._item(ref)
        track = soundcloud.track_of(item)
        user = _mapping(item.get("user"))
        artist = ", ".join(track.artists) or None
        access = str(item.get("access") or "playable")
        return MediaInfo(ref=ref, title=track.title, uploader=user.get("username"),
                         channel_id=soundcloud.urn_id(user.get("urn")) or (str(user.get("id")) if user.get("id") else None),
                         duration_s=track.duration_ms // 1000 if track.duration_ms else None,
                         availability="public" if access in ("playable", "preview") else "private", artist=artist,
                         track=track.title, album=track.album, release_year=track.release_year,
                         description=f"License: {item['license']}" if item.get("license") else None)  # fmt: skip

    def enumerate(self, ref: SourceRef, *, limit: int) -> CollectionInfo:
        provider = soundcloud.SoundCloud()
        try:
            if ref.kind == "channel":
                collection = provider.get_artist(ref.id)
            elif ref.kind == "playlist":
                collection = provider.get_playlist(ref.id)
            else:
                raise AcquisitionError("Choose a SoundCloud artist or playlist.", "invalid")
        except ProviderError as exc:
            raise _provider_error(exc) from exc
        entries = [MediaInfo(ref=SourceRef(self.id, "track", t.id, f"https://api.soundcloud.com/tracks/{t.id}"),
                             title=t.title, uploader=", ".join(t.artists) or None,
                             duration_s=t.duration_ms // 1000 if t.duration_ms else None,
                             artist=", ".join(t.artists) or None, track=t.title, album=t.album,
                             release_year=t.release_year) for t in collection.tracks[:limit] if t.id.isdigit()]  # fmt: skip
        return CollectionInfo(ref=ref, title=collection.name, uploader=collection.owner, entries=entries)

    def acquire(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path:
        item = self._item(ref)
        url = str(item.get("download_url") or "")
        if not item.get("downloadable") or not url.startswith("https://"):
            raise AcquisitionError("The artist hasn't made this track downloadable on SoundCloud.", "policy")
        try:
            token = soundcloud.token()
        except ProviderError as exc:
            raise _provider_error(exc) from exc
        return fetch_file(
            url, workdir, progress, max_bytes=max_bytes, headers={"Authorization": f"OAuth {token}"}
        )

    def health(self) -> dict[str, object]:
        ready = soundcloud.credentials() is not None
        return {"provider": self.id, "name": self.name, "available": ready,
                "reason": None if ready else "Not set up: needs SoundCloud app credentials (Settings → Integrations → API keys)"}  # fmt: skip
