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

What "confirmed" means for a delay: ``delayed`` stays while the release is still to come (it's news people want to
see), and goes back to ``scheduled``/``announced`` when the date moves earlier again; the date passing makes it
``released`` as usual. A release seen for the first time gets its state without a transition: announcing new
releases is ``collections/announce.py``'s job, so a new group never notifies twice.

People told about a transition (history rows and notifications through WN's ``notify.send``) are the ones following
or monitoring the release's artist (by library artist or MusicBrainz id; a paused monitor still follows if it
follows) and the owners of collections monitoring the release or the artist, each once, and only when the release is
visible to them (content restrictions). Notifications honour the follow's or the collection's ``notify``.
"""

from __future__ import annotations

import calendar as _calendar
import contextlib
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, cast

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.models import Collection, FollowedArtist, ReleaseEdition, ReleaseEditionTrack, ReleaseGroup, User
from sonara.models.watch import LIFECYCLES_UPCOMING
from sonara.services.watch import changes, clock, events, history, notify, reminders
from sonara.services.watch.base import NotSupported
from sonara.services.watch.types import Lifecycle, Transition, date_precision, item_key

OUT = (
    "released",
    "available",
)  # the release is out (a date passing alone isn't availability for acquisition)
ENDED = ("cancelled", "withdrawn")
UPCOMING = LIFECYCLES_UPCOMING
_GONE = ("cancelled", "withdrawn")  # edition statuses that don't count as releasing anything
NEWS_DAYS = 30  # a release that came out longer ago than this is catalog news, never "released" news (WC33)
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")  # fmt: skip


# --- catalog dates (YYYY, YYYY-MM, YYYY-MM-DD) ---------------------------------------------------------------------


def period(value: str | None) -> tuple[date, date] | None:
    """The first and last day a catalog date covers (a day, a month or a year); None for anything else."""
    if not value:
        return None
    try:
        if len(value) == 10:
            day = date.fromisoformat(value)
            return day, day
        if len(value) == 7:
            year, month = int(value[:4]), int(value[5:7])
            return date(year, month, 1), date(year, month, _calendar.monthrange(year, month)[1])
        if len(value) == 4:
            year = int(value)
            return date(year, 1, 1), date(year, 12, 31)
    except ValueError:
        return None
    return None


def passes_on(value: str | None) -> date | None:
    """The first day ``value`` counts as passed: the day itself for a day date; the day after the month or year for
    the others (a month or a year is never "out" before it ends, WC11)."""
    span = period(value)
    if span is None:
        return None
    return span[0] if date_precision(value) == "day" else span[1] + timedelta(days=1)


def date_out(value: str | None, today: date, *, listed: bool = False) -> bool:
    """Whether a catalog date has passed on ``today``: a day date once it has begun; a month or a year once it has
    ended, or once it has begun when a provider lists the tracklist (``listed``, decisions 8)."""
    span = period(value)
    if span is None:
        return False
    if date_precision(value) == "day":
        return span[0] <= today
    return span[1] < today or (listed and span[0] <= today)


def later(old: str | None, new: str | None) -> bool:
    """Whether ``new`` lies wholly after ``old`` (a delay; a more precise date inside the old period isn't one)."""
    a, b = period(old), period(new)
    return a is not None and b is not None and b[0] > a[1]


def earlier(old: str | None, new: str | None) -> bool:
    """Whether ``new`` lies wholly before ``old``."""
    a, b = period(old), period(new)
    return a is not None and b is not None and b[1] < a[0]


def recent(value: str | None, today: date, *, days: int = NEWS_DAYS) -> bool:
    """Whether a release dated ``value`` came out at most ``days`` ago (or is still to come); undated: no."""
    passes = passes_on(value)
    return passes is not None and (today - passes).days <= days


def format_date(value: str | None) -> str:
    """A catalog date at its own precision, in words ("22 May 2026", "May 2026", "2026"); never a made-up day."""
    span = period(value)
    if span is None or value is None:
        return "no date yet"
    precision = date_precision(value)
    if precision == "day":
        return f"{span[0].day} {_MONTHS[span[0].month - 1]} {span[0].year}"
    if precision == "month":
        return f"{_MONTHS[span[0].month - 1]} {span[0].year}"
    return str(span[0].year)


def out_clause(column: Any, today: date, *, listed: Any = None) -> Any:
    """SQL for :func:`date_out` over a catalog date column (``listed`` an SQL condition, or None)."""
    day, month, year = today.isoformat(), today.isoformat()[:7], today.isoformat()[:4]
    n = func.length(column)
    month_out = column < month if listed is None else or_(column < month, and_(listed, column <= month))
    year_out = column < year if listed is None else or_(column < year, and_(listed, column <= year))
    return or_(and_(n == 10, column <= day), and_(n == 7, month_out), and_(n == 4, year_out))


# --- the state ----------------------------------------------------------------------------------------------------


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


def _editions(db: Session, group: ReleaseGroup) -> list[ReleaseEdition]:
    if group.id is None:
        return []
    return list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == group.id)))


