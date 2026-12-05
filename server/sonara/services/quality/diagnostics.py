"""QA: additional audio diagnostics (§52.8) as findings with a confidence, never a repair. Intentional artistic choices
aren't defects: technical errors (``severity`` "error") are kept apart from advisory observations ("advisory").
Stored in ``audio_analysis_results.diagnostics`` as ``[{code, severity, confidence, value, message}]``.

Only decoder errors and audio missing against the header (a truncated file) are "error". Clipping, DC offset and
one-sided or out-of-phase channels are "warning": usually technical, sometimes deliberate. Silence, mono stored as
stereo, abrupt endings and unusual loudness are "advisory": hidden tracks, old mono masters, live segues and loud
masterings are choices, not damage. Nothing here ever changes the audio.
"""

from __future__ import annotations

import math
from typing import Any

from sonara.services.quality.types import AnalysisOutcome

# Stable codes of §52.8's checks (the web labels them; adding one is a contract change).
DIAGNOSTIC_CODES = (
    "clipping",
    "excessive_silence",
    "internal_silence",
    "channel_imbalance",
    "unexpected_mono",
    "phase_cancellation",
    "abrupt_ending",
    "duration_mismatch",
    "unusual_loudness",
    "dc_offset",
    "encoding_artifacts",
)
SEVERITIES = ("error", "warning", "advisory")


def _finding(
    code: str, severity: str, confidence: float, value: float | int | None, message: str
) -> dict[str, Any]:
    assert code in DIAGNOSTIC_CODES
    assert severity in SEVERITIES
    return {"code": code, "severity": severity, "confidence": round(max(0.0, min(1.0, confidence)), 2),
            "value": value, "message": message}  # fmt: skip


def _seconds(ms: float) -> str:
    seconds = ms / 1000
    if seconds >= 60:
        return f"{int(seconds // 60)} min {int(seconds % 60)} s"
    return f"{seconds:.1f} s"


