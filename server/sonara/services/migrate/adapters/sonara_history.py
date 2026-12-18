"""A listening history exported by Sonara Insights (``sonara_history``; docs/API.md, "The history file").

Reads the ``sonara-history`` format as JSON Lines, CSV or JSON (``services/insights/history_file.py`` writes it), also from
a ZIP, streamed. Every play becomes a ``ListenRecord`` with the id it had where it was recorded, so that the same file can be
imported twice, and plays that are already in the history are merged with it.

What the file leaves open stays open: a play without a listened time is imported without one. Plays the file holds without a
name (the exporting account wasn't allowed to see them) are left out with their reason.
"""

from __future__ import annotations

import codecs
import io
import json
from collections.abc import Iterator
from typing import IO, Any, ClassVar, Literal, cast

from sonara.core.csv import plain_cell
from sonara.services.insights.history_file import ADAPTER, ARTIST_SEPARATOR, FIELDS, FORMAT, VERSION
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
    full,
    unsupported,
)
from sonara.services.migrate.base import UnreadableFile

HEAD = 64 * 1024
DEVICE_MAX = 120
_PRECISIONS = ("second", "minute", "day")
_REQUIRED = frozenset({"v", "id", "started_at", "title"})
_OTHER_FILES = (".txt", ".md", ".pdf", ".png", ".jpg", ".svg", ".html")
_NOT_OURS = "This isn't a listening history exported by Sonara."
_NEWER = "This history was exported by a newer version of Sonara. Update this server to import it."

Kind = Literal["csv", "json", "jsonl"]


class _Again(io.RawIOBase):
    """A stream whose first bytes were already read."""

    def __init__(self, head: bytes, rest: IO[bytes]) -> None:
        self._head, self._rest = head, rest

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        size = len(buffer)
        if self._head:
            chunk, self._head = self._head[:size], self._head[size:]
        else:
            chunk = self._rest.read(size)
        buffer[: len(chunk)] = chunk
        return len(chunk)


def _wanted(name: str) -> bool:
    """Parts worth opening: what isn't ours by its content says so itself."""
    base = ec.basename(name).lower()
    return not base.startswith(".") and not base.endswith(_OTHER_FILES)


def kind_of(head: bytes) -> Kind | None:
    """Which of the three forms a file has, by its first bytes (None: not a Sonara history)."""
    text = head.removeprefix(codecs.BOM_UTF8).decode("utf-8", "replace").lstrip()
    first = text.split("\n", 1)[0].strip()
    if first.startswith("{"):
        try:
            line = json.loads(first)
        except ValueError:
            line = None
        if isinstance(line, dict) and line.keys() >= _REQUIRED:
            return "jsonl"
        return "json" if f'"{FORMAT}"' in text[:2000] else None
    columns = {c.strip().strip('"').lower() for c in first.split(",")}
    return "csv" if columns >= _REQUIRED else None


def _flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    return {"true": True, "false": False}.get(str(value or "").strip().lower())


def _csv_rows(stream: IO[bytes]) -> Iterator[dict[str, Any]]:
    ours: dict[str, tuple[str, ...]] = {name: () for name in FIELDS if name not in parsing.HEADER_ALIASES}
    reader = parsing.CsvReader(stream, delimiter=",", extra_aliases=ours)
    # some of our columns go by the name they have in other programs' files there
    where = {header: canonical for canonical, header in reader.columns.items()}
    named = {where.get(field, field): field for field in FIELDS}
    for cells in reader:
        row: dict[str, Any] = {
            named[key]: plain_cell(cell) for key, cell in cells.items() if key in named and cell
        }
        row["artists"] = (row.get("artists") or "").split(ARTIST_SEPARATOR)
        yield row


def _json_rows(stream: IO[bytes]) -> Iterator[Any]:
    """The entries of ``plays``. The format and the version come first in the file."""
    for prefix, value in ec.iter_json_prefixes(stream, ("format", "version", "plays.item")):
        if prefix == "format" and value != FORMAT:
            raise UnreadableFile(_NOT_OURS, details={"reason": "not_ours"})
        if prefix == "version":
            _check_version(value)
        elif prefix == "plays.item":
            yield value


def _check_version(value: Any) -> None:
    number = hc.to_int(value)
    if number is None or number < 1:
        raise UnreadableFile(_NOT_OURS, details={"reason": "not_ours"})
    if number > VERSION:
        raise UnreadableFile(_NEWER, details={"reason": "newer"})


