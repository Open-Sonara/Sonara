"""Shared pieces of the listening-history adapters (builder MH; decisions §10, §13): ListenBrainz, Last.fm, the
Spotify, Apple and Google Takeout exports.

* :class:`SkippedItem` is what an adapter yields for an item it deliberately doesn't import (a podcast episode, an
  audiobook, a play without track details, a "now playing" entry): the history and play count writers count it as
  *skipped* with its reason, never as an error.
* :func:`stable_id`, :func:`name_key`, :func:`text`, :func:`utc_from_epoch`, :func:`utc_from_iso` and :func:`track`
  build records the same way in every adapter, so a play read twice (two runs, the API and the export) gets the same
  source event id.
* :func:`walk_files` pages through the source's uploads (bare files and the members of ZIP/tar archives, through
  ``archives.open_archive``) with a resumable cursor ``{"u": upload index, "m": member name, "n": items consumed in
  that member}``. Pages hold at most :data:`PAGE_SIZE` records. Called again with a page's starting cursor it gives
  that page again (the engine resumes inside a page this way); nothing is ever loaded whole: members are streamed and
  a resumed member is re-read from its start, skipping what was consumed.
"""

from __future__ import annotations

import functools
import hashlib
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from sonara.services.library.text import search_key
from sonara.services.migrate import archives
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import AdapterContext, Page
from sonara.services.migrate.base import UnreadableFile

PAGE_SIZE = 1000
ARCHIVE_KINDS = ("zip", "tar", "gzip")
# 1970-01-01 .. 2100: anything outside is a broken timestamp, not a play
MIN_EPOCH, MAX_EPOCH = 0, 4_102_444_800

SKIP_REASONS: dict[str, str] = {
    "episode": "Podcast episodes aren't imported.",
    "audiobook": "Audiobooks aren't imported.",
    "video": "Videos that aren't music aren't imported.",
    "no_metadata": "The export has no track details for this play.",
    "now_playing": "A track that was still playing isn't a finished play.",
    "hated": "Hated recordings aren't imported.",
    "not_music": "Not a YouTube Music entry.",
    "no_time": "The export has no time for this play.",
    "superseded": "The extended streaming history in the same export has these plays with more detail.",
}


@dataclass(slots=True)
class SkippedItem:
    """An item an export holds that Sonara doesn't import (``reason``: a :data:`SKIP_REASONS` key). The writers
    count it as skipped; it never becomes an item failure."""

    source_event_id: str
    reason: str

    @property
    def text(self) -> str:
        return SKIP_REASONS.get(self.reason, self.reason)


_FAST_TEXT = re.compile(r"^[^<&\x00-\x1f\x7f]*$")
_SPACES = re.compile(r"\s+")


def text(value: Any, max_len: int = rec.TITLE_MAX) -> str | None:
    """Plain text from a source value (``records.text``, with a fast path for text without markup or control
    characters: exports hold millions of names)."""
    if value is None:
        return None
    raw = value if isinstance(value, str) else str(value)
    if len(raw) <= max_len and _FAST_TEXT.match(raw):
        cleaned = _SPACES.sub(" ", raw).strip()
        return cleaned or None
    return rec.text(raw, max_len)