def _single_out(db: Session, group: ReleaseGroup, today: date) -> bool:
    """Whether recordings of the release are already out on an earlier release (a single before its album, WC22)."""
    if group.id is None:
        return False
    return bool(db.scalar(select(ReleaseEditionTrack.id).join(
        ReleaseEdition, ReleaseEdition.id == ReleaseEditionTrack.edition_id).where(
        ReleaseEdition.release_group_id == group.id, ReleaseEditionTrack.available_since.isnot(None),
        out_clause(ReleaseEditionTrack.available_since, today)).limit(1)))  # fmt: skip


def derive(db: Session, group: ReleaseGroup, *, today: date | None = None,
           sticky: bool = True) -> tuple[Lifecycle, str]:  # fmt: skip
    """The lifecycle the catalog rows say ``group`` is in now, and why (``date_passed``, ``edition_released``,
    ``tracklist_listed``, ``edition_cancelled``, ``edition_withdrawn``, ``single_out``, ``date_known``…). A
    ``delayed`` release stays delayed while it's still to come (``sticky``)."""
    today = today or clock.release_today(group)
    editions = _editions(db, group)
    live = [e for e in editions if e.status not in _GONE]
    if editions and not live:
        if all(e.status == "cancelled" for e in editions):
            return "cancelled", "edition_cancelled"
        return "withdrawn", "edition_withdrawn"
    value = group.first_release_date
    precision = date_precision(value)
    listed = any(e.catalog_state == "complete" for e in live)
    edition_out = any(
        date_precision(e.release_date) == "day" and date_out(e.release_date, today) for e in live
    )
    if date_out(value, today, listed=listed) or (edition_out and precision != "day"):
        reason = ("date_passed" if date_out(value, today)
                  else "tracklist_listed" if date_out(value, today, listed=listed) else "edition_released")  # fmt: skip
        return ("available" if listed else "released"), reason
    if edition_out:  # the release's day is still to come, but one of its editions is out (another region)
        return "partially_released", "edition_released"
    if _single_out(db, group, today):
        return "pre_release", "single_out"
    if sticky and group.lifecycle == "delayed":
        return "delayed", "date_moved_later"
    if precision == "day":
        return "scheduled", "date_known"
    if precision in ("month", "year"):
        return "announced", "date_known"
    return "unconfirmed", "no_date"


