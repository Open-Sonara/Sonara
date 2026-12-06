"""Streaming parsers for untrusted export files (decisions §3): nothing past 10 MB is ever loaded whole.

* :func:`iter_json_array` streams the items of a JSON array (or of an array under a key) with ``ijson``.
* :func:`iter_jsonl` reads JSON Lines one bounded line at a time.
* :func:`load_small_json` loads a JSON document of at most 10 MB.
* :class:`CsvReader` reads CSV/TSV with a size-limited field and a header-alias table: whatever a column is called
  in Exportify, TuneMyMusic, Soundiiz or MediaMonkey exports, it reaches the importer under one canonical name, and
  the preview lists the columns it recognized and the ones it didn't.
* :func:`iter_xml` walks XML (and XML property lists) with ``defusedxml``: entity declarations and external references
  are refused (billion laughs, XXE); elements are cleared as soon as they're handled.

Every failure raises :class:`~sonara.services.migrate.base.UnreadableFile` with a reason; nothing in a file is
executed or followed.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Iterator
from typing import IO, Any
from xml.etree.ElementTree import Element

import ijson  # type: ignore[import-untyped]
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import iterparse

from sonara.services.migrate.base import UnreadableFile

MAX_SMALL = 10 * 1024 * 1024
MAX_LINE = 1024 * 1024
MAX_FIELD = 64 * 1024

# canonical column -> header names seen in exports (compared case-insensitively, spaces and _ ignored)
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("title", "track name", "track", "name", "song", "song name", "track title"),
    "artist": ("artist", "artist name", "artist name(s)", "artists", "artist(s)", "performer"),
    "album": ("album", "album name", "release", "album title"),
    "album_artist": ("album artist", "album artist name(s)", "albumartist"),
    "duration": ("duration", "duration (ms)", "duration_ms", "length", "time", "track duration (ms)"),
    "isrc": ("isrc",),
    "spotify_uri": ("track uri", "spotify uri", "spotify track uri", "spotify id", "spotify track id", "uri"),
    "musicbrainz_recording_id": (
        "musicbrainz track id",
        "musicbrainz recording id",
        "mbid",
        "recording mbid",
    ),
    "added_at": ("added at", "date added", "added", "added date"),
    "playlist": ("playlist", "playlist name"),
    "position": ("position", "#", "track position", "index"),
    "path": ("path", "location", "file", "filename", "file path"),
    "year": ("year", "release year", "date", "release date"),
    "genre": ("genre", "genres"),
    "rating": ("rating", "my rating", "stars"),
    "play_count": ("play count", "plays", "playcount", "times played"),
}


def _malformed(message: str, reason: str = "malformed") -> UnreadableFile:
    return UnreadableFile(message, details={"reason": reason})


def iter_json_array(stream: IO[bytes], prefix: str = "item") -> Iterator[Any]:
    """The items of a JSON array streamed from ``stream`` (``prefix`` ``item`` for a top-level array,
    ``tracks.item`` for the array under ``tracks``). Numbers come as ``int``/``float``."""
    try:
        yield from ijson.items(stream, prefix, use_float=True)
    except ijson.JSONError as exc:
        raise _malformed(f"The file isn't valid JSON ({str(exc)[:120]}).") from None


def iter_jsonl(stream: IO[bytes], *, max_line: int = MAX_LINE) -> Iterator[Any]:
    """One JSON value per line (blank lines skipped; a line over ``max_line`` bytes is refused)."""
    number = 0
    while True:
        line = stream.readline(max_line + 1)
        if not line:
            return
        number += 1
        if len(line) > max_line and not line.endswith(b"\n"):
            raise _malformed(f"Line {number} is longer than {max_line // 1024} KB.")
        text = line.strip()
        if not text:
            continue
        try:
            yield json.loads(text)
        except (ValueError, UnicodeDecodeError):
            raise _malformed(f"Line {number} isn't valid JSON.") from None


def load_small_json(stream: IO[bytes], *, max_bytes: int = MAX_SMALL) -> Any:
    """A whole JSON document of at most ``max_bytes`` (larger ones must be streamed)."""
    data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise _malformed(f"The file is larger than {max_bytes // (1024 * 1024)} MB; it must be read in parts.",
                         "too_big_to_load")  # fmt: skip
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        raise _malformed("The file isn't valid JSON.") from None


def _key(header: str) -> str:
    return "".join(ch for ch in header.strip().lower() if ch not in " _-")


class CsvReader:
    """CSV or TSV rows as ``{canonical column: text}`` (``extra_aliases`` add to or override :data:`HEADER_ALIASES`).

    ``columns`` maps each recognized canonical column to the header it came from; ``unrecognized`` lists the other
    headers (shown in the preview). Fields are capped at ``max_field`` characters."""

    def __init__(self, stream: IO[bytes], *, delimiter: str | None = None,
                 extra_aliases: dict[str, tuple[str, ...]] | None = None, max_field: int = MAX_FIELD) -> None:  # fmt: skip
        self._text = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace", newline="")
        aliases = {**HEADER_ALIASES, **(extra_aliases or {})}
        lookup: dict[str, str] = {}
        for canonical, names in aliases.items():
            for name in (canonical, *names):
                lookup.setdefault(_key(name), canonical)
        sample = self._text.read(64 * 1024)
        if delimiter is None:
            try:
                delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = (
                    "\t"
                    if sample.split("\n", 1)[0].count("\t") > sample.split("\n", 1)[0].count(",")
                    else ","
                )
        rest = self._text
        self._source = _Chain(sample, rest)
        previous = csv.field_size_limit()
        csv.field_size_limit(max_field)
        self._restore_limit = previous
        self._reader = csv.reader(self._source, delimiter=delimiter)
        try:
            header = next(self._reader)
        except StopIteration:
            raise _malformed("The file is empty.") from None
        except csv.Error as exc:
            raise _malformed(f"The file isn't valid CSV ({str(exc)[:120]}).") from None
        self.headers = [h.strip() for h in header]
        self.columns: dict[str, str] = {}
        self._index: dict[str, int] = {}
        self.unrecognized: list[str] = []
        for index, name in enumerate(self.headers):
            found = lookup.get(_key(name))
            if found is not None and found not in self._index:
                canonical = found
                self._index[canonical] = index
                self.columns[canonical] = name
            elif name:
                self.unrecognized.append(name)
        self.delimiter = delimiter

    def __iter__(self) -> Iterator[dict[str, str]]:
        try:
            for number, row in enumerate(self._reader, start=2):
                if not any(cell.strip() for cell in row):
                    continue
                yield {c: row[i].strip() for c, i in self._index.items() if i < len(row)}
                del number
        except csv.Error as exc:
            raise _malformed(f"The file isn't valid CSV ({str(exc)[:120]}).") from None
        finally:
            csv.field_size_limit(self._restore_limit)


class _Chain:
    """Lines from an already-read sample followed by the rest of a text stream (for ``csv.reader``)."""

    def __init__(self, sample: str, rest: IO[str]) -> None:
        self._buffer = io.StringIO(sample)
        self._rest = rest
        self._tail = ""

    def __iter__(self) -> Iterator[str]:
        for line in self._buffer:
            if line.endswith("\n"):
                yield line
            else:
                self._tail = line
        first = True
        for line in self._rest:
            if first and self._tail:
                line, first = self._tail + line, False
            first = False
            yield line
        if first and self._tail:
            yield self._tail


def iter_xml(stream: IO[bytes], tags: Iterable[str] | None = None, *, events: tuple[str, ...] = ("end",)
             ) -> Iterator[tuple[str, Element]]:  # fmt: skip
    """``(event, element)`` pairs from XML, entities and external references refused. With ``tags`` only those
    elements' end events are yielded; every element is cleared once its end event was handled (keep what you need
    before the next one)."""
    wanted = set(tags) if tags is not None else None
    try:
        for event, element in iterparse(stream, events=events, forbid_dtd=False, forbid_entities=True,
                                        forbid_external=True):  # fmt: skip
            tag = element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""
            if wanted is None or tag in wanted:
                yield event, element
            if event == "end" and (wanted is None or tag in wanted):
                element.clear()
    except DefusedXmlException:
        raise UnreadableFile(
            "The file declares XML entities or external references, which Sonara doesn't read.",
            details={"reason": "entities"},
        ) from None
    except SyntaxError as exc:  # xml.etree.ElementTree.ParseError
        raise _malformed(f"The file isn't valid XML ({str(exc)[:120]}).") from None


def check_xml(stream: IO[bytes]) -> None:
    """Read a whole XML file once through the defused parser (no entities, no external references), keeping nothing:
    the pre-check before a parser that isn't defused (``plistlib``) may read it."""
    for _, element in iter_xml(stream):
        element.clear()


__all__ = ["HEADER_ALIASES", "MAX_SMALL", "CsvReader", "check_xml", "iter_json_array", "iter_jsonl", "iter_xml",
           "load_small_json"]  # fmt: skip
