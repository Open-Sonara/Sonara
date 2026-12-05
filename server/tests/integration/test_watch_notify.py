"""Sonara Watch (Phase 37, WN) with a database: the sent ledger (one notification however many providers or workflows
report the same news), the one Watch digest rebuilt from durable rows, quiet hours deferring webhooks and modules only,
reminders created, sent, rescheduled and cancelled through the clock seam in several time zones, month and year dates
never giving day reminders, the calendar's windows, bands and uncertain dates, content restrictions and other people's
data, the routes, and private calendar feeds (token hashing, revocation, the public limiter, demo mode, no links, valid
ICS)."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.models import (
    Artist,
    CollectionHistory,
    FollowedArtist,
    Notification,
    ReleaseEdition,
    ReleaseGroup,
    ReleaseReminder,
    Track,
    TrackArtist,
    User,
    UserPreferences,
    WatchCalendarFeed,
    WatchNotificationLedger,
)
from sonara.services import notifications
from sonara.services.settings import WatchSettings, get_group, put_group
from sonara.services.watch import calendar, calendar_feeds, clock, notify, preferences, reminders
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"


class Clock:
    """The Watch clock seam, moved by hand."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, at: datetime) -> None:
        self.at = at
        monkeypatch.setattr(clock, "now", lambda: self.at)

    def set(self, at: datetime) -> None:
        self.at = at


def _people(client: TestClient, db: Session, *names: str) -> tuple[ApiClient, list[User]]:
    admin = complete_setup(client)
    for name in names:
        r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                             "display_name": name.title(), "roles": ["user"]})  # fmt: skip
        assert r.status_code == 201, r.text
    db.expire_all()
    return admin, [db.scalar(select(User).where(User.username == n)) for n in names]  # type: ignore[misc]


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return raw, login(raw, name, f"{name}-password-1")


def _zone(db: Session, user: User, name: str | None) -> None:
    prefs = db.get(UserPreferences, user.id)
    if prefs is None:
        prefs = UserPreferences(user_id=user.id)
        db.add(prefs)
    prefs.timezone = name
    db.flush()


def _artist(db: Session, name: str = "Band", mbid: uuid.UUID | None = None) -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=mbid)
    db.add(artist)
    db.flush()
    return artist


def _track(db: Session, artist: Artist, *, explicit: bool = False) -> Track:
    track = Track(
        title="Song", title_normalized="song", available=True, search_text="song", explicit=explicit
    )
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    return track


def _follow(db: Session, user: User, artist: Artist | None = None, *, mbid: uuid.UUID | None = None,
            name: str = "Band", **kw: Any) -> FollowedArtist:  # fmt: skip
    follow = FollowedArtist(user_id=user.id, name=name, name_key=name.lower(), artist_id=artist.id if artist else None,
                            musicbrainz_artist_id=mbid, **kw)  # fmt: skip
    db.add(follow)
    db.flush()
    return follow


def _rg(db: Session, title: str, value: str | None, artist: Artist | None = None, *, mbid: uuid.UUID | None = None,
        lifecycle: str = "announced", confidence: str | None = "catalog", **kw: Any) -> ReleaseGroup:  # fmt: skip
    group = ReleaseGroup(title=title, title_key=title.lower(), first_release_date=value, lifecycle=lifecycle,
                         date_confidence=confidence, artist_id=artist.id if artist else None,
                         artist_name=artist.name if artist else kw.pop("artist_name", "Someone"),
                         musicbrainz_artist_id=mbid or (artist.musicbrainz_id if artist else None),
                         primary_type=kw.pop("primary_type", "album"), **kw)  # fmt: skip
    db.add(group)
    db.flush()
    return group


def _watch_notes(db: Session, user: User) -> list[Notification]:
    db.flush()
    return list(db.scalars(select(Notification).where(Notification.user_id == user.id, Notification.category == "watch")
                           .order_by(Notification.created_at, Notification.id)))  # fmt: skip


def _instant(db: Session, *people: User) -> None:
    for person in people:
        notifications.set_frequency(db, person, "watch", "instant")
    db.flush()


def _announce(db: Session, user: User, group: ReleaseGroup, **kw: Any) -> Notification | None:
    return notify.send(db, user, "release_announced", subject_key=f"rg:{group.id}", title=f"{group.title} announced",
                       link=f"/watch/releases/{group.id}", data={"release_group_id": group.id}, **kw)  # fmt: skip


def _watch_settings(db: Session, **changes: Any) -> None:
    cfg = get_group(db, "watch", WatchSettings)
    put_group(db, "watch", cfg.model_copy(update=changes))
    db.flush()


# --- the sent ledger (WX2) ------------------------------------------------------------------------------------------


