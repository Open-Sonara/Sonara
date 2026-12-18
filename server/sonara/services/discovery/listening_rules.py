"""Smart playlist rules about what the playlist's owner played (Phase 43): plays and listening time in a period, skip and
completion rate, first play, and how much of an artist they have heard.

The counts are those of Statistics and Insights: read with ``timemachine.history`` (the same definition of a play, a skip
and a completed play, the owner's time zone, imported history as far as they let it count there). A period is one of
Insights' (``{"preset": "year"}`` or ``{"from": …, "to": …}``); one that moves ("this year") moves with every refresh.

A rule tree is compiled with one :class:`Reads`, which reads each period once however many conditions ask for it. A track
without any start counts as 0 plays; its rates and its first play are unknown, and unknown never counts as 0.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from functools import cached_property
from typing import Any

from sqlalchemy import ColumnElement, false, func, not_, select, true
from sqlalchemy.orm import Session, aliased

from sonara.core.sql import in_values
from sonara.models import Track, TrackArtist, User, UserTrackStatistics

__all__ = [
    "LIFETIME",
    "PERIOD_PRESETS",
    "Reads",
    "artist_explored",
    "check_period",
    "period_labels",
    "period_of",
]

LIFETIME: dict[str, Any] = {"preset": "lifetime"}
PERIOD_PRESETS = ("last_7", "last_30", "last_90", "last_365", "week", "month", "quarter", "year", "last_week", "last_month",
                  "last_quarter", "last_year", "lifetime")  # fmt: skip


def check_period(raw: Any) -> dict[str, Any]:
    """A period as it's stored in a condition. Raises ValueError with a sentence. Time Machine's own periods (an era) belong
    to one person and one server, so rules don't take them."""
    from pydantic import ValidationError

    from sonara.services.insights.query import periods
    from sonara.services.insights.query.schema import Period, problems

    try:
        period = Period.model_validate(raw)
    except ValidationError as exc:
        first = next((m for rows in problems(exc).values() for m in rows), "isn't a period")
        raise ValueError(f"the period: {first}") from None
    if period.spec is not None:
        raise ValueError("the period: choose one such as this year, or two dates")
    if period.preset is not None:
        if period.preset not in PERIOD_PRESETS:
            raise ValueError("the period: today and yesterday are too short for a playlist")
        return period.dump()
    assert period.from_ is not None
    assert period.to is not None
    if period.from_ < periods.MIN_DAY or period.to > periods.MAX_DAY:
        raise ValueError(f"the period: days go from {periods.MIN_DAY} to {periods.MAX_DAY}")
    return period.dump()


def period_labels() -> list[tuple[str, str]]:
    """The presets and what they are called."""
    from sonara.services.insights.query.periods import PRESET_LABELS

    return [(name, PRESET_LABELS[name]) for name in PERIOD_PRESETS]


def period_of(rules: Mapping[str, Any]) -> dict[str, Any] | None:
    """The period that the order "plays in a period" goes by: the first one a condition of the tree names."""
    for item in rules.get("rules", []):
        found = period_of(item) if "rules" in item else item.get("period")
        if found is not None:
            return dict(found)
    return None


