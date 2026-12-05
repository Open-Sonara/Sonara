"""QU: quality claims of a candidate before download (QD13), always labelled ``claimed``. yt-dlp ``describe``
formats for the top candidates only (within the search budget), Internet Archive format and source fields, Jamendo,
feed MIME types. Catalog availability is never a quality claim. The normalized keys are ``facts.CLAIM_KEYS``
(``codec``, ``codec_profile``, ``container``, ``bitrate_kbps``, ``sample_rate_hz``, ``bit_depth``, ``channels``,
``lossless``, ``duration_ms``, ``size_bytes``) plus ``source`` (where the claim came from); ``facts.from_claims``
turns them into :class:`~.types.FileFacts`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import QualityUpgradeCandidate


def normalize(raw: dict[str, Any], *, provider: str) -> dict[str, Any]:
    """A provider's raw format description → normalized claims (codec names through ``tags.normalize_codec``). Pure."""
    not_built("Quality claims")


def describe(db: Session, candidate: QualityUpgradeCandidate) -> dict[str, Any]:
    """Fetch richer claims for one candidate where the provider offers them (spends the search budget); stores them
    in ``candidate.claimed`` and returns them."""
    not_built("Quality claims")


__all__ = ["describe", "normalize"]
