"""The data Sonara Quality's parts pass to each other (contracts between the Phase 36 builders).

Plain dataclasses, no database access: facts about a file (what is measured, what is only claimed by tags, headers or
a provider, what is estimated), the effective quality profile of a recording, a tier evaluation, an improvement
comparison, analysis and integrity outcomes and identity matches. Every value that matters for a decision carries its
:data:`Provenance`, so the evaluator, the UI and the history can say "measured", "claimed" or "estimated" honestly.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

Provenance = Literal["measured", "claimed", "estimated", "unknown"]
# Who said so: tags/headers read by Mutagen, FFprobe, Quality's probe, the analysis pass, a provider's metadata, an
# estimate from other values, a manager's override.
FactSource = Literal["tags", "ffprobe", "probe", "analysis", "provider", "estimate", "override", "storage"]
TierKind = Literal["preferred", "acceptable", "temporary", "emergency", "rejected"]
Compliance = Literal["preferred", "acceptable", "temporary", "below_minimum", "not_assessable", "unavailable",
                     "no_profile"]  # fmt: skip
ProfileSource = Literal[
    "track", "album", "artist", "genre", "library_root", "server", "collection", "personal"
]
DimensionKey = Literal[
    "encoding", "integrity", "authenticity", "mastering", "compatibility", "profile", "storage"
]
DimensionState = Literal["pass", "warning", "fail", "unknown", "not_applicable"]
IntegrityLevel = Literal[
    "metadata", "container", "partial_decode", "full_decode", "checksum", "comprehensive"
]
IntegrityResult = Literal["ok", "warnings", "failed", "unavailable", "skipped"]
AuthenticityVerdict = Literal["no_indicators", "possible_lossy_origin", "likely_lossy_origin", "confirmed_by_source",
                              "not_assessable"]  # fmt: skip
MatchVerdict = Literal["same", "different", "review"]
MasteringVerdict = Literal["same", "different", "unknown"]


@dataclass(frozen=True, slots=True)
class Fact[T]:
    """One value with where it came from. ``value`` None means unknown (``provenance`` "unknown")."""

    value: T | None = None
    provenance: Provenance = "unknown"
    source: FactSource | None = None
    confidence: float | None = None  # heuristics only (0-1)

    @property
    def known(self) -> bool:
        return self.value is not None and self.provenance != "unknown"

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"value": self.value, "provenance": self.provenance}
        if self.source is not None:
            out["source"] = self.source
        if self.confidence is not None:
            out["confidence"] = self.confidence
        return out


def unknown[T]() -> Fact[T]:
    return Fact()


@dataclass(slots=True)
class FileFacts:
    """What Sonara knows about one asset (an ``audio_files`` row, a staged file or a provider candidate), for the
    evaluator (``tiers.evaluate``), the improvement rule (``improve.compare``), the comparison view and history.

    Built by :func:`sonara.services.quality.facts.for_files` (rows), :func:`~sonara.services.quality.facts.from_claims`
    (a candidate's provider metadata) and :func:`~sonara.services.quality.facts.with_analysis` (overlaying an analysis
    outcome). ``lossless`` is "claimed" when it rests on the codec name or a header and "measured" when a decode
    confirmed it (``lossless_basis``). ``authenticity`` is the verdict (an override has source "override").
    ``provenance_source`` is where the bytes came from: the provider of ``audio_files.source_key`` ("youtube" …),
    "inbox", "upload" or None for files found by a scan."""

    audio_file_id: uuid.UUID | None = None
    track_id: uuid.UUID | None = None
    status: str | None = None  # audio_files.status; None for a candidate or a staged file
    codec: Fact[str] = field(default_factory=unknown)
    codec_profile: Fact[str] = field(default_factory=unknown)
    container: Fact[str] = field(default_factory=unknown)
    bitrate_kbps: Fact[int] = field(default_factory=unknown)
    bitrate_mode: Fact[str] = field(default_factory=unknown)
    sample_rate_hz: Fact[int] = field(default_factory=unknown)
    bit_depth: Fact[int] = field(default_factory=unknown)
    effective_bit_depth: Fact[int] = field(default_factory=unknown)
    channels: Fact[int] = field(default_factory=unknown)
    channel_layout: Fact[str] = field(default_factory=unknown)
    duration_ms: Fact[int] = field(default_factory=unknown)
    size_bytes: Fact[int] = field(default_factory=unknown)
    encoder: Fact[str] = field(default_factory=unknown)
    lossless: Fact[bool] = field(default_factory=unknown)
    lossless_basis: str | None = None  # codec | header | decoded
    integrity: Fact[str] = field(default_factory=unknown)  # audio_files.integrity_status
    integrity_level: str | None = None
    authenticity: Fact[str] = field(default_factory=unknown)
    spectral_cutoff_hz: Fact[int] = field(default_factory=unknown)
    integrated_lufs: Fact[float] = field(default_factory=unknown)
    loudness_range_lu: Fact[float] = field(default_factory=unknown)
    true_peak_dbtp: Fact[float] = field(default_factory=unknown)
    provenance_source: str | None = None
    media_version: str | None = None
    analysis_version: int | None = None  # audio_analysis_results.algorithm_version, when analysed
    analysis_current: bool = False  # analysed at the file's current media_version and algorithm version

    def to_json(self) -> dict[str, Any]:
        """A JSON-safe snapshot (history ``before``/``after``, comparison, candidate ``measured``)."""
        out: dict[str, Any] = {
            "audio_file_id": str(self.audio_file_id) if self.audio_file_id else None,
            "track_id": str(self.track_id) if self.track_id else None,
            "status": self.status,
            "lossless_basis": self.lossless_basis,
            "integrity_level": self.integrity_level,
            "provenance_source": self.provenance_source,
            "media_version": self.media_version,
            "analysis_version": self.analysis_version,
            "analysis_current": self.analysis_current,
        }
        for name in FACT_FIELDS:
            out[name] = getattr(self, name).to_json()
        return out

    def summary(self) -> dict[str, Any]:
        """The quality characteristics history keeps (§52.33 "previous and new quality characteristics"): plain
        values only."""
        return {name: getattr(self, name).value for name in SUMMARY_FIELDS}


FACT_FIELDS = ("codec", "codec_profile", "container", "bitrate_kbps", "bitrate_mode", "sample_rate_hz", "bit_depth",
               "effective_bit_depth", "channels", "channel_layout", "duration_ms", "size_bytes", "encoder",
               "lossless", "integrity", "authenticity", "spectral_cutoff_hz", "integrated_lufs",
               "loudness_range_lu", "true_peak_dbtp")  # fmt: skip
SUMMARY_FIELDS = ("codec", "codec_profile", "bitrate_kbps", "sample_rate_hz", "bit_depth", "channels", "lossless",
                  "size_bytes", "duration_ms", "integrity", "authenticity")  # fmt: skip


@dataclass(frozen=True, slots=True)
class EffectiveProfile:
    """The quality profile that applies to a recording (``profiles.effective``), resolved whole (decisions 2):
    track → album → artist (primary) → genre → library root → server default. ``settings`` is the validated settings
    document (``profiles.validate_settings``). ``source`` None with ``profile_id`` None: no profile applies (status
    ``no_profile``, "Not applicable"). ``shared`` is whether it came from a shared level and may drive shared
    replacement (personal and collection profiles only drive compliance display and requests, decisions 3).
    ``limited`` names settings the server's limits override (``("replace_without_backup",)`` while it isn't
    allowed), like Collections' ``limit_acquisition``."""

    profile_id: uuid.UUID | None
    name: str | None
    version: int | None
    settings: dict[str, Any]
    source: ProfileSource | None
    shared: bool = True
    limited: tuple[str, ...] = ()

    @classmethod
    def none(cls) -> EffectiveProfile:
        return cls(profile_id=None, name=None, version=None, settings={}, source=None)


