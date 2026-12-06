"""Parse playlist files into a neutral structure.

Supported inputs (all without network access):

* Spotify account-data export: ``Playlist1.json`` (``{"playlists": [...]}``) and ``YourLibrary.json``
  (liked tracks). Spotify exports contain track names and URIs only — never audio.
* CSV: Exportify-style columns (``Track Name``, ``Artist Name(s)``, ``Album Name``, ``Duration (ms)``,
  ``ISRC``, ``Explicit``, ``Track URI``) or generic ``title``/``artist``/``album``/``duration``/``isrc``.
* JSON: Sonara's own export format (``{"name", "tracks": [{"title", "artists", ...}]}``).
* M3U / M3U8 with ``#EXTINF`` lines and file paths or URLs.
* Plain text: one track per line, ``Artist - Title`` or ``Title by Artist``.

Phase 38 (Sonara Migration) adds streaming readers used by the migration ``files`` adapter, without the 10 MB / 10,000
entry limits of the import endpoint above (which keeps them): :func:`iter_m3u` (extended directives), :func:`iter_pls`,
:func:`iter_xspf` (XSPF v1, defused XML), :func:`iter_jspf` (JSPF with the MusicBrainz extension), CSV rows through
:func:`csv_entry` with the header presets in :data:`CSV_PRESETS` and :func:`detect_csv_preset`. They read one entry at a
time and never open, fetch or follow what a file names.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import IO, Any

from sonara.core.errors import ValidationFailed
from sonara.services.library.text import clean

MAX_ENTRIES = 10_000
MAX_BYTES = 10 * 1024 * 1024
_SPOTIFY_TRACK = re.compile(r"(?:spotify:track:|open\.spotify\.com/(?:intl-[a-z]+/)?track/)([A-Za-z0-9]{22})")
_ISRC = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
_EXTINF = re.compile(r"^#EXTINF:\s*(-?\d+(?:\.\d+)?)?[^,]*,(.*)$")
_BY = re.compile(r"^(?P<title>.+?)\s+by\s+(?P<artist>.+)$", re.IGNORECASE)
# Hyphen, en dash and em dash all separate "Artist - Title" in hand-written lists.
_DASH = re.compile(r"^(?P<artist>.+?)\s+[-–—]\s+(?P<title>.+)$")  # noqa: RUF001 - dashes are intentional
_LEADING_NUMBER = re.compile(r"^\s*\d{1,4}[.)]\s+")


@dataclass(slots=True)
class ImportedEntry:
    title: str
    artists: list[str] = field(default_factory=list)
    album: str | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    explicit: bool | None = None
    source_id: str | None = None
    source_url: str | None = None
    location: str | None = None
    # Phase 38: what richer formats (XSPF, JSPF, CSV exports) also say about an entry
    album_artist: str | None = None
    musicbrainz_recording_id: str | None = None
    musicbrainz_release_id: str | None = None
    musicbrainz_artist_ids: list[str] = field(default_factory=list)
    track_number: int | None = None
    year: int | None = None
    genres: list[str] = field(default_factory=list)
    added_at: datetime | None = None
    playlist: str | None = None  # CSV exports listing several playlists (a "Playlist name" column)


@dataclass(slots=True)
class ImportedPlaylist:
    name: str
    description: str
    source_type: str
    entries: list[ImportedEntry]


def _isrc(value: object) -> str | None:
    text = (clean(value, 20) or "").replace("-", "").upper()
    return text if _ISRC.match(text) else None


def _int(value: object) -> int | None:
    try:
        number = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None
    return number if 0 < number < 24 * 3600 * 1000 else None


def _bool(value: object) -> bool | None:
    text = str(value).strip().lower()
    if text in {"true", "1", "yes", "explicit"}:
        return True
    if text in {"false", "0", "no", "clean"}:
        return False
    return None


def _split_artists(value: object) -> list[str]:
    text = clean(value, 1000)
    if not text:
        return []
    # Exportify joins multiple artists with commas; ";" is also common.
    parts = re.split(r"\s*[;,]\s*", text) if ("," in text or ";" in text) else [text]
    return [p for p in (clean(x, 500) for x in parts) if p]


def _spotify_id(value: object) -> tuple[str | None, str | None]:
    match = _SPOTIFY_TRACK.search(str(value or ""))
    if not match:
        return None, None
    track_id = match.group(1)
    return f"spotify:track:{track_id}", f"https://open.spotify.com/track/{track_id}"


def _limit(entries: list[ImportedEntry]) -> list[ImportedEntry]:
    if len(entries) > MAX_ENTRIES:
        raise ValidationFailed({"file": [f"a playlist may contain at most {MAX_ENTRIES} tracks"]})
    if not entries:
        raise ValidationFailed({"file": ["no tracks were found in this file"]})
    return entries


# --- formats ---------------------------------------------------------------------------------------------------


def _spotify_items(items: list[Any]) -> list[ImportedEntry]:
    entries = []
    for item in items:
        track = item.get("track") if isinstance(item, dict) else None
        if not isinstance(track, dict):
            continue  # podcast episodes, local files without metadata
        title = clean(track.get("trackName"))
        if not title:
            continue
        source_id, url = _spotify_id(track.get("trackUri"))
        entries.append(
            ImportedEntry(
                title=title,
                artists=_split_artists(track.get("artistName")),
                album=clean(track.get("albumName")),
                source_id=source_id,
                source_url=url,
            )
        )
    return entries


def parse_spotify_export(data: dict[str, Any], *, playlist_name: str | None) -> list[ImportedPlaylist]:
    if isinstance(data.get("playlists"), list):
        result = []
        for pl in data["playlists"]:
            if not isinstance(pl, dict):
                continue
            name = clean(pl.get("name"), 200) or "Imported playlist"
            if playlist_name and name != playlist_name:
                continue
            entries = _spotify_items(pl.get("items") or [])
            if entries:
                result.append(
                    ImportedPlaylist(
                        name, clean(pl.get("description"), 2000) or "", "spotify_export", entries
                    )
                )
        return result
    if isinstance(data.get("tracks"), list):  # YourLibrary.json (liked songs)
        entries = []
        for item in data["tracks"]:
            if not isinstance(item, dict) or not clean(item.get("track")):
                continue
            source_id, url = _spotify_id(item.get("uri"))
            entries.append(
                ImportedEntry(
                    title=clean(item.get("track")) or "",
                    artists=_split_artists(item.get("artist")),
                    album=clean(item.get("album")),
                    source_id=source_id,
                    source_url=url,
                )
            )
        return [ImportedPlaylist("Liked Songs (Spotify)", "", "spotify_export", entries)] if entries else []
    return []


def parse_sonara_json(data: dict[str, Any]) -> ImportedPlaylist | None:
    tracks = data.get("tracks")
    if (
        not isinstance(tracks, list)
        or not tracks
        or not isinstance(tracks[0], dict)
        or "title" not in tracks[0]
    ):
        return None
    entries = []
    for item in tracks:
        title = clean(item.get("title"))
        if not title:
            continue
        artists = item.get("artists")
        source_id, url = _spotify_id(item.get("spotify_uri") or item.get("url") or "")
        entries.append(
            ImportedEntry(
                title=title,
                artists=[a for a in (clean(x) for x in artists) if a]
                if isinstance(artists, list)
                else _split_artists(artists),
                album=clean(item.get("album")),
                duration_ms=_int(item.get("duration_ms")),
                isrc=_isrc(item.get("isrc")),
                explicit=_bool(item.get("explicit")) if item.get("explicit") is not None else None,
                source_id=source_id,
                source_url=url,
                location=clean(item.get("location"), 4000),
            )
        )
    return ImportedPlaylist(
        clean(data.get("name"), 200) or "Imported playlist",
        clean(data.get("description"), 2000) or "",
        "json",
        entries,
    )


_CSV_ALIASES = {
    "title": ("track name", "title", "name", "song", "track"),
    "artists": ("artist name(s)", "artist names", "artists", "artist"),
    "album": ("album name", "album"),
    "duration": ("duration (ms)", "track duration (ms)", "duration_ms", "duration"),
    "isrc": ("isrc",),
    "explicit": ("explicit",),
    "uri": ("track uri", "spotify uri", "uri", "url"),
}


def parse_csv(text: str, *, name: str) -> ImportedPlaylist:
    sample = text[:4096]
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = {h.strip().lower(): h for h in (reader.fieldnames or []) if h}
    column = {
        key: next((headers[a] for a in aliases if a in headers), None)
        for key, aliases in _CSV_ALIASES.items()
    }
    if column["title"] is None:
        raise ValidationFailed({"file": ["CSV needs a title column (e.g. 'Track Name' or 'title')"]})
    entries = []
    for row in reader:
        title = clean(row.get(column["title"] or ""))
        if not title:
            continue
        duration = row.get(column["duration"]) if column["duration"] else None
        duration_ms = _int(duration)
        if (
            duration_ms is not None
            and column["duration"]
            and "ms" not in column["duration"].lower()
            and duration_ms < 36_000
        ):
            duration_ms *= 1000  # a "duration" column in seconds
        source_id, url = _spotify_id(row.get(column["uri"]) if column["uri"] else "")
        entries.append(
            ImportedEntry(
                title=title,
                artists=_split_artists(row.get(column["artists"]) if column["artists"] else None),
                album=clean(row.get(column["album"])) if column["album"] else None,
                duration_ms=duration_ms,
                isrc=_isrc(row.get(column["isrc"])) if column["isrc"] else None,
                explicit=_bool(row.get(column["explicit"])) if column["explicit"] else None,
                source_id=source_id,
                source_url=url,
            )
        )
    return ImportedPlaylist(name, "", "csv", _limit(entries))


def _split_display(text: str) -> tuple[str, list[str]]:
    """'Artist - Title' or 'Title by Artist' -> (title, [artist])."""
    text = _LEADING_NUMBER.sub("", text).strip()
    if match := _DASH.match(text):
        return match.group("title").strip(), _split_artists(match.group("artist"))
    if match := _BY.match(text):
        return match.group("title").strip(), _split_artists(match.group("artist"))
    return text, []


def parse_m3u(text: str, *, name: str) -> ImportedPlaylist:
    meta = PlaylistMeta()
    entries = list(iter_m3u(text.splitlines(), meta))
    return ImportedPlaylist(meta.name or name, "", "m3u", _limit(entries))


def parse_text(text: str, *, name: str) -> ImportedPlaylist:
    entries = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        source_id, url = _spotify_id(line)
        title, artists = _split_display(line)
        entries.append(ImportedEntry(title=title[:500], artists=artists, source_id=source_id, source_url=url))
    return ImportedPlaylist(name, "", "text", _limit(entries))


def detect_and_parse(content: bytes, filename: str, *, name: str | None = None) -> list[ImportedPlaylist]:
    """Parse an uploaded file. Returns one playlist (or several for a Spotify export)."""
    if len(content) > MAX_BYTES:
        raise ValidationFailed({"file": [f"files are limited to {MAX_BYTES // (1024 * 1024)} MB"]})
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    lower = filename.lower()
    default_name = (
        name
        or re.sub(r"\.[a-z0-9]+$", "", filename.rsplit("/", 1)[-1], flags=re.IGNORECASE)[:200]
        or "Imported playlist"
    )
    if lower.endswith(".json") or text.lstrip().startswith(("{", "[")):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationFailed({"file": [f"invalid JSON: {exc.msg} (line {exc.lineno})"]}) from exc
        if not isinstance(data, dict):
            raise ValidationFailed({"file": ["unrecognized JSON structure"]})
        spotify = parse_spotify_export(data, playlist_name=None)
        if spotify:
            for pl in spotify:
                _limit(pl.entries)
            return spotify
        sonara = parse_sonara_json(data)
        if sonara:
            if name:
                sonara.name = name
            _limit(sonara.entries)
            return [sonara]
        raise ValidationFailed(
            {"file": ["unrecognized JSON: expected a Spotify export or a Sonara playlist export"]}
        )
    if lower.endswith((".m3u", ".m3u8")) or text.lstrip().upper().startswith("#EXTM3U"):
        return [parse_m3u(text, name=default_name)]
    if lower.endswith((".csv", ".tsv")):
        return [parse_csv(text, name=default_name)]
    return [parse_text(text, name=default_name)]


# --- streaming readers (Phase 38: the migration ``files`` adapter) ------------------------------------------------
#
# These read one entry at a time and have no size or entry limits of their own: the migration adapter bounds them
# (a playlist splits into parts past 10,000 entries) and the upload cap bounds the file. Nothing a file names is
# opened or fetched here.

_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_MB_RECORDING = re.compile(r"musicbrainz\.org/recording/([0-9a-f-]{36})", re.IGNORECASE)
_MB_RELEASE = re.compile(r"musicbrainz\.org/release/([0-9a-f-]{36})", re.IGNORECASE)
_MB_ARTIST = re.compile(r"musicbrainz\.org/artist/([0-9a-f-]{36})", re.IGNORECASE)
_ISRC_URN = re.compile(r"^(?:urn:)?isrc:([A-Za-z0-9-]{12,15})$", re.IGNORECASE)
_BARE_SPOTIFY_ID = re.compile(r"^[A-Za-z0-9]{22}$")
_CLOCK = re.compile(r"^(?:(\d{1,3}):)?(\d{1,3}):(\d{2})(?:[.,](\d{1,3}))?$")
_PLS_LINE = re.compile(r"^(file|title|length)(\d{1,7})\s*=(.*)$", re.IGNORECASE)
_JSPF_PLAYLIST_EXT = "https://musicbrainz.org/doc/jspf#playlist"
_JSPF_TRACK_EXT = "https://musicbrainz.org/doc/jspf#track"
_FORMULA_PREFIX = ("'=", "'+", "'-", "'@", "'\t", "'\r")


@dataclass(slots=True)
class PlaylistMeta:
    """What a streamed playlist file says about itself, filled in while its entries are read (a name may come
    before or after the entries, depending on the format)."""

    name: str | None = None
    description: str | None = None
    creator: str | None = None
    image: str | None = None
    created_at: datetime | None = None
    modified_at: datetime | None = None
    identifier: str | None = None
    public: bool | None = None
    declared_entries: int | None = None  # PLS ``NumberOfEntries``


def parse_datetime(value: object) -> datetime | None:
    """A date or time from an export as an aware UTC datetime: ISO 8601 (``Z`` or an offset; a time without one is
    UTC), ``YYYY-MM-DD HH:MM:SS``, a bare date, or a UNIX timestamp (seconds, or milliseconds past year 2286)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, int | float):
        seconds = float(value)
        if seconds > 1e11:
            seconds /= 1000
        if not 0 < seconds < 32_503_680_000:  # before the year 3000
            return None
        return datetime.fromtimestamp(seconds, tz=UTC)
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{9,13}(?:\.\d+)?", text):
        return parse_datetime(float(text))
    try:
        parsed = datetime.fromisoformat(text[:40])  # ISO 8601 with "Z", an offset or a space before the time
    except ValueError:
        return None
    if parsed.year < 1900:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def duration_ms(value: object, *, unit: str = "auto") -> int | None:
    """A duration in milliseconds: ``m:ss`` / ``h:mm:ss`` clocks, or a number in ``unit`` (``ms``, ``s``, or
    ``auto``: seconds below ten hours, milliseconds above)."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    clock = _CLOCK.match(text)
    if clock:
        hours, minutes, seconds, fraction = clock.groups()
        total = (int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)) * 1000
        if fraction:
            total += int(fraction.ljust(3, "0"))
        return total if 0 < total < 24 * 3600 * 1000 else None
    try:
        number = float(text)
    except ValueError:
        return None
    if number <= 0:
        return None
    if unit == "s" or (unit == "auto" and number < 36_000):
        number *= 1000
    return int(number) if number < 24 * 3600 * 1000 else None


def _mbid(value: object) -> str | None:
    match = _MBID.search(str(value or ""))
    return match.group(0).lower() if match else None


def _ids_from(values: Iterable[object]) -> dict[str, Any]:
    """MusicBrainz recording/release/artist ids, an ISRC and a Spotify track from identifier URIs (XSPF/JSPF)."""
    out: dict[str, Any] = {"artists": []}
    for raw in values:
        text = str(raw or "").strip()
        if not text:
            continue
        if match := _MB_RECORDING.search(text):
            out.setdefault("recording", match.group(1).lower())
        elif match := _MB_RELEASE.search(text):
            out.setdefault("release", match.group(1).lower())
        elif match := _MB_ARTIST.search(text):
            out["artists"].append(match.group(1).lower())
        elif match := _ISRC_URN.match(text):
            if isrc := _isrc(match.group(1)):
                out.setdefault("isrc", isrc)
        else:
            source_id, url = _spotify_id(text)
            if source_id:
                out.setdefault("spotify", (source_id, url))
    return out


def _entry_location(locations: Iterable[object]) -> tuple[str | None, str | None]:
    """(file location, URL) from a format's location values: the first file path or ``file:`` URL, the first web
    URL. Never opened."""
    location = url = None
    for raw in locations:
        text = (clean(raw, 4000) or "").strip()
        if not text:
            continue
        if text.lower().startswith(("http://", "https://")):
            url = url or text
        else:
            location = location or text
    return location, url


def _title_from(location: str) -> tuple[str, list[str]]:
    stem = re.split(r"[\\/]", location.rstrip("/\\"))[-1].rsplit(".", 1)[0]
    return _split_display(stem)


def iter_m3u(lines: Iterable[str], meta: PlaylistMeta) -> Iterator[ImportedEntry]:
    """M3U/M3U8 entries in order (duplicates kept): ``#EXTINF`` (duration, ``Artist - Title``), ``#PLAYLIST`` (the
    name), and the per-entry ``#EXTALB`` (album), ``#EXTART`` (album artist) and ``#EXTGENRE`` directives. Paths are
    returned as written (relative ones too); URLs as ``source_url``."""
    pending: tuple[int | None, str] | None = None
    album = album_artist = genre = None
    for raw in lines:
        line = raw.strip().lstrip("\ufeff")
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("#PLAYLIST:"):
            meta.name = clean(line.split(":", 1)[1], 200) or meta.name
            continue
        if upper.startswith("#EXTINF"):
            match = _EXTINF.match(line)
            if match:
                seconds = match.group(1)
                duration = int(float(seconds) * 1000) if seconds and float(seconds) > 0 else None
                pending = (duration, match.group(2).strip())
            continue
        if upper.startswith("#EXTALB:"):
            album = clean(line.split(":", 1)[1])
            continue
        if upper.startswith("#EXTART:"):
            album_artist = clean(line.split(":", 1)[1])
            continue
        if upper.startswith("#EXTGENRE:"):
            genre = clean(line.split(":", 1)[1], 100)
            continue
        if line.startswith("#"):
            continue
        location = line[:4000]
        if pending:
            title, artists = _split_display(pending[1])
            duration = pending[0]
        else:
            title, artists = _title_from(location)
            duration = None
        source_id, url = _spotify_id(location)
        is_url = location.lower().startswith(("http://", "https://"))
        yield ImportedEntry(title=title[:500], artists=artists, album=album, duration_ms=duration,
                            source_id=source_id, source_url=url or (location if is_url else None),
                            location=None if is_url else location, album_artist=album_artist,
                            genres=[genre] if genre else [])  # fmt: skip
        pending, album, album_artist, genre = None, None, None, None


def iter_pls(lines: Iterable[str], meta: PlaylistMeta) -> Iterator[ImportedEntry]:
    """PLS entries (``[playlist]``, ``FileN``/``TitleN``/``LengthN``, ``NumberOfEntries``) in the order of their
    numbers; an entry without ``FileN`` is skipped. The entries are gathered by number first (PLS doesn't promise
    any order of its lines)."""
    slots: dict[int, dict[str, str]] = {}
    for raw in lines:
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith((";", "#", "[")):
            continue
        match = _PLS_LINE.match(line)
        if match:
            slots.setdefault(int(match.group(2)), {})[match.group(1).lower()] = match.group(3).strip()
            continue
        key, _, value = line.partition("=")
        if key.strip().lower() == "numberofentries":
            try:
                meta.declared_entries = int(value.strip())
            except ValueError:
                meta.declared_entries = None
    for number in sorted(slots):
        slot = slots[number]
        location = (slot.get("file") or "").strip()[:4000]
        if not location:
            continue
        display = clean(slot.get("title"))
        title, artists = _split_display(display) if display else _title_from(location)
        length = slot.get("length")
        source_id, url = _spotify_id(location)
        is_url = location.lower().startswith(("http://", "https://"))
        yield ImportedEntry(title=title[:500], artists=artists, duration_ms=duration_ms(length, unit="s"),
                            source_id=source_id, source_url=url or (location if is_url else None),
                            location=None if is_url else location)  # fmt: skip


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def iter_xspf(stream: IO[bytes], meta: PlaylistMeta) -> Iterator[ImportedEntry]:
    """XSPF v1 tracks in ``trackList`` order (``location``, ``identifier`` incl. MusicBrainz URLs, ``title``,
    ``creator``, ``album``, ``trackNum``, ``duration`` in ms); the playlist's ``title``, ``annotation``, ``creator``,
    ``image``, ``date`` and ``identifier`` go to ``meta``. Read with defused XML (no entities, no external
    references); extensions are ignored. Raises ``UnreadableFile`` for a file that isn't XSPF."""
    from sonara.services.migrate.base import UnreadableFile
    from sonara.services.migrate.parsing import iter_xml

    path: list[str] = []
    elements: list[Any] = []
    track: dict[str, list[str]] | None = None
    for event, element in iter_xml(stream, events=("start", "end")):
        tag = _local(element.tag)
        if event == "start":
            if not path and tag != "playlist":
                raise UnreadableFile("This XML file isn't an XSPF playlist.", details={"reason": "malformed"})
            path.append(tag)
            elements.append(element)
            if path == ["playlist", "trackList", "track"]:
                track = {}
            continue
        depth = len(path)
        text = (element.text or "").strip()
        if track is not None and depth == 4 and path[:3] == ["playlist", "trackList", "track"] and text:
            track.setdefault(tag, []).append(text)
        elif depth == 2 and path[0] == "playlist" and text:
            if tag == "title":
                meta.name = clean(text, 200)
            elif tag == "annotation":
                meta.description = clean(text, 4000)
            elif tag == "creator":
                meta.creator = clean(text, 300)
            elif tag == "image" and text.lower().startswith("https://"):
                meta.image = text[:2000]
            elif tag == "date":
                meta.created_at = parse_datetime(text)
            elif tag == "identifier":
                meta.identifier = clean(text, 500)
        if depth == 3 and path == ["playlist", "trackList", "track"] and track is not None:
            entry = _xspf_entry(track)
            track = None
            if entry is not None:
                yield entry
        path.pop()
        elements.pop()
        if elements:  # keep memory flat: a finished element leaves its parent (iter_xml clears it)
            with suppress(ValueError):
                elements[-1].remove(element)


