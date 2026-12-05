"""QA: additional audio diagnostics (§52.8) as findings with a confidence, never a repair. Intentional artistic choices
aren't defects: technical errors (``severity`` "error") are kept apart from advisory observations ("advisory").
Stored in ``audio_analysis_results.diagnostics`` as ``[{code, severity, confidence, value, message}]``.
"""

from __future__ import annotations

from typing import Any

from sonara.services.quality.base import not_built
from sonara.services.quality.types import AnalysisOutcome

# Stable codes of §52.8's checks (the web labels them; adding one is a contract change).
DIAGNOSTIC_CODES = (
    "clipping",
    "excessive_silence",
    "internal_silence",
    "channel_imbalance",
    "unexpected_mono",
    "phase_cancellation",
    "abrupt_ending",
    "duration_mismatch",
    "unusual_loudness",
    "dc_offset",
    "encoding_artifacts",
)
SEVERITIES = ("error", "warning", "advisory")


def diagnose(outcome: AnalysisOutcome) -> list[dict[str, Any]]:
    """The findings of one analysis pass (from ``outcome.measured``/``spectral``/``claims``): each
    ``{"code": DIAGNOSTIC_CODES[i], "severity": SEVERITIES[j], "confidence": 0-1, "value": number|None,
    "message": str}``. Pure."""
    not_built("Quality diagnostics")


__all__ = ["DIAGNOSTIC_CODES", "SEVERITIES", "diagnose"]
