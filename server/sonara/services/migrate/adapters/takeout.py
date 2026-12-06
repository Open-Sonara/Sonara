"""YouTube Music from Google Takeout (``takeout_youtube``; builder MH, decisions §13).

An uploaded Takeout ZIP of "YouTube and YouTube Music" (or its files with their original names). Google documents
Takeout and the fields of the same data in its Data Portability schema, but not these files' exact names or layout
(research-sources.md §8): the readers are tolerant and say what they recognized.

* ``history/watch-history.json`` → ``ListenRecord`` for entries marked YouTube Music (``header: "YouTube Music"`` or
  a ``music.youtube.com`` link; community-documented marker). The video id becomes the ``youtube`` provider id, the
  channel (minus " - Topic") the artist. The export has no listening duration: ``played_ms`` stays unknown and every
  entry counts as a play. Other YouTube entries are skipped as not music. The HTML version of the history isn't read.
* ``playlists/*.csv`` (one file per playlist, ``Video ID`` and the time it was added; the newer ``playlists.csv``
  gives titles and visibility) → ``PlaylistRecord`` with video ids only.
* ``music (library and uploads)/music library songs.csv`` → ``FavoriteRecord``.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from typing import IO, Any, ClassVar
from urllib.parse import parse_qs, urlparse

from sonara.services.library.text import search_key
from sonara.services.migrate import parsing
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import export_common as ec
from sonara.services.migrate.adapters import history_common as hc
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CapabilityReport,
    CategoryEstimate,
    ConnectionResult,
    Page,
    Scope,
    Support,
    partial,
    unsupported,
)
from sonara.services.migrate.base import UnreadableFile

UNDOCUMENTED = "Google documents Takeout but not these files' formats."
MAX_PLAYLIST_META = 10_000
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_WATCHED = ("Watched ",)
HTML_REFUSED = (
    "Sonara reads the watch history as JSON: in Google Takeout, choose JSON as the format for your history and "
    "export it again."
)

PLAYLIST_ALIASES: dict[str, tuple[str, ...]] = {
    "video_id": ("video id", "videoid"),
    "added_at": ("playlist video creation timestamp", "time added", "added at", "date added"),
}
META_ALIASES: dict[str, tuple[str, ...]] = {
    "playlist_id": ("playlist id",),
    "title": ("playlist title (original)", "playlist title", "title"),
    "visibility": ("playlist visibility", "visibility"),
    "created_at": ("playlist create timestamp", "time created"),
    "updated_at": ("playlist update timestamp", "time updated"),
    "description": ("playlist description", "description"),
}
SONG_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("song title", "title", "song name", "track title"),
    "album": ("album title", "album", "album name"),
    "artist": ("artist name", "artist names", "artist name(s)", "artists", "artist"),
    "video_id": ("video id", "videoid"),
    "duration": ("duration", "duration seconds", "duration (ms)", "length"),
}
_VISIBILITY = {"public": "public", "private": "private", "unlisted": "shared"}


def _base(name: str) -> str:
    return ec.basename(name).lower()


def _folder(name: str) -> str:
    parts = name.replace("\\", "/").lower().split("/")
    return parts[-2] if len(parts) > 1 else ""


def _is_history(name: str) -> bool:
    base = _base(name)
    return base.startswith("watch-history") and base.endswith((".json", ".html", ".htm"))


def _is_history_json(name: str) -> bool:
    return _is_history(name) and _base(name).endswith(".json")


def _is_playlist_meta(name: str) -> bool:
    return _base(name) == "playlists.csv"


def _is_playlist(name: str) -> bool:
    return _folder(name) == "playlists" and _base(name).endswith(".csv") and not _is_playlist_meta(name)


def _is_library(name: str) -> bool:
    return _base(name) in ("music library songs.csv", "music-library-songs.csv")


def video_id(url: Any) -> str | None:
    """The video id of a YouTube or YouTube Music watch link (``watch?v=<id>``, ``youtu.be/<id>``)."""
    raw = str(url or "").strip()
    if not raw:
        return None
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    candidate: str | None = None
    if host.endswith("youtu.be"):
        candidate = parsed.path.strip("/").split("/")[0]
    elif host.endswith("youtube.com"):
        candidate = next(iter(parse_qs(parsed.query).get("v") or []), None)
    return candidate if candidate and _VIDEO_ID.match(candidate) else None


def _watch_title(value: Any) -> str | None:
    title = hc.text(value)
    if not title:
        return None
    for prefix in _WATCHED:
        if title.startswith(prefix):
            title = title[len(prefix) :].strip()
            break
    if title.lower().startswith(("http://", "https://")):
        return None  # a removed or private video shows its link instead of a title
    return title or None


def _watch_entry(entry: dict[str, Any], source_user_id: str) -> Any:
    url = str(entry.get("titleUrl") or "")
    vid = video_id(url)
    time_raw = entry.get("time")
    event_id = hc.stable_id("yt", time_raw, vid or entry.get("title"))
    host = (urlparse(url).hostname or "").lower() if url else ""
    music = entry.get("header") == "YouTube Music" or host == "music.youtube.com"
    ads = any("google ads" in str((d or {}).get("name", "")).lower() for d in entry.get("details") or []
              if isinstance(d, dict))  # fmt: skip
    if not music or ads:
        return hc.SkippedItem(event_id, "not_music")
    title = _watch_title(entry.get("title"))
    if vid is None and title is None:
        return hc.SkippedItem(event_id, "no_metadata")
    if vid is None and title and "has been removed" in title.lower():
        return hc.SkippedItem(event_id, "no_metadata")
    started = hc.utc_from_iso(time_raw)
    if started is None:
        return hc.SkippedItem(event_id, "no_time")
    subtitles = entry.get("subtitles") or []
    channel = subtitles[0].get("name") if subtitles and isinstance(subtitles[0], dict) else None
    artist = hc.text(channel, rec.NAME_MAX)
    if artist and artist.endswith(" - Topic"):
        artist = artist[: -len(" - Topic")].strip() or None
    track = hc.track(title, [artist] if artist else [], provider_ids={"youtube": vid} if vid else None)
    return rec.ListenRecord(source_event_id=event_id, started_at=started, track=track, source_user_id=source_user_id,
                            time_precision="second", played_ms=None, counted=True)  # fmt: skip


def _history_parser(source_user_id: str) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        if not _base(name).endswith(".json"):
            yield UnreadableFile(f"{ec.basename(name)}: {HTML_REFUSED}", details={"reason": "html_history"})
            return
        for entry in parsing.iter_json_array(stream, "item"):
            if not isinstance(entry, dict):
                yield ValueError(f"{ec.basename(name)}: an entry isn't an object")
                continue
            yield _watch_entry(entry, source_user_id)

    return parse


def _duration_ms(value: Any) -> int | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if ":" in raw:
        total = 0
        for part in raw.split(":"):
            if not part.isdigit():
                return None
            total = total * 60 + int(part)
        return total * 1000 or None
    number = hc.to_int(raw)
    if not number:
        return None
    # milliseconds, or seconds for anything up to 10 hours
    return number if number > 36_000 else number * 1000


def _norm(header: str) -> str:
    return "".join(ch for ch in header.strip().lstrip("\ufeff").lower() if ch not in " _-")


def _canonical(header: str, aliases: dict[str, tuple[str, ...]]) -> str | None:
    key = _norm(header)
    for canonical, names in aliases.items():
        if key in {_norm(canonical), *(_norm(n) for n in names)}:
            return canonical
    return None


def _meta_from(row: dict[str, str]) -> dict[str, Any]:
    return {"playlist_id": hc.text(row.get("playlist_id"), rec.ID_MAX), "title": hc.text(row.get("title"), rec.NAME_MAX),
            "visibility": _VISIBILITY.get((row.get("visibility") or "").strip().lower(), "unknown"),
            "description": hc.text(row.get("description"), rec.DESCRIPTION_MAX),
            "created_at": hc.utc_from_iso(row.get("created_at")),
            "updated_at": hc.utc_from_iso(row.get("updated_at"))}  # fmt: skip


def _meta_parser(name: str, stream: IO[bytes]) -> Iterator[Any]:
    for row in parsing.CsvReader(stream, extra_aliases=META_ALIASES):
        yield _meta_from(row)


def _playlist_meta(ctx: AdapterContext) -> dict[str, dict[str, Any]]:
    """Titles, ids and visibility from the newer Takeout's ``playlists.csv`` (by normalized title)."""
    found: dict[str, dict[str, Any]] = {}
    for page in hc.walk_files(ctx, None, _is_playlist_meta, _meta_parser):
        for item in page.records:
            if isinstance(item, dict) and item.get("title") and len(found) < MAX_PLAYLIST_META:
                found.setdefault(search_key(item["title"]), item)
    return found


