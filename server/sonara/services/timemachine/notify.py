"""Time Machine notifications (category ``timemachine``, decisions §11.3): the category's rules for
``notifications.notify`` (:data:`notifications.CATEGORY_HOOKS`) and the sender the daily job and Flow use.

Opt-in: :func:`wanted` refuses everything until the person turns on ``preferences.timemachine.notifications`` (and
while Time Machine is off for the server or for them). The category is in ``PRIVATE_CATEGORIES``: modules and
webhooks' module delivery never get these notifications.

:func:`deliver` sends one notification of a kind once per (kind, subject, period) through ``timemachine_ledger``:

* nothing while a migration runs in this context (an import never notifies, decisions §11.2);
* nothing unless :func:`wanted` says yes, the person is active, holds ``library.stream`` and hasn't muted the
  category (no ledger row then: a later run may send it);
* nothing twice: the ledger row is claimed first (``INSERT … ON CONFLICT DO NOTHING``), so concurrent senders send
  once and an anniversary fires once a year per subject (the period is the year);
* during the person's Time Machine quiet hours (their time zone) the notification is held: the ledger row keeps its
  title, body and data (``notification``) and the end of the quiet hours (``due_at``); the hourly tick's
  :func:`deliver_due` sends it then (or drops it when the person turned notifications off, or it went stale);
* Flow's notifications (kind ``flow``) are limited to :data:`FLOW_PER_DAY` a day per person.

The daily job sends at most one ``memories_today`` and one ``anniversary`` digest a day (subject ``day`` and
``digest``, period the local date) and memory reminders (subject the memory id, period its ``remind_on``).

``data`` carries ids, day-precision dates, codes and counts only (``events.clean``); the notification's own data is
``{"event": kind, ...}`` (never ``kind``: the web routes ``kind: "flow"`` to Flow).
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import TimeMachineLedger, User
from sonara.services.timemachine import config, events, preferences

CATEGORY = "timemachine"
KINDS = ("memories_today", "anniversary", "reminder", "flow")
# a held "today" notification is dropped once the person's day it was about is over
DAY_KINDS = frozenset({"memories_today", "anniversary"})
FLOW_PER_DAY = 10
STALE_AFTER = timedelta(hours=48)
DUE_PER_RUN = 500

Status = Literal["sent", "held", "duplicate", "off", "unavailable", "importing", "limited"]

__all__ = [
    "CATEGORY",
    "FLOW_PER_DAY",
    "KINDS",
    "Outcome",
    "claim",
    "claimed",
    "deliver",
    "deliver_due",
    "quiet_at",
    "quiet_until",
    "reachable",
    "send",
    "wanted",
]


@dataclasses.dataclass(frozen=True)
class Outcome:
    """What :func:`deliver` did: ``sent``, ``held`` (quiet hours; ``due_at``), ``duplicate`` (the ledger has it),
    ``off`` (Time Machine or its notifications off), ``unavailable`` (inactive person, no permission, category
    muted), ``importing`` (inside a migration), ``limited`` (Flow's daily limit reached)."""

    status: Status
    due_at: datetime | None = None
    notification_id: uuid.UUID | None = None

    @property
    def delivered(self) -> bool:
        return self.status in ("sent", "held")


def wanted(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether the person gets this Time Machine notification: Time Machine on (server and person) and the person's
    ``notifications`` preference on (off by default)."""
    if not config.enabled(db):
        return False
    prefs = preferences.get(db, user_id)
    return prefs.enabled and prefs.notifications


# --- quiet hours ------------------------------------------------------------------------------------------------------


def _clock(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def quiet_at(quiet: preferences.QuietHours, local: time) -> bool:
    """Whether the local clock time ``local`` falls in ``quiet`` (``start`` after ``end`` spans midnight; equal
    times make an empty window)."""
    if not quiet.enabled:
        return False
    start, end, now = _clock(quiet.start), _clock(quiet.end), local.replace(second=0, microsecond=0)
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


def quiet_until(db: Session, user_id: uuid.UUID, at: datetime | None = None) -> datetime:
    """The next end of the person's quiet hours after ``at`` (UTC; their wall clock, so a daylight saving change
    moves it with them)."""
    at = at or utcnow()
    zone = preferences.zone(db, user_id)
    end = _clock(preferences.get(db, user_id).quiet_hours.end)
    local = at.astimezone(zone)
    candidate = datetime.combine(local.date(), end, tzinfo=zone)
    if candidate <= local:
        candidate = datetime.combine(local.date() + timedelta(days=1), end, tzinfo=zone)
    return candidate.astimezone(at.tzinfo or zone)


# --- the ledger -------------------------------------------------------------------------------------------------------


def _key(kind: str, subject_key: str, period_key: str) -> tuple[str, str, str]:
    return kind[:32], subject_key[:120], period_key[:32]


def claim(db: Session, user_id: uuid.UUID, kind: str, subject_key: str, period_key: str) -> bool:
    """Write a ledger row for (kind, subject, period) as done now; False when it was there already (concurrent
    callers: one wins). The daily job claims its events with it (``memory_available``, ``anniversary_reached``)."""
    kind, subject_key, period_key = _key(kind, subject_key, period_key)
    stmt = insert(TimeMachineLedger).values(
        id=uuid.uuid4(), user_id=user_id, kind=kind, subject_key=subject_key, period_key=period_key, sent_at=utcnow(),
    ).on_conflict_do_nothing(index_elements=["user_id", "kind", "subject_key", "period_key"]).returning(
        TimeMachineLedger.id)  # fmt: skip
    return db.execute(stmt).scalar() is not None


def claimed(db: Session, user_id: uuid.UUID, kind: str, subject_key: str, period_key: str) -> bool:
    """Whether the ledger already has (kind, subject, period) for the person (sent, held or dropped)."""
    kind, subject_key, period_key = _key(kind, subject_key, period_key)
    return db.scalar(select(TimeMachineLedger.id).where(
        TimeMachineLedger.user_id == user_id, TimeMachineLedger.kind == kind,
        TimeMachineLedger.subject_key == subject_key, TimeMachineLedger.period_key == period_key,
    ).limit(1)) is not None  # fmt: skip


def _importing() -> bool:
    from sonara.services.flow.context import current_migration

    return current_migration.get() is not None


def reachable(db: Session, user_id: uuid.UUID) -> bool:
    """Whether the person can get notifications of the category now: active, holding its permission, not muted."""
    from sonara.services import notifications

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return False
    if not notifications.available(user, notifications.CATEGORIES[CATEGORY]):
        return False
    return CATEGORY not in notifications.muted(db, user_id)


def _flow_today(db: Session, user_id: uuid.UUID, now: datetime) -> int:
    return int(db.scalar(select(func.count()).select_from(TimeMachineLedger).where(
        TimeMachineLedger.user_id == user_id, TimeMachineLedger.kind == "flow",
        TimeMachineLedger.created_at >= now - timedelta(days=1),
    )) or 0)  # fmt: skip


def _notify(db: Session, user_id: uuid.UUID, payload: dict[str, Any]) -> uuid.UUID | None:
    from sonara.services import notifications

    row = notifications.notify(db, user_id, CATEGORY, str(payload.get("title") or ""), str(payload.get("body") or ""),
                               data=dict(payload.get("data") or {}))  # fmt: skip
    return row.id if row is not None else None


def deliver(
    db: Session,
    user_id: uuid.UUID,
    kind: str,
    title: str,
    body: str = "",
    *,
    subject_key: str,
    period_key: str,
    data: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> Outcome:
    """Send (or hold) one Time Machine notification of ``kind`` once per (``kind``, ``subject_key``, ``period_key``);
    see the module docstring. ``data`` holds ids, day-precision dates, codes and counts only (ValueError otherwise)."""
    if kind not in KINDS:
        raise ValueError(f"unknown Time Machine notification kind {kind!r}")
    if data and "kind" in data:  # the web routes notifications by data.kind (a "flow" kind opens Flow)
        raise ValueError("Time Machine notification data names its kind as 'event'")
    clean: dict[str, Any] = {**events.clean(data or {}), "event": kind}
    payload: dict[str, Any] = {"title": title[:200], "body": body[:2000], "data": clean}
    if _importing():
        return Outcome("importing")
    if not wanted(db, user_id, clean):
        return Outcome("off")
    if not reachable(db, user_id):
        return Outcome("unavailable")
    now = now or utcnow()
    if kind == "flow" and _flow_today(db, user_id, now) >= FLOW_PER_DAY:
        return Outcome("limited")
    if not claim(db, user_id, kind, subject_key, period_key):
        return Outcome("duplicate")
    row = _ledger(db, user_id, kind, subject_key, period_key)
    if preferences.in_quiet_hours(db, user_id, now):
        row.due_at, row.sent_at, row.notification = quiet_until(db, user_id, now), None, payload
        db.flush()
        return Outcome("held", due_at=row.due_at)
    sent = _notify(db, user_id, payload)
    if sent is None:  # refused after all (a category rule changed in between): a later run may send it
        db.execute(delete(TimeMachineLedger).where(TimeMachineLedger.id == row.id))
        return Outcome("unavailable")
    row.sent_at = now
    db.flush()
    return Outcome("sent", notification_id=sent)


def _ledger(
    db: Session, user_id: uuid.UUID, kind: str, subject_key: str, period_key: str
) -> TimeMachineLedger:
    kind, subject_key, period_key = _key(kind, subject_key, period_key)
    row = db.scalar(select(TimeMachineLedger).where(
        TimeMachineLedger.user_id == user_id, TimeMachineLedger.kind == kind,
        TimeMachineLedger.subject_key == subject_key, TimeMachineLedger.period_key == period_key))  # fmt: skip
    assert row is not None
    return row


def send(
    db: Session,
    user_id: uuid.UUID,
    kind: str,
    title: str,
    body: str = "",
    *,
    subject_key: str,
    period_key: str,
    data: dict[str, Any] | None = None,
) -> bool:
    """:func:`deliver`, answering whether the notification was sent or held for the end of the quiet hours (False:
    off, a duplicate, during an import, or not available to the person)."""
    return deliver(db, user_id, kind, title, body, subject_key=subject_key, period_key=period_key,
                   data=data).delivered  # fmt: skip


def _stale(db: Session, row: TimeMachineLedger, now: datetime) -> bool:
    if row.due_at is not None and now - row.due_at > STALE_AFTER:
        return True
    if row.kind in DAY_KINDS:
        try:
            day = date.fromisoformat(row.period_key)
        except ValueError:
            return False
        return now.astimezone(preferences.zone(db, row.user_id)).date() != day
    return False


def deliver_due(db: Session, *, now: datetime | None = None, limit: int = DUE_PER_RUN) -> int:
    """The hourly tick's step: send held notifications whose quiet hours are over, oldest first. One is dropped
    (kept in the ledger, so it isn't sent again) when the person turned Time Machine or its notifications off, the
    category is muted or no longer available to them, or it went stale (a "today" notification after that day, any
    other more than 48 hours late); one whose person's quiet hours moved is held again. Returns how many were sent."""
    now = now or utcnow()
    rows = list(db.scalars(
        select(TimeMachineLedger)
        .where(TimeMachineLedger.sent_at.is_(None), TimeMachineLedger.due_at.is_not(None),
               TimeMachineLedger.due_at <= now)
        .order_by(TimeMachineLedger.due_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ))  # fmt: skip
    sent = 0
    for row in rows:
        payload = row.notification
        if (
            not payload
            or _stale(db, row, now)
            or not wanted(db, row.user_id, payload.get("data"))
            or not reachable(db, row.user_id)
        ):
            _drop(db, row)
            continue
        if preferences.in_quiet_hours(db, row.user_id, now):
            row.due_at = quiet_until(db, row.user_id, now)
            continue
        if _notify(db, row.user_id, payload) is None:
            _drop(db, row)
            continue
        db.execute(update(TimeMachineLedger).where(TimeMachineLedger.id == row.id)
                   .values(sent_at=now, notification=None))  # fmt: skip
        sent += 1
    db.flush()
    return sent


def _drop(db: Session, row: TimeMachineLedger) -> None:
    db.execute(
        update(TimeMachineLedger).where(TimeMachineLedger.id == row.id).values(due_at=None, notification=None)
    )
