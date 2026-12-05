"""QU: persistent quality monitoring (§52.16), the ``quality.monitor`` schedule (off by default:
``quality.monitoring_enabled``). Budgeted searches (``searches_per_run``, ``searches_per_day``) with backoff
(``search_backoff_hours`` doubling up to ``max_backoff_days``; ``max_search_attempts``) and per-provider rate limits
(Quality's own search budget, patterned on ``collections/limits.py``, QD17). State lives in ``quality_watchlist``
(``next_search_at``, ``attempts``, ``empty_searches``, ``failure``) so it survives restarts; provider failures keep
the last state; never a search per playback event. Automatic upgrade acquisitions (``auto_upgrade_enabled``, off)
always count against the shared automatic-acquisition limiter (QD12).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built


def run(db: Session) -> dict[str, Any]:
    """One monitoring pass: due watchlist entries within the budgets (``search`` jobs or inline searches). Returns a
    summary for the schedule run."""
    not_built("Quality monitoring")


def budget(db: Session) -> dict[str, Any]:
    """What is left of today's search budget, per provider: ``{"searches_left", "per_provider": {…}, "resets_at"}``."""
    not_built("Quality monitoring")


__all__ = ["budget", "run"]
