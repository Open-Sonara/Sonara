"""The stored analysis of a song ("envelope"): what a picture needs when the browser can't hear the sound (an iPhone, an
embedded video, another device plays), prepared on demand and kept as a cache file (Phase 44, spec §59.3).

**Never for the library.** A file is analysed when somebody asks for it (:func:`request`), once per content: the key is the
file, its content version and the algorithm (``<cache>/visualizer/envelopes/<file id>.<version>.a<n>[.<start>-<end>].sva``). A
moved file keeps its analysis, a replaced one gets a new one. A part of a compilation is analysed as its own segment. The
folder holds at most ``stored_analysis_cache_mb``; what was read longest ago goes first (:func:`prune`), all of it while
stored analysis is switched off.

**The work** happens in the Celery task ``visualizer.envelopes`` (queue ``analysis``, FFmpeg at low priority). What is waiting
is a short list in Redis, the newest first: somebody who skips through songs waits for the one that plays. One runner per
worker machine drains it. Everything about a job is a Redis key that ends by itself, so nothing says "preparing" for ever: a
runner that dies stops renewing its mark, and the next request starts over. A file that failed isn't tried again for a day,
and one that took a worker down with it counts as failed the third time.

A remote file comes from ``media.pass_for`` with the rules of an analysis (budget, windows); one that isn't within reach is
"waiting", which isn't an error.

Whoever calls :func:`request` or :func:`peek` has made sure the person may play the track: a ``Track`` loaded in a request is,
a worker or a socket has to look itself.
"""

from __future__ import annotations

import base64
import bisect
import contextlib
import json
import logging
import os
import re
import struct
import time
import uuid
import zlib
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import numpy as np
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ServiceUnavailable
from sonara.core.redis import get_redis
from sonara.db.session import session_scope
from sonara.models import AudioFile, Track, User, VirtualTrack
from sonara.services.quality import decoding
from sonara.services.quality.decoding import FFmpegMissing
from sonara.services.settings import VisualizerSettings
from sonara.services.storage import media
from sonara.services.vault import recovery_mode
from sonara.services.visualizer import capabilities, config, events, sound, tick
from sonara.worker import dispatch

logger = logging.getLogger("sonara.visualizer.envelope")

FORMAT, VERSION = "sonara.visualizer.analysis", 1
TASK = "visualizer.envelopes"
MAX_MINUTES = 60
READY = "visualizer.analysis.ready"

_MAGIC = b"SONARA-VIZ-1\n"
_ARRAYS = ("bands", "levels", "peaks", "balance", "width", "loudness", "flux", "centroid", "onset_levels")
_NAME = re.compile(rf"[0-9a-f]{{32}}\.[0-9a-f]{{1,64}}\.a{sound.ALGORITHM}(?:\.\d+-\d+)?\.sva")

_PREFIX = "visualizer:envelope"
_QUEUE = f"{_PREFIX}:queue"
MAX_QUEUE = 100
QUEUED_S = 600  # a request that nobody worked on for so long is made again
ALIVE_S = 90  # a runner renews its marks every few seconds
RENEW_S = 5.0
WAIT_S = 900  # a file out of reach: ask again after that
FAILED_S = 24 * 3600
TRIES = 3
DECODE_TIMEOUT_S = 900
RETRY_MS = 3000

__all__ = [
    "MAX_MINUTES",
    "READY",
    "Answer",
    "Moment",
    "Reader",
    "Stored",
    "analyse",
    "cache_dir",
    "check",
    "peek",
    "prune",
    "request",
    "run",
    "version_of",
]


# --- a finished analysis ------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Moment:
    """What a song sounds like at one moment, between two frames, 0 to 1 unless said otherwise
    (``docs/API.md``, "Stored analysis")."""

    bands: list[float]
    rms: float
    peak: float
    balance: float  # -1 to 1
    width: float
    loudness: float | None  # LUFS
    flux: float
    centroid: float
    section: dict[str, Any] | None
    section_index: int
    bpm: float | None
    bpm_confidence: float
    beat_phase: float
    beat_index: int  # beats at or before this moment
    onset_index: int
    onset_level: float