@dataclass(frozen=True, slots=True)
class TierMatch:
    key: str
    label: str
    rank: int  # 0 = the first (best) tier of the profile
    kind: TierKind


@dataclass(frozen=True, slots=True)
class DimensionResult:
    """One dimension of an assessment (§52.9): its state, the provenance of what decided it and plain reasons.
    ``codes`` are stable machine codes ("bitrate_below_floor", "suspected_transcode", "integrity_unknown" …)."""

    key: DimensionKey
    state: DimensionState
    provenance: Provenance = "unknown"
    reasons: tuple[str, ...] = ()
    codes: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"state": self.state, "provenance": self.provenance, "reasons": list(self.reasons),
                "codes": list(self.codes)}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Evaluation:
    """The result of ``tiers.evaluate(facts, profile)`` (pure). ``tier`` is the first tier the facts satisfy (None:
    none, or not assessable). ``compliance`` is what ``recording_quality_status.compliance`` stores; missing facts give
    ``not_assessable`` (never a pass, never "corrupt"). ``desired`` is the tier the profile wants (its first preferred
    tier, or the status row's ``desired_tier_rank``)."""

    profile_id: uuid.UUID | None
    profile_version: int | None
    tier: TierMatch | None
    desired: TierMatch | None
    compliance: Compliance
    assessable: bool
    dimensions: tuple[DimensionResult, ...] = ()
    reasons: tuple[str, ...] = ()

    @property
    def temporary(self) -> bool:
        return self.tier is not None and self.tier.kind in ("temporary", "emergency")

    def dimensions_json(self) -> dict[str, Any]:
        """What ``recording_quality_status.dimensions`` stores."""
        return {d.key: d.to_json() for d in self.dimensions}


