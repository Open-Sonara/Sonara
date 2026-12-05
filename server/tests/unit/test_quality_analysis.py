"""Sonara Quality (Phase 36), QA without a database: the measures of the native-rate pass, FFmpeg stderr parsing,
spectral cutoffs, the authenticity heuristics and their false positives, diagnostics, header probing (wrong
extensions, unsupported formats), integrity levels on truncated and corrupted files, outages that are never
corruption, spectrogram rendering and the runner's window. Tests that need FFmpeg skip without it; the signal tests
always run (numpy only)."""

from __future__ import annotations

import errno
import hashlib
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import mutagen
import numpy as np
import pytest

from sonara.services.library import tags
from sonara.services.quality import (
    analysis,
    authenticity,
    decoding,
    diagnostics,
    integrity,
    probe,
    spectrogram,
)
from sonara.services.quality.measure import Measure
from sonara.services.quality.types import AnalysisOutcome
from tests.audio import (
    clipped,
    lowpassed,
    make_flac,
    make_mp3,
    make_wav,
    mono_in_stereo,
    music_like,
    padded_16_to_24,
    truncate_file,
    upsampled,
    with_dc_offset,
    with_silence,
    write_pcm,
)

RATE = 44100
needs_ffmpeg = pytest.mark.skipif(not decoding.available(), reason="FFmpeg/FFprobe are not installed")


def _measure(signal: np.ndarray, rate: int = RATE, **kw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    frames = signal if signal.ndim == 2 else signal[:, None]
    m = Measure(rate, frames.shape[1], **kw)
    for start in range(0, frames.shape[0], 32768):
        m.feed(frames[start : start + 32768].astype(np.float32))
    return m.finish()


def _stereo(seconds: float = 20, rate: int = RATE) -> np.ndarray:
    return np.stack([music_like(1, seconds, rate), music_like(2, seconds, rate)], axis=1) * 0.7


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args], check=True,  # noqa: S603, S607
                   timeout=120)  # fmt: skip


def _fingerprint(path: Path) -> tuple[str, int, float]:
    st = path.stat()
    return hashlib.sha256(path.read_bytes()).hexdigest(), st.st_size, st.st_mtime


# --- FFmpeg's stderr (captured output, no FFmpeg needed) -----------------------------------------------------------

TRUNCATED_FLAC_STDERR = """\
[flac @ 0x55d0c84f1a40] invalid residual
[flac @ 0x55d0c84f1a40] decode_frame() failed
[aist#0:0/flac @ 0x55d0c84f3b00] [dec:flac @ 0x55d0c84f2c80] Decoding error: Invalid data found when processing input
    Last message repeated 2 times

"""
FFMPEG4_STDERR = """\
[mp3float @ 0x7f] Header missing
[mp3float @ 0x7f] Error while decoding stream #0:0: Invalid data found when processing input
"""


def test_stderr_frame_errors_count_even_with_exit_zero() -> None:
    count, messages = decoding.count_errors(TRUNCATED_FLAC_STDERR, path="/music/a.flac")
    assert count == 5  # three lines, the last repeated twice more
    assert messages[0] == "invalid residual" and "decode_frame() failed" in messages
    assert all("0x55" not in m and "@" not in m for m in messages)
    assert decoding.count_errors(FFMPEG4_STDERR)[0] == 2
    assert decoding.count_errors("\n\n")[0] == 0


def test_stderr_messages_never_carry_the_path() -> None:
    line = "[error] /srv/music/Private Folder/a.flac: Invalid data found when processing input"
    assert "/srv/music" not in decoding.clean_message(line, "/srv/music/Private Folder/a.flac")
    assert "the file" in decoding.clean_message(line, "/srv/music/Private Folder/a.flac")


# --- the measures (numpy only) -------------------------------------------------------------------------------------


