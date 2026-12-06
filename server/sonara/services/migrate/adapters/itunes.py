"""iTunes, Music for macOS and MusicBee library XML (``itunes_xml``; builder ML, decisions §13).

Contract: an uploaded XML property list (``Export Library``; MusicBee's iTunes-formatted XML), read with the
defusedxml-guarded streaming reader (``parsing.iter_xml``; ``plistlib`` only after ``parsing.check_xml``). Tracks
(Persistent ID as source id, ``Location`` file URLs mapped through ``paths.map``), Play Count/Skip Count/Play Date UTC
as ``AggregateRecord`` (never events), Rating 0-100 as ``RatingRecord(scale_max=100)``, Loved/Favorited as
``FavoriteRecord``, playlists with folders (Parent Persistent ID) as ``PlaylistRecord``, smart playlists as snapshots;
Master/Distinguished playlists skipped; cloud, DRM and remote entries are references only.

How it reads: the XML is streamed once (elements are dropped as soon as they're read, so a library of any size uses
little memory) into an SQLite index in the migration's temporary folder (``cleanup.temp_dir()``; rebuilt when the
upload changes, removed by the cleanup pass). Every category then reads pages from the index with a cursor, so a
resumed job continues where it stopped.

* ``library``: one ``TrackRecord`` per music track. ``path`` is the file the old computer had (path mappings translate
  it); Apple Music cloud, protected (DRM) and remote (stream) items carry no path: they're references for matching,
  never audio. Podcasts, audiobooks, videos, TV shows and movies are left out (counted in the preview).
* ``favorites``: tracks marked Loved (Favorited in newer versions), and albums marked Album Loved. Disliked items have
  no Sonara counterpart and are only counted.
* ``ratings``: ``Rating`` 0-100 on tracks (20 per star) unless the app computed it (``Rating Computed``: the album's
  rating shown on its tracks); album ratings are passed on as album ratings, which Sonara reports as unsupported.
* ``play_counts``: Play Count, Skip Count, Play Date UTC and Skip Date as totals (``AggregateRecord``): the file has
  no individual plays, and none are invented.
* ``playlists``: ordered, duplicates kept, in their folders (Parent Persistent ID). The library itself (Master),
  the app's built-in lists (Distinguished Kind: Music, Podcasts, Purchased…) and hidden lists are skipped.
* ``smart_playlists``: their current tracks as snapshots (the ``Smart Criteria`` blob is undocumented).

MusicBee writes this file in its interface language; a file whose keys aren't English is refused with that hint.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, ClassVar

from sonara.services.library.text import fold
from sonara.services.migrate import cleanup
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    ConnectionResult,
    Media,
    Page,
    Scope,
    Support,
    full,
    partial,
    unsupported,
)
from sonara.services.migrate.adapters.files import Upload, file_url_path, uploads_of
from sonara.services.migrate.adapters.module import InvalidRecord
from sonara.services.migrate.base import UnreadableFile
from sonara.services.migrate.parsing import iter_xml

INDEX_VERSION = 1
PAGE_SIZE = 1000
PAGE_PLAYLISTS = 20
PAGE_PLAYLIST_ITEMS = 5000
HEAD_BYTES = 256 * 1024
INSERT_CHUNK = 2000
NON_MUSIC_KEYS = ("Podcast", "Movie", "TV Show", "iTunesU", "Has Video", "Music Video")
_SCALARS = frozenset({"string", "integer", "real", "date", "true", "false", "data"})
_VERSION = re.compile(rb"<key>Application Version</key>\s*<string>([^<]{1,60})</string>")
_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE tracks (rowid INTEGER PRIMARY KEY, track_id INTEGER, source_id TEXT NOT NULL, music INTEGER NOT NULL,
    loved INTEGER NOT NULL, album_loved INTEGER NOT NULL, rating INTEGER, album_rating INTEGER, plays INTEGER NOT NULL,
    album_key TEXT, data TEXT NOT NULL);
CREATE INDEX tracks_track_id ON tracks (track_id);
CREATE TABLE playlists (rowid INTEGER PRIMARY KEY, persistent_id TEXT, parent_id TEXT, name TEXT, folder INTEGER,
    smart INTEGER, skip TEXT, items INTEGER, data TEXT NOT NULL);
CREATE TABLE playlist_items (playlist INTEGER NOT NULL, position INTEGER NOT NULL, track_id INTEGER NOT NULL,
    PRIMARY KEY (playlist, position));
"""


