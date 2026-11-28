"""Signal analysis of decoded PCM with numpy only.

* Integrated loudness and loudness range follow ITU-R BS.1770 / EBU Tech 3341-3342: K-weighting is applied in
  the frequency domain to 400 ms blocks (75 % overlap), which yields the same mean-square power as filtering,
  then absolute (-70 LUFS) and relative gates.
* Tempo comes from the autocorrelation of a spectral-flux onset envelope with a prior around 120 BPM.
* Key comes from a chromagram correlated with the Krumhansl-Kessler major/minor profiles.
* Energy and danceability are *estimates* derived from loudness, onset density, brightness and beat
  regularity; they are labelled as such everywhere.

Instrumentalness, vocal presence, acousticness and embeddings need machine-learning models that are not
part of this build; they are left empty rather than guessed.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import asdict, dataclass

import numpy as np

ANALYZER_VERSION = 2  # 2: waveform bars
WAVEFORM_BARS = 160
RATE = 44100
LOW_RATE = 11025  # tempo/key work on a 4x decimated mono signal
SILENCE_DB = -60.0
_PITCHES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
# Camelot wheel codes (mixing-friendly key notation), indexed by pitch class.
_CAMELOT_MAJOR = ("8B", "3B", "10B", "5B", "12B", "7B", "2B", "9B", "4B", "11B", "6B", "1B")
_CAMELOT_MINOR = ("5A", "12A", "7A", "2A", "9A", "4A", "11A", "6A", "1A", "8A", "3A", "10A")


@dataclass(slots=True)
class Features:
    duration_ms: int
    loudness_lufs: float | None
    loudness_range_lu: float | None
    peak_dbfs: float | None
    bpm: float | None
    bpm_confidence: float | None
    key: str | None
    mode: str | None
    camelot: str | None
    key_confidence: float | None
    energy: float | None
    danceability: float | None
    onset_rate: float | None
    brightness_hz: float | None
    leading_silence_ms: int
    trailing_silence_ms: int
    waveform: bytes | None = None  # WAVEFORM_BARS loudness bars, 0-255, for a waveform progress bar

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _biquad_power(b: tuple[float, float, float], a: tuple[float, float, float], w: np.ndarray) -> np.ndarray:
    z1, z2 = np.exp(-1j * w), np.exp(-2j * w)
    num = b[0] + b[1] * z1 + b[2] * z2
    den = a[0] + a[1] * z1 + a[2] * z2
    return np.asarray(np.abs(num / den) ** 2, dtype=np.float64)


def k_weighting_power(n: int, rate: int) -> np.ndarray:
    """|H(f)|^2 of the BS.1770 K-weighting filter at the rfft bins of an n-sample block."""
    w = 2 * np.pi * np.fft.rfftfreq(n, d=1.0 / rate) / rate
    # Stage 1: high shelf (+4 dB above ~1.7 kHz); stage 2: RLB high-pass (~38 Hz). Coefficients derived for
    # any sample rate (they reproduce the published 48 kHz values).
    f0, gain, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k = math.tan(math.pi * f0 / rate)
    vh, vb = 10 ** (gain / 20), (10 ** (gain / 20)) ** 0.4996667741545416
    a0 = 1 + k / q + k * k
    shelf = _biquad_power(
        ((vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0),
        (1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0),
        w,
    )
    f0, q = 38.13547087602444, 0.5003270373238773
    k = math.tan(math.pi * f0 / rate)
    a0 = 1 + k / q + k * k
    highpass = _biquad_power((1.0, -2.0, 1.0), (1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0), w)
    weights: np.ndarray = shelf * highpass
    return weights


def _loudness(z: float) -> float:
    return -0.691 + 10 * math.log10(z) if z > 0 else -math.inf


def integrated_loudness(block_powers: np.ndarray) -> float | None:
    if block_powers.size == 0:
        return None
    levels = -0.691 + 10 * np.log10(np.maximum(block_powers, 1e-20))
    absolute = block_powers[levels > -70.0]
    if absolute.size == 0:
        return None
    relative_gate = _loudness(float(absolute.mean())) - 10.0
    gated = block_powers[(levels > -70.0) & (levels > relative_gate)]
    return round(_loudness(float(gated.mean())), 2) if gated.size else None


def loudness_range(block_powers: np.ndarray) -> float | None:
    """EBU Tech 3342 LRA from 3 s short-term windows (1 s hop) built from the 400 ms blocks."""
    window, hop = 27, 10  # 27 blocks at 100 ms hop span 3.0 s
    if block_powers.size < window:
        return None
    short = np.array(
        [block_powers[i : i + window].mean() for i in range(0, block_powers.size - window + 1, hop)]
    )
    levels = -0.691 + 10 * np.log10(np.maximum(short, 1e-20))
    absolute = short[levels > -70.0]
    if absolute.size == 0:
        return None
    gate = _loudness(float(absolute.mean())) - 20.0
    kept = levels[(levels > -70.0) & (levels > gate)]
    if kept.size < 2:
        return 0.0
    return round(float(np.percentile(kept, 95) - np.percentile(kept, 10)), 2)


def _frames(x: np.ndarray, n_fft: int, hop: int) -> int:
    return 0 if x.size < n_fft else 1 + (x.size - n_fft) // hop


def _stft_magnitudes(x: np.ndarray, n_fft: int, hop: int, batch: int = 1024):  # type: ignore[no-untyped-def]
    """Yield magnitude spectra in batches of frames (keeps memory bounded on long tracks)."""
    total = _frames(x, n_fft, hop)
    window = np.hanning(n_fft).astype(np.float32)
    view = np.lib.stride_tricks.sliding_window_view(x, n_fft)[::hop]
    for start in range(0, total, batch):
        frames = view[start : start + batch] * window
        yield np.abs(np.fft.rfft(frames, axis=1)).astype(np.float32)


def onset_envelope(x: np.ndarray, rate: int = LOW_RATE) -> tuple[np.ndarray, float, float]:
    """Spectral-flux onset strength, its frame rate, and the mean spectral centroid (Hz)."""
    n_fft, hop = 1024, 256
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / rate)
    flux: list[np.ndarray] = []
    previous: np.ndarray | None = None
    centroid_num = centroid_den = 0.0
    for mags in _stft_magnitudes(x, n_fft, hop):
        log = np.log1p(100.0 * mags)
        stacked = log if previous is None else np.vstack([previous[None, :], log])
        diff = np.maximum(np.diff(stacked, axis=0), 0.0).sum(axis=1)
        flux.append(diff if previous is not None else np.concatenate([[0.0], diff]))
        previous = log[-1]
        centroid_num += float((mags * freqs).sum())
        centroid_den += float(mags.sum())
    env = np.concatenate(flux) if flux else np.zeros(0)
    return env.astype(np.float64), rate / hop, (centroid_num / centroid_den if centroid_den else 0.0)


def estimate_tempo(env: np.ndarray, fps: float) -> tuple[float | None, float | None]:
    """BPM and beat regularity (normalized autocorrelation at the beat period, 0-1)."""
    if env.size < fps * 8:  # need a few seconds
        return None, None
    smooth = np.convolve(env, np.ones(int(fps)) / int(fps), mode="same")
    novelty = np.maximum(env - smooth, 0.0)
    if not novelty.any():
        return None, None
    novelty -= novelty.mean()
    n = 1 << int(np.ceil(np.log2(novelty.size * 2)))
    spectrum = np.fft.rfft(novelty, n)
    acf = np.fft.irfft(spectrum * np.conj(spectrum))[: novelty.size]
    if acf[0] <= 0:
        return None, None
    acf /= acf[0]
    min_lag, max_lag = int(fps * 60 / 220), int(fps * 60 / 50)
    lags = np.arange(min_lag, min(max_lag, acf.size - 1) + 1)
    if lags.size == 0:
        return None, None
    bpms = 60.0 * fps / lags
    prior = np.exp(-0.5 * (np.log2(bpms / 120.0) / 1.0) ** 2)
    scores = acf[lags] * prior
    best = int(np.argmax(scores))
    lag = float(lags[best])
    if 0 < best < lags.size - 1:  # parabolic interpolation for sub-frame accuracy
        y0, y1, y2 = acf[lags[best] - 1], acf[lags[best]], acf[lags[best] + 1]
        denom = y0 - 2 * y1 + y2
        if denom != 0:
            lag += 0.5 * (y0 - y2) / denom
    return round(60.0 * fps / lag, 1), round(float(np.clip(acf[lags[best]], 0.0, 1.0)), 3)


def estimate_key(
    x: np.ndarray, rate: int = LOW_RATE
) -> tuple[str | None, str | None, str | None, float | None]:
    n_fft, hop = 4096, 2048
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / rate)
    band = (freqs >= 55.0) & (freqs <= 2000.0)
    pitch_class = (np.round(12 * np.log2(freqs[band] / 440.0)).astype(int) + 9) % 12
    chroma = np.zeros(12)
    for mags in _stft_magnitudes(x, n_fft, hop, batch=256):
        energy = np.sqrt(mags[:, band]).sum(axis=0)
        chroma += np.bincount(pitch_class, weights=energy, minlength=12)
    if chroma.sum() <= 0:
        return None, None, None, None
    scores = []
    for tonic in range(12):
        for mode, profile in (("major", _MAJOR), ("minor", _MINOR)):
            scores.append((float(np.corrcoef(chroma, np.roll(profile, tonic))[0, 1]), tonic, mode))
    scores.sort(reverse=True)
    best, tonic, mode = scores[0]
    runner_up = next(s for s in scores[1:] if (s[1], s[2]) != (tonic, mode))[0]
    confidence = 0.5 * float(np.clip(best, 0, 1)) + 0.5 * float(np.clip((best - runner_up) / 0.15, 0, 1))
    camelot = (_CAMELOT_MAJOR if mode == "major" else _CAMELOT_MINOR)[tonic]
    return _PITCHES[tonic], mode, camelot, round(confidence, 3)


def _onset_rate(env: np.ndarray, fps: float) -> float:
    if env.size < 3:
        return 0.0
    threshold = env.mean() + env.std()
    peaks = (env[1:-1] > env[:-2]) & (env[1:-1] >= env[2:]) & (env[1:-1] > threshold)
    return float(peaks.sum()) / (env.size / fps)


def waveform(chunk_db: list[float], bars: int = WAVEFORM_BARS) -> bytes | None:
    """The loudest 100 ms in each of ``bars`` equal stretches of the track, scaled so the loudest bar is 255.
    Square-root scaled so quiet passages still show. None when there's nothing to draw."""
    if len(chunk_db) < bars:
        return None
    levels = np.power(10.0, np.array(chunk_db, dtype=np.float64) / 20.0)
    peaks = np.array([part.max() for part in np.array_split(levels, bars)])
    top = float(peaks.max())
    if top <= 1e-6:
        return None
    return bytes(np.clip(np.sqrt(peaks / top) * 255.0, 0, 255).round().astype(np.uint8).tolist())