def test_one_notification_however_many_providers_or_workflows_report_it(client: TestClient, db: Session,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam, alex) = _people(client, db, "sam", "alex")
    _instant(db, sam, alex)
    band = _artist(db, "Band", uuid.uuid4())
    group = _rg(db, "One", "2027-04-01", band)
    first = _announce(db, sam, group)
    assert first is not None and first.data["event"] == "release_announced" and first.data["kind"] == "watch"
    assert (
        first.data["release_group_id"] == str(group.id)
        and first.data["link"] == f"/watch/releases/{group.id}"
    )
    for _ in range(3):  # MusicBrainz, ListenBrainz, a workflow: the same news
        assert _announce(db, sam, group) is None
    assert notify.already_sent(db, sam.id, f"rg:{group.id}", "release_announced")
    # a new date is news once per date; unchanged information never notifies again
    changed = {"subject_key": f"rg:{group.id}", "title": "New date", "data": {"release_group_id": group.id}}
    assert notify.send(db, sam, "release_date_changed", variant="2027-04-08", **changed) is not None
    assert notify.send(db, sam, "release_date_changed", variant="2027-04-08", **changed) is None
    assert notify.send(db, sam, "release_date_changed", variant="2027-04-15", **changed) is not None
    notes = _watch_notes(db, sam)
    assert len(notes) == 2  # the second new date merges into the unread first one
    assert notes[-1].count == 2 and notes[-1].data["event"] == "release_date_changed"
    # the ledger is per person: alex hears of it too, nothing of sam's
    assert _announce(db, alex, group) is not None and len(_watch_notes(db, alex)) == 1
    ledger = db.scalar(select(func.count()).select_from(WatchNotificationLedger)
                       .where(WatchNotificationLedger.user_id == sam.id))  # fmt: skip
    assert ledger == 3
    # what the person chose: the follow's notify, a kind turned off, a pause they chose; alerts skip those
    quiet = _artist(db, "Quiet", uuid.uuid4())
    _follow(db, sam, quiet, name="Quiet", notify=False)
    hushed = _rg(db, "Hushed", "2027-05-01", quiet)
    assert _announce(db, sam, hushed) is None
    assert _announce(db, sam, hushed, alert=True) is not None
    preferences.update(db, sam, {"events": {"discovery": False}})
    assert notify.send(db, sam, "discovery", subject_key="target:x", variant="rg:1", title="Found") is None
    paused = _artist(db, "Paused", uuid.uuid4())
    _follow(
        db, sam, paused, name="Paused", monitoring_paused_at=clock.now(), monitoring_paused_reason="person"
    )
    assert _announce(db, sam, _rg(db, "Later", "2027-06-01", paused)) is None
    # no private links or external addresses, ever
    with pytest.raises(ValueError, match="in-app path"):
        notify.send(
            db,
            sam,
            "release_available",
            subject_key=f"rg:{group.id}",
            title="Out",
            link="https://x.example/a",
        )
    # people who can't use Watch get nothing
    alex.is_active = False
    db.flush()
    assert _announce(db, alex, _rg(db, "Two", "2027-04-02", band)) is None


# --- the Watch digest (WX1, WX29) ------------------------------------------------------------------------------------


def test_watch_digest_is_rebuilt_from_the_ledger_without_loss(client: TestClient, db: Session,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    now = Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam, alex) = _people(client, db, "sam", "alex")
    assert notifications.frequency(db, sam.id, "watch") == "daily"  # the server's default
    band = _artist(db, "Band", uuid.uuid4())
    one, two = _rg(db, "One", "2027-04-01", band), _rg(db, "Two", "2027-05", band)
    for _ in range(3):
        assert _announce(db, sam, one) is None  # held for the digest
    assert _announce(db, sam, two) is None
    assert notify.send(db, sam, "release_date_changed", subject_key=f"rg:{one.id}", variant="2027-04-08",
                       title="New date", data={"release_group_id": one.id}) is None  # fmt: skip
    # a monitoring problem is told at once, digest or not
    assert notify.send(db, sam, "monitoring_problem", subject_key="reference:musicbrainz:artist:x",
                       variant="2027-03-01", title="MusicBrainz isn't answering") is not None  # fmt: skip
    assert len(_watch_notes(db, sam)) == 1
    db.commit()
    # a worker restarting between the news and the digest loses nothing: the digest reads the ledger
    result = notify.run_digest(db)
    db.commit()
    assert result == {"people": 1, "sent": 1, "empty": 0, "outbound": 0}
    digest = _watch_notes(db, sam)[-1]
    assert digest.title == "Watch today" and digest.data["digest"] is True
    assert digest.data["counts"] == {"release_announced": 2, "release_date_changed": 1}
    assert digest.body.startswith("2 releases announced") and "One" in digest.body and "Two" in digest.body
    assert "1 release date changed" in digest.body and "MusicBrainz" not in digest.body
    assert notify.run_digest(db)["people"] == 0  # not again within the day
    assert _watch_notes(db, alex) == []  # nothing of sam's reaches alex
    # a day later, only what's new
    now.set(now.at + timedelta(days=1, minutes=1))
    assert notify.send(db, sam, "reminder", subject_key=f"rg:{one.id}", variant="2027-04-08:7",
                       title="One comes out in 7 days", data={"release_group_id": one.id}) is None  # fmt: skip
    assert notify.run_digest(db)["sent"] == 1
    assert _watch_notes(db, sam)[-1].body.startswith("1 release coming up")
    # an empty period sends nothing
    now.set(now.at + timedelta(days=1, minutes=1))
    assert notify.run_digest(db) == {"people": 1, "sent": 0, "empty": 1, "outbound": 0}
    # weekly people get one a week; muted people none
    notifications.set_frequency(db, sam, "watch", "weekly")
    now.set(now.at + timedelta(days=2))
    assert _announce(db, sam, _rg(db, "Three", "2027-06-01", band)) is None
    assert notify.run_digest(db)["people"] == 0
    now.set(now.at + timedelta(days=6))
    notifications.set_muted(db, sam, ["watch"])
    assert notify.run_digest(db)["people"] == 0
    notifications.set_muted(db, sam, [])
    found = notify.run_digest(db)
    assert found["sent"] == 1 and _watch_notes(db, sam)[-1].title == "Watch this week"
    # digests off on the server: everything is instant and the pass only delivers what waited
    _watch_settings(db, digest_frequency="off")
    assert notifications.frequency(db, sam.id, "watch") == "instant"
    assert _announce(db, sam, _rg(db, "Four", "2027-07-01", band)) is not None
    assert notify.run_digest(db) == {"skipped": "digests_off", "outbound": 0}


