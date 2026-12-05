"""WN: release reminders (§53.11). ``release_reminders`` per person, release group and offset (days before; the
person's ``preferences.watch`` offsets or the server's ``watch.reminder_offsets_days``, a profile may override).
Created when a person follows or monitors an artist with an upcoming release (:func:`ensure_for_follow`) or asks for
one; due in the person's time zone (``clock.today_for``). A month or year precision never produces "1 day before"
(WX6): such reminders wait until the day is known (``precision`` and ``date_seen`` record what they were computed
from). Events ``watch.release_approaching`` / ``watch.release_due`` (user scope); history ``reminder_*``.

* **Creating:** :func:`create` (the person asks; their offsets replace the release's pending ones), automatic ones
  after a follow or monitor (:func:`ensure_for_follow`, WE) and when a release still to come is announced to the
  person (:func:`ensure_for_release`, called by ``notify.send``). Automatic reminders need the person's reminders on
  and the follow's notifications on; they never come back once the person cancelled one.
* **Rescheduling:** :func:`reschedule` (WR, on date changes and cancellations): ``due_on`` follows the new date and
  precision; a reminder whose day already passed is skipped, one already sent for the old date fires again for the
  new one; a cancelled or withdrawn release cancels its reminders. Each person with reminders is told once
  (``release_date_changed`` / ``release_delayed`` / ``release_cancelled``, ledger-keyed by the new date). The
  reminder pass also catches a date that changed without a call.
* **Sending:** :func:`run_due` (``watch.reminders``, every 10 minutes): reminders due today where the person is. When
  several of one release are due at once (a pass that didn't run), only the closest to the release is sent. A date
  passing isn't availability: the release-day text says so.

Nothing here touches music, playlists or history: cancelling a reminder only stops a notification.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import Artist, FollowedArtist, ReleaseGroup, ReleaseReminder, User
from sonara.models.watch import LIFECYCLES_UPCOMING, REMINDER_ORIGINS, REMINDER_STATES
from sonara.services import notifications
from sonara.services.watch import calendar, clock, events, history, notify, preferences
from sonara.services.watch.base import NotSupported, settings
from sonara.services.watch.types import ReleaseSummary, date_precision

MAX_OFFSETS = 5
MAX_PER_RUN = 1000  # reminders one pass looks at
MAX_GROUPS = 50  # upcoming releases of one artist that get automatic reminders
MAX_LIST = 500
REASONS = ("date_changed", "delayed", "cancelled")
GONE = ("cancelled", "withdrawn", "unavailable", "archived")  # nothing left to remind of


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
    precision: str = "unknown"  # the release date's precision when it was (re)scheduled
    date_seen: str | None = None  # the release date it was computed from


def _view(row: ReleaseReminder, release: ReleaseSummary | None) -> ReminderView:
    return ReminderView(id=row.id, release_group_id=row.release_group_id, offset_days=row.offset_days,
                        due_on=row.due_on, state=row.state, origin=row.origin, sent_at=row.sent_at, release=release,
                        precision=row.precision, date_seen=row.date_seen)  # fmt: skip


def _due(value: str | None, precision: str, offset: int) -> date | None:
    """The day a reminder is due: only for a day date (a month or year never gives "1 day before", WX6)."""
    if precision != "day" or not value:
        return None
    return date.fromisoformat(value) - timedelta(days=offset)


def still_to_come(group: ReleaseGroup, today: date) -> bool:
    """Whether a release is still to come for the person (``today`` theirs): not cancelled or withdrawn, and its day
    (or its whole month or year, if not already out) hasn't passed; an upcoming release without a date waits for one."""
    if group.lifecycle in GONE:
        return False
    value = group.first_release_date
    if not value:
        return group.lifecycle in LIFECYCLES_UPCOMING
    precision = date_precision(value)
    if precision == "day":
        return date.fromisoformat(value) >= today
    if precision not in ("month", "year"):
        return False
    return calendar.period_end(value) >= today and group.lifecycle not in calendar.RELEASED