class Analyzer:
    """Streaming analysis of interleaved 16-bit PCM (1 or 2 channels) at 44.1 kHz."""

    def __init__(self, channels: int = 2, rate: int = RATE) -> None:
        if channels not in (1, 2):
            raise ValueError("1 or 2 channels")
        self.channels, self.rate = channels, rate
        self.hop = rate // 10
        self._kw = k_weighting_power(self.hop * 4, rate)
        doubling = np.full(self._kw.size, 2.0)
        doubling[0] = 1.0
        if (self.hop * 4) % 2 == 0:
            doubling[-1] = 1.0
        self._weights = doubling * self._kw / float((self.hop * 4) ** 2)
        self._pending = np.zeros((0, channels), dtype=np.float32)
        self._recent: deque[np.ndarray] = deque(maxlen=4)
        self._block_powers: list[float] = []
        self._chunk_db: list[float] = []
        self._low: list[np.ndarray] = []
        self._peak = 0.0
        self.samples = 0

    def feed(self, data: bytes) -> None:
        if not data:
            return
        usable = len(data) - len(data) % (2 * self.channels)
        samples = np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0
        self._pending = np.vstack([self._pending, samples.reshape(-1, self.channels)])
        while self._pending.shape[0] >= self.hop:
            self._chunk(self._pending[: self.hop])
            self._pending = self._pending[self.hop :]

    def _chunk(self, chunk: np.ndarray) -> None:
        self.samples += chunk.shape[0]
        self._peak = max(self._peak, float(np.abs(chunk).max()))
        mono = chunk.mean(axis=1)
        rms = math.sqrt(float(np.mean(mono.astype(np.float64) ** 2)))
        self._chunk_db.append(20 * math.log10(rms) if rms > 0 else -200.0)
        self._low.append(mono[: mono.size // 4 * 4].reshape(-1, 4).mean(axis=1))
        self._recent.append(chunk)
        if len(self._recent) == 4:
            block = np.concatenate(self._recent).astype(np.float64)
            spectrum = np.abs(np.fft.rfft(block, axis=0)) ** 2
            self._block_powers.append(float((spectrum * self._weights[:, None]).sum()))

    def finish(self) -> Features:
        if self._pending.shape[0]:
            self.samples += self._pending.shape[0]
            self._peak = max(self._peak, float(np.abs(self._pending).max()))
        duration_ms = int(self.samples * 1000 / self.rate)
        powers = np.array(self._block_powers)
        loudness = integrated_loudness(powers)
        silent = [db < SILENCE_DB for db in self._chunk_db]
        leading = next((i for i, s in enumerate(silent) if not s), len(silent))
        trailing = next((i for i, s in enumerate(reversed(silent)) if not s), len(silent))
        low = np.concatenate(self._low).astype(np.float32) if self._low else np.zeros(0, dtype=np.float32)
        bpm = regularity = None
        key = mode = camelot = None
        key_conf = onset_rate = brightness = energy = dance = None
        if low.size >= LOW_RATE * 5 and loudness is not None:
            env, fps, brightness = onset_envelope(low)
            bpm, regularity = estimate_tempo(env, fps)
            key, mode, camelot, key_conf = estimate_key(low)
            onset_rate = round(_onset_rate(env, fps), 3)
            loud_part = float(np.clip((loudness + 30.0) / 25.0, 0, 1))
            energy = round(0.5 * loud_part + 0.3 * float(np.clip(onset_rate / 6.0, 0, 1))
                           + 0.2 * float(np.clip(brightness / 3500.0, 0, 1)), 3)  # fmt: skip
            if bpm is not None and regularity is not None:
                tempo_fit = math.exp(-0.5 * ((bpm - 120.0) / 30.0) ** 2)
                dance = round(float(np.clip(0.6 * min(1.0, regularity / 0.5) + 0.4 * tempo_fit, 0, 1)), 3)
            brightness = round(brightness, 1)
        return Features(
            duration_ms=duration_ms,
            loudness_lufs=loudness,
            loudness_range_lu=loudness_range(powers),
            peak_dbfs=round(20 * math.log10(self._peak), 2) if self._peak > 0 else None,
            bpm=bpm,
            bpm_confidence=regularity,
            key=key,
            mode=mode,
            camelot=camelot,
            key_confidence=key_conf,
            energy=energy,
            danceability=dance,
            onset_rate=onset_rate,
            brightness_hz=brightness,
            leading_silence_ms=leading * 100,
            trailing_silence_ms=trailing * 100 if leading < len(silent) else 0,
            waveform=waveform(self._chunk_db),
        )
