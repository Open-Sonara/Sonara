"""Lyrics: what is kept for each track, where it came from, and LRCLIB lookups.

Everything is stored in ``track_lyrics`` so lyrics keep working offline. Sources, best first:

    embedded synced lyrics > a sidecar ``.lrc`` file > LRCLIB word-synced > LRCLIB synced
    > the original's LRCLIB lyrics retimed (speed edits) > embedded plain lyrics > sidecar plain > LRCLIB plain

A speed edit (nightcore, sped up, slowed, daycore…) is rarely on LRCLIB itself, but its original usually is: its
synced lyrics (word timings too) are retimed by how much faster or slower the edit is, worked out from the two
lengths and checked against the kind of edit. Sonara keeps asking LRCLIB for the edit's own lyrics, which win.

Within the same kind of source, lyrics with word timings (enhanced LRC, ``<mm:ss.xx>`` before each word) beat
lyrics timed by line. A hand-edited entry is locked and always wins. Tags and sidecar files are read during
scans; LRCLIB is asked in the background (when prefetch is on) or when someone opens the lyrics of a track that
has none. Lookups that find nothing are retried after 30 days, failed lookups after a day, and LRCLIB lyrics
timed by line are checked again every 30 days in case someone has since synced them word by word.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import PathNotAllowed, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import AudioFile, Track, TrackLyrics
from sonara.providers.metadata import lrclib
from sonara.services import matching
from sonara.services.library import lyricsfile

if TYPE_CHECKING:
    from sonara.services.library.tags import AudioMetadata
    from sonara.services.settings import LyricsSettings

logger = logging.getLogger(__name__)

MAX_CHARS = 100_000
SIDECAR_MAX_BYTES = 512 * 1024
RETRY_NONE = timedelta(days=30)
RETRY_ERROR = timedelta(days=1)
RETRY_WORDS = timedelta(days=30)  # LRCLIB lyrics timed by line: has someone synced them word by word since?
MIN_SCORE = 80
MAX_DURATION_DELTA_S = 5
LOCAL_SOURCES = ("embedded", "sidecar")
ORIGINAL = "lrclib_original"  # the original's LRCLIB lyrics, retimed for a speed edit
# How much faster (above 1) or slower an edit plays than its original: original length / edit length.
SPEED_RATIOS = {"nightcore": (1.05, 1.6), "sped_up": (1.05, 1.6), "daycore": (0.6, 0.95), "slowed": (0.6, 0.95),
                "slowed_reverb": (0.6, 0.95), "8d_audio": (0.97, 1.03)}  # fmt: skip
# (source, level) where level is 2 for word timings, 1 for line timings and 0 for plain text.
_RANK = {
    ("embedded", 2): 20,
    ("sidecar", 2): 18,
    ("embedded", 1): 16,
    ("sidecar", 1): 14,
    ("lrclib", 2): 12,
    ("lrclib", 1): 10,
    (ORIGINAL, 2): 9,  # the original's lyrics, retimed for a speed edit: approximate, so below the edit's own
    (ORIGINAL, 1): 8,
    ("embedded", 0): 6,
    ("sidecar", 0): 4,
    ("lrclib", 0): 2,
}
LOOKUP_SOURCES = ("lrclib", ORIGINAL)  # stored lyrics LRCLIB may still improve on
_RUNNER_LOCK = "lyrics:runner"
_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
_META = re.compile(r"^\[([A-Za-z#][A-Za-z0-9#]*):(.*)\]$")
_WORD = re.compile(r"<(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)>")
_SPACE = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


# --- LRC text -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Word:
    time_ms: int
    end_ms: int | None  # None when nothing marks the end (the last word of a line without a closing time)
    text: str  # including the space that follows it, so a line's words join into its text


@dataclass(frozen=True, slots=True)
class Line:
    time_ms: int
    text: str
    words: tuple[Word, ...] = ()


def normalize(text: object) -> str | None:
    """Lyrics text with consistent newlines and no control characters, or None when empty."""
    if not isinstance(text, str):
        return None
    text = text.replace(chr(0xFEFF), "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _CONTROL.sub("", text).strip()
    return cleaned[:MAX_CHARS] or None


def _ms(minutes: str, seconds: str) -> int:
    return int(minutes) * 60_000 + round(float(seconds.replace(":", ".")) * 1000)


def _line_text(body: str) -> str:
    return _SPACE.sub(" ", _WORD.sub("", body)).strip()


def _words(body: str, line_ms: int) -> tuple[Word, ...]:
    """Word timings from an enhanced LRC line body (``<00:12.00>Hello <00:12.50>world<00:13.10>``).

    A word lasts until the next timestamp; a timestamp with no text after it only marks where the word before it
    ends. Text before the first timestamp starts with the line. Spaces are kept with the word they follow, so the
    words join into exactly the line's text.
    """
    parts = _WORD.split(body)
    if len(parts) == 1:
        return ()
    segments: list[tuple[int, str]] = [(line_ms, parts[0])] if parts[0].strip() else []
    segments += [(_ms(parts[i], parts[i + 1]), parts[i + 2]) for i in range(1, len(parts) - 2, 3)]
    words: list[Word] = []
    for i, (start, raw) in enumerate(segments):
        following = segments[i + 1][0] if i + 1 < len(segments) else None
        text = _SPACE.sub(" ", raw)
        if words and text.startswith(" "):
            if not words[-1].text.endswith(" "):
                last = words[-1]
                words[-1] = Word(last.time_ms, last.end_ms, last.text + " ")
            text = text.lstrip()
        elif not words:
            text = text.lstrip()
        if not text:
            continue  # only marks the end of the word before it
        end = following if following is not None and following >= start else None
        words.append(Word(start, end, text))
    if words and words[-1].text.endswith(" "):
        last = words[-1]
        words[-1] = Word(last.time_ms, last.end_ms, last.text.rstrip())
    return tuple(words)


def _shifted(line: Line, delta: int) -> Line:
    if not delta:
        return line
    words = tuple(
        Word(max(0, w.time_ms + delta), None if w.end_ms is None else max(0, w.end_ms + delta), w.text)
        for w in line.words
    )
    return Line(max(0, line.time_ms + delta), line.text, words)


def parse_lrc(text: str) -> list[Line]:
    """Timed lines from LRC text, in order, with the file's own ``[offset:]`` applied.

    A line may carry several timestamps (a repeated chorus). Word timings (enhanced LRC) are kept with each line;
    on a repeated line they're read as belonging to its first timestamp and moved along for the others.
    """
    offset = 0
    lines: list[Line] = []
    for raw in text.splitlines():
        raw = raw.strip()
        stamps: list[int] = []
        pos = 0
        while match := _STAMP.match(raw, pos):
            stamps.append(_ms(match.group(1), match.group(2)))
            pos = match.end()
        if stamps:
            body = raw[pos:]
            first = Line(stamps[0], _line_text(body), _words(body, stamps[0]))
            lines.extend(_shifted(first, stamp - stamps[0]) for stamp in stamps)
            continue
        meta = _META.match(raw)
        if meta and meta.group(1).lower() == "offset":
            with contextlib.suppress(ValueError):
                offset = int(meta.group(2).strip())
    # A positive [offset:] makes lyrics appear sooner.
    return sorted((_shifted(line, -offset) for line in lines), key=lambda x: x.time_ms)


def has_words(text: str | None) -> bool:
    """True when LRC text carries word timings."""
    return bool(text) and any(line.words for line in parse_lrc(text or ""))


def strip_words(text: str) -> str:
    """LRC text without word timings (what other players are sure to read), stamps and tags as they were."""
    out: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        pos = 0
        while match := _STAMP.match(stripped, pos):
            pos = match.end()
        out.append(stripped[:pos] + _line_text(stripped[pos:]) if pos else raw)
    return "\n".join(out)


def same_lines(a: str, b: str) -> bool:
    """True when two LRC texts have the same timed lines (word timings aside)."""
    return [(x.time_ms, x.text) for x in parse_lrc(a)] == [(x.time_ms, x.text) for x in parse_lrc(b)]


def looks_synced(text: str) -> bool:
    """True when most lyric lines carry LRC timestamps (some tags hold LRC text in the plain lyrics field)."""
    content = [ln.strip() for ln in text.splitlines() if ln.strip() and not _META.match(ln.strip())]
    timed = sum(1 for ln in content if _STAMP.match(ln))
    return timed > 0 and timed >= len(content) / 2 and any(line.text for line in parse_lrc(text))


def plain_from_lrc(text: str) -> str | None:
    lines = [line.text for line in parse_lrc(text)]
    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return normalize(collapsed)


# --- choosing what to keep -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Found:
    source: str  # embedded | sidecar | lrclib
    synced: str | None
    plain: str | None
    provider_id: str | None = None


def _found(
    source: str, synced: str | None, plain: str | None, provider_id: str | None = None
) -> Found | None:
    synced, plain = normalize(synced), normalize(plain)
    if synced and not looks_synced(synced):
        plain, synced = plain or synced, None
    if plain and not synced and looks_synced(plain):
        synced, plain = plain, None
    if synced and not plain:
        plain = plain_from_lrc(synced)
    if not (synced or plain):
        return None
    return Found(source, synced, plain, provider_id)


def _level(synced: str | None) -> int:
    return 2 if has_words(synced) else 1 if synced else 0


def _rank(source: str | None, synced: str | None) -> int:
    return _RANK.get((source or "", _level(synced)), 0)


def sync_status(track: Track, row: TrackLyrics | None) -> None:
    if row is None or row.status == "error":
        track.lyrics_status = "unknown"
    elif row.status == "found":
        track.lyrics_status = "synced" if row.synced_lrc else "available"
    else:
        track.lyrics_status = "none"


def _store(row: TrackLyrics, found: Found) -> None:
    if row.synced_lrc != found.synced:
        row.offset_ms = 0  # the timings changed, so an earlier correction no longer applies
    row.status = "found"
    row.source = found.source
    row.synced_lrc = found.synced
    row.plain_text = found.plain
    row.provider_id = found.provider_id
    row.error = None


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def decode_sidecar(data: bytes) -> str | None:
    """The lyrics in the bytes of a ``.lrc`` file (remote scans read sidecars from the bucket listing)."""
    return normalize(_decode(data)) if len(data) <= SIDECAR_MAX_BYTES else None


def _sidecar_relative(audio: AudioFile, suffix: str = ".lrc") -> str:
    return PurePosixPath(audio.relative_path.replace("\\", "/")).with_suffix(suffix).as_posix()


def read_sidecar(audio: AudioFile) -> str | None:
    """The text of ``<audio name>.lrc`` next to the file, if there is one (Phase 31: read from the bucket for a
    remote library)."""
    from sonara.services.storage import media

    if media.is_remote_root(audio.library_root):
        return _read_remote_sidecar(audio)
    root = Path(audio.library_root.path)
    for suffix in (".lrc", ".LRC"):
        try:
            path = safe_join(root, _sidecar_relative(audio, suffix))
            if not path.is_file() or path.stat().st_size > SIDECAR_MAX_BYTES:
                continue
            return normalize(_decode(path.read_bytes()))
        except (PathNotAllowed, OSError):
            continue
    return None


def _read_remote_sidecar(audio: AudioFile) -> str | None:
    from sqlalchemy.orm import object_session

    from sonara.services.storage import media, registry
    from sonara.services.storage.base import StorageError

    db = object_session(audio)
    if db is None:
        return None
    location = media.root_location(db, audio.library_root)
    if not location.enabled:
        return None
    adapter = registry.adapter_for(db, location)
    for suffix in (".lrc", ".LRC"):
        try:
            info = adapter.head(_sidecar_relative(audio, suffix))
            if info.size > SIDECAR_MAX_BYTES:
                continue
            return normalize(
                _decode(adapter.read_range(info.key, 0, max(0, info.size - 1)) if info.size else b"")
            )
        except StorageError:
            continue
    return None


def record_local(db: Session, track: Track, audio: AudioFile, meta: AudioMetadata) -> TrackLyrics | None:
    """Keep the lyrics found in the file's tags or a sidecar ``.lrc`` (called whenever a file is (re)read).

    Returns the stored entry, if any. The session is flushed so the entry is visible to later lookups.
    """
    candidates = [found for found in local_lyrics(audio, meta) if found is not None]
    best = max(candidates, key=lambda f: _rank(f.source, f.synced), default=None)
    row = db.get(TrackLyrics, track.id)
    if row is not None and row.locked:
        sync_status(track, row)
        return row
    if row is None:
        if best is None:
            sync_status(track, None)
            return None
        db.flush()  # the track row must exist first
        row = TrackLyrics(track_id=track.id, status="found")
        db.add(row)
        _store(row, best)
    elif row.status == "found" and row.source in LOCAL_SOURCES:
        if best is None:
            db.delete(row)  # the file no longer has lyrics: forget them so LRCLIB can be asked
            db.flush()
            sync_status(track, None)
            return None
        if (best.source, best.synced, best.plain) != (row.source, row.synced_lrc, row.plain_text):
            _store(row, best)
    elif best is not None:
        # e.g. the sidecar is the copy Sonara wrote from LRCLIB (written without word timings): keep LRCLIB's
        same_lyrics = (
            best.synced is not None
            and row.synced_lrc is not None
            and same_lines(best.synced, row.synced_lrc)
            and _level(best.synced) <= _level(row.synced_lrc)
        )
        better = row.status != "found" or _rank(best.source, best.synced) > _rank(row.source, row.synced_lrc)
        if better and not same_lyrics:
            _store(row, best)
    sync_status(track, row)
    db.flush()
    return row


def read_file(db: Session, track: Track) -> tuple[AudioFile, AudioMetadata] | None:
    """The primary file and its tags, read now (None when there's no file or it can't be read)."""
    from sonara.services.library.tags import UnreadableAudio, read_metadata, read_metadata_from
    from sonara.services.storage import media
    from sonara.services.storage.base import StorageError

    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None:
        return None
    try:
        if media.is_remote_root(audio.library_root):
            with media.open_reader(db, audio) as fh:
                meta = read_metadata_from(fh, name=PurePosixPath(audio.relative_path).name)
        else:
            meta = read_metadata(safe_join(Path(audio.library_root.path), audio.relative_path))
    except (UnreadableAudio, PathNotAllowed, OSError, StorageError, media.MediaUnavailable):
        return None
    return audio, meta


def local_lyrics(audio: AudioFile, meta: AudioMetadata) -> tuple[Found | None, Found | None]:
    """The lyrics in the file's tags and in its sidecar ``.lrc`` (either may be None)."""
    embedded = _found("embedded", meta.synced_lyrics, meta.lyrics)
    sidecar = _found(
        "sidecar", meta.sidecar_lrc if meta.sidecar_lrc is not None else read_sidecar(audio), None
    )
    return embedded, sidecar