def _first(track: dict[str, list[str]], key: str) -> str | None:
    values = track.get(key)
    return values[0] if values else None


def _xspf_entry(track: dict[str, list[str]]) -> ImportedEntry | None:
    ids = _ids_from(track.get("identifier", []) + track.get("location", []))
    location, url = _entry_location(track.get("location", []))
    title = clean(_first(track, "title"))
    if not title:
        if not location and not url:
            return None
        title, artists = _title_from(location or url or "")
    else:
        artists = _split_artists_plain(_first(track, "creator"))
    number = _int_value(_first(track, "trackNum"))
    spotify = ids.get("spotify") or _spotify_id(url or "")
    return ImportedEntry(title=title[:500], artists=artists, album=clean(_first(track, "album")),
                         duration_ms=duration_ms(_first(track, "duration"), unit="ms"),
                         isrc=ids.get("isrc"), source_id=spotify[0] if spotify else None,
                         source_url=(spotify[1] if spotify and spotify[0] else None) or url, location=location,
                         musicbrainz_recording_id=ids.get("recording"), musicbrainz_release_id=ids.get("release"),
                         musicbrainz_artist_ids=ids["artists"][:10],
                         track_number=number if number is not None and 0 < number < 10_000 else None)  # fmt: skip


def _int_value(value: object) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _split_artists_plain(value: object) -> list[str]:
    """One artist per value unless it's clearly a list (``;``): "Earth, Wind & Fire" stays one artist."""
    text = clean(value, 1000)
    if not text:
        return []
    parts = re.split(r"\s*;\s*", text)
    return [p for p in (clean(x, 500) for x in parts) if p][:20]