def _confidence(group: ReleaseGroup) -> str | None:
    """``conflicting`` when providers give dates that can't both be true (neither refines the other), ``official``
    for a person's verified override, ``catalog`` for a catalog listing (WC24: MusicBrainz's future dates are editors'
    entries, not official announcements); None without a date. A feed's ``unconfirmed`` stays until a catalog dates
    it."""
    if not group.first_release_date:
        return None
    if "first_release_date" in (group.user_overrides or {}):
        return "official"
    values = provider_dates(group)
    if not values and group.date_confidence == "unconfirmed":
        return "unconfirmed"
    found = list(dict.fromkeys(values.values()))
    for i, a in enumerate(found):
        for b in found[i + 1 :]:
            if not (a.startswith(b) or b.startswith(a)):
                return "conflicting"
    return "catalog"


def provider_dates(group: ReleaseGroup) -> dict[str, str]:
    """The date each provider gives the release (``provenance[provider].date``), as stored by the catalog."""
    out: dict[str, str] = {}
    for provider, entry in (group.provenance or {}).items():
        if provider == "library" or not isinstance(entry, dict):
            continue
        value = entry.get("date")
        if isinstance(value, str) and period(value) is not None:
            out[provider] = value
    return out


# --- who hears about it ---------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Interest:
    """One person who follows or monitors a release (or its artist)."""

    user: User
    follow: FollowedArtist | None
    collection: Collection | None
    notify: bool


def interested(db: Session, group: ReleaseGroup) -> list[Interest]:
    """The people following or monitoring ``group`` or its artist, once each, who may see it."""
    from sonara.services.collections import monitoring
    from sonara.services.watch import releases

    found: dict[uuid.UUID, Interest] = {}
    artist = []
    if group.artist_id is not None:
        artist.append(FollowedArtist.artist_id == group.artist_id)
    if group.musicbrainz_artist_id is not None:
        artist.append(FollowedArtist.musicbrainz_artist_id == group.musicbrainz_artist_id)
    if artist:
        follows = db.scalars(select(FollowedArtist).where(or_(*artist), or_(
            FollowedArtist.followed.is_(True), and_(FollowedArtist.monitoring != "disabled",
                                                     FollowedArtist.monitoring_paused_at.is_(None)))))  # fmt: skip
        for follow in follows:
            user = db.get(User, follow.user_id)
            if user is None or not user.is_active or user.id in found:
                continue
            collection = db.get(Collection, follow.collection_id) if follow.collection_id else None
            found[user.id] = Interest(user, follow, collection, bool(follow.notify))
    clauses = [and_(Collection.kind == "release_group", Collection.release_group_id == group.id)]
    if group.artist_id is not None:
        clauses.append(and_(Collection.kind == "artist", Collection.artist_id == group.artist_id))
    for collection in db.scalars(select(Collection).where(or_(*clauses), Collection.owner_id.isnot(None),
                                                          Collection.monitoring != "disabled",
                                                          Collection.state == "active")):  # fmt: skip
        if collection.owner_id in found:
            continue
        user = db.get(User, collection.owner_id)
        if user is None or not user.is_active:
            continue
        wants = bool(monitoring.effective_for_collection(db, collection)["notify"].value)
        found[user.id] = Interest(user, None, collection, wants)
    return [i for i in found.values() if releases.may_see(db, i.user, group)]


def _tell(db: Session, group: ReleaseGroup, people: list[Interest], *, action: str, kind: str, title: str,
          body: str, variant: str = "", details: dict[str, Any] | None = None) -> int:  # fmt: skip
    """History for everyone interested, then one notification each (WN's ledger dedupes repeats); returns how many
    were notified. Nothing falls back to another category while WN's notifications aren't built (S12)."""
    data = {"release_group_id": str(group.id), "artist_id": str(group.artist_id) if group.artist_id else None}
    for person in people:
        history.record(db, action, user_id=person.user.id, collection=person.collection, release_group_id=group.id,
                       details={"title": group.title, "artist": group.artist_name, **(details or {})})  # fmt: skip
    sent = 0
    for person in people:
        if not person.notify:
            continue
        try:
            note = notify.send(db, person.user, kind, subject_key=item_key("rg", group.id), title=title, body=body,
                               variant=variant, link=f"/watch/releases/{group.id}", data=data)  # fmt: skip
        except NotSupported:
            break
        sent += note is not None
    return sent


