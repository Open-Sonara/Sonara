"""QP: upgrade eligibility and minimum improvement (§52.17). QU calls it to rank and filter candidates (on claims), QL
before promotion (on the measured staged file).

Rules: a higher bitrate, sample rate or bit depth alone is never enough; lossy-to-lossless conversion is never an
improvement (a lossless container around a lossy origin); another mastering is never an improvement by itself
(``match.mastering`` "different" or "unknown" → ``requires_approval``); within one codec, a bitrate step must reach the
profile's ``improvement`` threshold.
"""

from __future__ import annotations

from sonara.services.quality.base import not_built
from sonara.services.quality.types import EffectiveProfile, FileFacts, Improvement, MatchResult


def compare(current: FileFacts | None, candidate: FileFacts, profile: EffectiveProfile, *,
            match: MatchResult | None = None) -> Improvement:  # fmt: skip
    """Whether ``candidate`` is a real improvement over ``current`` (None: the recording has no present asset) under
    ``profile``, with reasons and codes. Pure."""
    not_built("Quality improvement rules")


__all__ = ["compare"]
