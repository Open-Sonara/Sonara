"""QA: the measurements of Sonara Quality's native-rate pass (§52.4), in numpy, fed with decoded float frames.

:class:`Measure` takes chunks of ``(frames, channels)`` float32 samples at the file's own sample rate (the pass in
:mod:`.decoding`) and keeps running totals, so a long file never sits in memory:

* sample peak, true peak (4x oversampling, BS.1770-4 style) and per-channel level;
* integrated loudness and loudness range (BS.1770 / EBU Tech 3342: K-weighting on 400 ms blocks at a 100 ms hop,
  reusing the feature analysis's gating helpers, but at the native rate);
* clipping (runs of three or more samples at full scale, overs above it), DC offset per channel;
* digital silence (leading, trailing and internal gaps);
* channel correlation and identical channels (mono stored as stereo);
* the effective bit depth of an integer source (the low bits a padded 24-bit file never uses), and the MD5 of the
  decoded samples at the header's bit depth (FLAC's STREAMINFO convention);
* an averaged spectrum and its summary (:func:`spectral_summary`): band energies, energy above 16/19/20/22 kHz and an
  estimate of where the content stops (and how sharply), which the authenticity assessment reads.

Everything here is a measurement or an estimate and says so; nothing decides what a file *is*.
"""

from __future__ import annotations

import hashlib
import itertools
import math
from typing import Any

import numpy as np

from sonara.services.analysis.features import integrated_loudness, k_weighting_power, loudness_range

CLIP_LEVEL = 1.0 - 2.0**-15  # 32767/32768: full scale for 16-bit and anything finer
CLIP_RUN = 3  # consecutive full-scale samples that count as clipping (one can be a legitimate peak)
SILENCE_LEVEL = 10 ** (-90 / 20)  # digital silence: a 10 ms frame whose peak stays below -90 dBFS
GAP_MIN_MS = 2000  # internal silence worth reporting
MAX_GAPS = 20
SPECTRUM_FLOOR_RMS = 10 ** (-70 / 20)  # frames quieter than this don't shape the averaged spectrum
BANDS = 128
ENERGY_MARKS = (16000, 19000, 20000, 22000)
TIMELINE_POINTS = 120
FULL_BAND_FLOOR_DB = -45.0  # the top bands this close to the body (1-6 kHz): content reaches the top


def _db(value: float, floor: float = -200.0) -> float:
    return round(20 * math.log10(value), 2) if value > 0 else floor


def _power_db(value: float, floor: float = -200.0) -> float:
    return round(10 * math.log10(value), 2) if value > 0 else floor


def _true_peak_filter(phases: int = 4, taps_per_phase: int = 12) -> list[np.ndarray]:
    """A windowed-sinc interpolation filter split into ``phases`` polyphase branches (each sums to 1)."""
    n = phases * taps_per_phase
    k = np.arange(n) - (n - 1) / 2
    h = np.sinc(k / phases) * np.kaiser(n, 5.0)
    branches = [h[p::phases] for p in range(phases)]
    return [b / b.sum() for b in branches]


_TP_BRANCHES = _true_peak_filter()
_TP_TAPS = len(_TP_BRANCHES[0])


def _fft_size(rate: int) -> int:
    """Spectral frame length: about 0.19 s, a power of two (8192 at 44.1/48 kHz, 32768 at 176.4/192 kHz)."""
    return int(2 ** math.ceil(math.log2(max(1024, rate * 0.18))))


def _channel_weights(channels: int) -> np.ndarray:
    """BS.1770 channel weights: 1.0 for front channels, 1.41 for surrounds, 0 for the LFE of a 5.1 layout."""
    if channels == 6:
        return np.array([1.0, 1.0, 1.0, 0.0, 1.41, 1.41])
    return np.ones(channels)


