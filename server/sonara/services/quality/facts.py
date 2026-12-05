"""File facts with provenance: what Sonara Quality knows about an asset and how it knows it.

:func:`for_files` builds :class:`~sonara.services.quality.types.FileFacts` for ``audio_files`` rows from their columns
(claimed by tags and headers; the size measured by storage; an estimated bitrate when no header says one) overlaid
with the current ``audio_analysis_results`` row (measured by Quality's analysis pass). :func:`from_claims` builds
facts from a candidate's provider metadata (everything claimed), :func:`with_analysis` overlays an analysis outcome
(a staged file's), and :func:`verified_lossless` is decisions 5's definition. Read-only; never decodes anything.

The keys read from ``audio_analysis_results`` are a contract with QA (who writes them): :data:`MEASURED_KEYS`,
:data:`SPECTRAL_KEYS`; and from ``quality_upgrade_candidates.claimed`` a contract with QU: :data:`CLAIM_KEYS`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AudioAnalysisResult, AudioFile
from sonara.services.quality.types import Fact, FileFacts

# audio_analysis_results.measured (QA writes; every key optional):
#   duration_ms (decoded), samples, sample_rate_hz (native), channels, bit_depth (decoder sample format),
#   effective_bit_depth (bits actually used: 16 for a padded 24-bit file), sample_peak_dbfs, true_peak_dbtp,
#   integrated_lufs, loudness_range_lu, dc_offset ([per channel]), clipped_samples, clip_runs,
#   channel_correlation, mono_in_stereo (bool), silence ({leading_ms, trailing_ms, gaps: [{start_ms, end_ms}]}),
#   decode_errors (decoder messages counted, even when FFmpeg exited 0)
MEASURED_KEYS = ("duration_ms", "samples", "sample_rate_hz", "channels", "bit_depth", "effective_bit_depth",
                 "sample_peak_dbfs", "true_peak_dbtp", "integrated_lufs", "loudness_range_lu", "dc_offset",
                 "clipped_samples", "clip_runs", "channel_correlation", "mono_in_stereo", "silence",
                 "decode_errors")  # fmt: skip
# audio_analysis_results.spectral: cutoff_hz (estimated bandwidth), cutoff_confidence (0-1), bands (energies in dB),
#   band_hz (width of one band), energy_above ({"16000": dB, "19000": dB, "20000": dB, "22000": dB})
SPECTRAL_KEYS = ("cutoff_hz", "cutoff_confidence", "bands", "band_hz", "energy_above")
# quality_upgrade_candidates.claimed (QU writes from provider metadata; every key optional): codec (normalized like
#   audio_files.codec), codec_profile, container, bitrate_kbps, sample_rate_hz, bit_depth, channels, lossless,
#   size_bytes, duration_ms, provider, format (the provider's format id or label)
CLAIM_KEYS = ("codec", "codec_profile", "container", "bitrate_kbps", "sample_rate_hz", "bit_depth", "channels",
              "lossless", "size_bytes", "duration_ms", "provider", "format")  # fmt: skip
# integrity levels deep enough for "verified lossless" (decisions 5)
DECODED_LEVELS = ("partial_decode", "full_decode", "comprehensive")


def provider_of(source_key: str | None) -> str | None:
    """The provider part of an ``audio_files.source_key`` ("youtube:video:<id>" -> "youtube")."""
    if not source_key:
        return None
    return source_key.split(":", 1)[0].lower() or None


def _claimed[T](value: T | None, source: Any = "tags") -> Fact[T]:
    return Fact(value, "claimed", source) if value is not None else Fact()


def _measured[T](value: T | None, source: Any = "analysis", confidence: float | None = None) -> Fact[T]:
    return Fact(value, "measured", source, confidence) if value is not None else Fact()


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def estimated_bitrate(size_bytes: int | None, duration_ms: int | None) -> int | None:
    """Average kbps from size and duration (an estimate: it includes container overhead and tags)."""
    if not size_bytes or not duration_ms or duration_ms <= 0:
        return None
    return max(1, round(size_bytes * 8 / duration_ms))


def estimated_size(bitrate_kbps: int | None, duration_ms: int | None) -> int | None:
    """Bytes from bitrate and duration (an estimate, labelled as such)."""
    if not bitrate_kbps or not duration_ms or duration_ms <= 0:
        return None
    return round(bitrate_kbps * duration_ms / 8)


def from_row(audio: AudioFile, analysis: AudioAnalysisResult | None = None, *,
             algorithm_version: int | None = None) -> FileFacts:  # fmt: skip
    """Facts of one row (and its analysis, when given). ``algorithm_version`` is the current analysis algorithm
    (``analysis.ALGORITHM_VERSION``) for ``analysis_current``."""
    codec = audio.codec if audio.codec and audio.codec != "unknown" else None
    bitrate: Fact[int] = _claimed(audio.bitrate_kbps)
    if not bitrate.known:
        bitrate = Fact(estimated_bitrate(audio.size_bytes, audio.duration_ms), "estimated", "estimate")
        if bitrate.value is None:
            bitrate = Fact()
    if codec is None:
        lossless: Fact[bool] = Fact()
    elif audio.lossless_basis == "decoded":
        lossless = _measured(bool(audio.lossless))
    else:
        lossless = _claimed(bool(audio.lossless), "probe" if audio.lossless_basis == "header" else "tags")
    facts = FileFacts(
        audio_file_id=audio.id,
        track_id=audio.track_id,
        status=audio.status,
        codec=_claimed(codec),
        codec_profile=_claimed(audio.codec_profile, "probe"),
        container=_claimed(audio.container if audio.container and audio.container != "unknown" else None),
        bitrate_kbps=bitrate,
        bitrate_mode=_claimed(audio.bitrate_mode, "probe"),
        sample_rate_hz=_claimed(audio.sample_rate_hz),
        bit_depth=_claimed(audio.bit_depth),
        channels=_claimed(audio.channels),
        channel_layout=_claimed(audio.channel_layout, "probe"),
        duration_ms=_claimed(audio.duration_ms),
        size_bytes=_measured(audio.size_bytes, "storage"),
        encoder=_claimed(audio.encoder, "probe"),
        lossless=lossless,
        lossless_basis=audio.lossless_basis,
        integrity=_measured(audio.integrity_status)
        if audio.integrity_status not in (None, "unknown")
        else Fact(),
        integrity_level=audio.integrity_level,
        provenance_source=provider_of(audio.source_key),
        media_version=audio.media_version,
    )
    if analysis is None:
        return facts
    facts = with_analysis(facts, measured=analysis.measured, spectral=analysis.spectral,
                          authenticity=analysis.authenticity, authenticity_confidence=analysis.authenticity_confidence,
                          override=analysis.authenticity_override, ok=analysis.status == "ok")  # fmt: skip
    facts.analysis_version = analysis.algorithm_version
    facts.analysis_current = (
        analysis.status == "ok"
        and analysis.content_version == audio.media_version
        and (algorithm_version is None or analysis.algorithm_version == algorithm_version)
    )
    return facts


def with_analysis(facts: FileFacts, *, measured: Mapping[str, Any] | None, spectral: Mapping[str, Any] | None,
                  authenticity: str | None = None, authenticity_confidence: float | None = None,
                  override: str | None = None, ok: bool = True) -> FileFacts:  # fmt: skip
    """``facts`` with what an analysis measured laid over what was claimed (a failed analysis adds nothing but an
    override). A measured value replaces a claimed one; claims stay where nothing was measured."""
    out = replace(facts)
    m = dict(measured or {}) if ok else {}
    s = dict(spectral or {}) if ok else {}
    for name, key in (("sample_rate_hz", "sample_rate_hz"), ("channels", "channels"), ("bit_depth", "bit_depth"),
                      ("duration_ms", "duration_ms")):  # fmt: skip
        value = _int(m.get(key))
        if value is not None:
            setattr(out, name, _measured(value))
    out.effective_bit_depth = _measured(_int(m.get("effective_bit_depth")))
    out.integrated_lufs = _measured(_float(m.get("integrated_lufs")))
    out.loudness_range_lu = _measured(_float(m.get("loudness_range_lu")))
    out.true_peak_dbtp = _measured(_float(m.get("true_peak_dbtp")))
    out.spectral_cutoff_hz = _measured(
        _int(s.get("cutoff_hz")), confidence=_float(s.get("cutoff_confidence"))
    )
    if override:
        out.authenticity = Fact(override, "claimed", "override")
    elif ok and authenticity:
        out.authenticity = _measured(authenticity, confidence=authenticity_confidence)
    return out


def from_claims(claimed: Mapping[str, Any], *, track_id: uuid.UUID | None = None) -> FileFacts:
    """Facts of a candidate from its provider metadata (``quality_upgrade_candidates.claimed``): every value is
    "claimed" (source ``provider``); a missing size is estimated from bitrate and duration. Catalog availability
    is never a claim about quality: only what the provider says about the file it would deliver."""
    codec = claimed.get("codec")
    codec = str(codec).lower() if codec else None
    bitrate = _int(claimed.get("bitrate_kbps"))
    duration = _int(claimed.get("duration_ms"))
    size: Fact[int] = _claimed(_int(claimed.get("size_bytes")), "provider")
    if not size.known:
        estimate = estimated_size(bitrate, duration)
        size = Fact(estimate, "estimated", "estimate") if estimate is not None else Fact()
    lossless = claimed.get("lossless")
    if lossless is None and codec is not None:
        from sonara.services.library.tags import LOSSLESS_CODECS

        lossless = codec in LOSSLESS_CODECS
    provider = claimed.get("provider")
    return FileFacts(
        track_id=track_id,
        codec=_claimed(codec, "provider"),
        codec_profile=_claimed(claimed.get("codec_profile"), "provider"),
        container=_claimed(claimed.get("container"), "provider"),
        bitrate_kbps=_claimed(bitrate, "provider"),
        sample_rate_hz=_claimed(_int(claimed.get("sample_rate_hz")), "provider"),
        bit_depth=_claimed(_int(claimed.get("bit_depth")), "provider"),
        channels=_claimed(_int(claimed.get("channels")), "provider"),
        duration_ms=_claimed(duration, "provider"),
        size_bytes=size,
        lossless=_claimed(bool(lossless), "provider") if lossless is not None else Fact(),
        lossless_basis="codec" if lossless is not None else None,
        provenance_source=str(provider).lower() if provider else None,
    )


def for_files(db: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, FileFacts]:
    """Facts of these audio files (any status), keyed by id; ids that don't exist are left out. One query."""
    from sonara.services.quality.analysis import ALGORITHM_VERSION

    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    out: dict[uuid.UUID, FileFacts] = {}
    for start in range(0, len(wanted), 500):
        rows = db.execute(
            select(AudioFile, AudioAnalysisResult)
            .outerjoin(AudioAnalysisResult, AudioAnalysisResult.audio_file_id == AudioFile.id)
            .where(AudioFile.id.in_(wanted[start : start + 500]))
        ).all()
        for audio, analysis in rows:
            out[audio.id] = from_row(audio, analysis, algorithm_version=ALGORITHM_VERSION)
    return out


