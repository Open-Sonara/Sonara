"""Everything that is known of one artist, album or track in a person's listening, whatever period a page shows: when it began,
its best quarter, the longest run of days (spec 58.11 to 58.13).

One read of what every recording was played per month, with the days of the month that had a play, tells all of it.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property
from typing import Any
from zoneinfo import ZoneInfo

from sonara.core.timeutil import utc_iso
from sonara.services.insights.listening.plays import name_of, named
from sonara.services.insights.listening.reading import Reading
from sonara.services.insights.query import periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Period
from sonara.services.insights.registry import Definition, define
from sonara.services.timemachine import history
from sonara.services.timemachine.history import EventRow, MonthRow, Streaks

__all__ = ["Life", "keys_of", "moment", "of", "plays_of", "quarter_of"]

define(
    Definition("peak", "Best time", "count",
               "The three months (a quarter of a year) with the most plays of it.", group="time"),
    Definition("first_listen", "First listen", "date",
               "The first play Sonara knows of. What you played before your history began isn't known.", group="time"),
    Definition("days_in_a_row", "Days in a row", "days",
               "The most days in a row on which you played it.", group="time"),
)  # fmt: skip


def quarter_of(month: date) -> tuple[date, date]:
    first = date(month.year, (month.month - 1) // 3 * 3 + 1, 1)
    return first, history.month_end(date(first.year, first.month + 2, 1))


def keys_of(tracks: Iterable[uuid.UUID], others: Iterable[str] = ()) -> list[str]:
    return [*(f"t:{track}" for track in tracks), *others]


@dataclass
class Life:
    """The plays of some recordings by month. Empty: none of them was ever played."""

    rows: list[MonthRow]
    today: date

    @property
    def plays(self) -> int:
        return sum(r.plays for r in self.rows)

    @property
    def listened_ms(self) -> int:
        return sum(r.listened_ms for r in self.rows)

    @cached_property
    def by_recording(self) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for row in self.rows:
            if row.plays:
                out[row.key] += row.plays
        return dict(out)

    @cached_property
    def months(self) -> dict[date, tuple[int, int]]:
        """``{first of the month: (plays, listening time)}``, the months with any."""
        out: dict[date, tuple[int, int]] = {}
        for row in self.rows:
            plays, heard = out.get(row.month, (0, 0))
            out[row.month] = plays + row.plays, heard + row.listened_ms
        return dict(sorted(out.items()))

    @cached_property
    def days(self) -> list[date]:
        """The days with a play, oldest first."""
        return sorted(history.days_in({row.month: row.days} for row in self.rows if row.days))

    @cached_property
    def streaks(self) -> Streaks:
        return history.streaks_of(self.days, self.today)

    @cached_property
    def peak(self) -> tuple[date, date, int, int] | None:
        """The quarter with the most plays (the first of equals): its days, its plays and its listening time."""
        quarters: dict[tuple[date, date], tuple[int, int]] = {}
        for month, (plays, heard) in self.months.items():
            at = quarter_of(month)
            before = quarters.get(at, (0, 0))
            quarters[at] = before[0] + plays, before[1] + heard
        if not quarters:
            return None
        (first, last), (plays, heard) = min(quarters.items(), key=lambda q: (-q[1][0], q[0]))
        return (first, last, plays, heard) if plays else None

    def since(self, day: date) -> int:
        """Plays in the months from this day's on."""
        return sum(plays for month, (plays, _) in self.months.items() if month >= history.month_start(day))

    # --- as pages have it ---

    def peak_out(self) -> dict[str, Any] | None:
        if self.peak is None:
            return None
        first, last, plays, heard = self.peak
        label = periods.bucket_label("quarter", periods.bucket("quarter", first, "monday"))
        return {"label": label, "from": first.isoformat(), "to": last.isoformat(), "plays": plays, "listened_ms": heard,
                "period": Period(from_=first, to=min(last, self.today)).dump()}  # fmt: skip

    def streak_out(self) -> dict[str, Any] | None:
        runs = self.streaks
        if runs.longest_start is None or runs.longest_end is None:
            return None
        return {"days": runs.longest, "from": runs.longest_start.isoformat(), "to": runs.longest_end.isoformat(),
                "current": runs.current, "active_days": runs.active_days}  # fmt: skip


def of(read: Reading, recordings: Collection[str]) -> Life:
    """The life of these recordings (their keys)."""
    if not recordings or read.first_day is None:
        return Life([], read.sc.today)
    found = history.recording_months(
        read.db, read.sc, history.month_start(read.first_day), read.sc.today, keys=list(recordings)
    )
    return Life([row for row in found if row.plays or row.listened_ms], read.sc.today)


def several(read: Reading, groups: Mapping[str, Collection[str]]) -> dict[str, Life]:
    """:func:`of` for several things at once, with one read."""
    whole = of(read, list({key for recordings in groups.values() for key in recordings}))
    rows: dict[str, list[MonthRow]] = defaultdict(list)
    for row in whole.rows:
        rows[row.key].append(row)
    return {name: Life([r for key in recordings for r in rows.get(key, ())], read.sc.today)
            for name, recordings in groups.items()}  # fmt: skip


def edges(read: Reading, life: Life, recordings: Sequence[str]) -> tuple[EventRow | None, EventRow | None]:
    """The first and the last known play."""
    if not life.days:
        return None, None

    first = plays_of(read, life.days[0], recordings)
    last = first if life.days[-1] == life.days[0] else plays_of(read, life.days[-1], recordings)
    return (first[0] if first else None), (last[-1] if last else None)


def plays_of(read: Reading, day: date, recordings: Sequence[str]) -> list[EventRow]:
    """What was played of these on one day, oldest first. Of plays that aren't kept one by one there is one for each recording
    and source: of the first and the last of a month the moment is known, of the others only the day."""
    only = history.Only(keys=recordings)
    out = [e for e in history.day_events(read.db, read.sc, day, day, only=only) if e.counted]
    if read.sc.sealed_before is None or day >= read.sc.sealed_before:
        return out
    midnight = datetime.combine(day, time.min, tzinfo=ZoneInfo(read.sc.tz))
    for g in history.summarized_day(read.db, read.sc, day, recordings):
        assert g.key is not None
        assert g.first_at is not None
        assert g.last_at is not None
        # (both moments are known when the recording had no other day in its month)
        known = (
            {at for at in (g.first_at, g.last_at) if at != midnight}
            if not g.counts["day_precision"]
            else set()
        )
        precision = "minute" if g.counts["minute_precision"] else "second"
        for at in sorted(known) or [datetime.combine(day, time.min, tzinfo=UTC)]:
            out.append(EventRow(
                uuid.UUID(int=0), at, None, 0, None, False, True, g.counts["completed"] == g.counts["plays"], False, g.track_id,
                g.ext_id, g.title, g.artist, g.album, g.source_key, precision if known else "day", None, None, None, day, g.key,
            ))  # fmt: skip
    return sorted(out, key=lambda e: e.started_at)


def moment(ctx: Context, event: EventRow | None) -> dict[str, Any] | None:
    """A play as a date on a page: what was played, and how exactly the time is known."""
    if event is None:
        return None
    names = named(ctx, [str(event.track_id)] if event.track_id is not None else [])
    return {
        "day": event.local_day.isoformat(), "at": utc_iso(event.started_at), "time_precision": event.time_precision,
        "days_ago": (ctx.today - event.local_day) // timedelta(days=1),
        "recording": name_of(event.key, event.track_id, names, event.title_snapshot, event.artist_snapshot),
    }  # fmt: skip