class Reader:
    """An analysis unpacked for reading at a position (lights). Keep it as long as the song plays."""

    def __init__(self, stored: Stored) -> None:
        head, arrays = stored.head, stored.arrays
        self.frames, self.fps = stored.frames, sound.FPS
        self.covers_s = head["covers_ms"] / 1000
        self.bpm: float | None = head["bpm"]
        self.bpm_confidence: float = head["bpm_confidence"]
        self.beats: list[float] = head["beats"]
        self.onsets: list[float] = head["onsets"]
        self.sections: list[dict[str, Any]] = head["sections"]
        self._starts = [s["start"] for s in self.sections]
        self._loudness = arrays["loudness"]
        self._onset_levels = arrays["onset_levels"]
        plain = {
            k: arrays[k].astype(np.float32) / 255 for k in ("levels", "peaks", "width", "flux", "centroid")
        }
        plain["levels"], plain["peaks"] = plain["levels"] ** 2, plain["peaks"] ** 2
        names = ("levels", "peaks", "balance", "width", "flux", "centroid")
        plain["balance"] = np.clip((arrays["balance"].astype(np.float32) - 128) / 127, -1, 1)
        self._values = np.concatenate([arrays["bands"].reshape(self.frames, sound.BANDS).astype(np.float32) / 255,
                                       np.stack([plain[n] for n in names], axis=1)], axis=1)  # fmt: skip

    def at(self, seconds: float) -> Moment | None:
        """None before the song and past what the analysis covers."""
        if not 0 <= seconds <= self.covers_s:
            return None
        place = min(self.frames - 1.0, seconds * self.fps)
        i = int(place)
        j = min(self.frames - 1, i + 1)
        row = self._values[i] + (self._values[j] - self._values[i]) * (place - i)
        *bands, rms, peak, balance, width, flux, centroid = (float(v) for v in row)
        loud = int(self._loudness[i])
        beat = bisect.bisect_right(self.beats, seconds)
        phase = 0.0
        if 0 < beat < len(self.beats):
            before, after = self.beats[beat - 1], self.beats[beat]
            # beats stop where there are none: the gap isn't one long beat
            if self.bpm and after - before < 120 / self.bpm:
                phase = (seconds - before) / (after - before)
        onset = bisect.bisect_right(self.onsets, seconds)
        section = max(0, bisect.bisect_right(self._starts, seconds) - 1)
        return Moment(
            bands=bands, rms=rms, peak=peak, balance=balance, width=width,
            loudness=loud / 255 * 70 - 70 if loud else None, flux=flux, centroid=centroid,
            section=self.sections[section] if self.sections else None, section_index=section,
            bpm=self.bpm, bpm_confidence=self.bpm_confidence if self.bpm else 0.0,
            beat_phase=phase, beat_index=beat, onset_index=onset,
            onset_level=float(self._onset_levels[onset - 1]) / 255 if onset else 0.0,
        )  # fmt: skip


@dataclass(slots=True)
class Stored:
    """A finished analysis: numbers in ``head``, the bytes of each row in ``arrays``. ``key`` names its content (the ETag)."""

    key: str
    track_id: uuid.UUID
    head: dict[str, Any]
    arrays: dict[str, np.ndarray]

    @property
    def frames(self) -> int:
        return int(self.head["frames"])

    def document(self) -> dict[str, Any]:
        """What ``GET /visualizer/analysis`` answers."""
        head = self.head
        return {
            "format": FORMAT,
            "version": VERSION,
            "algorithm": sound.ALGORITHM,
            "track_id": str(self.track_id),
            "basis": "stored",
            "beat_basis": "estimated",
            "fps": sound.FPS,
            "frames": self.frames,
            "duration_ms": head["duration_ms"],
            "covers_ms": head["covers_ms"],
            "band_edges_hz": sound.band_edges(),
            **{name: base64.b64encode(self.arrays[name].tobytes()).decode("ascii") for name in _ARRAYS},
            **{k: head[k] for k in ("onsets", "bpm", "bpm_confidence", "beats", "sections")},
        }

    def reader(self) -> Reader:
        return Reader(self)


