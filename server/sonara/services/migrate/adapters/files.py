"""Playlist files (decisions §13, ``files``): uploaded playlist exports, for a person (``personal``) or an
administrator (``server``).

Formats (each detected from the upload's sniffed kind, its name and, for JSON and XML, its structure):

* **M3U / M3U8** with ``#EXTINF``, ``#PLAYLIST``, ``#EXTALB``, ``#EXTART`` and ``#EXTGENRE``; lines are UTF-8, or
  Windows-1252/Latin-1 when a line isn't (old M3U files).
* **PLS** (``[playlist]``, ``FileN``/``TitleN``/``LengthN``), **XSPF** v1 (defused XML: no entities, no external
  references), **JSPF** with the MusicBrainz extension (``added_at``, artist and release identifiers).
* **CSV/TSV** with the foundation's header aliases plus presets for Exportify, TuneMyMusic, Soundiiz, FreeYourMusic,
  MediaMonkey reports and Sonara's own export (:data:`~sonara.services.imports.parsers.CSV_PRESETS`); a ``Playlist``
  column splits one file into several playlists. The column mapping is previewed (:func:`columns`) and can be
  corrected per upload in the source's settings (``csv_columns``: ``{upload id: {column: header or null}}``).
* **Sonara's JSON export**, Spotify's account-data **Playlist1.json** (one file, many playlists) and plain text lists.
* **Navidrome ``.nsp``** smart playlists, for the ``smart_playlists`` category (translated by ``migrate/smart.py``).

Paths: what a file names is never opened. Absolute paths, UNC shares and ``file://`` URLs go to identity matching as
written (MA's path mappings translate them); relative ones are joined to the folder the playlists were in on the old
machine (source setting ``playlist_folder``) and are left unresolved, by path, without it.

Pages are one playlist part each: at most 10,000 entries (the playlist writer names further parts "Name (part 2)"),
so memory stays flat whatever the file's size. Cursor ``{"upload": i, "playlist": k, "part": n}``.
"""

from __future__ import annotations

import csv
import ntpath
import posixpath
import re
import time
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, ClassVar
from urllib.parse import unquote, urlsplit

from sqlalchemy import select

from sonara.models import MigrationUpload
from sonara.services.imports import parsers as p
from sonara.services.library.text import clean, fold
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    ConnectionResult,
    Page,
    Scope,
    Support,
    partial,
)
from sonara.services.migrate.adapters.module import InvalidRecord
from sonara.services.migrate.base import UnreadableFile
from sonara.services.migrate.parsing import (
    HEADER_ALIASES,
    CsvReader,
    iter_json_array,
    iter_xml,
    load_small_json,
)

# upload kinds (``uploads.sniff``) a playlist file can come as; the format is decided per file (:func:`detect`)
READABLE = ("m3u", "pls", "xspf", "jspf", "json", "csv", "tsv", "xml", "text", "nsp", "unknown")
FORMAT_LABELS = {"m3u": "M3U", "pls": "PLS", "xspf": "XSPF", "jspf": "JSPF", "sonara_json": "Sonara JSON export",
                 "spotify_json": "Spotify Playlist1.json", "csv": "CSV", "tsv": "TSV", "text": "Plain text list",
                 "nsp": "Navidrome smart playlist (.nsp)"}  # fmt: skip
PART_SIZE = 10_000  # services.playlists.MAX_ENTRIES: the writer splits longer playlists into parts
MAX_PLAYLISTS_PER_FILE = 1000
MAX_NSP_BYTES = 1024 * 1024
RULES_TEXT_MAX = 16_000
ESTIMATE_BUDGET_S = 10.0
_EXTENSIONS = {"m3u": "m3u", "m3u8": "m3u", "pls": "pls", "xspf": "xspf", "jspf": "jspf", "csv": "csv",
               "tsv": "tsv", "txt": "text", "nsp": "nsp"}  # fmt: skip
_WINDOWS_ABSOLUTE = re.compile(r"^(?:[a-zA-Z]:[\\/]|\\\\)")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


@dataclass(slots=True)
class Upload:
    """One of the source's ready uploads, in order (``id`` is None for a stand-in context without rows)."""

    index: int
    id: uuid.UUID | None
    path: Path
    kind: str
    filename: str

    @property
    def key(self) -> str:
        return f"upload:{self.id}" if self.id is not None else f"upload:{self.index}"

    @property
    def stem(self) -> str:
        name = self.filename.rsplit("/", 1)[-1]
        return (name.rsplit(".", 1)[0] if "." in name else name).strip()[:200] or f"Playlist {self.index + 1}"