class Reads:
    """The owner's listening as a rule tree needs it. ``counts`` of a period and ``first_days`` are read once."""

    def __init__(self, db: Session, user_id: uuid.UUID) -> None:
        self._db, self._user = db, db.get(User, user_id)
        self._counts: dict[tuple[date, date], dict[uuid.UUID, Any]] = {}

    @cached_property
    def _scope(self) -> Any:
        from sonara.services.timemachine import history

        assert self._user is not None
        return history.statistics_scope(self._db, self._user)

    @cached_property
    def _known(self) -> tuple[date, date] | None:
        """The first and last day with a known play."""
        from sonara.services.timemachine import history

        return history.first_last(self._db, self._scope) if self._user is not None else None

    @property
    def today(self) -> date:
        found: date = self._scope.today
        return found

    def counts(self, period: Mapping[str, Any] | None) -> dict[uuid.UUID, Any]:
        """Every library track the owner started in a period, with its counts (``timemachine.history.RecordingRow``)."""
        from sonara.services.insights.query import periods
        from sonara.services.insights.query.schema import Period
        from sonara.services.timemachine import history, preferences

        if self._known is None or self._user is None:
            return {}
        first_day = self._known[0]
        weeks = preferences.get(self._db, self._user).week_starts
        span = periods.resolve(Period.model_validate(period or LIFETIME), today=self.today, week_starts=weeks,
                               first_day=lambda: first_day, field="rules")  # fmt: skip
        # no play lies outside of these, and all of a year that began before the history is the same read as the history
        days = (max(span.first, first_day), span.last)
        if days not in self._counts:
            rows = history.recordings(self._db, self._scope, *days, played_only=False, brief=True)
            self._counts[days] = {r.track_id: r for r in rows if r.track_id is not None}
        return self._counts[days]

    @cached_property
    def first_days(self) -> dict[uuid.UUID, date]:
        """The local day of each track's first known play."""
        from sonara.services.timemachine import history, keys

        played = [r.key for r in self.counts(LIFETIME).values() if r.plays]
        found = history.first_days(self._db, self._scope, played) if played else {}
        return {track_id: day for key, day in found.items() if (track_id := keys.track_id(key)) is not None}

    # --- conditions ---

    def number(
        self, name: str, op: str, value: Any, value2: Any, period: Mapping[str, Any] | None
    ) -> ColumnElement[bool]:
        """``plays_in_period``, ``listened_in_period`` (minutes), ``skip_rate`` or ``completion_rate`` (percent)."""
        measure = _MEASURES[name]
        found = {track_id: measure(row) for track_id, row in self.counts(period).items()}
        return _matching(found, 0.0 if name in _AMOUNTS else None, _number_test(op, value, value2))

    def first_played(self, op: str, value: Any) -> ColumnElement[bool]:
        return _matching(self.first_days, None, self._date_test(op, value))

    def _date_test(self, op: str, value: Any) -> Callable[[date | None], bool]:
        if op in ("empty", "not_empty"):
            return lambda day: (day is None) == (op == "empty")
        if op in ("in_last", "not_in_last"):
            since = (self.today if self._user is not None else date.min) - timedelta(days=int(value))
            if op == "in_last":
                return lambda day: day is not None and day >= since
            return lambda day: day is None or day < since  # like "last played": also what was never played
        when = date.fromisoformat(str(value))
        if op == "before":
            return lambda day: day is not None and day < when
        return lambda day: day is not None and day > when

    def ranking(self, period: Mapping[str, Any] | None) -> dict[uuid.UUID, tuple[int, int]]:
        """What "plays in a period" sorts by: plays, then listening time."""
        return {track_id: (row.plays, row.listened_ms) for track_id, row in self.counts(period).items()}


def _rate(share: float | None) -> float | None:
    return None if share is None else 100 * share


_AMOUNTS = ("plays_in_period", "listened_in_period")
_MEASURES: dict[str, Callable[[Any], float | None]] = {
    "plays_in_period": lambda row: float(row.plays),
    "listened_in_period": lambda row: row.listened_ms / 60_000,
    "skip_rate": lambda row: _rate(row.skipped / row.known_outcome if row.known_outcome else None),
    "completion_rate": lambda row: _rate(row.completed / row.known_plays if row.known_plays else None),
}


def _number_test(op: str, value: Any, value2: Any) -> Callable[[float | None], bool]:
    tests: dict[str, Callable[[float | None], bool]] = {
        "eq": lambda n: n is not None and n == value,
        "ne": lambda n: n is None or n != value,
        "gt": lambda n: n is not None and n > value,
        "lt": lambda n: n is not None and n < value,
        "between": lambda n: n is not None and value <= n <= value2,
        "empty": lambda n: n is None,
        "not_empty": lambda n: n is not None,
    }
    return tests[op]


def _matching[V: (float, date)](
    found: Mapping[uuid.UUID, V | None], without: V | None, test: Callable[[V | None], bool]
) -> ColumnElement[bool]:
    """Tracks whose value passes. ``without``: the value of every track that isn't in ``found``."""
    if test(without):
        failing = [track_id for track_id, value in found.items() if not test(value)]
        return not_(in_values(Track.id, failing)) if failing else true()
    passing = [track_id for track_id, value in found.items() if test(value)]
    return in_values(Track.id, passing) if passing else false()


# --- how much of an artist somebody has heard -----------------------------------------------------------------------------


def artist_explored(op: str, value: Any, value2: Any, user_id: uuid.UUID) -> ColumnElement[bool]:
    """Tracks by an artist (one of the track's main artists) of whom the owner has played this share of the tracks in the
    library, in percent. Plays as in "play count"."""
    other = aliased(Track, name="explored_track")
    credit = aliased(TrackArtist, name="explored_credit")
    heard = func.count().filter(UserTrackStatistics.play_count > 0)
    share = 100.0 * heard / func.count()
    tests: dict[str, Callable[[], Any]] = {
        "eq": lambda: func.round(share) == value,
        "ne": lambda: func.round(share) == value,
        "gt": lambda: share > value,
        "lt": lambda: share < value,
        "between": lambda: share.between(value, value2),
    }
    artists = (
        select(credit.artist_id).select_from(credit)
        .join(other, other.id == credit.track_id)
        .outerjoin(UserTrackStatistics, (UserTrackStatistics.track_id == credit.track_id) & (UserTrackStatistics.user_id == user_id))
        .where(credit.role == "primary", other.available.is_(True))
        .group_by(credit.artist_id).having(tests[op]())
    )  # fmt: skip
    by_one = Track.id.in_(
        select(TrackArtist.track_id).where(TrackArtist.role == "primary", TrackArtist.artist_id.in_(artists))
    )
    return not_(by_one) if op == "ne" else by_one