def test_peaks_loudness_and_duration_of_a_known_sine() -> None:
    t = np.arange(RATE * 10) / RATE
    sine = 0.1 * np.sin(2 * np.pi * 997 * t)  # -20 dBFS peak, mono
    measured, _ = _measure(sine)
    assert measured["samples"] == RATE * 10 and measured["duration_ms"] == 10_000
    assert measured["sample_peak_dbfs"] == pytest.approx(-20.0, abs=0.05)
    assert measured["true_peak_dbtp"] == pytest.approx(-20.0, abs=0.3)
    # BS.1770: -0.691 + 10 log10(0.005) plus the K-weighting's +0.69 dB at 1 kHz (EBU Tech 3341's -23 LUFS case)
    assert measured["integrated_lufs"] == pytest.approx(-23.0, abs=0.2)
    assert measured["clipped_samples"] == 0 and measured["clip_runs"] == 0


def test_clipping_dc_offset_and_channel_traits_are_measured() -> None:
    clean, _ = _measure(_stereo())
    assert clean["clip_runs"] == 0 and not clean["mono_in_stereo"]
    hot, _ = _measure(clipped(_stereo(), gain=4.0))
    assert hot["clip_runs"] > 20 and hot["clipped_samples"] > hot["clip_runs"]
    shifted, _ = _measure(with_dc_offset(_stereo(), 0.1))
    assert max(abs(v) for v in shifted["dc_offset"]) == pytest.approx(0.1, abs=0.02)
    mono, _ = _measure(mono_in_stereo(music_like(3, 20)))
    assert mono["mono_in_stereo"] and mono["channel_correlation"] == pytest.approx(1.0, abs=1e-3)
    inverted, _ = _measure(mono_in_stereo(music_like(3, 20), inverted=True))
    assert inverted["channel_correlation"] == pytest.approx(-1.0, abs=1e-3)


def test_silence_inside_and_at_the_edges() -> None:
    signal = with_silence(_stereo(40), [(0, 3), (15, 5)])
    measured, _ = _measure(signal)
    silence = measured["silence"]
    assert silence["leading_ms"] == pytest.approx(3000, abs=50)
    assert any(abs(g["start_ms"] - 15000) < 50 and abs(g["end_ms"] - 20000) < 50 for g in silence["gaps"])
    assert not silence["all_silent"]
    nothing, _ = _measure(np.zeros((RATE * 5, 2)))
    assert nothing["silence"]["all_silent"]


def test_effective_bit_depth_and_the_flac_md5() -> None:
    signal = _stereo(5)
    sixteen = (
        np.round(signal * 32767) / 32768
    )  # 16-bit values, as FFmpeg hands a 24-bit file's padded samples over
    measured, _ = _measure(sixteen, integer_bits=24)
    assert measured["effective_bit_depth"] == 16
    real, _ = _measure(signal, integer_bits=24)
    assert real["effective_bit_depth"] == 24
    ints = np.round(sixteen * 32768).astype("<i2")
    m = Measure(RATE, 2, md5_bits=16)
    m.feed((ints / 32768.0).astype(np.float32))
    m.finish()
    assert m.md5 == hashlib.md5(ints.tobytes()).hexdigest()  # noqa: S324 - FLAC's own checksum


def _spectrum(signal: np.ndarray, rate: int = RATE) -> tuple[dict[str, Any], dict[str, Any]]:
    return _measure(signal, rate)


def test_spectral_cutoffs_sharp_full_band_and_gradual() -> None:
    _, genuine = _spectrum(_stereo())
    assert genuine["cutoff"]["shape"] == "full_band"
    _, shelf = _spectrum(lowpassed(_stereo(), 16000))
    assert shelf["cutoff"]["shape"] == "sharp" and abs(shelf["cutoff_hz"] - 16000) < 300
    assert "16.0 kHz" in shelf["summary"]["text"] or "15.9 kHz" in shelf["summary"]["text"]
    assert len(shelf["bands"]) == 128 and shelf["band_hz"] == pytest.approx(RATE / 2 / 128, abs=0.01)


def _old_recording(seconds: float = 30) -> np.ndarray:
    """A band-limited old recording: a gentle roll-off from about 4 kHz (no shelf) over tape hiss."""
    signal = _stereo(seconds)
    spectrum = np.fft.rfft(signal, axis=0)
    freqs = np.fft.rfftfreq(signal.shape[0], 1 / RATE)
    spectrum *= (1 / np.sqrt(1 + (freqs / 4000) ** 6))[:, None]  # 18 dB per octave, gradual
    rolled = np.fft.irfft(spectrum, n=signal.shape[0], axis=0)
    hiss = np.random.default_rng(9).normal(0, 10 ** (-62 / 20), rolled.shape)
    return np.asarray(rolled + hiss)


