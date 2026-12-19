"""Phase 43, IP: whether the numbers are right (``services/insights/integrity.py``). What can be counted again is put right;
what looks wrong is listed and stays; how much is known about the plays."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import InsightsJob, ListeningEvent, TimeMachineMonth, User, UserTrackStatistics
from sonara.services import privacy as data_privacy
from sonara.services.insights import integrity
from sonara.services.timemachine import aggregates, sealing
from tests import insights_helpers as h
from tests.helpers import login
from tests.insights_helpers import Listen

pytestmark = pytest.mark.integration
Queue = list[tuple[str, dict[str, Any]]]
DAY = date(2025, 4, 10)


def _at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def _check(db: Session, user: User, dispatched: Queue) -> dict[str, dict[str, Any]]:
    integrity.validate(db, user)
    db.commit()
    assert h.run_jobs_inline(dispatched)[-1] == "completed"
    db.expire_all()
    return {r["key"]: r for r in integrity.results(db, user)}


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


def test_a_plain_history_is_fine(db: Session, ana: User, dispatched: Queue) -> None:
    song = h.song(db, "Alpha", duration_ms=200_000)
    h.listen(db, ana, *(Listen(song, _at(n), 190_000) for n in range(10)))
    data_privacy.rebuild_track_statistics(db, ana.id)
    db.commit()
    h.rebuild_now(db, ana)
    before = {r["key"]: r["state"] for r in integrity.results(db, ana)}
    assert set(before.values()) == {"unchecked"} and set(before) == set(integrity.CHECKS)
    found = _check(db, ana, dispatched)
    assert {r["state"] for r in found.values()} == {"good"}
    assert found["sums"]["text"] == "1 month was counted again and agrees with the plays."
    assert found["loose"]["text"] == "There was nothing to look at."


def test_somebody_without_a_history(db: Session, ana: User, dispatched: Queue) -> None:
    assert {r["state"] for r in _check(db, ana, dispatched).values()} == {"good"}
    known = integrity.coverage(db, ana)
    assert known["total"] == 0 and all(f["since"] is None for f in known["fields"])


def test_wrong_sums_are_counted_again(db: Session, ana: User, dispatched: Queue) -> None:
    song = h.song(db, "Alpha", duration_ms=200_000)
    h.listen(db, ana, Listen(song, _at(1), 190_000), Listen(song, _at(2), 190_000))
    data_privacy.rebuild_track_statistics(db, ana.id)
    db.commit()
    h.rebuild_now(db, ana)
    db.scalars(select(TimeMachineMonth)).one().plays = 9
    db.scalars(select(UserTrackStatistics)).one().play_count = 7
    db.commit()
    found = _check(db, ana, dispatched)
    assert (found["sums"]["state"], found["sums"]["details"]) == ("repaired", {"months": ["2025-04"]})
    assert found["statistics"]["state"] == "repaired"
    assert found["statistics"]["drill"] == {"any": [{"field": "track", "op": "eq", "value": str(song.id)}]}
    assert db.scalars(select(TimeMachineMonth)).one().plays == 2
    assert db.scalars(select(UserTrackStatistics)).one().play_count == 2
    assert _check(db, ana, dispatched)["sums"]["state"] == "good"


def test_what_looks_wrong_is_listed_and_stays(db: Session, ana: User, dispatched: Queue) -> None:
    """25 hours in a day, 61 plays in an hour, the same play from two sources, a play that ended before it began, one from
    the future, a part without its successor, and a player whose clock was an hour off."""
    long, short = h.song(db, "Long", duration_ms=3_600_000), h.song(db, "Short", duration_ms=30_000)
    spotify, other = h.make_source(db, ana, "Spotify"), h.make_source(db, ana, "Other")
    h.listen(db, ana, *(Listen(long, _at(n % 24, n % 2), 3_600_000) for n in range(25)))
    crowded = DAY + timedelta(days=3)
    h.listen(
        db, ana, *(Listen(short, _at(8, 0, crowded) + timedelta(seconds=58 * n), 30_000) for n in range(61))
    )
    twice = DAY + timedelta(days=5)
    h.imported(db, ana, spotify, short, _at(9, 0, twice), 30_000)
    h.imported(db, ana, other, short, _at(9, 1, twice), 30_000)
    h.imported(db, ana, other, short, _at(12, 0, twice), 30_000)
    h.listen(db, ana,
             Listen(short, _at(1, 0, twice), 30_000, more={"ended_at": _at(0, 30, twice)}),
             Listen(short, utcnow() + timedelta(days=3), 30_000),
             Listen(short, _at(3, 0, twice), 10_000, more={"continued_by": "nobody"}),
             Listen(short, _at(4, 0, twice), 30_000, more={"detail": {"skew_ms": -3_600_000}}),
             Listen(short, _at(5, 0, twice), 30_000, more={"detail": {"skew_ms": 200}}))  # fmt: skip
    count = db.scalar(select(func.count(ListeningEvent.id)))
    found = _check(db, ana, dispatched)
    assert found["long_days"]["details"] == {"days": [DAY.isoformat()]}
    assert found["long_days"]["drill"] == {"any": [{"field": "day", "op": "eq", "value": DAY.isoformat()}]}
    assert found["bursts"]["details"] == {"hours": [{"day": crowded.isoformat(), "hour": 8, "plays": 61}]}
    assert (found["twice"]["found"], found["twice"]["details"]) == (1, {"months": ["2025-04"]})
    assert found["impossible"]["details"] == {"why": {"in the future": 1, "ended before it began": 1}}
    assert (found["loose"]["looked_at"], found["loose"]["found"]) == (1, 1)
    clocks = found["clocks"]
    assert (clocks["looked_at"], clocks["found"], clocks["state"]) == (2, 1, "repaired")
    assert clocks["details"] == {"median_ms": 1_800_100, "most_ms": 3_600_000}
    assert all(found[k]["state"] == "found" for k in ("long_days", "bursts", "twice", "impossible", "loose"))
    assert db.scalar(select(func.count(ListeningEvent.id))) == count
    first = found["twice"]["found_at"]
    assert (
        _check(db, ana, dispatched)["twice"]["found_at"] == first
    )  # since when, not when it was looked at last


def test_how_much_is_known(db: Session, ana: User) -> None:
    """April: 2 plays in Sonara that say everything, 1 import known to the day without a length, of a song that isn't in
    the library. May: 1 play without a list."""
    song, spotify = h.song(db, "Alpha", duration_ms=200_000), h.make_source(db, ana, "Spotify")
    say = {"client": "web", "context_type": "album", "source_kind": "mix", "delivered": {"network": "local"}}
    h.listen(db, ana, Listen(song, _at(1), 190_000, more=say), Listen(song, _at(2), 190_000, more=say),
             Listen(None, DAY, None, source=spotify, title="Unknown", artist="Nobody"),
             Listen(song, _at(1, 0, date(2025, 5, 2)), 190_000, more={"client": "web"}))  # fmt: skip

    def fields() -> dict[str, tuple[int, int, date | None]]:
        return {f["key"]: (f["known"], f["total"], f["since"]) for f in integrity.coverage(db, ana)["fields"]}

    april = date(2025, 4, 1)
    expected = {"time": (3, 4, april), "duration": (3, 4, april), "matched": (3, 4, april), "device": (3, 4, april),
                "list": (2, 4, april), "source": (2, 4, april), "quality": (0, 4, None), "network": (2, 4, april)}  # fmt: skip
    assert fields() == expected  # from the plays
    h.rebuild_now(db, ana)
    assert fields() == expected  # from the sums
    assert sealing.seal(db, ana, april).status == "sealed"
    db.commit()
    assert fields() == expected  # and of summarized plays
    months = next(f["months"] for f in integrity.coverage(db, ana)["fields"] if f["key"] == "list")
    assert [(m["month"], m["known"], m["total"]) for m in months] == [(april, 2, 3), (date(2025, 5, 1), 0, 1)]


def test_recalculate_judges_again_and_leaves_sums_of_old_plays(
    db: Session, ana: User, dispatched: Queue
) -> None:
    song = h.song(db, "Alpha", duration_ms=200_000)
    h.listen(db, ana, Listen(song, _at(1), 40_000), Listen(song, _at(1, 0, date(2025, 5, 2)), 40_000))
    data_privacy.rebuild_track_statistics(db, ana.id)
    db.commit()
    h.rebuild_now(db, ana)
    sealing.seal(db, ana, date(2025, 4, 1))
    db.commit()
    h.set_settings(db, play_min_seconds=60)  # 40 seconds were a play, and aren't one any more
    job, _ = integrity.recount(db, ana)
    db.commit()
    assert h.run_jobs_inline(dispatched)[0] == "completed"
    db.expire_all()
    assert db.get_one(InsightsJob, job.id).result == {"events": 1, "changed": 1}
    aggregates.rebuild_now(db, ana)
    plays = dict(db.execute(select(TimeMachineMonth.month, TimeMachineMonth.plays)).all())
    assert plays == {date(2025, 4, 1): 1, date(2025, 5, 1): 0}


def test_everybody_is_checked_once_a_week(db: Session, ana: User, dispatched: Queue) -> None:
    ben = h.make_user(db, "ben")
    for person in (ana, ben):
        h.listen(db, person, Listen(h.song(db, f"S-{person.username}"), _at(1)))
        h.rebuild_now(db, person)
    h.set_preferences(db, ben, enabled=False)
    h.make_user(db, "nobody")
    now = utcnow()
    assert integrity._due(db, now) == 1  # Ben turned Insights off
    db.commit()
    h.run_jobs_inline(dispatched)
    assert integrity._due(db, now) == 0
    assert integrity._due(db, now + timedelta(days=8)) == 1


def test_the_routes_show_ones_own(
    client: TestClient, app: Any, db: Session, ana: User, dispatched: Queue
) -> None:
    ben = h.make_user(db, "ben")
    h.listen(db, ana, *(Listen(h.song(db, f"S{n}", duration_ms=200_000), _at(n)) for n in range(4)))
    url = "/api/v1/insights"
    mine, other = (login(TestClient(app), name, h.PASSWORD) for name in ("ana", "ben"))
    body = mine.get(f"{url}/data").json()
    assert body["coverage"]["total"] == 4 and body["checked_at"] is None and body["job"] is None
    assert body["kept"] == {"summarized_before": None, "details_before": None}
    assert other.get(f"{url}/data").json()["coverage"]["total"] == 0
    started = mine.post(f"{url}/validation")
    assert started.status_code == 202 and started.json()["job"]["kind"] == "validate"
    assert mine.get(f"{url}/validation").json()["job"]["id"] == started.json()["job"]["id"]
    assert h.run_jobs_inline(dispatched)[-1] == "completed"
    done = mine.get(f"{url}/validation").json()
    assert done["job"] is None and done["checked_at"] is not None
    assert {c["state"] for c in other.get(f"{url}/validation").json()["checks"]} == {"unchecked"}
    assert mine.post(f"{url}/recount").status_code == 202
    del ben


def test_many_plays(db: Session, ana: User, dispatched: Queue) -> None:
    db.execute(text("""INSERT INTO listening_events (id, user_id, client_event_id, started_at, played_ms, duration_ms, counted,
      title_snapshot, artist_snapshot) SELECT gen_random_uuid(), :u, 'm' || n, timestamptz '2020-01-01' + n * interval '40 minutes',
      180000, 200000, true, 'Song ' || n % 500, 'Artist' FROM generate_series(1, 50000) n"""), {"u": ana.id})  # fmt: skip
    db.commit()
    h.rebuild_now(db, ana)
    started = utcnow()
    assert _check(db, ana, dispatched)["bursts"]["state"] == "good"
    assert integrity.coverage(db, ana)["total"] == 50_000
    assert utcnow() - started < timedelta(seconds=30)


def test_one_of_something_is_said_as_one() -> None:
    for check in integrity.CHECKS.values():
        for found, looked_at in ((0, 0), (0, 1), (0, 1200), (1, 1200), (1200, 1200)):
            said = check.says(found, looked_at, found)
            assert "{" not in said and said.endswith("."), said
            assert not re.match(r"1 \w+s ", said) and "1 months" not in said, said
    assert integrity.CHECKS["bursts"].says(1, 40, 0) == "1 hour has more than 60 plays."
    assert integrity.CHECKS["bursts"].says(1200, 4000, 0) == "1,200 hours have more than 60 plays."