# --- streaming property list reader ---------------------------------------------------------------------------------


class _Frame:
    __slots__ = ("index", "key", "kind", "path", "value")

    def __init__(self, kind: str, path: tuple[Any, ...], value: dict[str, Any] | list[Any] | None) -> None:
        self.kind, self.path, self.value = kind, path, value
        self.key: str | None = None
        self.index = 0

    def put(self, value: Any) -> None:
        if isinstance(self.value, dict) and self.key is not None:
            self.value[self.key] = value
        elif isinstance(self.value, list):
            self.value.append(value)

    def advance(self) -> None:
        if self.kind == "dict":
            self.key = None
        else:
            self.index += 1


def _scalar(tag: str, text: str | None) -> Any:
    if tag == "true":
        return True
    if tag == "false":
        return False
    if tag == "data":
        return True  # blobs (artwork, smart criteria) are never kept: only that they're there
    value = (text or "").strip() if tag != "string" else (text or "")
    try:
        if tag == "integer":
            return int(value)
        if tag == "real":
            return float(value)
        if tag == "date":
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None
    return value


def read_plist(stream: IO[bytes]) -> Iterator[tuple[str, Any, Any]]:
    """``("header", key, value)`` for the top-level values, ``("track", None, dict)`` per track and
    ``("playlist", None, dict)`` per playlist, streamed (only one track or playlist is held at a time)."""
    stack: list[_Frame] = []
    elements: list[Any] = []
    first = True
    for event, element in iter_xml(stream, events=("start", "end")):
        tag = element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""
        if event == "start":
            if first and tag != "plist":
                raise UnreadableFile("This XML file isn't a property list (an iTunes or Music library export).",
                                     details={"reason": "malformed"})  # fmt: skip
            first = False
            elements.append(element)
            if tag in ("dict", "array"):
                parent = stack[-1] if stack else None
                path: tuple[Any, ...] = (
                    ()
                    if parent is None
                    else (*parent.path, parent.key if parent.kind == "dict" else parent.index)
                )
                keep = len(path) >= 2 and path[0] in ("Tracks", "Playlists")
                stack.append(_Frame(tag, path, ({} if tag == "dict" else []) if keep else None))  # fmt: skip
            continue
        elements.pop()
        if elements:
            with contextlib.suppress(ValueError):
                elements[-1].remove(element)  # finished elements never pile up under their parent
        if tag == "key":
            if stack and stack[-1].kind == "dict":
                stack[-1].key = element.text or ""
            continue
        if tag in ("dict", "array"):
            frame = stack.pop()
            parent = stack[-1] if stack else None
            if frame.value is not None and len(frame.path) == 2:
                yield ("track" if frame.path[0] == "Tracks" else "playlist"), None, frame.value
            elif frame.value is not None and parent is not None:
                parent.put(frame.value)
            if parent is not None:
                parent.advance()
            continue
        if tag in _SCALARS and stack:
            parent = stack[-1]
            value = _scalar(tag, element.text)
            if parent.value is not None:
                parent.put(value)
            elif not parent.path and parent.kind == "dict" and parent.key is not None:
                yield "header", parent.key, value
            parent.advance()


# --- normalizing ----------------------------------------------------------------------------------------------------


def file_path(location: str | None) -> str | None:
    """The local path of a ``file://`` URL as the old computer had it (``C:/Music/…``, ``/Users/…``, UNC
    ``//server/share/…``); None for anything else."""
    return file_url_path(location)


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _availability(d: dict[str, Any], location: str | None) -> str:
    kind = str(d.get("Kind") or "").lower()
    if d.get("Protected") is True or "protected" in kind:
        return "protected"
    if d.get("Apple Music") is True or str(d.get("Track Type") or "") == "Remote":
        return "cloud"
    if str(d.get("Track Type") or "") == "URL" or (location and not location.lower().startswith("file:")):
        return "remote"
    return "file" if location else "missing"