def reread_local(db: Session, track: Track) -> TrackLyrics | None:
    """Read the primary file's tags and sidecar again (after a hand-edited entry is removed)."""
    read = read_file(db, track)
    if read is None:
        row = db.get(TrackLyrics, track.id)
        sync_status(track, row)
        return row
    return record_local(db, track, *read)


# --- LRCLIB -----------------------------------------------------------------------------------------------------


def settings(db: Session) -> LyricsSettings:
    from sonara.services.settings import LyricsSettings, get_group

    return get_group(db, "lyrics", LyricsSettings)


def lookup_state(db: Session, row: TrackLyrics | None, now: datetime | None = None) -> str:
    """Whether a lookup would run now: available | disabled | not_needed | later."""
    if not settings(db).lrclib_enabled:
        return "disabled"
    if row is None:
        return "available"
    if row.locked or (
        row.synced_lrc
        and (row.source not in LOOKUP_SOURCES or (row.source == "lrclib" and has_words(row.synced_lrc)))
    ):
        return "not_needed"
    if row.fetched_at is None:
        return "available"
    if row.next_retry_at is not None and row.next_retry_at <= (now or utcnow()):
        return "available"
    return "later"


def _candidate(record: lrclib.Record) -> matching.Candidate:
    duration = round(record.duration_s * 1000) if record.duration_s else None
    return matching.Candidate(
        title=record.title, artists=[record.artist], album=record.album, duration_ms=duration
    )