def test_a_band_limited_old_recording_is_never_likely_lossy() -> None:
    measured, spectral = _spectrum(_old_recording())
    claims = {"codec": "flac", "lossless": True, "sample_rate_hz": RATE, "bit_depth": 16}
    verdict, confidence, signals = authenticity.assess(measured, spectral, claims)
    assert verdict != "likely_lossy_origin"
    assert not (verdict == "possible_lossy_origin" and (confidence or 0) >= authenticity.LIKELY)
    assert spectral["cutoff"]["shape"] != "sharp" or any(s["code"] == "lossy_cutoff" and s["weight"] < 0.7
                                                          for s in signals)  # fmt: skip


def test_authenticity_signals_and_verdicts() -> None:
    lossless = {"codec": "flac", "lossless": True, "sample_rate_hz": RATE, "bit_depth": 16}
    measured, spectral = _spectrum(lowpassed(_stereo(), 16000))
    verdict, confidence, signals = authenticity.assess(measured, spectral, lossless)
    assert verdict == "likely_lossy_origin" and confidence is not None and confidence >= authenticity.LIKELY
    assert signals[0]["code"] == "lossy_cutoff" and "isn't proof" in signals[0]["message"]
    # the same content as an MP3 is what it says it is
    lossy = {"codec": "mp3", "lossless": False, "bitrate_kbps": 128, "sample_rate_hz": RATE}
    assert authenticity.assess(measured, spectral, lossy)[0] == "no_indicators"
    # a 320 kbps MP3 stopping at 11 kHz was probably re-encoded from a lower bitrate: at most "possible"
    _, low = _spectrum(lowpassed(_stereo(), 11000))
    assert authenticity.assess(measured, low, {**lossy, "bitrate_kbps": 320})[0] == "possible_lossy_origin"
    # YouTube only delivers lossy audio: a lossless file from there was converted, whatever its spectrum
    genuine_m, genuine_s = _spectrum(_stereo())
    assert authenticity.assess(genuine_m, genuine_s, lossless, provenance="youtube")[:2] == ("likely_lossy_origin",
                                                                                             0.95)  # fmt: skip
    assert authenticity.assess(genuine_m, genuine_s, lossless)[0] == "no_indicators"
    # too little audio, or nothing known about the codec: not assessable
    short_m, short_s = _spectrum(_stereo(3))
    assert authenticity.assess(short_m, short_s, lossless)[0] == "not_assessable"
    assert authenticity.assess(genuine_m, genuine_s, {})[0] == "not_assessable"


def test_inflated_resolution_is_reported_but_not_lossy_origin() -> None:
    hi = upsampled(_stereo(10), RATE, 96000) * 0.9
    measured, spectral = _measure(hi, 96000)
    claims = {"codec": "flac", "lossless": True, "sample_rate_hz": 96000, "bit_depth": 24}
    verdict, _, signals = authenticity.assess(measured, spectral, claims)
    assert "upsampled" in [s["code"] for s in signals] and verdict == "no_indicators"
    padded = {"codec": "flac", "lossless": True, "sample_rate_hz": RATE, "bit_depth": 24}
    sixteen = np.round(_stereo(10) * 32767) / 32768
    m, s = _measure(sixteen, integer_bits=24)
    assert "padded_bit_depth" in [x["code"] for x in authenticity.assess(m, s, padded)[2]]


def test_youtube_is_never_verified_lossless() -> None:
    from sonara.services.quality import facts
    from sonara.services.quality.types import Fact, FileFacts

    f = FileFacts(codec=Fact("flac", "claimed"), lossless=Fact(True, "measured"), lossless_basis="decoded",
                  integrity=Fact("ok", "measured"), integrity_level="full_decode",
                  authenticity=Fact("no_indicators", "measured"), provenance_source="youtube")  # fmt: skip
    assert not facts.verified_lossless(f)


# --- diagnostics ---------------------------------------------------------------------------------------------------


