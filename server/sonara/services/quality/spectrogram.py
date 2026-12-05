"""QA: spectrograms (§52.7). Rendered on demand (a ``spectrogram`` job, never a long synchronous FFmpeg call in a
request, QM25) or by the runner, into a local cache folder managed like the transcode cache (LRU within
``quality.spectrogram_cache_mb``), keyed by the file's frozen ``media_version`` and :data:`ALGORITHM_VERSION`
(:func:`cache_key`), with segment zoom. A compact text summary (so the view isn't colour-only) lives in
``audio_analysis_results.spectral["summary"]``.

Job kind registered here: ``spectrogram`` (``job.audio_file_id``; ``params``: ``{"start_ms", "end_ms", "width",
"height"}``; result ``{"key": cache_key, "ready": true}``).
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.services.quality import decoding, jobs
from sonara.services.quality.base import QualityConflict
from sonara.services.quality.decoding import FFmpegMissing

if TYPE_CHECKING:
    from sonara.models import AudioFile, QualityJob, User
    from sonara.services.quality.probe import Headers

logger = logging.getLogger("sonara.quality.spectrogram")

ALGORITHM_VERSION = 1
MIN_WIDTH, MAX_WIDTH = 300, 3000
MIN_HEIGHT, MAX_HEIGHT = 150, 1500
MIN_SEGMENT_MS = 1000
# the plot's margins (axis labels) inside the requested size
LEFT, RIGHT, TOP, BOTTOM = 52, 10, 8, 24
FLOOR_DB, CEILING_DB = -120.0, 0.0  # the colour scale (dBFS of a full-scale sine)
WINDOWS_PER_COLUMN = 4
RENDER_TIMEOUT_S = 900
_BACKGROUND = (12, 12, 18)
_NO_AUDIO = (44, 44, 52)  # columns where the file has no audio (past the end of a cut-short file)
_TEXT = (200, 200, 210)
_GRID = (90, 90, 105)
_CUTOFF = (80, 220, 255)
# an "inferno"-like perceptual scale: black, purple, red, orange, yellow, near white
_ANCHORS = ((0.0, (0, 0, 4)), (0.15, (40, 11, 84)), (0.35, (101, 21, 110)), (0.5, (159, 42, 99)),
            (0.65, (212, 72, 66)), (0.8, (245, 125, 21)), (0.92, (250, 193, 39)), (1.0, (252, 255, 164)))  # fmt: skip


def _palette() -> np.ndarray:
    xs = np.linspace(0, 1, 256)
    stops = np.array([a for a, _ in _ANCHORS])
    colours = np.array([c for _, c in _ANCHORS], dtype=float)
    return np.stack([np.interp(xs, stops, colours[:, i]) for i in range(3)], axis=1).astype(np.uint8)


_LUT = _palette()


def cache_dir() -> Path:
    """The local spectrogram cache folder (``<cache dir>/spectrograms``; implemented)."""
    from sonara.core.config import get_settings

    return get_settings().resolved_cache_dir / "spectrograms"


def cache_key(audio: AudioFile, *, start_ms: int | None = None, end_ms: int | None = None, width: int = 1200,
              height: int = 400) -> str:  # fmt: skip
    """The cache file name of a rendering: ``<file id hex>.<media_version>.a<algorithm>.<segment>.<w>x<h>.png``
    (implemented; stable across moves because ``media_version`` is frozen)."""
    from sonara.services.library.media_key import content_version

    segment = (
        "full"
        if start_ms is None and end_ms is None
        else f"{start_ms or 0}-{end_ms if end_ms is not None else 'end'}"
    )
    return f"{audio.id.hex}.{content_version(audio)}.a{ALGORITHM_VERSION}.{segment}.{width}x{height}.png"


def validate(*, start_ms: int | None, end_ms: int | None, width: int, height: int) -> None:
    """Reject sizes and segments a rendering can't have (422)."""
    if not MIN_WIDTH <= width <= MAX_WIDTH or not MIN_HEIGHT <= height <= MAX_HEIGHT:
        raise ValidationFailed({"size": [f"A spectrogram is {MIN_WIDTH}-{MAX_WIDTH} pixels wide and "
                                         f"{MIN_HEIGHT}-{MAX_HEIGHT} high."]})  # fmt: skip
    if (start_ms is not None and start_ms < 0) or (end_ms is not None and end_ms <= 0):
        raise ValidationFailed({"segment": ["A segment starts and ends at positive times."]})
    if end_ms is not None and end_ms - (start_ms or 0) < MIN_SEGMENT_MS:
        raise ValidationFailed({"segment": [f"A segment lasts at least {MIN_SEGMENT_MS // 1000} second."]})