def _person(db: Session, user: User | uuid.UUID) -> User | None:
    person = user if isinstance(user, User) else db.get(User, user)
    if person is None or not person.is_active or not person.has_permission("library.stream"):
        return None
    return person


def _offsets(values: list[int]) -> list[int]:
    chosen = sorted({int(v) for v in values}, reverse=True)
    if any(not 0 <= v <= 365 for v in chosen):
        raise ValidationFailed({"offsets": ["each reminder between 0 and 365 days before"]})
    if len(chosen) > MAX_OFFSETS:
        raise ValidationFailed({"offsets": [f"at most {MAX_OFFSETS} reminders for one release"]})
    return chosen


def auto_offsets(db: Session, person: User, follow: FollowedArtist | None = None) -> list[int]:
    """Offsets for automatic reminders: none when the person turned reminders off; their offsets (else the server's);
    a profile that sets ``reminders`` or ``reminder_offsets`` overrides them (WP's resolution; skipped until built)."""
    offsets = preferences.reminder_offsets(db, person)
    if not offsets or follow is None:
        return offsets
    from sonara.services.watch import profiles

    try:
        resolved = profiles.resolve(db, person, follow=follow, keys=["reminders", "reminder_offsets"])
    except NotSupported:
        return offsets
    on = resolved.get("reminders")
    if on is not None and on.value is False:
        return []
    chosen = resolved.get("reminder_offsets")
    if chosen is not None and isinstance(chosen.value, list) and chosen.value \
            and chosen.source not in ("library", "server"):  # fmt: skip
        try:
            return _offsets(chosen.value)
        except (ValidationFailed, TypeError, ValueError):
            return offsets
    return offsets


def _ensure(db: Session, person: User, group: ReleaseGroup, offsets: list[int], *, origin: str,
            revive: bool) -> int:  # fmt: skip
    """Reminders for these offsets (one per offset; an offset whose day passed is stored as skipped). ``revive``
    brings back cancelled and skipped ones (the person asked). Returns the pending reminders added."""
    today = clock.today_for(db, person)
    value = group.first_release_date
    precision = date_precision(value)
    existing = {r.offset_days: r for r in db.scalars(select(ReleaseReminder).where(
        ReleaseReminder.user_id == person.id, ReleaseReminder.release_group_id == group.id))}  # fmt: skip
    added = 0
    for offset in offsets:
        due = _due(value, precision, offset)
        state = "skipped" if due is not None and due < today else "pending"
        row = existing.get(offset)
        if row is None:
            stmt = insert(ReleaseReminder).values(
                id=uuid.uuid4(), user_id=person.id, release_group_id=group.id, offset_days=offset, due_on=due,
                precision=precision, state=state, origin=origin, date_seen=value,
            ).on_conflict_do_nothing(index_elements=["user_id", "release_group_id", "offset_days"]).returning(
                ReleaseReminder.id)  # fmt: skip
            if db.execute(stmt).scalar() is not None and state == "pending":
                added += 1
        elif revive and row.state in ("cancelled", "skipped"):
            row.state, row.due_on, row.precision, row.date_seen = state, due, precision, value
            row.origin, row.sent_at = origin, None
            added += int(state == "pending")
    db.flush()
    return added


# --- the person's reminders ----------------------------------------------------------------------------------------