def for_track(db: Session, track_id: uuid.UUID, *, include_retired: bool = False) -> list[FileFacts]:
    """Facts of a track's files (present, missing and unreadable ones; retired ones too when asked), the primary
    first, then by creation."""
    from sonara.models import Track

    track = db.get(Track, track_id)
    if track is None:
        return []
    query = select(AudioFile.id).where(AudioFile.track_id == track_id)
    if not include_retired:
        query = query.where(AudioFile.status != "retired")
    ids = list(db.scalars(query.order_by(AudioFile.created_at, AudioFile.id)))
    facts = for_files(db, ids)
    ordered = [facts[i] for i in ids if i in facts]
    ordered.sort(key=lambda f: f.audio_file_id != track.primary_audio_file_id)
    return ordered


def verified_lossless(facts: FileFacts) -> bool:
    """Decisions 5: a lossless codec confirmed by a decode (not the extension or a header), integrity ok at partial
    decode or deeper, and authenticity "no suspicious indicators" or "confirmed by reliable source evidence" (a
    manager's override counts and is recorded). Never with YouTube provenance."""
    if facts.lossless.value is not True or facts.lossless_basis != "decoded":
        return False
    if facts.integrity.value != "ok" or facts.integrity_level not in DECODED_LEVELS:
        return False
    if facts.authenticity.value not in ("no_indicators", "confirmed_by_source"):
        return False
    return facts.provenance_source != "youtube"


__all__ = [
    "CLAIM_KEYS",
    "DECODED_LEVELS",
    "MEASURED_KEYS",
    "SPECTRAL_KEYS",
    "estimated_bitrate",
    "estimated_size",
    "for_files",
    "for_track",
    "from_claims",
    "from_row",
    "provider_of",
    "verified_lossless",
    "with_analysis",
]