def _not_music(d: dict[str, Any]) -> str | None:
    for key in NON_MUSIC_KEYS:
        if d.get(key) is True:
            return key
    kind = str(d.get("Kind") or "").lower()
    if "book" in kind or "audible" in kind:
        return "Audiobook"
    if "video" in kind or "movie" in kind:
        return "Video"
    return None


def track_row(d: dict[str, Any]) -> dict[str, Any] | None:
    """One track of the plist as the index stores it (None without a Track ID)."""
    track_id = _int(d.get("Track ID"))
    if track_id is None:
        return None
    persistent = rec.text(d.get("Persistent ID"), rec.ID_MAX)
    location = d.get("Location") if isinstance(d.get("Location"), str) else None
    availability = _availability(d, location)
    play_count, skip_count = _int(d.get("Play Count")) or 0, _int(d.get("Skip Count")) or 0
    rating = _int(d.get("Rating"))
    album_rating = _int(d.get("Album Rating"))
    data = {
        "title": rec.text(d.get("Name")), "artist": rec.text(d.get("Artist")),
        "album_artist": rec.text(d.get("Album Artist")), "album": rec.text(d.get("Album")),
        "composer": rec.text(d.get("Composer")), "genre": rec.text(d.get("Genre"), 100),
        "track_number": _int(d.get("Track Number")), "disc_number": _int(d.get("Disc Number")),
        "year": _int(d.get("Year")), "duration_ms": _int(d.get("Total Time")), "size": _int(d.get("Size")),
        "added": _iso(d.get("Date Added")), "kind": rec.text(d.get("Kind"), 100), "availability": availability,
        "path": file_path(location) if availability == "file" else None, "play_count": play_count,
        "skip_count": skip_count, "played": _iso(d.get("Play Date UTC")), "skipped": _iso(d.get("Skip Date")),
        "rating": rating, "rating_computed": d.get("Rating Computed") is True, "album_rating": album_rating,
        "album_rating_computed": d.get("Album Rating Computed") is True, "disliked": d.get("Disliked") is True,
        "not_music": _not_music(d),
    }  # fmt: skip
    album, album_artist = (
        rec.text(d.get("Album")),
        rec.text(d.get("Album Artist")) or rec.text(d.get("Artist")),
    )
    album_key = f"{fold(album)}\x1f{fold(album_artist or '')}" if album else None
    music = data["not_music"] is None
    return {"track_id": track_id, "source_id": persistent or f"track-id:{track_id}", "music": int(music),
            "loved": int(music and (d.get("Loved") is True or d.get("Favorited") is True)),
            "album_loved": int(music and d.get("Album Loved") is True and album_key is not None),
            "rating": rating if music and rating and rating > 0 and not data["rating_computed"] else None,
            "album_rating": album_rating if music and album_rating and album_rating > 0
            and not data["album_rating_computed"] and album_key else None,
            "plays": int(music and (play_count > 0 or skip_count > 0)), "album_key": album_key,
            "data": json.dumps(data, separators=(",", ":"))}  # fmt: skip


def playlist_row(d: dict[str, Any]) -> tuple[dict[str, Any], list[int]]:
    items = [i.get("Track ID") for i in d.get("Playlist Items") or [] if isinstance(i, dict)]
    track_ids = [t for t in items if isinstance(t, int) and not isinstance(t, bool)]
    skip = None
    if d.get("Master") is True:
        skip = "library"
    elif d.get("Distinguished Kind") is not None:
        skip = "built_in"
    elif d.get("Visible") is False:
        skip = "hidden"
    data = {
        "description": rec.text(d.get("Description"), rec.DESCRIPTION_MAX),
        "playlist_id": _int(d.get("Playlist ID")),
    }
    return ({"persistent_id": rec.text(d.get("Playlist Persistent ID"), rec.ID_MAX),
             "parent_id": rec.text(d.get("Parent Persistent ID"), rec.ID_MAX),
             "name": rec.text(d.get("Name"), rec.NAME_MAX) or "Playlist", "folder": int(d.get("Folder") is True),
             "smart": int(d.get("Smart Info") is True or d.get("Smart Criteria") is True), "skip": skip,
             "items": len(track_ids), "data": json.dumps(data, separators=(",", ":"))}, track_ids)  # fmt: skip