def _has_content(record: lrclib.Record) -> bool:
    return bool(record.synced or record.plain or record.instrumental)


def find(ref: matching.TrackRef) -> lrclib.Record | None:
    """The LRCLIB record for a track: the exact signature lookup, else the best scored search result."""
    artist = ref.artists[0]
    duration_s = round(ref.duration_ms / 1000) if ref.duration_ms else None
    exact = lrclib.get(ref.title, artist, ref.album, duration_s)
    if exact is not None and _has_content(exact):
        return exact
    best: lrclib.Record | None = None
    best_value = -1
    edit = _speed_kinds(ref.title)
    for record in lrclib.search(matching.bare_title(ref.title), artist):
        if not _has_content(record) or bool(_speed_kinds(record.title)) != bool(edit):
            continue  # an edit never takes the original's timing as it is, nor the other way round
        result = matching.score(ref, _candidate(record))
        delta = result.factors.get("duration_delta_s")
        if result.score < MIN_SCORE or (isinstance(delta, int | float) and delta > MAX_DURATION_DELTA_S):
            continue
        value = (
            result.score
            + (6 if record.synced else 0)
            + (3 if record.word_synced else 0)
            + (0 if record.instrumental else 1)
        )
        if value > best_value:
            best, best_value = record, value
    return best


