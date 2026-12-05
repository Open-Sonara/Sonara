"""WN: release reminders (§53.11). ``release_reminders`` per person, release group and offset (days before; the
person's ``preferences.watch`` offsets or the server's ``watch.reminder_offsets_days``, a profile may override).
Created when a person follows or monitors an artist with an upcoming release (:func:`ensure_for_follow`) or asks for
one; due in the person's time zone (``clock.today_for``). A month or year precision never produces "1 day before"
(WX6): such reminders wait until the day is known (``precision`` and ``date_seen`` record what they were computed
from). Events ``watch.release_approaching`` / ``watch.release_due`` (user scope); history ``reminder_*``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import not_built
from sonara.services.watch.types import ReleaseSummary


@dataclass(slots=True)
class ReminderView:
    id: uuid.UUID
    release_group_id: uuid.UUID
    offset_days: int
    due_on: date | None  # None while the release's day isn't known
    state: str  # pending, sent, cancelled, skipped
    origin: str  # auto, user, flow
    sent_at: datetime | None
    release: ReleaseSummary | None = None


def list_reminders(db: Session, user: User, *, state: str | None = None,
                   release_group_id: uuid.UUID | None = None) -> list[ReminderView]:  # fmt: skip
    """``GET /watch/reminders``: the person's reminders, soonest first."""
    not_built("Release reminders")


def create(db: Session, user: User, release_group_id: uuid.UUID, *, offsets: list[int] | None = None,
           origin: str = "user") -> list[ReminderView]:  # fmt: skip
    """``POST /watch/reminders``: reminders for one upcoming release (``offsets`` None: the person's). Idempotent per
    offset. Records ``reminder_created``."""
    not_built("Release reminders")


def delete(db: Session, user: User, reminder_id: uuid.UUID) -> None:
    """``DELETE /watch/reminders/{id}``: cancel one of the person's reminders."""
    not_built("Release reminders")


def ensure_for_follow(db: Session, user: User | uuid.UUID, *, artist_id: uuid.UUID | None = None,
                      musicbrainz_artist_id: uuid.UUID | None = None) -> int:  # fmt: skip
    """Automatic reminders for an artist's upcoming releases after the person follows or monitors them (when their
    reminders are on). Returns the reminders created. WE calls it, NotSupported-safe."""
    not_built("Release reminders")


def reschedule(db: Session, release_group_id: uuid.UUID, *, reason: str = "date_changed") -> int:
    """WR calls this when a release's date changes (``reason`` ``date_changed`` or ``delayed``) or it's cancelled or
    withdrawn (``cancelled``): recompute ``due_on`` from the new date and precision (or cancel), and notify each
    person with reminders once (ledger-keyed). Returns the reminders changed."""
    not_built("Release reminders")


def run_due(db: Session) -> dict[str, int]:
    """``watch.reminders``: send reminders due today in each person's time zone (``watch.release_approaching`` for
    offsets above 0, ``watch.release_due`` for 0)."""
    not_built("Release reminders")


__all__ = ["ReminderView", "create", "delete", "ensure_for_follow", "list_reminders", "reschedule", "run_due"]
