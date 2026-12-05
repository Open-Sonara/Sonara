"""Stand-ins for the Sonara Quality functions other builders own (QP's profiles, evaluator and improvement check, QL's
upgrade start), with their documented signatures, for QU's tests (contracts §1.2: test against monkeypatched
stand-ins until the merge).

The stand-in profile has four tiers: lossless (preferred), Opus (acceptable), MP3 at 192 kbps or more (temporary)
and anything else lossy (rejected, below the minimum). Its improvement check follows §52.17: only a better tier is
an improvement; a higher bitrate within the same tier never is; another mastering needs approval.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.services.quality.types import (
    EffectiveProfile,
    Evaluation,
    FileFacts,
    Improvement,
    MatchResult,
    TierMatch,
)

PROFILE_ID = uuid.UUID(int=36)
PREFERRED = TierMatch("lossless", "Lossless", 0, "preferred")
TIERS = {"lossless": PREFERRED, "opus": TierMatch("opus", "Opus", 1, "acceptable"),
         "mp3_high": TierMatch("mp3_high", "MP3 192 kbps or more", 2, "temporary"),
         "low": TierMatch("low", "Lower", 3, "rejected")}  # fmt: skip
_COMPLIANCE = {"preferred": "preferred", "acceptable": "acceptable", "temporary": "temporary",
               "rejected": "below_minimum"}  # fmt: skip


def profile(mode: str = "temporary", *, shared: bool = True) -> EffectiveProfile:
    return EffectiveProfile(profile_id=PROFILE_ID, name="Test", version=1, settings={"fallback": {"mode": mode}},
                            source="server", shared=shared)  # fmt: skip


def tier_of(facts: FileFacts | None) -> TierMatch | None:
    if facts is None:
        return None
    codec = facts.codec.value
    if codec in ("flac", "alac", "pcm"):
        return TIERS["lossless"]
    if codec == "opus":
        return TIERS["opus"]
    if codec == "mp3" and (facts.bitrate_kbps.value or 0) >= 192:
        return TIERS["mp3_high"]
    if codec in ("mp3", "aac", "vorbis"):
        return TIERS["low"]
    return None


def evaluate(facts: FileFacts, prof: EffectiveProfile, *, desired_rank: int | None = None) -> Evaluation:
    tier = tier_of(facts)
    return Evaluation(profile_id=prof.profile_id, profile_version=prof.version, tier=tier, desired=PREFERRED,
                      compliance=_COMPLIANCE[tier.kind] if tier else "not_assessable",  # type: ignore[arg-type]
                      assessable=tier is not None)  # fmt: skip


def sort_key(evaluation: Evaluation, facts: FileFacts) -> tuple[object, ...]:
    return (evaluation.tier.rank if evaluation.tier is not None else 99,)


def compare(current: FileFacts | None, candidate: FileFacts, prof: EffectiveProfile, *,
            match: MatchResult | None = None) -> Improvement:  # fmt: skip
    new = tier_of(candidate)
    if new is None:
        return Improvement(
            False, None, False, ("Its quality isn't known before download.",), ("unknown_quality",)
        )
    if new.kind == "rejected":
        return Improvement(False, None, False, ("Below the profile's minimum.",), ("below_minimum",))
    approval = match is not None and match.mastering == "different"
    old = tier_of(current)
    if old is None:
        return Improvement(True, None, approval, ("The recording has no assessable file.",), ("no_current",))
    steps = old.rank - new.rank
    if steps > 0:
        return Improvement(True, steps, approval, ("It's in a better tier.",), ("better_tier",))
    return Improvement(False, 0, False, ("A higher bitrate or sample rate alone isn't an improvement.",),
                       ("not_better",))  # fmt: skip


def install(
    monkeypatch: pytest.MonkeyPatch, mode: str = "temporary", *, shared: bool = True
) -> EffectiveProfile:
    """QP's ``profiles.effective``, ``tiers.evaluate``/``sort_key`` and ``improve.compare`` as stand-ins."""
    from sonara.services.quality import improve, profiles, tiers

    prof = profile(mode, shared=shared)
    monkeypatch.setattr(profiles, "effective", lambda db, ids, **kw: dict.fromkeys(ids, prof))
    monkeypatch.setattr(tiers, "evaluate", evaluate)
    monkeypatch.setattr(tiers, "sort_key", sort_key)
    monkeypatch.setattr(improve, "compare", compare)
    return prof


def install_upgrade(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """QL's ``upgrade.start``: one active upgrade per track (job key ``quality:track:<id>``), the candidate
    approved; another active upgrade of the track is ``track_busy``. Returns the calls."""
    from sonara.services.quality import base, jobs, upgrade

    calls: list[dict[str, Any]] = []

    def start(db: Session, candidate: Any, *, user: Any, strategy: str | None = None,
              origin: dict[str, Any] | None = None) -> Any:  # fmt: skip
        active = jobs.active(db, base.track_key(candidate.track_id))
        if active is not None and active.candidate_id != candidate.id:
            raise base.QualityConflict("Another upgrade of this recording is active.",
                                       details={"reason": "track_busy"})  # fmt: skip
        job, _ = jobs.create(db, "upgrade", user=user, track_id=candidate.track_id, candidate_id=candidate.id,
                             job_key=base.track_key(candidate.track_id), params={"strategy": strategy},
                             origin=origin)  # fmt: skip
        candidate.state = "approved"
        calls.append({"candidate_id": candidate.id, "user": user, "strategy": strategy, "job_id": job.id,
                      "origin": origin})  # fmt: skip
        return job

    monkeypatch.setattr(upgrade, "start", start)
    return calls