def _as_list(value: object) -> list[object]:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def iter_jspf(path: Any, meta: PlaylistMeta) -> Iterator[ImportedEntry]:
    """JSPF tracks in order (``playlist.track``), with the MusicBrainz extension (``added_at``, artist and release
    identifiers); ``meta`` gets the playlist's ``title``, ``annotation``, ``creator``, ``date``, ``identifier`` and,
    from the extension, ``public`` and ``last_modified_at``. Streamed twice with ``ijson`` (the playlist's fields,
    then its tracks), never loaded whole. ``path`` is the file's path. Raises ``UnreadableFile`` for invalid JSON."""
    import ijson  # type: ignore[import-untyped]

    from sonara.services.migrate.base import UnreadableFile
    from sonara.services.migrate.parsing import iter_json_array

    wanted = {"playlist.title": "name", "playlist.annotation": "description", "playlist.creator": "creator",
              "playlist.date": "created_at", "playlist.identifier": "identifier", "playlist.image": "image",
              f"playlist.extension.{_JSPF_PLAYLIST_EXT}.public": "public",
              f"playlist.extension.{_JSPF_PLAYLIST_EXT}.last_modified_at": "modified_at"}  # fmt: skip
    found_playlist = False
    try:
        with open(path, "rb") as stream:
            for prefix, event, value in ijson.parse(stream, use_float=True):
                if prefix == "playlist" and event == "start_map":
                    found_playlist = True
                field_name = wanted.get(prefix)
                if field_name is None or event in (
                    "start_map",
                    "start_array",
                    "end_map",
                    "end_array",
                    "map_key",
                ):
                    continue
                if field_name == "name":
                    meta.name = clean(value, 200)
                elif field_name == "description":
                    meta.description = clean(value, 4000)
                elif field_name == "creator":
                    meta.creator = clean(value, 300)
                elif field_name == "created_at":
                    meta.created_at = parse_datetime(value)
                elif field_name == "modified_at":
                    meta.modified_at = parse_datetime(value)
                elif field_name == "identifier":
                    meta.identifier = clean(value, 500)
                elif (
                    field_name == "image" and isinstance(value, str) and value.lower().startswith("https://")
                ):
                    meta.image = value[:2000]
                elif field_name == "public" and isinstance(value, bool):
                    meta.public = value
    except ijson.JSONError:
        raise UnreadableFile("The file isn't valid JSON.", details={"reason": "malformed"}) from None
    if not found_playlist:
        raise UnreadableFile("This JSON file isn't a JSPF playlist (it has no \"playlist\").",
                             details={"reason": "malformed"})  # fmt: skip
    with open(path, "rb") as stream:
        for item in iter_json_array(stream, "playlist.track.item"):
            if isinstance(item, dict) and (entry := _jspf_entry(item)) is not None:
                yield entry


