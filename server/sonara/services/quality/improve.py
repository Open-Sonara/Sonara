"""QP: upgrade eligibility and minimum improvement (§52.17). QU calls it to rank and filter candidates (on claims), QL
before promotion (on the measured staged file).

Rules: a higher bitrate, sample rate or bit depth alone is never enough; lossy-to-lossless conversion is never an
improvement (a lossless container around a lossy origin); another mastering is never an improvement by itself
(``match.mastering`` "different" or "unknown" → ``requires_approval``); within one codec, a bitrate step must reach the
profile's ``improvement`` threshold.

What counts, in order (the first that applies decides): the candidate's tier is better by at least
``improvement.min_tier_steps``; inside the same tier, a verified intact or verified lossless asset replacing a damaged
or suspected one; a format that plays directly replacing one that needs converting (``improvement.compatibility``);
inside one codec family, a bitrate at least ``improvement.bitrate_step_pct`` percent higher. The candidate must be
within the profile's minimum (fallback mode and minimum tier); ``existing_only`` accepts only a candidate that reaches
the desired tier while an asset is owned. Identity comes first: ``match.verdict`` "different" is never eligible,
"review" needs a person.
"""

from __future__ import annotations

from typing import Any

from sonara.services.quality import tiers
from sonara.services.quality.facts import verified_lossless
from sonara.services.quality.types import EffectiveProfile, Evaluation, FileFacts, Improvement, MatchResult

_LOSSY_ORIGIN = ("possible_lossy_origin", "likely_lossy_origin")


def _settings(profile: EffectiveProfile, key: str) -> dict[str, Any]:
    value = (profile.settings or {}).get(key)
    return value if isinstance(value, dict) else {}


def _rank(evaluation: Evaluation, worst: int) -> int | None:
    """A comparable rank: the proven tier's, ``worst`` for an asset below every tier, None when not assessable."""
    if evaluation.compliance == "below_minimum":
        return evaluation.tier.rank if evaluation.tier is not None else worst
    if evaluation.compliance in ("preferred", "acceptable", "temporary"):
        return evaluation.tier.rank if evaluation.tier is not None else None
    if evaluation.compliance == "unavailable":
        return worst
    return None


def _lossy_origin(candidate: FileFacts) -> str | None:
    """Why a candidate's lossless claim can't be an improvement (lossy-to-lossless conversion), or None."""
    if candidate.lossless.value is not True:
        return None
    if candidate.provenance_source == "youtube":
        return "It comes from YouTube, whose audio is always lossy: converting it to a lossless format adds nothing."
    if candidate.authenticity.value in _LOSSY_ORIGIN:
        word = "likely" if candidate.authenticity.value == "likely_lossy_origin" else "possibly"
        return (f"It's {word} from a lossy source (a heuristic, not proof): lossy-to-lossless conversion is never an "
                "improvement.")  # fmt: skip
    return None


def _not(
    reasons: list[str], codes: list[str], reason: str, code: str, *, steps: int | None = None
) -> Improvement:
    reasons.append(reason)
    codes.append(code)
    return Improvement(False, steps, False, tuple(reasons), tuple(codes))