def _row(db: Session, track: Track) -> TrackLyrics:
    row = db.get(TrackLyrics, track.id)
    if row is None:
        row = TrackLyrics(track_id=track.id, status="none")
        db.add(row)
    return row


def _failed(db: Session, track: Track, message: str, now: datetime) -> None:
    row = _row(db, track)
    if row.status != "found":
        row.status = "error"
    row.error = message[:500]
    row.fetched_at = now
    row.next_retry_at = now + RETRY_ERROR
    sync_status(track, row)


def _write_sidecar(db: Session, track: Track, synced: str) -> bool:
    """Save fetched synced lyrics as ``<audio name>.lrc`` (opt-in; managed roots only; never overwrites).

    Callers pass the lyrics without word timings: not every player reads enhanced LRC.
    """
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None or not audio.library_root.managed or audio.library_root.read_only:
        return False
    from sonara.services.storage import media

    if media.is_remote_root(audio.library_root):  # Phase 31: next to the object, never overwriting
        return media.write_sidecar(db, audio, ".lrc", (synced + "\n").encode("utf-8"))
    try:
        target = safe_join(Path(audio.library_root.path), _sidecar_relative(audio))
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    except (PathNotAllowed, OSError) as exc:
        logger.info("could not write lyrics file", extra={"track_id": str(track.id), "reason": str(exc)})
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(synced + "\n")
    except OSError:
        target.unlink(missing_ok=True)
        return False
    return True