def _reschedule(db: Session, group_id: uuid.UUID, reason: str) -> None:
    with contextlib.suppress(NotSupported):  # WN's reminders not built: nothing to reschedule
        reminders.reschedule(db, group_id, reason=reason)


def _payload(group: ReleaseGroup) -> dict[str, Any]:
    return {"release_group_id": group.id, "title": group.title, "artist_id": group.artist_id,
            "musicbrainz_artist_id": group.musicbrainz_artist_id}  # fmt: skip


def publish(db: Session, groups: list[ReleaseGroup], change: str) -> None:
    """``watch.release_changed`` for the people interested in these groups (one event per person)."""
    by_user: dict[uuid.UUID, list[uuid.UUID]] = {}
    for group in groups:
        for person in interested(db, group):
            by_user.setdefault(person.user.id, []).append(group.id)
    for user_id, ids in by_user.items():
        events.publish(db, [user_id], "watch.release_changed",
                       {"release_group_ids": ids, "count": len(ids), "change": change})  # fmt: skip


# --- transitions ----------------------------------------------------------------------------------------------------


def transition(db: Session, group: ReleaseGroup, after: Lifecycle, *, reason: str,
               at: datetime | None = None) -> Transition | None:  # fmt: skip
    """Move one group to ``after`` (None when it's already there) with everything a transition does."""
    made = _transition(db, group, after, reason=reason, at=at)
    if made is not None:
        publish(db, [group], "lifecycle")
    return made


def _transition(db: Session, group: ReleaseGroup, after: Lifecycle, *, reason: str,
                at: datetime | None = None) -> Transition | None:  # fmt: skip
    before = group.lifecycle
    if before == after:
        return None
    at = at or clock.now()
    group.lifecycle, group.lifecycle_changed_at = after, at
    if after in UPCOMING and group.announced_at is None:
        group.announced_at = at
    if after in OUT and group.released_at is None:
        group.released_at = at
    db.flush()
    made = Transition(
        release_group_id=group.id, before=cast(Lifecycle, before), after=after, at=at, reason=reason
    )
    event_id = changes.record(
        db, change_type="lifecycle", subject_kind="release_group",
        key=changes.dedupe_key("lifecycle", group.id, after, group.first_release_date), title=group.title,
        field="lifecycle", old_value=before, new_value=after, confidence=group.date_confidence,
        artist_id=group.artist_id, musicbrainz_artist_id=group.musicbrainz_artist_id, release_group_id=group.id,
        details={"reason": reason, "date": group.first_release_date, "date_precision": group.date_precision},
        observed_at=at,
    )  # fmt: skip
    if event_id is None:  # the same transition was recorded before (the release went back and forth): no news
        return made
    name = group.artist_name or "An artist you follow"
    # a release that came out long ago reaching "released" (indexed late, or never checked) is catalog news only
    news = before in UPCOMING and recent(group.first_release_date, clock.release_today(group))
    if after in OUT and before not in OUT and news:
        events.emit_system(db, "watch.release_available", {
            **_payload(group), "lifecycle": after, "release_date": group.first_release_date,
            "date_precision": group.date_precision, "provider": None})  # fmt: skip
        body = (
            f"The catalog lists its tracklist ({format_date(group.first_release_date)})."
            if after == "available"
            else f"Its release date has come ({format_date(group.first_release_date)})."
        )
        _tell(db, group, interested(db, group), action="release_available", kind="release_available",
              title=f"{name} released {group.title}",
              body=f"{body} Sonara looks for it only on sources an administrator authorized.",
              details={"lifecycle": after, "date": group.first_release_date})  # fmt: skip
    elif after in ENDED:
        events.emit_system(db, "watch.release_cancelled", {
            **_payload(group), "previous_lifecycle": before, "lifecycle": after, "provider": None})  # fmt: skip
        word = "cancelled" if after == "cancelled" else "withdrawn"
        _tell(db, group, interested(db, group), action="release_cancelled", kind="release_cancelled",
              title=f"{group.title} was {word}",
              body=f"The catalog lists {name}'s {group.title} as {word}. Music already in your library stays.",
              details={"lifecycle": after, "previous_lifecycle": before})  # fmt: skip
        _reschedule(db, group.id, "cancelled")
    return made