class Measure:
    """Running measurements of one decode (see the module docstring). ``integer_bits``: the header's bit depth when
    the source stores integer samples (lossless and PCM), for the effective bit depth; ``md5_bits``: the bit depth to
    hash decoded samples at (FLAC's audio MD5; None: no hash); ``spectrum``/``loudness`` turn those parts off for a
    verification that only decodes."""

    def __init__(self, rate: int, channels: int, *, integer_bits: int | None = None, md5_bits: int | None = None,
                 spectrum: bool = True, loudness: bool = True) -> None:  # fmt: skip
        self.rate, self.channels = int(rate), int(channels)
        self.frames = 0
        self._sum = np.zeros(channels)
        self._sq = np.zeros(channels)
        self._peak = np.zeros(channels)
        self._cross = 0.0  # sum of L*R (first two channels)
        self._diff_peak = 0.0  # largest |L-R|
        # clipping
        self._clip_run = np.zeros(channels, dtype=np.int64)
        self.clipped_samples = 0
        self.clip_runs = 0
        self.overs = 0
        # effective bit depth / audio MD5
        self.integer_bits = integer_bits if integer_bits and 0 < integer_bits <= 24 else None
        self._bits_or = 0
        self.md5_bits = md5_bits if md5_bits in (8, 16, 24) else None
        self._md5 = hashlib.md5(usedforsecurity=False) if self.md5_bits else None
        # silence (10 ms frames)
        self._sil_len = max(1, self.rate // 100)
        self._sil_pending = np.zeros(0, dtype=np.float32)
        self._sil_frames = 0
        self._leading: int | None = None  # silent frames before the first sound
        self._run = 0  # current silent run (frames)
        self._gaps: list[tuple[int, int]] = []
        self._silent_total = 0
        # loudness (100 ms hops, 400 ms blocks)
        self._loudness = loudness
        self._hop = max(1, self.rate // 10)
        self._lk_pending = np.zeros((0, channels), dtype=np.float32)
        self._recent: list[np.ndarray] = []
        self._block_powers: list[float] = []
        if loudness:
            n = self._hop * 4
            kw = k_weighting_power(n, self.rate)
            doubling = np.full(kw.size, 2.0)
            doubling[0] = 1.0
            if n % 2 == 0:
                doubling[-1] = 1.0
            self._kw = doubling * kw / float(n**2)
            self._cw = _channel_weights(channels)
        self._tp_tail = np.zeros((0, channels))
        self._true_peak = 0.0
        # spectrum (mono mix)
        self._spectrum = spectrum
        self._n_fft = _fft_size(self.rate)
        self._sp_pending = np.zeros(0, dtype=np.float32)
        self._power = np.zeros(self._n_fft // 2 + 1)
        self._sp_frames = 0
        self._window = np.hanning(self._n_fft)
        self._tail_rms = 0.0  # level of the last 50 ms seen

    # --- feeding --------------------------------------------------------------------------------------------------

    def feed(self, chunk: np.ndarray) -> None:
        if chunk.size == 0:
            return
        if chunk.ndim == 1:
            chunk = chunk.reshape(-1, self.channels)
        x = chunk.astype(np.float64)
        self.frames += x.shape[0]
        self._sum += x.sum(axis=0)
        self._sq += (x * x).sum(axis=0)
        absx = np.abs(x)
        self._peak = np.maximum(self._peak, absx.max(axis=0))
        if self.channels >= 2:
            self._cross += float((x[:, 0] * x[:, 1]).sum())
            self._diff_peak = max(self._diff_peak, float(np.abs(x[:, 0] - x[:, 1]).max()))
        self._clipping(absx)
        if self.integer_bits is not None:
            ints = np.round(x * 2.0**31).astype(np.int64)
            self._bits_or |= int(np.bitwise_or.reduce(ints.ravel()))
        if self._md5 is not None and self.md5_bits is not None:
            self._hash(x)
        self._silence(absx.max(axis=1))
        if self._loudness:
            self._loudness_feed(chunk)
            self._true_peak_feed(x)
        if self._spectrum:
            self._spectrum_feed(x.mean(axis=1))
        tail = x[-max(1, self.rate // 20) :]
        self._tail_rms = math.sqrt(float((tail * tail).mean()))

    def _clipping(self, absx: np.ndarray) -> None:
        mask = absx >= CLIP_LEVEL
        self.overs += int((absx > 1.0).sum())
        if not mask.any():
            self._clip_run[:] = 0
            return
        for ch in range(self.channels):
            m = mask[:, ch]
            if not m.any():
                if self._clip_run[ch] >= CLIP_RUN:
                    pass  # already counted when the run reached CLIP_RUN
                self._clip_run[ch] = 0
                continue
            # run starts/ends in this chunk, with the run carried from the previous chunk
            padded = np.concatenate(([False], m, [False]))
            edges = np.flatnonzero(padded[1:] != padded[:-1])
            starts, ends = edges[::2], edges[1::2]
            carry = int(self._clip_run[ch])
            for i, (s, e) in enumerate(zip(starts, ends, strict=True)):
                length = int(e - s)
                before = carry if (i == 0 and s == 0) else 0
                total = before + length
                if total >= CLIP_RUN:
                    if before >= CLIP_RUN:
                        self.clipped_samples += length  # the run was already counted
                    else:
                        self.clip_runs += 1
                        self.clipped_samples += total
                carry = total if e == m.size else 0
            self._clip_run[ch] = carry if ends.size and ends[-1] == m.size else 0

    def _hash(self, x: np.ndarray) -> None:
        bits = self.md5_bits
        assert bits is not None
        assert self._md5 is not None
        scale = 2.0 ** (bits - 1)
        ints = np.clip(np.round(x * scale), -scale, scale - 1).astype(np.int32)
        if bits == 16:
            data = ints.astype("<i2").tobytes()
        elif bits == 8:
            data = ints.astype("i1").tobytes()
        else:
            data = ints.astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
        self._md5.update(data)

    def _silence(self, level: np.ndarray) -> None:
        level = np.concatenate((self._sil_pending, level.astype(np.float32)))
        usable = level.size - level.size % self._sil_len
        self._sil_pending = level[usable:]
        if not usable:
            return
        frames = level[:usable].reshape(-1, self._sil_len).max(axis=1)
        for silent in frames < SILENCE_LEVEL:
            if silent:
                self._run += 1
                self._silent_total += 1
            else:
                if self._leading is None:
                    self._leading = self._run
                elif self._run * 10 >= GAP_MIN_MS and len(self._gaps) < MAX_GAPS:
                    end = self._sil_frames
                    self._gaps.append(((end - self._run) * 10, end * 10))
                self._run = 0
            self._sil_frames += 1

    def _loudness_feed(self, chunk: np.ndarray) -> None:
        self._lk_pending = np.concatenate((self._lk_pending, chunk), axis=0)
        while self._lk_pending.shape[0] >= self._hop:
            part = self._lk_pending[: self._hop]
            self._lk_pending = self._lk_pending[self._hop :]
            self._recent.append(part)
            if len(self._recent) > 4:
                self._recent.pop(0)
            if len(self._recent) == 4:
                block = np.concatenate(self._recent).astype(np.float64)
                spectrum = np.abs(np.fft.rfft(block, axis=0)) ** 2
                per_channel = (spectrum * self._kw[:, None]).sum(axis=0)
                self._block_powers.append(float((per_channel * self._cw).sum()))

    def _true_peak_feed(self, x: np.ndarray) -> None:
        data = np.concatenate((self._tp_tail, x), axis=0)
        if data.shape[0] >= _TP_TAPS:
            for ch in range(self.channels):
                column = data[:, ch]
                for branch in _TP_BRANCHES:
                    value = np.abs(np.convolve(column, branch, mode="valid")).max(initial=0.0)
                    if value > self._true_peak:
                        self._true_peak = float(value)
        self._tp_tail = data[-(_TP_TAPS - 1) :]

    def _spectrum_feed(self, mono: np.ndarray) -> None:
        data = np.concatenate((self._sp_pending, mono.astype(np.float32)))
        n = self._n_fft
        count = data.size // n
        self._sp_pending = data[count * n :]
        if not count:
            return
        frames = data[: count * n].reshape(count, n).astype(np.float64)
        rms = np.sqrt((frames * frames).mean(axis=1))
        frames = frames[rms >= SPECTRUM_FLOOR_RMS]
        if frames.shape[0] == 0:
            return
        spectra = np.abs(np.fft.rfft(frames * self._window, axis=1)) ** 2
        self._power += spectra.sum(axis=0)
        self._sp_frames += frames.shape[0]

    # --- results --------------------------------------------------------------------------------------------------

    @property
    def md5(self) -> str | None:
        return self._md5.hexdigest() if self._md5 is not None else None

    @property
    def effective_bit_depth(self) -> int | None:
        """Bits an integer source actually uses (16 for a 24-bit file padded with zero low bits); None when not
        known (silence, a lossy or float source)."""
        if self.integer_bits is None or self._bits_or == 0:
            return None
        value = self._bits_or & -self._bits_or  # lowest set bit
        trailing = value.bit_length() - 1
        return max(1, min(self.integer_bits, 32 - trailing))

    def _finish_silence(self) -> dict[str, Any]:
        if self._sil_pending.size:
            silent = bool(self._sil_pending.max() < SILENCE_LEVEL)
            if silent:
                self._run += 1
                self._silent_total += 1
            elif self._leading is None:
                self._leading = self._run
                self._run = 0
            else:
                self._run = 0
            self._sil_frames += 1
            self._sil_pending = np.zeros(0, dtype=np.float32)
        if self._leading is None:  # nothing but silence
            return {"leading_ms": self._sil_frames * 10, "trailing_ms": 0, "gaps": [], "total_ms": self._sil_frames * 10,
                    "all_silent": True}  # fmt: skip
        return {"leading_ms": self._leading * 10, "trailing_ms": self._run * 10,
                "gaps": [{"start_ms": s, "end_ms": e} for s, e in self._gaps], "total_ms": self._silent_total * 10,
                "all_silent": False}  # fmt: skip

    def _timeline(self) -> list[float | None]:
        """Short-term loudness (3 s windows) at up to :data:`TIMELINE_POINTS` evenly spaced points."""
        powers = np.array(self._block_powers)
        if powers.size < 27:
            return []
        window = 27
        starts = np.linspace(
            0, powers.size - window, num=min(TIMELINE_POINTS, powers.size - window + 1)
        ).astype(int)
        out: list[float | None] = []
        for s in starts:
            value = float(powers[s : s + window].mean())
            out.append(round(-0.691 + 10 * math.log10(value), 1) if value > 1e-20 else None)
        return out

    def finish(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """(``measured``, ``spectral``) as ``audio_analysis_results`` stores them (``facts.MEASURED_KEYS`` /
        ``SPECTRAL_KEYS`` plus a few extras the diagnostics and the web app read)."""
        n = max(1, self.frames)
        rms = np.sqrt(self._sq / n)
        silence = self._finish_silence()
        measured: dict[str, Any] = {
            "samples": self.frames,
            "duration_ms": round(self.frames * 1000 / self.rate) if self.rate else None,
            "sample_rate_hz": self.rate,
            "channels": self.channels,
            "sample_peak_dbfs": _db(float(self._peak.max(initial=0.0))) if self.frames else None,
            "channel_peak_dbfs": [_db(float(v)) for v in self._peak],
            "channel_rms_dbfs": [_db(float(v)) for v in rms],
            "dc_offset": [round(float(v), 6) for v in self._sum / n],
            "clipped_samples": self.clipped_samples,
            "clip_runs": self.clip_runs,
            "overs": self.overs,
            "silence": silence,
            "tail_rms_dbfs": _db(self._tail_rms),
            "effective_bit_depth": self.effective_bit_depth,
        }
        peak = float(self._peak.max(initial=0.0))
        mean_rms = math.sqrt(float(self._sq.sum() / (n * self.channels))) if self.frames else 0.0
        if peak > 0 and mean_rms > 0:
            measured["crest_factor_db"] = round(20 * math.log10(peak / mean_rms), 2)
        if self.channels >= 2:
            denom = math.sqrt(float(self._sq[0] * self._sq[1]))
            correlation = self._cross / denom if denom > 0 else None
            measured["channel_correlation"] = round(correlation, 5) if correlation is not None else None
            identical = self.frames > 0 and self._diff_peak == 0.0 and float(self._peak[0]) > 0
            measured["mono_in_stereo"] = bool(
                identical or (correlation is not None and correlation > 0.99995)
            )
            measured["channels_identical"] = bool(identical)
        if self._loudness:
            powers = np.array(self._block_powers)
            measured["integrated_lufs"] = integrated_loudness(powers)
            measured["loudness_range_lu"] = loudness_range(powers)
            measured["true_peak_dbtp"] = _db(self._true_peak) if self._true_peak > 0 else None
            measured["loudness_timeline"] = self._timeline()
        spectral = spectral_summary(self._power / max(1, self._sp_frames), self.rate, self._n_fft,
                                    frames=self._sp_frames) if self._spectrum else {}  # fmt: skip
        return measured, spectral


def _band_levels(power: np.ndarray, rate: int, n_fft: int, width_hz: float) -> tuple[np.ndarray, np.ndarray]:
    """(centre frequencies, levels in dB) of equal-width bands of an averaged power spectrum."""
    bin_hz = rate / n_fft
    per = max(1, round(width_hz / bin_hz))
    usable = (power.size - 1) // per * per
    bands = power[1 : 1 + usable].reshape(-1, per).mean(axis=1)
    centres = (np.arange(bands.size) * per + per / 2 + 1) * bin_hz
    return centres, 10 * np.log10(np.maximum(bands, 1e-30))


def detect_cutoff(power: np.ndarray, rate: int, n_fft: int) -> dict[str, Any] | None:
    """Where the content of an averaged spectrum stops, and how. Returns ``{cutoff_hz, drop_db, sharpness,
    floor_db, reference_db, gap_db, confidence, shape}`` or None when there's too little to judge (silence, a very
    low sample rate). ``shape`` is "full_band" (content reaches the top), "sharp" (a steep shelf: a lowpass filter, as
    lossy encoders and some masterings apply) or "gradual" (a slow roll-off into noise, typical of older recordings).
    Levels are relative to the spectrum's reference (the median level between 1 and 6 kHz). An estimate."""
    nyquist = rate / 2
    if nyquist < 8000 or not np.any(power > 0):
        return None
    centres, levels = _band_levels(power, rate, n_fft, 100.0)
    body = levels[(centres >= 1000) & (centres <= 6000)]
    if body.size == 0:
        return None
    reference = float(np.median(body))
    rel = levels - reference
    top = centres >= nyquist * 0.97
    floor = float(np.percentile(rel[top], 50)) if top.any() else float(rel[-1])
    if reference <= -150 or float(np.max(rel)) - floor < 20:
        return None  # no usable content above the noise floor
    if floor > FULL_BAND_FLOOR_DB:
        # the top of the spectrum still holds content (noise-like or not) within reach of the body: nothing stops
        return {"cutoff_hz": int(round(float(centres[-1]) / 10) * 10), "drop_db": 0.0, "sharpness": 0.0,
                "floor_db": round(floor, 1), "reference_db": round(reference, 1), "gap_db": 0.0, "confidence": 0.8,
                "shape": "full_band", "nyquist_hz": int(nyquist)}  # fmt: skip
    threshold = max(floor + 10.0, -75.0)
    above = np.flatnonzero(rel > threshold)
    if above.size == 0:
        return None
    last = int(above[-1])
    cutoff = float(centres[last])
    # steepness: level just below the cutoff against just above it (within 1 kHz)
    below = rel[(centres >= cutoff - 1000) & (centres <= cutoff - 200)]
    after = rel[(centres > cutoff + 100) & (centres <= cutoff + 700)]
    drop = float(np.mean(below) - np.mean(after)) if below.size and after.size else 0.0
    gap = float(np.mean(below) - floor) if below.size else 0.0
    sharpness = float(np.clip((drop - 15.0) / 30.0, 0.0, 1.0))
    if cutoff >= nyquist * 0.95:
        shape = "full_band"
        confidence = 0.8
    elif sharpness >= 0.5:
        shape = "sharp"
        confidence = round(0.6 + 0.35 * sharpness, 2)
    else:
        shape = "gradual"
        confidence = round(0.35 + 0.3 * sharpness, 2)
    return {"cutoff_hz": int(round(cutoff / 10) * 10), "drop_db": round(drop, 1), "sharpness": round(sharpness, 2),
            "floor_db": round(floor, 1), "reference_db": round(reference, 1), "gap_db": round(gap, 1),
            "confidence": confidence, "shape": shape, "nyquist_hz": int(nyquist)}  # fmt: skip


def describe_spectrum(cutoff: dict[str, Any] | None, rate: int) -> str:
    """The plain-text summary of a spectrum (so a spectrogram is never colour-only)."""
    nyquist = rate / 2
    if cutoff is None:
        return "Not enough audible content to describe the frequency range."
    khz = cutoff["cutoff_hz"] / 1000
    if cutoff["shape"] == "full_band":
        return f"Content reaches about {khz:.1f} kHz, close to the top of what {rate / 1000:g} kHz audio can hold."
    if cutoff["shape"] == "sharp":
        return (f"Content stops sharply at about {khz:.1f} kHz (a drop of {cutoff['drop_db']:.0f} dB within 1 kHz); "
                f"above it, up to {nyquist / 1000:.1f} kHz, there is little more than the noise floor. A lowpass like "
                "this is typical of lossy encoders, but filtering and mastering can cause it too.")  # fmt: skip
    return (f"Content fades out gradually towards about {khz:.1f} kHz, then noise up to {nyquist / 1000:.1f} kHz. A "
            "gradual roll-off like this is common in older recordings and isn't a sign of lossy encoding by "
            "itself.")  # fmt: skip


def spectral_summary(
    power: np.ndarray, rate: int, n_fft: int, *, frames: int | None = None
) -> dict[str, Any]:
    """The compact spectral summary stored in ``audio_analysis_results.spectral`` (well under 2 KB): ``bands``
    (:data:`BANDS` levels in dB relative to the loudest band), ``band_hz``, ``energy_above`` (dB of the energy above
    16/19/20/22 kHz relative to the total, for marks below the Nyquist frequency), ``cutoff_hz`` and
    ``cutoff_confidence`` (:func:`detect_cutoff`) and ``summary`` (``{text, shape, cutoff_hz, drop_db,
    nyquist_hz}``)."""
    nyquist = rate / 2
    out: dict[str, Any] = {"nyquist_hz": int(nyquist), "frames": frames}
    if power.size < 2 or not np.any(power > 0):
        out["summary"] = {"text": describe_spectrum(None, rate), "shape": None, "cutoff_hz": None}
        return out
    band_hz = nyquist / BANDS
    edges = np.linspace(0, power.size - 1, BANDS + 1).astype(int)
    levels = []
    for a, b in itertools.pairwise(edges):
        segment = power[a : max(a + 1, b)]
        levels.append(float(segment.mean()))
    db = 10 * np.log10(np.maximum(np.array(levels), 1e-30))
    db -= db.max()
    out["bands"] = [round(float(v), 1) if v > -150 else -150.0 for v in db]
    out["band_hz"] = round(band_hz, 2)
    freqs = np.fft.rfftfreq(n_fft, 1 / rate)
    total = float(power[1:].sum())
    marks: dict[str, float] = {}
    for mark in ENERGY_MARKS:
        if mark < nyquist and total > 0:
            share = float(power[freqs > mark].sum()) / total
            marks[str(mark)] = round(10 * math.log10(share), 1) if share > 0 else -150.0
    out["energy_above"] = marks
    cutoff = detect_cutoff(power, rate, n_fft)
    out["cutoff_hz"] = cutoff["cutoff_hz"] if cutoff else None
    out["cutoff_confidence"] = cutoff["confidence"] if cutoff else None
    out["cutoff"] = cutoff
    out["summary"] = {"text": describe_spectrum(cutoff, rate), "shape": cutoff["shape"] if cutoff else None,
                      "cutoff_hz": cutoff["cutoff_hz"] if cutoff else None,
                      "drop_db": cutoff["drop_db"] if cutoff else None, "nyquist_hz": int(nyquist)}  # fmt: skip
    return out


__all__ = ["BANDS", "CLIP_LEVEL", "Measure", "describe_spectrum", "detect_cutoff", "spectral_summary"]