def _jspf_entry(item: dict[str, Any]) -> ImportedEntry | None:
    raw_extension = item.get("extension")
    extension: dict[str, Any] = raw_extension if isinstance(raw_extension, dict) else {}
    raw_mb = extension.get(_JSPF_TRACK_EXT)
    mb: dict[str, Any] = raw_mb if isinstance(raw_mb, dict) else {}
    identifiers = _as_list(item.get("identifier")) + _as_list(mb.get("artist_identifiers"))
    identifiers += _as_list(mb.get("release_identifier"))
    ids = _ids_from([*identifiers, *_as_list(item.get("location"))])
    location, url = _entry_location(_as_list(item.get("location")))
    title = clean(item.get("title"))
    if not title:
        if not location and not url:
            return None
        title, artists = _title_from(location or url or "")
    else:
        artists = _split_artists_plain(item.get("creator"))
    number = _int_value(item.get("trackNum"))
    spotify = ids.get("spotify") or _spotify_id(url or "")
    return ImportedEntry(title=title[:500], artists=artists, album=clean(item.get("album")),
                         duration_ms=duration_ms(item.get("duration"), unit="ms"), isrc=ids.get("isrc"),
                         source_id=spotify[0] if spotify else None,
                         source_url=(spotify[1] if spotify and spotify[0] else None) or url, location=location,
                         musicbrainz_recording_id=ids.get("recording"), musicbrainz_release_id=ids.get("release"),
                         musicbrainz_artist_ids=ids["artists"][:10], added_at=parse_datetime(mb.get("added_at")),
                         track_number=number if number is not None and 0 < number < 10_000 else None)  # fmt: skip


