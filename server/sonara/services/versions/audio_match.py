"""Tempo- and pitch-adjusted audio comparison (Phase 33, spec §48.7).

A plain fingerprint comparison (Chromaprint) misses a nightcore, sped-up, slowed or pitched edit of a recording: the
speed change moves every note in time (and usually in pitch). This compares two recordings after undoing a measured
change, so the same performance still lines up:

1. FFmpeg decodes a window of each file (fixed argument lists, no shell; files come from the access layer, so a file
   in a remote library is staged for the moment with the location's "fetch for analysis" rule and the daily budget).
   The edit is decoded through a filter that undoes the change: ``asetrate`` + ``aresample`` for a resampled edit
   (tempo and pitch moved together, like nightcore and daycore), ``atempo`` for a time-stretched one (tempo only), and
   ``asetrate`` + ``atempo`` for a pitch shift without a tempo change. The filter is built from numbers only.
2. Each window gets a bit fingerprint (32 bits per 23 ms frame from the energy differences of 33 bands between 300 Hz
   and 3 kHz, after Haitsma and Kalker), computed with numpy, so the comparison works wherever FFmpeg does.
3. The edit's fingerprint is cut into 3-second pieces; each piece is matched against the other recording within ±20
   seconds, and only pieces that agree on one alignment count. Unrelated audio scores about 0.5, the same
   performance well above :data:`MATCH`.

It's evidence for review, never proof, and it never changes or removes files. Silence and near-silence aren't
compared (two silent files would otherwise look alike). Audio similarity *embeddings* need machine-learning models
that aren't part of Sonara; nothing here claims them.
"""

from __future__ import annotations

import contextlib
import math
import os
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import AudioFile

RATE = 11025
WINDOW_S = 75.0
MAX_OFFSET_S = 20.0
FRAME, HOP = 2048, 256  # 186 ms frames every 23 ms
CHUNK = 128  # frames per piece (about 3 s)
BANDS = np.geomspace(300.0, 3000.0, 34)
MATCH = 0.64  # the score from which two windows are the same performance
SILENCE_DB = -50.0
TIMEOUT_S = 120
MIN_RATIO, MAX_RATIO = 0.6, 1.6


class CompareError(Exception):
    """The files couldn't be compared (missing, undecodable, too short or silent)."""


@dataclass(frozen=True, slots=True)
class Transform:
    """How recording A differs from B: ``ratio`` is A's speed relative to B (1.25: A plays 25 % faster); for a pitch
    shift, ``semitones`` is how far A is above B."""

    kind: str  # resample | stretch | pitch
    ratio: float = 1.0
    semitones: float = 0.0

    def filter(self) -> str:
        """The FFmpeg filter that turns A back into B's speed and pitch (numbers only)."""
        if self.kind == "resample":
            return f"aresample=44100,asetrate={round(44100 / self.ratio)},aresample={RATE}"
        if self.kind == "stretch":
            return f"atempo={1 / self.ratio:.6f},aresample={RATE}"
        factor = 2 ** (-self.semitones / 12)
        return f"aresample=44100,asetrate={round(44100 * factor)},aresample=44100,atempo={1 / factor:.6f},aresample={RATE}"

    def input_seconds(self) -> float:
        """How much of A to decode for a :data:`WINDOW_S` window once it's changed back."""
        return WINDOW_S * (self.ratio if self.kind != "pitch" else 1.0) + 2.0

    def describe(self) -> dict[str, Any]:
        return {"transform": self.kind, "ratio": round(self.ratio, 4), "semitones": round(self.semitones, 2)}


@dataclass(slots=True)
class Result:
    score: float
    transform: Transform
    offset_s: float = 0.0
    pieces: int = 0
    aligned: int = 0

    def details(self) -> dict[str, Any]:
        return {**self.transform.describe(), "offset_s": round(self.offset_s, 2), "pieces": self.pieces,
                "aligned": self.aligned}  # fmt: skip


def ffmpeg_binary() -> str | None:
    return shutil.which("ffmpeg")


def available() -> bool:
    return ffmpeg_binary() is not None


def command(binary: str, path: Path, *, seconds: float, audio_filter: str | None) -> list[str]:
    """FFmpeg arguments: the first ``seconds`` of the first audio stream, through ``audio_filter`` (built by
    :class:`Transform` from numbers), as mono 16-bit PCM at :data:`RATE` on stdout."""
    args = [binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-t", f"{seconds:.2f}", "-i", str(path),
            "-map", "0:a:0", "-vn", "-sn", "-dn"]  # fmt: skip
    if audio_filter:
        args += ["-af", audio_filter]
    return [*args, "-ac", "1", "-ar", str(RATE), "-t", f"{WINDOW_S:.2f}", "-f", "s16le", "-acodec", "pcm_s16le",
            "pipe:1"]  # fmt: skip


