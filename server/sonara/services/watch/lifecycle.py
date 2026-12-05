"""WR: the catalog lifecycle of release groups (§53.9; decisions 8). The shared row's ``lifecycle`` is catalog level
only (``LIFECYCLES``); "authorized acquisition available", "acquired" and "completed" are per person and derived.

Transitions (each one a ``lifecycle`` change event through ``changes.record``, history through ``watch/history``,
the matching system event — ``watch.release_date_changed``, ``watch.release_delayed``, ``watch.release_cancelled``,
``watch.release_available`` — and, on date changes and cancellations, WN's ``reminders.reschedule``,
NotSupported-safe):

* the date passes (day precision: the release's own day in ``release_timezone`` or UTC through the clock seam;
  month/year precision: only when the period ended, or an edition with a passed day date or a complete tracklist
  exists) → ``released``;
* a tracklist (or a listed edition) is available → ``available``;
* a date moves later → ``delayed`` (and back to ``scheduled``/``announced`` once confirmed);
* every edition cancelled/withdrawn → ``cancelled``/``withdrawn``;
* singles of an announced album out → ``pre_release``; some editions out → ``partially_released``.

Call sites (WE's pass and WR's store functions): ``before = GroupState.of(group)`` before storing a group's new
values, ``after_store(db, group, provider=…, before=before)`` after; ``advance(db)`` from the release-day step for
groups whose date passed without a refresh.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from sonara.models import ReleaseGroup
from sonara.services.watch.base import not_built
from sonara.services.watch.types import Lifecycle, Transition


@dataclass(slots=True, frozen=True)
class GroupState:
    """What a release group looked like before a store (to classify changes afterwards)."""

    lifecycle: str
    date: str | None
    date_precision: str
    date_confidence: str | None
    release_timezone: str | None

    @classmethod
    def of(cls, group: ReleaseGroup) -> GroupState:
        return cls(lifecycle=group.lifecycle, date=group.first_release_date, date_precision=group.date_precision,
                   date_confidence=group.date_confidence, release_timezone=group.release_timezone)  # fmt: skip


def after_store(db: Session, group: ReleaseGroup, *, provider: str | None,
                before: GroupState | None) -> list[Transition]:  # fmt: skip
    """After a store of ``group`` (``before`` None: it's new): set precision/confidence/lifecycle, write date
    history and change events, emit events, reschedule reminders. Returns the transitions made (possibly none)."""
    not_built("Release lifecycle")


def transition(db: Session, group: ReleaseGroup, after: Lifecycle, *, reason: str,
               at: datetime | None = None) -> Transition | None:  # fmt: skip
    """Move one group to ``after`` (None when it's already there) with everything a transition does."""
    not_built("Release lifecycle")


def advance(db: Session, *, limit: int = 200) -> list[Transition]:
    """Groups whose date passed (through the clock seam) or whose editions changed state move on, at most ``limit``
    per call, oldest first."""
    not_built("Release lifecycle")


__all__ = ["GroupState", "advance", "after_store", "transition"]
