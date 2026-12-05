"""WN: Watch notifications (§53.11, §53.35) through the existing ``notifications.notify`` with category ``watch``.
Every Watch notification goes through :func:`send`, which checks and writes the sent ledger
(``watch_notification_ledger``: person, subject key, event, variant) so a release announced by three providers or two
workflows notifies once and unchanged catalog information never re-notifies (WX2). It honours the person's
``preferences.watch.events`` (``preferences.wants``), the follow's ``notify``, the profile's notification keys (WP's
``profiles.resolve``) and quiet hours (webhooks and module delivery wait; the in-app row is written; WX4). No private
links, credentials or signed URLs in any notification.

Subject keys: ``rg:<release group id>``, ``target:<id>``, ``video:<id>``, ``subscription:<id>``, ``reference:<…>``.
Variants distinguish repeats that are real news (a new date: the date itself; a reminder: its offset).

Conventions, so the ledger dedupes the same news whoever sends it (WR's lifecycle, WN's reminders, a workflow):

==================== ======================== =============================================
kind                 subject                  variant
==================== ======================== =============================================
release_announced    ``rg:<id>``              ""
release_date_changed ``rg:<id>``              the new date (``YYYY[-MM[-DD]]``; "unknown")
release_delayed      ``rg:<id>``              the new date
release_cancelled    ``rg:<id>``              "" (cancelled and withdrawn alike)
release_available    ``rg:<id>``              ""
reminder             ``rg:<id>``              ``<date>:<offset days>``
release_day          ``rg:<id>``              the date
discovery            ``target:<id>``          the item key
collaboration        ``rg:<id>``/``change:…`` the collaborator's MusicBrainz id
music_video          ``video:<id>``           ""
playlist_changed     ``subscription:<id>``    the sync run id
monitoring_problem   ``reference:<…>``        the day (UTC), at most one a day
==================== ======================== =============================================

Delivery (``notifications.CATEGORY_HOOKS["watch"]`` names this module):

* :func:`summarizes`: while the person gets Watch as a daily or weekly digest, every kind except
  ``monitoring_problem`` is held for the Watch digest; :func:`run_digest` (``watch.digest``, hourly) rebuilds it from
  the ledger — durable, so a restarted worker loses nothing (WX1) — counting each release once per kind. Collections
  no longer summarizes releases or monitoring (WX29).
* :func:`defer_outbound`: during the person's quiet hours (``preferences.watch.quiet_hours``, their time zone) the
  in-app notification is written, but webhooks and modules (``notification.created``) wait; the digest and reminder
  passes send them once the quiet hours are over (``notifications.deliver_deferred``). Alerts (``alert=True``:
  administrator alerts such as a budget or a provider failing) are never held and never wait.
* Email and push are what notification modules make of ``notification.created``; Sonara itself sends neither.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.text import plain_text
from sonara.models import (
    FollowedArtist,
    MonitoringTarget,
    Notification,
    ReleaseGroup,
    User,
    WatchNotificationLedger,
)
from sonara.services import notifications
from sonara.services.watch import clock, events, preferences
from sonara.services.watch.base import settings

# the notification kinds (= preferences.NOTIFY_EVENTS, which people turn off one by one)
KINDS = ("release_announced", "release_date_changed", "release_delayed", "release_cancelled", "release_day",
         "release_available", "reminder", "discovery", "collaboration", "music_video", "playlist_changed",
         "monitoring_problem")  # fmt: skip
SEVERITIES = ("info", "warning", "error")
# what the Watch digest counts (and so may hold); monitoring problems are told at once
DIGEST_KINDS = tuple(k for k in KINDS if k != "monitoring_problem")
# kinds about a release (the follow's ``notify``, a paused follow and the profile apply)
RELEASE_KINDS = ("release_announced", "release_date_changed", "release_delayed", "release_cancelled",
                 "release_available", "collaboration", "music_video")  # fmt: skip
REMINDER_KINDS = ("reminder", "release_day")
# a profile's Collections event names that mean the same as a Watch kind
_PROFILE_ALIASES = {"release_announced": ("new_release", "upcoming_release")}
DIGEST_EVENT = "digest"  # the ledger's record of a digest sent (its sent_at is the person's last digest)
PERIODS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
SLACK = timedelta(minutes=10)  # the pass runs hourly: don't skip a period for a few minutes
MAX_PEOPLE = 500  # digests per run
MAX_TITLES = 3  # release titles named per digest line
# (kind, one, many): the digest's lines, in this order
LINES: tuple[tuple[str, str, str], ...] = (
    ("release_announced", "1 release announced", "{n} releases announced"),
    ("release_date_changed", "1 release date changed", "{n} release dates changed"),
    ("release_delayed", "1 release delayed", "{n} releases delayed"),
    ("release_cancelled", "1 release cancelled", "{n} releases cancelled"),
    ("release_day", "1 release day", "{n} release days"),
    ("release_available", "1 release out", "{n} releases out"),
    ("reminder", "1 release coming up", "{n} releases coming up"),
    ("discovery", "1 new discovery", "{n} new discoveries"),
    ("collaboration", "1 collaboration found", "{n} collaborations found"),
    ("music_video", "1 music video found", "{n} music videos found"),
    ("playlist_changed", "1 external playlist changed", "{n} external playlists changed"),
)
_URL_INSIDE = re.compile(r"[a-z][a-z0-9+.\-]*://", re.IGNORECASE)


# --- the category's rules (notifications.CATEGORY_HOOKS) ---------------------------------------------------------


def summarizes(data: dict[str, Any] | None) -> bool:
    """Whether the Watch digest counts this notification (only then may it be held for the digest, QD14)."""
    data = data or {}
    return str(data.get("event") or "") in DIGEST_KINDS and not data.get("alert")


def defer_outbound(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether webhooks and modules wait for this notification: during the person's quiet hours, unless it's an
    alert."""
    return not (data or {}).get("alert") and preferences.in_quiet_hours(db, user_id)


