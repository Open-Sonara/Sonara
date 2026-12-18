"""Counting the library once a day (``services/insights/library/snapshots.py``): the job, what a page gets from it, the
score's history, and the word about a drop."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, QueryTooHeavy
from sonara.core.timeutil import utcnow
from sonara.models import InsightsJob, LibrarySnapshot, User
from sonara.services.insights import jobs, query, tick
from sonara.services.insights.library import health, snapshots
from sonara.services.insights.library.snapshots import SECTIONS, Section
from sonara.services.library import snapshots as days
from tests import insights_helpers as h
from tests import insights_library_helpers as lib

pytestmark = pytest.mark.integration
Dispatched = list[tuple[str, dict[str, Any]]]


@pytest.fixture(autouse=True)
def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    lib.everything_on(monkeypatch)


def _count(db: Session, dispatched: Dispatched) -> dict[str, Any]:
    """Counts the library now; what today's row has afterwards."""
    snapshots.start(db)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    return _today(db)


def _today(db: Session) -> dict[str, Any]:
    row = db.scalar(select(LibrarySnapshot).where(LibrarySnapshot.root_id.is_(None),
                                                  LibrarySnapshot.day == utcnow().date()))  # fmt: skip
    return dict(row.data) if row is not None else {}


def _before(
    db: Session, day: date, score: float | None, *, version: int = health.VERSION, off: str = ""
) -> None:
    """A day's stored health with this score."""
    parts = [{"key": c.key, "weight": c.weight, "counted": c.key != off, "of": 1, "settled": 1}
             for c in health.PARTS]  # fmt: skip
    found = {
        "version": version,
        "score": score,
        "tracks": 10,
        "complete": 5,
        "parts": parts,
        "checks": {},
        "at": "x",
    }
    days.store(db, {"health": found}, day=day)
    db.commit()


def _read(db: Session, user: User, name: str = "health", **more: Any) -> Section:
    return snapshots.read(query.context(db, user), name, **more)


# --- the job ----------------------------------------------------------------------------------------------------------


def test_the_job_stores_every_section_beside_what_is_there(db: Session, dispatched: Dispatched) -> None:
    h.small_library(db)
    days.take(db)  # the server's own numbers of the day
    db.commit()
    stored = _count(db, dispatched)
    assert set(stored) == {"totals", "files", *SECTIONS}
    assert stored["statistics"]["tracks"] == 12 and stored["health"]["tracks"] == 12
    assert stored["utilization"]["enough"] is False and all("at" in stored[name] for name in SECTIONS)
    job = db.scalars(select(InsightsJob)).one()
    assert job.kind == "snapshot" and job.user_id is None and job.permission == "library.manage"