@dataclass(frozen=True, slots=True)
class CsvPreset:
    """How one tool writes playlist CSVs: header names that identify it (``signatures``: any one set of normalized
    headers, all present), extra header aliases per canonical column, how several artists share a cell and the
    duration unit. Header names come from each tool's own exports as observed; the column-mapping preview lets a
    person correct anything a preset gets wrong."""

    key: str
    label: str
    signatures: tuple[tuple[str, ...], ...]
    aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    artist_separator: str | None = None  # a regex; None: one artist per cell (";" still splits)
    duration_unit: str = "auto"


def header_key(header: str) -> str:
    """A header compared loosely: lowercase, without spaces, ``_`` and ``-``."""
    return "".join(ch for ch in header.strip().lower() if ch not in " _-")


CSV_PRESETS: tuple[CsvPreset, ...] = (
    CsvPreset("sonara", "Sonara playlist export", (("title", "artists", "durationms", "location"),),
              {"artist": ("artists",), "path": ("location",)}, r"\s*,\s*", "ms"),
    CsvPreset("exportify", "Exportify (Spotify)", (("trackuri", "artistname(s)"), ("trackuri", "trackname")),
              {"track_number": ("track number",), "album_artist": ("album artist name(s)",)}, r"\s*,\s*", "ms"),
    CsvPreset("tunemymusic", "TuneMyMusic", (("trackname", "artistname", "playlistname"),),
              {"playlist": ("playlist name",), "spotify_uri": ("spotify - id", "spotify id")}, r"\s*,\s*"),
    CsvPreset("soundiiz", "Soundiiz", (("title", "artist", "album", "isrc"),), {}, r"\s*,\s*"),
    CsvPreset("freeyourmusic", "FreeYourMusic", (("title", "artist", "album", "playlist"),),
              {"playlist": ("playlist",)}, r"\s*,\s*"),
    CsvPreset("mediamonkey", "MediaMonkey report", (("played#",), ("track#", "length"), ("title", "filename")),
              {"track_number": ("track #", "track#"), "play_count": ("played #", "played#"),
               "path": ("path", "filename", "location"), "duration": ("length",), "added_at": ("added",)},
              None),
)  # fmt: skip