def test_digest_routes(app: Any, client: TestClient, db: Session) -> None:
    _people(client, db, "sam")
    db.commit()
    raw, sam = _as(app, "sam")
    try:
        got = sam.get(f"{API}/watch/digest").json()
        assert got == {"frequency": "daily", "chosen": None, "server_default": "daily", "available": True,
                       "muted": False}  # fmt: skip
        r = sam.put(f"{API}/watch/digest", json={"frequency": "weekly"})
        assert r.status_code == 200 and r.json()["frequency"] == "weekly" and r.json()["chosen"] == "weekly"
        assert sam.put(f"{API}/watch/digest", json={"frequency": "hourly"}).status_code == 422
        assert sam.put(f"{API}/watch/digest", json={"frequency": None}).json()["frequency"] == "daily"
    finally:
        raw.__exit__(None, None, None)


# --- quiet hours (WX4) ----------------------------------------------------------------------------------------------


def test_quiet_hours_defer_webhooks_and_modules_only(client: TestClient, db: Session,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    now = Clock(monkeypatch, datetime(2027, 6, 1, 21, 30, tzinfo=UTC))  # 23:30 in Berlin
    sent: list[uuid.UUID] = []
    monkeypatch.setattr(notifications, "_outward", lambda db, user_id, row: sent.append(row.id))
    _, (sam,) = _people(client, db, "sam")
    _instant(db, sam)
    _zone(db, sam, "Europe/Berlin")
    preferences.update(db, sam, {"quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00"}})
    group = _rg(db, "Night", "2027-07-01", _artist(db, "Band", uuid.uuid4()))
    row = _announce(db, sam, group)
    assert (
        row is not None and row.data[notifications.OUTBOUND] == "deferred" and sent == []
    )  # in-app row written
    alert = notify.send(db, sam, "monitoring_problem", subject_key="reference:x", variant="2027-06-01",
                        title="A provider keeps failing", alert=True)  # fmt: skip
    assert alert is not None and sent == [alert.id]  # alerts never wait
    other = notifications.notify(db, sam.id, "rewind", "Your Rewind is ready")
    assert other is not None and sent == [alert.id, other.id]  # other categories aren't Watch's to hold
    assert notifications.deliver_deferred(db) == 0  # still quiet
    # the reminder pass (every ten minutes, digests on or off) runs while a delivery waits, though no reminder is due
    from sonara.worker import tasks_watch

    db.flush()
    assert tasks_watch._reminders_due(db) is True
    now.set(datetime(2027, 6, 2, 5, 30, tzinfo=UTC))  # 07:30 in Berlin
    assert notifications.deliver_deferred(db) == 1 and sent[-1] == row.id
    db.refresh(row)
    assert notifications.OUTBOUND not in row.data
    assert notifications.deliver_deferred(db) == 0  # once
    db.flush()
    assert tasks_watch._reminders_due(db) is False  # nothing waits and no reminder is due


# --- reminders ------------------------------------------------------------------------------------------------------


def test_reminders_are_due_in_each_persons_time_zone(client: TestClient, db: Session,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    now = Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam, alex, kim) = _people(client, db, "sam", "alex", "kim")
    _instant(db, sam, alex, kim)
    _zone(db, sam, "Pacific/Auckland")  # UTC+13 in March
    _zone(db, alex, "America/Los_Angeles")  # UTC-8
    for person in (sam, alex, kim):
        preferences.update(db, person, {"reminder_offsets": [1, 0]})
    group = _rg(db, "One", "2027-03-12", _artist(db, "Band", uuid.uuid4()), lifecycle="scheduled")
    for person in (sam, alex, kim):
        made = reminders.create(db, person, group.id)
        assert [(r.offset_days, r.due_on, r.state) for r in made] == [
            (1, date(2027, 3, 11), "pending"), (0, date(2027, 3, 12), "pending")]  # fmt: skip
    assert db.scalar(select(func.count()).select_from(CollectionHistory)
                     .where(CollectionHistory.action == "reminder_created")) == 3  # fmt: skip
    now.set(
        datetime(2027, 3, 10, 12, tzinfo=UTC)
    )  # 11 March 01:00 in Auckland, 10 March 04:00 in Los Angeles
    assert reminders.run_due(db) == {"sent": 1, "skipped": 0, "cancelled": 0, "outbound": 0}
    assert [n.title for n in _watch_notes(db, sam)] == ["One comes out tomorrow"]
    assert _watch_notes(db, alex) == []
    now.set(datetime(2027, 3, 11, 12, tzinfo=UTC))  # 12 March in Auckland, 11 March in Los Angeles
    assert reminders.run_due(db)["sent"] == 3  # sam's release day, alex's and kim's day before
    assert [n.data["event"] for n in _watch_notes(db, sam)] == ["reminder", "release_day"]
    assert _watch_notes(db, sam)[-1].title == "Out today: One"
    assert [n.title for n in _watch_notes(db, alex)] == ["One comes out tomorrow"]
    now.set(datetime(2027, 3, 12, 12, tzinfo=UTC))
    assert reminders.run_due(db)["sent"] == 2  # alex's and kim's release day
    assert [n.data["event"] for n in _watch_notes(db, kim)] == ["reminder", "release_day"]
    assert reminders.run_due(db)["sent"] == 0  # nothing twice
    # passes that didn't run: on the day only the closest reminder goes out, the other is skipped
    two = _rg(db, "Two", "2027-03-20", _artist(db, "Other", uuid.uuid4()), lifecycle="scheduled")
    reminders.create(db, kim, two.id)
    now.set(datetime(2027, 3, 20, 12, tzinfo=UTC))
    assert reminders.run_due(db) == {"sent": 1, "skipped": 1, "cancelled": 0, "outbound": 0}
    assert _watch_notes(db, kim)[-1].title == "Out today: Two"
    states = {(r.release_group_id, r.offset_days): r.state for r in db.scalars(select(ReleaseReminder)
                                                                              .where(ReleaseReminder.user_id == kim.id))}  # fmt: skip
    assert states == {
        (group.id, 1): "sent",
        (group.id, 0): "sent",
        (two.id, 1): "skipped",
        (two.id, 0): "sent",
    }
    sent = db.scalar(
        select(func.count()).select_from(CollectionHistory).where(CollectionHistory.action == "reminder_sent")
    )
    assert sent == 7


