"""Phase 43, IP: how long data is kept (``services/insights/retention.py``). Off by default; a preview says what would go;
the daily job takes exactly that, a person and a month at a time, and goes on where it was stopped."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Device,
    InsightsCheck,
    InsightsJob,
    ListeningEvent,
    StorageLocation,
    TimeMachineDay,
    TransferUsageRecord,
    User,
)
from sonara.services.insights import config, jobs, retention, tick
from sonara.services.settings import InsightsRetention
from sonara.services.timemachine import history, sealing
from tests import insights_helpers as h
from tests.helpers import complete_setup, login
from tests.insights_helpers import Listen

pytestmark = pytest.mark.integration
Queue = list[tuple[str, dict[str, Any]]]
TODAY = utcnow().date()
OLD = history.month_start(TODAY - timedelta(days=800))  # a month long before every limit used here


def _noon(day: date, hour: int = 12) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=UTC)


@pytest.fixture
def ana(db: Session) -> User:
    """Three plays in one old month (two on a kitchen player with two pauses each, one without any details), and two last
    week on the same player."""
    user = h.make_user(db, "ana")
    kitchen = h.make_device(db, user, "Kitchen")
    song = h.song(db, "Alpha", artist="One", duration_ms=200_000)
    details = {"pauses": 2, "seeks": 1, "skew_ms": 400, "crossfade_ms": 500}
    on = {"device_id": kitchen.id, "device_label": "Kitchen", "client": "web", "detail": details}
    recent = TODAY - timedelta(days=7)
    h.listen(db, user, Listen(song, _noon(OLD), 190_000, more=on), Listen(song, _noon(OLD, 14), 190_000, more=on),
             Listen(song, _noon(OLD + timedelta(days=1)), 190_000, more={"client": "web"}),
             Listen(song, _noon(recent), 190_000, more=on), Listen(song, _noon(recent, 14), 190_000, more=on))  # fmt: skip
    h.rebuild_now(db, user)
    return user


def _limits(db: Session, **days: int | None) -> None:
    h.set_settings(db, retention={**InsightsRetention().model_dump(), **days})


def _run(db: Session, dispatched: Queue) -> dict[str, Any]:
    job, _ = retention.start(db)
    db.commit()
    h.run_jobs_inline(dispatched)  # new plays may also have started other jobs, such as the achievements
    db.expire_all()
    ended = db.get_one(InsightsJob, job.id)
    assert ended.status == "completed", ended.error
    return dict(ended.result or {})


def _found(db: Session, key: str, **days: int | None) -> retention.Found:
    limits = InsightsRetention(**{**InsightsRetention().model_dump(), **days})
    return next(f for f in retention.preview(db, limits) if f.rule.key == key)


def _total(db: Session, user: User) -> tuple[int, int]:
    sc = history.statistics_scope(db, user, ensure=False)
    days = history.days(db, sc, OLD, TODAY)
    return sum(d.plays for d in days), sum(d.listened_ms for d in days)


# --- nothing by default ----------------------------------------------------------------------------------------------------


def test_nothing_goes_by_default(db: Session, ana: User, dispatched: Queue) -> None:
    assert retention._daily(db, utcnow()) == 0  # not even a job
    _run(db, dispatched)
    assert db.scalar(select(func.count(ListeningEvent.id))) == 5
    for key in retention.HERE:
        found = _found(db, key)
        assert (found.days, found.before, found.count, found.text) == (None, None, 0, "Kept for good.")


def test_every_limit_there_is_has_words_and_a_count(db: Session) -> None:
    assert set(retention.RULES) == set(InsightsRetention.model_fields) == set(retention._COUNTS)
    every = {"play_details": 30, "raw_plays": 400, "sessions": 90, "transfers": 30, "report_runs": 7}
    for found in retention.preview(db, InsightsRetention(**every)):
        assert found.before is not None and found.count in (0, None), found.rule.key


# --- single plays ------------------------------------------------------------------------------------------------------------


def test_old_plays_are_summarized(db: Session, ana: User, dispatched: Queue) -> None:
    before = _total(db, ana)
    assert before == (5, 5 * 190_000)
    said = _found(db, "raw_plays", raw_plays=500)
    assert (said.count, said.people) == (3, 1) and said.before == sealing.border(TODAY, 500)
    assert said.text.startswith(
        f"3 plays from before {said.before:%B %Y} would be summarized. These things no longer work"
    )
    assert "the list of single plays" in said.text and "Every number stays what it is." in said.text
    assert db.scalar(select(func.count(ListeningEvent.id))) == 5  # looking changes nothing

    _limits(db, raw_plays=500)
    assert retention._daily(db, utcnow()) == 1
    db.commit()
    assert set(h.run_jobs_inline(dispatched)) == {"completed"}
    db.expire_all()
    assert db.scalar(select(func.count(ListeningEvent.id))) == 2
    assert _total(db, ana) == before
    assert retention.mine(db, ana)["summarized_before"] == history.month_end(OLD) + timedelta(days=1)
    assert _found(db, "raw_plays", raw_plays=500).text.startswith("Nothing is from before")
    assert _run(db, dispatched).get("raw_plays_count", 0) == 0  # again: nothing left to do


def test_a_month_whose_sums_are_wrong_waits_a_day(db: Session, ana: User, dispatched: Queue) -> None:
    row = db.scalars(
        select(TimeMachineDay).where(TimeMachineDay.user_id == ana.id).order_by(TimeMachineDay.day)
    ).first()
    assert row is not None
    row.plays += 1
    db.commit()
    _limits(db, raw_plays=500)
    _run(db, dispatched)
    assert db.scalar(select(func.count(ListeningEvent.id))) == 5  # nothing was deleted
    check = db.scalars(select(InsightsCheck).where(InsightsCheck.user_id == ana.id)).one()
    assert (check.check_key, check.found, check.repaired) == ("sums", 1, 1)
    assert check.details["months"] == [OLD.isoformat()[:7]]
    _run(db, dispatched)  # the sums were counted again: now it goes
    assert db.scalar(select(func.count(ListeningEvent.id))) == 2


def test_somebody_whose_history_was_never_counted_waits(db: Session, dispatched: Queue) -> None:
    eve = h.make_user(db, "eve")
    h.listen(db, eve, Listen(h.song(db, "Beta"), _noon(OLD)))
    _limits(db, raw_plays=500)
    assert _run(db, dispatched).get("raw_plays_count", 0) == 0
    assert db.scalar(select(func.count(ListeningEvent.id))) == 1


def test_it_goes_on_where_it_was_stopped(db: Session, ana: User, dispatched: Queue, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    ben = h.make_user(db, "ben")
    h.listen(db, ben, Listen(h.song(db, "Beta"), _noon(OLD)))
    h.rebuild_now(db, ben)
    _limits(db, raw_plays=500)
    # Every checkpoint behind some work hands the job on; where a step begins nothing is done yet.
    monkeypatch.setattr(jobs, "RUN_BUDGET_S", -1.0)
    monkeypatch.setattr(jobs.JobContext, "step", lambda *_: None)
    retention.start(db)
    db.commit()
    statuses = h.run_jobs_inline(dispatched)
    assert "queued" in statuses and statuses[-1] == "completed"
    assert db.scalar(select(func.count(ListeningEvent.id))) == 2
    assert _total(db, ana)[0] == 5 and _total(db, ben)[0] == 1


# --- details --------------------------------------------------------------------------------------------------------------------


def test_devices_and_pauses_of_old_plays_go(db: Session, ana: User, dispatched: Queue) -> None:
    before = _total(db, ana)
    assert (
        _found(db, "play_details", play_details=90).count == 2
    )  # the third old play says nothing about itself
    _limits(db, play_details=90)
    assert _run(db, dispatched)["play_details_count"] == 2
    events = list(db.scalars(select(ListeningEvent).order_by(ListeningEvent.started_at)))
    assert [(e.device_id, e.device_label, e.client) for e in events[:3]] == [(None, None, "web")] * 3
    assert [e.detail for e in events[:3]] == [{"crossfade_ms": 500}, {"crossfade_ms": 500}, None]
    assert all(e.device_id is not None and (e.detail or {})["pauses"] == 2 for e in events[3:])
    h.rebuild_now(db, ana)
    assert _total(db, ana) == before
    sc = history.statistics_scope(db, ana, ensure=False)
    old = history.hours(db, sc, OLD, history.month_end(OLD), by=("client_key",))
    assert [(g.by[0], g.plays) for g in old] == [("c:web", 3)]
    assert _run(db, dispatched).get("play_details_count", 0) == 0


def test_summarized_plays_forget_their_devices_too(db: Session, ana: User, dispatched: Queue) -> None:
    assert sealing.seal(db, ana, OLD).status == "sealed"
    db.commit()
    _limits(db, play_details=90)
    _run(db, dispatched)
    sc = history.statistics_scope(db, ana, ensure=False)
    old = history.hours(db, sc, OLD, history.month_end(OLD), by=("client_key",))
    assert not [g for g in old if g.by[0].startswith(("d:", "l:"))] and sum(g.plays for g in old) == 3


# --- sessions and traffic ---------------------------------------------------------------------------------------------------------


def test_only_sessions_of_summarized_plays_go(db: Session, ana: User, dispatched: Queue) -> None:
    _limits(db, sessions=90)
    assert _run(db, dispatched)["sessions_count"] == 0  # they'd only be worked out again
    sealing.seal(db, ana, OLD)
    db.commit()
    count = _found(db, "sessions", sessions=90).count
    assert count and _run(db, dispatched)["sessions_count"] == count


def test_traffic_forgets_whose_it_was_and_keeps_its_sums(db: Session, ana: User, dispatched: Queue) -> None:
    device = db.scalars(select(Device)).one()
    old, new = TODAY - timedelta(days=100), TODAY - timedelta(days=3)
    ben = h.make_user(db, "ben")
    location = db.scalar(select(StorageLocation.id).limit(1))
    for day, user, dev, size in ((old, ana, device.id, 100), (old, ben, None, 50), (new, ana, device.id, 7)):
        db.add(TransferUsageRecord(day=day, location_id=location, user_id=user.id, device_id=dev, media_type="audio",
                                   traffic_class="interactive", delivery="local", network="local", exact_bytes=size,
                                   estimated_bytes=0, requests=1, presigns=0))  # fmt: skip
    db.commit()
    assert _found(db, "transfers", transfers=90).count == 2
    _limits(db, transfers=90)
    assert _run(db, dispatched)["transfers_count"] == 2
    rows = [(r.day, r.user_id, r.device_id, r.exact_bytes, r.requests)
            for r in db.scalars(select(TransferUsageRecord).order_by(TransferUsageRecord.day))]  # fmt: skip
    assert rows == [(old, None, None, 150, 2), (new, ana.id, device.id, 7, 1)]


# --- when it runs, and who may look ---------------------------------------------------------------------------------------------------


def test_it_also_runs_while_insights_is_off(db: Session, ana: User, dispatched: Queue) -> None:
    _limits(db, raw_plays=500)
    h.set_settings(db, enabled=False)
    assert "retention" in tick.steps() and tick._steps["retention"].always
    _run(db, dispatched)
    assert db.scalar(select(func.count(ListeningEvent.id))) == 2


def test_the_routes(client: TestClient, app: Any, db: Session, dispatched: Queue) -> None:
    admin = complete_setup(client)
    ana = h.make_user(db, "ana")
    h.listen(db, ana, *(Listen(h.song(db, f"S{n}"), _noon(OLD)) for n in range(3)))
    url = "/api/v1/insights/retention"
    api = login(TestClient(app), "ana", h.PASSWORD)
    body = api.get(url).json()
    assert body["may_change"] is False and body["mine"] == {"summarized_before": None, "details_before": None}
    assert {r["key"]: r["days"] for r in body["rules"]}["raw_plays"] is None
    for answer in (api.get(f"{url}/preview"), api.post(f"{url}/run")):
        assert answer.status_code == 403
    seen = admin.get(f"{url}/preview", params={"raw_plays": 500}).json()
    raw = next(i for i in seen["items"] if i["key"] == "raw_plays")
    assert (raw["days"], raw["count"], raw["people"]) == (500, 3, 1) and seen["last_run"] is None
    assert "ana" not in str(seen)
    assert admin.get(f"{url}/preview", params={"raw_plays": 30}).status_code == 422
    assert config.settings(db).retention.raw_plays is None  # looking saves nothing
    started = admin.post(f"{url}/run")
    assert started.status_code == 202 and started.json()["job"]["kind"] == "cleanup"
    assert set(h.run_jobs_inline(dispatched)) == {"completed"}
    assert admin.get(f"{url}/preview").json()["last_run"]["status"] == "completed"
    assert db.scalar(select(func.count(ListeningEvent.id))) == 3