def _from_record(record: lrclib.Record) -> Found | None:
    """What an LRCLIB record holds: its Lyricsfile when that has word timings, else its LRC and plain text."""
    synced, plain = record.synced, record.plain
    if record.word_synced and record.lyricsfile:
        try:
            document = lyricsfile.parse(record.lyricsfile)
        except lyricsfile.Invalid as exc:
            logger.info(
                "unreadable Lyricsfile from LRCLIB", extra={"lrclib_id": record.id, "reason": str(exc)}
            )
        else:
            words = lyricsfile.to_lrc(document) if document.word_synced else None
            if words:
                synced, plain = words, document.plain or plain
    return _found("lrclib", synced, plain, record.id)


def _speed_kinds(title: str | None) -> set[str]:
    from sonara.services.versions import detect

    return detect.parse(title).slugs & set(SPEED_RATIOS)


def speed_edit(track: Track) -> str | None:
    """The kind of speed edit a track is (nightcore, sped up…), from its title or the title of its source."""
    from sonara.services.versions import detect

    slugs = detect.parse(track.title).slugs
    if track.source_title:
        slugs |= detect.parse(track.source_title, origin="source_title").slugs
    return next((kind for kind in SPEED_RATIOS if kind in slugs), None)


def retime(lrc: str, ratio: float) -> str | None:
    """LRC with every line and word time divided by ``ratio`` (a faster edit's lyrics come sooner)."""
    lines = [
        lyricsfile.Line(line.text, round(line.time_ms / ratio), None,
                        tuple(lyricsfile.Word(w.text, round(w.time_ms / ratio),
                                              None if w.end_ms is None else round(w.end_ms / ratio)) for w in line.words))
        for line in parse_lrc(lrc)
    ]  # fmt: skip
    return lyricsfile.to_lrc(lyricsfile.Document(lines=tuple(lines), plain=None, instrumental=False))


