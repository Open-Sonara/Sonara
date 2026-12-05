"""QA: suspected fake lossless and lossy-origin detection (§52.6). Signals (spectral cutoff vs the claimed codec,
upsampling, padded bit depth, lossy-origin traces) → a verdict of ``AUTHENTICITY_VERDICTS`` with a confidence:
``no_indicators``, ``possible_lossy_origin``, ``likely_lossy_origin``, ``confirmed_by_source`` (reliable source
evidence, a manager's override included) or ``not_assessable``. A genuinely band-limited old recording is never
"likely lossy origin" with high confidence. A heuristic never deletes, downgrades or replaces anything on its own;
YouTube provenance is never verified lossless (``facts.verified_lossless``).

How the signals weigh (all of them are reported, with their weight, so people can see why):

* ``lossy_provenance``: a file claiming a lossless codec whose bytes came from a provider that only delivers lossy
  audio (YouTube: Sonara keeps the source codec, so a lossless file from there was converted). Strong evidence.
* ``lossy_cutoff``: the content stops at a steep shelf well below the top of the sample rate, with little more than
  the digital noise floor above it, as lossy encoders' lowpass filters leave. Strong, but never proof alone: a
  digital filter in mastering does the same. High shelves (19.5 kHz and up) are also left by the converters of
  genuine recordings, so they count for less, and broadband noise above the shelf (tape hiss) counts against it.
* ``lossy_encoder_tag``: the tags name a lossy encoder (LAME, an AAC encoder …) in a lossless file. Corroboration.
* ``limited_bandwidth``: a gradual roll-off into noise, common in older recordings. Reported, weighs nothing.
* ``reencoded``: a lossy file whose content stops far below what its bitrate normally keeps (possibly re-encoded
  from a lower bitrate). At most "possible".
* ``upsampled`` and ``padded_bit_depth`` describe inflated resolution (nothing above the original Nyquist frequency;
  low bits never used). They're reported but don't make a file "lossy origin": the measured effective bit depth and
  spectral cutoff carry them to the quality evaluator.

``confirmed_by_source`` only ever comes from a person (a manager's override, recorded as evidence); this module
never concludes it on its own.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden
from sonara.core.timeutil import utcnow
from sonara.services.quality.base import QualityConflict
from sonara.services.quality.types import AuthenticityVerdict

if TYPE_CHECKING:
    from sonara.models import AudioAnalysisResult, AudioFile, User

LIKELY = 0.7  # combined confidence for "likely lossy origin"
POSSIBLE = 0.35  # and for "possible lossy origin"
MIN_AUDIBLE_S = 5.0  # less non-silent audio than this: not assessable
LOSSY_ONLY_PROVIDERS = frozenset({"youtube", "soundcloud", "bandcamp_stream"})
_LOSSY_ENCODER = re.compile(r"\b(lame|xing|fhg|fraunhofer|l3enc|blade|itunes|nero ?aac|faac|fdk|libmp3lame|"
                            r"libvorbis|vorbis|opus|aac)\b", re.IGNORECASE)  # fmt: skip
# the lowest lowpass a lossy encoder normally keeps at a bitrate (MP3/AAC): content stopping far below it at that
# bitrate suggests a re-encode of a lower-bitrate source
_EXPECTED_LOWPASS = ((256, 19000), (192, 17500))


def _signal(code: str, value: Any, weight: float, message: str) -> dict[str, Any]:
    return {"code": code, "value": value, "weight": round(weight, 2), "message": message}


def _audible_seconds(measured: dict[str, Any]) -> float:
    duration = (measured.get("duration_ms") or 0) / 1000
    silence = measured.get("silence") or {}
    if silence.get("all_silent"):
        return 0.0
    return max(0.0, duration - (silence.get("total_ms") or 0) / 1000)


def _resolution_signals(measured: dict[str, Any], spectral: dict[str, Any], claims: dict[str, Any]
                        ) -> list[dict[str, Any]]:  # fmt: skip
    signals: list[dict[str, Any]] = []
    rate = measured.get("sample_rate_hz") or claims.get("sample_rate_hz")
    cutoff = spectral.get("cutoff") or {}
    if rate and rate >= 88200 and cutoff.get("cutoff_hz") and cutoff["cutoff_hz"] <= 24500:
        origin = 48000 if cutoff["cutoff_hz"] > 22300 else 44100
        steep = cutoff.get("shape") == "sharp"
        signals.append(_signal(
            "upsampled", cutoff["cutoff_hz"], 0.85 if steep else 0.5,
            f"Nothing above about {cutoff['cutoff_hz'] / 1000:.1f} kHz in {rate / 1000:g} kHz audio: it was probably "
            f"upsampled from {origin / 1000:g} kHz (the extra sample rate adds no detail).",
        ))  # fmt: skip
    header_bits = claims.get("bit_depth")
    effective = measured.get("effective_bit_depth")
    if header_bits and effective and effective < header_bits and _audible_seconds(measured) >= 1:
        signals.append(_signal(
            "padded_bit_depth", effective, 0.95,
            f"The file is {header_bits}-bit, but only {effective} bits are ever used: its extra low bits are always "
            "zero (it was padded from a lower bit depth).",
        ))  # fmt: skip
    return signals


def assess(measured: dict[str, Any], spectral: dict[str, Any], claims: dict[str, Any], *,
           provenance: str | None = None) -> tuple[AuthenticityVerdict, float | None, list[dict[str, Any]]]:  # fmt: skip
    """(verdict, confidence 0-1 or None, signals ``[{code, value, weight, message}]``) from one analysis pass. Pure.
    ``provenance`` is the file's ``provenance_source`` ("youtube", "inbox" …)."""
    signals = _resolution_signals(measured, spectral, claims)
    lossless = claims.get("lossless")
    codec = str(claims.get("codec") or "")
    rate = measured.get("sample_rate_hz") or claims.get("sample_rate_hz") or 0
    cutoff = spectral.get("cutoff") or {}
    audible = _audible_seconds(measured)
    if lossless is None or not codec:
        return "not_assessable", None, signals
    provider = (provenance or "").lower()
    if lossless and provider in LOSSY_ONLY_PROVIDERS:
        signals.append(_signal(
            "lossy_provenance", provider, 0.95,
            f"The file came from {provider.title()}, which only delivers lossy audio; Sonara keeps the source's "
            "codec, so a lossless file from there was converted from a lossy one.",
        ))  # fmt: skip
        return "likely_lossy_origin", 0.95, signals
    if audible < MIN_AUDIBLE_S or rate < 16000 or not cutoff:
        return "not_assessable", None, signals
    nyquist = rate / 2
    shape = cutoff.get("shape")
    khz = cutoff.get("cutoff_hz", 0) / 1000
    if not lossless:
        bitrate = claims.get("bitrate_kbps") or 0
        if codec in ("mp3", "aac") and shape == "sharp":
            for floor_kbps, expected in _EXPECTED_LOWPASS:
                if bitrate >= floor_kbps and cutoff["cutoff_hz"] < expected - 1500:
                    signals.append(_signal(
                        "reencoded", cutoff["cutoff_hz"], 0.45,
                        f"A {bitrate} kbps {codec.upper()} file normally keeps content up to about "
                        f"{expected / 1000:.1f} kHz, but this one stops at {khz:.1f} kHz: it may have been re-encoded "
                        "from a lower-bitrate source.",
                    ))  # fmt: skip
                    return "possible_lossy_origin", 0.45, signals
        return "no_indicators", 0.6, signals
    score = 0.0
    # a shelf at the Nyquist frequency of the rate the audio was upsampled from is the upsampling's, not an encoder's
    explained = any(s["code"] == "upsampled" for s in signals) and cutoff.get("cutoff_hz", 0) >= 19500
    if shape == "sharp" and 10000 <= cutoff["cutoff_hz"] < nyquist * 0.95 and not explained:
        weight = 0.55 + 0.25 * float(cutoff.get("sharpness") or 0)
        notes = []
        if cutoff["cutoff_hz"] >= 19500:
            weight = min(weight, 0.45)
            notes.append("shelves this high are also left by the converters of genuine recordings")
        if (cutoff.get("floor_db") or -200) > -60:
            weight = min(weight, 0.4)
            notes.append("there is broadband noise above it, which lossy encoders remove")
        extra = f" ({'; '.join(notes)})" if notes else ""
        signals.append(_signal(
            "lossy_cutoff", cutoff["cutoff_hz"], weight,
            f"The content stops sharply at about {khz:.1f} kHz (a drop of {cutoff.get('drop_db', 0):.0f} dB within 1 kHz), "
            f"well below the {nyquist / 1000:.2f} kHz this sample rate can hold, as lossy encoders leave it{extra}. "
            "Filtering in mastering can look the same, so this alone isn't proof.",
        ))  # fmt: skip
        score = weight
    elif shape == "gradual" and cutoff["cutoff_hz"] < nyquist * 0.9:
        signals.append(_signal(
            "limited_bandwidth", cutoff["cutoff_hz"], 0.0,
            f"The content rolls off gradually towards about {khz:.1f} kHz. That's common in older recordings and "
            "with deliberate filtering, and isn't a sign of lossy encoding by itself.",
        ))  # fmt: skip
        if cutoff.get("sharpness", 0) >= 0.3 and (cutoff.get("floor_db") or 0) <= -60:
            score = 0.3
    encoder = str(claims.get("encoder") or "")
    if (
        encoder
        and _LOSSY_ENCODER.search(encoder)
        and not re.search(r"flac|lavf|lavc", encoder, re.IGNORECASE)
    ):
        signals.append(_signal(
            "lossy_encoder_tag", encoder[:60], 0.15,
            f"The tags name a lossy encoder ({encoder[:60]}) in a lossless file.",
        ))  # fmt: skip
        score = min(0.95, score + 0.15) if score else 0.3
    if score >= LIKELY:
        return "likely_lossy_origin", round(score, 2), signals
    if score >= POSSIBLE:
        return "possible_lossy_origin", round(score, 2), signals
    return "no_indicators", round(1.0 - max(score, 0.2), 2), signals


