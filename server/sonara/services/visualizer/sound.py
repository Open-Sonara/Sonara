"""From decoded sound to what a picture needs, 20 times a second, with numpy only (Phase 44, spec §59.3 and §59.26).

Two parts. :class:`Collector` takes the sound as it's decoded, in chunks, and keeps small numbers only: 16 bands, level, peak,
balance, width, loudness and centroid per frame, a rise per 10 ms, and the notes per half second. An hour of music needs
about 40 MB. :meth:`Collector.finish` then works over the whole song:

* **onsets**: peaks of the rise of the log spectrum (spectral flux) against its surroundings, after Böck, Krebs and Schedl
  (ISMIR 2012);
* **tempo and beats**: the periods that repeat in windows of 8 seconds, one path through them (dynamic programming, so a
  drummer may hurry), and beats that sit on rises and keep that period (after Ellis, "Beat tracking by dynamic
  programming", 2007);
* **sections**: where what comes sounds unlike what was (Foote's novelty over sound color and notes) or gets louder at once.

Bands, levels and the like are **measured**. Onsets, beats, tempo and sections are **estimates**: every one has a
confidence, a tempo nobody could tap along with isn't given at all, and there is no meter (nothing here could defend one).

The numbers mean the same as the browser's live ones (``web/src/lib/visualizer/analysis``: ``frame.ts``, ``features.ts``),
so a picture looks alike with both. :data:`ALGORITHM` goes up when the results change: stored ones are made again when
somebody asks for them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

from sonara.services.analysis.features import k_weighting_power

ALGORITHM = 1
RATE = 44_100
FPS = 20
BANDS = 16
MIN_HZ, MAX_HZ = 30.0, 16_000.0
MIN_DB, MAX_DB = -90.0, -10.0  # the engine's SPECTRUM_MIN_DB … SPECTRUM_MAX_DB

HOP = 441  # 10 ms
STEPS_S = RATE // HOP  # 100 values of the rise per second
STEPS = STEPS_S // FPS  # per frame
FRAME = RATE // FPS  # 2,205 samples, 50 ms
WINDOW, SHORT = 2048, 1024
BATCH = 200  # frames worked on at a time: 10 seconds

MIN_BPM, MAX_BPM = 60.0, 200.0
TEMPO_LOCK = 0.35  # the engine's: below it there is no tempo to follow
SILENCE_DB = -60.0

MAX_SECTIONS = 100
KINDS = ("section", "quiet", "rise", "drop")

Floats = npt.NDArray[np.float32]
Doubles = npt.NDArray[np.float64]
Bytes = npt.NDArray[np.uint8]

__all__ = [
    "ALGORITHM",
    "BANDS",
    "FPS",
    "FRAME",
    "KINDS",
    "RATE",
    "Collector",
    "Section",
    "Sound",
    "band_edges",
]


def band_edges() -> list[float]:
    """The 17 frequencies between which the 16 bands lie."""
    return [round(MIN_HZ * (MAX_HZ / MIN_HZ) ** (i / BANDS), 1) for i in range(BANDS + 1)]


@dataclass(slots=True)
class Section:
    start: float  # seconds
    end: float
    kind: str
    energy: float  # 0 to 1, 1 = this song's loudest section
    confidence: float  # 0 to 1, how clear its beginning is


@dataclass(slots=True)
class Sound:
    """A song's analysis. Arrays have one row per frame, frame i is the moment ``i / FPS``."""

    duration_ms: int  # of what was analysed
    bands: Bytes  # frames x 16
    levels: Bytes
    peaks: Bytes
    balance: Bytes
    width: Bytes
    loudness: Bytes
    flux: Bytes
    centroid: Bytes
    onsets: list[float] = field(default_factory=list)
    onset_levels: Bytes = field(default_factory=lambda: np.zeros(0, np.uint8))
    bpm: float | None = None
    bpm_confidence: float = 0.0
    beats: list[float] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)

    @property
    def frames(self) -> int:
        return int(self.levels.size)


def _byte(values: npt.NDArray[np.floating]) -> Bytes:
    """0 to 1 as 0 to 255."""
    return np.asarray(np.clip(np.nan_to_num(values) * 255.0, 0, 255).round(), dtype=np.uint8)


def _spread(edges: Doubles, bins: int) -> Floats:
    """(bins x bands): the mean over each band, a bin that is only partly in it counting in part. Bin i is as wide as the
    distance to its neighbors, around its own frequency."""
    left, right = np.arange(bins) - 0.5, np.arange(bins) + 0.5
    out = np.zeros((bins, edges.size - 1), np.float32)
    for b in range(edges.size - 1):
        low, high = edges[b], max(edges[b + 1], edges[b] + 1e-3)
        part = np.clip(np.minimum(right, high) - np.maximum(left, low), 0, None)
        out[:, b] = part / max(1e-9, part.sum())
    return out


def _windows(signal: Floats, size: int, count: int) -> Floats:
    """``count`` windows of ``size`` samples, 10 ms apart (a view)."""
    return np.lib.stride_tricks.sliding_window_view(signal, size)[: count * HOP : HOP][:count]


