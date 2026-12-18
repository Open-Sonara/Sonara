"""How often a person played each track of the library: the one answer utilization, lists and the ``usage`` dataset share.

It is the combined number Sonara keeps per person and track (``user_track_statistics``): their plays in Sonara, imported
plays, and play counts an import only knew as a total ("played 35 times"). Somebody who left imported history out of
"Statistics and Insights", or single sources of it, gets theirs from the history reader instead, which knows the
sources; then only what the chosen sources say counts.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, bindparam, func, select
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Session

from sonara.models import ImportedPlayStatistic, User, UserTrackStatistics
from sonara.services import imported_history
from sonara.services.insights import scope
from sonara.services.timemachine import history

__all__ = ["mine", "version"]


def mine(db: Session, user: User) -> Any:
    """A subquery ``(track_id, plays, last_at)`` of the tracks this person played at least once (``last_at`` null: when
    isn't known). Private sessions count: it is for the person alone."""
    prefs = imported_history.get(db, user)
    if prefs.includes("statistics") and not prefs.excluded_source_ids:
        kept = UserTrackStatistics.__table__
        return (
            select(kept.c.track_id, kept.c.play_count.label("plays"), kept.c.last_played_at.label("last_at"))
            .where(kept.c.user_id == user.id, kept.c.play_count > 0)
            .subquery("own_plays")
        )
    found = _read(db, user, prefs)
    ids = list(found)
    rows = (
        func.unnest(
            bindparam(None, ids, type_=ARRAY(UUID(as_uuid=True))),
            bindparam(None, [found[i][0] for i in ids], type_=ARRAY(Integer)),
            bindparam(None, [found[i][1] for i in ids], type_=ARRAY(DateTime(timezone=True))),
        )
        .table_valued("track_id", "plays", "last_at")
        .render_derived(name="known_plays")
    )
    return select(rows.c.track_id, rows.c.plays, rows.c.last_at).subquery("own_plays")


def version(db: Session, user: User) -> str:
    """Changes when the person plays something or changes what of their imported history counts: part of cache keys."""
    kept = UserTrackStatistics
    last, plays = db.execute(select(func.max(kept.last_played_at), func.sum(kept.play_count))
                             .where(kept.user_id == user.id)).one()  # fmt: skip
    return f"{last}:{plays}:{imported_history.get(db, user).model_dump_json()}"


def _read(
    db: Session, user: User, prefs: imported_history.ImportedHistoryPreferences
) -> dict[uuid.UUID, tuple[int, datetime | None]]:
    sc = scope.listening_scope(db, user, ensure=False)
    known = history.first_last(db, sc)
    found: dict[uuid.UUID, tuple[int, datetime | None]] = {}
    for row in history.recordings(db, sc, *known, brief=True) if known is not None else ():
        if row.track_id is not None and row.plays:
            found[row.track_id] = (row.plays, row.last_at)
    if prefs.includes("statistics"):
        counted = ImportedPlayStatistic
        totals = select(counted.track_id, func.max(counted.play_count), func.max(counted.last_played_at)).where(
            counted.user_id == user.id, counted.track_id.is_not(None), counted.play_count > 0,
            counted.source_id.not_in(prefs.excluded_source_ids)).group_by(counted.track_id)  # fmt: skip
        for track_id, plays, last_at in db.execute(totals):
            assert track_id is not None
            before = found.get(track_id, (0, None))
            times = [t for t in (before[1], last_at) if t is not None]
            found[track_id] = (max(before[0], int(plays)), max(times) if times else None)
    return found
