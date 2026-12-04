"""B3 (acquisition): the acquisition priority engine (§51.19). Scores missing recordings with the weights of settings
``collections.priority_weights`` (favorites, play counts of the person who wants it — never another person's
listening — almost-complete releases, recent releases, missing originals, explicit requests, confidence, available
sources, size, storage and bandwidth) plus ``age_per_day`` so nothing is starved; ``priority_override`` wins.
Fairness is applied when choosing what to submit, not by job priority alone; the score maps into the download job's
-10..10 priority band for dispatch order.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.models import MissingRecording
from sonara.services.collections.base import not_built


def score(db: Session, missing: MissingRecording) -> int:
    """The recording's priority score now."""
    not_built("Acquisition priority")


def recompute(db: Session, missing_ids: list[uuid.UUID]) -> int:
    """Store fresh ``priority_score`` values; returns how many changed."""
    not_built("Acquisition priority")


def job_priority(score_value: int) -> int:
    """The download job priority (-10..10) for a score."""
    not_built("Acquisition priority")