def list_reminders(db: Session, user: User, *, state: str | None = None,
                   release_group_id: uuid.UUID | None = None) -> list[ReminderView]:  # fmt: skip
    """``GET /watch/reminders``: the person's reminders, soonest first.

    Without ``state``, every reminder but the cancelled ones; reminders of releases the person may no longer see
    (content restrictions) are left out."""
    if state is not None and state not in REMINDER_STATES:
        raise ValidationFailed({"state": [f"one of {', '.join(REMINDER_STATES)}"]})
    stmt = select(ReleaseReminder).where(ReleaseReminder.user_id == user.id)
    stmt = (
        stmt.where(ReleaseReminder.state == state)
        if state
        else stmt.where(ReleaseReminder.state != "cancelled")
    )
    if release_group_id is not None:
        stmt = stmt.where(ReleaseReminder.release_group_id == release_group_id)
    rows = list(db.scalars(stmt.order_by(ReleaseReminder.due_on.asc().nulls_last(),
                                         ReleaseReminder.offset_days.desc(), ReleaseReminder.id).limit(MAX_LIST)))  # fmt: skip
    seen = calendar.release_summaries(db, user, [r.release_group_id for r in rows])
    return [_view(r, seen[r.release_group_id]) for r in rows if r.release_group_id in seen]


def create(db: Session, user: User, release_group_id: uuid.UUID, *, offsets: list[int] | None = None,
           origin: str = "user") -> list[ReminderView]:  # fmt: skip
    """``POST /watch/reminders``: reminders for one upcoming release (``offsets`` None: the person's). Idempotent per
    offset. Records ``reminder_created``.

    When the person gives ``offsets``, the release's pending reminders become exactly those (others are cancelled);
    with none, their own offsets (or the server's, when they turned automatic reminders off) are added. A release
    already out, cancelled or withdrawn answers 409; one the person can't see, 404."""
    if origin not in REMINDER_ORIGINS:
        raise ValueError(f"unknown reminder origin {origin}")
    group = calendar.visible_group(db, user, release_group_id)
    if not still_to_come(group, clock.today_for(db, user)):
        raise Conflict(
            "This release is already out, cancelled or withdrawn: there's nothing to remind you of."
        )
    if offsets is not None:
        chosen = _offsets(offsets)
    else:
        chosen = _offsets(preferences.reminder_offsets(db, user) or list(settings(db).reminder_offsets_days))
    if not chosen:
        raise ValidationFailed({"offsets": ["choose when to be reminded (days before the release)"]})
    if offsets is not None and origin == "user":
        for row in db.scalars(select(ReleaseReminder).where(
                ReleaseReminder.user_id == user.id, ReleaseReminder.release_group_id == group.id,
                ReleaseReminder.state.in_(("pending", "skipped")),
                ReleaseReminder.offset_days.notin_(chosen))):  # fmt: skip
            row.state = "cancelled"
    _ensure(db, user, group, chosen, origin=origin, revive=True)
    history.record(db, "reminder_created", user_id=user.id, actor_id=user.id if origin == "user" else None,
                   release_group_id=group.id, details={"offsets": chosen, "title": group.title[:200],
                                                       "origin": origin})  # fmt: skip
    return list_reminders(db, user, release_group_id=group.id)


def delete(db: Session, user: User, reminder_id: uuid.UUID) -> None:
    """``DELETE /watch/reminders/{id}``: cancel one of the person's reminders."""
    row = db.get(ReleaseReminder, reminder_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Reminder not found.")
    if row.state == "cancelled":
        return
    row.state = "cancelled"
    history.record(db, "reminder_cancelled", user_id=user.id, actor_id=user.id,
                   release_group_id=row.release_group_id,
                   details={"offset_days": row.offset_days, "reason": "person"})  # fmt: skip
    db.flush()


# --- automatic reminders ------------------------------------------------------------------------------------------


def _follow(db: Session, user_id: uuid.UUID, artist_id: uuid.UUID | None,
            mbid: uuid.UUID | None) -> FollowedArtist | None:  # fmt: skip
    conditions = []
    if artist_id is not None:
        conditions.append(FollowedArtist.artist_id == artist_id)
    if mbid is not None:
        conditions.append(FollowedArtist.musicbrainz_artist_id == mbid)
    if not conditions:
        return None
    return db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == user_id, or_(*conditions))
                     .order_by(FollowedArtist.created_at).limit(1))  # fmt: skip


