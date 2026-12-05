"""Sonara Quality (Phase 36), QP without a database: the profile settings schema and the officials, the evaluator
(codec-specific tiers, verified versus claimed lossless, padded and upsampled audio, unknown facts), the fallback
modes, desired and minimum tiers, the ranking and the improvement rules (§52.9-52.17)."""

from __future__ import annotations

import dataclasses
import uuid
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.library.tags import LOSSLESS_CODECS
from sonara.services.quality import improve, profiles, tiers
from sonara.services.quality.types import EffectiveProfile, Fact, FileFacts, MatchResult


def ff(codec: str | None = None, *, kbps: int | None = None, lossless: bool | None = None, rate: int | None = 44_100,
       depth: int | None = None, effective_depth: int | None = None, codec_profile: str | None = None,
       basis: str | None = None, integrity: str | None = None, level: str | None = None,
       authenticity: str | None = None, cutoff: int | None = None, cutoff_confidence: float | None = None,
       source: str | None = None, status: str = "present", size: int | None = None) -> FileFacts:  # fmt: skip
    """Facts as a library file would have them: values claimed by tags unless said otherwise."""
    if lossless is None and codec is not None:
        lossless = codec in LOSSLESS_CODECS
    return FileFacts(
        audio_file_id=uuid.uuid4(),
        status=status,
        codec=Fact(codec, "claimed", "tags") if codec else Fact(),
        codec_profile=Fact(codec_profile, "claimed", "probe") if codec_profile else Fact(),
        bitrate_kbps=Fact(kbps, "claimed", "tags") if kbps else Fact(),
        sample_rate_hz=Fact(rate, "claimed", "tags") if rate else Fact(),
        bit_depth=Fact(depth, "claimed", "tags") if depth else Fact(),
        effective_bit_depth=Fact(effective_depth, "measured", "analysis") if effective_depth else Fact(),
        channels=Fact(2, "claimed", "tags"),
        size_bytes=Fact(size, "measured", "storage") if size else Fact(),
        lossless=Fact(lossless, "measured" if basis == "decoded" else "claimed", "tags")
        if lossless is not None
        else Fact(),
        lossless_basis=basis or ("codec" if codec else None),
        integrity=Fact(integrity, "measured", "verification") if integrity else Fact(),
        integrity_level=level,
        authenticity=Fact(authenticity, "measured", "analysis", 0.9) if authenticity else Fact(),
        spectral_cutoff_hz=Fact(cutoff, "measured", "analysis", cutoff_confidence) if cutoff else Fact(),
        provenance_source=source,
    )


def verified_flac(**kw: Any) -> FileFacts:
    return ff(
        "flac", basis="decoded", integrity="ok", level="full_decode", authenticity="no_indicators", **kw
    )


def profile(tier_list: list[dict[str, Any]], **settings: Any) -> EffectiveProfile:
    data = profiles.validate_settings({"tiers": tier_list, **settings})
    return EffectiveProfile(profile_id=uuid.uuid4(), name="Test", version=1, settings=data, source="server")


def tier(key: str, kind: str, *rules: dict[str, Any]) -> dict[str, Any]:
    return {"key": key, "label": key.title(), "kind": kind, "rules": list(rules) or [{}]}


def codes(evaluation: Any, dimension: str = "encoding") -> set[str]:
    return {c for d in evaluation.dimensions if d.key == dimension for c in d.codes}


# --- the settings schema ------------------------------------------------------------------------------------------


def test_lossless_families_are_the_lossless_codecs() -> None:
    assert set(tiers.LOSSLESS_FAMILIES) == set(LOSSLESS_CODECS)
    assert not set(tiers.LOSSLESS_FAMILIES) & set(tiers.LOSSY_FAMILIES)


def test_officials_validate_and_say_what_they_rely_on() -> None:
    assert tuple(profiles.OFFICIAL) == profiles.OFFICIAL_KEYS
    for key, (name, description, data) in profiles.OFFICIAL.items():
        clean = profiles.validate_settings(data)
        assert set(clean) == set(profiles.SETTINGS_KEYS), key
        assert any(t["kind"] != "rejected" for t in clean["tiers"]), key
        assert name and description
    strict = profiles.validate_settings(profiles.OFFICIAL["strict_audiophile"][2])
    assert strict["fallback"]["mode"] == "strict" and strict["mastering"]["cross_mastering"] == "never"
    assert (
        "rare" in profiles.OFFICIAL["strict_audiophile"][1]
    )  # automatic lossless upgrades are rare, said plainly
    assert (
        "relies on" in profiles.OFFICIAL["hybrid_cloud"][1]
        and "relies on" in profiles.OFFICIAL["data_saver"][1]
    )
    assert set(profiles.COLLECTION_OFFICIALS.values()) <= set(profiles.OFFICIAL_KEYS)