def cached(audio: AudioFile, *, start_ms: int | None = None, end_ms: int | None = None, width: int = 1200,
           height: int = 400) -> Path | None:  # fmt: skip
    """The cached rendering's path, or None (touches it for the LRU)."""
    target = cache_dir() / cache_key(audio, start_ms=start_ms, end_ms=end_ms, width=width, height=height)
    try:
        os.utime(target)
    except OSError:
        return None
    return target


def request(db: Session, user: User | None, audio: AudioFile, *, start_ms: int | None = None,
            end_ms: int | None = None, width: int = 1200, height: int = 400) -> tuple[Path | None, QualityJob | None]:  # fmt: skip
    """The cached path when ready, else the (deduplicated) ``spectrogram`` job that renders it: (path, None) or
    (None, job). The route answers 202 with ``job_id`` for the latter.

    Never renders in the request (QM25). A retired file shows a rendering already cached but isn't rendered again
    (409); without FFmpeg, 503 ``ffmpeg_missing``."""
    validate(start_ms=start_ms, end_ms=end_ms, width=width, height=height)
    path = cached(audio, start_ms=start_ms, end_ms=end_ms, width=width, height=height)
    if path is not None:
        return path, None
    if audio.status == "retired":
        raise QualityConflict("A retired file isn't rendered again.", details={"reason": "retired"})
    if audio.status != "present":
        raise QualityConflict("This file can't be read now (it's missing or unreadable).",
                              details={"reason": "not_present"})  # fmt: skip
    if not decoding.available():
        raise FFmpegMissing("FFmpeg isn't installed on this server, so spectrograms can't be drawn.")
    key = cache_key(audio, start_ms=start_ms, end_ms=end_ms, width=width, height=height)
    job, _ = jobs.create(db, "spectrogram", user=user, track_id=audio.track_id, audio_file_id=audio.id,
                         params={"start_ms": start_ms, "end_ms": end_ms, "width": width, "height": height},
                         job_key=f"quality:spectrogram:{key}")  # fmt: skip
    return None, job


def _fft_size(rate: int) -> int:
    """About 46 ms per window (2048 samples at 44.1/48 kHz, 8192 at 176.4/192 kHz): sharp enough in time to show
    dropouts, fine enough in frequency to show a lowpass."""
    return int(2 ** round(math.log2(max(512, rate * 0.046))))