def _outcome(measured: dict[str, Any], claims: dict[str, Any] | None = None) -> AnalysisOutcome:
    base = {"samples": 1000, "duration_ms": 200_000, "channels": 2}
    return AnalysisOutcome(
        status="ok", algorithm_version=1, measured={**base, **measured}, claims=claims or {}
    )


def test_diagnostics_keep_errors_apart_from_choices() -> None:
    assert diagnostics.diagnose(_outcome({})) == []
    cut = diagnostics.diagnose(_outcome({"duration_ms": 90_000, "decode_errors": 4},
                                        {"duration_ms": 200_000, "header_authoritative": True}))  # fmt: skip
    assert {(f["code"], f["severity"]) for f in cut} == {
        ("encoding_artifacts", "error"),
        ("duration_mismatch", "error"),
    }
    estimate = diagnostics.diagnose(_outcome({"duration_ms": 190_000}, {"duration_ms": 200_000}))
    assert [(f["code"], f["severity"]) for f in estimate] == [("duration_mismatch", "warning")]
    choices = diagnostics.diagnose(_outcome({"silence": {"leading_ms": 0, "trailing_ms": 0, "total_ms": 30_000,
                                                         "gaps": [{"start_ms": 100_000, "end_ms": 130_000}]},
                                             "mono_in_stereo": True, "channel_rms_dbfs": [-20, -20],
                                             "integrated_lufs": -4.0}))  # fmt: skip
    assert {f["severity"] for f in choices} == {"advisory"}
    assert {f["code"] for f in choices} == {"internal_silence", "unexpected_mono", "unusual_loudness"}
    phase = diagnostics.diagnose(_outcome({"channel_correlation": -0.95, "channel_rms_dbfs": [-150.5, -20]}))
    assert {(f["code"], f["severity"]) for f in phase} == {("phase_cancellation", "warning"),
                                                           ("channel_imbalance", "warning")}  # fmt: skip
    assert all(0 <= f["confidence"] <= 1 and f["message"] for f in cut + choices + phase)


# --- probing: wrong extensions, unsupported formats ----------------------------------------------------------------


@needs_ffmpeg  # Mutagen alone doesn't open MP3 bytes behind a .flac name: FFprobe tells what's inside
def test_a_wrong_extension_is_reported_never_renamed(tmp_path: Path) -> None:
    mp3 = make_mp3(tmp_path / "song.mp3", seconds=5)
    fake = tmp_path / "song.flac"
    fake.write_bytes(mp3.read_bytes())
    before = _fingerprint(fake)
    result = probe.probe_file(fake, extension=".flac")
    assert result.extension_mismatch == "mp3" and result.codec == "mp3"
    assert fake.exists() and _fingerprint(fake) == before  # still there, same name, same bytes
    outcome = integrity.verify_path(fake, level="container", extension=".flac")
    assert outcome.result == "warnings" and "leaves the name" in (outcome.detail or "")


def test_unsupported_and_unreadable_formats(tmp_path: Path) -> None:
    tak = tmp_path / "song.tak"
    tak.write_bytes(b"tBaK" + bytes(4000))
    assert integrity.verify_path(tak, level="container", extension=".tak").failure == "unsupported"
    assert integrity.verify_path(tak, level="container", extension=".tak").result == "skipped"
    garbage = tmp_path / "broken.flac"
    garbage.write_bytes(b"fLaC" + bytes(range(256)) * 40)
    broken = integrity.verify_path(garbage, level="container", extension=".flac")
    assert (broken.result, broken.failure) == ("failed", "unreadable_header")
    empty = tmp_path / "empty.mp3"
    empty.write_bytes(b"")
    assert integrity.verify_path(empty, level="metadata").failure == "empty"
    assert tags.UNSUPPORTED_AUDIO_EXTENSIONS.isdisjoint(tags.SUPPORTED_EXTENSIONS)


def test_scan_extras_come_from_mutagen_without_a_subprocess(tmp_path: Path) -> None:
    flac = make_flac(tmp_path / "a.flac", tags={"title": "A"})
    meta = tags.read_metadata(flac)
    assert meta.codec == "flac"
    extras = probe.mutagen_extras(mutagen.File(make_mp3(tmp_path / "b.mp3", seconds=5)))
    assert extras.get("bitrate_mode") in ("cbr", "vbr", "abr", "unknown")