def test_reschedule_follows_new_dates_and_cancellations(client: TestClient, db: Session,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    now = Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam, alex) = _people(client, db, "sam", "alex")
    _instant(db, sam, alex)
    group = _rg(db, "One", "2027-03-12", _artist(db, "Band", uuid.uuid4()), lifecycle="scheduled")
    reminders.create(db, sam, group.id, offsets=[7, 1, 0])
    reminders.create(db, alex, group.id, offsets=[1])
    # the 7-day reminder goes out for the old date
    now.set(datetime(2027, 3, 5, 12, tzinfo=UTC))
    assert reminders.run_due(db)["sent"] == 1
    # delayed by three weeks: due days follow, the one already sent fires again for the new date
    group.first_release_date = "2027-04-02"
    db.flush()
    assert reminders.reschedule(db, group.id, reason="delayed") == 4
    mine = {
        r.offset_days: r for r in db.scalars(select(ReleaseReminder).where(ReleaseReminder.user_id == sam.id))
    }
    assert {o: (r.due_on, r.state) for o, r in mine.items()} == {
        7: (date(2027, 3, 26), "pending"), 1: (date(2027, 4, 1), "pending"), 0: (date(2027, 4, 2), "pending")}  # fmt: skip
    delayed = [n for n in _watch_notes(db, sam) if n.data["event"] == "release_delayed"]
    assert len(delayed) == 1 and delayed[0].title == "One was delayed to 2 April 2027"
    assert "12 March 2027" in delayed[0].body
    assert reminders.reschedule(db, group.id, reason="delayed") == 0  # nothing new: no second notification
    assert len([n for n in _watch_notes(db, sam) if n.data["event"] == "release_delayed"]) == 1
    assert len([n for n in _watch_notes(db, alex) if n.data["event"] == "release_delayed"]) == 1
    # only the month is known now: reminders wait for the day (never "1 day before" a month, WX6)
    group.first_release_date = "2027-05"
    db.flush()
    assert reminders.reschedule(db, group.id) == 4
    assert all(r.due_on is None and r.precision == "month" for r in db.scalars(select(ReleaseReminder)))
    now.set(datetime(2027, 5, 30, 12, tzinfo=UTC))
    assert reminders.run_due(db)["sent"] == 0
    changed = [n for n in _watch_notes(db, sam) if n.data["event"] == "release_date_changed"]
    assert len(changed) == 1 and changed[0].title == "One: new date May 2027"
    assert "wait until the day is announced" in changed[0].body
    # a day that already passed is skipped, not sent late
    group.first_release_date = "2027-06-03"
    db.flush()
    reminders.reschedule(db, group.id)
    states = {
        r.offset_days: r.state
        for r in db.scalars(select(ReleaseReminder).where(ReleaseReminder.user_id == sam.id))
    }
    assert states == {7: "skipped", 1: "pending", 0: "pending"}
    # cancelled: every reminder is cancelled and each person is told once
    group.lifecycle = "cancelled"
    db.flush()
    assert reminders.reschedule(db, group.id, reason="cancelled") == 4  # sam's three and alex's
    assert reminders.reschedule(db, group.id, reason="cancelled") == 0
    assert all(r.state == "cancelled" for r in db.scalars(select(ReleaseReminder)))
    for person in (sam, alex):
        told = [n for n in _watch_notes(db, person) if n.data["event"] == "release_cancelled"]
        assert len(told) == 1 and told[0].title == "One was cancelled"
    actions = set(db.scalars(select(CollectionHistory.action).where(CollectionHistory.user_id == sam.id)))
    assert {"reminder_created", "reminder_sent", "reminder_rescheduled", "reminder_cancelled"} <= actions
    with pytest.raises(ValueError, match="reschedule reason"):
        reminders.reschedule(db, group.id, reason="whatever")


def test_month_and_year_dates_never_give_day_reminders(client: TestClient, db: Session,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    now = Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam,) = _people(client, db, "sam")
    _instant(db, sam)
    band = _artist(db, "Band", uuid.uuid4())
    for value in ("2027-05", "2027"):
        made = reminders.create(db, sam, _rg(db, f"Sometime {value}", value, band).id, offsets=[7, 1, 0])
        assert all(r.due_on is None and r.state == "pending" for r in made)
    for day in (datetime(2027, 5, 30, 12, tzinfo=UTC), datetime(2027, 12, 30, 12, tzinfo=UTC)):
        now.set(day)
        assert reminders.run_due(db)["sent"] == 0
    assert _watch_notes(db, sam) == []