@dataclass(slots=True)
class Detected:
    """What a file is: a format of :data:`FORMAT_LABELS`, or None with the reason it can't be read."""

    format: str | None
    reason: str | None = None


@dataclass(slots=True)
class FileCount:
    """A counting pass over one file (adapter estimate)."""

    playlists: int = 0
    entries: int = 0
    parts: int = 0
    relative_unresolved: int = 0
    names: list[str] = field(default_factory=list)


def uploads_of(ctx: AdapterContext) -> list[Upload]:
    """The source's ready uploads with their ids and names, in the order of ``ctx.uploads`` (the context skips
    uploads that aren't ready, so the rows are loaded here in the same order)."""
    rows: list[MigrationUpload] = []
    ids = list(ctx.source.upload_ids or []) if ctx.source is not None else []
    if ids and ctx.db is not None:
        found = {u.id: u for u in ctx.db.scalars(select(MigrationUpload).where(MigrationUpload.id.in_(ids)))}
        rows = [found[i] for i in ids if i in found and found[i].state == "ready" and found[i].stored_path]
    out = []
    for index, path in enumerate(ctx.uploads):
        row = rows[index] if index < len(rows) else None
        kind = ctx.upload_kinds[index] if index < len(ctx.upload_kinds) else "unknown"
        out.append(Upload(index=index, id=row.id if row is not None else None, path=path, kind=kind,
                          filename=row.filename if row is not None else path.name))  # fmt: skip
    return out


# --- detection ------------------------------------------------------------------------------------------------------


