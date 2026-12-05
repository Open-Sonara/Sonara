"""QA: suspected fake lossless and lossy-origin detection (§52.6). Signals (spectral cutoff vs the claimed codec,
upsampling, padded bit depth, lossy-origin traces) → a verdict of ``AUTHENTICITY_VERDICTS`` with a confidence:
``no_indicators``, ``possible_lossy_origin``, ``likely_lossy_origin``, ``confirmed_by_source`` (reliable source
evidence, a manager's override included) or ``not_assessable``. A genuinely band-limited old recording is never
"likely lossy origin" with high confidence. A heuristic never deletes, downgrades or replaces anything on its own;
YouTube provenance is never verified lossless (``facts.verified_lossless``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built
from sonara.services.quality.types import AuthenticityVerdict

if TYPE_CHECKING:
    from sonara.models import AudioAnalysisResult, AudioFile, User


def assess(measured: dict[str, Any], spectral: dict[str, Any], claims: dict[str, Any], *,
           provenance: str | None = None) -> tuple[AuthenticityVerdict, float | None, list[dict[str, Any]]]:  # fmt: skip
    """(verdict, confidence 0-1 or None, signals ``[{code, value, weight, message}]``) from one analysis pass. Pure.
    ``provenance`` is the file's ``provenance_source`` ("youtube", "inbox" …)."""
    not_built("Quality authenticity assessment")


def override(db: Session, user: User, audio: AudioFile, verdict: AuthenticityVerdict | None, *,
             note: str | None = None) -> AudioAnalysisResult:  # fmt: skip
    """A manager's verdict (``quality.manage``; None clears it): stored in ``authenticity_override*`` as evidence,
    history ``authenticity_overridden``, the track's status marked dirty. Needs an analysis row (409 otherwise)."""
    not_built("Quality authenticity overrides")


__all__ = ["assess", "override"]