def ensure_for_follow(db: Session, user: User | uuid.UUID, *, artist_id: uuid.UUID | None = None,
                      musicbrainz_artist_id: uuid.UUID | None = None) -> int:  # fmt: skip
    """Automatic reminders for an artist's upcoming releases after the person follows or monitors them (when their
    reminders are on). Returns the reminders created. WE calls it, NotSupported-safe."""
    person = _person(db, user)
    if person is None or (artist_id is None and musicbrainz_artist_id is None):
        return 0
    follow = _follow(db, person.id, artist_id, musicbrainz_artist_id)
    if follow is not None and not follow.notify:
        return 0
    offsets = auto_offsets(db, person, follow)
    if not offsets:
        return 0
    conditions = []
    if artist_id is not None:
        conditions.append(ReleaseGroup.artist_id == artist_id)
        library_mbid = db.scalar(select(Artist.musicbrainz_id).where(Artist.id == artist_id))
        musicbrainz_artist_id = musicbrainz_artist_id or library_mbid
    if musicbrainz_artist_id is not None:
        conditions.append(ReleaseGroup.musicbrainz_artist_id == musicbrainz_artist_id)
    today = clock.today_for(db, person)
    groups = [g for g in db.scalars(select(ReleaseGroup).where(
        or_(*conditions), ReleaseGroup.lifecycle.notin_(GONE), calendar.in_window(today, None),
    ).order_by(ReleaseGroup.first_release_date, ReleaseGroup.id).limit(MAX_GROUPS)) if still_to_come(g, today)]  # fmt: skip
    seen = calendar.release_summaries(db, person, [g.id for g in groups])
    added = sum(_ensure(db, person, g, offsets, origin="auto", revive=False) for g in groups if g.id in seen)
    if added:
        history.record(db, "reminder_created", user_id=person.id, merge=True,
                       details={"count": added, "artist": follow.name if follow else None, "origin": "auto"})  # fmt: skip
    return added


def ensure_for_release(db: Session, user: User | uuid.UUID, release_group_id: uuid.UUID) -> int:
    """Automatic reminders for one release still to come that was announced to the person (``notify.send`` calls this
    for ``release_announced``). Nothing when the person already has (or cancelled) reminders for it."""
    person = _person(db, user)
    group = db.get(ReleaseGroup, release_group_id)
    if person is None or group is None or not still_to_come(group, clock.today_for(db, person)):
        return 0
    if db.scalar(select(ReleaseReminder.id).where(ReleaseReminder.user_id == person.id,
                                                  ReleaseReminder.release_group_id == group.id).limit(1)):  # fmt: skip
        return 0
    follow = _follow(db, person.id, group.artist_id, group.musicbrainz_artist_id)
    if follow is not None and not follow.notify:
        return 0
    offsets = auto_offsets(db, person, follow)
    if not offsets or group.id not in calendar.release_summaries(db, person, [group.id]):
        return 0
    added = _ensure(db, person, group, offsets, origin="auto", revive=False)
    if added:
        history.record(db, "reminder_created", user_id=person.id, release_group_id=group.id,
                       details={"count": added, "title": group.title[:200], "origin": "auto"})  # fmt: skip
    return added


# --- date changes -------------------------------------------------------------------------------------------------


def _move(row: ReleaseReminder, value: str | None, precision: str, today: date) -> bool:
    """Follow a new date: due again when its day is still ahead (even if it was sent for the old date), skipped when
    it passed, waiting while the day isn't known. Returns whether anything changed."""
    if row.state == "cancelled" or (row.date_seen == value and row.precision == precision):
        return False
    due = _due(value, precision, row.offset_days)
    row.date_seen, row.precision, row.due_on = value, precision, due
    if due is None or due >= today:
        row.state, row.sent_at = "pending", None
    elif row.state == "pending":
        row.state = "skipped"
    return True