def test_settings_errors_name_the_field() -> None:
    with pytest.raises(ValidationFailed) as caught:
        profiles.validate_settings({"tiers": [
            {"key": "Bad Key", "label": "x", "kind": "preferred",
             "rules": [{"codecs": ["flac", "wat"], "min_bitrate_kbps": {"flac": 900}}]},
            {"key": "lossy", "label": "Lossy", "kind": "acceptable",
             "rules": [{"codecs": ["opus"], "min_bitrate_kbps": {"mp3": 256}}]},
            {"key": "lossy", "label": "Again", "kind": "temporary", "rules": [{"codecs": ["mp3"], "lossless": True}]},
        ], "fallback": {"minimum_tier": "lossy"}, "monitoring": {"target_tier": "nope"}})  # fmt: skip
    fields = caught.value.details["fields"]  # type: ignore[index]
    assert "settings.tiers.0.key" in fields
    assert any("wat" in m for m in fields["settings.tiers.0.rules.0.codecs"])
    assert "settings.tiers.0.rules.0.min_bitrate_kbps" in fields  # a floor for a lossless format
    assert any("within a codec" in m for m in fields["settings.tiers.1.rules.0.min_bitrate_kbps"])
    assert "settings.tiers.2.key" in fields  # twice
    assert "settings.tiers.2.rules.0.lossless" in fields  # MP3 is lossy
    assert "settings.monitoring.target_tier" in fields
    with pytest.raises(ValidationFailed) as caught:
        profiles.validate_settings({"tiers": [tier("a", "rejected")]})
    assert "settings.tiers" in caught.value.details["fields"]  # type: ignore[index]
    with pytest.raises(ValidationFailed) as caught:
        profiles.validate_settings({"tiers": [tier("a", "preferred"), tier("b", "acceptable")],
                                    "fallback": {"minimum_tier": "a"}, "monitoring": {"target_tier": "b"}})  # fmt: skip
    assert "settings.monitoring.target_tier" in caught.value.details["fields"]  # type: ignore[index]
    with pytest.raises(ValidationFailed):
        profiles.validate_settings({"tiers": [tier("a", "preferred")], "unknown": 1})


def test_settings_are_stored_normalized() -> None:
    data = profiles.validate_settings({"tiers": [{"key": " Hi ", "label": " Hi-res ", "kind": "preferred",
                                                  "rules": [{"codecs": ["FLAC"], "lossless": True}]}]})  # fmt: skip
    assert data["tiers"][0]["key"] == "hi" and data["tiers"][0]["label"] == "Hi-res"
    assert data["tiers"][0]["rules"][0]["codecs"] == ["flac"]
    assert data["fallback"] == {"mode": "temporary", "minimum_tier": None}
    assert data["integrity_min"] == "not_failed" and data["authenticity_min"] == "not_suspected"
    assert profiles.validate_settings(data) == data  # idempotent


def test_default_codec_order_follows_preferred_formats() -> None:
    data = profiles.validate_settings(profiles._settings_from(["opus", "wav", "m4a", "mp3"]))
    assert data["tiers"][0]["rules"][0]["codecs"] == ["pcm"]
    assert data["tiers"][1]["rules"][0]["codecs"] == ["opus", "aac", "mp3"]
    assert list(data["tiers"][1]["rules"][0]["min_bitrate_kbps"]) == ["opus", "aac", "mp3"]
    lossy_only = profiles.validate_settings(profiles._settings_from(["mp3"]))
    assert lossy_only["tiers"][0]["rules"][0]["codecs"] == [
        "flac",
        "alac",
    ]  # a lossless tier is still offered


def test_portable_round_trip_strips_ids_and_refuses_newer_formats() -> None:
    row = profiles.QualityProfile(id=uuid.uuid4(), name="Mine", description="d", scope="personal",
                                  owner_id=uuid.uuid4(), settings=profiles.validate_settings(
                                      profiles.OFFICIAL["balanced_listener"][2]), version=3)  # fmt: skip
    portable = profiles.export_portable(row)
    assert set(portable) == {"format", "version", "name", "description", "settings"}
    assert str(row.id) not in str(portable) and str(row.owner_id) not in str(portable)
    assert profiles.parse_portable(portable) == row.settings
    with pytest.raises(ValidationFailed):
        profiles.parse_portable({**portable, "version": 99})
    with pytest.raises(ValidationFailed):
        profiles.parse_portable({**portable, "format": "sonara.collection_profile"})
    # settings this server doesn't know are ignored, not fatal
    assert (
        profiles.parse_portable({**portable, "settings": {**portable["settings"], "future": 1}})
        == row.settings
    )


