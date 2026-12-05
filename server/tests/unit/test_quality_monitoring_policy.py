"""Sonara Quality (Phase 36), QU with QP's real profiles, evaluator and improvement rule, without a database: the
monitoring settings a shared profile gives a recording (a personal profile gives none), the per-recording attempt cap,
what counts as a significant improvement under ``significant_only``, how a candidate's state follows the policy and
the mastering preference, and the mastering preference inside one tier when ranking acquisition sources."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

from sonara.services.quality import candidates, facts, improve, policy, profiles
from sonara.services.quality.types import EffectiveProfile, MatchResult

LADDER = [
    {"key": "lossless", "label": "Lossless", "kind": "preferred", "rules": [{"lossless": True}]},
    {"key": "high", "label": "High lossy", "kind": "acceptable",
     "rules": [{"codecs": ["mp3", "opus"], "min_bitrate_kbps": {"mp3": 256, "opus": 128}}]},
    {"key": "low", "label": "Low lossy", "kind": "temporary", "rules": [{"codecs": ["mp3", "opus"]}]},
]  # fmt: skip


def _profile(*, shared: bool = True, **settings: Any) -> EffectiveProfile:
    validated = profiles.validate_settings({"tiers": LADDER, **settings})
    return EffectiveProfile(profile_id=uuid.uuid4(), name="House", version=1, settings=validated,
                            source="server" if shared else "personal", shared=shared)  # fmt: skip


def test_a_shared_profile_gives_its_monitoring_settings_and_a_personal_one_none() -> None:
    shared = _profile(monitoring={"enabled": True, "policy": "stop_on_acceptable", "max_attempts": 3},
                      mastering={"preference": "original"}, improvement={"min_tier_steps": 2})  # fmt: skip
    got = policy.of(shared)
    assert (got.profile_id, got.enabled, got.policy, got.max_attempts, got.preference, got.min_tier_steps) == (
        shared.profile_id, True, "stop_on_acceptable", 3, "original", 2)  # fmt: skip
    assert got.watches and policy.attempt_cap(got, 10) == 3
    # the defaults: monitoring off, until the desired tier, the server's attempt cap, the current mastering kept
    plain = policy.of(_profile())
    assert (plain.enabled, plain.policy, plain.max_attempts, plain.preference) == (False, "until_preferred", None,
                                                                                    "keep_current")  # fmt: skip
    assert not plain.watches and policy.attempt_cap(plain, 10) == 10
    # "never" doesn't watch even with monitoring on
    assert not policy.of(_profile(monitoring={"enabled": True, "policy": "never"})).watches
    # a personal profile (or no profile) never drives shared monitoring
    personal = _profile(shared=False, monitoring={"enabled": True})
    assert policy.of(personal) == policy.DEFAULT and not policy.of(EffectiveProfile.none()).watches


def _facts(**claims: Any) -> Any:
    return facts.from_claims({"provider": "internet_archive", **claims})


SAME_MASTERING = MatchResult("same", 0.97, "same", "title_duration")


def test_significant_means_enough_tiers_better_or_a_repair() -> None:
    profile = _profile(improvement={"min_tier_steps": 1, "bitrate_step_pct": 50})
    current = _facts(codec="mp3", bitrate_kbps=128, sample_rate_hz=44100)
    flac = improve.compare(current, _facts(codec="flac", lossless=True, sample_rate_hz=44100), profile,
                           match=SAME_MASTERING).to_json()  # fmt: skip
    bigger = improve.compare(current, _facts(codec="mp3", bitrate_kbps=224, sample_rate_hz=44100), profile,
                             match=SAME_MASTERING).to_json()  # fmt: skip
    assert flac["eligible"] and "better_tier" in flac["codes"] and policy.significant(flac)
    # the same tier, only a bigger bitrate in the same codec: eligible, but not significant
    assert bigger["eligible"] and bigger["codes"] == ["bitrate_step"] and not policy.significant(bigger)
    assert not policy.significant({"eligible": False, "codes": ["better_tier"]}) and not policy.significant(
        None
    )
    # two tiers wanted: one tier better isn't eligible at all
    strict = _profile(improvement={"min_tier_steps": 2})
    high = improve.compare(current, _facts(codec="mp3", bitrate_kbps=320, sample_rate_hz=44100), strict,
                           match=SAME_MASTERING).to_json()  # fmt: skip
    assert not high["eligible"] and "below_tier_step" in high["codes"]


def _assessed(**extra: Any) -> dict[str, Any]:
    return {"assessed": True, "eligible": True, "requires_approval": False, "fallback_mode": "temporary",
            "tier": {"key": "low", "rank": 2, "kind": "temporary"}, "reasons": ["why"], "codes": ["bitrate_step"],
            "significant": False, **extra}  # fmt: skip


def test_states_follow_significant_only_and_the_mastering_preference() -> None:
    decide, row = candidates._decide, SimpleNamespace(source="provider")
    assert decide(row, SAME_MASTERING, _assessed(), force_review=False)[0] == "found"
    state, why, _ = decide(
        row, SAME_MASTERING, _assessed(monitoring_policy="significant_only"), force_review=False
    )
    assert state == "excluded" and why is not None and why.startswith("Not a significant improvement")
    assert decide(row, SAME_MASTERING, _assessed(monitoring_policy="significant_only", significant=True),
                  force_review=False)[0] == "found"  # fmt: skip
    # QP's codes name why a person must approve
    unknown = _assessed(requires_approval=True, codes=["mastering_unknown", "better_tier"])
    assert decide(row, SAME_MASTERING, unknown, force_review=False)[2] == "mastering_unknown"
    assert decide(row, SAME_MASTERING, _assessed(requires_approval=True, codes=["profile_requires_approval"]),
                  force_review=False)[2] == "profile"  # fmt: skip
    # the mastering preference: known unwanted while the current file is the wanted one → set aside
    note = "It's a remaster; the profile prefers the original mastering, which the current file is."
    state, why, _ = decide(row, SAME_MASTERING, _assessed(), force_review=False,
                           preference={"effect": "exclude", "note": note})  # fmt: skip
    assert (state, why) == ("excluded", note)
    # the preferred mastering, or an unwanted one while the current file is unknown: a person decides, never automatic
    for effect in ("preferred", "review"):
        state, why, reason = decide(row, SAME_MASTERING, _assessed(), force_review=False,
                                    preference={"effect": effect, "note": f"note {effect}"})  # fmt: skip
        assert (state, why, reason) == ("review", f"note {effect}", "mastering_different")
    # nothing known: the decision is unchanged
    assert decide(row, SAME_MASTERING, _assessed(), force_review=False,
                  preference={"effect": "none", "note": "unknown"})[0] == "found"  # fmt: skip


def _found(title: str) -> dict[str, Any]:
    return {"provider": "internet_archive", "title": title, "authorized": True, "score": 95,
            "claims": {"codec": "flac", "lossless": True, "sample_rate_hz": 44100, "provider": "internet_archive"}}  # fmt: skip


def test_ranking_puts_the_preferred_mastering_first_inside_a_tier() -> None:
    remaster, plain = _found("Night Drive (2015 Remaster)"), _found("Night Drive")
    low = {
        **_found("Night Drive"),
        "claims": {"codec": "mp3", "bitrate_kbps": 128, "provider": "internet_archive"},
    }

    def order(preference: str) -> list[str]:
        ranked = candidates.rank_found([low, remaster, plain], _profile(mastering={"preference": preference}))
        return [str(e["title"]) + (" mp3" if e is low else "") for e, _ in ranked]

    assert order("keep_current") == ["Night Drive (2015 Remaster)", "Night Drive", "Night Drive mp3"]
    assert order("original") == ["Night Drive", "Night Drive (2015 Remaster)", "Night Drive mp3"]
    assert order("remastered") == ["Night Drive (2015 Remaster)", "Night Drive", "Night Drive mp3"]
    # the tier still comes first: a lower tier never outranks a better one for its mastering
    assert order("original")[-1] == "Night Drive mp3"