def _build(xml: Path, target: Path) -> None:
    conn = sqlite3.connect(target)
    try:
        conn.executescript(_SCHEMA)
        header: dict[str, Any] = {}
        seen_tracks = seen_playlists = False
        tracks: list[dict[str, Any]] = []

        def flush() -> None:
            conn.executemany("INSERT INTO tracks (track_id, source_id, music, loved, album_loved, rating, album_rating, "
                             "plays, album_key, data) VALUES (:track_id, :source_id, :music, :loved, :album_loved, "
                             ":rating, :album_rating, :plays, :album_key, :data)", tracks)  # fmt: skip
            tracks.clear()

        with xml.open("rb") as stream:
            for kind, key, value in read_plist(stream):
                if kind == "header":
                    if isinstance(value, str | int | float | bool | datetime):
                        header[str(key)[:100]] = value.isoformat() if isinstance(value, datetime) else value
                elif kind == "track":
                    seen_tracks = True
                    row = track_row(value)
                    if row is not None:
                        tracks.append(row)
                        if len(tracks) >= INSERT_CHUNK:
                            flush()
                else:
                    if tracks:
                        flush()
                    seen_playlists = True
                    playlist, items = playlist_row(value)
                    cursor = conn.execute("INSERT INTO playlists (persistent_id, parent_id, name, folder, smart, skip, "
                                          "items, data) VALUES (:persistent_id, :parent_id, :name, :folder, :smart, "
                                          ":skip, :items, :data)", playlist)  # fmt: skip
                    rowid = cursor.lastrowid
                    conn.executemany("INSERT INTO playlist_items (playlist, position, track_id) VALUES (?, ?, ?)",
                                     ((rowid, n, t) for n, t in enumerate(items)))  # fmt: skip
        if tracks:
            flush()
        if not seen_tracks and not seen_playlists and "Tracks" not in header:
            raise UnreadableFile("This property list isn't an iTunes or Music library: it has no Tracks or Playlists. "
                                 "MusicBee writes the file in its interface language; switch it to English before "
                                 "exporting.", details={"reason": "malformed"})  # fmt: skip
        conn.executemany("INSERT INTO meta (key, value) VALUES (?, ?)",
                         [("header", json.dumps(header, default=str)), ("version", str(INDEX_VERSION))])  # fmt: skip
        conn.commit()
    finally:
        conn.close()


def index_path(upload: Upload) -> Path:
    """The upload's index, built on first use (and again after the upload or the index format changes)."""
    stat = upload.path.stat()
    key = hashlib.sha256(f"{INDEX_VERSION}:{upload.id}:{upload.path}:{stat.st_size}:{stat.st_mtime_ns}".encode()
                         ).hexdigest()[:24]  # fmt: skip
    folder = cleanup.temp_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"itunes-{key}.sqlite"
    if target.is_file():
        with contextlib.suppress(OSError):
            os.utime(target)  # in use: the cleanup pass keeps it
        return target
    building = folder / f"itunes-{key}-{uuid.uuid4().hex}.building"
    try:
        _build(upload.path, building)
        try:
            os.replace(building, target)
        except OSError:
            if not target.is_file():
                raise
    finally:
        with contextlib.suppress(OSError):
            building.unlink()
    return target


class _Index:
    """One upload's index, opened read-only for one operation."""

    def __init__(self, upload: Upload) -> None:
        self.upload = upload
        self.conn = sqlite3.connect(f"{index_path(upload).resolve().as_uri()}?mode=ro", uri=True)
        raw = self.conn.execute("SELECT value FROM meta WHERE key = 'header'").fetchone()
        self.header: dict[str, Any] = json.loads(raw[0]) if raw else {}
        self._folders: dict[str, tuple[str, str | None]] | None = None

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> _Index:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def scalar(self, sql: str, *args: Any) -> int:
        row = self.conn.execute(sql, args).fetchone()
        return int(row[0] or 0) if row else 0

    @property
    def as_of(self) -> datetime:
        raw = self.header.get("Date")
        with contextlib.suppress(TypeError, ValueError):
            parsed = datetime.fromisoformat(str(raw))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        return datetime.fromtimestamp(self.upload.path.stat().st_mtime, UTC)

    def folder_path(self, parent: str | None) -> list[str]:
        if self._folders is None:
            self._folders = {pid: (name, par) for pid, name, par in self.conn.execute(
                "SELECT persistent_id, name, parent_id FROM playlists WHERE folder = 1 AND persistent_id IS NOT NULL")}  # fmt: skip
        out: list[str] = []
        seen: set[str] = set()
        while parent and parent in self._folders and parent not in seen and len(out) < 32:
            seen.add(parent)
            name, parent = self._folders[parent]
            out.append(name)
        return list(reversed(out))


