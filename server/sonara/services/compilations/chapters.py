"""Chapter sources for compilations: tracklists with timestamps, CUE sheets, JSON chapter files, video and embedded
chapters, album durations — parsed into one shape and checked against the recording's duration.

A chapter is ``{start_ms, end_ms, title, artist}``. When a source only gives starts, each chapter ends where the
next valid one starts and the last ends at the recording's duration (or an explicit end).

Album tracklists often give each track's *length* instead ("1. Title 3:42"). Lengths are recognised when the times
don't increase, or when trailing times add up to about the recording's duration; a caller can also say which it is.
Boundaries worked out from lengths are marked uncertain (gaps between songs aren't in a tracklist).
"""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass, field
from typing import Any

# 1:02:35 · 01:02:35 · 4:21 · 04:21 · 00:00:00.000 · 4:21.5
_TIME = r"(?:(?P<h>\d{1,2}):)?(?P<m>\d{1,3}):(?P<s>\d{2})(?:[.,](?P<f>\d{1,3}))?"
_TIME_RE = re.compile(_TIME)
_DASHES = "-\u2013\u2014\u2012\u2015|\u2022\u00b7~:"  # separators people put between parts
_LEAD = re.compile(
    r"^\s*(?:(?:track|tr\.?|#)\s*)?(?:(?P<num>\d{1,3})(?:[.)\]]\s*|\s+))?[\[(]?\s*" + _TIME
    + r"(?:\s*[" + _DASHES + r"]\s*(?:" + _TIME.replace("?P<", "?P<e") + r"))?\s*[\])]?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)  # fmt: skip
_TRAIL = re.compile(
    r"^\s*(?:(?P<num>\d{1,3})\s*[.)]\s*)?(?P<rest>.+?)\s*[\[(]?\s*" + _TIME + r"\s*[\])]?\s*$"
)
_TRACK_PREFIX = re.compile(r"^\s*(?:track|tr\.?)\s*(?P<num>\d{1,3})\s*", re.IGNORECASE)
_ARTIST_SPLIT = re.compile("\\s+[-\u2013\u2014|]\\s+")
_STRIP = " \t" + _DASHES + "\u200b\ufeff"


@dataclass(slots=True)
class Chapter:
    start_ms: int
    title: str
    artist: str | None = None
    end_ms: int | None = None
    line: int | None = None
    uncertain: bool = False  # inferred (lengths, durations, detection), not given

    def to_json(self) -> dict[str, Any]:
        return {"start_ms": self.start_ms, "end_ms": self.end_ms, "title": self.title, "artist": self.artist}


@dataclass(slots=True)
class Parsed:
    chapters: list[Chapter] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    origin: str = "tracklist"
    times: str = "starts"  # how a tracklist's times were read: starts | lengths


TIMES = ("auto", "starts", "lengths")
_MAX_TRACK_MS = 60 * 60 * 1000  # a "length" over an hour is a start time


def _ms(match: re.Match[str], prefix: str = "") -> int:
    hours = int(match.group(prefix + "h") or 0)
    minutes = int(match.group(prefix + "m"))
    seconds = int(match.group(prefix + "s"))
    fraction = match.group(prefix + "f")
    ms = int((fraction + "00")[:3]) if fraction else 0
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms


def _split_artist(text: str) -> tuple[str, str | None]:
    """'Artist - Title' -> ('Title', 'Artist'); a single part is just the title."""
    parts = _ARTIST_SPLIT.split(text, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[1].strip(), parts[0].strip()
    return text.strip(), None


@dataclass(slots=True)
class _Line:
    chapter: Chapter
    trailing: bool  # the time came after the title ("1. Song 3:42")
    ranged: bool  # "00:00 - 03:42 Song"


def _lines(text: str) -> list[_Line]:
    out: list[_Line] = []
    for number, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.strip().strip("​﻿")
        if not line or not _TIME_RE.search(line):
            continue
        prefix = _TRACK_PREFIX.match(line)
        if prefix:
            line = line[prefix.end() :]
        match = _LEAD.match(line)
        end_ms = None
        trailing = False
        if match and match.group("m") is not None:
            start = _ms(match)
            if match.group("em") is not None:
                end_ms = _ms(match, "e")
            rest = match.group("rest")
        else:
            trail = _TRAIL.match(line)
            if not trail:
                continue
            start, rest, trailing = _ms(trail), trail.group("rest"), True
        rest = rest.strip(_STRIP).strip()
        rest = re.sub(r"^\d{1,3}\s*[.)]\s+", "", rest)  # "05:18 2. Song"
        title, artist = _split_artist(rest)
        title = title.strip(_STRIP).strip() or f"Track {len(out) + 1}"
        chapter = Chapter(start_ms=start, end_ms=end_ms, title=title[:500], artist=artist[:500] if artist else None,
                          line=number)  # fmt: skip
        out.append(_Line(chapter, trailing, end_ms is not None))
    return out


def looks_like_lengths(times: list[int], *, trailing: bool, duration_ms: int | None) -> str | None:
    """Why a list of times reads as track lengths rather than start times, or None when they are starts.

    Lengths never include 0:00 and are under an hour each. They are lengths when they don't increase (start times
    always do), or, for times written after the titles, when they add up to about the recording's duration.
    """
    if len(times) < 2 or any(t <= 0 or t > _MAX_TRACK_MS for t in times):
        return None
    if any(b <= a for a, b in itertools.pairwise(times)):
        return "they don't increase"
    if trailing and duration_ms and abs(sum(times) - duration_ms) <= max(15_000, duration_ms * 0.03):
        return "they add up to the recording's length"
    return None


def _from_lengths(lines: list[_Line]) -> list[Chapter]:
    out: list[Chapter] = []
    position = 0
    for item in lines:
        c = item.chapter
        if item.ranged and c.end_ms is not None:  # an explicit range stays what it says
            out.append(c)
            position = c.end_ms
            continue
        out.append(Chapter(start_ms=position, end_ms=position + c.start_ms, title=c.title, artist=c.artist,
                           line=c.line, uncertain=True))  # fmt: skip
        position += c.start_ms
    return out


def parse_tracklist(text: str, *, times: str = "auto", duration_ms: int | None = None) -> Parsed:
    """Timestamps in any of the usual forms, one per line ("00:00 - Song", "0:00 Artist - Title",
    "Track 01 [00:00:00] - Opening", "1. Song 3:42", ranges "00:00 - 03:42 Song").

    ``times`` says how single times are read: ``starts``, ``lengths`` (album tracklists: each track starts where the
    previous one ends), or ``auto`` (lengths when :func:`looks_like_lengths` says so)."""
    out = Parsed(origin="tracklist")
    lines = _lines(text)
    single = [x for x in lines if not x.ranged]
    reason = None
    if times == "auto" and single and len(single) == len(lines):
        reason = looks_like_lengths([x.chapter.start_ms for x in single], trailing=all(x.trailing for x in single),
                                    duration_ms=duration_ms)  # fmt: skip
    if times == "lengths" or reason:
        out.chapters, out.times = _from_lengths(lines), "lengths"
        if reason:
            out.warnings.append(f"The times look like track lengths ({reason}), so each track starts where the "
                                "previous one ends. Choose start times if they are starts.")  # fmt: skip
    else:
        out.chapters = [x.chapter for x in lines]
    return out


def _cue_time(value: str) -> int | None:
    match = re.fullmatch(r"(\d{1,3}):(\d{2}):(\d{2})", value.strip())
    if not match:
        return None
    minutes, seconds, frames = (int(g) for g in match.groups())
    return (minutes * 60 + seconds) * 1000 + round(frames * 1000 / 75)


def parse_cue(text: str) -> Parsed:
    """A CUE sheet (TRACK/TITLE/PERFORMER/INDEX 01). Only the first FILE is used."""
    out = Parsed(origin="cue")
    album_artist: str | None = None
    current: dict[str, Any] | None = None
    files = 0
    for raw in (text or "").splitlines():
        line = raw.strip()
        upper = line.upper()
        if upper.startswith("FILE "):
            files += 1
            if files > 1:
                out.warnings.append("The CUE sheet has several files; only the first one is used.")
                break
        elif upper.startswith("TRACK "):
            if current and current.get("start") is not None:
                out.chapters.append(Chapter(current["start"], current.get("title") or f"Track {len(out.chapters) + 1}",
                                            current.get("artist") or album_artist))  # fmt: skip
            current = {}
        elif upper.startswith(("TITLE ", "PERFORMER ")):
            value = line.split(" ", 1)[1].strip().strip('"')[:500]
            key = "title" if upper.startswith("TITLE ") else "artist"
            if current is None:
                if key == "artist":
                    album_artist = value
            else:
                current[key] = value
        elif upper.startswith("INDEX 01") and current is not None:
            current["start"] = _cue_time(line.split()[-1])
    if current and current.get("start") is not None:
        out.chapters.append(Chapter(current["start"], current.get("title") or f"Track {len(out.chapters) + 1}",
                                    current.get("artist") or album_artist))  # fmt: skip
    return out


def _seconds(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return round(float(value) * 1000)
    if isinstance(value, str):
        match = _TIME_RE.fullmatch(value.strip())
        if match:
            return _ms(match)
        try:
            return round(float(value) * 1000)
        except ValueError:
            return None
    return None


def parse_json(data: Any) -> Parsed:
    """JSON chapters: a list of ``{start, end?, title, artist?}`` (seconds or "hh:mm:ss"), ``{"chapters": […]}`` as
    ffprobe (``start_time``/``end_time``/``tags.title``) and yt-dlp (``start_time``/``end_time``/``title``) write it,
    or ``start_ms``/``end_ms``."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return Parsed(origin="json", warnings=["This is not valid JSON."])
    items: Any = data.get("chapters") if isinstance(data, dict) else data
    out = Parsed(origin="json")
    if not isinstance(items, list):
        out.warnings.append("No chapters found in the JSON.")
        return out
    for n, item in enumerate(items[:1000]):
        if not isinstance(item, dict):
            continue
        start = item.get("start_ms") if isinstance(item.get("start_ms"), int) else _seconds(
            item.get("start", item.get("start_time")))  # fmt: skip
        end = (
            item.get("end_ms")
            if isinstance(item.get("end_ms"), int)
            else _seconds(item.get("end", item.get("end_time")))
        )
        tags: dict[str, Any] = item["tags"] if isinstance(item.get("tags"), dict) else {}
        title = str(item.get("title") or tags.get("title") or "").strip()
        if start is None:
            continue
        artist = item.get("artist") or tags.get("artist")
        if not artist and title:
            title, artist = _split_artist(title)
        out.chapters.append(Chapter(start_ms=start, end_ms=end, title=(title or f"Track {n + 1}")[:500],
                                    artist=str(artist)[:500] if artist else None))  # fmt: skip
    return out


def from_durations(durations_ms: list[int], titles: list[str] | None = None,
                   artists: list[str | None] | None = None) -> Parsed:  # fmt: skip
    """Boundaries from known track lengths (an album's tracks played back to back). They are inferred, so they are
    marked uncertain: a recording rarely plays tracks exactly back to back."""
    out = Parsed(origin="durations", times="lengths")
    position = 0
    for n, length in enumerate(durations_ms):
        title = titles[n] if titles and n < len(titles) else f"Track {n + 1}"
        artist = artists[n] if artists and n < len(artists) else None
        out.chapters.append(Chapter(start_ms=position, end_ms=position + length, title=title, artist=artist,
                                    uncertain=True))  # fmt: skip
        position += length
    return out


def detect(text: str, *, times: str = "auto", duration_ms: int | None = None) -> Parsed:
    """Pick the parser from the text: JSON, CUE or a tracklist."""
    stripped = (text or "").lstrip()
    if stripped.startswith(("{", "[")):
        return parse_json(stripped)
    if re.search(r"^\s*TRACK\s+\d+\s+AUDIO", text or "", re.IGNORECASE | re.MULTILINE):
        return parse_cue(text)
    return parse_tracklist(text, times=times, duration_ms=duration_ms)


@dataclass(slots=True)
class Checked:
    chapters: list[dict[str, Any]]
    warnings: list[str]
    errors: list[str]


def normalize(chapters: list[Chapter], duration_ms: int | None, *, min_length_ms: int = 1000) -> Checked:
    """Sort, drop exact duplicates, fill in ends from the next start (the last from the duration), and check
    everything against the recording's length. Chapters that can't be used are reported, not guessed."""
    warnings: list[str] = []
    errors: list[str] = []
    ordered = sorted(chapters, key=lambda c: (c.start_ms, c.line or 0))
    if [c.start_ms for c in chapters] != [c.start_ms for c in ordered]:
        warnings.append("The timestamps were not in order; they were sorted.")
    seen: set[int] = set()
    unique: list[Chapter] = []
    for chapter in ordered:
        if chapter.start_ms in seen:
            warnings.append(f"Two chapters start at {fmt(chapter.start_ms)}; the second one was dropped.")
            continue
        seen.add(chapter.start_ms)
        unique.append(chapter)
    out: list[dict[str, Any]] = []
    for index, chapter in enumerate(unique):
        if duration_ms is not None and chapter.start_ms >= duration_ms:
            errors.append(f"“{chapter.title}” starts at {fmt(chapter.start_ms)}, after the end of the recording "
                          f"({fmt(duration_ms)}).")  # fmt: skip
            continue
        following = unique[index + 1].start_ms if index + 1 < len(unique) else None
        end = chapter.end_ms
        if end is None or (following is not None and end > following):
            if end is not None and following is not None and end > following:
                warnings.append(
                    f"“{chapter.title}” overlaps the next chapter; it now ends at {fmt(following)}."
                )
            end = following if following is not None else duration_ms
        if end is None:
            errors.append(f"“{chapter.title}” has no end: the recording's length is unknown.")
            continue
        if duration_ms is not None and end > duration_ms:
            warnings.append(
                f"“{chapter.title}” ended after the recording; it now ends at {fmt(duration_ms)}."
            )
            end = duration_ms
        if end - chapter.start_ms < min_length_ms:
            errors.append(f"“{chapter.title}” at {fmt(chapter.start_ms)} is shorter than a second.")
            continue
        out.append({"start_ms": chapter.start_ms, "end_ms": end, "title": chapter.title, "artist": chapter.artist,
                    "uncertain": chapter.uncertain})  # fmt: skip
    if not out and not errors:
        errors.append("No chapters were found.")
    return Checked(out, warnings, errors)


def fmt(ms: int) -> str:
    seconds = ms // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