def stable_id(*parts: Any) -> str:
    """A short stable id (32 hex characters of sha256) from the parts that identify an item at its source."""
    joined = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(joined.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def name_key(title: str | None, artist: str | None, album: str | None = None) -> str:
    """A recording's source id when the source gives no id: ``name:`` + normalized artist and title (folded,
    punctuation removed; decorations such as "(Live)" or "(Nightcore)" are kept, so versions stay apart)."""
    parts = [search_key(artist or ""), search_key(title or "")]
    if album:
        parts.append(search_key(album))
    return ("name:" + "|".join(parts))[: rec.ID_MAX]


def utc_from_epoch(value: Any) -> datetime | None:
    """A UTC time from UNIX seconds (or milliseconds when the number is that large); None when missing or absurd."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 100_000_000_000:  # milliseconds
        number /= 1000.0
    if not MIN_EPOCH <= number <= MAX_EPOCH:
        return None
    return datetime.fromtimestamp(number, UTC)


_SPACE_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(:\d{2}(\.\d+)?)?(.*)$")


def utc_from_iso(value: Any) -> datetime | None:
    """A UTC time from an ISO 8601-like text (``2024-03-01T12:00:00Z``, ``2024-03-01 12:00`` (UTC, as Spotify's
    account data export writes it), offsets, fractions); a time without a zone is taken as UTC. None when it isn't
    a time or falls outside 1970-2100."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    match = _SPACE_TIME.match(raw)
    if match:
        seconds = match.group(3) or ":00"
        rest = (match.group(5) or "").strip()
        if rest in ("UTC", "GMT"):
            rest = "Z"
        raw = f"{match.group(1)}T{match.group(2)}{seconds}{rest}"
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    parsed = parsed.astimezone(UTC)
    if not MIN_EPOCH <= parsed.timestamp() <= MAX_EPOCH:
        return None
    return parsed


def to_int(value: Any) -> int | None:
    """An integer from a number or numeric text (None otherwise; never negative)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_ISRC = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")


def mbid(value: Any) -> str | None:
    """A MusicBrainz id (lower case) found in a value (a bare id or a ``https://musicbrainz.org/recording/<id>`` URL)."""
    if not value:
        return None
    match = _MBID.search(str(value))
    return match.group(0).lower() if match else None


def isrc(value: Any) -> str | None:
    cleaned = str(value or "").strip().upper().replace("-", "")
    return cleaned if _ISRC.match(cleaned) else None


def track(title: Any, artists: Iterable[Any] | Any = (), album: Any = None, *, source_id: str | None = None,
          duration_ms: Any = None, isrc_code: Any = None, recording_mbid: Any = None, release_mbid: Any = None,
          artist_mbids: Iterable[Any] = (), provider_ids: dict[str, Any] | None = None) -> rec.TrackRecord:  # fmt: skip
    """A :class:`~sonara.services.migrate.records.TrackRecord` from what a history export says about a recording.
    ``source_id`` defaults to the strongest identity available: ``mbid:<recording id>``, then a global provider id
    (``spotify:track:<id>``, ``youtube:<video id>``), then :func:`name_key`."""
    names = [artists] if isinstance(artists, str) else list(artists or [])
    clean_artists = [a for a in (text(n, rec.NAME_MAX) for n in names) if a][:20]
    clean_title = text(title)
    clean_album = text(album)
    recording = mbid(recording_mbid)
    ids = {str(k): str(v)[:200] for k, v in (provider_ids or {}).items() if v}
    if source_id is None:
        if recording:
            source_id = f"mbid:{recording}"
        elif ids.get("spotify"):
            source_id = f"spotify:track:{ids['spotify']}"
        elif ids.get("youtube"):
            source_id = f"youtube:{ids['youtube']}"
        else:
            source_id = name_key(clean_title, clean_artists[0] if clean_artists else None)
    length = to_int(duration_ms)
    return rec.TrackRecord(source_id=rec.source_key(source_id), title=clean_title, artists=clean_artists,
                           album=clean_album, duration_ms=length if length else None, isrc=isrc(isrc_code),
                           musicbrainz_recording_id=recording, musicbrainz_release_id=mbid(release_mbid),
                           musicbrainz_artist_ids=[m for m in (mbid(a) for a in artist_mbids) if m][:20],
                           provider_ids=ids)  # fmt: skip


# --- paging through uploaded files -------------------------------------------------------------------------------

# (name, stream) -> items: a record, a SkippedItem or an exception instance (an item failure) per item
ParseFn = Callable[[str, IO[bytes]], Iterator[Any]]
# member name (or the upload's file name for a bare file) -> whether it holds this category's items
SelectFn = Callable[[str], bool]


def upload_names(ctx: AdapterContext) -> list[str]:
    """The original file names of ``ctx.uploads``, in the same order (``""`` when unknown). ``sources.context``
    leaves out uploads that aren't ready, so they're left out here too and the names stay aligned."""
    from sonara.models import MigrationUpload

    if ctx.db is None:
        return [""] * len(ctx.uploads)
    names: list[str] = []
    for upload_id in ctx.source.upload_ids or []:
        row = ctx.db.get(MigrationUpload, upload_id)
        if row is None or row.state != "ready" or not row.stored_path:
            continue
        names.append(str(row.filename) if row.filename else "")
    if len(names) != len(ctx.uploads):  # a context built by hand (tests, tools): names can't be trusted
        return [""] * len(ctx.uploads)
    return names


def _members(ctx: AdapterContext, index: int, select: SelectFn, stack: ExitStack,
             names: list[str]) -> list[tuple[str, Callable[[], Any]]]:  # fmt: skip
    """``(name, opener)`` of the parts of upload ``index`` that ``select`` wants, in a stable order."""
    path: Path = ctx.uploads[index]
    kind = ctx.upload_kinds[index] if index < len(ctx.upload_kinds) else "unknown"
    if kind in ARCHIVE_KINDS:
        archive = stack.enter_context(archives.open_archive(path, "zip" if kind == "zip" else "tar"))
        wanted = sorted((m for m in archive.members() if select(m.name)), key=lambda m: m.name)
        return [(m.name, functools.partial(archive.open, m)) for m in wanted]
    name = names[index] if index < len(names) and names[index] else path.name
    if not select(name):
        return []
    return [(name, functools.partial(path.open, "rb"))]


def _items(name: str, stream: IO[bytes], parse: ParseFn) -> Iterator[Any]:
    """``parse``'s items; a member that turns out unreadable half-way ends with its error as one item failure (the
    other members are still read)."""
    try:
        yield from parse(name, stream)
    except UnreadableFile as exc:
        yield UnreadableFile(f"{name or 'The file'}: {exc.message}", details=exc.details)


def walk_files(ctx: AdapterContext, cursor: dict[str, Any] | None, select: SelectFn, parse: ParseFn, *,
               page_size: int = PAGE_SIZE, total: int | None = None) -> Iterator[Page]:  # fmt: skip
    """Pages of what ``parse`` yields for every upload part ``select`` wants (see the module docstring). Items are
    counted as consumed one by one, so a page boundary can fall anywhere inside a member. The last page has no
    cursor (it may be empty when the previous page ended exactly at the end)."""
    start = cursor or {}
    first_upload, first_member, skip = int(start.get("u", 0)), str(start.get("m", "")), int(start.get("n", 0))
    names = upload_names(ctx)
    batch: list[Any] = []
    for index in range(first_upload, len(ctx.uploads)):
        with ExitStack() as stack:
            members = _members(ctx, index, select, stack, names)
            if index == first_upload and first_member:
                members = [m for m in members if m[0] >= first_member]
            for name, opener in members:
                consumed = skip if index == first_upload and name == first_member else 0
                with opener() as stream:
                    for number, item in enumerate(_items(name, stream, parse)):
                        if number < consumed:
                            continue
                        batch.append(item)
                        consumed = number + 1
                        if len(batch) >= page_size:
                            yield Page(
                                records=batch, cursor={"u": index, "m": name, "n": consumed}, total=total
                            )
                            batch = []
        first_member, skip = "", 0
    yield Page(records=batch, cursor=None, total=total)


def count_items(
    ctx: AdapterContext, select: SelectFn, parse: ParseFn, *, limit: int | None = None
) -> dict[str, int]:
    """For previews: ``{"records", "skipped", "failed"}`` over every wanted part (streamed; stops after ``limit``
    items when given)."""
    counts = {"records": 0, "skipped": 0, "failed": 0}
    seen = 0
    names = upload_names(ctx)
    for index in range(len(ctx.uploads)):
        with ExitStack() as stack:
            for name, opener in _members(ctx, index, select, stack, names):
                with opener() as stream:
                    for item in _items(name, stream, parse):
                        seen += 1
                        if isinstance(item, SkippedItem):
                            counts["skipped"] += 1
                        elif isinstance(item, BaseException):
                            counts["failed"] += 1
                        else:
                            counts["records"] += 1
                        if limit is not None and seen >= limit:
                            return counts
    return counts


__all__ = ["ARCHIVE_KINDS", "PAGE_SIZE", "SKIP_REASONS", "ParseFn", "SelectFn", "SkippedItem", "count_items",
           "isrc", "mbid", "name_key", "stable_id", "text", "to_int", "track", "upload_names", "utc_from_epoch",
           "utc_from_iso", "walk_files"]  # fmt: skip
