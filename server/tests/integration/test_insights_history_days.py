"""Phase 43: the dataset ``history_days`` against plays counted by hand: time zones, weeks, imports, first day, items."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import User
from sonara.services.insights.query.schema import ItemsRequest
from tests import insights_helpers as h
from tests.insights_helpers import NOW, Listen, ask, rows, totals

D = date(2026, 3, 10)  # a Tuesday


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana", tz="Europe/Berlin")


def test_the_overview_question(db: Session, ana: User) -> None:
    track = h.make_track(db, "Alpha", duration_ms=200_000)
    noon = datetime(2026, 3, 10, 12)
    h.listen(
        db, ana,
        Listen(track, noon, 200_000), Listen(track, noon + timedelta(minutes=5), 60_000),
        Listen(track, noon + timedelta(minutes=9), 5_000),  # skipped
        Listen(track, noon + timedelta(days=2), 100_000),
    )  # fmt: skip
    asked = ("listened_ms", "plays", "starts", "completed", "skips", "active_days")
    found = ask(db, ana, asked)
    assert totals(found) == {
        "listened_ms": 365_000,
        "plays": 3,
        "starts": 4,
        "completed": 1,
        "skips": 1,
        "active_days": 2,
    }
    per_day = ask(
        db,
        ana,
        ("plays", "average_per_active_day"),
        ("day",),
        period=(D - timedelta(days=5), D + timedelta(days=3)),
    )
    assert rows(per_day, "plays") == {"2026-03-10": 2, "2026-03-11": 0, "2026-03-12": 1, "2026-03-13": 0}
    assert rows(per_day, "average_per_active_day")["2026-03-11"] is None
    assert [w["code"] for w in per_day["warnings"]] == ["before_history", "too_little_data"]


def test_the_same_from_rollups_and_from_the_plays(db: Session, ana: User) -> None:
    track = h.days(db, ana, {D - timedelta(days=n * 3): 1 + n % 4 for n in range(60)})
    h.imported(db, ana, h.make_source(db, ana), track, datetime(2026, 1, 5, 20, 0))
    question = {
        "metrics": ("plays", "listened_ms", "active_days"),
        "dimensions": ("month",),
        "period": "last_365",
    }
    raw = ask(db, ana, **question)
    h.rebuild_now(db, ana, now=NOW)
    rolled = ask(db, ana, **question)
    assert rows(raw, "plays") == rows(rolled, "plays") and totals(raw) == totals(rolled)
    assert rows(raw, "active_days") == rows(rolled, "active_days")


def test_days_are_the_persons_days(db: Session, ana: User) -> None:
    track = h.make_track(db, "Late")
    late = datetime(2026, 3, 10, 23, 30, tzinfo=UTC)  # 00:30 on the 11th in Berlin
    h.listen(db, ana, Listen(track, late))
    period = (D, D + timedelta(days=1))
    assert rows(ask(db, ana, dimensions=("day",), period=period), "plays") == {"2026-03-11": 1}
    h.set_timezone(db, ana, "America/New_York")
    assert rows(ask(db, ana, dimensions=("day",), period=period), "plays") == {
        "2026-03-10": 1,
        "2026-03-11": 0,
    }


def test_a_day_of_23_hours_is_one_day(db: Session, ana: User) -> None:
    track = h.make_track(db, "Spring")
    sunday = date(2026, 3, 29)  # Berlin: from 02:00 to 03:00
    h.listen(db, ana, Listen(track, datetime(2026, 3, 29, 0, 30)), Listen(track, datetime(2026, 3, 29, 23, 30)),
             Listen(track, datetime(2026, 3, 30, 0, 10)))  # fmt: skip
    found = ask(db, ana, dimensions=("day",), period=(sunday, sunday + timedelta(days=1)),
                now=datetime(2026, 3, 31, 12, tzinfo=UTC))  # fmt: skip
    assert rows(found, "plays") == {"2026-03-29": 2, "2026-03-30": 1}


def test_weeks_and_weekdays(db: Session, ana: User) -> None:
    h.days(db, ana, {date(2026, 3, 8): 2, date(2026, 3, 9): 3})  # a Sunday and a Monday
    period = (date(2026, 3, 2), date(2026, 3, 15))
    assert rows(ask(db, ana, dimensions=("week",), period=period), "plays") == {
        "2026-03-02": 2,
        "2026-03-09": 3,
    }
    by_weekday = rows(ask(db, ana, dimensions=("weekday",), period=period), "plays")
    assert next(iter(by_weekday.items())) == ("1", 3) and by_weekday["7"] == 2 and len(by_weekday) == 7


def test_imports_whose_length_is_unknown(db: Session, ana: User) -> None:
    source = h.make_source(db, ana)
    track = h.days(db, ana, {D: 1}, ms=120_000)
    h.imported(db, ana, source, track, D)  # only the day is known, no length
    found = ask(db, ana, ("plays", "listened_ms", "active_days"), ("origin",))
    assert rows(found, "plays") == {"sonara": 1, "imported": 1}
    assert rows(found, "listened_ms") == {"sonara": 120_000, "imported": 0}
    assert totals(found)["active_days"] == 1  # one day, though both rows count it
    assert found["coverage"] == [
        {"key": "listened_ms", "known": 1, "total": 2, "of": "starts", "since": None}
    ]
    assert found["basis"] == "incomplete"


def test_before_anything_was_recorded_nothing_is_claimed(db: Session, ana: User) -> None:
    h.days(db, ana, {D: 25})
    found = ask(db, ana, period=(date(2026, 1, 1), date(2026, 1, 31)))
    assert totals(found) == {"plays": None} and [w["code"] for w in found["warnings"]] == ["before_history"]
    compared = ask(db, ana, period="month", compare="previous")
    assert compared["totals"]["plays"] == {
        "value": 25,
        "previous": None,
        "change": None,
        "percent": None,
        "new": False,
    }
    assert "comparison_before_history" in [w["code"] for w in compared["warnings"]]
    assert not compared["comparison"]["enough_data"]


def test_the_tracks_behind_a_day(db: Session, ana: User) -> None:
    a, b = h.make_track(db, "Often", artist="Alpha"), h.make_track(db, "Once", artist="Beta")
    h.days(db, ana, {D: 3}, track=a)
    h.days(db, ana, {D: 1, D + timedelta(days=1): 9}, track=b)
    day = {"field": "day", "op": "eq", "value": D.isoformat()}
    request = ItemsRequest(dataset="history_days", filters=day, limit=1)
    first = h.tracks_behind(db, ana, request)
    assert [(i["title"], i["artist"], i["values"]["plays"]) for i in first["items"]] == [
        ("Often", "Alpha", 3)
    ]
    assert first["total"] == 2 and first["next_offset"] == 1 and first["items"][0]["track_id"] == str(a.id)
    second = h.tracks_behind(db, ana, request.model_copy(update={"offset": 1}))
    assert [i["title"] for i in second["items"]] == ["Once"] and second["next_offset"] is None
    by_origin = ItemsRequest(
        dataset="history_days", filters={"field": "origin", "op": "eq", "value": "sonara"}
    )
    with pytest.raises(ValidationFailed):
        h.tracks_behind(db, ana, by_origin)