def detect_csv_preset(headers: Iterable[str]) -> CsvPreset | None:
    """The preset whose signature the headers carry (the most specific first), or None for a generic CSV."""
    keys = {header_key(h) for h in headers}
    for preset in CSV_PRESETS:
        if any(all(header_key(h) in keys for h in signature) for signature in preset.signatures):
            return preset
    return None


def _cell(row: dict[str, str], name: str) -> str | None:
    value = row.get(name)
    if value is None:
        return None
    value = value.strip()
    if value.startswith(_FORMULA_PREFIX):  # a spreadsheet-safe export (Sonara's own) prefixes formulas with '
        value = value[1:]
    return value or None


def csv_entry(
    row: dict[str, str], preset: CsvPreset | None, *, duration_header: str | None = None
) -> ImportedEntry | None:
    """One CSV row (``{canonical column: text}``) as an entry, or None without a title. ``duration_header`` is the
    header the duration came from (``ms`` in it means milliseconds)."""
    title = clean(_cell(row, "title"))
    if not title:
        return None
    separator = preset.artist_separator if preset else None
    artist_text = clean(_cell(row, "artist"), 1000) or ""
    if separator:
        artists = [a for a in (clean(x, 500) for x in re.split(separator, artist_text)) if a][:20]
    else:
        artists = _split_artists_plain(artist_text)
    unit = preset.duration_unit if preset else "auto"
    if unit == "auto" and duration_header and "ms" in duration_header.lower():
        unit = "ms"
    source_id, url = _spotify_id(_cell(row, "spotify_uri") or "")
    bare = _cell(row, "spotify_uri")
    if source_id is None and bare and _BARE_SPOTIFY_ID.match(bare):
        source_id, url = f"spotify:track:{bare}", f"https://open.spotify.com/track/{bare}"
    number = _int_value(_cell(row, "track_number"))
    year = _int_value((_cell(row, "year") or "")[:4])
    genre = clean(_cell(row, "genre"), 200)
    return ImportedEntry(title=title[:500], artists=artists, album=clean(_cell(row, "album")),
                         duration_ms=duration_ms(_cell(row, "duration"), unit=unit), isrc=_isrc(_cell(row, "isrc")),
                         source_id=source_id, source_url=url, location=clean(_cell(row, "path"), 4000),
                         album_artist=clean(_cell(row, "album_artist")),
                         musicbrainz_recording_id=_mbid(_cell(row, "musicbrainz_recording_id")),
                         track_number=number if number is not None and 0 < number < 10_000 else None,
                         year=year if year is not None and 1000 <= year <= 2100 else None,
                         genres=[g for g in re.split(r"\s*[;,]\s*", genre) if g][:10] if genre else [],
                         added_at=parse_datetime(_cell(row, "added_at")),
                         playlist=clean(_cell(row, "playlist"), 200))  # fmt: skip