def diagnose(outcome: AnalysisOutcome) -> list[dict[str, Any]]:
    """The findings of one analysis pass (from ``outcome.measured``/``spectral``/``claims``): each
    ``{"code": DIAGNOSTIC_CODES[i], "severity": SEVERITIES[j], "confidence": 0-1, "value": number|None,
    "message": str}``. Pure."""
    m, claims = outcome.measured or {}, outcome.claims or {}
    findings: list[dict[str, Any]] = []
    samples = int(m.get("samples") or 0)
    duration = float(m.get("duration_ms") or 0)
    if samples == 0:
        return findings
    # decoder errors
    errors = int(m.get("decode_errors") or 0)
    if errors:
        findings.append(_finding(
            "encoding_artifacts", "error", 0.95 if errors > 2 else 0.8, errors,
            f"The decoder reported {errors} error{'s' if errors != 1 else ''} while reading the audio: parts of it "
            "may be damaged or missing.",
        ))  # fmt: skip
    # decoded length against the header's claim
    header = claims.get("duration_ms")
    if header and duration:
        diff = duration - float(header)
        tolerance = max(2000.0, 0.02 * float(header))
        authoritative = bool(claims.get("header_authoritative"))
        if diff < -tolerance:
            findings.append(_finding(
                "duration_mismatch", "error" if authoritative else "warning", 0.9 if authoritative else 0.6,
                int(diff),
                f"Only {_seconds(duration)} of audio decoded, but the file's header promises {_seconds(header)}: the "
                "file is probably cut short (an incomplete download or copy).",
            ))  # fmt: skip
        elif diff > tolerance:
            findings.append(_finding(
                "duration_mismatch", "warning", 0.6, int(diff),
                f"{_seconds(duration)} of audio decoded, more than the {_seconds(header)} the header states.",
            ))  # fmt: skip
    # clipping
    runs = int(m.get("clip_runs") or 0)
    clipped = int(m.get("clipped_samples") or 0)
    if runs:
        share = clipped / max(1, samples * int(m.get("channels") or 1))
        findings.append(_finding(
            "clipping", "warning" if runs >= 20 or share > 1e-4 else "advisory", min(1.0, 0.5 + runs / 200), runs,
            f"{runs} stretch{'es' if runs != 1 else ''} of samples sit at full scale ({clipped} samples): the audio "
            "was probably clipped when it was made or mastered. Some loud masterings do this on purpose.",
        ))  # fmt: skip
    true_peak = m.get("true_peak_dbtp")
    if not runs and isinstance(true_peak, int | float) and true_peak > 0.5:
        findings.append(_finding(
            "clipping", "advisory", 0.5, round(float(true_peak), 2),
            f"Peaks between samples reach {true_peak:+.1f} dBTP, above full scale: some players or converters may "
            "clip them.",
        ))  # fmt: skip
    # DC offset
    offsets = [abs(float(v)) for v in (m.get("dc_offset") or []) if isinstance(v, int | float)]
    if offsets and max(offsets) > 0.01:
        worst = max(offsets)
        findings.append(_finding(
            "dc_offset", "warning" if worst > 0.05 else "advisory", 0.9, round(worst, 4),
            f"The waveform is shifted off centre (a DC offset of {20 * math.log10(worst):.0f} dBFS): usually a "
            "recording or conversion fault. It wastes headroom but is inaudible on its own.",
        ))  # fmt: skip
    # silence
    silence = m.get("silence") or {}
    if silence.get("all_silent"):
        findings.append(_finding(
            "excessive_silence", "warning", 0.95, int(duration),
            "The file contains nothing but digital silence.",
        ))  # fmt: skip
    else:
        leading, trailing = float(silence.get("leading_ms") or 0), float(silence.get("trailing_ms") or 0)
        total = float(silence.get("total_ms") or 0)
        if leading > 10_000 or trailing > 10_000 or (duration and total / duration > 0.3 and total > 20_000):
            findings.append(_finding(
                "excessive_silence", "advisory", 0.9, int(total),
                f"{_seconds(total)} of digital silence ({_seconds(leading)} at the start, {_seconds(trailing)} at the "
                "end). Hidden tracks and long pauses are sometimes intentional.",
            ))  # fmt: skip
        gaps = silence.get("gaps") or []
        if gaps:
            longest = max((g.get("end_ms", 0) - g.get("start_ms", 0) for g in gaps), default=0)
            findings.append(_finding(
                "internal_silence", "advisory", 0.6, len(gaps),
                f"{len(gaps)} stretch{'es' if len(gaps) != 1 else ''} of digital silence inside the recording (the "
                f"longest {_seconds(longest)}). A pause or a hidden track can be deliberate; a dropout isn't.",
            ))  # fmt: skip
        tail = m.get("tail_rms_dbfs")
        if (trailing < 50 and isinstance(tail, int | float) and tail > -30 and duration > 30_000
                and not any(f["code"] == "duration_mismatch" and f["severity"] == "error" for f in findings)):  # fmt: skip
            findings.append(_finding(
                "abrupt_ending", "advisory", 0.5, round(float(tail), 1),
                "The audio stops abruptly at full level, without a fade or silence: it may have been cut off. Live "
                "medleys and segues end like this on purpose.",
            ))  # fmt: skip
    # channels
    channels = int(m.get("channels") or 0)
    rms = [v for v in (m.get("channel_rms_dbfs") or []) if isinstance(v, int | float)]
    if channels >= 2 and len(rms) >= 2:
        left, right = float(rms[0]), float(rms[1])
        if (left <= -150) != (right <= -150):
            findings.append(_finding(
                "channel_imbalance", "warning", 0.9, None,
                f"The {'left' if left <= -150 else 'right'} channel is silent throughout.",
            ))  # fmt: skip
        elif abs(left - right) > 3 and min(left, right) > -150:
            diff = abs(left - right)
            findings.append(_finding(
                "channel_imbalance", "warning" if diff > 6 else "advisory", 0.7, round(diff, 1),
                f"The {'left' if left > right else 'right'} channel is {diff:.1f} dB louder on average. A stereo mix "
                "can lean one way on purpose.",
            ))  # fmt: skip
        if m.get("mono_in_stereo"):
            identical = bool(m.get("channels_identical"))
            findings.append(_finding(
                "unexpected_mono", "advisory", 1.0 if identical else 0.8, None,
                "Both channels carry the same signal: mono audio stored as stereo. Common for older recordings.",
            ))  # fmt: skip
        correlation = m.get("channel_correlation")
        if isinstance(correlation, int | float) and correlation < -0.3:
            findings.append(_finding(
                "phase_cancellation", "warning", 0.9 if correlation < -0.8 else 0.6, round(float(correlation), 3),
                "The two channels are largely out of phase: played in mono (one speaker, many phones), parts of the "
                "audio cancel out.",
            ))  # fmt: skip
    # loudness
    lufs = m.get("integrated_lufs")
    if isinstance(lufs, int | float) and (lufs > -5 or lufs < -35):
        findings.append(_finding(
            "unusual_loudness", "advisory", 0.7, round(float(lufs), 1),
            f"Integrated loudness is {lufs:.1f} LUFS, {'far louder' if lufs > -5 else 'far quieter'} than most music "
            f"({'heavily compressed or limited' if lufs > -5 else 'possibly mastered very quietly or mostly silence'}).",
        ))  # fmt: skip
    return findings


__all__ = ["DIAGNOSTIC_CODES", "SEVERITIES", "diagnose"]