def _from_original(db: Session, track: Track, ref: matching.TrackRef) -> Found | None:
    """For a speed edit without lyrics of its own: the original's synced lyrics from LRCLIB, retimed to it."""
    from sonara.models import RecordingArtistCredit
    from sonara.services.versions import detect

    kind = speed_edit(track)
    if kind is None or not track.duration_ms or not ref.artists:
        return None
    named = db.scalar(select(RecordingArtistCredit.name).where(RecordingArtistCredit.track_id == track.id,
                                                               RecordingArtistCredit.role == "original_artist").limit(1))  # fmt: skip
    artist = named or ref.artists[0]
    title = detect.parse(track.title).base_title
    original = matching.TrackRef(title=title, artists=(artist,))
    low, high = SPEED_RATIOS[kind]
    best: tuple[int, lrclib.Record, float] | None = None
    for record in lrclib.search(matching.bare_title(title), artist):
        if not record.synced or not record.duration_s or detect.parse(record.title).slugs & set(SPEED_RATIOS):
            continue
        ratio = record.duration_s * 1000 / track.duration_ms
        if not low <= ratio <= high:
            continue
        candidate = matching.Candidate(
            title=record.title, artists=[record.artist], album=record.album, duration_ms=None
        )
        result = matching.score(original, candidate)
        value = result.score + (3 if record.word_synced else 0)
        if result.score >= MIN_SCORE and (best is None or value > best[0]):
            best = (value, record, ratio)
    if best is None:
        return None
    _, record, ratio = best
    source = _from_record(record)
    if source is None or not source.synced:
        return None
    retimed = retime(source.synced, ratio)
    return Found(ORIGINAL, retimed, source.plain, record.id) if retimed else None