# --- the ledger ---------------------------------------------------------------------------------------------------


def already_sent(db: Session, user_id: uuid.UUID, subject_key: str, event: str, variant: str = "") -> bool:
    """Whether this person was already notified of this (ledger lookup)."""
    return db.scalar(select(WatchNotificationLedger.id).where(
        WatchNotificationLedger.user_id == user_id, WatchNotificationLedger.subject_key == subject_key[:200],
        WatchNotificationLedger.event == event[:64], WatchNotificationLedger.variant == variant[:64]).limit(1)) \
        is not None  # fmt: skip


def _claim(db: Session, user_id: uuid.UUID, subject_key: str, event: str, variant: str) -> bool:
    """Write the ledger row; False when it was there already (concurrent senders: one wins)."""
    stmt = insert(WatchNotificationLedger).values(
        id=uuid.uuid4(), user_id=user_id, subject_key=subject_key[:200], event=event[:64], variant=variant[:64],
        sent_at=clock.now(),
    ).on_conflict_do_nothing(index_elements=["user_id", "subject_key", "event", "variant"]).returning(
        WatchNotificationLedger.id)  # fmt: skip
    return db.execute(stmt).scalar() is not None


# --- sending ------------------------------------------------------------------------------------------------------


def _check(link: str | None, data: dict[str, Any] | None) -> dict[str, Any]:
    """No private links in notifications: ``link`` is an in-app path; ``data`` carries ids, names, dates and counts
    (keys that look like URLs, paths, tokens or credentials are refused, as are values that are links)."""
    if link is not None and (not link.startswith("/") or link.startswith("//") or _URL_INSIDE.search(link)
                             or any(c.isspace() for c in link)):  # fmt: skip
        raise ValueError("a Watch notification links to an in-app path only")
    clean = events.clean(dict(data or {}))
    for key, value in clean.items():
        if isinstance(value, str) and _URL_INSIDE.match(value.strip()):
            raise ValueError(f"watch notifications never carry links ({key!r})")
    return clean