def _xml_root(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            for _, element in iter_xml(stream, events=("start",)):
                tag = element.tag
                return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else None
    except UnreadableFile:
        return None
    return None


def _json_shape(path: Path, *, max_events: int = 200_000) -> str | None:
    """``jspf``, ``spotify_json`` (Playlist1.json), ``sonara_json``, ``spotify_library`` (YourLibrary.json) or None,
    from the top-level keys (streamed: the file is never loaded)."""
    import ijson  # type: ignore[import-untyped]

    first_item: set[str] | None = None
    in_tracks = False
    try:
        with path.open("rb") as stream:
            for count, (prefix, event, value) in enumerate(ijson.parse(stream)):
                if count > max_events:
                    return None
                if prefix == "" and event in ("start_array", "number", "string", "boolean", "null"):
                    return None
                if prefix == "" and event == "map_key":
                    if value == "playlist":
                        return "jspf"
                    if value == "playlists":
                        return "spotify_json"
                    in_tracks = value == "tracks"
                elif in_tracks and prefix == "tracks.item" and event == "start_map":
                    first_item = set()
                elif in_tracks and first_item is not None and prefix == "tracks.item" and event == "map_key":
                    first_item.add(str(value))
                elif in_tracks and first_item is not None and prefix == "tracks.item" and event == "end_map":
                    if "title" in first_item:
                        return "sonara_json"
                    if "track" in first_item and "uri" in first_item:
                        return "spotify_library"
                    return None
    except ijson.JSONError:
        return None
    return None


def detect(upload: Upload) -> Detected:
    """The playlist format of an upload (or why it isn't one)."""
    kind, name = upload.kind, upload.filename.lower()
    extension = _EXTENSIONS.get(name.rsplit(".", 1)[-1] if "." in name else "")
    if kind in ("m3u", "pls", "xspf", "jspf", "nsp", "csv", "tsv"):
        return Detected(kind)
    if kind == "xml":
        if _xml_root(upload.path) == "playlist":
            return Detected("xspf")
        return Detected(
            None, "This XML file isn't an XSPF playlist (iTunes and Music library XML has its own source)."
        )
    if kind == "json":
        shape = _json_shape(upload.path)
        if shape == "spotify_library":
            return Detected(None, "This is Spotify's YourLibrary.json (liked songs, not a playlist): use the Spotify "
                                  "account data source.")  # fmt: skip
        if shape is not None:
            return Detected(shape)
        return Detected(None, "This JSON file isn't a playlist Sonara reads (JSPF, a Sonara playlist export or "
                              "Spotify's Playlist1.json).")  # fmt: skip
    if kind == "plist":
        return Detected(None, "This is a property list: iTunes and Music library XML has its own source.")
    if kind in ("zip", "tar", "gzip"):
        return Detected(None, "Archives aren't read by this source: upload the playlist files themselves.")
    if kind == "jsonl":
        return Detected(None, "JSON Lines files aren't playlists (a beets export has its own source).")
    if kind in ("text", "unknown") and extension is not None:
        return Detected(extension)
    if kind == "text":
        return Detected("text")
    return Detected(None, "Sonara can't tell what this file is.")


# --- reading ----------------------------------------------------------------------------------------------------------


def _decoded_lines(stream: IO[bytes]) -> Iterator[str]:
    """Text lines from bytes: UTF-8 per line, else Windows-1252, else Latin-1 (old M3U and PLS files)."""
    first = True
    for raw in stream:
        if first:
            raw = raw.removeprefix(b"\xef\xbb\xbf")
            first = False
        try:
            yield raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                yield raw.decode("cp1252")
            except UnicodeDecodeError:
                yield raw.decode("latin-1")


def file_url_path(location: str | None) -> str | None:
    """The local path a ``file://`` URL names, as the old computer had it (``C:/Music/…``, ``/Users/…``, UNC
    ``//server/share/…``); None for anything else."""
    if not location or not location.lower().startswith("file:"):
        return None
    parts = urlsplit(location)
    path = unquote(parts.path or "")
    if parts.netloc and parts.netloc.lower() != "localhost":
        path = f"//{parts.netloc}{path}"
    elif re.match(r"^/[A-Za-z]:[/\\]", path):
        path = path[1:]
    return path[: rec.PATH_MAX] or None


def resolve_location(location: str | None, folder: str | None) -> tuple[str | None, str | None]:
    """``(path for identity matching, relative path left unresolved)``: absolute paths and UNC shares as written,
    ``file://`` URLs as the path they name; a relative path joined (lexically, nothing is opened) to the playlist's
    folder on the old machine, or unresolved without one."""
    if not location:
        return None, None
    text = location.strip()
    if not text:
        return None, None
    if _SCHEME.match(text):
        return (file_url_path(text), None) if text.lower().startswith("file:") else (None, None)
    if text.startswith("/") or _WINDOWS_ABSOLUTE.match(text) or text.startswith("storage://"):
        return text, None
    if not folder:
        return None, text
    base = folder.strip()
    if _WINDOWS_ABSOLUTE.match(base) or ("\\" in base and not base.startswith("/")):
        return ntpath.normpath(ntpath.join(base, text))[: rec.PATH_MAX], None
    return posixpath.normpath(posixpath.join(base, text.replace("\\", "/")))[: rec.PATH_MAX], None


def _folder(ctx: AdapterContext) -> str | None:
    raw = (ctx.source.settings or {}).get("playlist_folder") if ctx.source is not None else None
    return raw.strip()[: rec.PATH_MAX] if isinstance(raw, str) and raw.strip() else None


def _text_key(entry: p.ImportedEntry) -> str:
    import hashlib

    basis = "\x1f".join([fold(entry.title or ""), *(fold(a) for a in entry.artists), fold(entry.album or ""),
                         entry.isrc or "", entry.musicbrainz_recording_id or ""])  # fmt: skip
    return "text:" + hashlib.sha1(basis.encode("utf-8"), usedforsecurity=False).hexdigest()


def track_record(entry: p.ImportedEntry, playlist_key: str, folder: str | None) -> rec.TrackRecord:
    """An entry as the record identity matching reads. Its source id is what the file names it by: a path (scoped to
    the playlist when it's relative and unresolved), a Spotify track, a URL, or its text."""
    path, relative = resolve_location(entry.location, folder)
    provider_ids = {"spotify": entry.source_id} if entry.source_id else {}
    extra: dict[str, Any] = {}
    if relative:
        extra["relative_path"] = relative
    if entry.source_url and not entry.source_id:
        extra["url"] = entry.source_url[:2000]
    if path:
        source_id = path
    elif relative:
        source_id = f"{playlist_key}:{relative}"
    elif entry.source_id:
        source_id = entry.source_id
    elif entry.source_url:
        source_id = entry.source_url
    else:
        source_id = _text_key(entry)
    return rec.TrackRecord(source_id=source_id[: rec.ID_MAX], title=rec.text(entry.title),
                           artists=[a for a in (rec.text(x) for x in entry.artists) if a][:20],
                           album=rec.text(entry.album), album_artist=rec.text(entry.album_artist),
                           track_number=entry.track_number, duration_ms=entry.duration_ms, year=entry.year,
                           isrc=entry.isrc, musicbrainz_recording_id=entry.musicbrainz_recording_id,
                           musicbrainz_release_id=entry.musicbrainz_release_id,
                           musicbrainz_artist_ids=list(entry.musicbrainz_artist_ids)[:10], provider_ids=provider_ids,
                           path=path, genres=list(entry.genres)[:10], explicit=entry.explicit,
                           extra=extra)  # fmt: skip


@dataclass(slots=True)
class _Playlist:
    """One playlist a file holds: its key, metadata and a way to stream its entries."""

    key: str
    meta: p.PlaylistMeta
    entries: Iterable[p.ImportedEntry]
    fmt: str


def _csv_reader(upload: Upload, stream: IO[bytes], overrides: dict[str, Any] | None
                ) -> tuple[CsvReader, p.CsvPreset | None, dict[str, str]]:  # fmt: skip
    """A CSV reader with the preset's aliases, and the column mapping after the source's corrections."""
    delimiter = "\t" if upload.kind == "tsv" or upload.filename.lower().endswith(".tsv") else None
    limit = csv.field_size_limit()
    with upload.path.open("rb") as head:  # its own handle: the probe's text wrapper closes what it wraps
        probe = CsvReader(head, delimiter=delimiter)
    csv.field_size_limit(limit)  # the probe never iterates, so it doesn't restore the limit itself
    preset = p.detect_csv_preset(probe.headers)
    extra = {k: (*HEADER_ALIASES.get(k, ()), *v) for k, v in (preset.aliases if preset else {}).items()}
    reader = CsvReader(stream, delimiter=probe.delimiter, extra_aliases=extra)
    mapping = dict(reader.columns)
    for column, header in (overrides or {}).items():
        if not isinstance(column, str) or column not in CSV_COLUMNS:
            continue
        if header is None or header == "":
            mapping.pop(column, None)
        elif isinstance(header, str) and header in reader.headers:
            mapping[column] = header
    return reader, preset, mapping


CSV_COLUMNS = ("title", "artist", "album", "album_artist", "duration", "isrc", "spotify_uri",
               "musicbrainz_recording_id", "added_at", "playlist", "path", "year", "genre", "track_number")  # fmt: skip


def _csv_rows(upload: Upload, overrides: dict[str, Any] | None) -> Iterator[tuple[dict[str, str], p.CsvPreset | None,
                                                                                   str | None]]:  # fmt: skip
    """Rows as ``{canonical column: text}`` under the corrected mapping, with the preset and the duration header."""
    with upload.path.open("rb") as stream:
        reader, preset, mapping = _csv_reader(upload, stream, overrides)
        if "title" not in mapping:
            raise UnreadableFile("No title column was recognized: map one in the column preview.",
                                 details={"reason": "no_title_column"})  # fmt: skip
        index = {name: i for i, name in enumerate(reader.headers)}
        positions = {column: index[header] for column, header in mapping.items() if header in index}
        duration_header = mapping.get("duration")
        for row in _raw_rows(reader):
            yield ({c: row[i].strip() for c, i in positions.items() if i < len(row)}, preset,
                   duration_header)  # fmt: skip


def _raw_rows(reader: CsvReader) -> Iterator[list[str]]:
    """The reader's rows as lists (its own iteration maps only the columns it recognized itself)."""

    try:
        for row in reader._reader:
            if any(cell.strip() for cell in row):
                yield row
    except csv.Error as exc:
        raise UnreadableFile(
            f"The file isn't valid CSV ({str(exc)[:120]}).", details={"reason": "malformed"}
        ) from None
    finally:
        csv.field_size_limit(reader._restore_limit)


def _csv_playlists(upload: Upload, overrides: dict[str, Any] | None) -> Iterator[_Playlist]:
    """A CSV file as playlists: one, or one per value of its ``Playlist`` column (rows of a playlist may be anywhere
    in the file: a first pass lists the playlists, then each is read in turn unless they're contiguous)."""
    names: list[str] = []
    contiguous = True
    has_playlist_column = False
    last: str | None = None
    seen: set[str] = set()
    for row, _, _ in _csv_rows(upload, overrides):
        if "playlist" not in row and not has_playlist_column:
            break
        has_playlist_column = True
        name = (clean(row.get("playlist"), 200) or "").strip()
        if name != last:
            if name in seen:
                contiguous = False
            elif len(names) < MAX_PLAYLISTS_PER_FILE:
                names.append(name)
                seen.add(name)
            last = name
    if not has_playlist_column or not names:
        yield _Playlist(key=upload.key, meta=p.PlaylistMeta(), fmt="csv",
                        entries=(e for e in (_csv_entry(r, preset, d) for r, preset, d in _csv_rows(upload, overrides))
                                 if e is not None))  # fmt: skip
        return

    def entries_of(wanted: str) -> Iterator[p.ImportedEntry]:
        started = False
        for row, preset, duration_header in _csv_rows(upload, overrides):
            name = (clean(row.get("playlist"), 200) or "").strip()
            if name != wanted:
                if started and contiguous:
                    return
                continue
            started = True
            entry = _csv_entry(row, preset, duration_header)
            if entry is not None:
                yield entry

    for number, name in enumerate(names):
        key = f"{upload.key}:{number + 1}"
        yield _Playlist(key=key, meta=p.PlaylistMeta(name=name or None), fmt="csv", entries=entries_of(name))


def _csv_entry(
    row: dict[str, str], preset: p.CsvPreset | None, duration_header: str | None
) -> p.ImportedEntry | None:
    return p.csv_entry(row, preset, duration_header=duration_header)


def _json_meta(path: Path, fields: dict[str, str]) -> p.PlaylistMeta:
    """Top-level scalar fields of a JSON document (``{json key: meta attribute}``), streamed."""
    import ijson

    meta = p.PlaylistMeta()
    try:
        with path.open("rb") as stream:
            for prefix, event, value in ijson.parse(stream):
                attribute = fields.get(prefix)
                if attribute is None or event not in ("string", "number", "boolean"):
                    continue
                if attribute == "name":
                    meta.name = clean(value, 200)
                elif attribute == "description":
                    meta.description = clean(value, 4000)
                elif attribute == "created_at":
                    meta.created_at = p.parse_datetime(value)
    except ijson.JSONError:
        raise UnreadableFile("The file isn't valid JSON.", details={"reason": "malformed"}) from None
    return meta


def _spotify_playlists(upload: Upload) -> Iterator[_Playlist]:
    with upload.path.open("rb") as stream:
        for number, raw in enumerate(iter_json_array(stream, "playlists.item")):
            if number >= MAX_PLAYLISTS_PER_FILE:
                return
            if not isinstance(raw, dict):
                continue
            meta = p.PlaylistMeta(name=clean(raw.get("name"), 200), description=clean(raw.get("description"), 4000),
                                  modified_at=p.parse_datetime(raw.get("lastModifiedDate")))  # fmt: skip
            raw_items = raw.get("items")
            items: list[Any] = raw_items if isinstance(raw_items, list) else []
            entries = [e for e in (p.spotify_playlist_entry(i) for i in items) if e is not None]
            yield _Playlist(key=f"{upload.key}:{number + 1}", meta=meta, entries=entries, fmt="spotify_json")


def playlists_in(upload: Upload, detected: Detected, ctx: AdapterContext) -> Iterator[_Playlist]:
    """The playlists one file holds (streamed). Raises ``UnreadableFile`` for a file its format can't read."""
    fmt = detected.format
    if fmt in ("m3u", "pls", "text"):
        meta = p.PlaylistMeta()

        def lines() -> Iterator[p.ImportedEntry]:
            with upload.path.open("rb") as stream:
                decoded = _decoded_lines(stream)
                if fmt == "m3u":
                    yield from p.iter_m3u(decoded, meta)
                elif fmt == "pls":
                    yield from p.iter_pls(decoded, meta)
                else:
                    yield from p.iter_text(decoded)

        yield _Playlist(key=upload.key, meta=meta, entries=lines(), fmt=fmt)
    elif fmt == "xspf":
        meta = p.PlaylistMeta()

        def xspf() -> Iterator[p.ImportedEntry]:
            with upload.path.open("rb") as stream:
                yield from p.iter_xspf(stream, meta)

        yield _Playlist(key=upload.key, meta=meta, entries=xspf(), fmt=fmt)
    elif fmt == "jspf":
        meta = p.PlaylistMeta()
        yield _Playlist(key=upload.key, meta=meta, entries=p.iter_jspf(upload.path, meta), fmt=fmt)
    elif fmt == "sonara_json":
        meta = _json_meta(upload.path, {"name": "name", "description": "description"})

        def sonara() -> Iterator[p.ImportedEntry]:
            with upload.path.open("rb") as stream:
                for item in iter_json_array(stream, "tracks.item"):
                    if (entry := p.sonara_json_entry(item)) is not None:
                        yield entry

        yield _Playlist(key=upload.key, meta=meta, entries=sonara(), fmt=fmt)
    elif fmt == "spotify_json":
        yield from _spotify_playlists(upload)
    elif fmt in ("csv", "tsv"):
        overrides = ((ctx.source.settings or {}).get("csv_columns") or {}) if ctx.source is not None else {}
        per_upload = overrides.get(str(upload.id)) if isinstance(overrides, dict) else None
        yield from _csv_playlists(upload, per_upload if isinstance(per_upload, dict) else None)
    else:
        raise UnreadableFile(detected.reason or "This file can't be read.", details={"reason": "unsupported"})


def _parts(entries: Iterable[p.ImportedEntry]) -> Iterator[list[tuple[int, p.ImportedEntry]]]:
    batch: list[tuple[int, p.ImportedEntry]] = []
    for position, entry in enumerate(entries):
        batch.append((position, entry))
        if len(batch) >= PART_SIZE:
            yield batch
            batch = []
    if batch:
        yield batch


def playlist_record(upload: Upload, playlist: _Playlist, items: list[tuple[int, p.ImportedEntry]], part: int,
                    folder: str | None) -> rec.PlaylistRecord:  # fmt: skip
    meta = playlist.meta
    name = rec.text(meta.name, rec.NAME_MAX) or upload.stem
    record_items = [rec.PlaylistItem(track=track_record(entry, playlist.key, folder), position=position,
                                     added_at=entry.added_at) for position, entry in items]  # fmt: skip
    public = meta.public
    return rec.PlaylistRecord(source_id=playlist.key, name=name, description=rec.text(meta.description, rec.DESCRIPTION_MAX),
                              items=record_items, visibility="public" if public else "private" if public is False
                              else "unknown", created_at=meta.created_at, updated_at=meta.modified_at,
                              artwork_url=meta.image, owner_name=rec.text(meta.creator, rec.NAME_MAX),
                              extra={"part": part, "format": playlist.fmt, "file": upload.filename[:255]})  # fmt: skip


def nsp_record(upload: Upload) -> rec.SmartPlaylistRecord:
    """A Navidrome ``.nsp`` file as a smart playlist record (its JSON document as the rules)."""
    with upload.path.open("rb") as stream:
        raw = stream.read(MAX_NSP_BYTES + 1)
    if len(raw) > MAX_NSP_BYTES:
        raise UnreadableFile("Smart playlist files are at most 1 MB.", details={"reason": "too_big_to_load"})
    import io

    document = load_small_json(io.BytesIO(raw), max_bytes=MAX_NSP_BYTES)
    if not isinstance(document, dict):
        raise UnreadableFile("This .nsp file isn't a Navidrome smart playlist (a JSON object).",
                             details={"reason": "malformed"})  # fmt: skip
    text = raw.decode("utf-8-sig", errors="replace")
    return rec.SmartPlaylistRecord(source_id=upload.key, name=rec.text(document.get("name"), rec.NAME_MAX) or upload.stem,
                                   format="nsp", rules=document, rules_text=text[:RULES_TEXT_MAX])  # fmt: skip


def _invalid(exc: Exception) -> InvalidRecord:
    message = exc.message if isinstance(exc, UnreadableFile) else str(exc)
    return InvalidRecord(message or type(exc).__name__)


def count_file(upload: Upload, detected: Detected, ctx: AdapterContext, deadline: float) -> FileCount | None:
    """Playlists, entries and parts in one file (None past the deadline: counts unknown)."""
    counted = FileCount()
    folder = _folder(ctx)
    for playlist in playlists_in(upload, detected, ctx):
        counted.playlists += 1
        entries = 0
        for entry in playlist.entries:
            entries += 1
            if entry.location and resolve_location(entry.location, folder)[1] is not None:
                counted.relative_unresolved += 1
            if entries % 2000 == 0 and time.monotonic() > deadline:
                return None
        counted.entries += entries
        counted.parts += max(1, -(-entries // PART_SIZE))
        if len(counted.names) < 20:
            counted.names.append(rec.text(playlist.meta.name, rec.NAME_MAX) or upload.stem)
        if time.monotonic() > deadline:
            return None
    return counted


class FilesAdapter(BaseAdapter):
    id: ClassVar[str] = "files"
    name: ClassVar[str] = "Playlist files"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal", "server")
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = (
        "M3U/M3U8, PLS, XSPF, JSPF, CSV/TSV, Sonara JSON, Spotify Playlist1.json, plain text and Navidrome .nsp files"
    )
    categories: ClassVar[dict[str, Support]] = {
        "playlists": partial("Playlist files keep only what their format stores: tracks are named by path, URL or "
                             "title, and most formats have no artwork, folders or sharing."),
        "smart_playlists": partial("Only Navidrome .nsp files hold smart playlist rules; conditions Sonara can't "
                                   "express are listed before anything is created."),
    }  # fmt: skip
    export_formats: ClassVar[tuple[str, ...]] = ("m3u", "m3u8", "pls", "xspf", "jspf", "csv", "tsv", "json", "txt",
                                                 "nsp")  # fmt: skip
    limitations: ClassVar[tuple[str, ...]] = (
        "A playlist file names tracks by path, URL or title: tracks Sonara can't identify keep their place and wait "
        "for review.",
        "Paths relative to the playlist file are matched only when the source names the folder the playlists were in.",
        "Playlists longer than 10,000 entries are split into parts.",
        "Archives aren't opened: upload the playlist files themselves.",
    )
    requirements: ClassVar[tuple[str, ...]] = ("One or more uploaded playlist files.",)

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        files = uploads_of(ctx)
        if not files:
            return ConnectionResult(ok=False, detail="Upload at least one playlist file.")
        found = [(f, detect(f)) for f in files]
        unreadable = [f.filename for f, d in found if d.format is None]
        readable = len(files) - len(unreadable)
        if not readable:
            return ConnectionResult(
                ok=False, detail=f"None of these files can be read: {', '.join(unreadable)}."
            )
        formats = sorted({FORMAT_LABELS[d.format] for _, d in found if d.format})
        detail = f"{readable} playlist file(s): {', '.join(formats)}."
        if unreadable:
            detail += f" Not readable: {', '.join(unreadable)}."
        return ConnectionResult(ok=True, detail=detail)

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category not in ("playlists", "smart_playlists"):
            return CategoryEstimate(category=category, unavailable="Playlist files only hold playlists.")
        files = [(f, detect(f)) for f in uploads_of(ctx)]
        if category == "smart_playlists":
            nsp = [f for f, d in files if d.format == "nsp"]
            if not nsp:
                return CategoryEstimate(category=category, unavailable="None of the uploaded files is a Navidrome "
                                                                       "smart playlist (.nsp).")  # fmt: skip
            return CategoryEstimate(category=category, records=len(nsp),
                                    details={"files": [{"name": f.filename, "format": "nsp"} for f in nsp]})  # fmt: skip
        deadline = time.monotonic() + ESTIMATE_BUDGET_S
        files_out: list[dict[str, Any]] = []
        estimate = CategoryEstimate(category=category, details={"files": files_out})
        playlists = unsupported = relative = 0
        complete = True
        for upload, detected in files:
            if detected.format == "nsp":
                continue
            line: dict[str, Any] = {"upload_id": str(upload.id) if upload.id else None, "name": upload.filename,
                                    "format": detected.format}  # fmt: skip
            files_out.append(line)
            if detected.format is None:
                unsupported += 1
                line["reason"] = detected.reason
                continue
            try:
                if detected.format in ("csv", "tsv"):
                    line["columns"] = columns_of(upload, ctx)
                counted = count_file(upload, detected, ctx, deadline) if complete else None
            except UnreadableFile as exc:
                unsupported += 1
                line["reason"] = exc.message
                continue
            if counted is None:
                complete, line["counted"] = False, False
                continue
            playlists += counted.playlists
            relative += counted.relative_unresolved
            line.update(playlists=counted.playlists, entries=counted.entries, parts=counted.parts,
                        names=counted.names)  # fmt: skip
        estimate.records = playlists if complete else None
        estimate.unsupported = unsupported or None
        if not complete:
            estimate.warnings.append("Some files were too large to count in the preview; they're read in full when "
                                     "the migration runs.")  # fmt: skip
        if relative:
            estimate.warnings.append(f"{relative} entries name files relative to the playlist's folder: set the folder "
                                     "the playlists were in on the source to match them by path.")  # fmt: skip
        if unsupported:
            estimate.warnings.append(f"{unsupported} file(s) can't be read as playlists.")
        return estimate

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category not in ("playlists", "smart_playlists"):
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        files = uploads_of(ctx)
        start = int((cursor or {}).get("upload", 0))
        start_playlist = int((cursor or {}).get("playlist", 0))
        start_part = int((cursor or {}).get("part", 0))
        folder = _folder(ctx)
        total = len(files)
        for upload in files[start:]:
            following = {"upload": upload.index + 1} if upload.index + 1 < total else None
            detected = detect(upload)
            if category == "smart_playlists":
                if detected.format != "nsp":
                    continue
                try:
                    record: Any = nsp_record(upload)
                except UnreadableFile as exc:
                    record = _invalid(exc)
                yield Page(records=[record], cursor=following, total=total)
                continue
            if detected.format == "nsp":
                continue
            if detected.format is None:
                yield Page(records=[InvalidRecord(detected.reason or "This file can't be read.")], cursor=following,
                           total=total)  # fmt: skip
                continue
            resume_playlist = start_playlist if upload.index == start else 0
            resume_part = start_part if upload.index == start else 0
            yield from self._pages(
                ctx, upload, detected, folder, resume_playlist, resume_part, following, total
            )

    def _pages(self, ctx: AdapterContext, upload: Upload, detected: Detected, folder: str | None, resume_playlist: int,
               resume_part: int, following: dict[str, Any] | None, total: int) -> Iterator[Page]:  # fmt: skip
        """One page per playlist part. A page's cursor names the part after it (or the next file), so a resumed run
        reads on from there; an unreadable file is one item failure."""

        def produced() -> Iterator[tuple[rec.PlaylistRecord, tuple[int, int]]]:
            for number, playlist in enumerate(playlists_in(upload, detected, ctx)):
                if number < resume_playlist:
                    continue
                skip = resume_part if number == resume_playlist else 0
                empty = True
                for part, items in enumerate(_parts(playlist.entries)):
                    empty = False
                    if part >= skip:
                        yield playlist_record(upload, playlist, items, part + 1, folder), (number, part)
                if empty and not skip:
                    yield playlist_record(upload, playlist, [], 1, folder), (number, 0)

        def at(position: tuple[int, int]) -> dict[str, Any]:
            return {"upload": upload.index, "playlist": position[0], "part": position[1]}

        pending: tuple[rec.PlaylistRecord, tuple[int, int]] | None = None
        try:
            for record, position in produced():
                if pending is not None:
                    yield Page(records=[pending[0]], cursor=at(position), total=total)
                pending = (record, position)
        except UnreadableFile as exc:
            if pending is not None:  # resuming after it reads up to the failure again and reports it
                yield Page(records=[pending[0]], cursor=at((pending[1][0], pending[1][1] + 1)), total=total)
            yield Page(records=[_invalid(exc)], cursor=following, total=total)
            return
        if pending is not None:
            yield Page(records=[pending[0]], cursor=following, total=total)


def columns_of(upload: Upload, ctx: AdapterContext) -> dict[str, Any]:
    """The column mapping of one CSV/TSV upload: its headers, the preset recognized, the mapping (after the source's
    corrections), the headers left unused and the first rows as the mapping reads them."""
    overrides = ((ctx.source.settings or {}).get("csv_columns") or {}) if ctx.source is not None else {}
    per_upload = overrides.get(str(upload.id)) if isinstance(overrides, dict) else None
    with upload.path.open("rb") as stream:
        reader, preset, mapping = _csv_reader(
            upload, stream, per_upload if isinstance(per_upload, dict) else None
        )
        index = {name: i for i, name in enumerate(reader.headers)}
        sample: list[dict[str, str]] = []
        for row in _raw_rows(reader):
            sample.append({c: row[index[h]].strip()[:200] for c, h in mapping.items() if index[h] < len(row)})
            if len(sample) >= 5:
                break
    used = set(mapping.values())
    return {"upload_id": str(upload.id) if upload.id else None, "name": upload.filename,
            "delimiter": "tab" if reader.delimiter == "\t" else reader.delimiter, "headers": reader.headers[:200],
            "preset": {"key": preset.key, "label": preset.label} if preset else None, "columns": mapping,
            "unused": [h for h in reader.headers if h and h not in used][:200], "known_columns": list(CSV_COLUMNS),
            "missing_title": "title" not in mapping, "sample": sample}  # fmt: skip


def columns(ctx: AdapterContext) -> list[dict[str, Any]]:
    """The column mapping preview of every CSV/TSV upload of a source (route ``GET /sources/{id}/columns``)."""
    out = []
    for upload in uploads_of(ctx):
        detected = detect(upload)
        if detected.format not in ("csv", "tsv"):
            continue
        try:
            out.append(columns_of(upload, ctx))
        except UnreadableFile as exc:
            out.append({"upload_id": str(upload.id) if upload.id else None, "name": upload.filename,
                        "error": exc.message})  # fmt: skip
    return out


ADAPTERS = (FilesAdapter(),)

__all__ = ["ADAPTERS", "CSV_COLUMNS", "FORMAT_LABELS", "READABLE", "Detected", "FilesAdapter", "Upload", "columns",
           "detect", "file_url_path", "playlists_in", "resolve_location", "track_record", "uploads_of"]  # fmt: skip