def reschedule(db: Session, release_group_id: uuid.UUID, *, reason: str = "date_changed") -> int:
    """WR calls this when a release's date changes (``reason`` ``date_changed`` or ``delayed``) or it's cancelled or
    withdrawn (``cancelled``): recompute ``due_on`` from the new date and precision (or cancel), and notify each
    person with reminders once (ledger-keyed). Returns the reminders changed."""
    if reason not in REASONS:
        raise ValueError(f"unknown reschedule reason {reason}")
    group = db.get(ReleaseGroup, release_group_id)
    if group is None:
        return 0
    rows = list(db.scalars(select(ReleaseReminder).where(ReleaseReminder.release_group_id == group.id,
                                                         ReleaseReminder.state != "cancelled")))  # fmt: skip
    by_person: dict[uuid.UUID, list[ReleaseReminder]] = defaultdict(list)
    for row in rows:
        by_person[row.user_id].append(row)
    ended = reason == "cancelled" or group.lifecycle in ("cancelled", "withdrawn")
    value = group.first_release_date
    precision = date_precision(value)
    link = f"/watch/releases/{group.id}"
    subject = f"rg:{group.id}"
    changed = 0
    for user_id, own in by_person.items():
        person = _person(db, user_id)
        if ended:
            hits = [r for r in own if r.state in ("pending", "skipped")]
            for r in hits:
                r.state = "cancelled"
            changed += len(hits)
            history.record(db, "reminder_cancelled", user_id=user_id, release_group_id=group.id,
                           details={"reason": "release_cancelled", "count": len(hits),
                                    "title": group.title[:200]})  # fmt: skip
            if person is not None:
                word = "withdrawn" if group.lifecycle == "withdrawn" else "cancelled"
                notify.send(db, person, "release_cancelled", subject_key=subject, link=link, severity="warning",
                            title=f"{group.title} was {word}",
                            body="Your reminders for it are cancelled. Music already in your library stays.",
                            data={"release_group_id": group.id, "artist_id": group.artist_id,
                                  "lifecycle": group.lifecycle})  # fmt: skip
            continue
        today = clock.today_for(db, person or user_id)
        old = {r.date_seen for r in own}
        moved = [r for r in own if _move(r, value, precision, today)]
        if not moved:
            continue
        changed += len(moved)
        before = next((d for d in old if d != value), None)
        history.record(db, "reminder_rescheduled", user_id=user_id, release_group_id=group.id,
                       details={"old_date": before, "new_date": value, "count": len(moved),
                                "title": group.title[:200]})  # fmt: skip
        if person is None:
            continue
        kind = "release_delayed" if reason == "delayed" else "release_date_changed"
        when = calendar.date_text(value, precision)
        title = f"{group.title} was delayed to {when}" if kind == "release_delayed" else \
            f"{group.title}: new date {when}"  # fmt: skip
        body = (f"It was expected {calendar.date_text(before)}. " if before else "") + (
            "Your reminders follow the new date." if precision == "day"
            else "Your reminders wait until the day is announced.")  # fmt: skip
        notify.send(db, person, kind, subject_key=subject, variant=value or "unknown", link=link, title=title,
                    body=body, data={"release_group_id": group.id, "artist_id": group.artist_id,
                                     "old_date": before, "new_date": value, "date_precision": precision})  # fmt: skip
    db.flush()
    return changed


# --- the reminder pass --------------------------------------------------------------------------------------------