def _person(db: Session, user: User | uuid.UUID) -> User | None:
    person = user if isinstance(user, User) else db.get(User, user)
    if person is None or not person.is_active or not person.has_permission("library.stream"):
        return None
    return person


def may_see(db: Session, person: User, data: dict[str, Any]) -> bool:
    """Whether the person's content restrictions let them see what a notification is about: its release
    (``releases.may_see``: restricted artists, MusicBrainz-only hidden artists, all-explicit releases) or, without
    one, its library artist. Checked per recipient, so one person's restrictions never depend on who else is told."""
    from sonara.services import restrictions

    if not restrictions.of(person).active:
        return True
    group_id = _uuid(data.get("release_group_id")) if data.get("release_group_id") else None
    if group_id is not None:
        from sonara.services.watch import releases

        group = db.get(ReleaseGroup, group_id)
        return group is not None and releases.may_see(db, person, group)
    artist_id = _uuid(data.get("artist_id")) if data.get("artist_id") else None
    if artist_id is not None:
        from sonara.services.watch import targets

        return artist_id in targets.visible_artists(db, person, [artist_id])
    return True


def _follow_for(db: Session, user_id: uuid.UUID, data: dict[str, Any]) -> FollowedArtist | None:
    """The person's follow of the artist a notification is about (by the release's artist, or the ids given)."""
    artist_id, mbid = data.get("artist_id"), data.get("musicbrainz_artist_id")
    group_id = data.get("release_group_id")
    if group_id:
        group = db.get(ReleaseGroup, _uuid(group_id))
        if group is not None:
            artist_id = artist_id or group.artist_id
            mbid = mbid or group.musicbrainz_artist_id
    conditions = []
    if artist_id:
        conditions.append(FollowedArtist.artist_id == _uuid(artist_id))
    if mbid:
        conditions.append(FollowedArtist.musicbrainz_artist_id == _uuid(mbid))
    if not conditions:
        return None
    return db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == user_id, or_(*conditions))
                     .order_by(FollowedArtist.created_at).limit(1))  # fmt: skip


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def subject_wants(db: Session, person: User, kind: str, data: dict[str, Any]) -> bool:
    """What the person set on the thing a notification is about: the follow's ``notify`` (and a pause they chose),
    the target's state, and the profile's ``notify`` and ``events`` (WP's resolution; skipped until it's built)."""
    follow = _follow_for(db, person.id, data) if kind in RELEASE_KINDS else None
    if follow is not None:
        if not follow.notify:
            return False
        if follow.monitoring_paused_at is not None and follow.monitoring_paused_reason == "person":
            return False
    target = None
    target_id = _uuid(data.get("target_id")) if data.get("target_id") else None
    if target_id is not None:
        target = db.get(MonitoringTarget, target_id)
        if target is None or target.user_id != person.id or target.state != "active":
            return False
    if follow is None and target is None:
        return True
    from sonara.services.watch import profiles

    resolved = profiles.resolve(db, person, follow=follow, target=target, keys=["notify", "events"])
    notify_setting = resolved.get("notify")
    if notify_setting is not None and notify_setting.value is False:
        return False
    chosen = resolved.get("events")
    off = chosen.value if chosen is not None and isinstance(chosen.value, dict) else {}
    return not any(off.get(name) is False for name in (kind, *_PROFILE_ALIASES.get(kind, ())))


def _group_key(db: Session, person: User, kind: str, subject_key: str, data: dict[str, Any]) -> str:
    """Unread notifications merge: announcements, discoveries, collaborations and videos per artist (or target) and
    day in the person's zone; the rest per subject (a release's reminders merge into one)."""
    if kind in ("release_announced", "discovery", "collaboration", "music_video"):
        who = (
            data.get("artist_id") or data.get("musicbrainz_artist_id") or data.get("target_id") or subject_key
        )
        return f"watch:{kind}:{who}:{clock.today_for(db, person).isoformat()}"[:160]
    return f"watch:{kind}:{subject_key}"[:160]