def fetch(db: Session, track: Track) -> str:
    """Ask LRCLIB about one track and keep the result if it beats what is stored.

    Returns found | none | instrumental | error | unavailable | skipped. Better local lyrics are never
    replaced, and a locked (hand-edited) entry is left alone.
    """
    from sonara.services.metadata.enrichment import track_ref

    row = db.get(TrackLyrics, track.id)
    if row is not None and row.locked:
        return "skipped"
    now = utcnow()
    ref = track_ref(db, track)
    try:
        record = find(ref) if ref.artists and ref.title.strip() else None
    except lrclib.Unavailable as exc:
        _failed(db, track, str(exc), now)
        return "unavailable"
    except lrclib.LrclibError as exc:
        _failed(db, track, str(exc), now)
        return "error"
    row = _row(db, track)
    row.fetched_at = now
    found = _from_record(record) if record is not None else None
    if (found is None or found.synced is None) and not (record is not None and record.instrumental):
        try:
            retimed = _from_original(db, track, ref)
        except lrclib.LrclibError:
            retimed = None
        if retimed is not None:
            found = Found(
                ORIGINAL,
                retimed.synced,
                retimed.plain or (found.plain if found else None),
                retimed.provider_id,
            )
    if found is not None:
        outcome = "found"
        current = _rank(row.source, row.synced_lrc) if row.status == "found" else 0
        new = _rank(found.source, found.synced)
        # Better lyrics replace what's stored; a newer LRCLIB record replaces an older one unless it has less
        # (word timings aren't lost to a record timed by line).
        if new > current or (new == current and row.source == found.source):
            _store(row, found)
            if found.synced and found.source == "lrclib" and settings(db).write_sidecar:
                _write_sidecar(db, track, strip_words(found.synced))
        row.error = None
        level = _level(row.synced_lrc)
        final = row.source == "lrclib" and level == 2
        row.next_retry_at = None if final else now + (RETRY_WORDS if level else RETRY_NONE)
    elif record is not None and record.instrumental:
        outcome = "instrumental"
        if row.status != "found":
            row.status, row.source, row.provider_id = "instrumental", "lrclib", record.id
            row.synced_lrc = row.plain_text = row.error = None
        row.next_retry_at = None
    else:
        outcome = "none"
        if row.status != "found":
            row.status, row.source, row.provider_id = "none", None, None
            row.synced_lrc = row.plain_text = row.error = None
        else:
            row.error = None
        row.next_retry_at = now + RETRY_NONE
    sync_status(track, row)
    return outcome


def due_track_ids(db: Session, limit: int) -> list[uuid.UUID]:
    now = utcnow()
    stmt = (
        select(Track.id)
        .outerjoin(TrackLyrics, TrackLyrics.track_id == Track.id)
        .where(
            Track.available.is_(True),
            or_(
                TrackLyrics.track_id.is_(None),
                and_(
                    TrackLyrics.locked.is_(False),
                    TrackLyrics.synced_lrc.is_(None),
                    or_(TrackLyrics.fetched_at.is_(None), TrackLyrics.next_retry_at <= now),
                ),
                # LRCLIB lyrics timed by line, checked again for word timings (none is due once they have them)
                and_(
                    TrackLyrics.locked.is_(False),
                    TrackLyrics.source.in_(LOOKUP_SOURCES),
                    TrackLyrics.next_retry_at <= now,
                ),
            ),
        )
        .order_by(TrackLyrics.fetched_at.asc().nulls_first(), Track.added_at.desc())
        .limit(limit)
    )
    return list(db.scalars(stmt))