def test_the_existing_fixtures_pass_the_default_acquisition_gate(tmp_path: Path) -> None:
    for path in (make_mp3(tmp_path / "a.mp3"), make_flac(tmp_path / "b.flac"), make_wav(tmp_path / "c.wav")):
        outcome = integrity.gate_acquisition(path, level="container")
        assert outcome.result in ("ok", "warnings"), (path.name, outcome)
    garbage = tmp_path / "x.mp3"
    garbage.write_bytes(bytes(range(256)) * 20)
    assert integrity.gate_acquisition(garbage, level="container").result == "failed"


# --- outages are never corruption (QM6) ----------------------------------------------------------------------------


def test_a_local_oserror_is_unavailable_not_corrupt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flac = make_flac(tmp_path / "a.flac")

    def eio(*_a: Any, **_k: Any) -> Any:
        raise mutagen.MutagenError(OSError(errno.EIO, "Input/output error"))

    monkeypatch.setattr(tags.mutagen, "File", eio)
    with pytest.raises(tags.AudioUnavailable):
        tags.read_metadata(flac)
    monkeypatch.setattr(probe.mutagen, "File", eio)
    for level in ("metadata", "container", "full_decode"):
        assert integrity.verify_path(flac, level=level).result == "unavailable"  # type: ignore[arg-type]
    with pytest.raises(OSError, match="Input/output error"):
        analysis.analyze_path(flac)  # the caller defers: nothing is recorded as failed
    assert probe.is_unavailable(OSError(errno.ETIMEDOUT, "timed out"))
    assert not probe.is_unavailable(OSError("not enough data"))  # Mutagen's short read: the file's problem


def test_a_short_read_is_the_files_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flac = make_flac(tmp_path / "a.flac")

    def short(*_a: Any, **_k: Any) -> Any:
        raise mutagen.MutagenError(OSError("not enough data"))

    monkeypatch.setattr(tags.mutagen, "File", short)
    with pytest.raises(tags.UnreadableAudio):
        tags.read_metadata(flac)


def test_storage_errors_are_unavailable() -> None:
    from sonara.services.storage.base import ProviderUnavailable
    from sonara.services.storage.media import MediaUnavailable

    assert probe.is_unavailable(MediaUnavailable("unavailable"))
    assert probe.is_unavailable(MediaUnavailable("budget"))
    assert probe.is_unavailable(ProviderUnavailable("down"))
    assert not probe.is_unavailable(ValueError("bad"))


def test_without_ffmpeg_nothing_is_decoded_or_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flac = make_flac(tmp_path / "a.flac")
    monkeypatch.setattr(decoding, "available", lambda: False)
    with pytest.raises(decoding.FFmpegMissing):
        analysis.analyze_path(flac)
    outcome = integrity.verify_path(flac, level="full_decode")
    assert outcome.result != "failed" and "FFmpeg isn't installed" in (outcome.detail or "")


# --- the runner's window -------------------------------------------------------------------------------------------


def test_the_window_may_cross_midnight() -> None:
    at = datetime(2026, 12, 4, 2, 30, tzinfo=UTC)
    assert analysis.window_end(at, "01:00", "06:00", "UTC") == datetime(2026, 12, 4, 6, 0, tzinfo=UTC)
    assert analysis.window_end(at, "07:00", "09:00", "UTC") is None
    assert analysis.window_end(at, "22:00", "04:00", "UTC") == datetime(2026, 12, 4, 4, 0, tzinfo=UTC)
    late = datetime(2026, 12, 4, 23, 0, tzinfo=UTC)
    assert analysis.window_end(late, "22:00", "04:00", "UTC") == datetime(2026, 12, 5, 4, 0, tzinfo=UTC)
    assert analysis.window_end(at, None, None, "UTC") is not None  # no window: always
    # 02:30 UTC is 03:30 in Berlin (winter): inside 03:00-05:00 there
    assert analysis.window_end(at, "03:00", "05:00", "Europe/Berlin") == datetime(
        2026, 12, 4, 4, 0, tzinfo=UTC
    )