def iter_text(lines: Iterable[str]) -> Iterator[ImportedEntry]:
    """A plain list, one track per line (``Artist - Title`` or ``Title by Artist``); ``#`` lines are comments."""
    for raw in lines:
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        source_id, url = _spotify_id(line)
        title, artists = _split_display(line[:1000])
        yield ImportedEntry(title=title[:500], artists=artists, source_id=source_id, source_url=url)


def sonara_json_entry(item: object) -> ImportedEntry | None:
    """One track of Sonara's own JSON playlist export (``tracks[]``), or None without a title."""
    if not isinstance(item, dict):
        return None
    title = clean(item.get("title"))
    if not title:
        return None
    artists = item.get("artists")
    source_id, url = _spotify_id(item.get("spotify_uri") or item.get("url") or "")
    return ImportedEntry(title=title[:500],
                         artists=[a for a in (clean(x) for x in artists) if a][:20] if isinstance(artists, list)
                         else _split_artists(artists)[:20],
                         album=clean(item.get("album")), duration_ms=_int(item.get("duration_ms")),
                         isrc=_isrc(item.get("isrc")),
                         explicit=_bool(item.get("explicit")) if item.get("explicit") is not None else None,
                         source_id=source_id, source_url=url, location=clean(item.get("location"), 4000),
                         musicbrainz_recording_id=_mbid(item.get("musicbrainz_recording_id")),
                         added_at=parse_datetime(item.get("added_at")))  # fmt: skip