# --- the evaluator ------------------------------------------------------------------------------------------------


def test_bitrate_floors_are_per_codec() -> None:
    p = profile([tier("transparent", "preferred", {"codecs": ["opus", "aac", "mp3"],
                                                   "min_bitrate_kbps": {"opus": 128, "aac": 192, "mp3": 256}}),
                 tier("any", "acceptable", {"lossless": False})])  # fmt: skip
    assert tiers.evaluate(ff("opus", kbps=160), p).tier.key == "transparent"  # type: ignore[union-attr]
    assert tiers.evaluate(ff("aac", kbps=256), p).tier.key == "transparent"  # type: ignore[union-attr]
    mp3 = tiers.evaluate(ff("mp3", kbps=192), p)
    assert mp3.tier.key == "any" and mp3.compliance == "acceptable"  # type: ignore[union-attr]
    assert "bitrate_below_floor" in codes(mp3)
    # an MP3 at a higher number than the Opus file isn't ranked above it: both meet the same tier
    best = tiers.best([ff("mp3", kbps=320), ff("opus", kbps=128)], p)
    assert best is not None and best[1].tier.key == "transparent"  # type: ignore[union-attr]


def test_opus_and_mp3_share_a_tier_and_neither_replaces_the_other() -> None:
    p = profile([tier("good", "preferred", {"codecs": ["opus"], "min_bitrate_kbps": {"opus": 96}},
                      {"codecs": ["mp3"], "min_bitrate_kbps": {"mp3": 256}}),
                 tier("lossy", "acceptable", {"lossless": False})])  # fmt: skip
    opus, mp3 = ff("opus", kbps=128), ff("mp3", kbps=320)
    assert tiers.evaluate(opus, p).tier == tiers.evaluate(mp3, p).tier
    result = improve.compare(opus, mp3, p)
    assert not result.eligible and "not_an_improvement" in result.codes
    assert "another codec" in result.reasons[-1]
    assert not improve.compare(mp3, ff("opus", kbps=160), p).eligible


def test_he_aac_is_told_apart_from_aac_lc() -> None:
    p = profile([tier("lc", "preferred", {"codecs": ["aac"], "min_bitrate_kbps": {"aac": 192}}),
                 tier("he", "temporary", {"codecs": ["he_aac", "he_aac_v2"], "min_bitrate_kbps": {"he_aac": 48}})])  # fmt: skip
    he = ff("aac", kbps=64, codec_profile="he_aac")
    assert tiers.family(he) == "he_aac"
    evaluation = tiers.evaluate(he, p)
    assert evaluation.tier.key == "he" and evaluation.compliance == "temporary"  # type: ignore[union-attr]
    assert "codec_not_allowed" in codes(evaluation)
    assert tiers.evaluate(ff("aac", kbps=256, codec_profile="lc"), p).tier.key == "lc"  # type: ignore[union-attr]


def test_claimed_lossless_isnt_verified_lossless() -> None:
    p = profile([tier("verified", "preferred", {"lossless": True, "verified": True}),
                 tier("lossless", "acceptable", {"lossless": True})])  # fmt: skip
    claimed = tiers.evaluate(ff("flac"), p)
    assert claimed.tier.key == "lossless" and claimed.compliance == "acceptable"  # type: ignore[union-attr]
    assert any("Might reach" in r for r in claimed.reasons)  # what verification would change
    assert claimed.desired.key == "verified"  # type: ignore[union-attr]
    verified = tiers.evaluate(verified_flac(), p)
    assert verified.tier.key == "verified" and verified.compliance == "preferred"  # type: ignore[union-attr]
    youtube = tiers.evaluate(ff("flac", source="youtube"), p)
    assert youtube.compliance == "below_minimum" and youtube.tier is None
    transcode = tiers.evaluate(ff("flac", authenticity="likely_lossy_origin"), p)
    assert transcode.compliance == "below_minimum"  # not_suspected: a likely transcode isn't lossless
    only_verified = profile([tier("verified", "preferred", {"verified": True})])
    pending = tiers.evaluate(ff("flac"), only_verified)
    assert pending.compliance == "not_assessable" and pending.tier is None and not pending.assessable
    assert "verification_pending" in codes(pending)