def test_a_run_that_was_cut_off_goes_on_where_it_stopped(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    h.small_library(db)
    ran: list[str] = []

    def counting(name: str, fail: bool) -> Any:
        real = SECTIONS[name]

        def count(reader: Any, progress: Any) -> dict[str, Any]:
            ran.append(name)
            if fail and ran.count(name) == 1:
                raise RuntimeError("the power went out")
            return real(reader, progress)

        return count

    for name in list(SECTIONS):
        monkeypatch.setitem(SECTIONS, name, counting(name, name == "quality"))
    job, _ = snapshots.start(db)
    db.commit()
    jobs.run(job.id, worker_id="one")
    db.expire_all()
    assert set(_today(db)) == {"statistics", "health"}
    again = db.get(InsightsJob, job.id)
    assert again is not None and again.progress["done"] == ["statistics", "health"]
    again.status = "queued"  # what the tick does with a job whose worker is gone
    db.commit()
    jobs.run(job.id, worker_id="two")
    assert ran == ["statistics", "health", "quality", "quality", "utilization"]
    assert set(_today(db)) == set(SECTIONS)


def test_what_anybody_plays_is_kept_for_a_day_only(db: Session, dispatched: Dispatched) -> None:
    yesterday = utcnow().date() - timedelta(days=1)
    days.store(db, {"utilization": {"enough": True, "people": 3}, "totals": {"tracks": 7}}, day=yesterday)
    db.commit()
    assert "utilization" in _count(db, dispatched)
    assert [row.data for row in days.history(db, yesterday, yesterday)] == [{"totals": {"tracks": 7}}]


def test_once_a_day(db: Session, dispatched: Dispatched) -> None:
    now = utcnow()
    assert snapshots._daily(db, now) == 1
    db.commit()
    assert snapshots._daily(db, now) == 0  # it is already on its way
    assert h.run_jobs_inline(dispatched) == ["completed"]
    assert snapshots._daily(db, now) == 0
    assert snapshots._daily(db, now + timedelta(days=1)) == 1
    assert "library.snapshot" in tick.steps()


def test_checking_again_while_it_is_counted_is_the_same_job(db: Session) -> None:
    first, new = snapshots.start(db)
    second, again = snapshots.start(db, origin="user")
    assert new and not again and first.id == second.id


# --- a drop -----------------------------------------------------------------------------------------------------------


def test_a_drop_is_told_once_a_day(db: Session, dispatched: Dispatched) -> None:
    h.small_library(db)  # 46.2 of 100, worked out in test_insights_library_numbers.py
    _before(db, utcnow().date() - timedelta(days=3), 80.0)
    with h.recorded_signals() as told:
        score = _count(db, dispatched)["health"]["score"]
        _count(db, dispatched)
    (drop,) = told.of("completeness_dropped")
    assert (drop.check, drop.before, drop.after, drop.missing) == ("completeness", 80.0, score, 12)


@pytest.mark.parametrize(
    "why", ["small", "off", "another version", "another part", "no score before", "first day", "better"]
)
def test_what_isnt_a_drop(db: Session, dispatched: Dispatched, why: str) -> None:
    h.small_library(db)
    yesterday = utcnow().date() - timedelta(days=1)
    if why == "small":
        _before(db, yesterday, 50.0)
    elif why == "off":
        h.set_settings(db, completeness_drop_points=0)
        _before(db, yesterday, 90.0)
    elif why == "another version":
        _before(db, yesterday, 90.0, version=health.VERSION + 1)
    elif why == "another part":
        _before(db, yesterday, 90.0, off="lyrics")
    elif why == "no score before":
        _before(db, yesterday, None)
    elif why == "better":
        _before(db, yesterday, 20.0)
    with h.recorded_signals() as told:
        _count(db, dispatched)
    assert told.of("completeness_dropped") == []


def test_the_scores_history(db: Session) -> None:
    today = utcnow().date()
    for n, score in ((40, 10.0), (2, 70.5), (1, None)):
        _before(db, today - timedelta(days=n), score, off="lyrics" if n == 2 else "")
    days.store(db, {"totals": {}}, day=today)  # a day without a score isn't one with 0
    db.commit()
    found = snapshots.history(db, today - timedelta(days=30), today)
    assert [(d["day"], d["score"], d["tracks"]) for d in found] == [
        (today - timedelta(days=2), 70.5, 10), (today - timedelta(days=1), None, 10)]  # fmt: skip
    assert found[0]["alike"] != found[1]["alike"]


# --- what a page gets -------------------------------------------------------------------------------------------------


def test_pages_get_what_was_stored(db: Session, dispatched: Dispatched) -> None:
    ana = h.make_user(db, "ana")
    h.small_library(db)
    stored = _count(db, dispatched)
    h.song(db, "New since")
    found = _read(db, ana)
    assert found.state == "ready" and not found.live and not found.counting
    assert (
        found.data is not None and found.data["tracks"] == 12 and found.computed_at == stored["health"]["at"]
    )
    _count(db, dispatched)
    fresh = _read(db, ana)
    assert fresh.data is not None and fresh.data["tracks"] == 13


def test_somebody_with_restrictions_gets_their_own_count(db: Session, dispatched: Dispatched) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    h.small_library(db)
    _count(db, dispatched)
    found = _read(db, kid, "statistics")
    assert found.live and found.data is not None and found.data["tracks"] == 11
    h.song(db, "New since")
    assert _read(db, kid, "statistics") == found  # kept for a while
    _count(db, dispatched)
    again = _read(db, kid, "statistics")
    assert again.data is not None and again.data["tracks"] == 12


def test_a_small_library_is_counted_at_once_a_large_one_by_the_job(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    ana = h.make_user(db, "ana")
    h.small_library(db)
    found = _read(db, ana, "quality")
    assert found.state == "ready" and found.data is not None and not found.live
    assert db.scalar(select(func.count(InsightsJob.id))) == 0 and _today(db) == {}
    monkeypatch.setattr(snapshots, "SMALL", 5)
    large = _read(db, ana, "health")
    assert large == Section("counting", counting=True)
    db.commit()
    waiting = _read(db, ana, "health")
    assert waiting.counting and db.scalar(select(func.count(InsightsJob.id))) == 1
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert _read(db, ana, "health").state == "ready"


def test_a_large_part_is_counted_by_a_job_of_its_own(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody waits for it, and once it is counted there is always something to show."""
    ana, kid = h.make_user(db, "ana"), h.make_user(db, "kid", role="restricted", hide_explicit=True)
    h.small_library(db)
    _count(db, dispatched)
    monkeypatch.setattr(snapshots, "SMALL", 5)
    first = _read(db, kid, "statistics")
    assert (first.state, first.counting, first.live, first.data) == ("counting", True, True, None)
    db.commit()
    assert _read(db, kid, "health").counting
    job = db.scalars(
        select(InsightsJob).where(InsightsJob.user_id == kid.id)
    ).one()  # one for all the sections
    assert jobs.visible(db, kid, job.id) is job
    with pytest.raises(NotFound):
        jobs.visible(db, ana, job.id)
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    for name in ("statistics", "health", "quality"):
        found = _read(db, kid, name)
        assert found.state == "ready" and found.live and not found.counting
        assert found.data is not None and found.data.get("tracks", 11) == 11, name
    assert _read(db, kid, inside=True).data is not None
    h.song(db, "New since")
    _count(db, dispatched)  # the library was counted: theirs is counted again, and shown as it was until then
    old = _read(db, kid, "statistics")
    assert old.state == "ready" and old.counting and old.data is not None and old.data["tracks"] == 11
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    new = _read(db, kid, "statistics")
    assert not new.counting and new.data is not None and new.data["tracks"] == 12


def test_a_part_counted_under_other_restrictions_isnt_shown(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    h.small_library(db)
    monkeypatch.setattr(snapshots, "SMALL", 5)
    _read(db, kid, "statistics")
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert _read(db, kid, "statistics").state == "ready"
    kid.restrictions = {"hide_explicit": True, "library_root_ids": [str(uuid.uuid4())]}
    db.commit()
    now = _read(db, kid, "statistics")  # a small part: counted at once
    assert now.state == "ready" and now.data is not None and now.data["tracks"] == 0


def test_a_dataset_starts_nothing(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    ana = h.make_user(db, "ana")
    h.small_library(db)
    monkeypatch.setattr(snapshots, "SMALL", 5)
    assert _read(db, ana, inside=True).state == "counting"
    assert db.scalar(select(func.count(InsightsJob.id))) == 0


def test_a_part_that_takes_too_long_says_so(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    h.small_library(db)

    tried: list[int] = []

    def slow(*_: Any) -> dict[str, Any]:
        tried.append(1)
        raise QueryTooHeavy("too much")

    monkeypatch.setitem(SECTIONS, "health", slow)
    for _ in range(2):
        found = _read(db, kid)
        assert found.state == "too_large" and found.data is None and found.live
    assert len(tried) == 1  # not again with the next page


def test_another_version_is_counted_again(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """After an update that calculates the score in another way the old one isn't shown as today's."""
    ana = h.make_user(db, "ana")
    h.small_library(db)
    _before(db, utcnow().date(), 99.0, version=health.VERSION + 1)
    found = _read(db, ana)
    assert found.data is not None and found.data["score"] != 99.0


def test_many_tracks_are_counted_by_the_database(db: Session, dispatched: Dispatched) -> None:
    lib.many_tracks(db, 5_000)
    with lib.questions(db) as asked:
        stored = _count(db, dispatched)
    assert len(asked) < 220, len(asked)
    assert stored["statistics"]["tracks"] == 5_000 and stored["statistics"]["artists"] == 100
    assert stored["health"]["checks"]["date"] == 1_250 and stored["health"]["checks"]["same_number"] == 0
    assert stored["quality"]["files"]["count"] == 5_000
    codecs = {row["id"]: row["count"] for row in stored["quality"]["files"]["by"]["codec"]}
    assert codecs == {"mp3": 2_500, "flac": 2_500}