def _date_changed(db: Session, group: ReleaseGroup, before: GroupState, provider: str | None) -> bool:
    """A release's date moved: a change event (an ``update`` of a release to come, a ``correction`` of one that's
    out), the system events, history and notifications for releases to come, and WN's reminders rescheduled.
    Returns whether it was a delay."""
    old, new = before.date, group.first_release_date
    upcoming = before.lifecycle in UPCOMING
    if not upcoming and old and new and (old.startswith(new) or new.startswith(old)):
        return False  # a released release's date given more (or less) precisely: date history only, no news
    delayed = upcoming and later(old, new)
    change_type = "update" if upcoming else "correction"
    event_id = changes.record(
        db, change_type=change_type, subject_kind="release_group",
        key=changes.dedupe_key(change_type, group.id, "date", old, new), title=group.title, field="date",
        old_value=old, new_value=new, provider=provider, confidence=group.date_confidence, artist_id=group.artist_id,
        musicbrainz_artist_id=group.musicbrainz_artist_id, release_group_id=group.id,
        details={"old_precision": date_precision(old), "new_precision": date_precision(new)},
    )  # fmt: skip
    if event_id is None:
        return delayed
    if not upcoming:
        events.emit_system(db, "watch.catalog_changed", {
            "change_event_id": event_id, "change_type": change_type, "subject_kind": "release_group",
            "field": "date", "release_group_id": group.id, "artist_id": group.artist_id,
            "musicbrainz_artist_id": group.musicbrainz_artist_id, "provider": provider,
            "confidence": group.date_confidence, "is_new_release": False})  # fmt: skip
        return False
    payload = {**_payload(group), "old_date": old, "new_date": new, "old_precision": date_precision(old),
               "new_precision": date_precision(new), "confidence": group.date_confidence, "provider": provider}  # fmt: skip
    events.emit_system(db, "watch.release_date_changed", payload)
    if delayed:
        events.emit_system(db, "watch.release_delayed", payload)
    moved = f"{format_date(old)} → {format_date(new)}"
    if old is None:
        # a date for a release that had none: an announcement (unless it's already out: see transition)
        if not date_out(new, clock.release_today(group)):
            _tell(db, group, interested(db, group), action="release_announced", kind="release_announced",
                  title=f"{group.artist_name or 'An artist you follow'} dated {group.title}",
                  body=f"It's listed for {format_date(new)}.", variant=new or "", details={"new_date": new})  # fmt: skip
    elif delayed:
        _tell(db, group, interested(db, group), action="release_delayed", kind="release_delayed",
              title=f"{group.title} is delayed", body=f"Its date moved: {moved}.", variant=new or "",
              details={"old_date": old, "new_date": new})  # fmt: skip
    else:
        _tell(db, group, interested(db, group), action="release_date_changed", kind="release_date_changed",
              title=f"New date for {group.title}", body=f"Its date changed: {moved}.", variant=new or "",
              details={"old_date": old, "new_date": new})  # fmt: skip
    _reschedule(db, group.id, "delayed" if delayed else "date_changed")
    return delayed