def test_padded_24_bit_and_upsampled_audio() -> None:
    p = profile([tier("hires", "preferred", {"lossless": True, "min_bit_depth": 24, "min_sample_rate_hz": 88_200}),
                 tier("cd", "acceptable", {"lossless": True})])  # fmt: skip
    padded = tiers.evaluate(ff("flac", depth=24, effective_depth=16, rate=96_000), p)
    assert padded.tier.key == "cd" and "padded_bit_depth" in codes(padded)  # type: ignore[union-attr]
    upsampled = tiers.evaluate(ff("flac", depth=24, effective_depth=24, rate=96_000, cutoff=21_000,
                                  cutoff_confidence=0.9), p)  # fmt: skip
    assert upsampled.tier.key == "cd"  # type: ignore[union-attr]
    assert any("upsampled" in r for r in upsampled.reasons)  # possibly upsampled: doubtful, never proof
    genuine = tiers.evaluate(ff("flac", depth=24, effective_depth=24, rate=96_000, cutoff=45_000,
                                cutoff_confidence=0.9), p)  # fmt: skip
    assert genuine.tier.key == "hires"  # type: ignore[union-attr]
    unsure = tiers.evaluate(ff("flac", depth=24, effective_depth=24, rate=96_000, cutoff=21_000,
                               cutoff_confidence=0.4), p)  # fmt: skip
    assert unsure.tier.key == "hires"  # a low-confidence measurement doesn't demote anything  # type: ignore[union-attr]


def test_unknown_facts_are_not_assessable() -> None:
    p = profile([tier("good", "preferred", {"codecs": ["opus"], "min_bitrate_kbps": {"opus": 128}}),
                 tier("ok", "acceptable", {"codecs": ["mp3"], "min_bitrate_kbps": {"mp3": 192}})])  # fmt: skip
    nothing = tiers.evaluate(ff(None, rate=None), p)
    assert nothing.compliance == "not_assessable" and nothing.tier is None and not nothing.assessable
    no_bitrate = tiers.evaluate(ff("opus"), p)
    assert no_bitrate.compliance == "not_assessable" and "bitrate_unknown" in codes(no_bitrate)
    assert tiers.evaluate(ff("opus", status="missing"), p).compliance == "unavailable"
    assert tiers.evaluate(ff("opus", kbps=160), EffectiveProfile.none()).compliance == "no_profile"
    # a known failure isn't "unknown": an MP3 at 128 kbps is below every tier
    assert tiers.evaluate(ff("mp3", kbps=128), p).compliance == "below_minimum"


def test_a_doubtful_rejected_tier_keeps_it_not_assessable() -> None:
    p = profile([tier("hq", "preferred", {"codecs": ["opus"], "min_bitrate_kbps": {"opus": 128}}),
                 tier("tiny", "rejected", {"max_size_mb": 2}), tier("rest", "acceptable")])  # fmt: skip
    assert tiers.evaluate(ff("opus", kbps=64), p).compliance == "not_assessable"  # its size isn't known
    assert tiers.evaluate(ff("opus", kbps=64, size=5_000_000), p).compliance == "acceptable"
    assert tiers.evaluate(ff("opus", kbps=64, size=1_000_000), p).compliance == "below_minimum"


def test_integrity_requirements() -> None:
    p = profile([tier("any", "preferred")], integrity_min="decoded")
    assert tiers.evaluate(ff("flac", integrity="ok", level="full_decode"), p).compliance == "preferred"
    assert tiers.evaluate(ff("flac", integrity="ok", level="container"), p).compliance == "not_assessable"
    assert tiers.evaluate(ff("flac"), p).compliance == "not_assessable"
    assert (
        tiers.evaluate(ff("flac", integrity="failed", level="full_decode"), p).compliance == "below_minimum"
    )
    lenient = profile([tier("any", "preferred")])
    assert tiers.evaluate(ff("flac"), lenient).compliance == "preferred"  # unknown integrity isn't a failure
    assert tiers.evaluate(ff("flac", integrity="failed"), lenient).compliance == "below_minimum"


# --- fallback modes, desired and minimum --------------------------------------------------------------------------


LADDER = [tier("lossless", "preferred", {"lossless": True}),
          tier("high", "acceptable", {"codecs": ["opus", "mp3"], "min_bitrate_kbps": {"opus": 128, "mp3": 256}}),
          tier("low", "temporary", {"codecs": ["opus", "mp3"]}),
          tier("last", "emergency", {})]  # fmt: skip