def _preamble(stream: IO[bytes]) -> dict[str, Any] | None:
    """The older per-playlist CSV starts with a block describing the playlist (``Playlist Id,…,Title,…``), a blank
    line, then the videos. Reads that block (leaving the stream at the video header); None for the newer layout."""
    peek = getattr(stream, "peek", None)
    head = peek(4096)[:4096] if callable(peek) else b""
    first = head.split(b"\n", 1)[0].decode("utf-8-sig", errors="replace").lower()
    if "playlist id" not in first or "video id" in first:
        return None
    lines: list[str] = []
    while True:
        line = stream.readline(64 * 1024)
        if not line or not line.strip():
            break
        lines.append(line.decode("utf-8-sig", errors="replace"))
        if len(lines) > 20:
            break
    rows = list(csv.reader(io.StringIO("".join(lines))))
    if len(rows) < 2:
        return {}
    named: dict[str, str] = {}
    for header, value in zip(rows[0], rows[1], strict=False):
        canonical = _canonical(header, META_ALIASES)
        if canonical and canonical not in named:
            named[canonical] = value.strip()
    return _meta_from(named)


def _playlist_parser(source_user_id: str, meta: dict[str, dict[str, Any]]) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        file_title = ec.basename(name)[: -len(".csv")]
        if file_title.lower().endswith("-videos"):
            file_title = file_title[: -len("-videos")]
        info = _preamble(stream)
        if info is None:
            info = meta.get(search_key(file_title), {})
        title = info.get("title") or hc.text(file_title, rec.NAME_MAX) or "YouTube playlist"
        items: list[rec.PlaylistItem] = []
        for row in parsing.CsvReader(stream, extra_aliases=PLAYLIST_ALIASES):
            vid = (row.get("video_id") or "").strip()
            if not _VIDEO_ID.match(vid):
                continue
            items.append(rec.PlaylistItem(track=hc.track(None, provider_ids={"youtube": vid}), position=len(items),
                                          added_at=hc.utc_from_iso(row.get("added_at"))))  # fmt: skip
        key = (f"playlist:{info['playlist_id']}" if info.get("playlist_id")
               else f"playlist-file:{search_key(file_title) or hc.stable_id(file_title)}")  # fmt: skip
        yield rec.PlaylistRecord(source_id=rec.source_key(key), name=title, source_user_id=source_user_id,
                                 description=info.get("description"), items=items,
                                 visibility=info.get("visibility") or "unknown", created_at=info.get("created_at"),
                                 updated_at=info.get("updated_at"))  # fmt: skip

    return parse