def send(db: Session, user: User | uuid.UUID, kind: str, *, subject_key: str, title: str, body: str | None = None,
         variant: str = "", link: str | None = None, data: dict[str, Any] | None = None,
         severity: str = "info", alert: bool = False) -> Notification | None:  # fmt: skip
    """Notify one person once per (subject, kind, variant): None when the ledger has it or the person doesn't want
    it. ``link`` is an in-app path (``/watch/releases/<id>``), never an external URL. Nobody is told about a release
    (or library artist) their content restrictions hide (:func:`may_see`).

    Held for the person's Watch digest when they get one (returns None then; the digest counts it from the ledger);
    during their quiet hours webhooks and modules wait. ``alert`` (administrator alerts: budgets, providers failing)
    skips the digest, the quiet hours and the follow's and profile's choices. An announcement of a release still to
    come also creates the person's automatic reminders for it (their reminders and offsets)."""
    if kind not in KINDS:
        raise ValueError(f"unknown Watch notification kind {kind}")
    if severity not in SEVERITIES:
        raise ValueError(f"unknown severity {severity}")
    payload = _check(link, data)
    person = _person(db, user)
    if person is None or not may_see(db, person, payload):
        return None
    if not alert and not subject_wants(db, person, kind, payload):
        return None
    if kind == "release_announced" and payload.get("release_group_id"):
        from sonara.services.watch import reminders

        group_id = _uuid(payload["release_group_id"])
        if group_id is not None:
            reminders.ensure_for_release(db, person, group_id)
    prefs = preferences.get(db, person)
    if not alert and not preferences.wants(prefs, kind):
        return None
    if kind in REMINDER_KINDS and not prefs.reminders:
        return None
    if not _claim(db, person.id, subject_key, kind, variant):
        return None
    payload.update({"kind": "watch", "event": kind, "severity": severity, "subject_key": subject_key[:200]})
    if link:
        payload["link"] = link
    if alert:
        payload["alert"] = True
    return notifications.notify(db, person.id, "watch", plain_text(title, 200) or "Sonara Watch",
                                plain_text(body or "", 2000), data=payload,
                                group_key=_group_key(db, person, kind, subject_key, payload))  # fmt: skip


# --- the digest ---------------------------------------------------------------------------------------------------


def summary(
    db: Session, user_id: uuid.UUID, since: datetime, until: datetime | None = None
) -> dict[str, Any]:
    """What Watch told (or held for) the person since ``since``: per kind, the number of distinct subjects and up to
    :data:`MAX_TITLES` release titles."""
    until = until or clock.now()
    subjects: dict[str, list[str]] = defaultdict(list)
    for event, subject in db.execute(select(WatchNotificationLedger.event, WatchNotificationLedger.subject_key)
                                     .where(WatchNotificationLedger.user_id == user_id,
                                            WatchNotificationLedger.sent_at > since,
                                            WatchNotificationLedger.sent_at <= until,
                                            WatchNotificationLedger.event.in_(DIGEST_KINDS))
                                     .order_by(WatchNotificationLedger.sent_at)):  # fmt: skip
        if subject not in subjects[event]:
            subjects[event].append(subject)
    groups = {_uuid(s[3:]) for found in subjects.values() for s in found if s.startswith("rg:")}
    titles = dict(db.execute(select(ReleaseGroup.id, ReleaseGroup.title).where(ReleaseGroup.id.in_(
        [g for g in groups if g is not None]))).tuples().all()) if groups else {}  # fmt: skip
    counts = {event: len(found) for event, found in subjects.items()}
    named = {event: [titles[g] for g in (_uuid(s[3:]) for s in found if s.startswith("rg:")) if g in titles]
             [:MAX_TITLES] for event, found in subjects.items()}  # fmt: skip
    return {"counts": counts, "titles": {k: v for k, v in named.items() if v}}


def text(found: dict[str, Any]) -> str:
    counts: dict[str, int] = found.get("counts") or {}
    titles: dict[str, list[str]] = found.get("titles") or {}
    lines = []
    for kind, one, many in LINES:
        n = counts.get(kind, 0)
        if not n:
            continue
        line = one if n == 1 else many.format(n=n)
        named = titles.get(kind) or []
        if named:
            more = n - len(named)
            line += ": " + ", ".join(named) + (f" and {more} more" if more > 0 else "")
        lines.append(line)
    return " · ".join(lines)


