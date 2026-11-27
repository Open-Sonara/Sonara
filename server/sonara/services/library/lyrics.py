"""Lyrics: what is kept for each track, where it came from, and LRCLIB lookups.

Everything is stored in ``track_lyrics`` so lyrics keep working offline. Sources, best first:

    embedded synced lyrics > a sidecar ``.lrc`` file > LRCLIB synced > embedded plain lyrics > LRCLIB plain

A hand-edited entry is locked and always wins. Tags and sidecar files are read during scans; LRCLIB is
asked in the background (when prefetch is on) or when someone opens the lyrics of a track that has none.
Lookups that find nothing are retried after 30 days, failed lookups after a day.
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

if TYPE_CHECKING:
    from sonara.services.library.tags import AudioMetadata
    from sonara.services.settings import LyricsSettings

logger = logging.getLogger(__name__)

MAX_CHARS = 100_000
SIDECAR_MAX_BYTES = 512 * 1024
RETRY_NONE = timedelta(days=30)
RETRY_ERROR = timedelta(days=1)
MIN_SCORE = 80
MAX_DURATION_DELTA_S = 5
LOCAL_SOURCES = ("embedded", "sidecar")
_RANK = {
    ("embedded", True): 6,
    ("sidecar", True): 5,
    ("lrclib", True): 4,
    ("embedded", False): 3,
    ("sidecar", False): 2,
    ("lrclib", False): 1,
}
_RUNNER_LOCK = "lyrics:runner"
_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
_META = re.compile(r"^\[([A-Za-z#][A-Za-z0-9#]*):(.*)\]$")
_WORD = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


# --- LRC text -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Line:
    time_ms: int
    text: str


def normalize(text: object) -> str | None:
    """Lyrics text with consistent newlines and no control characters, or None when empty."""
    if not isinstance(text, str):
        return None
    text = text.replace(chr(0xFEFF), "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _CONTROL.sub("", text).strip()
    return cleaned[:MAX_CHARS] or None


def _ms(minutes: str, seconds: str) -> int:
    return int(minutes) * 60_000 + round(float(seconds.replace(":", ".")) * 1000)


def parse_lrc(text: str) -> list[Line]:
    """Timed lines from LRC text, in order, with the file's own ``[offset:]`` applied.

    A line may carry several timestamps (a repeated chorus); word-level ``<mm:ss.xx>`` timings are dropped.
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
            body = _WORD.sub("", raw[pos:]).strip()
            lines.extend(Line(stamp, body) for stamp in stamps)
            continue
        meta = _META.match(raw)
        if meta and meta.group(1).lower() == "offset":
            with contextlib.suppress(ValueError):
                offset = int(meta.group(2).strip())
    # A positive [offset:] makes lyrics appear sooner.
    return sorted((Line(max(0, line.time_ms - offset), line.text) for line in lines), key=lambda x: x.time_ms)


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


def _rank(source: str | None, synced: bool) -> int:
    return _RANK.get((source or "", synced), 0)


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


def _sidecar_relative(audio: AudioFile, suffix: str = ".lrc") -> str:
    return PurePosixPath(audio.relative_path.replace("\\", "/")).with_suffix(suffix).as_posix()


def read_sidecar(audio: AudioFile) -> str | None:
    """The text of ``<audio name>.lrc`` next to the file, if there is one."""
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


def record_local(db: Session, track: Track, audio: AudioFile, meta: AudioMetadata) -> TrackLyrics | None:
    """Keep the lyrics found in the file's tags or a sidecar ``.lrc`` (called whenever a file is (re)read).

    Returns the stored entry, if any. The session is flushed so the entry is visible to later lookups.
    """
    candidates = [
        found
        for found in (
            _found("embedded", meta.synced_lyrics, meta.lyrics),
            _found("sidecar", read_sidecar(audio), None),
        )
        if found is not None
    ]
    best = max(candidates, key=lambda f: _rank(f.source, bool(f.synced)), default=None)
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
        same_lyrics = best.synced is not None and best.synced == row.synced_lrc
        better = row.status != "found" or _rank(best.source, bool(best.synced)) > _rank(
            row.source, bool(row.synced_lrc)
        )
        if better and not same_lyrics:  # e.g. not when the sidecar is the copy Sonara wrote from LRCLIB
            _store(row, best)
    sync_status(track, row)
    db.flush()
    return row


def reread_local(db: Session, track: Track) -> TrackLyrics | None:
    """Read the primary file's tags and sidecar again (after a hand-edited entry is removed)."""
    from sonara.services.library.tags import UnreadableAudio, read_metadata

    row = db.get(TrackLyrics, track.id)
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None:
        sync_status(track, row)
        return row
    try:
        meta = read_metadata(safe_join(Path(audio.library_root.path), audio.relative_path))
    except (UnreadableAudio, PathNotAllowed, OSError):
        sync_status(track, row)
        return row
    return record_local(db, track, audio, meta)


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
    if row.locked or row.synced_lrc:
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
    for record in lrclib.search(matching.bare_title(ref.title), artist):
        if not _has_content(record):
            continue
        result = matching.score(ref, _candidate(record))
        delta = result.factors.get("duration_delta_s")
        if result.score < MIN_SCORE or (isinstance(delta, int | float) and delta > MAX_DURATION_DELTA_S):
            continue
        value = result.score + (6 if record.synced else 0) + (0 if record.instrumental else 1)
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
    """Save fetched synced lyrics as ``<audio name>.lrc`` (opt-in; managed roots only; never overwrites)."""
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None or not audio.library_root.managed or audio.library_root.read_only:
        return False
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
    found = _found("lrclib", record.synced, record.plain, record.id) if record is not None else None
    if found is not None:
        outcome = "found"
        keep_current = row.status == "found" and row.source != "lrclib"
        if not keep_current or _rank("lrclib", bool(found.synced)) > _rank(row.source, bool(row.synced_lrc)):
            _store(row, found)
            if found.synced and settings(db).write_sidecar:
                _write_sidecar(db, track, found.synced)
        row.error = None
        row.next_retry_at = None if found.synced else now + RETRY_NONE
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
    lrc, plain = normalize(lrc), normalize(plain)
    if instrumental and (lrc or plain):
        raise ValidationFailed({"instrumental": ["an instrumental track can't also have lyrics"]})
    if not instrumental and not (lrc or plain):
        raise ValidationFailed({"lrc": ["enter lyrics, or mark the track as instrumental"]})
    if lrc and not looks_synced(lrc):
        raise ValidationFailed({"lrc": ["each line needs an LRC timestamp such as [01:23.45]"]})
    row = _row(db, track)
    if instrumental:
        row.status, row.synced_lrc, row.plain_text, row.offset_ms = "instrumental", None, None, 0
    else:
        if row.synced_lrc != lrc:
            row.offset_ms = 0
        row.status, row.synced_lrc = "found", lrc
        row.plain_text = plain or (plain_from_lrc(lrc) if lrc else None)
    row.source, row.provider_id, row.error = "user", None, None
    row.language = (language or "").strip()[:16] or None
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