_SPOTIFY_LOCAL = re.compile(r"^spotify:local:([^:]*):([^:]*):([^:]*):(\d*)$")


def spotify_playlist_entry(item: object) -> ImportedEntry | None:
    """One item of a playlist in Spotify's account-data ``Playlist1.json`` (``items[]``): a catalog track (name, artist,
    album, URI, ``addedDate``) or a local file (``localTrack``, named in its ``spotify:local:`` URI). Episodes and
    audiobooks aren't music: None."""
    from urllib.parse import unquote_plus

    if not isinstance(item, dict):
        return None
    added = parse_datetime(item.get("addedDate"))
    track = item.get("track")
    if isinstance(track, dict):
        title = clean(track.get("trackName"))
        if not title:
            return None
        source_id, url = _spotify_id(track.get("trackUri"))
        return ImportedEntry(title=title[:500], artists=_split_artists(track.get("artistName"))[:20],
                             album=clean(track.get("albumName")), source_id=source_id, source_url=url,
                             added_at=added)  # fmt: skip
    local = item.get("localTrack")
    if isinstance(local, dict):
        match = _SPOTIFY_LOCAL.match(str(local.get("uri") or ""))
        if match:
            artist, album, title, seconds = (unquote_plus(g) for g in match.groups())
            if clean(title):
                return ImportedEntry(title=(clean(title) or "")[:500], artists=[a for a in [clean(artist)] if a],
                                     album=clean(album), duration_ms=duration_ms(seconds, unit="s"),
                                     added_at=added)  # fmt: skip
    return None