def after_store(db: Session, group: ReleaseGroup, *, provider: str | None,
                before: GroupState | None) -> list[Transition]:  # fmt: skip
    """After a store of ``group`` (``before`` None: it's new): set precision/confidence/lifecycle, write date
    history and change events, emit events, reschedule reminders. Returns the transitions made (possibly none)."""
    now = clock.now()
    group.date_precision = date_precision(group.first_release_date)
    group.date_confidence = _confidence(group)
    group.checked_at = now
    db.flush()
    if before is None:
        after, _ = derive(db, group, sticky=False)
        group.lifecycle, group.lifecycle_changed_at = after, now
        if after in UPCOMING:
            group.announced_at = group.announced_at or now
        if after in OUT:
            group.released_at = group.released_at or now
        db.flush()
        return []
    after, reason = derive(db, group)
    if (before.date or None) != (group.first_release_date or None):
        delayed = _date_changed(db, group, before, provider)
        base, _ = derive(db, group, sticky=False)
        if delayed and base in ("unconfirmed", "announced", "scheduled", "delayed"):
            after, reason = "delayed", "date_moved_later"
        elif group.lifecycle == "delayed" and earlier(before.date, group.first_release_date):
            after, reason = base, "date_moved_earlier"
    made = transition(db, group, after, reason=reason)
    return [made] if made is not None else []


def advance(db: Session, *, limit: int = 200) -> list[Transition]:
    """Groups whose date passed (through the clock seam) or whose editions changed state move on, at most ``limit``
    per call, oldest first."""
    today = clock.today_utc()
    # a release with a stated time zone may already be a day ahead of UTC; derive() decides with its own day
    ahead = today + timedelta(days=1)
    when = ReleaseGroup.first_release_date
    listed = exists(select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == ReleaseGroup.id,
                                                    ReleaseEdition.catalog_state == "complete",
                                                    ReleaseEdition.status.is_distinct_from("cancelled"),
                                                    ReleaseEdition.status.is_distinct_from("withdrawn")))  # fmt: skip
    edition_out = exists(select(ReleaseEdition.id).where(
        ReleaseEdition.release_group_id == ReleaseGroup.id, func.length(ReleaseEdition.release_date) == 10,
        ReleaseEdition.release_date <= ahead.isoformat(), ReleaseEdition.status.is_distinct_from("cancelled"),
        ReleaseEdition.status.is_distinct_from("withdrawn")))  # fmt: skip
    single_out = exists(select(ReleaseEditionTrack.id).join(
        ReleaseEdition, ReleaseEdition.id == ReleaseEditionTrack.edition_id).where(
        ReleaseEdition.release_group_id == ReleaseGroup.id, ReleaseEditionTrack.available_since.isnot(None),
        out_clause(ReleaseEditionTrack.available_since, ahead)))  # fmt: skip
    due = or_(
        or_(out_clause(when, today, listed=listed),
            and_(ReleaseGroup.release_timezone.isnot(None), out_clause(when, ahead, listed=listed))),
        and_(ReleaseGroup.lifecycle != "partially_released", edition_out),
        and_(ReleaseGroup.lifecycle.in_(("unconfirmed", "announced", "scheduled", "delayed")), single_out),
    )  # fmt: skip
    rows = list(db.scalars(select(ReleaseGroup).where(ReleaseGroup.lifecycle.in_(UPCOMING), due)
                           .order_by(ReleaseGroup.first_release_date.nulls_last(), ReleaseGroup.id)
                           .limit(limit)))  # fmt: skip
    made: list[Transition] = []
    moved: list[ReleaseGroup] = []
    for group in rows:
        after, reason = derive(db, group)
        found = _transition(db, group, after, reason=reason) if after != group.lifecycle else None
        if found is not None:
            made.append(found)
            moved.append(group)
    if moved:
        publish(db, moved, "lifecycle")  # one real-time hint per person for the whole pass
    return made


__all__ = ["ENDED", "OUT", "GroupState", "Interest", "advance", "after_store", "date_out", "derive", "earlier",
           "format_date", "interested", "later", "out_clause", "passes_on", "period", "provider_dates", "publish",
           "recent", "transition"]  # fmt: skip