def run_pending(*, max_tracks: int = 300, budget_s: float = 270) -> dict[str, int]:
    """Background lookups for tracks without synced lyrics, one request at a time. One runner at a time."""
    redis = get_redis()
    if not redis.set(_RUNNER_LOCK, "1", nx=True, ex=int(budget_s) + 120):
        return {"skipped": 1}
    counts: dict[str, int] = {}
    started = time.monotonic()
    session_factory = get_sessionmaker()
    try:
        with session_factory() as db:
            cfg = settings(db)
            if not (cfg.lrclib_enabled and cfg.prefetch):
                return {"disabled": 1}
            ids = due_track_ids(db, max_tracks)
        for track_id in ids:
            if time.monotonic() - started > budget_s:
                break
            with session_factory() as db:
                track = db.get(Track, track_id)
                if track is None:
                    continue
                try:
                    outcome = fetch(db, track)
                    db.commit()
                except Exception:
                    logger.exception("lyrics lookup failed", extra={"track_id": str(track_id)})
                    db.rollback()
                    outcome = "error"
                    with session_factory() as fresh:
                        fresh_track = fresh.get(Track, track_id)
                        if fresh_track is not None:
                            _failed(fresh, fresh_track, "unexpected error", utcnow())
                            fresh.commit()
                counts[outcome] = counts.get(outcome, 0) + 1
                if outcome == "unavailable":
                    break  # LRCLIB is down or limiting us: try again next run
    finally:
        redis.delete(_RUNNER_LOCK)
    if counts:
        logger.info("lyrics run finished", extra=counts)
    return counts


# --- editing ------------------------------------------------------------------------------------------------------


def save_user(db: Session, track: Track, *, lrc: str | None, plain: str | None, instrumental: bool,
              language: str | None) -> TrackLyrics:  # fmt: skip
    """Store hand-edited lyrics (or mark the track instrumental) and lock them against automatic changes."""
    lrc, plain = checked_text(lrc, plain, instrumental)
    return store_locked(db, track, lrc=lrc, plain=plain, instrumental=instrumental, source="user",
                        provider_id=None, language=(language or "").strip()[:16] or None)  # fmt: skip


def checked_text(lrc: str | None, plain: str | None, instrumental: bool) -> tuple[str | None, str | None]:
    """Lyrics text someone entered, normalized, or ``ValidationFailed`` when it can't be stored."""
    lrc, plain = normalize(lrc), normalize(plain)
    if instrumental and (lrc or plain):
        raise ValidationFailed({"instrumental": ["an instrumental track can't also have lyrics"]})
    if not instrumental and not (lrc or plain):
        raise ValidationFailed({"lrc": ["enter lyrics, or mark the track as instrumental"]})
    if lrc and not looks_synced(lrc):
        raise ValidationFailed({"lrc": ["each line needs an LRC timestamp such as [01:23.45]"]})
    return lrc, plain


def store_locked(db: Session, track: Track, *, lrc: str | None, plain: str | None, instrumental: bool,
                 source: str, provider_id: str | None, language: str | None,
                 offset_ms: int | None = None) -> TrackLyrics:  # fmt: skip
    """Keep lyrics someone chose or edited, locked so lookups and rescans never replace them.

    ``offset_ms`` None keeps the stored correction while the timings stay the same (and resets it when they change).
    """
    row = _row(db, track)
    if instrumental:
        row.status, row.synced_lrc, row.plain_text, row.offset_ms = "instrumental", None, None, 0
    else:
        if row.synced_lrc != lrc:
            row.offset_ms = 0
        row.status, row.synced_lrc = "found", lrc
        row.plain_text = plain or (plain_from_lrc(lrc) if lrc else None)
        if offset_ms is not None:
            row.offset_ms = offset_ms if lrc else 0
    row.source, row.provider_id, row.error = source, provider_id, None
    row.language = language
    row.next_retry_at = None
    row.locked = True
    sync_status(track, row)
    return row


def reset(db: Session, track: Track) -> TrackLyrics | None:
    """Drop the stored lyrics (including a hand edit) and start again from the file and LRCLIB."""
    row = db.get(TrackLyrics, track.id)
    if row is not None:
        db.delete(row)
        db.flush()
    return reread_local(db, track)


def set_offset(db: Session, track: Track, offset_ms: int) -> TrackLyrics:
    row = db.get(TrackLyrics, track.id)
    if row is None or not row.synced_lrc:
        raise ValidationFailed({"offset_ms": ["only synced lyrics have a timing offset"]})
    row.offset_ms = offset_ms
    return row