# --- with FFmpeg ---------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    if not decoding.available():
        pytest.skip("FFmpeg/FFprobe are not installed")
    d = tmp_path_factory.mktemp("qa")
    signal = _stereo(30)
    wav = write_pcm(d / "source.wav", signal)
    out = {"wav": wav}
    _ffmpeg("-i", str(wav), str(d / "genuine.flac"))
    out["genuine"] = d / "genuine.flac"
    _ffmpeg("-i", str(wav), "-b:a", "128k", str(d / "lossy.mp3"))
    out["mp3"] = d / "lossy.mp3"
    _ffmpeg("-i", str(d / "lossy.mp3"), str(d / "transcode.flac"))
    out["transcode"] = d / "transcode.flac"
    for name, source in (("truncated_flac", "genuine.flac"), ("truncated_mp3", "lossy.mp3")):
        target = d / f"{name}{Path(source).suffix}"
        shutil.copy(d / source, target)
        out[name] = truncate_file(target, 0.5)
    out["truncated_wav"] = truncate_file(write_pcm(d / "truncated.wav", signal), 0.5)
    corrupt = d / "corrupt.flac"
    data = bytearray((d / "genuine.flac").read_bytes())
    middle = len(data) // 2
    data[middle : middle + 4000] = bytes(4000)  # a damaged stretch in the middle; the length is intact
    corrupt.write_bytes(bytes(data))
    out["corrupt"] = corrupt
    _ffmpeg("-i", str(write_pcm(d / "up.wav", upsampled(signal, RATE, 96000) * 0.9, 96000, bits=24)),
            str(d / "upsampled.flac"))  # fmt: skip
    out["upsampled"] = d / "upsampled.flac"
    _ffmpeg(
        "-i", str(padded_16_to_24(d / "padded.wav", signal)), "-sample_fmt", "s32", str(d / "padded.flac")
    )
    out["padded"] = d / "padded.flac"
    out["clipped"] = write_pcm(d / "clipped.wav", clipped(signal))
    out["mono"] = write_pcm(d / "mono.wav", mono_in_stereo(signal))
    _ffmpeg("-i", str(write_pcm(d / "old.wav", _old_recording())), str(d / "old.flac"))
    out["old"] = d / "old.flac"
    return out


@needs_ffmpeg
def test_valid_audio_is_measured_at_its_native_rate(made: dict[str, Path]) -> None:
    outcome = analysis.analyze_path(made["genuine"])
    m = outcome.measured
    assert outcome.status == "ok" and outcome.algorithm_version == analysis.ALGORITHM_VERSION
    assert m["sample_rate_hz"] == RATE and m["channels"] == 2 and m["samples"] == RATE * 30
    assert m["decode_errors"] == 0 and m["audio_md5_ok"] is True and m["effective_bit_depth"] == 16
    assert -30 < m["integrated_lufs"] < -10 and m["true_peak_dbtp"] < 0
    assert outcome.claims["codec"] == "flac" and outcome.claims["lossless"] is True
    assert outcome.authenticity == "no_indicators" and outcome.diagnostics == []
    for key in ("cutoff_hz", "cutoff_confidence", "bands", "band_hz", "summary"):
        assert key in outcome.spectral
    hi = analysis.analyze_path(made["upsampled"])
    assert hi.measured["sample_rate_hz"] == 96000  # not the 44.1 kHz feature decode (QM9)
    assert "upsampled" in [s["code"] for s in hi.authenticity_signals] and hi.authenticity == "no_indicators"
    padded = analysis.analyze_path(made["padded"])
    assert padded.measured["effective_bit_depth"] == 16 and padded.claims["bit_depth"] == 24


@needs_ffmpeg
def test_a_transcode_is_suspected_and_its_mp3_is_not(made: dict[str, Path]) -> None:
    transcode = analysis.analyze_path(made["transcode"])
    assert transcode.authenticity == "likely_lossy_origin"
    assert transcode.authenticity_confidence is not None and transcode.authenticity_confidence < 1
    assert analysis.analyze_path(made["mp3"]).authenticity == "no_indicators"
    old = analysis.analyze_path(made["old"])  # band-limited, genuinely lossless: never "likely"
    assert old.authenticity != "likely_lossy_origin"