def _listen(row: dict[str, Any], source_user_id: str) -> Any:
    event_id = hc.text(row.get("id"), rec.ID_MAX) or hc.stable_id(
        "history", row.get("started_at"), row.get("title"), str(row.get("artists")), row.get("played_ms")
    )
    title = hc.text(row.get("title"))
    if not title or _flag(row.get("hidden")):
        return hc.SkippedItem(event_id, "no_metadata")
    started = hc.utc_from_iso(row.get("started_at"))
    if started is None:
        return hc.SkippedItem(event_id, "no_time")
    artists = row.get("artists")
    track = hc.track(title, artists if isinstance(artists, list) else [], row.get("album"),
                     duration_ms=row.get("duration_ms"), isrc_code=row.get("isrc"),
                     recording_mbid=row.get("musicbrainz_recording_id"))  # fmt: skip
    precision = row.get("time_precision")
    return rec.ListenRecord(
        source_event_id=event_id, started_at=started, track=track, source_user_id=source_user_id,
        time_precision=cast(Any, precision if precision in _PRECISIONS else "second"),
        played_ms=hc.to_int(row.get("played_ms")), duration_ms=hc.to_int(row.get("duration_ms")) or None,
        skipped=_flag(row.get("skipped")), counted=_flag(row.get("counted")),
        device_label=hc.text(row.get("device"), DEVICE_MAX))  # fmt: skip


def _parser(source_user_id: str) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        head = stream.read(HEAD).removeprefix(codecs.BOM_UTF8)  # an editor may have put one there
        kind = kind_of(head)
        if kind is None:
            raise UnreadableFile(_NOT_OURS, details={"reason": "not_ours"})
        whole = io.BufferedReader(_Again(head, stream))
        rows = {"csv": _csv_rows, "json": _json_rows, "jsonl": parsing.iter_jsonl}[kind](whole)
        for row in rows:
            if not isinstance(row, dict):
                yield ValueError(f"{ec.basename(name)}: a play isn't an object")
                continue
            if kind != "json":
                _check_version(row.get("v"))
            yield _listen(row, source_user_id)

    return parse


def _kinds(ctx: AdapterContext) -> list[Kind | None]:
    """What each part of the uploads is, by its first bytes."""

    def look(name: str, stream: IO[bytes]) -> Iterator[Any]:
        yield kind_of(stream.read(HEAD)) or "other"

    found = [item for page in hc.walk_files(ctx, None, _wanted, look) for item in page.records]
    return [None if kind == "other" else kind for kind in found]


class SonaraHistoryAdapter(BaseAdapter):
    id: ClassVar[str] = ADAPTER
    name: ClassVar[str] = "Sonara listening history"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = "Histories exported from Insights (CSV, JSON or JSON Lines)"
    categories: ClassVar[dict[str, Support]] = {"history": full()}
    export_formats: ClassVar[tuple[str, ...]] = ("jsonl", "csv", "json", "zip")
    limitations: ClassVar[tuple[str, ...]] = (
        "Only plays: playlists, favorites and ratings travel with a Sonara migration bundle.",
        "A play that went on on another device is imported as its parts.",
        "Plays the exporting account wasn't allowed to see have no name and are left out.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "A listening history exported from Insights, as it was downloaded.",
    )
    built: ClassVar[bool] = True

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        if not ctx.uploads:
            return ConnectionResult(ok=False, detail="Upload a listening history exported from Insights.")
        kinds = [k for k in _kinds(ctx) if k is not None]
        if not kinds:
            return ConnectionResult(ok=False, detail=_NOT_OURS)
        files = "1 file" if len(kinds) == 1 else f"{len(kinds)} files"
        return ConnectionResult(
            ok=True, detail=f"Found a Sonara listening history ({files}).", version=f"{VERSION}"
        )

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return f"{VERSION}" if ctx.uploads and any(_kinds(ctx)) else None

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = super().capabilities(ctx)
        if ctx.uploads:
            found = any(_kinds(ctx))
            report.categories["history"] = full() if found else unsupported(_NOT_OURS)
            report.version = f"{VERSION}" if found else None
        return report

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category != "history":
            return CategoryEstimate(category=category, unavailable="A listening history holds only plays.")
        counts = ec.tally(ctx, _wanted, _parser(""))
        return ec.tally_estimate(category, counts, [n for n in ec.parts(ctx) if _wanted(n)])

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category != "history":
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        yield from hc.walk_files(ctx, cursor, _wanted, _parser(source_user_id))


ADAPTERS = (SonaraHistoryAdapter(),)