def effective(row: AudioAnalysisResult | None) -> str | None:
    """The verdict that counts: a manager's override, else the analysis's."""
    if row is None:
        return None
    return row.authenticity_override or row.authenticity


def override(db: Session, user: User, audio: AudioFile, verdict: AuthenticityVerdict | None, *,
             note: str | None = None) -> AudioAnalysisResult:  # fmt: skip
    """A manager's verdict (``quality.manage``; None clears it): stored in ``authenticity_override*`` as evidence,
    history ``authenticity_overridden``, the track's status marked dirty. Needs an analysis row (409 otherwise)."""
    from sonara.models import AudioAnalysisResult
    from sonara.services.quality import history, status

    if not user.has_permission("quality.manage"):
        raise Forbidden("Only people who manage Sonara Quality can record an authenticity verdict.")
    row = db.get(AudioAnalysisResult, audio.id)
    if row is None:
        raise QualityConflict("Analyse this file before recording a verdict about it.",
                              details={"reason": "not_analysed"})  # fmt: skip
    before = row.authenticity_override
    if verdict is None:
        row.authenticity_override = row.authenticity_override_by_id = None
        row.authenticity_override_at = row.authenticity_override_note = None
    else:
        row.authenticity_override, row.authenticity_override_by_id = verdict, user.id
        row.authenticity_override_at = utcnow()
        row.authenticity_override_note = (note or "").strip()[:1000] or None
    db.flush()
    history.record(db, "authenticity_overridden", track=audio.track_id, audio_file_id=audio.id, actor=user,
                   details={"verdict": verdict, "previous": before, "analysis_verdict": row.authenticity,
                            "confidence": row.authenticity_confidence, "cleared": verdict is None})  # fmt: skip
    if audio.track_id is not None:
        status.mark_dirty(db, [audio.track_id])
    return row


__all__ = ["LIKELY", "POSSIBLE", "assess", "effective", "override"]