def compare(current: FileFacts | None, candidate: FileFacts, profile: EffectiveProfile, *,
            match: MatchResult | None = None) -> Improvement:  # fmt: skip
    """Whether ``candidate`` is a real improvement over ``current`` (None: the recording has no present asset) under
    ``profile``, with reasons and codes. Pure."""
    reasons: list[str] = []
    codes: list[str] = []
    if profile.profile_id is None:
        return _not(reasons, codes, "No quality profile applies, so nothing can count as an improvement.",
                    "no_profile")  # fmt: skip
    settings = profile.settings or {}
    improvement = _settings(profile, "improvement")
    mastering = _settings(profile, "mastering")
    approval = bool(improvement.get("require_approval"))
    if improvement.get("require_approval"):
        codes.append("profile_requires_approval")

    # identity and mastering first (a cover or a remix never replaces anything)
    if match is not None:
        if match.verdict == "different":
            return _not(reasons, codes, "It's a different recording.", "different_recording")
        if match.verdict == "review":
            approval = True
            reasons.append("Whether it's the same recording isn't certain: a person decides.")
            codes.append("identity_review")
        if match.mastering == "different":
            if mastering.get("cross_mastering") == "never":
                return _not(reasons, codes, "It's another mastering, and this profile never replaces a mastering.",
                            "different_mastering")  # fmt: skip
            approval = True
            reasons.append("It's another mastering: never an improvement by itself, so a person decides.")
            codes.append("different_mastering")
        elif match.mastering == "unknown":
            approval = True
            reasons.append("Whether it's the same mastering isn't known (both files need an analysis): a person "
                           "decides.")  # fmt: skip
            codes.append("mastering_unknown")

    why_lossy = _lossy_origin(candidate)
    if why_lossy:
        return _not(reasons, codes, why_lossy, "lossy_origin")

    cand = tiers.evaluate(candidate, profile)
    if cand.compliance == "not_assessable":
        return _not(
            reasons, codes, "Not enough is known about it to place it in a tier.", "candidate_not_assessable"
        )
    if cand.compliance in ("below_minimum", "unavailable") or cand.tier is None:
        return _not(reasons, codes, "It doesn't meet the profile's minimum.", "below_minimum")

    count = len(settings.get("tiers") or [])
    cand_rank = cand.tier.rank
    desired = cand.desired
    mode = tiers.fallback_mode(settings)
    if mode == "ask" and cand.tier.kind != "preferred":
        approval = True
        reasons.append("The profile asks before accepting anything below a preferred tier.")
        codes.append("ask_before_fallback")
    claimed = candidate.codec.provenance in ("claimed", "estimated")

    if current is None:
        reasons.append(f"No playable asset is owned; it meets “{cand.tier.label}”.")
        codes.append("no_current_asset")
        return Improvement(True, None, approval, tuple(reasons), tuple(codes))

    cur = tiers.evaluate(current, profile)
    cur_rank = _rank(cur, count)
    if mode == "existing_only" and desired is not None and cand_rank > desired.rank:
        return _not(reasons, codes, f"The profile keeps the owned asset until one reaches “{desired.label}”.",
                    "existing_only")  # fmt: skip
    if cur_rank is None:
        # the owned asset can't be placed: only a candidate at the desired tier is worth a person's look
        if desired is not None and cand_rank <= desired.rank:
            reasons.append(f"The owned asset can't be assessed; this one meets “{cand.tier.label}”.")
            codes.append("current_not_assessable")
            return Improvement(True, None, True, tuple(reasons), tuple(codes))
        return _not(reasons, codes, "The owned asset can't be assessed, and this one doesn't reach the desired tier.",
                    "current_not_assessable")  # fmt: skip

    steps = cur_rank - cand_rank
    min_steps = int(improvement.get("min_tier_steps") or 1)
    if steps >= min_steps:
        what = f"“{cand.tier.label}”"
        reasons.append(f"Moves from {_tier_text(cur)} to {what}." + (" (What the source claims; measured after "
                                                                       "download.)" if claimed else ""))  # fmt: skip
        codes.append("better_tier")
        return Improvement(True, steps, approval, tuple(reasons), tuple(codes))
    if steps < 0:
        return _not(reasons, codes, f"It's in a lower tier (“{cand.tier.label}”).", "worse_tier", steps=steps)
    if steps > 0:
        return _not(reasons, codes, f"One tier better isn't enough: the profile wants {min_steps} tiers.",
                    "below_tier_step", steps=steps)  # fmt: skip

    # the same tier: only a confirmed defect removed, compatibility or a large step inside one codec counts
    if (
        improvement.get("integrity", True)
        and current.integrity.value == "failed"
        and candidate.integrity.value == "ok"
    ):
        reasons.append("Replaces a file whose integrity check failed with a verified intact one.")
        codes.append("integrity_fixed")
        return Improvement(True, 0, approval, tuple(reasons), tuple(codes))
    if (verified_lossless(candidate) and current.lossless.value is True
            and current.authenticity.value in _LOSSY_ORIGIN):  # fmt: skip
        reasons.append("A verified lossless file replaces one with signs of a lossy source.")
        codes.append("verified_replaces_suspected")
        return Improvement(True, 0, approval, tuple(reasons), tuple(codes))
    if improvement.get("compatibility", True) and _plays_better(current, candidate):
        reasons.append(f"{tiers.codec_label(tiers.family(candidate))} plays directly; "
                       f"{tiers.codec_label(tiers.family(current))} needs converting.")  # fmt: skip
        codes.append("compatibility")
        return Improvement(True, 0, approval, tuple(reasons), tuple(codes))
    step = improvement.get("bitrate_step_pct")
    cur_family, cand_family = tiers.family(current), tiers.family(candidate)
    if (step and cur_family is not None and cur_family == cand_family and cand_family in tiers.LOSSY_FAMILIES
            and current.bitrate_kbps.known and candidate.bitrate_kbps.known):  # fmt: skip
        before, after = int(current.bitrate_kbps.value or 0), int(candidate.bitrate_kbps.value or 0)
        if before > 0 and after >= before * (1 + int(step) / 100):
            reasons.append(f"{tiers.codec_label(cand_family)} at {after} kbps instead of {before} kbps (at least "
                           f"{step}% more in the same codec).")  # fmt: skip
            codes.append("bitrate_step")
            return Improvement(True, 0, approval, tuple(reasons), tuple(codes))
    reasons.append(_same_tier_reason(current, candidate, cur_family, cand_family, step))
    codes.append("not_an_improvement")
    return Improvement(False, 0, False, tuple(reasons), tuple(codes))


def _tier_text(evaluation: Evaluation) -> str:
    if evaluation.tier is None:
        return "below every tier"
    return f"“{evaluation.tier.label}”"


def _plays_better(current: FileFacts, candidate: FileFacts) -> bool:
    from sonara.services.library.streaming import playability

    if not current.codec.value or not candidate.codec.value:
        return False
    order = {"native": 0, "some_browsers": 1, "requires_transcoding": 2}
    return order[playability(str(candidate.codec.value))] < order[playability(str(current.codec.value))]


def _same_tier_reason(current: FileFacts, candidate: FileFacts, cur_family: str | None, cand_family: str | None,
                      step: Any) -> str:  # fmt: skip
    higher = []
    if (candidate.bitrate_kbps.value or 0) > (current.bitrate_kbps.value or 0):
        higher.append("bitrate")
    if (candidate.sample_rate_hz.value or 0) > (current.sample_rate_hz.value or 0):
        higher.append("sample rate")
    if (candidate.bit_depth.value or 0) > (current.bit_depth.value or 0):
        higher.append("bit depth")
    if higher:
        what = " and ".join(higher)
        if cur_family != cand_family and "bitrate" in higher:
            return (f"Same tier: a higher {what} in another codec isn't an improvement by itself (bitrates are only "
                    "compared within a codec).")  # fmt: skip
        if "bitrate" in higher and step:
            return f"Same tier: the higher bitrate is less than the {step}% step the profile wants."
        return f"Same tier: a higher {what} alone isn't an improvement."
    return "Same tier, and nothing about it is better."


__all__ = ["compare"]
