"""Parse playlist files into a neutral structure.

Supported inputs (all without network access):

* Spotify account-data export: ``Playlist1.json`` (``{"playlists": [...]}``) and ``YourLibrary.json``
  (liked tracks). Spotify exports contain track names and URIs only — never audio.
* CSV: Exportify-style columns (``Track Name``, ``Artist Name(s)``, ``Album Name``, ``Duration (ms)``,
  ``ISRC``, ``Explicit``, ``Track URI``) or generic ``title``/``artist``/``album``/``duration``/``isrc``.
* JSON: Sonara's own export format (``{"name", "tracks": [{"title", "artists", ...}]}``).
* M3U / M3U8 with ``#EXTINF`` lines and file paths or URLs.
* Plain text: one track per line, ``Artist - Title`` or ``Title by Artist``.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from typing import Any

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
    entries: list[ImportedEntry] = []
    pending: tuple[int | None, str] | None = None
    playlist_name = name
    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        if line.upper().startswith("#PLAYLIST:"):
            playlist_name = clean(line.split(":", 1)[1], 200) or name
            continue
        if line.upper().startswith("#EXTINF"):
            match = _EXTINF.match(line)
            if match:
                seconds = match.group(1)
                duration = int(float(seconds) * 1000) if seconds and float(seconds) > 0 else None
                pending = (duration, match.group(2).strip())
            continue
        if line.startswith("#"):
            continue
        location = line[:4000]
        if pending:
            title, artists = _split_display(pending[1])
            duration = pending[0]
        else:
            stem = re.split(r"[\\/]", location)[-1].rsplit(".", 1)[0]
            title, artists = _split_display(stem)
            duration = None
        source_id, url = _spotify_id(location)
        is_url = location.lower().startswith(("http://", "https://"))
        entries.append(
            ImportedEntry(
                title=title[:500],
                artists=artists,
                duration_ms=duration,
                source_id=source_id,
                source_url=url or (location if is_url else None),
                location=None if is_url else location,
            )
        )
        pending = None
    return ImportedPlaylist(playlist_name, "", "m3u", _limit(entries))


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
