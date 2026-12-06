"""Apple Music data export (``apple_export``; builder MH, decisions §13).

The files Apple's privacy portal ("Get a copy of your data") gives, uploaded as the ZIP or as the files themselves.
Apple doesn't document their names or columns (research-sources.md §7b), so every reader is tolerant and driven by
the header row (``parsing.CsvReader`` with the aliases below); the preview lists, per file, the columns Sonara read
and the ones it didn't. Archives nested one level inside the upload (Apple wraps the "Apple Media Services" files in
an inner ZIP) are opened through ``export_common.expanded``.

* ``Apple Music Play Activity.csv`` → ``ListenRecord``: ``PLAY_END`` rows (or, without an event type column, rows
  with a play duration). ``played_ms`` only from the play duration column, ``skipped`` when the end reason says the
  track was skipped, the time from the event start (or end minus the play duration). IP addresses, countries, cities,
  user agents and device or account identifiers are never read.
* ``Apple Music - Play History Daily Tracks.csv`` → ``AggregateRecord`` per track ("150 plays stay 150 plays"):
  daily play and skip counts added up per track, first and last day played, listening time when the file has it.
  Never events. When several uploads hold daily files, a day already read from an earlier file is skipped in a later
  one (overlapping exports aren't counted twice).
* ``Apple Music Library Tracks.json`` → ``FavoriteRecord`` for loved tracks.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import IO, Any, ClassVar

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

DEVICE_MAX = 120
MAX_DAILY_TRACKS = 200_000
UNDOCUMENTED = "Apple doesn't document this format; Sonara reads the columns listed in the preview."

# canonical column -> header names (compared case-insensitively, spaces, "_" and "-" ignored)
PLAY_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("song name", "content name", "track name", "title", "item name"),
    "artist": ("artist name", "artist"),
    "container_artist": ("container artist name",),
    "album": ("album name", "album"),
    "container_album": ("container album name",),
    "description": ("item description", "track description"),
    "start": ("event start timestamp", "start timestamp", "play start timestamp"),
    "end": ("event end timestamp", "end timestamp", "play end timestamp"),
    "played_ms": ("play duration milliseconds", "play duration in milliseconds", "play duration ms"),
    "media_ms": ("media duration in milliseconds", "media duration milliseconds", "media duration ms"),
    "event_type": ("event type",),
    "end_reason": ("end reason type", "end reason"),
    "device": ("device type", "client platform", "platform"),
}
DAILY_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("song name", "track name", "title"),
    "artist": ("artist name", "artist"),
    "description": ("track description", "item description"),
    "date": ("date played", "play date", "date"),
    "play_count": ("play count", "plays"),
    "skip_count": ("skip count", "skips"),
    "played_ms": ("play duration milliseconds", "play duration in milliseconds", "play duration ms"),
    "year": (),  # the shared table reads "Date" as a year; here it's the day played
}
_DASH = re.compile(r"^(?P<artist>.+?)\s+[-\u2013\u2014]\s+(?P<title>.+)$")


def _base(name: str) -> str:
    return ec.basename(name).lower()


def _is_play_activity(name: str) -> bool:
    base = _base(name)
    return base.endswith(".csv") and "play activity" in base


def _is_daily(name: str) -> bool:
    base = _base(name)
    return base.endswith(".csv") and "play history daily tracks" in base


def _is_library(name: str) -> bool:
    base = _base(name)
    return base.endswith(".json") and "library tracks" in base


def _columns(reader: parsing.CsvReader, used: dict[str, tuple[str, ...]], name: str) -> dict[str, Any]:
    recognized = [reader.columns[k] for k in used if k in reader.columns]
    taken = set(recognized)
    return {"name": ec.basename(name), "recognized": recognized,
            "unrecognized": [h for h in reader.headers if h and h not in taken]}  # fmt: skip


def _split(description: str | None) -> tuple[str | None, str | None]:
    """``Artist - Title`` → (title, artist); a description without a dash is a title."""
    if not description:
        return None, None
    match = _DASH.match(description)
    if match:
        return hc.text(match.group("title")), hc.text(match.group("artist"), rec.NAME_MAX)
    return hc.text(description), None


def _names(row: dict[str, str]) -> tuple[str | None, str | None, str | None]:
    title = hc.text(row.get("title"))
    artist = hc.text(row.get("artist") or row.get("container_artist"), rec.NAME_MAX)
    album = hc.text(row.get("album") or row.get("container_album"))
    if not title or not artist:
        split_title, split_artist = _split(hc.text(row.get("description")))
        title, artist = title or split_title, artist or split_artist
    return title, artist, album


def _play_parser(source_user_id: str, columns: list[dict[str, Any]] | None = None) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        reader = parsing.CsvReader(stream, extra_aliases=PLAY_ALIASES)
        if columns is not None:
            columns.append(_columns(reader, PLAY_ALIASES, name))
        has_type = "event_type" in reader.columns
        for row in reader:
            played = hc.to_int(row.get("played_ms"))
            event_type = (row.get("event_type") or "").strip().upper()
            if has_type and event_type:
                if event_type != "PLAY_END":
                    continue  # PLAY_START, LYRIC_DISPLAY…: not a finished play
            elif not played:
                continue
            start_raw, end_raw = row.get("start"), row.get("end")
            title, artist, album = _names(row)
            event_id = hc.stable_id("apl", start_raw, end_raw, title, artist, row.get("played_ms"))
            if not title:
                yield hc.SkippedItem(event_id, "no_metadata")
                continue
            started = hc.utc_from_iso(start_raw)
            if started is None:
                ended = hc.utc_from_iso(end_raw)
                started = (
                    ended - timedelta(milliseconds=played)
                    if ended is not None and played is not None
                    else None
                )
            if started is None:
                yield hc.SkippedItem(event_id, "no_time")
                continue
            media = hc.to_int(row.get("media_ms"))
            yield rec.ListenRecord(source_event_id=event_id, started_at=started,
                                   track=hc.track(title, [artist] if artist else [], album,
                                                  duration_ms=media or None),
                                   source_user_id=source_user_id, time_precision="second", played_ms=played,
                                   duration_ms=media or None,
                                   skipped=True if "SKIP" in (row.get("end_reason") or "").upper() else None,
                                   device_label=hc.text(row.get("device"), DEVICE_MAX))  # fmt: skip

    return parse


def _day(value: str | None) -> datetime | None:
    raw = (value or "").strip()
    digits = raw.replace("-", "").replace("/", "")
    if len(digits) == 8 and digits.isdigit():
        try:
            return datetime(int(digits[:4]), int(digits[4:6]), int(digits[6:]), tzinfo=UTC)
        except ValueError:
            return None
    parsed = hc.utc_from_iso(raw)
    return parsed.replace(hour=0, minute=0, second=0, microsecond=0) if parsed else None


@dataclass(slots=True)
class _DailyRow:
    file: int
    day: datetime
    title: str
    artist: str | None
    plays: int
    skips: int
    played_ms: int | None


@dataclass(slots=True)
class _Totals:
    title: str
    artist: str | None
    plays: int = 0
    skips: int = 0
    played_ms: int | None = None
    first: datetime | None = None
    last: datetime | None = None


def _daily_parser(columns: list[dict[str, Any]] | None = None) -> hc.ParseFn:
    files = [0]

    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        files[0] += 1
        reader = parsing.CsvReader(stream, extra_aliases=DAILY_ALIASES)
        if columns is not None:
            columns.append(_columns(reader, DAILY_ALIASES, name))
        for number, row in enumerate(reader, start=2):
            title, artist, _album = _names(row)
            if not title:
                yield hc.SkippedItem(hc.stable_id("apl-daily", files[0], number), "no_metadata")
                continue
            day = _day(row.get("date"))
            if day is None:
                yield hc.SkippedItem(hc.stable_id("apl-daily", files[0], number), "no_time")
                continue
            yield _DailyRow(file=files[0], day=day, title=title, artist=artist,
                            plays=hc.to_int(row.get("play_count")) or 0, skips=hc.to_int(row.get("skip_count")) or 0,
                            played_ms=hc.to_int(row.get("played_ms")))  # fmt: skip

    return parse


def _aggregates(
    ctx: AdapterContext, source_user_id: str, columns: list[dict[str, Any]] | None = None
) -> list[Any]:
    """Every daily file's rows added up per track, then the records in a stable order: unreadable rows and skipped
    rows first (in file order), then one ``AggregateRecord`` per track sorted by its key. Memory is one entry per
    distinct track (at most :data:`MAX_DAILY_TRACKS`) plus the set of days read."""
    totals: dict[str, _Totals] = {}
    head: list[Any] = []
    covered: set[datetime] = set()
    current: set[datetime] = set()
    current_file = 0
    overflow = overlap = 0
    for page in hc.walk_files(ctx, None, _is_daily, _daily_parser(columns)):
        for item in page.records:
            if not isinstance(item, _DailyRow):
                head.append(item)
                continue
            if item.file != current_file:
                covered |= current
                current, current_file = set(), item.file
            if item.day in covered:
                overlap += 1
                continue
            current.add(item.day)
            key = hc.name_key(item.title, item.artist)
            entry = totals.get(key)
            if entry is None:
                if len(totals) >= MAX_DAILY_TRACKS:
                    overflow += 1
                    continue
                entry = totals[key] = _Totals(title=item.title, artist=item.artist)
            entry.plays += item.plays
            entry.skips += item.skips
            if item.played_ms is not None:
                entry.played_ms = (entry.played_ms or 0) + item.played_ms
            entry.first = item.day if entry.first is None else min(entry.first, item.day)
            entry.last = item.day if entry.last is None else max(entry.last, item.day)
    if overflow:
        head.append(UnreadableFile(f"{overflow:,} daily rows weren't added up: the files name more than "
                                   f"{MAX_DAILY_TRACKS:,} different tracks.", details={"reason": "too_large"}))  # fmt: skip
    result: list[Any] = head
    for key in sorted(totals):
        entry = totals[key]
        if not entry.plays and not entry.skips:
            continue
        last = entry.last or entry.first
        assert last is not None
        result.append(rec.AggregateRecord(source_key=rec.source_key(key),
                                          track=hc.track(entry.title, [entry.artist] if entry.artist else []),
                                          as_of=last + timedelta(days=1), source_user_id=source_user_id,
                                          play_count=entry.plays, skip_count=entry.skips,
                                          first_played_at=entry.first, last_played_at=last,
                                          listened_ms=entry.played_ms))  # fmt: skip
    if columns is not None and overlap:
        columns.append({"overlapping_rows": overlap})
    return result


_LOVED_FLAGS = {"loved", "isloved", "favorite", "favorited", "isfavorite", "favoritestatus", "favourite"}
_LIKE_RATINGS = {"tracklikerating", "likerating", "rating"}
_TRUE = {"true", "yes", "1", "loved", "favorite", "favorited", "like", "liked"}
_FAVORITE_DATES = ("datefavorited", "dateoffavorite", "favoritedate", "dateaddedtolibrary",
                   "dateaddedtoicloudmusiclibrary", "dateadded")  # fmt: skip


def _norm(key: Any) -> str:
    return "".join(ch for ch in str(key).lower() if ch not in " _-")


def _loved(entry: dict[str, Any]) -> bool:
    for key, value in entry.items():
        normalized = _norm(key)
        if normalized in _LOVED_FLAGS and (value is True or str(value).strip().lower() in _TRUE):
            return True
        if normalized in _LIKE_RATINGS and isinstance(value, str) and value.strip().upper() in ("LIKE", "LOVE",
                                                                                                "LOVED", "LIKED"):  # fmt: skip
            return True
    return False


def _library_parser(source_user_id: str) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        for raw in parsing.iter_json_array(stream, "item"):
            if not isinstance(raw, dict) or not _loved(raw):
                continue
            entry = {_norm(k): v for k, v in raw.items()}
            title = entry.get("title") or entry.get("name") or entry.get("songname") or entry.get("trackname")
            artist = entry.get("artist") or entry.get("artistname")
            if not hc.text(title):
                continue
            duration = entry.get("trackduration") or entry.get("duration") or entry.get("durationinmillis")
            track = hc.track(title, [artist] if artist else [], entry.get("album") or entry.get("albumname"),
                             duration_ms=duration)  # fmt: skip
            created = next((d for d in (hc.utc_from_iso(entry.get(k)) for k in _FAVORITE_DATES) if d), None)
            yield rec.FavoriteRecord(source_id=track.source_id, kind="track", source_user_id=source_user_id,
                                     track=track, created_at=created)  # fmt: skip

    return parse


class AppleExportAdapter(BaseAdapter):
    id: ClassVar[str] = "apple_export"
    name: ClassVar[str] = "Apple Music data export"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = (
        "Apple Media Services data exports (community-documented files)"
    )
    categories: ClassVar[dict[str, Support]] = {
        "history": partial("Read from Apple Music Play Activity.csv. " + UNDOCUMENTED),
        "play_counts": partial("Daily play counts from Play History Daily Tracks.csv. " + UNDOCUMENTED),
        "favorites": partial("Loved tracks from Apple Music Library Tracks.json. " + UNDOCUMENTED),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip", "csv", "json")
    limitations: ClassVar[tuple[str, ...]] = (
        UNDOCUMENTED,
        "File names and columns have changed between Apple's export versions: the preview shows what was read.",
        "Daily play counts are kept as counts per track (dates to the day), never as individual plays.",
        "IP addresses, locations, user agents and device or account identifiers in the export are never read.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "The Apple Media Services ZIP from privacy.apple.com, or its Apple Music files with their original names.",
    )
    built: ClassVar[bool] = True

    def _found(self, ctx: AdapterContext) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {"history": [], "play_counts": [], "favorites": []}
        for name in ec.parts(ctx):
            if _is_play_activity(name):
                found["history"].append(name)
            elif _is_daily(name):
                found["play_counts"].append(name)
            elif _is_library(name):
                found["favorites"].append(name)
        return found

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        if not ctx.uploads:
            return ConnectionResult(ok=False, detail="Upload your Apple Media Services data export.")
        with ec.expanded(ctx) as xctx:
            found = self._found(xctx)
        names = [ec.basename(n) for files in found.values() for n in files]
        if not names:
            return ConnectionResult(ok=False, detail=(
                "No Apple Music files found. Expected Apple Music Play Activity.csv, Apple Music - Play History Daily "
                "Tracks.csv or Apple Music Library Tracks.json."))  # fmt: skip
        return ConnectionResult(ok=True, detail="Found " + ", ".join(sorted(set(names))) + ".")

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = super().capabilities(ctx)
        if not ctx.uploads:
            return report
        with ec.expanded(ctx) as xctx:
            found = self._found(xctx)
        missing = {"history": "This export has no Apple Music Play Activity.csv.",
                   "play_counts": "This export has no Play History Daily Tracks file.",
                   "favorites": "This export has no Apple Music Library Tracks.json."}  # fmt: skip
        for category, reason in missing.items():
            if not found[category]:
                report.categories[category] = unsupported(reason)
        return report

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        columns: list[dict[str, Any]] = []
        with ec.expanded(ctx) as xctx:
            if category == "history":
                files = [ec.basename(n) for n in ec.parts(xctx) if _is_play_activity(n)]
                counts = ec.tally(xctx, _is_play_activity, _play_parser("", columns))
            elif category == "play_counts":
                files = [ec.basename(n) for n in ec.parts(xctx) if _is_daily(n)]
                counts = ec.Tally()
                plays = 0
                for item in _aggregates(xctx, "", columns):
                    counts.add(item)
                    if isinstance(item, rec.AggregateRecord):
                        plays += item.play_count
                columns.append({"plays": plays})
            elif category == "favorites":
                files = [ec.basename(n) for n in ec.parts(xctx) if _is_library(n)]
                counts = ec.tally(xctx, _is_library, _library_parser(""))
            else:
                return CategoryEstimate(
                    category=category, unavailable="An Apple Music export doesn't hold this."
                )
        overlap = sum(int(c.get("overlapping_rows", 0)) for c in columns)
        extra: dict[str, Any] = {"columns": [c for c in columns if "name" in c]}
        if category == "play_counts":
            extra["plays"] = sum(int(c.get("plays", 0)) for c in columns)
        estimate = ec.tally_estimate(category, counts, files, **extra)
        estimate.warnings.insert(0, UNDOCUMENTED)
        if overlap:
            estimate.warnings.append(
                f"{overlap:,} daily rows repeat days an earlier file already had and are left out."
            )
        return estimate

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category == "history":
            with ec.expanded(ctx) as xctx:
                yield from hc.walk_files(xctx, cursor, _is_play_activity, _play_parser(source_user_id))
        elif category == "favorites":
            with ec.expanded(ctx) as xctx:
                yield from hc.walk_files(xctx, cursor, _is_library, _library_parser(source_user_id))
        elif category == "play_counts":
            with ec.expanded(ctx) as xctx:
                items = _aggregates(xctx, source_user_id)
            start = int((cursor or {}).get("n", 0))
            total = len(items)
            for offset in range(start, max(total, start + 1), hc.PAGE_SIZE):
                following = offset + hc.PAGE_SIZE
                yield Page(records=items[offset:following], cursor={"n": following} if following < total else None,
                           total=total)  # fmt: skip
        else:
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)


ADAPTERS = (AppleExportAdapter(),)
