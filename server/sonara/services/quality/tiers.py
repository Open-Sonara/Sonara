"""QP: the evaluator (§52.9, §52.11). Pure functions over :class:`~.types.FileFacts` and
:class:`~.types.EffectiveProfile`; QU, QL, QS, QC and QX call them, nothing else ranks quality.

Rules every caller relies on: bitrates are compared only within a codec (any cross-codec equivalence is a labelled
guideline); missing facts give ``not_assessable`` (never a pass, never "corrupt"); claimed lossless isn't verified
lossless (``facts.verified_lossless``); a padded 24-bit file counts at its effective bit depth when measured; every
dimension says whether it was decided from measured, claimed or estimated facts.
"""

from __future__ import annotations

from collections.abc import Sequence

from sonara.services.quality.base import not_built
from sonara.services.quality.types import EffectiveProfile, Evaluation, FileFacts

COMPLIANCE_ORDER = ("preferred", "acceptable", "temporary", "below_minimum", "not_assessable", "unavailable",
                    "no_profile")  # fmt: skip


def evaluate(facts: FileFacts, profile: EffectiveProfile, *, desired_rank: int | None = None) -> Evaluation:
    """Assess one asset against a profile: the first tier it satisfies, the desired tier (``desired_rank`` or the
    profile's first preferred tier), compliance and per-dimension results with reasons. ``profile`` without an id
    gives compliance ``no_profile``."""
    not_built("the Quality evaluator")


def sort_key(evaluation: Evaluation, facts: FileFacts) -> tuple[object, ...]:
    """A key that sorts better assets first under one profile (tier rank, then verified over claimed, then the
    within-codec measures). Ties keep the caller's order."""
    not_built("the Quality evaluator")


def best(candidates: Sequence[FileFacts], profile: EffectiveProfile) -> tuple[FileFacts, Evaluation] | None:
    """The best present asset of several (None when there are none)."""
    not_built("the Quality evaluator")


def meets(evaluation: Evaluation, *, minimum: str = "acceptable") -> bool:
    """Whether an evaluation is at least ``minimum`` ("preferred", "acceptable" or "temporary") — Collections'
    ``meets_quality`` delegates here (implemented)."""
    if minimum not in ("preferred", "acceptable", "temporary"):
        raise ValueError(f"unknown minimum {minimum!r}")
    if not evaluation.assessable:
        return False
    return COMPLIANCE_ORDER.index(evaluation.compliance) <= COMPLIANCE_ORDER.index(minimum)


__all__ = ["COMPLIANCE_ORDER", "best", "evaluate", "meets", "sort_key"]