def _pack(found: sound.Sound, *, duration_ms: int) -> bytes:
    arrays = {name: getattr(found, name) for name in _ARRAYS}
    head = {
        "frames": found.frames,
        "covers_ms": found.duration_ms,
        "duration_ms": duration_ms,
        "onsets": found.onsets,
        "bpm": found.bpm,
        "bpm_confidence": found.bpm_confidence,
        "beats": found.beats,
        "sections": [asdict(s) for s in found.sections],
        "sizes": [int(arrays[name].size) for name in _ARRAYS],
    }
    text = json.dumps(head, separators=(",", ":")).encode()
    body = struct.pack("<I", len(text)) + text + b"".join(arrays[name].tobytes() for name in _ARRAYS)
    return _MAGIC + zlib.compress(body, 6)


def _unpack(data: bytes) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """ValueError for anything that isn't a whole analysis."""
    if not data.startswith(_MAGIC):
        raise ValueError("not an analysis")
    try:
        body = zlib.decompress(data[len(_MAGIC) :])
        length = struct.unpack_from("<I", body)[0]
        head = json.loads(body[4 : 4 + length])
        sizes = head.pop("sizes")
        if len(body) != 4 + length + sum(sizes) or len(sizes) != len(_ARRAYS):
            raise ValueError("cut short")
        arrays, at = {}, 4 + length
        for name, size in zip(_ARRAYS, sizes, strict=True):
            arrays[name] = np.frombuffer(body, np.uint8, count=size, offset=at)
            at += size
    except (zlib.error, struct.error, KeyError, TypeError) as exc:
        raise ValueError("broken") from exc
    return head, arrays


# --- the cache ----------------------------------------------------------------------------------------------------------


def cache_dir() -> Path:
    from sonara.core.config import get_settings

    return get_settings().resolved_cache_dir / "visualizer" / "envelopes"


@dataclass(frozen=True, slots=True)
class _Source:
    """What is analysed for a track: a file, or the part of one."""

    audio: AudioFile
    start_ms: int | None = None
    end_ms: int | None = None

    @property
    def key(self) -> str:
        from sonara.services.library.media_key import content_version

        part = f".{self.start_ms}-{self.end_ms}" if self.end_ms is not None else ""
        return f"{self.audio.id.hex}.{content_version(self.audio)}.a{sound.ALGORITHM}{part}"

    @property
    def length_ms(self) -> int | None:
        if self.end_ms is not None:
            return self.end_ms - (self.start_ms or 0)
        return self.audio.duration_ms

    @property
    def path(self) -> Path:
        return cache_dir() / f"{self.key}.sva"


def _file_of(db: Session, track: Track | None) -> AudioFile | None:
    if track is None or track.primary_audio_file_id is None:
        return None
    return db.get(AudioFile, track.primary_audio_file_id)


def _source(db: Session, track: Track) -> _Source | None:
    """The file behind a track, or the part of the recording it's cut from. None: it has none."""
    audio = _file_of(db, track)
    if audio is not None:
        return _Source(audio)
    part = db.get(VirtualTrack, track.id)
    # the recording may be hidden or restricted by itself while its parts aren't: the file is asked for, not shown
    audio = _file_of(db, db.get(Track, part.source_track_id)) if part is not None else None
    if part is None or audio is None:
        return None
    return _Source(audio, part.start_ms, part.end_ms)


def _load(source: _Source, track_id: uuid.UUID, *, touch: bool = True) -> Stored | None:
    path = source.path
    try:
        data = path.read_bytes()
        if touch:
            os.utime(path)
    except OSError:
        return None
    try:
        head, arrays = _unpack(data)
    except ValueError:
        logger.warning("a stored analysis was broken and is made again", extra={"audio_file_id": str(source.audio.id)})  # fmt: skip
        with contextlib.suppress(OSError):
            path.unlink()
        return None
    return Stored(source.key, track_id, head, arrays)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()