def test_automatic_reminders_after_a_follow_or_an_announcement(client: TestClient, db: Session,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam, alex) = _people(client, db, "sam", "alex")
    _instant(db, sam, alex)
    mbid = uuid.uuid4()
    band = _artist(db, "Band", mbid)
    soon, later = _rg(db, "Soon", "2027-03-05", band), _rg(db, "Later", "2027-06", band)
    _rg(db, "Old", "2026-01-01", band, lifecycle="released")
    _follow(db, sam, band)
    # server defaults 7, 1, 0: "Soon" is 4 days away (its 7-day reminder is already past), "Later" waits for a day
    assert reminders.ensure_for_follow(db, sam, artist_id=band.id) == 5
    assert reminders.ensure_for_follow(db, sam, artist_id=band.id) == 0  # idempotent
    rows = {(r.release_group_id, r.offset_days): r.state for r in db.scalars(select(ReleaseReminder))}
    assert (
        rows[(soon.id, 7)] == "skipped"
        and rows[(soon.id, 1)] == "pending"
        and rows[(later.id, 0)] == "pending"
    )
    # a reminder the person cancelled doesn't come back
    one = db.scalar(select(ReleaseReminder).where(ReleaseReminder.release_group_id == soon.id,
                                                  ReleaseReminder.offset_days == 1))  # fmt: skip
    assert one is not None
    reminders.delete(db, sam, one.id)
    assert reminders.ensure_for_follow(db, sam, artist_id=band.id) == 0 and one.state == "cancelled"
    # reminders off: none; the follow's notifications off: none
    preferences.update(db, alex, {"reminders": False})
    _follow(db, alex, band)
    assert reminders.ensure_for_follow(db, alex, musicbrainz_artist_id=mbid) == 0
    # an announcement of a release still to come creates the person's reminders for it
    preferences.update(db, alex, {"reminders": True})
    fresh = _rg(db, "Fresh", "2027-04-01", band)
    assert _announce(db, alex, fresh) is not None
    assert {r.offset_days for r in db.scalars(select(ReleaseReminder).where(
        ReleaseReminder.user_id == alex.id, ReleaseReminder.release_group_id == fresh.id))} == {7, 1, 0}  # fmt: skip


def test_automatic_reminders_are_each_persons_own_history(client: TestClient, db: Session,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """Merged history rows (a burst of automatic reminders: no collection, no actor) never count into another
    person's row."""
    from sonara.services.watch import history as watch_history

    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam, alex) = _people(client, db, "sam", "alex")
    band = _artist(db, "Band", uuid.uuid4())
    _rg(db, "Soon", "2027-03-20", band)
    for person in (sam, alex):
        _follow(db, person, band)
    assert reminders.ensure_for_follow(db, sam, artist_id=band.id) > 0
    assert reminders.ensure_for_follow(db, alex, artist_id=band.id) > 0

    def counts() -> dict[uuid.UUID | None, int]:
        db.flush()
        return {r.user_id: r.count for r in db.scalars(select(CollectionHistory).where(
            CollectionHistory.action == "reminder_created"))}  # fmt: skip

    assert counts() == {sam.id: 1, alex.id: 1}
    _rg(db, "Later", "2027-03-25", band)  # a second burst within ten minutes: the person's own row counts it
    assert reminders.ensure_for_follow(db, sam, artist_id=band.id) > 0
    assert counts() == {sam.id: 2, alex.id: 1}
    # server-wide rows (no person) merge among themselves only
    watch_history.record(db, "quota_reached", user_id=None, merge=True, details={"provider": "musicbrainz"})
    watch_history.record(db, "quota_reached", user_id=None, merge=True, details={"provider": "musicbrainz"})
    watch_history.record(db, "quota_reached", user_id=sam.id, merge=True, details={"provider": "musicbrainz"})
    db.flush()
    quota = {r.user_id: r.count for r in db.scalars(select(CollectionHistory).where(
        CollectionHistory.action == "quota_reached"))}  # fmt: skip
    assert quota == {None: 2, sam.id: 1}