def decode(path: Path, *, seconds: float = WINDOW_S, audio_filter: str | None = None) -> np.ndarray:
    """Mono float samples at :data:`RATE` (at most :data:`WINDOW_S` seconds)."""
    binary = ffmpeg_binary()
    if binary is None:
        raise CompareError("FFmpeg is not installed")
    if not path.is_file():
        raise CompareError("the file is missing")
    flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
    proc = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
        command(binary, path, seconds=seconds, audio_filter=audio_filter),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags,
    )  # fmt: skip
    if sys.platform != "win32":
        with contextlib.suppress(OSError, AttributeError):
            os.setpriority(os.PRIO_PROCESS, proc.pid, 10)
    try:
        out, err = proc.communicate(timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise CompareError("decoding took too long") from exc
    if proc.returncode != 0:
        lines = err.decode("utf-8", "replace").strip().splitlines()
        raise CompareError(
            f"FFmpeg could not decode the file: {lines[-1] if lines else proc.returncode}"[:300]
        )
    samples = np.frombuffer(out[: len(out) - len(out) % 2], dtype="<i2").astype(np.float32) / 32768.0
    if samples.size < FRAME * 8:
        raise CompareError("the file is too short to compare")
    return samples


def bit_print(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(32-bit frame fingerprints, which frames have sound): bit m of frame n says whether the energy difference
    between bands m and m+1 grew since frame n-1."""
    frames = np.lib.stride_tricks.sliding_window_view(samples, FRAME)[::HOP]
    if frames.shape[0] < 3:
        raise CompareError("the file is too short to compare")
    window = np.hanning(FRAME).astype(np.float32)
    power = np.empty((frames.shape[0], 33), dtype=np.float64)
    freqs = np.fft.rfftfreq(FRAME, 1.0 / RATE)
    edges = np.searchsorted(freqs, BANDS)
    loud = np.empty(frames.shape[0], dtype=bool)
    step = 512
    for start in range(0, frames.shape[0], step):
        block = frames[start : start + step] * window
        spectrum = np.abs(np.fft.rfft(block, axis=1)) ** 2
        cumulative = np.concatenate([np.zeros((spectrum.shape[0], 1)), np.cumsum(spectrum, axis=1)], axis=1)
        power[start : start + step] = cumulative[:, edges[1:]] - cumulative[:, edges[:-1]]
        rms = np.sqrt(np.mean(block.astype(np.float64) ** 2, axis=1))
        loud[start : start + step] = 20 * np.log10(np.maximum(rms, 1e-9)) > SILENCE_DB
    energy = np.log10(np.maximum(power, 1e-12))
    diff = energy[:, :-1] - energy[:, 1:]  # 32 band differences per frame
    bits = (diff[1:] - diff[:-1]) > 0
    weights = (1 << np.arange(32, dtype=np.uint64)).astype(np.uint64)
    values = (bits.astype(np.uint64) * weights).sum(axis=1).astype(np.uint32)
    return values, loud[1:] & loud[:-1]


def similarity(
    a: np.ndarray, a_loud: np.ndarray, b: np.ndarray, b_loud: np.ndarray
) -> tuple[float, float, int, int]:
    """(score, offset in seconds, pieces, aligned pieces): A's pieces matched against B within ±:data:`MAX_OFFSET_S`;
    a piece counts when it agrees with the most common alignment. Pieces that are mostly silent are skipped."""
    fps = RATE / HOP
    max_offset = int(MAX_OFFSET_S * fps)
    found: list[tuple[float, int]] = []
    for start in range(0, a.size - CHUNK + 1, CHUNK):
        if a_loud[start : start + CHUNK].mean() < 0.6:
            continue
        lo, hi = max(0, start - max_offset), min(b.size - CHUNK, start + max_offset)
        if hi < lo:
            continue
        windows = np.lib.stride_tricks.sliding_window_view(b[lo : hi + CHUNK], CHUNK)
        errors = np.bitwise_count(np.bitwise_xor(windows, a[start : start + CHUNK])).sum(
            axis=1, dtype=np.int64
        )
        audible = np.lib.stride_tricks.sliding_window_view(b_loud[lo : hi + CHUNK], CHUNK).mean(axis=1) >= 0.6
        if not audible.any():
            continue
        scores = np.where(audible, 1.0 - errors / (32.0 * CHUNK), 0.0)
        best = int(np.argmax(scores))
        found.append((float(scores[best]), lo + best - start))
    if len(found) < 3:
        raise CompareError("not enough sound to compare")
    offsets = np.array([o for _, o in found])
    tolerance = int(1.0 * fps)
    # the alignment most pieces agree on (within a second)
    counts = [(np.abs(offsets - o) <= tolerance).sum() for o in offsets]
    centre = int(offsets[int(np.argmax(counts))])
    aligned = [s for s, o in found if abs(o - centre) <= tolerance]
    score = (sum(aligned) + 0.5 * (len(found) - len(aligned))) / len(found)
    return round(float(score), 4), round(centre / fps, 2), len(found), len(aligned)


def compare_paths(
    edit: Path, other: Path, transform: Transform, *, other_print: tuple[np.ndarray, np.ndarray] | None = None
) -> Result:
    """Compare ``edit`` changed back by ``transform`` with ``other`` as it is."""
    a, a_loud = bit_print(decode(edit, seconds=transform.input_seconds(), audio_filter=transform.filter()))
    b, b_loud = other_print or bit_print(decode(other, seconds=WINDOW_S + 2.0))
    score, offset, pieces, aligned = similarity(a, a_loud, b, b_loud)
    return Result(score=score, transform=transform, offset_s=offset, pieces=pieces, aligned=aligned)


def compare_best(edit: Path, other: Path, transforms: list[Transform]) -> Result:
    """The best of several transforms (the other recording is decoded once)."""
    if not transforms:
        raise CompareError("nothing to compare")
    b_print = bit_print(decode(other, seconds=WINDOW_S + 2.0))
    best: Result | None = None
    for transform in transforms:
        result = compare_paths(edit, other, transform, other_print=b_print)
        if best is None or result.score > best.score:
            best = result
        if best.score >= MATCH + 0.1:
            break  # clearly the same performance: the other transforms can't do better in a useful way
    assert best is not None
    return best


def plans(ratio_bpm: float | None, ratio_duration: float | None, key_shift: float | None) -> list[Transform]:
    """What to try for recording A against B, from the local analysis. ``ratio_bpm`` is A's tempo over B's,
    ``ratio_duration`` A's length over B's, ``key_shift`` how many semitones A's key is above B's (0-11).

    A speed change shows in the tempo and (for an unedited length) the length: both ratios that fall in a plausible
    range are tried, resampled first (tempo and pitch together, the usual nightcore and slowed edits) and then
    time-stretched. A pitch shift with the same length is tried when the keys differ by up to four semitones."""
    speeds: list[float] = []
    if ratio_bpm is not None and abs(ratio_bpm - 1) < 0.04:
        ratio_duration_speed = None  # the same tempo: a different length is an edit, not a speed change
    else:
        ratio_duration_speed = (1 / ratio_duration) if ratio_duration else None
    for value in (ratio_bpm, ratio_duration_speed):
        plausible = bool(value) and MIN_RATIO <= value <= MAX_RATIO and abs(value - 1) >= 0.04  # type: ignore[operator]
        if plausible and all(abs(value / s - 1) > 0.015 for s in speeds):  # type: ignore[operator]
            speeds.append(round(value, 4))  # type: ignore[arg-type]
    out = [Transform("resample", s) for s in speeds] + [Transform("stretch", s) for s in speeds]
    if ratio_duration and abs(ratio_duration - 1) <= 0.03 and key_shift is not None:
        shift = ((key_shift + 6) % 12) - 6  # -6..5 semitones
        if 1 <= abs(shift) <= 4:
            out.append(Transform("pitch", 1.0, float(shift)))
    return out


def kind_of(transform: Transform) -> str | None:
    """The version type a matching transform points to (A relative to B), or None (a pitch shift says nothing)."""
    if transform.kind == "pitch":
        return None
    faster = transform.ratio > 1
    if transform.kind == "resample":
        return "nightcore" if faster else "daycore"
    return "sped_up" if faster else "slowed"


# --- Sonara's side: budgets, files and stored results ------------------------------------------------------------------


@dataclass(slots=True)
class Budget:
    """How many comparisons a background pass may still run, and until when. ``deferred`` collects tracks whose
    comparisons are due but couldn't run now (over budget, or a remote file that can't be fetched now): they stay due
    for the next pass."""

    remaining: int
    deadline: float
    blocked: set[uuid.UUID] = field(default_factory=set)  # remote libraries that can't be fetched from now
    deferred: set[uuid.UUID] = field(default_factory=set)

    def can_run(self) -> bool:
        return self.remaining > 0 and time.monotonic() < self.deadline


METHOD = "fp_adjusted"
RETRY_DAYS = 30


def stored(db: Session, a: uuid.UUID, b: uuid.UUID) -> tuple[float, dict[str, Any]] | None:
    """The stored adjusted comparison of two recordings (either order): (score, details) or None. A failed comparison
    is stored with score 0 and an ``error``; it's tried again after :data:`RETRY_DAYS` days."""
    from datetime import timedelta

    from sonara.core.timeutil import utcnow
    from sonara.models import RecordingSimilarityScore

    first, second = (a, b) if str(a) < str(b) else (b, a)
    row = db.get(RecordingSimilarityScore, (first, second, METHOD))
    if row is None:
        return None
    if row.details.get("error") and row.computed_at < utcnow() - timedelta(days=RETRY_DAYS):
        return None
    details = dict(row.details)
    # details describe A (the edit) relative to B: flip them when asked the other way round
    if details.get("edit") and details["edit"] != str(a) and details.get("ratio"):
        details["ratio"] = round(1 / float(details["ratio"]), 4)
        details["semitones"] = -float(details.get("semitones") or 0)
        details["edit"] = str(a)
    return float(row.score), details


def _audio(db: Session, track_id: uuid.UUID) -> AudioFile | None:
    from sonara.models import AudioFile, Track

    track = db.get(Track, track_id)
    if track is None or track.primary_audio_file_id is None:
        return None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    return audio if audio is not None and audio.status == "present" else None


def run(
    db: Session, edit_id: uuid.UUID, other_id: uuid.UUID, transforms: list[Transform], budget: Budget
) -> tuple[float, dict[str, Any]] | None:
    """Compare two recordings now and store the result (``recording_similarity_scores``, method ``fp_adjusted``).
    Returns (score, details), or None when it can't run now (no budget, FFmpeg missing, a remote file that can't be
    fetched now): then nothing is stored and the edit stays due."""
    from sonara.services.analysis.service import local_audio
    from sonara.services.storage.media import MediaUnavailable

    if not transforms or not available():
        return None
    if not budget.can_run():
        budget.deferred.add(edit_id)
        return None
    edit_audio, other_audio = _audio(db, edit_id), _audio(db, other_id)
    if edit_audio is None or other_audio is None:
        return None
    if {edit_audio.library_root_id, other_audio.library_root_id} & budget.blocked:
        return None  # a remote library that doesn't allow downloads for analysis now: compared on a later detection
    budget.remaining -= 1
    try:
        with local_audio(db, edit_audio, purpose="analysis") as edit_path, \
                local_audio(db, other_audio, purpose="analysis") as other_path:  # fmt: skip
            result = compare_best(edit_path, other_path, transforms)
    except MediaUnavailable:
        budget.deferred.add(edit_id)
        return None
    except CompareError as exc:
        details: dict[str, Any] = {"error": str(exc)[:300], "edit": str(edit_id)}
        _store(db, edit_id, other_id, 0.0, details)
        return 0.0, details
    details = {**result.details(), "edit": str(edit_id), "match": result.score >= MATCH}
    _store(db, edit_id, other_id, result.score, details)
    return result.score, details


def _store(db: Session, a: uuid.UUID, b: uuid.UUID, score: float, details: dict[str, Any]) -> None:
    from sqlalchemy import func
    from sqlalchemy.dialects.postgresql import insert

    from sonara.models import RecordingSimilarityScore

    first, second = (a, b) if str(a) < str(b) else (b, a)
    stmt = insert(RecordingSimilarityScore).values(track_a_id=first, track_b_id=second, method=METHOD,
                                                   score=round(score, 4), details=details)  # fmt: skip
    db.execute(stmt.on_conflict_do_update(index_elements=["track_a_id", "track_b_id", "method"],
                                          set_={"score": stmt.excluded.score, "details": stmt.excluded.details,
                                                "computed_at": func.now()}))  # fmt: skip
    db.flush()


def semitones(ratio: float) -> float:
    """How far a resampled edit's pitch moves (12·log2 of the speed ratio)."""
    return 12 * math.log2(ratio)