def _last_digest(db: Session, user_id: uuid.UUID) -> datetime | None:
    return db.scalar(select(func.max(WatchNotificationLedger.sent_at)).where(
        WatchNotificationLedger.user_id == user_id, WatchNotificationLedger.event == DIGEST_EVENT))  # fmt: skip


def run_digest(db: Session) -> dict[str, Any]:
    """``watch.digest``: the Watch digest for people whose frequency is due, rebuilt from durable rows (change
    events, transitions, reminders, discoveries) since their last digest. Returns counts.

    The durable rows are the ledger's: every Watch notification sent or held for the person, whoever sent it. The
    pass also delivers webhooks and module notifications that waited for quiet hours to end (``outbound``)."""
    outbound = notifications.deliver_deferred(db)
    if settings(db).digest_frequency == "off":
        return {"skipped": "digests_off", "outbound": outbound}
    now = clock.now()
    candidates = list(db.scalars(select(WatchNotificationLedger.user_id).where(
        WatchNotificationLedger.sent_at >= now - PERIODS["weekly"] - SLACK,
        WatchNotificationLedger.event.in_(DIGEST_KINDS)).group_by(WatchNotificationLedger.user_id)))  # fmt: skip
    result: dict[str, Any] = {"people": 0, "sent": 0, "empty": 0, "outbound": outbound}
    for user_id in candidates:
        if result["people"] >= MAX_PEOPLE:
            break
        person = _person(db, user_id)
        if person is None:
            continue
        frequency = notifications.frequency(db, user_id, "watch")
        if frequency not in PERIODS or "watch" in notifications.muted(db, user_id):
            continue
        last = _last_digest(db, user_id)
        period = PERIODS[frequency]
        if last is not None and now - last < period - SLACK:
            continue
        result["people"] += 1
        since = last or now - period
        found = summary(db, user_id, since, now)
        db.add(WatchNotificationLedger(user_id=user_id, subject_key="digest", event=DIGEST_EVENT,
                                       variant=now.isoformat()[:64], sent_at=now))  # fmt: skip
        db.flush()
        if not found["counts"]:
            result["empty"] += 1
            continue
        title = "Watch today" if frequency == "daily" else "Watch this week"
        notifications.notify(db, user_id, "watch", title, text(found),
                             data={"kind": "watch", "digest": True, "frequency": frequency,
                                   "counts": found["counts"], "since": since.isoformat()},
                             group_key=f"watch-digest:{clock.today_for(db, person).isoformat()}",
                             digest=True)  # fmt: skip
        result["sent"] += 1
    return result


def digest_settings(db: Session, user: User) -> dict[str, Any]:
    """``GET /watch/digest``: how the person gets Watch notifications (``frequency``), what they chose (``chosen``;
    None: the server's default), the server's default (``server_default``), whether the server offers digests
    (``available``) and whether they muted Watch notifications (``muted``)."""
    return {"frequency": notifications.frequency(db, user.id, "watch"),
            "chosen": notifications.chosen_frequency(db, user.id, "watch"),
            "server_default": notifications.default_frequency(db, "watch"),
            "available": settings(db).digest_frequency != "off",
            "muted": "watch" in notifications.muted(db, user.id)}  # fmt: skip


def set_digest(db: Session, user: User, frequency: str | None) -> dict[str, Any]:
    """``PUT /watch/digest``: ``instant``, ``daily``, ``weekly`` or None (the server's default)."""
    notifications.set_frequency(db, user, "watch", frequency)
    return digest_settings(db, user)


__all__ = ["DIGEST_KINDS", "KINDS", "LINES", "already_sent", "defer_outbound", "digest_settings", "run_digest",
           "send", "set_digest", "subject_wants", "summarizes", "summary", "text"]  # fmt: skip