def test_reminder_routes(app: Any, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (_sam, alex) = _people(client, db, "sam", "alex")
    band = _artist(db, "Band", uuid.uuid4())
    coming = _rg(db, "Coming", "2027-04-01", band)
    out_already = _rg(db, "Out", "2027-01-01", band, lifecycle="released")
    theirs = reminders.create(db, alex, coming.id, offsets=[3])[0]
    db.commit()
    raw, client_sam = _as(app, "sam")
    try:
        r = client_sam.post(
            f"{API}/watch/reminders", json={"release_group_id": str(coming.id), "offsets": [7, 1]}
        )
        assert r.status_code == 201, r.text
        items = r.json()["items"]
        assert [(i["offset_days"], i["due_on"], i["origin"]) for i in items] == [
            (7, "2027-03-25", "user"), (1, "2027-03-31", "user")]  # fmt: skip
        assert items[0]["release"]["title"] == "Coming" and items[0]["release"]["date_precision"] == "day"
        # choosing again replaces the release's reminders
        r = client_sam.post(
            f"{API}/watch/reminders", json={"release_group_id": str(coming.id), "offsets": [0]}
        )
        assert [i["offset_days"] for i in r.json()["items"]] == [0]
        assert [i["offset_days"] for i in client_sam.get(f"{API}/watch/reminders").json()["items"]] == [0]
        cancelled = client_sam.get(f"{API}/watch/reminders", params={"state": "cancelled"}).json()["items"]
        assert sorted(i["offset_days"] for i in cancelled) == [1, 7]
        assert client_sam.get(f"{API}/watch/reminders", params={"state": "made_up"}).status_code == 422
        assert (
            client_sam.post(
                f"{API}/watch/reminders", json={"release_group_id": str(out_already.id)}
            ).status_code
            == 409
        )
        assert (
            client_sam.post(
                f"{API}/watch/reminders", json={"release_group_id": str(uuid.uuid4())}
            ).status_code
            == 404
        )
        assert client_sam.post(f"{API}/watch/reminders", json={"release_group_id": str(coming.id),
                                                               "offsets": [400]}).status_code == 422  # fmt: skip
        # someone else's reminder can't be seen or cancelled
        assert client_sam.delete(f"{API}/watch/reminders/{theirs.id}").status_code == 404
        mine = client_sam.get(f"{API}/watch/reminders").json()["items"][0]["id"]
        assert client_sam.delete(f"{API}/watch/reminders/{mine}").status_code == 204
        assert client_sam.get(f"{API}/watch/reminders").json()["items"] == []
    finally:
        raw.__exit__(None, None, None)
    db.expire_all()
    assert db.get(ReleaseReminder, theirs.id).state == "pending"  # type: ignore[union-attr]


# --- the calendar -----------------------------------------------------------------------------------------------------


def test_calendar_windows_bands_and_uncertain_dates(app: Any, client: TestClient, db: Session,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam, alex) = _people(client, db, "sam", "alex")
    band, other = _artist(db, "Band", uuid.uuid4()), _artist(db, "Other", uuid.uuid4())
    _follow(db, sam, band)
    confirmed = _rg(db, "Confirmed", "2027-03-12", band, lifecycle="scheduled", confidence="official")
    unsure = _rg(db, "Unsure", "2027-03-20", band, confidence="unconfirmed")
    month = _rg(db, "In March", "2027-03", band)
    year = _rg(db, "This year", "2027", band)
    _rg(db, "Too late", "2027-04-02", band)
    _rg(db, "Archived", "2027-03-15", band, lifecycle="archived")
    _rg(db, "Not followed", "2027-03-13", other)
    single = _rg(db, "A single", "2027-03-14", band, primary_type="single")
    db.add(ReleaseEdition(release_group_id=confirmed.id, title="Confirmed", label="Label A"))
    db.commit()
    raw, client_sam = _as(app, "sam")
    try:
        view = client_sam.get(
            f"{API}/watch/calendar", params={"start": "2027-03-01", "end": "2027-03-31"}
        ).json()
        days = {d["day"]: [r["title"] for r in d["releases"]] for d in view["days"]}
        assert days == {"2027-03-12": ["Confirmed"], "2027-03-14": ["A single"], "2027-03-20": ["Unsure"]}
        bands = [(b["precision"], b["label"], [r["title"] for r in b["releases"]]) for b in view["bands"]]
        assert bands == [("month", "2027-03", ["In March"]), ("year", "2027", ["This year"])]
        assert view["timezone"] == "UTC" and view["local_only"] is False
        unsure_row = next(d for d in view["days"] if d["day"] == "2027-03-20")["releases"][0]
        assert unsure_row["date_confidence"] == "unconfirmed" and unsure_row["followed"] is True
        # confirmed vs provisional
        sure = client_sam.get(f"{API}/watch/calendar", params={"start": "2027-03-01", "end": "2027-03-31",
                                                                "confirmed": True}).json()  # fmt: skip
        assert [r["title"] for d in sure["days"] for r in d["releases"]] == ["Confirmed", "A single"]
        assert sure["bands"] == []  # a month or a year is never confirmed
        provisional = client_sam.get(f"{API}/watch/calendar", params={"start": "2027-03-01", "end": "2027-03-31",
                                                                       "confirmed": False}).json()  # fmt: skip
        assert "Confirmed" not in [r["title"] for d in provisional["days"] for r in d["releases"]]
        assert len(provisional["bands"]) == 2
        # types and labels
        singles = client_sam.get(f"{API}/watch/calendar", params={"start": "2027-03-01", "end": "2027-03-31",
                                                                   "primary_type": "single"}).json()  # fmt: skip
        assert [r["title"] for d in singles["days"] for r in d["releases"]] == ["A single"]
        labelled = client_sam.get(f"{API}/watch/calendar", params={"start": "2027-03-01", "end": "2027-03-31",
                                                                    "label": "label a"}).json()  # fmt: skip
        assert [r["title"] for d in labelled["days"] for r in d["releases"]] == ["Confirmed"]
        # more than about a year is refused
        assert (
            client_sam.get(
                f"{API}/watch/calendar", params={"start": "2027-01-01", "end": "2028-03-01"}
            ).status_code
            == 422
        )
        # upcoming: soonest first, a month or year after the dated releases of its period
        upcoming = [
            r["title"] for r in client_sam.get(f"{API}/watch/upcoming", params={"days": 365}).json()["items"]
        ]
        assert upcoming == ["Confirmed", "A single", "Unsure", "In March", "Too late", "This year"]
    finally:
        raw.__exit__(None, None, None)
    # other people's follows aren't in anyone's calendar
    view_alex = calendar.releases(db, alex, date(2027, 3, 1), date(2027, 3, 31))
    assert view_alex.days == [] and view_alex.bands == []
    metrics = calendar.metrics(db, sam)
    assert (
        metrics["upcoming_releases"] == 6 and metrics["releases_this_week"] == 0
    )  # "2027" may fall in 90 days
    del single, month, year, unsure


def test_calendar_falls_back_to_owned_albums(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.models import Album

    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam,) = _people(client, db, "sam")
    band = _artist(db, "Band")
    db.add_all([Album(title="Dated", title_normalized="dated", album_artist_id=band.id, release_date=date(2027, 3, 4)),
                Album(title="Year only", title_normalized="year only", album_artist_id=band.id, release_year=2027)])  # fmt: skip
    db.flush()
    view = calendar.releases(db, sam, date(2027, 3, 1), date(2027, 3, 31))
    assert view.local_only is True
    assert [a["title"] for d in view.days for a in d.albums] == ["Dated"]
    assert [(b.label, [a["title"] for a in b.albums]) for b in view.bands] == [("2027", ["Year only"])]


def test_restrictions_hide_releases_everywhere(app: Any, client: TestClient, db: Session,
                                              monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (kid, sam) = _people(client, db, "kid", "sam")
    clean, rough = _artist(db, "Clean", uuid.uuid4()), _artist(db, "Rough", uuid.uuid4())
    _track(db, clean)
    _track(db, rough, explicit=True)
    stranger = uuid.uuid4()  # an artist only the catalog knows
    for person in (kid, sam):
        _follow(db, person, clean, name="Clean")
        _follow(db, person, rough, name="Rough")
        _follow(db, person, mbid=stranger, name="Stranger")
    seen = _rg(db, "Seen", "2027-03-10", clean)
    hidden = _rg(db, "Hidden", "2027-03-11", rough)
    unknown = _rg(db, "Unknown", "2027-03-12", mbid=stranger, artist_name="Stranger")
    explicit_only = _rg(db, "Explicit edition", "2027-03-13", clean)
    db.add(
        ReleaseEdition(
            release_group_id=explicit_only.id, title="Explicit edition", edition_kinds=["explicit"]
        )
    )
    kid.restrictions = {"hide_explicit": True, "library_root_ids": []}
    _instant(db, kid, sam)
    db.commit()

    def titles(person: User) -> list[str]:
        view = calendar.releases(db, person, date(2027, 3, 1), date(2027, 3, 31))
        return [r.title for d in view.days for r in d.releases]

    assert titles(sam) == ["Seen", "Hidden", "Unknown", "Explicit edition"]
    # one definition of a visible release (releases.visible_clause): an artist only the catalog knows isn't library
    # content, so its release shows; a hidden library artist's and an all-explicit one don't
    assert titles(kid) == ["Seen", "Unknown"]
    assert [r.title for r in calendar.upcoming(db, kid, days=60)] == ["Seen", "Unknown"]
    with pytest.raises(NotFound):
        reminders.create(db, kid, hidden.id)
    with pytest.raises(NotFound):
        reminders.create(db, kid, explicit_only.id)
    assert reminders.create(db, kid, unknown.id, offsets=[0])
    # notifications are checked per recipient (announcements, date changes, videos): kid isn't told about what kid
    # can't see, sam is, whoever else is told
    for group in (hidden, explicit_only):
        assert _announce(db, kid, group) is None
        for person, told in ((kid, False), (sam, True)):
            note = notify.send(db, person, "release_date_changed", subject_key=f"rg:{group.id}", title="Moved",
                               variant="2027-04-01", data={"release_group_id": group.id})  # fmt: skip
            assert (note is not None) is told
    assert notify.send(db, kid, "music_video", subject_key=f"artist:{rough.id}", title="A video",
                       data={"artist_id": rough.id}) is None  # fmt: skip
    assert notify.send(db, kid, "music_video", subject_key=f"artist:{clean.id}", title="A video",
                       data={"artist_id": clean.id}) is not None  # fmt: skip
    assert _announce(db, kid, unknown) is not None
    # a reminder made before a restriction isn't listed or sent afterwards
    reminders.create(db, sam, explicit_only.id, offsets=[0])
    assert [r.release_group_id for r in reminders.list_reminders(db, sam)] == [explicit_only.id]
    sam.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.flush()
    assert reminders.list_reminders(db, sam) == []
    del seen


# --- calendar feeds -------------------------------------------------------------------------------------------------


def test_calendar_feeds_are_private_revocable_and_valid(app: Any, client: TestClient, db: Session,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam, alex) = _people(client, db, "sam", "alex")
    band = _artist(db, "Band, the; Best", uuid.uuid4())
    _follow(db, sam, band)
    long_title = "A very long title, with commas; semicolons and a backslash \\ " + "é" * 40
    dated = _rg(db, long_title, "2027-03-12", band, lifecycle="scheduled", confidence="official")
    _rg(db, "Unsure", "2027-03-20", band, confidence="unconfirmed")
    _rg(db, "Month only", "2027-04", band)
    gone = _rg(db, "Gone", "2027-03-25", band, lifecycle="cancelled")
    db.add(
        ReleaseEdition(release_group_id=dated.id, title="x", artwork_url="https://images.example/cover.jpg")
    )
    from sonara.services.watch import changes

    changes.record_date(db, dated.id, old="2027-03-05", new="2027-03-12", provider="musicbrainz")
    db.commit()
    raw, client_sam = _as(app, "sam")
    try:
        r = client_sam.post(f"{API}/watch/calendar-feeds", json={"name": "My releases", "filters": {}})
        assert r.status_code == 201, r.text
        created = r.json()
        token = created["token"]
        assert token.startswith("cal_") and created["url"].endswith(f"/api/v1/public/calendar/{token}.ics")
        assert created["prefix"] == token[:10]
        listed = client_sam.get(f"{API}/watch/calendar-feeds").json()["items"]
        assert len(listed) == 1 and "token" not in listed[0] and token not in str(listed)
        # only a hash is stored and looked up: the token itself isn't kept, in the clear or recoverably
        db.expire_all()
        row = db.scalar(select(WatchCalendarFeed))
        assert row is not None and row.token_hash == hashlib.sha256(token.encode()).digest()
        assert "token_encrypted" not in WatchCalendarFeed.__table__.columns
        body = client.get(f"{API}/public/calendar/{token}.ics")
        assert body.status_code == 200 and body.headers["content-type"].startswith("text/calendar")
        assert body.headers["cache-control"].startswith("private")
        ics = body.content.decode("utf-8")
        lines = ics.split("\r\n")
        assert lines[0] == "BEGIN:VCALENDAR" and lines[-2] == "END:VCALENDAR" and lines[-1] == ""
        assert all(len(line.encode("utf-8")) <= 75 for line in lines)
        assert "\n" not in ics.replace("\r\n", "")  # CRLF only
        unfolded = ics.replace("\r\n ", "")
        events = re.findall(r"BEGIN:VEVENT\r\n(.*?)END:VEVENT", unfolded, re.S)
        assert len(events) == 3  # day dates only (the month-only release isn't an event)
        first = next(e for e in events if f"UID:{dated.id}@sonara" in e)
        assert "DTSTART;VALUE=DATE:20270312" in first and "DTEND;VALUE=DATE:20270313" in first
        assert "SEQUENCE:1" in first and "STATUS:CONFIRMED" in first
        dash = "\N{EN DASH}"
        assert (
            f"SUMMARY:Band\\, the\\; Best {dash} A very long title\\, with commas\\; semicolons and a backslash \\\\ "
            in first
        )
        assert "STATUS:TENTATIVE" in next(e for e in events if "Unsure" in e)
        assert "STATUS:CANCELLED" in next(e for e in events if f"UID:{gone.id}@sonara" in e)
        assert "http" not in ics and "images.example" not in ics and "Month only" not in ics
        assert "VERSION:2.0" in ics and "PRODID:-//Sonara//Release calendar//EN" in ics
        db.expire_all()
        assert db.scalar(select(WatchCalendarFeed)).last_used_at is not None  # type: ignore[union-attr]
        # an unknown token and a revoked one answer the same
        missing = client.get(f"{API}/public/calendar/cal_{'x' * 32}.ics")
        assert missing.status_code == 404
        feed_id = created["id"]
        assert client_sam.delete(f"{API}/watch/calendar-feeds/{feed_id}").status_code == 204
        revoked = client.get(f"{API}/public/calendar/{token}.ics")
        same = {k: v for k, v in revoked.json()["error"].items() if k != "request_id"}
        assert revoked.status_code == 404 and same == {
            k: v for k, v in missing.json()["error"].items() if k != "request_id"
        }
        listed = client_sam.get(f"{API}/watch/calendar-feeds").json()["items"]
        assert listed[0]["revoked_at"] is not None
        assert (
            client_sam.delete(f"{API}/watch/calendar-feeds/{feed_id}").status_code == 204
        )  # gone from the list
        assert client_sam.get(f"{API}/watch/calendar-feeds").json()["items"] == []
        # filters are checked; other people's feeds can't be revoked
        bad = client_sam.post(f"{API}/watch/calendar-feeds", json={"name": "x", "filters": {"links": True}})
        assert bad.status_code == 422
    finally:
        raw.__exit__(None, None, None)
    view, theirs = calendar_feeds.create(db, alex, name="Alex")
    with pytest.raises(NotFound):
        calendar_feeds.revoke(db, sam, view.id)
    # alex's feed shows alex's releases (none), never sam's
    db.commit()
    assert "BEGIN:VEVENT" not in client.get(f"{API}/public/calendar/{theirs}.ics").text
    # a deactivated owner's feed stops answering
    db.expire_all()
    alex = db.get(User, alex.id)  # type: ignore[assignment]
    alex.is_active = False
    db.commit()
    assert client.get(f"{API}/public/calendar/{theirs}.ics").status_code == 404


def test_calendar_feed_limits(client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.api.v1 import public
    from sonara.services import demo

    Clock(monkeypatch, datetime(2027, 3, 1, 12, tzinfo=UTC))
    _, (sam,) = _people(client, db, "sam")
    _watch_settings(db, max_calendar_feeds_per_user=1)
    _, token = calendar_feeds.create(db, sam, name="One")
    with pytest.raises(Conflict) as exc:
        calendar_feeds.create(db, sam, name="Two")
    assert exc.value.details["limit"] == "max_calendar_feeds_per_user"
    db.commit()
    # the public limiter applies
    monkeypatch.setattr(public, "PER_IP", 2)
    assert [client.get(f"{API}/public/calendar/{token}.ics").status_code for _ in range(3)] == [200, 200, 429]
    monkeypatch.setattr(public, "PER_IP", 240)
    # feeds turned off on the server: new ones are refused, existing ones stop answering
    _watch_settings(db, calendar_feeds_enabled=False)
    db.commit()
    with pytest.raises(Conflict):
        calendar_feeds.create(db, sam, name="Three")
    with pytest.raises(NotFound):
        calendar_feeds.ics(db, token)
    # demo guests can't make feeds
    sam.kind = demo.GUEST_KIND
    with pytest.raises(demo.DemoRestricted):
        calendar_feeds.create(db, sam, name="Guest")
    db.rollback()