def _library_parser(source_user_id: str) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        for row in parsing.CsvReader(stream, extra_aliases=SONG_ALIASES):
            vid = (row.get("video_id") or "").strip()
            vid = vid if _VIDEO_ID.match(vid) else ""
            title, artist = hc.text(row.get("title")), hc.text(row.get("artist"), rec.NAME_MAX)
            if not title and not vid:
                continue
            track = hc.track(title, [artist] if artist else [], row.get("album"),
                             duration_ms=_duration_ms(row.get("duration")),
                             provider_ids={"youtube": vid} if vid else None)  # fmt: skip
            yield rec.FavoriteRecord(source_id=track.source_id, kind="track", source_user_id=source_user_id,
                                     track=track)  # fmt: skip

    return parse


class TakeoutYoutubeAdapter(BaseAdapter):
    id: ClassVar[str] = "takeout_youtube"
    name: ClassVar[str] = "YouTube Music (Google Takeout)"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = "Google Takeout exports of YouTube and YouTube Music"
    categories: ClassVar[dict[str, Support]] = {
        "playlists": partial(
            "Entries are YouTube video ids: they match only recordings Sonara can identify. " + UNDOCUMENTED
        ),
        "favorites": partial("Songs in your YouTube Music library. " + UNDOCUMENTED),
        "history": partial(
            "From watch history entries marked YouTube Music; how long you listened isn't in the export. "
            + UNDOCUMENTED
        ),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip", "json", "csv")
    limitations: ClassVar[tuple[str, ...]] = (
        UNDOCUMENTED,
        'YouTube Music plays are told apart from other YouTube videos by the "YouTube Music" marker in the watch '
        "history (community-documented).",
        "Every YouTube Music history entry counts as a play: the export doesn't say how long you listened.",
        "The watch history is read as JSON only (choose JSON for your history in Takeout).",
        "Files are recognized by their English names (watch-history.json, the playlists folder, music library "
        "songs.csv).",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        'A Google Takeout ZIP of "YouTube and YouTube Music" with the history in JSON, or its files with their '
        "original names.",
    )
    built: ClassVar[bool] = True

    def _found(self, ctx: AdapterContext) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {"history": [], "history_html": [], "playlists": [], "favorites": []}
        for name in ec.parts(ctx):
            if _is_history_json(name):
                found["history"].append(name)
            elif _is_history(name):
                found["history_html"].append(name)
            elif _is_playlist(name):
                found["playlists"].append(name)
            elif _is_library(name):
                found["favorites"].append(name)
        return found

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        if not ctx.uploads:
            return ConnectionResult(
                ok=False, detail="Upload your Google Takeout export of YouTube and YouTube Music."
            )
        found = self._found(ctx)
        parts = []
        if found["history"]:
            parts.append("watch history")
        if found["playlists"]:
            parts.append(f"{len(found['playlists'])} playlists")
        if found["favorites"]:
            parts.append("music library songs")
        if not parts:
            detail = HTML_REFUSED if found["history_html"] else (
                "No YouTube Music files found. Expected history/watch-history.json, playlists/*.csv or music "
                "library songs.csv.")  # fmt: skip
            return ConnectionResult(ok=False, detail=detail)
        return ConnectionResult(ok=True, detail="Found " + ", ".join(parts) + ".")

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = super().capabilities(ctx)
        if not ctx.uploads:
            return report
        found = self._found(ctx)
        if not found["history"]:
            report.categories["history"] = unsupported(
                HTML_REFUSED if found["history_html"] else "This Takeout has no YouTube watch history."
            )
        if not found["playlists"]:
            report.categories["playlists"] = unsupported("This Takeout has no YouTube playlists.")
        if not found["favorites"]:
            report.categories["favorites"] = unsupported(
                "This Takeout has no YouTube Music library songs file."
            )
        return report

    def _reader(self, ctx: AdapterContext, category: str,
                source_user_id: str) -> tuple[hc.SelectFn, hc.ParseFn] | None:  # fmt: skip
        if category == "history":
            return _is_history, _history_parser(source_user_id)
        if category == "playlists":
            return _is_playlist, _playlist_parser(source_user_id, _playlist_meta(ctx))
        if category == "favorites":
            return _is_library, _library_parser(source_user_id)
        return None

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        reader = self._reader(ctx, category, "")
        if reader is None:
            return CategoryEstimate(
                category=category, unavailable="A YouTube Takeout export doesn't hold this."
            )
        select, parse = reader
        files = [ec.basename(n) for n in ec.parts(ctx) if select(n)]
        estimate = ec.tally_estimate(category, ec.tally(ctx, select, parse), files)
        estimate.warnings.insert(0, UNDOCUMENTED)
        return estimate

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        reader = self._reader(ctx, category, source_user_id)
        if reader is None:
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        select, parse = reader
        yield from hc.walk_files(ctx, cursor, select, parse)


ADAPTERS = (TakeoutYoutubeAdapter(),)
