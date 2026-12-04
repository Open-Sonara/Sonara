"""B2 (monitoring): automatic enrollment (§51.23). Off by default (``collections.enrollment_enabled`` and each
person's opt-in). The daily ``collections.enroll`` pass evaluates rules in set-based SQL (artist favorited, play
count above a threshold, in a chosen playlist, several albums imported, a genre), never per playback event, within
``max_monitored_artists_per_user``. Removing a favorite never deletes acquired music. ``artist.liked`` may enroll at
once; Flow templates can do the same.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.services.collections.base import not_built


def run(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.enroll``). Returns counts."""
    not_built("Automatic enrollment")