def _send(db: Session, person: User, group: ReleaseGroup, row: ReleaseReminder, days_left: int,
          release: ReleaseSummary) -> None:  # fmt: skip
    value = group.first_release_date or ""
    artist = release.artist_name or group.artist_name or "An artist you follow"
    unsure = " The date isn't confirmed yet." if group.date_confidence in calendar.UNCERTAIN else ""
    if days_left == 0:
        kind, title, variant = "release_day", f"Out today: {group.title}", value
        body = (f"{artist}. Expected today; it can take a while to show up in catalogs and download sources."
                + unsure)  # fmt: skip
    else:
        when = "tomorrow" if days_left == 1 else f"in {days_left} days"
        kind, title, variant = "reminder", f"{group.title} comes out {when}", f"{value}:{row.offset_days}"
        body = f"{artist} · expected {calendar.date_text(value, 'day')}." + unsure
    notify.send(db, person, kind, subject_key=f"rg:{group.id}", variant=variant, link=f"/watch/releases/{group.id}",
                title=title, body=body,
                data={"release_group_id": group.id, "artist_id": group.artist_id, "reminder_id": row.id,
                      "release_date": value, "days_before": days_left})  # fmt: skip
    payload: dict[str, Any] = {"release_group_id": group.id, "reminder_id": row.id, "title": group.title,
                               "artist_id": group.artist_id, "release_date": value}  # fmt: skip
    if days_left == 0:
        events.emit_user(db, "watch.release_due", person.id, payload)
    else:
        events.emit_user(db, "watch.release_approaching", person.id,
                         {**payload, "date_precision": "day", "days_before": days_left})  # fmt: skip
    events.publish(db, [person.id], "watch.reminder_due", {"reminder_id": row.id, "release_group_id": group.id,
                                                           "offset_days": row.offset_days})  # fmt: skip
    history.record(db, "reminder_sent", user_id=person.id, release_group_id=group.id,
                   details={"offset_days": row.offset_days, "days_before": days_left, "release_date": value,
                            "title": group.title[:200]})  # fmt: skip


def run_due(db: Session) -> dict[str, int]:
    """``watch.reminders``: send reminders due today in each person's time zone (``watch.release_approaching`` for
    offsets above 0, ``watch.release_due`` for 0)."""
    result = {"sent": 0, "skipped": 0, "cancelled": 0, "outbound": notifications.deliver_deferred(db)}
    horizon = clock.today_utc() + timedelta(days=1)  # time zones run up to a day ahead of UTC
    rows = list(db.scalars(select(ReleaseReminder).where(
        ReleaseReminder.state == "pending", ReleaseReminder.due_on.isnot(None), ReleaseReminder.due_on <= horizon,
    ).order_by(ReleaseReminder.due_on, ReleaseReminder.user_id, ReleaseReminder.id).limit(MAX_PER_RUN)))  # fmt: skip
    buckets: dict[tuple[uuid.UUID, uuid.UUID], list[ReleaseReminder]] = defaultdict(list)
    for row in rows:
        buckets[(row.user_id, row.release_group_id)].append(row)
    for (user_id, group_id), own in buckets.items():
        group = db.get(ReleaseGroup, group_id)
        person = _person(db, user_id)
        if group is None or person is None:
            for r in own:
                r.state = "skipped"
            result["skipped"] += len(own)
            continue
        today = clock.today_for(db, person)
        value = group.first_release_date
        for r in own:  # a date that changed without a reschedule call
            _move(r, value, date_precision(value), today)
        due = [r for r in own if r.state == "pending" and r.due_on is not None and r.due_on <= today]
        if not due:
            continue
        if group.lifecycle in GONE:
            for r in due:
                r.state = "cancelled"
            result["cancelled"] += len(due)
            continue
        release_day = date.fromisoformat(value) if value and date_precision(value) == "day" else None
        release = calendar.release_summaries(db, person, [group.id]).get(group.id)
        if release_day is None or release_day < today or release is None \
                or not preferences.get(db, person).reminders:  # fmt: skip
            for r in due:
                r.state = "skipped"
            result["skipped"] += len(due)
            continue
        chosen = min(due, key=lambda r: r.offset_days)
        for r in due:
            if r is not chosen:
                r.state = "skipped"
                result["skipped"] += 1
        _send(db, person, group, chosen, (release_day - today).days, release)
        chosen.state, chosen.sent_at = "sent", clock.now()
        result["sent"] += 1
    db.flush()
    return result


__all__ = ["ReminderView", "auto_offsets", "create", "delete", "ensure_for_follow", "ensure_for_release",
           "list_reminders", "reschedule", "run_due", "still_to_come"]  # fmt: skip