def prune(max_mb: int) -> int:
    """Delete what was read longest ago until the folder fits; also what an earlier algorithm made and pieces a crash left.
    Returns how many files went."""
    root = cache_dir()
    if not root.exists():
        return 0
    now, removed, kept = time.time(), 0, []
    for item in root.iterdir():
        with contextlib.suppress(OSError):
            stat = item.stat()
            if _NAME.fullmatch(item.name):
                kept.append((stat.st_mtime, stat.st_size, item))
            elif not item.name.endswith(".tmp") or now - stat.st_mtime > 3600:
                item.unlink()
                removed += 1
    limit, used = max(0, max_mb) * 1024 * 1024, sum(size for _, size, _ in kept)
    for _, size, item in sorted(kept, key=lambda e: e[0]):
        if used <= limit:
            break
        with contextlib.suppress(OSError):
            item.unlink()
            used -= size
            removed += 1
    return removed


def _limit(settings: VisualizerSettings) -> int:
    return settings.stored_analysis_cache_mb if settings.enabled and settings.stored_analysis else 0


# --- asking -------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Answer:
    """``stored``, or why there is nothing yet: ``state`` ``preparing`` (being made, an event follows) or ``waiting`` (the file is
    out of reach, ``reason``)."""

    stored: Stored | None = None
    state: str = "ready"
    reason: str | None = None
    retry_after_ms: int = 0


_FAILED = {"undecodable": "This song's file can't be read, so there is no analysis of it.",
           "missing": "This song's file isn't there now."}  # fmt: skip


def peek(db: Session, track: Track) -> Stored | None:
    """The analysis if there is one. Starts nothing."""
    source = _source(db, track)
    return _load(source, track.id) if source is not None else None


def version_of(db: Session, track: Track) -> str | None:
    """What names the analysis this track has or would have: an ETag. None without a file."""
    source = _source(db, track)
    return source.key if source is not None else None


def check(db: Session) -> None:
    """Conflict (``details.reason`` ``stored_analysis_off``) while this server doesn't analyse for pictures."""
    if not config.settings(db).stored_analysis:
        raise Conflict("Stored analysis is turned off on this server.", details={"reason": "stored_analysis_off"})  # fmt: skip


def request(db: Session, user: User, track: Track) -> Answer:
    """The analysis, or its preparation. ``user`` gets the event when it's ready. Conflict (``details.reason``
    ``stored_analysis_off``, ``no_audio``, ``missing``, ``undecodable``) when there won't be one, ServiceUnavailable when this server
    can't make one now (no FFmpeg, recovery mode, no Redis)."""
    check(db)
    source = _source(db, track)
    if source is None:
        raise Conflict("This song has no file to analyse.", details={"reason": "no_audio"})
    stored = _load(source, track.id)
    if stored is not None:
        return Answer(stored)
    if not decoding.available():
        raise FFmpegMissing("FFmpeg isn't installed on this server, so there is no stored analysis.")
    if recovery_mode.is_active(db):
        raise ServiceUnavailable("The server is in recovery mode: it starts no analysis now.", details={"reason": "recovery"})  # fmt: skip
    try:
        return _enqueue(db, user, track, source)
    except RedisError as exc:
        raise ServiceUnavailable("The analysis can't be started now. Try again shortly.") from exc


def _key(what: str, name: str) -> str:
    return f"{_PREFIX}:{what}:{name}"