class Collector:
    """Takes decoded sound (``feed``, frames x 1 or 2 channels at 44.1 kHz) and gives the analysis (``finish``)."""

    def __init__(self, channels: int = 2) -> None:
        if channels not in (1, 2):
            raise ValueError("1 or 2 channels")
        self.channels, self.samples = channels, 0
        # half a window of silence before the song, so that a window's middle is the moment it stands for
        self._pad = max(WINDOW // 2, FRAME // 2) + 2 * HOP
        self._pending: list[Floats] = [np.zeros((self._pad, channels), np.float32)]
        self._held = self._pad
        self._window = np.blackman(WINDOW + 1)[:WINDOW].astype(np.float32)
        self._short = np.blackman(SHORT + 1)[:SHORT].astype(np.float32)
        bins = WINDOW // 2 + 1
        per_bin = RATE / WINDOW
        edges = MIN_HZ * (MAX_HZ / MIN_HZ) ** (np.arange(BANDS + 1) / BANDS) / per_bin
        self._bands = _spread(edges, bins)
        # both channels count (ITU-R BS.1770), a spectrum has only half of the power
        power = float((np.blackman(WINDOW + 1)[:WINDOW] ** 2).mean())
        self._weights = (4.0 / power * k_weighting_power(WINDOW, RATE)).astype(np.float32)
        hz = np.maximum(1.0, np.arange(bins) * per_bin)
        self._octave = np.clip(np.log(hz / MIN_HZ) / math.log(MAX_HZ / MIN_HZ), 0, 1).astype(np.float32)
        self._rise_bands = self._rises()
        self._chroma = self._notes(bins, per_bin)
        self._previous: Floats | None = None
        self._frames: dict[str, list[Floats]] = {name: [] for name in (
            "bands", "weighted", "centroid", "chroma", "ll", "rr", "lr", "peak", "low", "rest")}  # fmt: skip

    @staticmethod
    def _rises() -> Floats:
        """24 log bands of the short window for the rise; low ones at least a bin wide, or the bass would count often."""
        per_bin = RATE / SHORT
        edges = MIN_HZ * (MAX_HZ / MIN_HZ) ** (np.arange(25) / 24) / per_bin
        whole = np.maximum(1, np.round(edges)).astype(int)
        for i in range(1, whole.size):
            whole[i] = max(whole[i], whole[i - 1] + 1)
        out = np.zeros((SHORT // 2 + 1, 24), np.float32)
        for b in range(24):
            out[whole[b] : whole[b + 1], b] = 1.0 / (whole[b + 1] - whole[b])
        return out

    @staticmethod
    def _notes(bins: int, per_bin: float) -> Floats:
        """Which of the 12 notes a bin belongs to, 200 Hz to 2 kHz (below, a bin is wider than a note)."""
        out = np.zeros((bins, 12), np.float32)
        for i in range(bins):
            hz = i * per_bin
            if 200 <= hz <= 2000:
                out[i, round(12 * math.log2(hz / 440.0)) % 12] = 1.0
        return out

    # --- while it's decoded ---------------------------------------------------------------------------------------------

    def feed(self, chunk: npt.NDArray[np.floating]) -> None:
        piece = np.asarray(chunk, dtype=np.float32).reshape(-1, self.channels)
        if not piece.size:
            return
        # a broken file can hold anything; one such sample would spoil every sum
        piece = np.clip(np.nan_to_num(piece, nan=0.0, posinf=1.0, neginf=-1.0), -8.0, 8.0)
        self.samples += piece.shape[0]
        self._pending.append(piece)
        self._held += piece.shape[0]
        if self._held >= self._need(BATCH):
            self._work(final=False)

    def _need(self, frames: int) -> int:
        return frames * FRAME + 2 * self._pad

    def _work(self, *, final: bool) -> None:
        signal = np.concatenate(self._pending)
        start = 0
        while signal.shape[0] - start >= self._need(BATCH):
            self._batch(signal[start : start + self._need(BATCH)], BATCH)
            start += BATCH * FRAME
        if final:
            # up to and with the frame at the very end of the song
            left = (signal.shape[0] - start - self._pad) // FRAME + 1
            while left > 0:
                now = min(left, BATCH)
                part = signal[start : start + self._need(now)]
                missing = self._need(now) - part.shape[0]
                if missing > 0:
                    part = np.concatenate([part, np.zeros((missing, self.channels), np.float32)])
                self._batch(part, now)
                start += now * FRAME
                left -= now
            signal, start = np.zeros((0, self.channels), np.float32), 0
        rest = signal[start:].copy()
        self._pending, self._held = [rest], rest.shape[0]

    def _batch(self, signal: Floats, frames: int) -> None:
        """``signal[pad]`` is the moment of the first of ``frames`` frames."""
        steps = frames * STEPS
        # the five steps around a frame: the first one 20 ms before it
        first = self._pad - 2 * HOP
        power = np.zeros((steps, WINDOW // 2 + 1), np.float32)
        rise = np.zeros((steps, self._rise_bands.shape[1]), np.float32)
        for c in range(self.channels):
            x = signal[:, c]
            spectrum = np.fft.rfft(_windows(x[first - WINDOW // 2 :], WINDOW, steps) * self._window, axis=1)
            power += (spectrum.real**2 + spectrum.imag**2).astype(np.float32)
            quick = np.fft.rfft(_windows(x[first - SHORT // 2 :], SHORT, steps) * self._short, axis=1)
            rise += np.abs(quick).astype(np.float32) @ self._rise_bands
        power /= self.channels * float(WINDOW) ** 2
        rise /= self.channels * float(SHORT)
        self._rise(np.log10(1.0 + 1000.0 * rise))

        bands = (power @ self._bands).reshape(frames, STEPS, BANDS).max(axis=1)
        mean = power.reshape(frames, STEPS, -1).mean(axis=1)
        amplitude = np.sqrt(mean)
        amplitude[mean < 1e-10] = 0.0
        amplitude[:, 0] = 0.0
        weight = amplitude.sum(axis=1)
        keep = self._frames
        keep["bands"].append(np.clip((10.0 * np.log10(bands + 1e-20) - MIN_DB) / (MAX_DB - MIN_DB), 0, 1))
        keep["weighted"].append(mean[:, 1:] @ self._weights[1:])
        keep["centroid"].append(
            np.where(weight > 1e-5, amplitude @ self._octave / np.maximum(weight, 1e-9), 0)
        )
        keep["chroma"].append(amplitude @ self._chroma)

        # the samples from 25 ms before to 25 ms after the moment
        begin = self._pad - FRAME // 2
        blocks = signal[begin : begin + frames * FRAME].reshape(frames, FRAME, self.channels)
        left, right = blocks[:, :, 0], blocks[:, :, -1]
        keep["ll"].append(np.einsum("ij,ij->i", left, left) / FRAME)
        keep["rr"].append(np.einsum("ij,ij->i", right, right) / FRAME)
        keep["lr"].append(np.einsum("ij,ij->i", left, right) / FRAME)
        keep["peak"].append(np.abs(blocks).max(axis=(1, 2)))

    def _rise(self, level: Floats) -> None:
        """How much each band went up since 20 ms ago: over one step a soft beginning would be spread thin."""
        before = self._previous if self._previous is not None else level[:1].repeat(2, axis=0)
        joined = np.concatenate([before, level])
        up = np.maximum(joined[2:] - joined[:-2], 0.0)
        self._frames["low"].append(up[:, :6].sum(axis=1))
        self._frames["rest"].append(up[:, 6:].sum(axis=1))
        self._previous = level[-2:]

    # --- afterwards -----------------------------------------------------------------------------------------------------

    def finish(self) -> Sound:
        """The analysis of everything that was fed. ValueError for no sound at all."""
        if self.samples == 0:
            raise ValueError("no audio")
        self._work(final=True)
        got = {name: np.concatenate(parts) for name, parts in self._frames.items()}
        self._frames = {}
        frames = got["peak"].size
        ll, rr, lr = got["ll"].astype(np.float64), got["rr"].astype(np.float64), got["lr"].astype(np.float64)
        power = (ll + rr) / 2
        rms = np.sqrt(power)
        # 150 ms, or single drum hits would throw the picture from side to side
        el, er, mixed = _smooth(ll, 3), _smooth(rr, 3), _smooth(lr, 3)
        loud = el + er > 1e-7
        amp_l, amp_r = np.sqrt(np.maximum(el, 0)), np.sqrt(np.maximum(er, 0))
        balance = np.where(loud, (amp_r - amp_l) / np.maximum(amp_l + amp_r, 1e-9), 0.0)
        side, middle = np.maximum(0, el + er - 2 * mixed), np.maximum(1e-9, el + er + 2 * mixed)
        width = np.where(loud, np.minimum(1.0, 2 * side / (side + middle)), 0.0)

        # the drums that carry the beat are mostly low; hats alone shouldn't double the tempo (the engine's weights)
        curve = 1.6 * got["low"].astype(np.float64) + 0.55 * got["rest"].astype(np.float64)
        # the song begins and ends somewhere: that isn't an onset of its music
        curve[: STEPS_S // 20] *= np.linspace(0, 1, curve[: STEPS_S // 20].size)
        curve = curve[2:] if curve.size > 2 else curve  # step 0 is now the moment 0
        end_s = self.samples / RATE
        top = float(np.percentile(curve, 99.5)) if curve.size else 0.0
        rises = curve[: frames * STEPS]
        rises = np.pad(rises, (0, frames * STEPS - rises.size))
        flux = np.maximum(rises.reshape(frames, STEPS).max(axis=1), 0) / max(top, 0.5)

        onsets, strengths = _onsets(curve, end_s)
        found = _tempo(curve, rms, end_s)
        level_db = 10 * np.log10(np.maximum(power, 1e-12))
        sections = _sections(got["bands"], got["chroma"], level_db, onsets, found.beats, end_s)
        return Sound(
            duration_ms=round(end_s * 1000),
            bands=_byte(got["bands"]),
            levels=_byte(np.sqrt(np.minimum(rms, 1.0))),
            peaks=_byte(np.sqrt(np.minimum(got["peak"], 1.0))),
            balance=np.clip(np.round(128 + balance * 127), 0, 255).astype(np.uint8),
            width=_byte(width),
            loudness=_loudness(got["weighted"].astype(np.float64)),
            flux=_byte(flux),
            centroid=_byte(got["centroid"]),
            onsets=[round(float(t), 3) for t in onsets],
            onset_levels=_byte(strengths),
            bpm=found.bpm,
            bpm_confidence=round(found.confidence, 3),
            beats=[round(float(t), 3) for t in found.beats],
            sections=sections,
        )


def _smooth(values: Doubles, size: int) -> Doubles:
    """Moving average over ``size`` values around each (fewer at the ends)."""
    if size <= 1 or values.size == 0:
        return values
    size = min(size, 2 * values.size - 1) | 1
    half = size // 2
    total = np.concatenate([[0.0], np.cumsum(values)])
    at = np.arange(values.size)
    low, high = np.maximum(0, at - half), np.minimum(values.size, at + half + 1)
    return np.asarray((total[high] - total[low]) / (high - low))


def _loudness(weighted: Doubles) -> Bytes:
    """Short-term loudness: the K-weighted power of the 3 seconds before each frame. 0: unknown."""
    window = 3 * FPS
    total = np.concatenate([[0.0], np.cumsum(weighted)])
    at = np.arange(1, weighted.size + 1)
    low = np.maximum(0, at - window)
    lufs = -0.691 + 10 * np.log10(np.maximum((total[at] - total[low]) / (at - low), 1e-20))
    out = np.clip(np.round((lufs + 70) / 70 * 255), 1, 255)
    out[(lufs < -70) | (at < 0.4 * FPS)] = 0
    return np.asarray(out, dtype=np.uint8)


# --- onsets ---------------------------------------------------------------------------------------------------------------


def _greatest(values: Doubles, before: int, after: int) -> Doubles:
    """The greatest value from ``before`` steps earlier to ``after`` steps later."""
    padded = np.pad(values, (before, after), constant_values=-np.inf)
    return np.asarray(np.lib.stride_tricks.sliding_window_view(padded, before + after + 1).max(axis=1))


def _onsets(curve: Doubles, end_s: float) -> tuple[Doubles, Doubles]:
    """(times, strengths 0 to 1). A peak within 40 ms on either side that stands out from the 200 ms around it."""
    if curve.size < 5:
        return np.zeros(0), np.zeros(0)
    top = max(float(np.percentile(curve, 99.5)), 0.5)
    around = _smooth(curve, 21)
    # a quiet part has onsets too: what counts is the strength next to the seconds around it
    local = np.maximum(_smooth(_greatest(curve, 100, 100), 201), top * 0.12)
    peak = (curve >= _greatest(curve, 4, 4)) & (curve > around * 1.35 + local * 0.14)
    places = np.flatnonzero(peak)
    kept: list[int] = []
    for p in places:
        if kept and p - kept[-1] < 7:
            if curve[p] > curve[kept[-1]]:
                kept[-1] = int(p)
            continue
        kept.append(int(p))
    where = np.array(kept, dtype=int)
    if where.size == 0:
        return np.zeros(0), np.zeros(0)
    times = _between(curve, where) / STEPS_S
    inside = (times >= 0) & (times <= end_s)
    return times[inside], np.clip(curve[where][inside] / top, 0, 1)


def _between(curve: Doubles, where: npt.NDArray[np.int_]) -> Doubles:
    """Peaks to a fraction of a step (a parabola through the neighbors)."""
    inner = np.clip(where, 1, curve.size - 2)
    a, b, c = curve[inner - 1], curve[inner], curve[inner + 1]
    bend = a - 2 * b + c
    shift = np.where(bend < 0, 0.5 * (a - c) / np.where(bend < 0, bend, -1.0), 0.0)
    return np.asarray(where + np.where(inner == where, np.clip(shift, -0.5, 0.5), 0.0), dtype=np.float64)


# --- tempo and beats --------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Tempo:
    bpm: float | None = None
    confidence: float = 0.0
    beats: Doubles = field(default_factory=lambda: np.zeros(0))


_PERIODS = 60.0 / (MIN_BPM * (MAX_BPM / MIN_BPM) ** (np.arange(121) / 120))  # seconds, 1 % apart
_OCTAVE = round(120 * math.log(2) / math.log(MAX_BPM / MIN_BPM))  # so many places on is half the time
_WINDOW_S, _MOVE_S = 8.0, 2.0


def _flattened(curve: Doubles) -> tuple[Doubles, Doubles]:
    """The rise without what is always there, each part of the song as strong as the others; and how strong the rises
    around each moment are, next to the song's (0 to 1)."""
    near = np.maximum(curve - _smooth(curve, STEPS_S // 2 | 1), 0.0)
    floor = 0.05 * float(np.percentile(near, 99)) if near.size else 0.0
    around = np.sqrt(_smooth(near**2, 6 * STEPS_S + 1))
    strong = _smooth(_greatest(near, STEPS_S, STEPS_S), 4 * STEPS_S + 1)
    return near / np.maximum(around, max(floor, 1e-3)), strong / max(float(np.percentile(near, 99)), 1e-3)


def _tempo(curve: Doubles, rms: Doubles, end_s: float) -> _Tempo:
    """Tempo, how sure it is, and the beats (none below :data:`TEMPO_LOCK`)."""
    if end_s < 5 or curve.size < 5 * STEPS_S or not np.any(curve > 0.2):
        return _Tempo()
    even, plain = _flattened(curve)
    soft = np.convolve(even, np.array([0.25, 0.5, 0.25]), mode="same")
    repeats = _repeats(soft)
    if repeats is None:
        return _Tempo()
    strength = _periodicity(repeats)
    first = _path(strength)
    path = _counted(first, repeats)
    period = _PERIODS[path] * STEPS_S  # steps per beat in each window
    places = np.arange(strength.shape[0], dtype=np.float64) * _MOVE_S * STEPS_S
    places += min(_WINDOW_S * STEPS_S, soft.size) / 2
    periods = np.interp(np.arange(soft.size), places, period)
    beats = _follow(soft, periods)
    if beats.size < 6:
        return _Tempo()
    rows = np.arange(path.size)
    clear = np.maximum(strength[rows, path], strength[rows, first])
    held = _held(soft, beats, clear, places)
    # chords that swell and beat against each other have a rhythm too, but nobody taps to it
    held *= np.clip(plain[np.clip(np.round(beats).astype(int), 0, plain.size - 1)] / 0.25, 0, 1)
    beats, sure = beats[held >= 0], held[held >= 0]
    keep = _audible(beats / STEPS_S, rms) & (sure >= TEMPO_LOCK)
    # the whole song: how sure its better part is, less when beats could be found in little of it
    if keep.sum() < 8:
        return _Tempo(confidence=float(min(TEMPO_LOCK - 0.01, sure.mean() if sure.size else 0.0)))
    share = keep.sum() * float(np.median(np.diff(beats))) / max(1.0, float(soft.size))
    # and in a few seconds of speech something always seems to repeat
    confidence = (
        float(np.percentile(sure[keep], 60)) * min(1.0, 0.4 + 1.2 * share) * min(1.0, keep.sum() / 16)
    )
    if confidence < TEMPO_LOCK:
        return _Tempo(confidence=confidence)
    beats = beats[keep]
    gaps = np.diff(beats)
    typical = float(np.median(gaps))
    near = gaps[np.abs(gaps / typical - 1) < 0.12]
    bpm = 60.0 * STEPS_S / float(near.mean() if near.size else typical)
    times = _between(soft, np.round(beats).astype(int)) / STEPS_S
    times = times[(times >= 0) & (times <= end_s)]
    return _Tempo(bpm=round(bpm, 1), confidence=min(1.0, confidence), beats=times)


def _repeats(soft: Doubles) -> Doubles | None:
    """(windows x distances): how alike the curve is to itself that many steps later, in windows of 8 seconds every 2."""
    size = min(int(_WINDOW_S * STEPS_S), soft.size)
    if size < 3 * math.ceil(_PERIODS[0] * STEPS_S):
        return None
    starts = np.arange(0, soft.size - size + 1, int(_MOVE_S * STEPS_S))
    n = 1 << math.ceil(math.log2(2 * size))
    far = min(size - STEPS_S // 2, 4 * math.ceil(_PERIODS[0] * STEPS_S) + 2)
    out = np.zeros((starts.size, far), np.float64)
    for w, start in enumerate(starts):
        part = soft[start : start + size]
        part = part - part.mean()
        energy = float((part**2).mean())
        if energy < 1e-6:
            continue
        spectrum = np.fft.rfft(part, n)
        out[w] = np.fft.irfft(spectrum.real**2 + spectrum.imag**2, n)[:far] / (size - np.arange(far)) / energy
    return out


def _periodicity(repeats: Doubles) -> Doubles:
    """(windows x periods), 0 to 1: how well each period fits. A beat repeats after two, three and four of them as well."""
    total = np.zeros((repeats.shape[0], _PERIODS.size))
    for m, weight in ((1, 1.0), (2, 0.8), (3, 0.5), (4, 0.5)):
        total += weight * _peak_at(repeats, _PERIODS * STEPS_S * m)
    return np.asarray(np.clip(total / 2.8, 0, 1))


def _counted(path: npt.NDArray[np.int_], repeats: Doubles) -> npt.NDArray[np.int_]:
    """Whether what was found is the beat or every second one: 174 also repeats at 87. When the music is about as regular
    after half the time, that is the beat, sooner for a slow tempo than for a fast one."""
    halves = path + _OCTAVE
    possible = halves < _PERIODS.size
    if possible.mean() < 0.5:
        return path
    rows = np.flatnonzero(possible)
    whole = _peak_at(repeats, _PERIODS * STEPS_S)[rows, path[rows]].mean()
    half = _peak_at(repeats, _PERIODS * STEPS_S)[rows, halves[rows]].mean()
    liked = _liking(_PERIODS[halves[rows]]).mean() / _liking(_PERIODS[path[rows]]).mean()
    return np.where(possible, halves, path) if half * liked > 0.6 * max(whole, 0.05) else path


def _liking(periods: Doubles) -> Doubles:
    """People tap to music near 120 rather than at 60 or 200."""
    return np.asarray(np.exp(-0.5 * (np.log2(60.0 / periods / 120.0) / 1.1) ** 2))


def _peak_at(repeats: Doubles, at: Doubles) -> Doubles:
    """The greatest likeness within a step of each (fractional) distance, per window; 0 beyond what was looked at."""
    whole = np.round(at).astype(int)
    found = np.zeros((repeats.shape[0], at.size))
    ok = whole + 1 < repeats.shape[1]
    near = np.stack([repeats[:, whole[ok] + shift] for shift in (-1, 0, 1)])
    found[:, ok] = near.max(axis=0)
    return found


def _path(strength: Doubles) -> npt.NDArray[np.int_]:
    """One period per window: strong ones, near 120 BPM rather than far from it, and not jumping about."""
    score = strength * _liking(_PERIODS)
    step = np.abs(np.arange(_PERIODS.size)[:, None] - np.arange(_PERIODS.size)[None, :])
    cost = np.minimum(0.02 * step, 0.6)
    best = score[0].copy()
    back = np.zeros(score.shape, dtype=int)
    for w in range(1, score.shape[0]):
        options = best[None, :] - cost
        back[w] = options.argmax(axis=1)
        best = options.max(axis=1) + score[w]
    path = np.zeros(score.shape[0], dtype=int)
    path[-1] = int(best.argmax())
    for w in range(score.shape[0] - 1, 0, -1):
        path[w - 1] = back[w, path[w]]
    return path


def _follow(soft: Doubles, periods: Doubles) -> Doubles:
    """Beats on rises that keep the period: the best chain through the whole song (Ellis 2007). Places in steps."""
    size = soft.size
    tight = 6.0
    longest = math.ceil(float(periods.max()) * 1.5) + 1
    total = np.zeros(size + longest)  # ``longest`` empty places before the song
    back = np.full(size, -1, dtype=int)
    distances = np.arange(1, longest + 1)
    logs = np.log(distances)
    values = soft.tolist()
    for t in range(size):
        period = periods[t]
        low, high = max(1, int(period * 0.6)), min(longest, int(period * 1.5) + 1)
        spread = logs[low - 1 : high] - math.log(period)
        options = total[t + longest - high : t + longest - low + 1][::-1] - tight * 10 * spread * spread
        k = int(options.argmax())
        best = float(options[k])
        if best > 0:
            back[t] = t - (low + k)
            total[t + longest] = values[t] + best
        else:
            total[t + longest] = values[t]
    tail = total[longest:]
    last = max(0, size - int(periods[-1] * 1.2))
    t = last + int(tail[last:].argmax())
    chain = []
    while t >= 0:
        chain.append(t)
        t = int(back[t])
    return np.array(chain[::-1], dtype=np.float64)


def _held(soft: Doubles, beats: Doubles, strength: Doubles, places: Doubles) -> Doubles:
    """0 to 1 per beat: how sure the beat is around it. Three things have to be true: the music repeats after that time, the
    beats lie on rises, and what lies between them is weaker."""
    whole = np.clip(np.round(beats).astype(int), 0, soft.size - 1)
    peaks = _greatest(soft, 3, 3)
    on = np.minimum(peaks[whole], 4.0)
    chance = _smooth(np.minimum(peaks, 4.0), 8 * STEPS_S + 1)[whole]
    near = _smooth(on, 13)
    lift = np.clip((near / np.maximum(chance, 1e-6) - 1.15) / 1.0, 0, 1)
    repeats = np.interp(beats, places, strength)
    return np.asarray(np.sqrt(np.clip((repeats - 0.12) / 0.5, 0, 1) * lift))


def _audible(times: Doubles, rms: Doubles) -> npt.NDArray[np.bool_]:
    """Whether there is any sound within a second of each moment."""
    loudest = _greatest(rms, FPS, FPS)
    at = np.clip(np.round(times * FPS).astype(int), 0, rms.size - 1)
    return np.asarray(loudest[at] > 10 ** (SILENCE_DB / 20))


# --- sections ---------------------------------------------------------------------------------------------------------------

_PER_S = 2  # features per second
_SHORTEST_S = 7.0


def _halves(values: Floats, size: int) -> Doubles:
    """Means over ``size`` frames each (the last of them over what is left)."""
    count = max(1, math.ceil(values.shape[0] / size))
    marks = np.arange(count) * size
    sums = np.add.reduceat(values.astype(np.float64), marks, axis=0)
    lengths = np.diff(np.append(marks, values.shape[0]))
    return np.asarray(sums / lengths.reshape(-1, *([1] * (values.ndim - 1))))


def _novelty(features: Doubles, reach: int) -> Doubles:
    """How unlike the ``reach`` values before and after each moment are. Foote's checkerboard over the self-similarity
    matrix (2000) with a kernel that is a product comes to the same as this distance between two weighted means, so an hour
    needs no matrix of an hour by an hour. Only what is there counts: near the ends a side is shorter, not made up."""
    count = features.shape[0]
    near = np.exp(-0.5 * ((np.arange(reach) + 0.5) / (0.5 * reach)) ** 2)  # what is close by counts more
    total = np.concatenate([features, np.ones((count, 1))], axis=1)
    after = np.zeros((count, total.shape[1]))
    before = np.zeros_like(after)
    for k in range(min(reach, count)):
        after[: count - k] += near[k] * total[k:]
        before[k + 1 :] += near[k] * total[: count - k - 1]
    enough = float(near[: min(reach, 8)].sum()) * 0.99  # four seconds on both sides
    sides = np.minimum(after[:, -1], before[:, -1]) >= enough
    a = after[:, :-1] / np.maximum(after[:, -1:], 1e-9)
    b = before[:, :-1] / np.maximum(before[:, -1:], 1e-9)
    return np.asarray(np.where(sides, ((a - b) ** 2).sum(axis=1), 0.0))


def _step_db(level: Doubles, reach: int) -> Doubles:
    """The mean level of the ``reach`` values from each moment on, minus that of the ones before it (dB)."""
    total = np.concatenate([[0.0], np.cumsum(level)])
    at = np.arange(level.size)
    after, before = np.minimum(level.size, at + reach), np.maximum(0, at - reach)
    ahead = (total[after] - total[at]) / np.maximum(1, after - at)
    past = (total[at] - total[before]) / np.maximum(1, at - before)
    found = ahead - past
    found[at < reach // 2] = 0.0
    found[at > level.size - reach // 2] = 0.0
    return np.asarray(found)


def _sections(bands: Floats, chroma: Floats, level_db: Doubles, onsets: Doubles, beats: Doubles, end_s: float) -> list[Section]:  # fmt: skip
    """The parts of the song, without gaps."""
    size = FPS // _PER_S
    level = np.maximum(level_db, -80.0)
    color, notes = _halves(bands, size), _halves(chroma, size)
    loud = 10 * np.log10(_halves(10 ** (level / 10).astype(np.float32), size) + 1e-9)
    bass = _halves(bands[:, :4], size).mean(axis=1) * (MAX_DB - MIN_DB)  # in dB
    count = color.shape[0]
    marks: list[tuple[int, float]] = []
    if count >= 4 * int(_SHORTEST_S):
        joined = np.concatenate([_unit(color - color.mean(axis=0)), 0.5 * _unit(np.sqrt(notes) - np.sqrt(notes).mean(axis=0))], axis=1)  # fmt: skip
        joined = np.stack([_smooth(joined[:, k], 9) for k in range(joined.shape[1])], axis=1)
        # 16 seconds: chords that go round every few bars are the same on both sides of any moment
        unlike = (_novelty(joined, 32) + _novelty(joined, 16)) / 2
        jump = np.abs(_step_db(loud, 8))
        score = np.minimum(1.0, 0.28 * unlike) + np.clip((jump - 3.0) / 12.0, 0, 1)
        marks = _peaks(score)
    at_frames = [(_exact(bands, level, c * size), s) for c, s in marks]
    starts = [0.0]
    sure = [1.0]
    for frame, s in at_frames:
        moment = _snap(frame / FPS, beats, onsets)
        if moment - starts[-1] >= _SHORTEST_S * 0.8 and end_s - moment >= _SHORTEST_S * 0.6:
            starts.append(moment)
            sure.append(min(1.0, s))
    starts, sure = _climbing(starts, sure, loud, end_s)
    return _described(starts[:MAX_SECTIONS], sure[:MAX_SECTIONS], loud, bass, end_s)


def _climbing(
    starts: list[float], sure: list[float], loud: Doubles, end_s: float
) -> tuple[list[float], list[float]]:
    """A build-up begins too gradually to be a change of its own: before a jump, look for where the climb starts (a level
    part, then a line upwards that fits best)."""
    out, clear = [], []
    ends = [*starts[1:], end_s]
    for i, (start, end) in enumerate(zip(starts, ends, strict=True)):
        out.append(start)
        clear.append(sure[i])
        a, b = int(start * _PER_S), min(loud.size, int(end * _PER_S))
        part = loud[a : b - 1]
        if i == len(starts) - 1 or part.size < 24 or loud[b : b + 6].size < 3:
            continue
        if float(loud[b : b + 6].mean() - part[-8:].mean()) < 2:
            continue
        best, where = np.inf, 0
        for split in range(int(_SHORTEST_S * _PER_S), part.size - 10):
            head, tail = part[:split], part[split:]
            left = float(((head - head.mean()) ** 2).sum()) + _line(tail)[1]
            if left < best:
                best, where = left, split
        # two parts have to say it much better than one line through everything
        if where and _climbs(part[where:]) and best < 0.6 * _line(part)[1]:
            out.append(round(start + where / _PER_S, 3))
            clear.append(0.4)
    return out, clear


def _unit(values: Doubles) -> Doubles:
    length = np.linalg.norm(values, axis=1, keepdims=True)
    # what hardly differs from the song's mean says little: it isn't blown up to full length
    typical = max(1e-6, float(np.median(length)))
    return np.asarray(values / np.maximum(length, 0.5 * typical))


def _peaks(score: Doubles) -> list[tuple[int, float]]:
    """The clearest changes, at least :data:`_SHORTEST_S` apart, as (place, 0 to 1), in order of time."""
    least = max(0.2, float(score.mean() + 0.5 * score.std()))
    near = int(_SHORTEST_S * _PER_S)
    order = np.argsort(-score)
    kept: list[int] = []
    for p in order:
        if score[p] < least or len(kept) >= MAX_SECTIONS - 1:
            break
        if p < near // 2 or p > score.size - near // 2 or any(abs(int(p) - k) < near for k in kept):
            continue
        kept.append(int(p))
    return [(p, float(min(1.0, score[p]))) for p in sorted(kept)]


def _exact(bands: Floats, level: Doubles, frame: int) -> int:
    """Where within 2 seconds the sound changes most: the mean of the second after against the second before."""
    low, high = max(FPS, frame - 2 * FPS), min(bands.shape[0] - FPS, frame + 2 * FPS)
    if high <= low:
        return frame
    joined = np.concatenate([bands[low - FPS : high + FPS].astype(np.float64), level[low - FPS : high + FPS, None] / 40], axis=1)  # fmt: skip
    total = np.concatenate([np.zeros((1, joined.shape[1])), np.cumsum(joined, axis=0)])
    at = np.arange(FPS, FPS + high - low)
    change = np.abs(total[at + FPS] - 2 * total[at] + total[at - FPS]).sum(axis=1)
    return low + int(change.argmax())


def _snap(moment: float, beats: Doubles, onsets: Doubles) -> float:
    """On the beat or onset it surely is: a section begins with a note."""
    for times, most in ((beats, 0.3), (onsets, 0.2)):
        if times.size:
            nearest = float(times[int(np.abs(times - moment).argmin())])
            if abs(nearest - moment) <= most:
                return round(nearest, 3)
    return round(moment, 3)


def _described(starts: list[float], sure: list[float], loud: Doubles, bass: Doubles, end_s: float) -> list[Section]:  # fmt: skip
    ends = [*starts[1:], round(end_s, 3)]
    spans = [(int(a * _PER_S), max(int(a * _PER_S) + 1, min(loud.size, round(b * _PER_S)))) for a, b in zip(starts, ends, strict=True)]  # fmt: skip
    # without a second at both ends: a boundary lies somewhere in it, and a loud neighbor would fill a silence
    inner = [slice(a + 2, b - 2) if b - a > 6 else slice(a, b) for a, b in spans]
    levels = [float(10 * np.log10(np.mean(10 ** (loud[part] / 10)))) for part in inner]
    top = max(levels)
    out: list[Section] = []
    for i, ((a, b), at) in enumerate(zip(spans, levels, strict=True)):
        kind = "section"
        if i > 0 and _drops(loud, bass, a) and at >= top - 6:
            kind = "drop"
        elif _climbs(loud[a : max(a + 1, b - 1)]):
            kind = "rise"
        elif at <= top - 10 or at < SILENCE_DB + 5:
            kind = "quiet"
        energy = 2 ** ((at - top) / 10) if at > SILENCE_DB else 0.0
        out.append(Section(start=starts[i], end=ends[i], kind=kind, energy=round(float(energy), 3),
                           confidence=round(sure[i], 2)))  # fmt: skip
    return out


def _drops(loud: Doubles, bass: Doubles, at: int) -> bool:
    """A sudden jump in level and bass, against the 4 seconds before."""
    after, before = slice(at + 1, at + 7), slice(max(0, at - 9), max(1, at - 1))
    if loud[after].size < 3:
        return False
    louder = float(loud[after].mean() - loud[before].mean())
    deeper = float(bass[after].mean() - bass[before].mean())
    return louder >= 5 and deeper >= 8


def _line(level: Doubles) -> tuple[float, float]:
    """The straight line that fits best: how much it goes up from beginning to end, and what it leaves over (squared)."""
    x = np.linspace(-0.5, 0.5, level.size)
    y = level - level.mean()
    slope = float((x * y).sum() / (x * x).sum())
    return slope, float(((y - slope * x) ** 2).sum())


def _climbs(loud: Doubles) -> bool:
    """Louder from beginning to end, and evenly so."""
    if loud.size < 8:
        return False
    slope, left = _line(loud)
    return slope >= 6 and left <= 0.4 * float(((loud - loud.mean()) ** 2).sum())
