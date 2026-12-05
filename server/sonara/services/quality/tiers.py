"""QP: the evaluator (§52.9, §52.11). Pure functions over :class:`~.types.FileFacts` and
:class:`~.types.EffectiveProfile`; QU, QL, QS, QC and QX call them, nothing else ranks quality.

Rules every caller relies on: bitrates are compared only within a codec (any cross-codec equivalence is a labelled
guideline); missing facts give ``not_assessable`` (never a pass, never "corrupt"); claimed lossless isn't verified
lossless (``facts.verified_lossless``); a padded 24-bit file counts at its effective bit depth when measured; every
dimension says whether it was decided from measured, claimed or estimated facts.

How a profile is read (``profiles.validate_settings`` documents the shape): its ordered ``tiers`` are tried in order and
each tier's ``rules`` are alternatives (any one is enough). A condition is satisfied, violated or unknown (a fact is
missing); a rule is violated when any condition is, satisfied when all are, unknown otherwise; a tier is satisfied when
any rule is, violated when all are. The tier an asset gets is the first tier its facts *prove* (a lower bound): a better
tier that might be reached once a missing fact is known is named in the reasons. When no tier is proven and some are
unknown, the asset is ``not_assessable``; when every tier is violated it is ``below_minimum``. The fallback mode
(:data:`PERMITTED_KINDS`), the minimum tier and the integrity minimum can still put a proven tier below the minimum.
Heuristic signals (suspected lossy origin, possible upsampling) are reported with their confidence and never treated as
proof: a requirement *defined* by a heuristic ("no likely lossy-origin indicators") can be violated by it; a requirement
on the audio itself (a high sample rate) only becomes unknown when a heuristic casts doubt on it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from sonara.services.quality.facts import DECODED_LEVELS, verified_lossless
from sonara.services.quality.types import (
    Compliance,
    DimensionResult,
    DimensionState,
    EffectiveProfile,
    Evaluation,
    Fact,
    FileFacts,
    Provenance,
    TierMatch,
)

COMPLIANCE_ORDER = ("preferred", "acceptable", "temporary", "below_minimum", "not_assessable", "unavailable",
                    "no_profile")  # fmt: skip

# Codec families a tier rule can name: Sonara's codec names (``audio_files.codec``), with AAC split by profile so an
# HE-AAC file is never judged by an AAC-LC floor. An AAC file whose profile isn't known counts as "aac".
LOSSLESS_FAMILIES = (
    "flac",
    "alac",
    "pcm",
    "wavpack",
    "ape",
    "dsd",
    "wma_lossless",
    "tta",
    "tak",
    "truehd",
    "mlp",
)
LOSSY_FAMILIES = ("opus", "aac", "he_aac", "he_aac_v2", "vorbis", "mp3", "wma", "mpc", "ac3", "eac3", "dts")
CODEC_FAMILIES = (*LOSSLESS_FAMILIES, *LOSSY_FAMILIES)
CODEC_LABELS = {
    "flac": "FLAC", "alac": "ALAC", "pcm": "PCM (WAV, AIFF)", "wavpack": "WavPack", "ape": "Monkey's Audio",
    "dsd": "DSD", "wma_lossless": "WMA Lossless", "tta": "TTA", "tak": "TAK", "truehd": "Dolby TrueHD",
    "mlp": "MLP", "opus": "Opus", "aac": "AAC", "he_aac": "HE-AAC", "he_aac_v2": "HE-AAC v2", "vorbis": "Vorbis",
    "mp3": "MP3", "wma": "WMA", "mpc": "Musepack", "ac3": "Dolby Digital (AC-3)", "eac3": "Dolby Digital Plus",
    "dts": "DTS",
}  # fmt: skip
# The tier kinds each fallback mode (§52.12) accepts for an owned asset or a candidate; a proven tier of another kind
# is below the profile's minimum.
PERMITTED_KINDS: dict[str, frozenset[str]] = {
    "strict": frozenset({"preferred"}),
    "acceptable": frozenset({"preferred", "acceptable"}),
    "temporary": frozenset({"preferred", "acceptable", "temporary", "emergency"}),
    "ask": frozenset({"preferred", "acceptable", "temporary", "emergency"}),
    "best_available": frozenset({"preferred", "acceptable", "temporary", "emergency"}),
    "existing_only": frozenset({"preferred", "acceptable", "temporary", "emergency"}),
}
# A spectrum with nothing above this (measured, at this confidence or more) can't confirm a sample rate above 48 kHz.
UPSAMPLED_CUTOFF_HZ = 24_500
UPSAMPLED_CONFIDENCE = 0.7
SUSPECT = ("possible_lossy_origin", "likely_lossy_origin")
_KIND_COMPLIANCE: dict[str, Compliance] = {"preferred": "preferred", "acceptable": "acceptable",
                                           "temporary": "temporary", "emergency": "temporary"}  # fmt: skip
_UNAVAILABLE_STATUSES = ("missing", "retired", "unreadable")
_WEAKNESS: dict[str, int] = {"measured": 0, "claimed": 1, "estimated": 2, "unknown": 3}
_PROVENANCE: tuple[Provenance, ...] = ("measured", "claimed", "estimated", "unknown")

Tri = Literal[True, False] | None


# --- small helpers ------------------------------------------------------------------------------------------------


def family(facts: FileFacts) -> str | None:
    """The codec family of an asset (``aac`` split into ``he_aac``/``he_aac_v2`` when the profile says so)."""
    codec = facts.codec.value
    if not codec:
        return None
    codec = str(codec).lower()
    if codec == "aac" and facts.codec_profile.value in ("he_aac", "he_aac_v2"):
        return str(facts.codec_profile.value)
    return codec


def codec_label(name: str | None) -> str:
    if not name:
        return "Unknown format"
    return CODEC_LABELS.get(name, name.upper())


def _weakest(*provenances: Provenance) -> Provenance:
    worst = max((_WEAKNESS.get(p, 3) for p in provenances), default=3)
    return _PROVENANCE[worst]


def _kbps(value: int | float) -> str:
    return f"{round(value)} kbps"


def _khz(hz: int | float) -> str:
    text = f"{hz / 1000:.1f}".rstrip("0").rstrip(".")
    return f"{text} kHz"


def _label(fact: Fact[Any]) -> str:
    return {"measured": "measured", "claimed": "claimed", "estimated": "estimated"}.get(
        fact.provenance, "unknown"
    )


def _pct(confidence: float | None) -> str:
    return f", {round(confidence * 100)}% confidence" if confidence is not None else ""


def _bit_depth(facts: FileFacts) -> Fact[int]:
    """The bit depth that counts: the measured effective depth (a padded 24-bit file is 16-bit) over the claimed."""
    return facts.effective_bit_depth if facts.effective_bit_depth.known else facts.bit_depth


def _bitrate(facts: FileFacts) -> Fact[int]:
    """The bitrate that counts: a claimed 0 kbps (what some tags and probes report when they don't know) is unknown."""
    bitrate = facts.bitrate_kbps
    return bitrate if bitrate.known and (bitrate.value or 0) > 0 else Fact()


def _suspicion(facts: FileFacts) -> str | None:
    value = facts.authenticity.value
    return str(value) if value in SUSPECT else None


class _Check:
    """The outcome of one rule: its state, the reasons and codes behind it and the weakest provenance it used."""

    __slots__ = ("codes", "provenances", "reasons", "state")

    def __init__(self) -> None:
        self.state: Tri = True
        self.reasons: list[str] = []
        self.codes: list[str] = []
        self.provenances: list[Provenance] = []

    def fail(self, reason: str, code: str) -> None:
        self.state = False
        self.reasons.append(reason)
        self.codes.append(code)

    def unknown(self, reason: str, code: str) -> None:
        if self.state is not False:
            self.state = None
        self.reasons.append(reason)
        self.codes.append(code)

    def used(self, fact: Fact[Any]) -> None:
        if fact.known:
            self.provenances.append(fact.provenance)

    @property
    def provenance(self) -> Provenance:
        return _weakest(*self.provenances) if self.provenances else "unknown"


# --- conditions -----------------------------------------------------------------------------------------------------


def _lossless_condition(check: _Check, facts: FileFacts, wanted: bool, authenticity_min: str) -> None:
    lossless = facts.lossless
    if not lossless.known:
        check.unknown("Whether it's lossless isn't known.", "lossless_unknown")
        return
    check.used(lossless)
    if not wanted:
        if lossless.value:
            check.fail("Lossless audio, and this rule is for lossy formats.", "not_lossy")
        return
    if not lossless.value:
        check.fail(f"Lossy audio ({codec_label(family(facts))}).", "lossy")
        return
    if facts.provenance_source == "youtube":
        check.fail("Came from YouTube, whose audio is always lossy: a lossless container doesn't make it lossless.",
                   "lossy_origin_provenance")  # fmt: skip
        return
    suspicion = _suspicion(facts)
    confidence = facts.authenticity.confidence
    if authenticity_min == "any":
        return
    check.used(facts.authenticity)
    if authenticity_min == "not_suspected":
        if suspicion == "likely_lossy_origin":
            check.fail(f"Likely from a lossy source (a heuristic, not proof{_pct(confidence)}); this profile doesn't "
                       "count suspected transcodes as lossless.", "suspected_transcode")  # fmt: skip
        return
    # "no_indicators": analysed and clean (or confirmed by reliable evidence)
    if facts.authenticity.value in ("no_indicators", "confirmed_by_source"):
        return
    if suspicion:
        word = "Likely" if suspicion == "likely_lossy_origin" else "Possibly"
        check.fail(f"{word} from a lossy source (a heuristic, not proof{_pct(confidence)}); this profile needs "
                   "lossless files without such signs.", "suspected_transcode")  # fmt: skip
        return
    check.unknown("Not analysed for signs of a lossy source yet.", "authenticity_unknown")


def _verified_condition(check: _Check, facts: FileFacts) -> None:
    if verified_lossless(facts):
        check.used(facts.lossless)
        return
    if facts.provenance_source == "youtube":
        check.fail("Came from YouTube: never verified lossless.", "lossy_origin_provenance")
    elif facts.lossless.known and facts.lossless.value is False:
        check.fail("Not lossless, so not verified lossless.", "lossy")
    elif facts.integrity.value == "failed":
        check.fail("Its last integrity check failed, so it isn't verified lossless.", "integrity_failed")
    elif facts.authenticity.value in SUSPECT:
        check.fail(
            "Has signs of a lossy source (a heuristic), so it isn't verified lossless.", "suspected_transcode"
        )
    else:
        check.unknown("Not verified lossless yet: that needs an analysis pass and a decode check.",
                      "verification_pending")  # fmt: skip


def _codec_condition(check: _Check, facts: FileFacts, codecs: Sequence[str]) -> None:
    name = family(facts)
    if name is None:
        check.unknown("The format isn't known.", "codec_unknown")
        return
    check.used(facts.codec)
    if name not in codecs:
        allowed = ", ".join(codec_label(c) for c in codecs)
        check.fail(f"{codec_label(name)} isn't one of this rule's formats ({allowed}).", "codec_not_allowed")


def _bitrate_condition(check: _Check, facts: FileFacts, floors: Mapping[str, Any]) -> None:
    name = family(facts)
    floor = floors.get(name) if name else None
    if floor is None:
        return  # no floor for this codec (bitrates are never compared across codecs)
    bitrate = _bitrate(facts)
    if not bitrate.known:
        check.unknown("The bitrate isn't known.", "bitrate_unknown")
        return
    check.used(bitrate)
    if int(bitrate.value or 0) < int(floor):
        check.fail(f"{_kbps(bitrate.value or 0)} ({_label(bitrate)}) is below the {_kbps(floor)} floor for "
                   f"{codec_label(name)}.", "bitrate_below_floor")  # fmt: skip


def _sample_rate_condition(check: _Check, facts: FileFacts, minimum: int | None, maximum: int | None) -> None:
    if minimum is None and maximum is None:
        return
    rate = facts.sample_rate_hz
    if not rate.known:
        check.unknown("The sample rate isn't known.", "sample_rate_unknown")
        return
    check.used(rate)
    value = int(rate.value or 0)
    if minimum is not None and value < minimum:
        check.fail(f"{_khz(value)} ({_label(rate)}) is below {_khz(minimum)}.", "sample_rate_below")
        return
    if maximum is not None and value > maximum:
        check.fail(f"{_khz(value)} ({_label(rate)}) is above {_khz(maximum)}.", "sample_rate_above")
        return
    cutoff = facts.spectral_cutoff_hz
    if (minimum is not None and minimum > 48_000 and cutoff.known and cutoff.value is not None
            and cutoff.value <= UPSAMPLED_CUTOFF_HZ and (cutoff.confidence or 0) >= UPSAMPLED_CONFIDENCE):  # fmt: skip
        check.unknown(f"No content above about {_khz(cutoff.value)} (measured spectrum{_pct(cutoff.confidence)}): "
                      f"possibly upsampled, so {_khz(value)} can't be confirmed as high resolution.",
                      "possibly_upsampled")  # fmt: skip


def _bit_depth_condition(check: _Check, facts: FileFacts, minimum: int | None, maximum: int | None) -> None:
    if minimum is None and maximum is None:
        return
    depth = _bit_depth(facts)
    if not depth.known:
        check.unknown("The bit depth isn't known.", "bit_depth_unknown")
        return
    check.used(depth)
    value = int(depth.value or 0)
    padded = (facts.effective_bit_depth.known and facts.bit_depth.known
              and (facts.bit_depth.value or 0) > value)  # fmt: skip
    if minimum is not None and value < minimum:
        if padded:
            check.fail(f"A {facts.bit_depth.value}-bit file that uses only {value} bits (measured): padded, so below "
                       f"{minimum}-bit.", "padded_bit_depth")  # fmt: skip
        else:
            check.fail(f"{value}-bit ({_label(depth)}) is below {minimum}-bit.", "bit_depth_below")
    elif maximum is not None and value > maximum:
        check.fail(f"{value}-bit ({_label(depth)}) is above {maximum}-bit.", "bit_depth_above")


def _channels_condition(check: _Check, facts: FileFacts, minimum: int | None, maximum: int | None) -> None:
    if minimum is None and maximum is None:
        return
    channels = facts.channels
    if not channels.known:
        check.unknown("The number of channels isn't known.", "channels_unknown")
        return
    check.used(channels)
    value = int(channels.value or 0)
    if minimum is not None and value < minimum:
        check.fail(f"{value} channel{'s' if value != 1 else ''} ({_label(channels)}), fewer than {minimum}.",
                   "channels_below")  # fmt: skip
    elif maximum is not None and value > maximum:
        check.fail(f"{value} channels ({_label(channels)}), more than {maximum}.", "channels_above")


def _size_condition(check: _Check, facts: FileFacts, max_mb: int | None) -> None:
    if max_mb is None:
        return
    size = facts.size_bytes
    if not size.known:
        check.unknown("The file size isn't known.", "size_unknown")
        return
    check.used(size)
    if int(size.value or 0) > max_mb * 1_000_000:
        check.fail(
            f"{(size.value or 0) / 1_000_000:.1f} MB ({_label(size)}) is over {max_mb} MB.", "size_above"
        )


def _rule(rule: Mapping[str, Any], facts: FileFacts, authenticity_min: str) -> _Check:
    check = _Check()
    codecs = rule.get("codecs") or []
    if codecs:
        _codec_condition(check, facts, codecs)
    lossless = rule.get("lossless")
    if rule.get("verified"):
        lossless = True
    if lossless is not None:
        _lossless_condition(check, facts, bool(lossless), authenticity_min)
    if rule.get("verified"):
        _verified_condition(check, facts)
    _bitrate_condition(check, facts, rule.get("min_bitrate_kbps") or {})
    _sample_rate_condition(check, facts, rule.get("min_sample_rate_hz"), rule.get("max_sample_rate_hz"))
    _bit_depth_condition(check, facts, rule.get("min_bit_depth"), rule.get("max_bit_depth"))
    _channels_condition(check, facts, rule.get("min_channels"), rule.get("max_channels"))
    _size_condition(check, facts, rule.get("max_size_mb"))
    return check


def _tier(
    tier: Mapping[str, Any], facts: FileFacts, authenticity_min: str
) -> tuple[Tri, _Check | None, list[_Check]]:
    """(state, the satisfying rule's check, every rule's check)."""
    checks = [_rule(r, facts, authenticity_min) for r in tier.get("rules") or [{}]]
    for check in checks:
        if check.state is True:
            return True, check, checks
    if all(c.state is False for c in checks):
        return False, None, checks
    return None, None, checks


def _match(tiers: Sequence[Mapping[str, Any]], rank: int) -> TierMatch:
    tier = tiers[rank]
    return TierMatch(key=str(tier.get("key")), label=str(tier.get("label") or tier.get("key")), rank=rank,
                     kind=tier.get("kind", "acceptable"))  # fmt: skip


def _rank_of(tiers: Sequence[Mapping[str, Any]], key: Any) -> int | None:
    if not key:
        return None
    for rank, tier in enumerate(tiers):
        if tier.get("key") == key:
            return rank
    return None


def desired_tier(settings: Mapping[str, Any], *, desired_rank: int | None = None) -> TierMatch | None:
    """The tier a profile wants: ``desired_rank`` when valid, else ``monitoring.target_tier``, else its first
    preferred tier (else its first tier)."""
    tiers = list(settings.get("tiers") or [])
    if not tiers:
        return None
    if (
        desired_rank is not None
        and 0 <= desired_rank < len(tiers)
        and tiers[desired_rank].get("kind") != "rejected"
    ):
        return _match(tiers, desired_rank)
    target = _rank_of(tiers, (settings.get("monitoring") or {}).get("target_tier"))
    if target is not None:
        return _match(tiers, target)
    for rank, tier in enumerate(tiers):
        if tier.get("kind") == "preferred":
            return _match(tiers, rank)
    return _match(tiers, 0)


def minimum_rank(settings: Mapping[str, Any]) -> int | None:
    """The rank of the lowest tier the profile permits (``fallback.minimum_tier``), or None (the tier kinds and the
    fallback mode decide alone)."""
    return _rank_of(list(settings.get("tiers") or []), (settings.get("fallback") or {}).get("minimum_tier"))


def fallback_mode(settings: Mapping[str, Any]) -> str:
    mode = (settings.get("fallback") or {}).get("mode") or "temporary"
    return mode if mode in PERMITTED_KINDS else "temporary"


def permitted(settings: Mapping[str, Any], match: TierMatch) -> tuple[bool, str | None]:
    """Whether a proven tier is within the profile's minimum (fallback mode and minimum tier): (ok, why not)."""
    if match.kind == "rejected":
        return False, f"“{match.label}” is a rejected tier."
    mode = fallback_mode(settings)
    if match.kind not in PERMITTED_KINDS[mode]:
        label = {"strict": "Strict quality accepts only preferred tiers",
                 "acceptable": "Acceptable alternatives accepts preferred and acceptable tiers only"}.get(mode, mode)  # fmt: skip
        return False, f"{label}; “{match.label}” is {match.kind}."
    floor = minimum_rank(settings)
    if floor is not None and match.rank > floor:
        tiers = list(settings.get("tiers") or [])
        return False, f"“{match.label}” is below the minimum tier, “{tiers[floor].get('label')}”."
    return True, None


# --- dimensions ---------------------------------------------------------------------------------------------------


def _integrity(facts: FileFacts, integrity_min: str) -> tuple[DimensionResult, Tri]:
    """The integrity dimension and whether the profile's integrity minimum is met (None: can't tell)."""
    value = facts.integrity.value
    level = facts.integrity_level
    level_text = f" at the {level.replace('_', ' ')} level" if level else ""
    if value == "failed":
        state: DimensionState = "fail"
        reasons: tuple[str, ...] = (f"The last integrity check failed{level_text} (measured).",)
        codes: tuple[str, ...] = ("integrity_failed",)
        met: Tri = integrity_min == "any"
    elif value in ("ok", "warnings"):
        state = "pass" if value == "ok" else "warning"
        reasons = (
            f"Verified{level_text}" + (" with warnings" if value == "warnings" else "") + " (measured).",
        )
        codes = ("integrity_ok",) if value == "ok" else ("integrity_warnings",)
        met = True
        if integrity_min == "decoded" and level not in DECODED_LEVELS:
            met = None
            reasons += ("This profile wants a check that decodes the audio.",)
            codes += ("integrity_level_low",)
    else:
        state = "unknown"
        reasons = ("Not verified yet." if value != "unavailable"
                   else "The last check couldn't read the file (storage unavailable; not damage).",)  # fmt: skip
        codes = ("integrity_unknown",)
        met = True if integrity_min in ("any", "not_failed") else None
    provenance: Provenance = "measured" if facts.integrity.known and value != "unavailable" else "unknown"
    return DimensionResult("integrity", state, provenance, reasons, codes), met


def _authenticity(facts: FileFacts) -> DimensionResult:
    value = facts.authenticity.value
    confidence = facts.authenticity.confidence
    override = facts.authenticity.source == "override"
    if facts.lossless.value is not True:
        return DimensionResult("authenticity", "not_applicable", "unknown",
                               ("Source authenticity concerns lossless files.",), ("not_lossless",))  # fmt: skip
    if facts.provenance_source == "youtube":
        return DimensionResult("authenticity", "fail", "claimed",
                               ("Came from YouTube, whose audio is always lossy.",), ("lossy_origin_provenance",))  # fmt: skip
    if value in ("no_indicators", "confirmed_by_source"):
        text = ("Confirmed by reliable source evidence" if value == "confirmed_by_source"
                else "No signs of a lossy source")  # fmt: skip
        who = " (a manager's verdict)." if override else f" (measured{_pct(confidence)})."
        return DimensionResult(
            "authenticity", "pass", facts.authenticity.provenance, (text + who,), (str(value),)
        )
    if value in SUSPECT:
        word = "Likely" if value == "likely_lossy_origin" else "Possibly"
        who = "a manager's verdict" if override else f"a heuristic, not proof{_pct(confidence)}"
        return DimensionResult("authenticity", "fail" if value == "likely_lossy_origin" else "warning",
                               facts.authenticity.provenance, (f"{word} from a lossy source ({who}).",), (str(value),))  # fmt: skip
    if value == "not_assessable":
        return DimensionResult("authenticity", "unknown", "measured",
                               ("The analysis couldn't judge where this audio came from.",), ("not_assessable",))  # fmt: skip
    return DimensionResult(
        "authenticity", "unknown", "unknown", ("Not analysed yet.",), ("authenticity_unknown",)
    )


def _compatibility(facts: FileFacts) -> DimensionResult:
    from sonara.services.library.streaming import playability

    codec = facts.codec.value
    if not codec:
        return DimensionResult(
            "compatibility", "unknown", "unknown", ("The format isn't known.",), ("codec_unknown",)
        )
    how = playability(str(codec))
    provenance = facts.codec.provenance
    if how == "native":
        return DimensionResult("compatibility", "pass", provenance, ("Plays directly in browsers and apps.",),
                               ("native",))  # fmt: skip
    if how == "some_browsers":
        return DimensionResult("compatibility", "warning", provenance,
                               ("Plays directly in some browsers; others get a converted stream.",), ("some_browsers",))  # fmt: skip
    return DimensionResult("compatibility", "warning", provenance,
                           ("Played through a converted stream (the file itself isn't changed).",),
                           ("requires_transcoding",))  # fmt: skip


def _storage(facts: FileFacts) -> DimensionResult:
    size = facts.size_bytes
    if not size.known:
        return DimensionResult(
            "storage", "unknown", "unknown", ("The file size isn't known.",), ("size_unknown",)
        )
    text = f"{(size.value or 0) / 1_000_000:.1f} MB ({_label(size)})"
    duration = facts.duration_ms.value
    if duration:
        text += f", about {_kbps((size.value or 0) * 8 / duration)} on average"
    return DimensionResult("storage", "pass", size.provenance, (text + ".",), ("size",))


def _mastering() -> DimensionResult:
    return DimensionResult("mastering", "not_applicable", "unknown",
                           ("Masterings are compared between assets and candidates, not judged for one file.",),
                           ("compared_elsewhere",))  # fmt: skip


# --- evaluation ---------------------------------------------------------------------------------------------------


def _not_applicable(reason: str, code: str) -> tuple[DimensionResult, ...]:
    return (DimensionResult("profile", "not_applicable", "unknown", (reason,), (code,)),)


def evaluate(facts: FileFacts, profile: EffectiveProfile, *, desired_rank: int | None = None) -> Evaluation:
    """Assess one asset against a profile: the first tier it satisfies, the desired tier (``desired_rank`` or the
    profile's first preferred tier), compliance and per-dimension results with reasons. ``profile`` without an id
    gives compliance ``no_profile``."""
    if profile.profile_id is None:
        return Evaluation(None, None, None, None, "no_profile", False,
                          _not_applicable("No quality profile applies.", "no_profile"),
                          ("No quality profile applies to this recording.",))  # fmt: skip
    settings = profile.settings or {}
    tiers = list(settings.get("tiers") or [])
    desired = desired_tier(settings, desired_rank=desired_rank)
    if facts.status in _UNAVAILABLE_STATUSES:
        word = {"missing": "missing", "retired": "retired (replaced)", "unreadable": "unreadable"}[
            facts.status or ""
        ]
        return Evaluation(profile.profile_id, profile.version, None, desired, "unavailable", False,
                          _not_applicable(f"The file is {word}.", f"file_{facts.status}"),
                          (f"The file is {word}, so it can't be assessed.",))  # fmt: skip
    authenticity_min = str(settings.get("authenticity_min") or "not_suspected")
    integrity_min = str(settings.get("integrity_min") or "not_failed")

    proven: TierMatch | None = None
    proven_check: _Check | None = None
    doubtful: list[tuple[TierMatch, list[_Check]]] = []
    violated: list[tuple[TierMatch, list[_Check]]] = []
    for rank in range(len(tiers)):
        state, check, checks = _tier(tiers[rank], facts, authenticity_min)
        match = _match(tiers, rank)
        if state is True:
            proven, proven_check = match, check
            break
        (doubtful if state is None else violated).append((match, checks))

    integrity, integrity_met = _integrity(facts, integrity_min)
    reasons: list[str] = []
    codes: list[str] = []
    compliance: Compliance
    tier: TierMatch | None = proven
    encoding_state: DimensionState
    if proven is None:
        tier = None
        if doubtful or not tiers:
            compliance, encoding_state = "not_assessable", "unknown"
            reasons.append(
                "Not enough is known to place it in a tier." if tiers else "The profile has no tiers."
            )
        else:
            compliance, encoding_state = "below_minimum", "fail"
            reasons.append("It doesn't meet any tier of the profile.")
    elif any(m.kind == "rejected" for m, _ in doubtful):
        tier, compliance, encoding_state = None, "not_assessable", "unknown"
        reasons.append("Not enough is known to rule out a rejected tier.")
    else:
        ok, why = permitted(settings, proven)
        if not ok and any(permitted(settings, m)[0] for m, _ in doubtful):
            # it might reach a better tier that the profile permits: a violation isn't proven
            tier, compliance, encoding_state = None, "not_assessable", "unknown"
            reasons.append(f"Meets “{proven.label}”, which is below the profile's minimum, but not enough is known "
                           "to rule out a better tier.")  # fmt: skip
        elif not ok:
            compliance, encoding_state = "below_minimum", "fail"
            reasons.append(f"Meets “{proven.label}”, but that's below the profile's minimum: {why}")
            codes.append("below_minimum")
        elif integrity_met is False:
            compliance, encoding_state = "below_minimum", "pass"
            reasons.append(f"Meets “{proven.label}”, but its last integrity check failed.")
        elif integrity_met is None:
            tier, compliance, encoding_state = None, "not_assessable", "pass"
            reasons.append(
                f"Meets “{proven.label}”, but the profile's integrity requirement can't be checked yet."
            )
        else:
            compliance, encoding_state = _KIND_COMPLIANCE.get(proven.kind, "acceptable"), "pass"
            reasons.append(f"Meets “{proven.label}” ({proven.kind}).")
    # what a better tier needs (doubtful tiers above the proven one), and why the best ones failed
    for match, checks in doubtful[:2]:
        missing = [r for c in checks if c.state is None for r, code in zip(c.reasons, c.codes, strict=True)
                   if code.endswith(("_unknown", "_pending")) or code == "possibly_upsampled"]  # fmt: skip
        if missing:
            reasons.append(f"Might reach “{match.label}”: {missing[0]}")
    encoding_reasons: list[str] = []
    encoding_codes: list[str] = []
    if proven_check is not None:
        encoding_reasons.append(f"Meets “{proven.label if proven else ''}”: {_describe(facts)}.")
        encoding_codes.append("tier_matched")
    for match, checks in [*violated[:2], *doubtful[:1]]:
        first = next((c for c in checks if c.reasons), None)
        if first is not None:
            encoding_reasons.append(f"Not “{match.label}”: {first.reasons[0]}")
            encoding_codes.append(first.codes[0])
    provenance: Provenance = proven_check.provenance if proven_check is not None else "unknown"
    encoding = DimensionResult("encoding", encoding_state, provenance, tuple(dict.fromkeys(encoding_reasons)),
                               tuple(dict.fromkeys(encoding_codes)))  # fmt: skip
    assessable = compliance not in ("not_assessable", "unavailable", "no_profile")
    profile_state: DimensionState = {
        "preferred": "pass",
        "acceptable": "pass",
        "temporary": "warning",
        "below_minimum": "fail",
    }.get(compliance, "unknown")  # type: ignore[assignment]
    if desired is not None and tier is not None and tier.rank > desired.rank and assessable:
        reasons.append(f"The profile wants “{desired.label}”.")
    profile_dim = DimensionResult("profile", profile_state, provenance, tuple(reasons), (compliance, *codes))
    dimensions = (encoding, integrity, _authenticity(facts), _mastering(), _compatibility(facts), profile_dim,
                  _storage(facts))  # fmt: skip
    return Evaluation(profile.profile_id, profile.version, tier, desired, compliance, assessable, dimensions,
                      tuple(reasons))  # fmt: skip


def _describe(facts: FileFacts) -> str:
    """A short technical description with provenance: "FLAC, 44.1 kHz, 16-bit (claimed)"."""
    parts = [codec_label(family(facts))]
    weakest: list[Provenance] = [facts.codec.provenance] if facts.codec.known else []
    bitrate = _bitrate(facts)
    if facts.lossless.value is not True and bitrate.known:
        parts.append(_kbps(bitrate.value or 0))
        weakest.append(bitrate.provenance)
    if facts.sample_rate_hz.known:
        parts.append(_khz(facts.sample_rate_hz.value or 0))
        weakest.append(facts.sample_rate_hz.provenance)
    depth = _bit_depth(facts)
    if facts.lossless.value is True and depth.known:
        parts.append(f"{depth.value}-bit")
        weakest.append(depth.provenance)
    return f"{', '.join(parts)} ({_weakest(*weakest) if weakest else 'unknown'})"


# --- ranking ------------------------------------------------------------------------------------------------------

_GROUP = {"preferred": 0, "acceptable": 0, "temporary": 0, "no_profile": 1, "not_assessable": 2, "below_minimum": 3,
          "unavailable": 4}  # fmt: skip


def sort_key(evaluation: Evaluation, facts: FileFacts) -> tuple[object, ...]:
    """A key that sorts better assets first under one profile (tier rank, then verified over claimed, then the
    within-codec measures). Ties keep the caller's order.

    Order: assets in a permitted tier first (by tier rank), then those without a profile, not assessable, below the
    minimum and unavailable; then verified lossless, then no sign of a lossy source (a suspected transcode never
    outranks a genuine copy in the same tier), then not known to be damaged; then, as the last tie-break inside one
    tier (where the profile says the formats are equally good), lossless before lossy and the higher bitrate."""
    group = _GROUP.get(evaluation.compliance, 4)
    rank = evaluation.tier.rank if evaluation.tier is not None else 99
    suspicion = _suspicion(facts)
    suspect = 2 if suspicion == "likely_lossy_origin" else 1 if suspicion else 0
    damaged = 1 if facts.integrity.value == "failed" else 0
    lossless = facts.lossless.value is True and suspect < 2 and facts.provenance_source != "youtube"
    return (group, rank, 0 if verified_lossless(facts) else 1, suspect, damaged, 0 if lossless else 1,
            -int(_bitrate(facts).value or 0))  # fmt: skip


def best(candidates: Sequence[FileFacts], profile: EffectiveProfile) -> tuple[FileFacts, Evaluation] | None:
    """The best present asset of several (None when there are none)."""
    present = [f for f in candidates if f.status in (None, "present")]
    if not present:
        return None
    scored = [(f, evaluate(f, profile)) for f in present]
    scored.sort(key=lambda pair: sort_key(pair[1], pair[0]))  # stable: ties keep the caller's order
    return scored[0]


def meets(evaluation: Evaluation, *, minimum: str = "acceptable") -> bool:
    """Whether an evaluation is at least ``minimum`` ("preferred", "acceptable" or "temporary") — Collections'
    ``meets_quality`` delegates here (implemented)."""
    if minimum not in ("preferred", "acceptable", "temporary"):
        raise ValueError(f"unknown minimum {minimum!r}")
    if not evaluation.assessable:
        return False
    return COMPLIANCE_ORDER.index(evaluation.compliance) <= COMPLIANCE_ORDER.index(minimum)


__all__ = [
    "CODEC_FAMILIES",
    "CODEC_LABELS",
    "COMPLIANCE_ORDER",
    "LOSSLESS_FAMILIES",
    "LOSSY_FAMILIES",
    "PERMITTED_KINDS",
    "best",
    "codec_label",
    "desired_tier",
    "evaluate",
    "fallback_mode",
    "family",
    "meets",
    "minimum_rank",
    "permitted",
    "sort_key",
]