@needs_ffmpeg
def test_clipped_and_mono_files_get_findings_not_failures(made: dict[str, Path]) -> None:
    hot = analysis.analyze_path(made["clipped"])
    assert hot.status == "ok" and "clipping" in [d["code"] for d in hot.diagnostics]
    mono = analysis.analyze_path(made["mono"])
    assert [(d["code"], d["severity"]) for d in mono.diagnostics] == [("unexpected_mono", "advisory")]


@needs_ffmpeg
@pytest.mark.parametrize("name", ["truncated_flac", "truncated_mp3", "truncated_wav"])
def test_truncated_files_fail_as_truncated(made: dict[str, Path], name: str) -> None:
    for level in ("partial_decode", "full_decode"):
        outcome = integrity.verify_path(made[name], level=level)  # type: ignore[arg-type]
        assert (outcome.result, outcome.failure) == ("failed", "truncated"), (level, outcome)
        assert outcome.measured_duration_ms is not None and outcome.measured_duration_ms < 20_000
    analysed = analysis.analyze_path(made[name])
    assert analysed.status == "ok"  # what decoded is measured; the finding says it's cut short
    assert ("duration_mismatch", "error") in [(d["code"], d["severity"]) for d in analysed.diagnostics]


@needs_ffmpeg
def test_a_corrupted_middle_is_caught_by_a_full_decode(made: dict[str, Path]) -> None:
    full = integrity.verify_path(made["corrupt"], level="full_decode")
    assert full.result == "failed" and full.failure in ("decode_errors", "audio_md5_mismatch")
    ok = integrity.verify_path(made["genuine"], level="full_decode")
    assert ok.result == "ok" and "MD5" in (ok.detail or "")
    assert integrity.verify_path(made["genuine"], level="partial_decode").result == "ok"


@needs_ffmpeg
def test_staged_verification_compares_the_claimed_length(made: dict[str, Path]) -> None:
    assert integrity.verify_staged(made["genuine"], claimed={"duration_ms": 30_500}).result == "ok"
    off = integrity.verify_staged(made["genuine"], claimed={"duration_ms": 60_000})
    assert (off.result, off.failure) == ("warnings", "duration_mismatch") and off.passed
    assert not integrity.verify_staged(made["truncated_flac"]).passed


@needs_ffmpeg
def test_nothing_modifies_audio(made: dict[str, Path], tmp_path: Path) -> None:
    before = {name: _fingerprint(path) for name, path in made.items()}
    for path in made.values():
        analysis.analyze_path(path)
        integrity.verify_path(path, level="full_decode")
    spectrogram.render(made["genuine"], tmp_path / "s.png")
    assert {name: _fingerprint(path) for name, path in made.items()} == before


@needs_ffmpeg
def test_spectrograms_render_with_zoom_and_a_text_summary(made: dict[str, Path], tmp_path: Path) -> None:
    from PIL import Image

    out = tmp_path / "full.png"
    summary = spectrogram.render(made["transcode"], out, width=900, height=300)
    with Image.open(out) as image:
        assert image.size == (900, 300) and image.format == "PNG"
    assert summary["shape"] == "sharp" and "kHz" in summary["text"] and summary["missing_columns"] == 0
    zoom = spectrogram.render(made["truncated_flac"], tmp_path / "zoom.png", start_ms=5000, end_ms=25000,
                              width=600, height=200)  # fmt: skip
    assert zoom["start_ms"] == 5000 and zoom["missing_columns"] > 0 and "ends early" in zoom["text"]
    assert not list(tmp_path.glob(".*.tmp"))  # written atomically


def test_the_spectrogram_cache_evicts_least_recently_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    monkeypatch.setattr(spectrogram, "cache_dir", lambda: tmp_path)
    for i in range(4):
        (tmp_path / f"{i}.png").write_bytes(bytes(600 * 1024))
        os.utime(tmp_path / f"{i}.png", (1000 + i, 1000 + i))
    assert spectrogram.prune(max_mb=1) == 3
    assert [p.name for p in tmp_path.glob("*.png")] == ["3.png"]
    with pytest.raises(Exception, match="pixels"):
        spectrogram.validate(start_ms=None, end_ms=None, width=50, height=400)