def _dt(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    with contextlib.suppress(ValueError):
        return datetime.fromisoformat(value)
    return None


def track_record(source_id: str, data: dict[str, Any]) -> rec.TrackRecord:
    extra: dict[str, Any] = {"availability": data.get("availability")}
    if data.get("kind"):
        extra["kind"] = data["kind"]
    if data.get("composer"):
        extra["composer"] = data["composer"]
    path = data.get("path") if data.get("availability") == "file" else None
    return rec.TrackRecord(source_id=source_id, title=data.get("title"),
                           artists=[data["artist"]] if data.get("artist") else [], album=data.get("album"),
                           album_artist=data.get("album_artist"), track_number=data.get("track_number"),
                           disc_number=data.get("disc_number"), duration_ms=data.get("duration_ms"),
                           year=data.get("year") if isinstance(data.get("year"), int) and data["year"] > 0 else None,
                           path=path, size_bytes=data.get("size") if path else None,
                           genres=[data["genre"]] if data.get("genre") else [], added_at=_dt(data.get("added")),
                           extra=extra)  # fmt: skip


# --- the adapter ----------------------------------------------------------------------------------------------------


def _libraries(ctx: AdapterContext) -> list[Upload]:
    """The uploads that are XML property lists (binary ones are refused: export the library as XML)."""
    out = []
    for upload in uploads_of(ctx):
        if upload.kind not in ("xml", "plist", "unknown", "text"):
            continue
        with upload.path.open("rb") as stream:
            head = stream.read(HEAD_BYTES)
        if head.startswith(b"bplist00") or b"<plist" not in head[:4096].lower():
            continue
        out.append(upload)
    return out


def _version(upload: Upload) -> str | None:
    with upload.path.open("rb") as stream:
        found = _VERSION.search(stream.read(HEAD_BYTES))
    return found.group(1).decode("utf-8", "replace").strip() if found else None


class ItunesXmlAdapter(BaseAdapter):
    id: ClassVar[str] = "itunes_xml"
    name: ClassVar[str] = "iTunes or Music library (XML)"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal", "server")
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = (
        "Music for macOS and iTunes XML exports; MusicBee's iTunes-formatted XML"
    )
    categories: ClassVar[dict[str, Support]] = {
        "library": partial("Tracks are references to files by path: the files come through path mappings."),
        "playlists": full(),
        "smart_playlists": partial(
            "Smart playlists come as their current tracks: this source doesn't expose the rules."
        ),
        "favorites": full(),
        "ratings": full(),
        "play_counts": full(),
        "history": unsupported("The library file keeps counts and last-played dates, not individual plays."),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("xml",)
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = (
        "Apple Music cloud and protected tracks are references only: no audio is imported.",
        "Podcasts, audiobooks, videos, TV shows and movies are left out.",
        "Disliked items have no counterpart in Sonara and aren't imported.",
    )
    built: ClassVar[bool] = True

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        libraries = _libraries(ctx)
        if not libraries:
            return ConnectionResult(ok=False, detail="Upload the library as XML: in Music for macOS, File > Library > "
                                                     "Export Library; in MusicBee, the iTunes-formatted XML file.")  # fmt: skip
        try:
            with _Index(libraries[0]) as index:
                tracks = index.scalar("SELECT COUNT(*) FROM tracks WHERE music = 1")
                playlists = index.scalar("SELECT COUNT(*) FROM playlists WHERE folder = 0 AND skip IS NULL")
        except UnreadableFile as exc:
            return ConnectionResult(ok=False, detail=exc.message)
        version = _version(libraries[0])
        return ConnectionResult(ok=True, version=version,
                                detail=f"Library: {tracks:,} tracks and {playlists:,} playlists.")  # fmt: skip

    def detect_version(self, ctx: AdapterContext) -> str | None:
        libraries = _libraries(ctx)
        return _version(libraries[0]) if libraries else None

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category not in self.categories or not self.categories[category].runnable():
            reason = self.categories[category].reason if category in self.categories else None
            return CategoryEstimate(
                category=category, unavailable=reason or "This library file doesn't hold it."
            )
        libraries = _libraries(ctx)
        if not libraries:
            return CategoryEstimate(
                category=category, unavailable="No iTunes or Music library XML is uploaded."
            )
        out = CategoryEstimate(category=category, records=0)
        details: dict[str, int] = {}

        def add(key: str, value: int) -> None:
            details[key] = details.get(key, 0) + value

        try:
            for upload in libraries:
                with _Index(upload) as index:
                    self._count(index, category, out, add)
        except UnreadableFile as exc:
            return CategoryEstimate(category=category, unavailable=exc.message)
        out.details = dict(details)
        self._warn(category, out, details)
        return out

    @staticmethod
    def _count(index: _Index, category: str, out: CategoryEstimate, add: Any) -> None:
        q = index.scalar
        if category == "library":
            out.records = (out.records or 0) + q("SELECT COUNT(*) FROM tracks WHERE music = 1")
            for availability in ("file", "cloud", "protected", "remote", "missing"):
                add(availability, q("SELECT COUNT(*) FROM tracks WHERE music = 1 AND "
                                    "json_extract(data, '$.availability') = ?", availability))  # fmt: skip
            add("not_music", q("SELECT COUNT(*) FROM tracks WHERE music = 0"))
            add("without_persistent_id", q("SELECT COUNT(*) FROM tracks WHERE source_id LIKE 'track-id:%'"))
        elif category == "favorites":
            tracks = q("SELECT COUNT(*) FROM tracks WHERE loved = 1")
            albums = q("SELECT COUNT(DISTINCT album_key) FROM tracks WHERE album_loved = 1")
            out.records = (out.records or 0) + tracks + albums
            add("tracks", tracks)
            add("albums", albums)
            add("disliked", q("SELECT COUNT(*) FROM tracks WHERE json_extract(data, '$.disliked') = 1"))
        elif category == "ratings":
            tracks = q("SELECT COUNT(*) FROM tracks WHERE rating IS NOT NULL")
            albums = q("SELECT COUNT(DISTINCT album_key) FROM tracks WHERE album_rating IS NOT NULL")
            out.records = (out.records or 0) + tracks + albums
            out.unsupported = (out.unsupported or 0) + albums
            add("tracks", tracks)
            add("albums", albums)
            add("computed", q("SELECT COUNT(*) FROM tracks WHERE music = 1 AND "
                              "json_extract(data, '$.rating_computed') = 1"))  # fmt: skip
        elif category == "play_counts":
            out.records = (out.records or 0) + q("SELECT COUNT(*) FROM tracks WHERE plays = 1")
            add("plays", q("SELECT SUM(json_extract(data, '$.play_count')) FROM tracks WHERE plays = 1"))
            add("skips", q("SELECT SUM(json_extract(data, '$.skip_count')) FROM tracks WHERE plays = 1"))
        else:
            smart = 1 if category == "smart_playlists" else 0
            out.records = (out.records or 0) + q(
                "SELECT COUNT(*) FROM playlists WHERE folder = 0 AND skip IS NULL AND smart = ?", smart
            )
            add(
                "entries",
                q("SELECT SUM(items) FROM playlists WHERE folder = 0 AND skip IS NULL AND smart = ?", smart),
            )
            add("left_out", q("SELECT COUNT(*) FROM playlist_items i JOIN playlists p ON p.rowid = i.playlist JOIN "
                              "tracks t ON t.track_id = i.track_id WHERE p.folder = 0 AND p.skip IS NULL AND "
                              "p.smart = ? AND t.music = 0", smart))  # fmt: skip
            if not smart:
                add("folders", q("SELECT COUNT(*) FROM playlists WHERE folder = 1"))
                add(
                    "built_in_skipped",
                    q("SELECT COUNT(*) FROM playlists WHERE skip IS NOT NULL AND folder = 0"),
                )

    @staticmethod
    def _warn(category: str, out: CategoryEstimate, d: dict[str, int]) -> None:
        if category == "library":
            refs = d.get("cloud", 0) + d.get("protected", 0) + d.get("remote", 0)
            if refs:
                out.warnings.append(f"{refs:,} track(s) are Apple Music cloud, protected (DRM) or streamed items: "
                                    "they're kept as references for matching, and no audio is imported.")  # fmt: skip
            if d.get("missing"):
                out.warnings.append(f"{d['missing']:,} track(s) have no file location in the export.")
            if d.get("not_music"):
                out.warnings.append(f"{d['not_music']:,} podcast, audiobook or video item(s) are left out.")
            if d.get("without_persistent_id"):
                out.warnings.append("Some tracks have no Persistent ID: a later export of the same library may not be "
                                    "recognized as the same tracks.")  # fmt: skip
        elif category == "favorites" and d.get("disliked"):
            out.warnings.append(
                f"{d['disliked']:,} disliked item(s) aren't imported: Sonara has no dislikes."
            )
        elif category == "ratings":
            if d.get("albums"):
                out.warnings.append(
                    f"{d['albums']:,} album rating(s) can't be imported: Sonara rates tracks only."
                )
            if d.get("computed"):
                out.warnings.append(
                    f"{d['computed']:,} rating(s) the app computed from album ratings are left out."
                )
        elif category == "play_counts":
            out.warnings.append("Play counts and last-played dates are imported as totals per track: the file has no "
                                "individual plays, so none are added to your listening history.")  # fmt: skip
        elif category in ("playlists", "smart_playlists"):
            if d.get("left_out"):
                out.warnings.append(
                    f"{d['left_out']:,} playlist entr(ies) are podcasts or videos and are left out."
                )
            if category == "smart_playlists" and out.records:
                out.warnings.append("Smart playlists come as snapshots of their current tracks: the file doesn't hold "
                                    "their rules in a readable form.")  # fmt: skip

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category not in self.categories or not self.categories[category].runnable():
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        libraries = _libraries(ctx)
        start = int((cursor or {}).get("upload", 0))
        for number in range(start, len(libraries)):
            position = dict(cursor or {}) if number == start else {}
            try:
                index = _Index(libraries[number])
            except UnreadableFile as exc:
                yield Page(records=[InvalidRecord(exc.message)],
                           cursor={"upload": number + 1} if number + 1 < len(libraries) else None)  # fmt: skip
                continue
            with index:
                for records, after in self._pages(index, category, position, source_user_id):
                    if after is None:
                        following = {"upload": number + 1} if number + 1 < len(libraries) else None
                    else:
                        following = {"upload": number, **after}
                    yield Page(records=records, cursor=following)

    def _pages(self, index: _Index, category: str, position: dict[str, Any], user: str
               ) -> Iterator[tuple[list[Any], dict[str, Any] | None]]:  # fmt: skip
        if category in ("playlists", "smart_playlists"):
            yield from self._playlist_pages(index, 1 if category == "smart_playlists" else 0, position, user)
            return
        phases = {"library": ("tracks",), "play_counts": ("tracks",), "favorites": ("tracks", "albums"),
                  "ratings": ("tracks", "albums")}[category]  # fmt: skip
        phase = position.get("phase", phases[0])
        after = int(position.get("after", 0))
        while True:
            rows = self._rows(index, category, phase, after)
            records = [
                r for r in (self._record(index, category, phase, row, user) for row in rows) if r is not None
            ]
            if len(rows) == PAGE_SIZE:
                after = int(rows[-1][0])
                yield records, {"phase": phase, "after": after}
                continue
            later = phases.index(phase) + 1
            if later < len(phases):
                phase, after = phases[later], 0
                yield records, {"phase": phase, "after": 0}
                continue
            yield records, None
            return

    @staticmethod
    def _rows(index: _Index, category: str, phase: str, after: int) -> list[tuple[Any, ...]]:
        if phase == "albums":
            column = "album_loved = 1" if category == "favorites" else "album_rating IS NOT NULL"
            return index.conn.execute(
                f"SELECT MIN(rowid) AS first, album_key, album_rating, data FROM tracks WHERE {column} "  # noqa: S608
                "GROUP BY album_key HAVING first > ? ORDER BY first LIMIT ?", (after, PAGE_SIZE)).fetchall()  # fmt: skip
        where = {"library": "music = 1", "play_counts": "plays = 1", "favorites": "loved = 1",
                 "ratings": "rating IS NOT NULL"}[category]  # fmt: skip
        return index.conn.execute(f"SELECT rowid, source_id, rating, data FROM tracks WHERE {where} AND rowid > ? "  # noqa: S608
                                  "ORDER BY rowid LIMIT ?", (after, PAGE_SIZE)).fetchall()  # fmt: skip

    @staticmethod
    def _record(index: _Index, category: str, phase: str, row: tuple[Any, ...], user: str) -> Any:
        data = json.loads(row[3])
        if phase == "albums":
            name = data.get("album") or ""
            artist = data.get("album_artist") or data.get("artist")
            key = "album:" + hashlib.sha1(str(row[1]).encode("utf-8")).hexdigest()[:24]  # noqa: S324 - an id, not a secret
            if category == "favorites":
                return rec.FavoriteRecord(source_id=f"loved-{key}", kind="album", source_user_id=user, name=name,
                                          artist=artist)  # fmt: skip
            return rec.RatingRecord(source_id=f"rating-{key}", value=float(row[2]), scale_max=100, scale_min=0,
                                    kind="album", source_user_id=user, name=name)  # fmt: skip
        source_id = str(row[1])
        track = track_record(source_id, data)
        if category == "library":
            return track
        if category == "favorites":
            return rec.FavoriteRecord(
                source_id=f"loved:{source_id}", kind="track", source_user_id=user, track=track
            )
        if category == "ratings":
            return rec.RatingRecord(source_id=f"rating:{source_id}", value=float(row[2]), scale_max=100, scale_min=0,
                                    kind="track", source_user_id=user, track=track)  # fmt: skip
        return rec.AggregateRecord(source_key=f"plays:{source_id}", track=track, as_of=index.as_of,
                                   source_user_id=user, play_count=int(data.get("play_count") or 0),
                                   skip_count=int(data.get("skip_count") or 0),
                                   last_played_at=_dt(data.get("played")),
                                   last_skipped_at=_dt(data.get("skipped")))  # fmt: skip

    def _playlist_pages(self, index: _Index, smart: int, position: dict[str, Any], user: str
                        ) -> Iterator[tuple[list[Any], dict[str, Any] | None]]:  # fmt: skip
        after = int(position.get("after", 0))
        rows = index.conn.execute("SELECT rowid, persistent_id, parent_id, name, data FROM playlists WHERE folder = 0 "
                                  "AND skip IS NULL AND smart = ? AND rowid > ? ORDER BY rowid",
                                  (smart, after)).fetchall()  # fmt: skip
        page: list[Any] = []
        held = 0
        for number, (rowid, persistent, parent, name, raw) in enumerate(rows):
            items: list[rec.PlaylistItem] = []
            for position_, source_id, data in index.conn.execute(
                "SELECT i.position, t.source_id, t.data FROM playlist_items i JOIN tracks t ON t.track_id = i.track_id "
                "WHERE i.playlist = ? AND t.music = 1 ORDER BY i.position", (rowid,)):  # fmt: skip
                items.append(
                    rec.PlaylistItem(track=track_record(source_id, json.loads(data)), position=position_)
                )
            extra = json.loads(raw)
            page.append(rec.PlaylistRecord(source_id=persistent or f"playlist-row:{rowid}", name=name,
                                           source_user_id=user, description=extra.get("description"), items=items,
                                           folder_path=index.folder_path(parent), visibility="private",
                                           smart=bool(smart), extra={"format": "itunes"}))  # fmt: skip
            held += len(items)
            last = number == len(rows) - 1
            if not last and (len(page) >= PAGE_PLAYLISTS or held >= PAGE_PLAYLIST_ITEMS):
                yield page, {"after": rowid}
                page, held = [], 0
        yield page, None


ADAPTERS = (ItunesXmlAdapter(),)

__all__ = ["ADAPTERS", "ItunesXmlAdapter", "file_path", "index_path", "playlist_row", "read_plist", "track_record",
           "track_row"]  # fmt: skip