def _enqueue(db: Session, user: User, track: Track, source: _Source) -> Answer:
    client, name = get_redis(), source.key
    failed = client.get(_key("failed", name))
    if failed is not None:
        reason = str(failed)
        raise Conflict(_FAILED.get(reason, _FAILED["undecodable"]), details={"reason": reason})
    waiting = client.get(_key("wait", name))
    if waiting is not None:
        left = client.ttl(_key("wait", name))
        return Answer(state="waiting", reason=str(waiting), retry_after_ms=max(60, left) * 1000)
    who = _key("who", name)
    client.sadd(who, f"{user.id}|{track.id}")
    client.expire(who, QUEUED_S + ALIVE_S)
    if client.set(_key("job", name), "queued", nx=True, ex=QUEUED_S):
        client.lpush(_QUEUE, f"{track.id}|{name}")
        for dropped in cast(list[str], client.lrange(_QUEUE, MAX_QUEUE, -1)):
            client.delete(_key("job", dropped.partition("|")[2]))  # whoever still wants it asks again
        client.ltrim(_QUEUE, 0, MAX_QUEUE - 1)
        dispatch.enqueue_after_commit(db, TASK, queue="analysis")
    elif client.set(_key("wake", "all"), "1", nx=True, ex=60):
        dispatch.enqueue_after_commit(db, TASK, queue="analysis")  # in case the first message got lost
    return Answer(state="preparing", retry_after_ms=RETRY_MS)


# --- working --------------------------------------------------------------------------------------------------------------


class _Marks:
    """The running runner's and its job's marks, renewed while it works. Losing Redis doesn't stop the work."""

    def __init__(self, runner: str) -> None:
        self.runner, self.job = runner, ""
        self._last = 0.0

    def alive(self, *, now: bool = False) -> None:
        if not now and time.monotonic() - self._last < RENEW_S:
            return
        self._last = time.monotonic()
        with contextlib.suppress(RedisError):
            client = get_redis()
            client.expire(self.runner, ALIVE_S)
            if self.job:
                client.set(self.job, "running", ex=ALIVE_S)


def _host() -> str:
    import socket

    return socket.gethostname()[:100]


def run() -> dict[str, int]:
    """Work off what is waiting (the task ``visualizer.envelopes``): one runner per machine, one file at a time."""
    client, token = get_redis(), uuid.uuid4().hex
    done = {"ready": 0, "failed": 0, "waiting": 0, "skipped": 0}
    runner = _key("runner", _host())
    while client.llen(_QUEUE):
        if not client.set(runner, token, nx=True, ex=ALIVE_S):
            return done  # the one that works here takes everything that is waiting
        marks = _Marks(runner)
        try:
            while (item := client.lpop(_QUEUE)) is not None:
                track_id, _, name = str(item).partition("|")
                done[_one(uuid.UUID(track_id), name, marks)] += 1
        finally:
            with contextlib.suppress(RedisError):
                if client.get(runner) == token:
                    client.delete(runner)
        # something that came between the last look and giving up the mark: look again
    with session_scope() as db:
        limit = _limit(config.settings(db))
    prune(limit)
    return done


def _one(track_id: uuid.UUID, name: str, marks: _Marks) -> str:
    """Analyse one track. Whatever happens, its mark goes and everyone who asked hears about it."""
    client = get_redis()
    marks.job = _key("job", name)
    marks.alive(now=True)
    outcome, state = "failed", "failed"
    try:
        tries = _key("tries", name)
        if client.incr(tries) > TRIES:  # it took a worker down with it before
            client.expire(tries, FAILED_S)
            client.set(_key("failed", name), "undecodable", ex=FAILED_S)
            return outcome
        client.expire(tries, FAILED_S)
        outcome = _made(track_id, name, marks)
        state = "ready" if outcome == "ready" else "failed"
        client.delete(tries)
    except Exception:
        # nothing about this file is known to be wrong: the next request tries again, a few times
        logger.exception("a stored analysis failed", extra={"track_id": str(track_id)})
    finally:
        with contextlib.suppress(RedisError):
            with client.pipeline() as pipe:  # in one go: nobody who asks right now is forgotten
                pipe.smembers(_key("who", name))
                pipe.delete(marks.job, _key("who", name))
                asked = pipe.execute()[0]
            if outcome != "waiting":
                _tell(cast(set[str], asked), state)
        marks.job = ""
    return outcome


