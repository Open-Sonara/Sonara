"""Sonara Time Machine automation (Phase 41, builder BA): opt-in notifications (off until the person turns them on,
private, once per subject and period, held during quiet hours across midnight in a non-UTC zone and delivered by the
hourly tick), the daily run (memories of the day once a day, at most three anniversaries a day and once a year per
milestone, rediscovered favorites, dynamic mixes on their cadence, memory reminders, nothing during an import) and the
tick that queues it. Other builders' functions (On This Day, milestones, forgotten favorites, dynamic mixes) are
faked here; ``test_timemachine_automation_merge.py`` runs the real ones once they're merged."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import (
    MigrationJob,
    Notification,
    TimeMachineJob,
    TimeMachineLedger,
    TimeMachineMemory,
    TimeMachineMilestone,
    TimeMachineMix,
    TimeMachineMixSnapshot,
    TimeMachineState,
    User,
    UserPreferences,
)
from sonara.services import hooks
from sonara.services.flow.context import MigrationContext, current_migration
from sonara.services.timemachine import (
    aggregates,
    daily,
    forgotten,
    jobs,
    milestones,
    mixes,
    notify,
    on_this_day,
    preferences,
)
from tests.timemachine_helpers import (
    EAST,
    WEST,
    Play,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    run_jobs_inline,
    seed_events,
    set_prefs,
    set_settings,
)

pytestmark = pytest.mark.integration
Dispatched = list[tuple[str, dict[str, Any]]]
NOW = datetime(2026, 6, 15, 19, tzinfo=UTC)  # 12:00 in Los Angeles, 07:00 on 16 June in Auckland
DAY = date(2026, 6, 15)


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Every hook event (Time Machine's and the notifications'), as if something listened to all of them."""
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        hooks, "emit", lambda db, event_type, payload, **_: seen.append((event_type, payload))
    )
    monkeypatch.setattr(hooks, "wanted", lambda db, event_type: True)
    return seen


