"""beets library export (``beets``; builder ML, decisions §13).

Contract: an uploaded ``beet export -l -f jsonlines -i '*'`` file read with ``parsing.iter_jsonl``. Tracks with MBIDs
and paths (``paths.map``), added dates; ``play_count``/``skip_count``/``last_played`` as ``AggregateRecord`` only when
the mpdstats plugin wrote them. mpdstats ``rating`` is computed, never imported as a rating. ``library.db`` is not read.

The file is read line by line from a byte offset, so a resumed job continues where it stopped and a library of any
size is never loaded at once (``beet export`` without ``-f jsonlines`` writes one JSON array, which is streamed too,
resuming by item number). Each item becomes a ``TrackRecord``: beets' item id is the source id (its MusicBrainz
recording id, then its path, when the export left the id out), ``path`` is where the file was on the beets machine
(path mappings translate it), ``mb_trackid``/``mb_albumid``/``mb_artistid``, ``isrc``, ``length``, ``added`` and the
usual tags. Last.fm counts written by the lastimport plugin (``lastfm_play_count``, ``play_count`` before beets 2.8)
can't be told apart from mpdstats counts in old exports; the preview says which fields it found.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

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
from sonara.services.migrate.adapters.files import Upload, uploads_of
from sonara.services.migrate.adapters.module import InvalidRecord
from sonara.services.migrate.parsing import MAX_LINE, iter_json_array

PAGE_SIZE = 1000
SNIFF_BYTES = 64 * 1024
ESTIMATE_LINES = 2_000_000
_TRACK_KEYS = ("path", "title", "mb_trackid", "artist", "album")
_STATS = ("play_count", "skip_count", "last_played")
NOT_READ = "beets' library.db isn't read: upload `beet export -l -f jsonlines -i '*'` output instead."


def _shape(upload: Upload) -> str | None:
    """``jsonl`` or ``array`` for a beets export, None for anything else."""
    with upload.path.open("rb") as stream:
        head = stream.read(SNIFF_BYTES)
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if text.startswith(b"["):
        sample = text[1:].lstrip()
        return (
            "array"
            if sample.startswith(b"{") and any(f'"{k}"'.encode() in head for k in _TRACK_KEYS)
            else None
        )
    if text.startswith(b"{"):
        first = text.split(b"\n", 1)[0]
        with contextlib.suppress(ValueError, UnicodeDecodeError):
            item = json.loads(first)
            if isinstance(item, dict) and any(k in item for k in _TRACK_KEYS):
                return "jsonl"
    return None


def _exports(ctx: AdapterContext) -> list[tuple[Upload, str]]:
    out = []
    for upload in uploads_of(ctx):
        if upload.kind in ("json", "jsonl", "text", "unknown"):
            shape = _shape(upload)
            if shape is not None:
                out.append((upload, shape))
    return out


def _when(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    with contextlib.suppress(OverflowError, OSError, ValueError):
        return datetime.fromtimestamp(float(value), UTC)
    return None


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _ids(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v)[:64] for v in value if v][:10]
    if isinstance(value, str) and value.strip():
        return [v.strip()[:64] for v in value.replace(";", "/").split("/") if v.strip()][:10]
    return []


def track_record(item: dict[str, Any]) -> rec.TrackRecord | None:
    """A beets item as a track record (None when it names no file and no recording)."""
    path = item.get("path") if isinstance(item.get("path"), str) else None
    mbid = rec.text(item.get("mb_trackid"), 64)
    item_id = _int(item.get("id"))
    source_id = f"item:{item_id}" if item_id is not None else (f"mbid:{mbid}" if mbid else (path or ""))
    if not source_id:
        return None
    length = item.get("length")
    year = _int(item.get("original_year")) or _int(item.get("year"))
    genres = [
        g.strip()[:100] for g in str(item.get("genre") or "").replace(";", ",").split(",") if g.strip()
    ][:10]
    extra: dict[str, Any] = {}
    for key in ("format", "bitrate", "samplerate", "bitdepth", "composer", "label"):
        if item.get(key) not in (None, "", 0):
            extra[key] = item[key] if isinstance(item[key], int | float) else rec.text(item[key], 200)
    return rec.TrackRecord(
        source_id=source_id[: rec.ID_MAX], title=rec.text(item.get("title")),
        artists=[a for a in [rec.text(item.get("artist"))] if a], album=rec.text(item.get("album")),
        album_artist=rec.text(item.get("albumartist")), track_number=_int(item.get("track")),
        disc_number=_int(item.get("disc")),
        duration_ms=int(float(length) * 1000) if isinstance(length, int | float) and not isinstance(length, bool)
        and length > 0 else None,
        year=year if year and 1000 <= year <= 2100 else None, isrc=rec.text(item.get("isrc"), 12),
        musicbrainz_recording_id=mbid, musicbrainz_release_id=rec.text(item.get("mb_albumid"), 64),
        musicbrainz_artist_ids=_ids(item.get("mb_artistids") or item.get("mb_artistid")),
        path=path[: rec.PATH_MAX] if path else None, genres=genres, added_at=_when(item.get("added")), extra=extra,
    )  # fmt: skip


def _stats(item: dict[str, Any]) -> tuple[int, int, datetime | None]:
    return (max(0, _int(item.get("play_count")) or 0), max(0, _int(item.get("skip_count")) or 0),
            _when(item.get("last_played")))  # fmt: skip


def _lines(path: Path, offset: int) -> Iterator[tuple[int, Any]]:
    """``(offset after the line, item or InvalidRecord)`` from a JSON lines file, starting at a byte offset."""
    with path.open("rb") as stream:
        stream.seek(offset)
        number = 0
        while True:
            line = stream.readline(MAX_LINE + 1)
            if not line:
                return
            number += 1
            if len(line) > MAX_LINE and not line.endswith(b"\n"):
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_LINE + 1)
                yield stream.tell(), InvalidRecord(f"An item is longer than {MAX_LINE // 1024} KB.")
                continue
            text = line.strip().lstrip(b"\xef\xbb\xbf")
            if not text:
                continue
            try:
                item = json.loads(text)
            except (ValueError, UnicodeDecodeError):
                yield stream.tell(), InvalidRecord("A line isn't valid JSON.")
                continue
            yield (
                stream.tell(),
                item if isinstance(item, dict) else InvalidRecord("A line isn't a beets item."),
            )


def _items(upload: Upload, shape: str, position: int) -> Iterator[tuple[int, Any]]:
    """``(position of the next item, item)``: byte offsets for JSON lines, item numbers for a JSON array."""
    if shape == "jsonl":
        yield from _lines(upload.path, position)
        return
    with upload.path.open("rb") as stream:
        for number, item in enumerate(iter_json_array(stream)):
            if number >= position:
                yield (
                    number + 1,
                    item if isinstance(item, dict) else InvalidRecord("An item isn't a beets item."),
                )


class BeetsAdapter(BaseAdapter):
    id: ClassVar[str] = "beets"
    name: ClassVar[str] = "beets (JSON lines export)"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = (
        "beet export -l -f jsonlines (any beets version with the export plugin)"
    )
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "play_counts": partial("Only when beets' mpdstats plugin recorded plays."),
        "ratings": unsupported("beets' mpdstats rating is computed from plays, not a rating someone gave."),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("jsonl",)
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = (NOT_READ,)
    built: ClassVar[bool] = True

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        exports = _exports(ctx)
        if not exports:
            return ConnectionResult(ok=False, detail=f"Upload a beets export. {NOT_READ}")
        return ConnectionResult(ok=True, detail=f"{len(exports)} beets export file(s).")

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        support = self.categories.get(category)
        if support is None or not support.runnable():
            return CategoryEstimate(category=category,
                                    unavailable=(support.reason if support else None) or "A beets export doesn't hold "
                                                                                         "it.")  # fmt: skip
        exports = _exports(ctx)
        if not exports:
            return CategoryEstimate(category=category, unavailable=f"No beets export is uploaded. {NOT_READ}")
        items = with_stats = with_path = with_mbid = invalid = lastfm = read = 0
        complete = True
        for upload, shape in exports:
            for _, item in _items(upload, shape, 0):
                read += 1
                if read > ESTIMATE_LINES:
                    complete = False
                    break
                if isinstance(item, InvalidRecord):
                    invalid += 1
                    continue
                items += 1
                plays, skips, last = _stats(item)
                with_stats += int(plays > 0 or skips > 0 or last is not None)
                with_path += int(isinstance(item.get("path"), str))
                with_mbid += int(bool(item.get("mb_trackid")))
                lastfm += int(item.get("lastfm_play_count") not in (None, 0))
        details = {"items": items, "with_path": with_path, "with_musicbrainz_id": with_mbid, "with_play_stats": with_stats,
                   "invalid": invalid, "complete": complete}  # fmt: skip
        warnings = []
        if category == "play_counts":
            if not with_stats:
                return CategoryEstimate(category=category, records=0, details=details,
                                        unavailable="This export has no play counts: beets records them only with the "
                                                    "mpdstats plugin.")  # fmt: skip
            warnings.append("Play counts and last-played dates are imported as totals per track (no individual plays "
                            "are added to your listening history).")  # fmt: skip
            if lastfm:
                warnings.append("Last.fm counts from the lastimport plugin aren't imported here: import your Last.fm "
                                "history instead.")  # fmt: skip
        if invalid:
            warnings.append(f"{invalid:,} line(s) can't be read and will be reported as failed.")
        if category == "library" and with_path < items:
            warnings.append(f"{items - with_path:,} item(s) have no path in the export.")
        records = (with_stats if category == "play_counts" else items) if complete else None
        return CategoryEstimate(category=category, records=records, details=details, warnings=warnings)

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        support = self.categories.get(category)
        if support is None or not support.runnable():
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        exports = _exports(ctx)
        start = int((cursor or {}).get("upload", 0))
        for number in range(start, len(exports)):
            upload, shape = exports[number]
            position = int((cursor or {}).get("position", 0)) if number == start else 0
            as_of = datetime.fromtimestamp(upload.path.stat().st_mtime, UTC)
            page: list[Any] = []
            for following, item in _items(upload, shape, position):
                record = self._record(category, item, as_of, source_user_id)
                if record is not None:
                    page.append(record)
                if len(page) >= PAGE_SIZE:
                    yield Page(records=page, cursor={"upload": number, "position": following})
                    page = []
            later = {"upload": number + 1, "position": 0} if number + 1 < len(exports) else None
            yield Page(records=page, cursor=later)

    @staticmethod
    def _record(category: str, item: Any, as_of: datetime, user: str) -> Any:
        if isinstance(item, InvalidRecord):
            return item
        track = track_record(item)
        if track is None:
            return InvalidRecord("An item names no file and no recording.")
        if category == "library":
            return track
        plays, skips, last = _stats(item)
        if not plays and not skips and last is None:
            return None
        return rec.AggregateRecord(source_key=f"plays:{track.source_id}"[: rec.ID_MAX], track=track, as_of=as_of,
                                   source_user_id=user, play_count=plays, skip_count=skips, last_played_at=last)  # fmt: skip


ADAPTERS = (BeetsAdapter(),)

__all__ = ["ADAPTERS", "NOT_READ", "BeetsAdapter", "track_record"]