def _tell(asked: set[str], state: str) -> None:
    with session_scope() as db:
        for entry in sorted(asked):
            user_id, _, track_id = entry.partition("|")
            events.publish(db, uuid.UUID(user_id), READY, {"track_id": track_id, "state": state})


def _made(track_id: uuid.UUID, name: str, marks: _Marks) -> str:
    client = get_redis()
    with session_scope() as db:
        settings = config.settings(db)
        track = db.get(Track, track_id)
        if (
            not (settings.enabled and settings.stored_analysis)
            or track is None
            or recovery_mode.is_active(db)
        ):
            return "skipped"
        source = _source(db, track)
        if (
            source is None or source.key != name
        ):  # gone or replaced since: whoever asks again gets the new one
            return "skipped"
        if source.path.is_file():
            return "ready"
        try:
            with media.pass_for(db, source.audio, ("waveform",), allow_fetch=True) as path:
                duration, channels, start, length, target = (source.length_ms, source.audio.channels or 2, source.start_ms,
                                                             source.length_ms, source.path)  # fmt: skip
                db.commit()  # an hour of music takes half a minute: no transaction stays open for that
                found = analyse(path, channels=channels, start_ms=start, length_ms=length if start is not None else None,
                                tick=marks.alive)  # fmt: skip
        except (media.MediaUnavailable, NotFound) as exc:
            reason = getattr(exc, "reason", "missing")
            if reason == "missing":
                client.set(_key("failed", name), "missing", ex=WAIT_S)
                return "failed"
            client.set(_key("wait", name), reason, ex=WAIT_S)
            return "waiting"
        except (FileNotFoundError, PermissionError):
            client.set(_key("failed", name), "missing", ex=WAIT_S)
            return "failed"
    if found is None:
        client.set(_key("failed", name), "undecodable", ex=FAILED_S)
        return "failed"
    covers = found.duration_ms
    # a file's header and its sound differ by a few milliseconds; more means that this is only the beginning
    whole = duration if duration is not None and duration > covers + 1000 else covers
    _write(target, _pack(found, duration_ms=whole))
    return "ready"


def analyse(path: Path, *, channels: int, start_ms: int | None = None, length_ms: int | None = None,
            tick: Any = None) -> sound.Sound | None:  # fmt: skip
    """The analysis of a local file (or of a part of it), at most :data:`MAX_MINUTES` of it. None when nothing in it can be
    decoded."""
    collector = sound.Collector(1 if channels == 1 else 2)
    most = MAX_MINUTES * 60_000
    length = min(length_ms, most) if length_ms is not None else most

    def take(chunk: np.ndarray) -> None:
        collector.feed(chunk)
        if tick is not None:
            tick()

    result = decoding.decode(path, channels=collector.channels, consumer=take, rate=sound.RATE, start_ms=start_ms,
                             end_ms=(start_ms or 0) + length, timeout_s=DECODE_TIMEOUT_S, low_priority=True)  # fmt: skip
    if result.timed_out:
        raise TimeoutError("decoding took too long")
    return collector.finish() if collector.samples > 0 else None


# --- what goes on around it ------------------------------------------------------------------------------------------------


@capabilities.provides("stored_analysis")
def _offered(db: Session, user: User) -> bool:
    del user
    return config.settings(db).stored_analysis and decoding.available()


@config.on_saved
def _settings_changed(db: Session, before: VisualizerSettings, after: VisualizerSettings) -> None:
    if _limit(after) < _limit(before):
        dispatch.enqueue_after_commit(db, TASK, queue="analysis")


@tick.step("envelopes.prune", always=True)
def _tidy(db: Session, now: datetime) -> int:
    """Keeps the folder within its limit, and wakes the runner for what waits although nobody works on it."""
    del now
    with contextlib.suppress(RedisError):
        if get_redis().llen(_QUEUE):
            dispatch.enqueue_after_commit(db, TASK, queue="analysis")
    return prune(_limit(config.settings(db)))