class _Columns:
    """Streams decoded mono audio into ``count`` columns of averaged power spectra (up to
    :data:`WINDOWS_PER_COLUMN` Hann windows per column), never holding more than a column of audio."""

    def __init__(self, count: int, total: int, n_fft: int) -> None:
        self.count, self.n_fft = count, n_fft
        self.per_column = max(1.0, total / count)
        self.windows = max(1, min(WINDOWS_PER_COLUMN, int(self.per_column // n_fft)))
        self.window = np.hanning(n_fft).astype(np.float32)
        self.power = np.zeros((count, n_fft // 2 + 1), dtype=np.float64)
        self.filled = np.zeros(count, dtype=bool)
        self.buffer = np.zeros(0, dtype=np.float32)
        self.offset = 0  # the absolute sample index of buffer[0]
        self.column = 0
        self.received = 0

    def _starts(self, column: int) -> list[int]:
        step = self.per_column / self.windows
        return [int(column * self.per_column + k * step) for k in range(self.windows)]

    def _compute(self, column: int, *, pad: bool) -> bool:
        acc = np.zeros(self.n_fft // 2 + 1)
        used = 0
        for start in self._starts(column):
            a = start - self.offset
            segment = self.buffer[max(0, a) : max(0, a) + self.n_fft]
            if segment.size < self.n_fft:
                if not pad or segment.size == 0:
                    continue
                segment = np.pad(segment, (0, self.n_fft - segment.size))
            spectrum = np.fft.rfft(segment * self.window)
            acc += spectrum.real**2 + spectrum.imag**2
            used += 1
        if used == 0:
            return False
        self.power[column] = acc / used
        self.filled[column] = True
        return True

    def feed(self, chunk: np.ndarray) -> bool:
        mono = chunk[:, 0] if chunk.ndim == 2 else chunk
        self.buffer = np.concatenate([self.buffer, mono.astype(np.float32, copy=False)])
        self.received += len(mono)
        while self.column < self.count:
            need = self._starts(self.column)[-1] + self.n_fft
            if self.offset + self.buffer.size < need:
                break
            self._compute(self.column, pad=False)
            self.column += 1
            drop = int(self.column * self.per_column) - self.offset
            if drop > 0:
                self.buffer = self.buffer[drop:]
                self.offset += drop
        return self.column < self.count  # stop decoding once every column is drawn

    def close(self) -> None:
        """The columns at the very end (their last windows run past the audio): padded with silence."""
        while self.column < self.count and self._compute(self.column, pad=True):
            self.column += 1


def _ticks(span: float, target: int) -> float:
    raw = span / max(1, target)
    magnitude = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for step in (1, 2, 2.5, 5, 10):
        if raw <= step * magnitude:
            return step * magnitude
    return 10 * magnitude


def _clock(ms: float) -> str:
    seconds = round(ms / 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


def render(path: Path, out: Path, *, start_ms: int | None = None, end_ms: int | None = None, width: int = 1200,
           height: int = 400, headers: Headers | None = None, low_priority: bool = True) -> dict[str, Any]:  # fmt: skip
    """Render a local file's spectrogram to ``out`` (PNG) and return its compact summary (pure apart from FFmpeg).

    Linear frequency from 0 Hz to the Nyquist frequency (bottom to top), time left to right, colour from -120 to 0
    dBFS; columns past the end of the audio (a cut-short file) are drawn grey, and a sharp cutoff is marked. The
    summary (``{text, shape, cutoff_hz, drop_db, nyquist_hz, start_ms, end_ms, missing_columns}``) says the same in
    words. Written atomically. Raises :class:`QualityConflict` for audio that can't be decoded."""
    from PIL import Image, ImageDraw, ImageFont

    from sonara.services.quality import probe
    from sonara.services.quality.measure import describe_spectrum, detect_cutoff

    h = headers or probe.headers(path)
    rate = h.sample_rate_hz or 0
    if h.probe.unsupported or not h.ffprobe_ran or not rate or not h.duration_ms:
        raise QualityConflict("This file's audio can't be decoded, so it has no spectrogram.",
                              details={"reason": "undecodable"})  # fmt: skip
    begin = max(0, start_ms or 0)
    finish = min(end_ms, h.duration_ms) if end_ms is not None else h.duration_ms
    if finish - begin < MIN_SEGMENT_MS // 2:
        raise QualityConflict("The segment is outside the audio.", details={"reason": "segment"})
    plot_w, plot_h = width - LEFT - RIGHT, height - TOP - BOTTOM
    n_fft = _fft_size(rate)
    total = int((finish - begin) * rate / 1000)
    columns = _Columns(plot_w, total, n_fft)
    result = decoding.decode(path, channels=1, consumer=columns.feed, start_ms=begin or None,
                             end_ms=finish if end_ms is not None else None, timeout_s=RENDER_TIMEOUT_S,
                             low_priority=low_priority)  # fmt: skip
    if result.timed_out:
        raise QualityConflict("Drawing the spectrogram took too long.", details={"reason": "timeout"})
    if columns.received == 0:
        raise QualityConflict("This file's audio can't be decoded, so it has no spectrogram.",
                              details={"reason": "undecodable"})  # fmt: skip
    columns.close()
    reference = (float(columns.window.sum()) / 2) ** 2  # a full-scale sine's peak bin
    bins = n_fft // 2 + 1
    edges = np.linspace(0, bins, plot_h + 1).astype(int)
    edges = np.unique(np.clip(edges, 0, bins - 1))
    rows = np.add.reduceat(columns.power, edges, axis=1) / np.diff(np.append(edges, bins))
    db = 10 * np.log10(np.maximum(rows / reference, 1e-30))
    scaled = np.clip((db - FLOOR_DB) / (CEILING_DB - FLOOR_DB), 0, 1)
    pixels = _LUT[(scaled * 255).astype(np.uint8)]  # (plot_w, rows, 3)
    pixels[~columns.filled] = _NO_AUDIO
    pixels = np.transpose(pixels, (1, 0, 2))[::-1]  # rows top (Nyquist) to bottom (0 Hz)
    if pixels.shape[0] != plot_h:
        pixels = np.asarray(
            Image.fromarray(np.ascontiguousarray(pixels)).resize((plot_w, plot_h), Image.Resampling.NEAREST)
        )
    image = Image.new("RGB", (width, height), _BACKGROUND)
    image.paste(Image.fromarray(np.ascontiguousarray(pixels)), (LEFT, TOP))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    nyquist = rate / 2
    step = _ticks(nyquist / 1000, max(2, plot_h // 50)) * 1000
    freq = 0.0
    while freq <= nyquist + 1:
        y = TOP + plot_h - int(freq / nyquist * plot_h)
        draw.line([(LEFT - 4, y), (LEFT - 1, y)], fill=_GRID)
        draw.text((4, max(0, y - 6)), f"{freq / 1000:g} kHz", fill=_TEXT, font=font)
        freq += step
    span = finish - begin
    tstep = _ticks(span, max(2, plot_w // 110))
    at = 0.0
    while at <= span + 1:
        x = LEFT + int(at / span * plot_w) if span else LEFT
        draw.line([(x, TOP + plot_h), (x, TOP + plot_h + 4)], fill=_GRID)
        draw.text((min(x, width - 34), TOP + plot_h + 7), _clock(begin + at), fill=_TEXT, font=font)
        at += tstep
    # the average spectrum of the columns with audio describes what the picture shows
    loud = columns.filled & (columns.power.sum(axis=1) / reference > 10 ** (-70 / 10))
    average = columns.power[loud].mean(axis=0) if loud.any() else np.zeros(bins)
    cutoff = detect_cutoff(average, rate, n_fft)
    if cutoff is not None and cutoff["shape"] == "sharp":
        y = TOP + plot_h - int(cutoff["cutoff_hz"] / nyquist * plot_h)
        for x in range(LEFT, LEFT + plot_w, 8):
            draw.line([(x, y), (min(x + 4, LEFT + plot_w), y)], fill=_CUTOFF)
        draw.text((LEFT + 6, max(TOP, y - 13)), f"cutoff ~{cutoff['cutoff_hz'] / 1000:.1f} kHz", fill=_CUTOFF,
                  font=font)  # fmt: skip
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_name(f".{out.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        image.save(temporary, format="PNG", optimize=True)
        os.replace(temporary, out)
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()
    missing = int((~columns.filled).sum())
    text = describe_spectrum(cutoff, rate)
    if missing:
        text += f" The last {missing * 100 // plot_w}% of the picture has no audio: the file ends early."
    return {"text": text, "shape": cutoff["shape"] if cutoff else None,
            "cutoff_hz": cutoff["cutoff_hz"] if cutoff else None, "drop_db": cutoff.get("drop_db") if cutoff else None,
            "nyquist_hz": int(nyquist), "start_ms": begin, "end_ms": finish, "missing_columns": missing,
            "decode_errors": result.errors}  # fmt: skip


def prune(*, max_mb: int) -> int:
    """Evict least recently used renderings above ``max_mb``; returns how many went."""
    root = cache_dir()
    if not root.exists():
        return 0
    entries = []
    for item in root.glob("*.png"):
        with contextlib.suppress(OSError):
            stat = item.stat()
            entries.append((stat.st_mtime, stat.st_size, item))
    limit = max(0, max_mb) * 1024 * 1024
    used = sum(size for _, size, _ in entries)
    removed = 0
    for _, size, item in sorted(entries, key=lambda e: e[0]):
        if used <= limit:
            break
        with contextlib.suppress(OSError):
            item.unlink()
            used -= size
            removed += 1
    return removed


@jobs.handler("spectrogram")
def _spectrogram_job(db: Session, job: QualityJob) -> dict[str, Any]:
    from sonara.models import AudioFile
    from sonara.services.quality import analysis, base, probe
    from sonara.services.storage import media

    audio = db.get(AudioFile, job.audio_file_id) if job.audio_file_id else None
    if audio is None:
        return {"skipped": "gone"}
    params = dict(job.params or {})
    start_ms = int(params["start_ms"]) if params.get("start_ms") is not None else None
    end_ms = int(params["end_ms"]) if params.get("end_ms") is not None else None
    width, height = int(params.get("width") or 1200), int(params.get("height") or 400)
    key = cache_key(audio, start_ms=start_ms, end_ms=end_ms, width=width, height=height)
    if cached(audio, start_ms=start_ms, end_ms=end_ms, width=width, height=height) is not None:
        return {"key": key, "ready": True}
    if not decoding.available():
        raise FFmpegMissing("FFmpeg isn't installed on this server, so spectrograms can't be drawn.")
    settings = base.settings(db)
    extension = Path(audio.relative_path).suffix.lower() or None
    try:
        with media.pass_for(db, audio, ("spectrogram",), allow_fetch=True) as path:
            found = render(path, cache_dir() / key, start_ms=start_ms, end_ms=end_ms, width=width, height=height,
                           headers=probe.headers(path, extension=extension), low_priority=settings.low_priority)  # fmt: skip
    except FFmpegMissing:
        raise
    except Exception as exc:
        if not probe.is_unavailable(exc):
            raise
        message = analysis.unavailable_message(exc)
        analysis.wait_or_give_up(db, job, analysis.wait_reason(exc), message)
        return {"key": key, "ready": False, "unavailable": message}
    with contextlib.suppress(OSError):
        prune(max_mb=settings.spectrogram_cache_mb)
    return {"key": key, "ready": True, "summary": found}


def summary(db: Session, audio_file_id: uuid.UUID) -> dict[str, Any] | None:
    """The stored compact summary (``spectral["summary"]``), or None (implemented)."""
    from sonara.models import AudioAnalysisResult

    row = db.get(AudioAnalysisResult, audio_file_id)
    value = (row.spectral or {}).get("summary") if row is not None else None
    return value if isinstance(value, dict) else None


__all__ = [
    "ALGORITHM_VERSION",
    "cache_dir",
    "cache_key",
    "cached",
    "prune",
    "render",
    "request",
    "summary",
    "validate",
]