def tm_events(seen: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    return [(name, payload) for name, payload in seen if name.startswith("timemachine.")]


def notes(db: Session, user: User) -> list[Notification]:
    db.expire_all()
    return list(db.scalars(select(Notification).where(Notification.user_id == user.id,
                                                      Notification.category == "timemachine")
                           .order_by(Notification.created_at)))  # fmt: skip


def ledger(db: Session, user: User) -> list[TimeMachineLedger]:
    db.expire_all()
    return list(db.scalars(select(TimeMachineLedger).where(TimeMachineLedger.user_id == user.id)
                           .order_by(TimeMachineLedger.created_at, TimeMachineLedger.kind)))  # fmt: skip


def deliver(db: Session, user: User, kind: str = "flow", *, subject: str = "s", period: str = "2026-06-15",
            now: datetime = NOW, data: dict[str, Any] | None = None) -> notify.Outcome:  # fmt: skip
    out = notify.deliver(db, user.id, kind, "A title", "A body", subject_key=subject, period_key=period, data=data,
                         now=now)  # fmt: skip
    db.commit()
    return out


# --- notifications --------------------------------------------------------------------------------------------------


def test_notifications_are_opt_in_private_and_sent_once(
    db: Session, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    ana = make_user(db, "ana", tz=WEST)
    assert preferences.get(db, ana).notifications is False
    assert deliver(db, ana, data={"date": DAY}).status == "off"  # nothing until the person turns them on
    assert not notes(db, ana) and not ledger(db, ana)
    set_prefs(db, ana, notifications=True)
    out = deliver(db, ana, "reminder", data={"date": DAY, "memory_id": uuid.UUID(int=7)})
    assert out.status == "sent" and out.delivered and out.notification_id is not None
    [note] = notes(db, ana)
    assert note.title == "A title" and note.data == {"date": "2026-06-15", "memory_id": str(uuid.UUID(int=7)),
                                                     "event": "reminder"}  # fmt: skip
    assert not [name for name, _ in emitted if name == "notification.created"]  # never to modules
    assert deliver(db, ana, "reminder").status == "duplicate"  # same kind, subject and period
    assert deliver(db, ana, "reminder", period="2026-06-16").status == "sent"
    assert len(notes(db, ana)) == 2
    # data holds ids, day dates, codes and counts; the web routes by data.kind, so it isn't allowed
    with pytest.raises(ValueError, match="ids, codes, day dates and counts only"):
        deliver(db, ana, data={"title": "Teardrop by Massive Attack"})
    with pytest.raises(ValueError, match="names its kind as 'event'"):
        deliver(db, ana, data={"kind": "flow"})
    with pytest.raises(ValueError, match="dates, never times"):
        deliver(db, ana, data={"at": NOW})
    # muted: not sent, and no ledger row (a later run may send it)
    prefs = db.get(UserPreferences, ana.id)
    assert prefs is not None
    prefs.muted_notifications = ["timemachine"]
    db.commit()
    before = len(ledger(db, ana))
    assert deliver(db, ana, subject="muted").status == "unavailable"
    assert len(ledger(db, ana)) == before
    prefs.muted_notifications = []
    db.commit()
    # Time Machine off for the person, then for the server
    set_prefs(db, ana, enabled=False)
    assert deliver(db, ana, subject="off").status == "off"
    set_prefs(db, ana, enabled=True)
    set_settings(db, enabled=False)
    assert deliver(db, ana, subject="off").status == "off"
    set_settings(db, enabled=True)


def test_nothing_is_sent_inside_a_migration(db: Session) -> None:
    ana = make_user(db, "ana", tz=WEST)
    set_prefs(db, ana, notifications=True)
    token = current_migration.set(MigrationContext(job_id=uuid.uuid4(), user_id=ana.id, historical=True))
    try:
        assert deliver(db, ana).status == "importing"
    finally:
        current_migration.reset(token)
    assert not ledger(db, ana)
    assert deliver(db, ana).status == "sent"


def test_workflows_send_at_most_ten_a_day(db: Session) -> None:
    ana = make_user(db, "ana", tz=WEST)
    set_prefs(db, ana, notifications=True)
    sent = [deliver(db, ana, subject=f"wf:{n}").status for n in range(notify.FLOW_PER_DAY + 2)]
    assert sent == ["sent"] * notify.FLOW_PER_DAY + ["limited", "limited"]
    assert deliver(db, ana, "reminder", subject="memory").status == "sent"  # the limit is Flow's only


def test_quiet_hours_across_midnight_in_auckland_hold_until_they_end(
    db: Session, dispatched: Dispatched
) -> None:
    kiri = make_user(db, "kiri", tz=EAST)  # NZST, UTC+12 in June
    set_prefs(db, kiri, notifications=True, quiet_hours={"enabled": True, "start": "22:00", "end": "07:00"})
    zone = ZoneInfo(EAST)
    late = datetime(2026, 6, 15, 23, 30, tzinfo=zone)  # before midnight
    out = deliver(db, kiri, subject="late", period="a", now=late.astimezone(UTC))
    assert out.status == "held" and out.delivered
    assert out.due_at == datetime(
        2026, 6, 16, 7, 0, tzinfo=zone
    )  # the end of the quiet hours, the next morning
    early = datetime(2026, 6, 16, 3, 15, tzinfo=zone)  # after midnight
    assert deliver(db, kiri, subject="early", period="a", now=early.astimezone(UTC)).due_at == datetime(
        2026, 6, 16, 7, 0, tzinfo=zone)  # fmt: skip
    assert deliver(db, kiri, subject="late", period="a", now=early.astimezone(UTC)).status == "duplicate"
    assert not notes(db, kiri)
    held = [r for r in ledger(db, kiri) if r.sent_at is None]
    assert len(held) == 2 and all(r.notification and r.notification["title"] == "A title" for r in held)
    # one minute before the end: still held; at the end: both sent by the hourly step
    assert notify.deliver_due(db, now=datetime(2026, 6, 16, 6, 59, tzinfo=zone)) == 0
    assert jobs.tick(db, now=datetime(2026, 6, 16, 7, 0, tzinfo=zone).astimezone(UTC))["delivered"] == 2
    db.commit()
    assert [n.data["event"] for n in notes(db, kiri)] == ["flow", "flow"]
    assert all(r.sent_at is not None and r.notification is None for r in ledger(db, kiri))
    # outside the quiet hours: at once
    assert (
        deliver(db, kiri, subject="noon", period="a", now=datetime(2026, 6, 16, 12, tzinfo=zone)).status
        == "sent"
    )


def test_held_notifications_are_dropped_when_stale_or_turned_off(db: Session) -> None:
    kiri = make_user(db, "kiri", tz=EAST)
    set_prefs(db, kiri, notifications=True, quiet_hours={"enabled": True, "start": "22:00", "end": "07:00"})
    zone = ZoneInfo(EAST)
    night = datetime(2026, 6, 15, 23, tzinfo=zone).astimezone(UTC)
    assert deliver(db, kiri, "flow", subject="a", now=night).status == "held"
    # a "today" notification about 15 June isn't sent on the 16th
    assert deliver(db, kiri, "memories_today", subject="day", period="2026-06-15", now=night).status == "held"
    assert notify.deliver_due(db, now=datetime(2026, 6, 16, 7, 30, tzinfo=zone).astimezone(UTC)) == 1
    db.commit()
    assert [n.data["event"] for n in notes(db, kiri)] == ["flow"]
    # notifications turned off while one waits: dropped
    assert deliver(db, kiri, "flow", subject="b", now=datetime(2026, 6, 16, 23, tzinfo=zone).astimezone(UTC)
                   ).status == "held"  # fmt: skip
    set_prefs(db, kiri, notifications=False)
    assert notify.deliver_due(db, now=datetime(2026, 6, 17, 7, 30, tzinfo=zone).astimezone(UTC)) == 0
    db.commit()
    assert len(notes(db, kiri)) == 1
    assert all(r.due_at is None and r.notification is None for r in ledger(db, kiri) if r.sent_at is None)
    set_prefs(db, kiri, notifications=True)
    assert deliver(db, kiri, "flow", subject="b").status == "duplicate"  # a dropped one stays handled


# --- the daily run --------------------------------------------------------------------------------------------------


class Fakes:
    """Stand-ins for BM's On This Day and dynamic refresh, BR's milestones and rediscovery."""

    def __init__(self) -> None:
        self.years: list[dict[str, Any]] = []
        self.collected: list[date] = []
        self.refreshed: list[uuid.UUID] = []
        self.rediscovered = 0

    def collect(self, db: Session, user: User, sc: Any, day: date | None = None, *, window: int | None = None
                ) -> dict[str, Any]:  # fmt: skip
        assert sc.today == day
        self.collected.append(day)
        return {"day": day, "years": self.years, "coverage": {}}

    def list_milestones(self, db: Session, user: User, *, first: date | None = None, last: date | None = None,
                        kinds: Any = None) -> list[TimeMachineMilestone]:  # fmt: skip
        zone = preferences.zone(db, user)
        rows = db.scalars(select(TimeMachineMilestone).where(TimeMachineMilestone.user_id == user.id)
                          .order_by(TimeMachineMilestone.occurred_at))  # fmt: skip
        return [m for m in rows if (kinds is None or m.kind in kinds)
                and (first is None or daily.local_day(m, zone) >= first)
                and (last is None or daily.local_day(m, zone) <= last)]  # fmt: skip

    def detect(self, db: Session, user: User) -> int:
        self.rediscovered += 1
        return 1

    def refresh(self, db: Session, user: User, mix_id: uuid.UUID) -> TimeMachineMixSnapshot:
        self.refreshed.append(mix_id)
        number = len(self.refreshed) + 100
        snap = TimeMachineMixSnapshot(mix_id=mix_id, user_id=user.id, number=number, config={}, seed=1,
                                      data_version=0, coverage={}, counts={})  # fmt: skip
        db.add(snap)
        db.flush()
        return snap


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Fakes:
    f = Fakes()
    monkeypatch.setattr(on_this_day, "collect", f.collect)
    monkeypatch.setattr(milestones, "list_milestones", f.list_milestones)
    monkeypatch.setattr(forgotten, "detect_rediscovered", f.detect)
    monkeypatch.setattr(mixes, "refresh_dynamic", f.refresh)
    return f


def milestone(db: Session, user: User, kind: str, at: datetime, *, subject_kind: str = "total",
              subject_key: str | None = None, subject_id: uuid.UUID | None = None,
              precision: str = "second") -> TimeMachineMilestone:  # fmt: skip
    row = TimeMachineMilestone(user_id=user.id, kind=kind, subject_kind=subject_kind,
                               subject_key=subject_key or f"{kind}:{at.isoformat()}", subject_id=subject_id,
                               occurred_at=at, precision=precision, evidence={})  # fmt: skip
    db.add(row)
    db.commit()
    return row


def run_daily(db: Session, user: User, dispatched: Dispatched, day: date = DAY) -> dict[str, Any]:
    job = jobs.create(db, "daily", user_id=user.id, job_key=f"daily:{user.id}", origin="system",
                      params={"date": day.isoformat(), "previous": None})  # fmt: skip
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    done = db.get(TimeMachineJob, job.id)
    assert done is not None
    return dict(done.result or {})


@pytest.fixture
def listener(db: Session) -> tuple[User, Any]:
    """Ana (Los Angeles) with plays since 15 June 2016 and notifications on."""
    ana = make_user(db, "ana", tz=WEST)
    song = make_track(db, "Teardrop", artist="Massive Attack")
    seed_events(db, ana, [Play(datetime(2016, 6, 15, 18, tzinfo=UTC), song),
                          Play(datetime(2021, 6, 15, 18, tzinfo=UTC), song),
                          Play(datetime(2026, 6, 1, 18, tzinfo=UTC), song)])  # fmt: skip
    rebuild_now(db, ana, now=NOW)
    set_prefs(db, ana, notifications=True)
    return ana, song


def test_the_daily_run_sends_memories_once_and_three_anniversaries_a_day(
    db: Session, dispatched: Dispatched, fakes: Fakes, emitted: list[tuple[str, dict[str, Any]]],
    listener: tuple[User, Any],
) -> None:  # fmt: skip
    ana, song = listener
    fakes.years = [  # on_this_day.collect's shape: counts and the listed items of the exact date and nearby days
        {"year": 2021, "exact": {"recordings": 1, "items": [{"key": f"t:{song.id}"}]}, "nearby": None},
        {"year": 2016, "exact": {"recordings": 2, "items": [{"key": f"t:{song.id}"}, {"key": "s:" + "a" * 32}]},
         "nearby": None},
        {"year": 2019, "exact": {"recordings": 0, "items": []},
         "nearby": {"recordings": 1, "items": [{"key": f"t:{song.id}"}]}},
    ]  # fmt: skip
    first = milestone(db, ana, "first_event", datetime(2016, 6, 15, 18, tzinfo=UTC), subject_kind="track",
                      subject_key=f"t:{song.id}", subject_id=song.id)  # fmt: skip
    five = milestone(db, ana, "first_genre", datetime(2021, 6, 15, 18, tzinfo=UTC), subject_kind="genre")
    ten = milestone(db, ana, "plays_100", datetime(2016, 6, 15, 20, tzinfo=UTC))
    milestone(db, ana, "plays_1000", datetime(2021, 6, 15, 21, tzinfo=UTC))  # the fourth: over the limit
    milestone(db, ana, "top_day", datetime(2022, 6, 15, 18, tzinfo=UTC), subject_kind="day")  # 4 years: no
    # a day-precision milestone keeps its date (16 June 00:00 UTC would be 15 June in Los Angeles otherwise)
    milestone(db, ana, "first_playlist", datetime(2021, 6, 16, 0, tzinfo=UTC), subject_kind="playlist",
              precision="day")  # fmt: skip
    result = run_daily(db, ana, dispatched)
    assert result["reminders"] == {"sent": 0}
    assert result["on_this_day"] == {"years": 2, "recordings": 2}  # nearby-only years don't count
    assert result["anniversaries"] == {"reached": 3} and result["rediscovered"] == {"rediscovered": 1}
    events = tm_events(emitted)
    assert [name for name, _ in events] == ["timemachine.memory_available"] + [
        "timemachine.anniversary_reached"
    ] * 3
    assert events[0][1] == {"date": "2026-06-15", "years": [2021, 2016], "recordings": 2}
    # the first known listen first, then the longest ago
    assert [payload for _, payload in events[1:]] == [
        {"kind": "first_event", "subject_id": str(song.id), "milestone_id": str(first.id), "date": "2016-06-15",
         "years": 10},
        {"kind": "plays_100", "subject_id": None, "milestone_id": str(ten.id), "date": "2016-06-15", "years": 10},
        {"kind": "first_genre", "subject_id": None, "milestone_id": str(five.id), "date": "2021-06-15", "years": 5},
    ]  # fmt: skip
    sent = notes(db, ana)
    assert [(n.data["event"], n.title) for n in sent] == [
        ("memories_today", "Memories from earlier years today"),
        ("anniversary", "Musical anniversaries today"),
    ]
    assert sent[0].body == "You played music on this date in 2 earlier years."
    assert sent[0].data == {
        "date": "2026-06-15",
        "years": [2021, 2016],
        "recordings": 2,
        "event": "memories_today",
    }
    assert sent[1].body == "3 of your milestones happened on this date in earlier years."
    assert sent[1].data["count"] == 3 and "Teardrop" not in sent[1].body  # no titles or names
    # the same day again (another job): nothing new
    emitted.clear()
    again = run_daily(db, ana, dispatched)
    assert again["on_this_day"] == {"status": "done"} and again["anniversaries"] == {"status": "done"}
    assert not tm_events(emitted) and len(notes(db, ana)) == 2


def test_anniversaries_come_back_every_year_for_the_first_listen_and_every_five_for_others(
    db: Session, dispatched: Dispatched, fakes: Fakes, emitted: list[tuple[str, dict[str, Any]]],
    listener: tuple[User, Any],
) -> None:  # fmt: skip
    ana, _ = listener
    first = milestone(db, ana, "first_event", datetime(2016, 6, 15, 18, tzinfo=UTC))
    artist = milestone(db, ana, "first_artist", datetime(2021, 6, 15, 18, tzinfo=UTC), subject_kind="artist",
                       subject_key="artist:x")  # fmt: skip

    def reached(day: date) -> list[tuple[str, int]]:
        emitted.clear()
        run_daily(db, ana, dispatched, day)
        return [(p["milestone_id"], p["years"]) for name, p in tm_events(emitted)
                if name == "timemachine.anniversary_reached"]  # fmt: skip

    assert reached(date(2026, 6, 15)) == [(str(first.id), 10), (str(artist.id), 5)]
    assert reached(date(2026, 6, 15)) == []  # once a year
    assert reached(date(2027, 6, 15)) == [(str(first.id), 11)]  # the first known listen: every year
    assert reached(date(2031, 6, 15)) == [(str(first.id), 15), (str(artist.id), 10)]
    rows = [r for r in ledger(db, ana) if r.kind == "anniversary_reached"]
    assert sorted((r.subject_key, r.period_key) for r in rows) == sorted(
        [(str(first.id), "2026"), (str(artist.id), "2026"), (str(first.id), "2027"), (str(first.id), "2031"),
         (str(artist.id), "2031")])  # fmt: skip


def test_february_29_is_celebrated_on_february_28_in_other_years(
    db: Session, dispatched: Dispatched, fakes: Fakes, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    ana = make_user(db, "ana", tz="UTC")
    song = make_track(db, "Leap")
    seed_events(db, ana, [Play(datetime(2016, 2, 29, 12, tzinfo=UTC), song)])
    leap = milestone(db, ana, "first_event", datetime(2016, 2, 29, 12, tzinfo=UTC))
    run_daily(db, ana, dispatched, date(2027, 2, 28))
    [(_, payload)] = [e for e in tm_events(emitted) if e[0] == "timemachine.anniversary_reached"]
    assert (
        payload["milestone_id"] == str(leap.id) and payload["date"] == "2016-02-29" and payload["years"] == 11
    )


def test_excluded_and_hidden_subjects_have_no_anniversary(
    db: Session, dispatched: Dispatched, fakes: Fakes, emitted: list[tuple[str, dict[str, Any]]],
    listener: tuple[User, Any],
) -> None:  # fmt: skip
    from sonara.models import TimeMachineExclusion

    ana, song = listener
    hidden = make_track(db, "Hidden", explicit=True)
    # an excluded track, then a track the person's restrictions hide
    milestone(db, ana, "first_event", datetime(2021, 6, 15, 18, tzinfo=UTC), subject_kind="track",
              subject_key=f"t:{song.id}", subject_id=song.id)  # fmt: skip
    milestone(db, ana, "first_artist", datetime(2021, 6, 15, 18, tzinfo=UTC), subject_kind="track",
              subject_key=f"t:{hidden.id}", subject_id=hidden.id)  # fmt: skip
    shown = milestone(db, ana, "plays_100", datetime(2021, 6, 15, 19, tzinfo=UTC))
    # a milestone on a day the person left out
    milestone(db, ana, "plays_1000", datetime(2016, 6, 15, 19, tzinfo=UTC))
    db.add(TimeMachineExclusion(user_id=ana.id, kind="track", ref_id=song.id))
    db.add(TimeMachineExclusion(user_id=ana.id, kind="range", range_start=date(2016, 6, 1),
                                range_end=date(2016, 6, 30)))  # fmt: skip
    ana.restrictions = {"hide_explicit": True}
    db.commit()
    assert run_daily(db, ana, dispatched)["anniversaries"] == {"reached": 1}
    assert [p["milestone_id"] for name, p in tm_events(emitted) if name == "timemachine.anniversary_reached"] == [
        str(shown.id)]  # fmt: skip


def test_dynamic_mixes_refresh_on_their_cadence(
    db: Session, dispatched: Dispatched, fakes: Fakes, listener: tuple[User, Any]
) -> None:
    ana, _ = listener
    zone = ZoneInfo(WEST)

    def mix(name: str, refresh: str | None, last: datetime | None, *, dynamic: bool = True) -> TimeMachineMix:
        row = TimeMachineMix(user_id=ana.id, name=name, strategy="on_this_day", config={}, seed=1, period=[],
                             dynamic=dynamic, refresh=refresh)  # fmt: skip
        db.add(row)
        db.flush()
        if last is not None:
            db.add(TimeMachineMixSnapshot(mix_id=row.id, user_id=ana.id, number=1, generated_at=last, config={},
                                          seed=1, data_version=0, coverage={}, counts={}))  # fmt: skip
        db.commit()
        return row

    local = datetime(2026, 6, 15, 9, tzinfo=zone)
    due = [mix("daily, yesterday", "daily", local - timedelta(days=1)),
           mix("weekly, 7 days ago", "weekly", local - timedelta(days=7)),
           mix("monthly, last month", "monthly", datetime(2026, 5, 31, 23, tzinfo=zone)),
           mix("never generated", "daily", None)]  # fmt: skip
    mix("daily, today", "daily", datetime(2026, 6, 15, 0, 30, tzinfo=zone))  # 07:30 UTC: today in Los Angeles
    mix("weekly, 6 days ago", "weekly", local - timedelta(days=6))
    mix("monthly, this month", "monthly", datetime(2026, 6, 1, 0, 30, tzinfo=zone))
    mix("frozen", "daily", local - timedelta(days=3), dynamic=False)
    result = run_daily(db, ana, dispatched)
    assert result["refresh"] == {"refreshed": 4, "failed": 0}
    assert sorted(fakes.refreshed) == sorted(m.id for m in due)


def test_automation_off_sends_only_memory_reminders(
    db: Session, dispatched: Dispatched, emitted: list[tuple[str, dict[str, Any]]], listener: tuple[User, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    ana, _ = listener
    monkeypatch.setattr(on_this_day, "collect", lambda *a, **k: pytest.fail("On This Day ran"))
    set_prefs(db, ana, automated=False)
    for title, remind_on in (("Concert", DAY), ("Older", DAY - timedelta(days=3)), ("Later", DAY + timedelta(days=1)),
                             ("Too old", DAY - timedelta(days=30))):  # fmt: skip
        db.add(TimeMachineMemory(user_id=ana.id, title=title, tags=[], remind_on=remind_on))
    db.commit()
    result = run_daily(db, ana, dispatched)
    assert result == {"date": "2026-06-15", "reminders": {"sent": 2}}
    assert not tm_events(emitted)
    bodies = sorted(n.body for n in notes(db, ana))
    assert bodies == ["You asked to be reminded of a memory on 2026-06-12.",
                      "You asked to be reminded of a memory today."]  # fmt: skip
    assert all("Concert" not in n.title + n.body for n in notes(db, ana))  # no personal text
    assert run_daily(db, ana, dispatched)["reminders"] == {"sent": 0}  # once per reminder date


def test_the_daily_run_waits_while_an_import_is_applying(
    db: Session, dispatched: Dispatched, fakes: Fakes, listener: tuple[User, Any]
) -> None:
    ana, _ = listener
    src = make_source(db, ana)
    db.add(MigrationJob(source_id=src.id, owner_id=ana.id, kind="import", state="running", step="apply"))
    state = db.get(TimeMachineState, ana.id)
    assert state is not None
    state.last_daily_on = DAY
    db.commit()
    job = jobs.create(db, "daily", user_id=ana.id, job_key=f"daily:{ana.id}", origin="system",
                      params={"date": DAY.isoformat(), "previous": "2026-06-14"})  # fmt: skip
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert db.get(TimeMachineJob, job.id).result == {"deferred": "import"}  # type: ignore[union-attr]
    assert db.get(TimeMachineState, ana.id).last_daily_on == date(2026, 6, 14)  # type: ignore[union-attr]
    assert not fakes.collected


# --- the hourly tick ------------------------------------------------------------------------------------------------


def daily_jobs(db: Session) -> list[TimeMachineJob]:
    db.expire_all()
    return list(
        db.scalars(
            select(TimeMachineJob).where(TimeMachineJob.kind == "daily").order_by(TimeMachineJob.created_at)
        )
    )


def test_the_tick_queues_the_daily_run_at_the_notify_hour_outside_quiet_hours(
    db: Session, dispatched: Dispatched, listener: tuple[User, Any]
) -> None:
    ana, _ = listener
    zone = ZoneInfo(WEST)
    at = lambda hour, minute=0, day=15: datetime(2026, 6, day, hour, minute, tzinfo=zone).astimezone(UTC)  # noqa: E731
    assert jobs.tick(db, now=at(8, 59))["daily"] == 0  # before 09:00, the default notify hour
    assert jobs.tick(db, now=at(9))["daily"] == 1
    db.commit()
    [job] = daily_jobs(db)
    assert job.params == {"date": "2026-06-15", "previous": None} and job.origin == "system"
    assert db.get(TimeMachineState, ana.id).last_daily_on == DAY  # type: ignore[union-attr]
    assert jobs.tick(db, now=at(15))["daily"] == 0  # once a local day
    # the next day, while that run is still queued: not queued again, and tried again at the next tick
    assert jobs.tick(db, now=at(9, day=16))["daily"] == 0
    db.commit()
    assert db.get(TimeMachineState, ana.id).last_daily_on == DAY  # type: ignore[union-attr]
    assert set(run_jobs_inline(dispatched)) == {"completed"}  # the run, and what the real steps queued
    assert daily_jobs(db)[0].status == "completed"
    assert sorted(j.kind for j in db.scalars(select(TimeMachineJob))) == ["daily", "forgotten", "milestones",
                                                                          "missing"]  # fmt: skip
    # a notify hour inside the quiet hours: the run waits for their end
    set_prefs(db, ana, notify_hour=7, quiet_hours={"enabled": True, "start": "06:00", "end": "08:30"})
    assert jobs.tick(db, now=at(7, day=16))["daily"] == 0
    assert jobs.tick(db, now=at(8, 30, day=16))["daily"] == 1
    db.commit()
    assert daily_jobs(db)[-1].params == {"date": "2026-06-16", "previous": "2026-06-15"}


def test_the_tick_skips_people_without_automation_history_or_notifications(
    db: Session, dispatched: Dispatched
) -> None:
    noon = datetime(2026, 6, 15, 12, tzinfo=UTC)
    quiet = make_user(db, "quiet", tz="UTC")  # used Time Machine, no history, notifications off
    reminded = make_user(db, "reminded", tz="UTC")  # no history, notifications on: memory reminders
    paused = make_user(db, "paused", tz="UTC")  # Time Machine off
    for user in (quiet, reminded, paused):
        aggregates.ensure_state(db, user)
    set_prefs(db, reminded, notifications=True)
    set_prefs(db, paused, enabled=False, notifications=True)
    db.commit()
    assert jobs.tick(db, now=noon)["daily"] == 1
    db.commit()
    assert [j.user_id for j in daily_jobs(db)] == [reminded.id]