@pytest.mark.parametrize(("mode", "high", "low"), [
    ("strict", "below_minimum", "below_minimum"),
    ("acceptable", "acceptable", "below_minimum"),
    ("temporary", "acceptable", "temporary"),
    ("ask", "acceptable", "temporary"),
    ("best_available", "acceptable", "temporary"),
    ("existing_only", "acceptable", "temporary"),
])  # fmt: skip
def test_fallback_modes(mode: str, high: str, low: str) -> None:
    p = profile(LADDER, fallback={"mode": mode})
    assert tiers.evaluate(ff("flac"), p).compliance == "preferred"
    assert tiers.evaluate(ff("opus", kbps=160), p).compliance == high
    assert tiers.evaluate(ff("mp3", kbps=128), p).compliance == low
    emergency = tiers.evaluate(ff("wma", kbps=64), p)
    assert emergency.compliance == ("below_minimum" if mode in ("strict", "acceptable") else "temporary")
    assert emergency.tier.kind == "emergency"  # type: ignore[union-attr]


def test_a_violation_needs_proof() -> None:
    p = profile(LADDER, fallback={"mode": "acceptable"})
    # an Opus file of unknown bitrate meets "low" (not permitted) but might meet "high" (permitted)
    unknown = tiers.evaluate(ff("opus"), p)
    assert (
        unknown.compliance == "not_assessable"
        and unknown.tier is None
        and "bitrate_unknown" in codes(unknown)
    )
    zero = dataclasses.replace(ff("opus"), bitrate_kbps=Fact(0, "claimed", "tags"))
    assert tiers.evaluate(zero, p).compliance == "not_assessable"  # a claimed 0 kbps is unknown
    assert tiers.evaluate(ff("opus", kbps=96), p).compliance == "below_minimum"
    # when no better tier is permitted either, the violation stands
    strict = profile(LADDER, fallback={"mode": "strict"})
    assert tiers.evaluate(ff("opus"), strict).compliance == "below_minimum"


def test_ask_needs_approval_and_existing_only_keeps_what_is_owned() -> None:
    ask = profile(LADDER, fallback={"mode": "ask"})
    result = improve.compare(None, ff("mp3", kbps=128), ask)
    assert result.eligible and result.requires_approval and "ask_before_fallback" in result.codes
    existing = profile(LADDER, fallback={"mode": "existing_only"})
    owned = ff("mp3", kbps=128)
    assert not improve.compare(
        owned, ff("opus", kbps=160), existing
    ).eligible  # better, but not the desired tier
    assert improve.compare(owned, verified_flac(), existing).eligible


def test_desired_and_minimum_are_independent() -> None:
    p = profile(
        LADDER, fallback={"mode": "temporary", "minimum_tier": "high"}, monitoring={"target_tier": "high"}
    )
    high = tiers.evaluate(ff("opus", kbps=160), p)
    assert high.compliance == "acceptable" and high.desired.key == "high"  # type: ignore[union-attr]
    assert not any("wants" in r for r in high.reasons)  # it is at the desired tier
    low = tiers.evaluate(ff("mp3", kbps=128), p)
    assert low.compliance == "below_minimum" and low.tier.key == "low"  # type: ignore[union-attr]
    # the desired tier moves without changing compliance
    wants_more = profile(LADDER, fallback={"mode": "temporary", "minimum_tier": "high"},
                         monitoring={"target_tier": "lossless"})  # fmt: skip
    again = tiers.evaluate(ff("opus", kbps=160), wants_more)
    assert again.compliance == "acceptable" and again.desired.key == "lossless"  # type: ignore[union-attr]
    assert any("wants" in r for r in again.reasons)
    assert tiers.evaluate(ff("opus", kbps=160), p, desired_rank=0).desired.key == "lossless"  # type: ignore[union-attr]


# --- ranking --------------------------------------------------------------------------------------------------------


def test_best_prefers_verified_and_demotes_suspected_transcodes() -> None:
    p = profile([tier("lossless", "preferred", {"lossless": True}), tier("lossy", "acceptable")],
                authenticity_min="any")  # fmt: skip
    suspect = ff("flac", authenticity="likely_lossy_origin", kbps=900)
    clean = ff("flac", kbps=700)
    verified = verified_flac(kbps=600)
    found = tiers.best([suspect, clean, verified], p)
    assert found is not None and found[0] is verified
    found = tiers.best([suspect, clean], p)
    assert (
        found is not None and found[0] is clean
    )  # same tier: a suspected transcode never outranks a genuine copy
    assert tiers.best([ff("flac", status="missing")], p) is None
    found = tiers.best([ff("flac", status="retired"), ff("mp3", kbps=320)], p)
    assert found is not None and found[0].codec.value == "mp3"