@dataclass(frozen=True, slots=True)
class Improvement:
    """``improve.compare(current, candidate, profile)`` (§52.17). ``eligible`` only when the candidate is a real
    improvement under the profile: a better tier (``tier_steps`` > 0) or, within one codec, a large enough bitrate
    step. A higher bitrate, sample rate or bit depth alone never is; lossy-to-lossless conversion never is; another
    mastering never is by itself. ``requires_approval``: a person must approve (cross-mastering, low confidence,
    profile setting)."""

    eligible: bool
    tier_steps: int | None = None
    requires_approval: bool = False
    reasons: tuple[str, ...] = ()
    codes: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"eligible": self.eligible, "tier_steps": self.tier_steps, "requires_approval": self.requires_approval,
                "reasons": list(self.reasons), "codes": list(self.codes)}  # fmt: skip


@dataclass(slots=True)
class ProbeResult:
    """``probe.probe_file(path)`` (QA): cheap header facts, no decoding. ``unsupported`` explains a format Sonara
    can't play or analyse; ``extension_mismatch`` names the real container when the extension lies (never renamed)."""

    codec: str | None = None
    container: str | None = None
    codec_profile: str | None = None
    bitrate_mode: str | None = None
    encoder: str | None = None
    channel_layout: str | None = None
    lossless: bool | None = None
    lossless_basis: str | None = None  # "header" when the probe decided it
    flac_md5: str | None = None  # STREAMINFO MD5 (hex), None when absent or all zeros
    header_samples: int | None = None
    extension_mismatch: str | None = None
    unsupported: str | None = None


@dataclass(slots=True)
class AnalysisOutcome:
    """``analysis.analyze_path(path)`` (QA): one native-rate pass. The dict shapes are the ``audio_analysis_results``
    columns; the keys :mod:`sonara.services.quality.facts` reads are listed there (``MEASURED_KEYS``,
    ``SPECTRAL_KEYS``)."""

    status: Literal["ok", "failed", "deferred"]
    algorithm_version: int
    measured: dict[str, Any] = field(default_factory=dict)
    spectral: dict[str, Any] = field(default_factory=dict)
    claims: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    authenticity: AuthenticityVerdict | None = None
    authenticity_confidence: float | None = None
    authenticity_signals: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    elapsed_ms: int | None = None


@dataclass(frozen=True, slots=True)
class IntegrityOutcome:
    """``integrity.verify`` / ``integrity.verify_staged`` (QA). ``unavailable``: the bytes couldn't be read now (an
    outage, a local ``OSError``): never corruption, never a reason to replace anything."""

    level: IntegrityLevel
    result: IntegrityResult
    failure: str | None = None
    detail: str | None = None
    decoder_messages: int | None = None
    measured_duration_ms: int | None = None
    header_duration_ms: int | None = None
    check_id: uuid.UUID | None = None  # the audio_integrity_checks row, once recorded

    @property
    def passed(self) -> bool:
        return self.result in ("ok", "warnings")


@dataclass(frozen=True, slots=True)
class MatchResult:
    """``verify.identity`` (before a download, on claims) and ``verify.staged`` (after, on the measured file) (QU).
    ``verdict`` "review" for low confidence or conflicts; ``mastering`` "unknown" when either side isn't analysed
    (QD23), which always needs approval."""

    verdict: MatchVerdict
    confidence: float
    mastering: MasteringVerdict = "unknown"
    method: str | None = None  # "fingerprint", "isrc", "musicbrainz", "title_duration", "user" …
    reasons: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "confidence": self.confidence, "mastering": self.mastering,
                "method": self.method, "reasons": list(self.reasons)}  # fmt: skip


__all__ = [
    "FACT_FIELDS",
    "SUMMARY_FIELDS",
    "AnalysisOutcome",
    "AuthenticityVerdict",
    "Compliance",
    "DimensionKey",
    "DimensionResult",
    "DimensionState",
    "EffectiveProfile",
    "Evaluation",
    "Fact",
    "FactSource",
    "FileFacts",
    "Improvement",
    "IntegrityLevel",
    "IntegrityOutcome",
    "IntegrityResult",
    "MasteringVerdict",
    "MatchResult",
    "MatchVerdict",
    "ProbeResult",
    "ProfileSource",
    "Provenance",
    "TierKind",
    "TierMatch",
    "unknown",
]