# --- improvement rules ----------------------------------------------------------------------------------------------


def test_improvement_rules() -> None:
    p = profile(LADDER)
    mp3_128, mp3_320 = ff("mp3", kbps=128), ff("mp3", kbps=320)
    better = improve.compare(mp3_128, verified_flac(), p)
    assert better.eligible and better.tier_steps == 2 and "better_tier" in better.codes
    assert improve.compare(ff("opus", kbps=192), ff("opus", kbps=160), p).eligible is False
    worse = improve.compare(verified_flac(), mp3_320, p)
    assert not worse.eligible and "worse_tier" in worse.codes
    # lossy-to-lossless conversion is never an improvement
    assert "lossy_origin" in improve.compare(mp3_128, ff("flac", source="youtube"), p).codes
    assert (
        "lossy_origin" in improve.compare(mp3_128, ff("flac", authenticity="possible_lossy_origin"), p).codes
    )
    # within one codec, the bitrate step must reach the profile's threshold
    low = ff("mp3", kbps=96)
    assert improve.compare(
        low, ff("mp3", kbps=192), profile(LADDER, improvement={"bitrate_step_pct": 50})
    ).eligible
    small = improve.compare(ff("mp3", kbps=200), ff("mp3", kbps=240), p)
    assert not small.eligible and "step" in small.reasons[-1]
    # a higher sample rate alone isn't better
    rate = improve.compare(ff("flac", rate=44_100), ff("flac", rate=96_000), p)
    assert not rate.eligible and "sample rate" in rate.reasons[-1]
    # tier steps
    strict_steps = profile(LADDER, improvement={"min_tier_steps": 2})
    assert "below_tier_step" in improve.compare(mp3_128, ff("opus", kbps=160), strict_steps).codes
    assert improve.compare(mp3_128, verified_flac(), strict_steps).eligible
    # a confirmed defect removed, inside the same tier
    fixed = improve.compare(
        ff("flac", integrity="failed"), ff("flac", integrity="ok", level="full_decode"), p
    )
    assert fixed.eligible and "integrity_fixed" in fixed.codes
    # profile approval, no profile, nothing owned, not assessable candidates
    approval = improve.compare(
        mp3_128, verified_flac(), profile(LADDER, improvement={"require_approval": True})
    )
    assert approval.eligible and approval.requires_approval
    assert not improve.compare(mp3_128, verified_flac(), EffectiveProfile.none()).eligible
    assert improve.compare(None, mp3_320, p).eligible
    no_catch_all = profile(LADDER[:3])  # the "last" tier's empty rule accepts anything, even unknown facts
    assert "candidate_not_assessable" in improve.compare(mp3_128, ff(None, rate=None), no_catch_all).codes


def test_identity_and_mastering_come_first() -> None:
    p = profile(LADDER)
    current, candidate = ff("mp3", kbps=128), verified_flac()

    def match(verdict: str, mastering: str) -> MatchResult:
        return MatchResult(verdict=verdict, confidence=0.9, mastering=mastering)  # type: ignore[arg-type]

    assert (
        "different_recording"
        in improve.compare(current, candidate, p, match=match("different", "same")).codes
    )
    review = improve.compare(current, candidate, p, match=match("review", "same"))
    assert review.eligible and review.requires_approval
    other = improve.compare(current, candidate, p, match=match("same", "different"))
    assert other.eligible and other.requires_approval and "different_mastering" in other.codes
    never = profile(LADDER, mastering={"cross_mastering": "never"})
    assert not improve.compare(current, candidate, never, match=match("same", "different")).eligible
    unknown = improve.compare(current, candidate, p, match=match("same", "unknown"))
    assert unknown.requires_approval and "mastering_unknown" in unknown.codes
    same = improve.compare(current, candidate, p, match=match("same", "same"))
    assert same.eligible and not same.requires_approval


def test_claims_are_labelled_as_claims() -> None:
    from sonara.services.quality import facts

    claimed = facts.from_claims({"codec": "flac", "provider": "qobuz"})
    result = improve.compare(ff("mp3", kbps=128), claimed, profile(LADDER))
    assert result.eligible and "claims" in result.reasons[-1]
