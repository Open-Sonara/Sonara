"""Phase 43, IP: what was made from plays goes with them, in part or whole: what modules said about the person, and what
the library's numbers say anybody plays. The followers are registered in ``services/insights/privacy.py``."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import InsightsExtensionResult, InsightsJob, LibrarySnapshot, Track, User
from sonara.services import privacy as data_privacy
from sonara.services.insights import privacy, query, registry
from sonara.services.insights.library import snapshots, utilization
from sonara.services.insights.selection import Selection
from sonara.services.vault import deletions
from tests import insights_helpers as h
from tests import insights_library_helpers as lib
from tests.insights_automation_helpers import FakeInsightsModule, extension, install, module, turn_on
from tests.insights_helpers import Listen

__all__ = ["module"]

pytestmark = pytest.mark.integration
Queue = list[tuple[str, dict[str, Any]]]
Remove = Callable[[Session, User, Track], Any]

WAYS: dict[str, Remove] = {
    "everything": lambda db, user, track: data_privacy.delete_history(db, user),
    "since a moment": lambda db, user, track: data_privacy.delete_history(
        db, user, since=utcnow() - timedelta(days=2)
    ),
    "one song": lambda db, user, track: privacy.delete(db, user, Selection(tracks=(track.id,)), confirm=1),
}


def _hours_ago(hours: int) -> Any:
    return (utcnow() - timedelta(hours=hours)).replace(microsecond=0)


# --- what modules said ----------------------------------------------------------------------------------------------------


def _said(db: Session, user: User | None) -> int:
    db.expire_all()
    table = InsightsExtensionResult
    about = table.user_id == user.id if user is not None else table.user_id.is_(None)
    return len(db.scalars(select(table.id).where(about)).all())


@pytest.mark.parametrize("way", list(WAYS))
def test_what_a_module_said_goes_with_any_deletion(
    db: Session, module: FakeInsightsModule, dispatched: Queue, way: str
) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    song, other = h.song(db, "Alpha", artist="One"), h.song(db, "Beta", artist="Two")
    for person in (ana, ben):
        h.listen(db, person, Listen(song, _hours_ago(5)), Listen(other, _hours_ago(3)))
    install(db, extension("metric", "mood"))
    module.answers["mood"] = {"values": [{"day": utcnow().date().isoformat(), "value": 7}]}
    for person in (ana, ben):
        turn_on(db, person, "mood")
    h.run_jobs_inline(dispatched)
    assert (_said(db, ana), _said(db, ben)) == (1, 1)

    WAYS[way](db, ana, song)
    assert _said(db, ana) == 0  # in the same transaction, not by a job that comes later
    db.rollback()
    assert _said(db, ana) == 1

    WAYS[way](db, ana, song)
    db.commit()
    assert (_said(db, ana), _said(db, ben)) == (0, 1)


def test_a_preview_leaves_what_a_module_said(
    db: Session, module: FakeInsightsModule, dispatched: Queue
) -> None:
    ana, song = h.make_user(db, "ana"), h.song(db, "Alpha", artist="One")
    h.listen(db, ana, Listen(song, _hours_ago(5)))
    install(db, extension("metric", "mood"))
    module.answers["mood"] = {"values": [{"day": utcnow().date().isoformat(), "value": 7}]}
    turn_on(db, ana, "mood")
    h.run_jobs_inline(dispatched)
    assert privacy.preview(db, ana, Selection()).events == 1
    db.commit()
    assert _said(db, ana) == 1


def test_an_answer_on_its_way_while_a_song_is_deleted_is_not_kept(
    db: Session, module: FakeInsightsModule, dispatched: Queue
) -> None:
    ana, song = h.make_user(db, "ana"), h.song(db, "Alpha", artist="One")
    h.listen(db, ana, Listen(song, _hours_ago(5)))
    install(db, extension("metric", "mood"))
    today = utcnow().date().isoformat()

    def meanwhile(body: dict[str, Any]) -> dict[str, Any]:
        module.answers["mood"] = {"values": [{"day": today, "value": 2}]}
        WAYS["one song"](db, ana, song)
        db.commit()
        return {"values": [{"day": today, "value": 1}]}

    module.answers["mood"] = meanwhile
    turn_on(db, ana, "mood")
    h.run_jobs_inline(dispatched)
    db.expire_all()
    (row,) = db.scalars(select(InsightsExtensionResult).where(InsightsExtensionResult.user_id == ana.id))
    assert row.data is not None and row.data["values"] == {today: 2}  # asked again, about what is left


def test_a_deletion_repeated_after_a_restore_takes_it_too(
    db: Session, module: FakeInsightsModule, dispatched: Queue
) -> None:
    ana, song = h.make_user(db, "ana"), h.song(db, "Alpha", artist="One")
    h.listen(db, ana, Listen(song, _hours_ago(5)))
    started = utcnow() - timedelta(minutes=1)
    WAYS["one song"](db, ana, song)
    db.commit()
    install(db, extension("metric", "mood"))
    module.answers["mood"] = {"values": [{"day": utcnow().date().isoformat(), "value": 7}]}
    turn_on(db, ana, "mood")  # (as the backup had it)
    h.run_jobs_inline(dispatched)
    assert _said(db, ana) == 1
    deletions.reapply(db, since=started)
    db.commit()
    assert _said(db, ana) == 0


# --- what anybody plays ------------------------------------------------------------------------------------------------------


@pytest.fixture
def four(db: Session, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Ana, Ben and Cleo played "Alpha 1"; Dan played "Beta 1", "Beta 2" and "Gamma 1", which nobody else did."""
    lib.everything_on(monkeypatch)
    monkeypatch.setattr(utilization, "FEWEST", 5)
    library = h.small_library(db)
    people = {name: h.make_user(db, name) for name in ("ana", "ben", "cleo", "dan")}
    for name in ("ana", "ben", "cleo"):
        h.listen(db, people[name], Listen(library["Alpha 1"], _hours_ago(4)))
    h.listen(db, people["dan"], *(Listen(library[t], _hours_ago(n + 1))
                                  for n, t in enumerate(("Beta 1", "Beta 2", "Gamma 1"))))  # fmt: skip
    data_privacy.rebuild_track_statistics(db, people["dan"].id)
    for name in ("ana", "ben", "cleo"):
        data_privacy.rebuild_track_statistics(db, people[name].id)
    db.commit()
    return {"library": library, **people}


def _stored(db: Session) -> dict[str, Any] | None:
    db.expire_all()
    row = db.scalar(select(LibrarySnapshot).where(LibrarySnapshot.root_id.is_(None),
                                                  LibrarySnapshot.day == utcnow().date()))  # fmt: skip
    return (row.data or {}).get("utilization") if row is not None else None


def _counting(db: Session) -> bool:
    """Whether the library is being counted, or about to be."""
    waits = select(InsightsJob.id).where(
        InsightsJob.kind == "snapshot", InsightsJob.status.in_(registry.ACTIVE_JOB_STATUSES)
    )
    return db.scalar(waits.limit(1)) is not None


def _count(db: Session, dispatched: Queue) -> None:
    snapshots.start(db)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]


def test_what_anybody_plays_is_counted_again(db: Session, dispatched: Queue, four: dict[str, Any]) -> None:
    _count(db, dispatched)
    before = _stored(db)
    assert before is not None and before["people"] == 4
    data_privacy.delete_history(db, four["dan"])
    db.commit()
    assert set(h.run_jobs_inline(dispatched)) == {"completed"}  # nobody has to ask for it
    after = _stored(db)
    assert after is not None and after["people"] == 3
    assert after["tracks"]["played"] < before["tracks"]["played"]


def test_a_count_that_read_the_deleted_plays_begins_again(
    db: Session, dispatched: Queue, four: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    real, seen = snapshots.SECTIONS["utilization"], []

    def meanwhile(reader: Any, progress: Any) -> dict[str, Any]:
        found = real(reader, progress)
        seen.append(found["people"])
        if len(seen) == 1:  # deleted after it was read and before it is stored
            data_privacy.delete_history(db, four["dan"])
            db.commit()
        return found

    monkeypatch.setitem(snapshots.SECTIONS, "utilization", meanwhile)
    snapshots.start(db)
    db.commit()
    assert h.run_jobs_inline(dispatched)[-1] == "completed"
    stored = _stored(db)
    assert seen == [4, 3] and stored is not None and stored["people"] == 3
    assert len(db.scalars(select(InsightsJob).where(InsightsJob.kind == "snapshot")).all()) == 1


def test_a_part_counted_before_the_deletion_is_not_shown(
    db: Session, dispatched: Queue, four: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mia manages the library and doesn't see explicit songs: what anybody plays of the rest comes from a job of their
    own and stays in the cache for a week."""
    mia = h.make_user(db, "mia", role="library_manager", hide_explicit=True)
    _count(db, dispatched)
    monkeypatch.setattr(snapshots, "SMALL", 5)

    def read(name: str = "utilization") -> snapshots.Section:
        db.expire_all()
        return snapshots.read(query.context(db, mia), name)

    assert read().state == "counting"
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]
    before = read()
    assert before.live and before.data is not None and before.data["people"] == 4
    assert read("statistics").state == "ready"

    privacy.delete(db, four["dan"], Selection(tracks=(four["library"]["Beta 1"].id,)), confirm=1)
    db.rollback()
    assert read() == before  # nothing was deleted
    data_privacy.delete_history(db, four["dan"])
    db.commit()
    gone = read()
    assert (gone.state, gone.data, gone.counting) == ("counting", None, True)
    other = read("statistics")  # says nothing about anybody: shown until it is counted again
    assert other.state == "ready" and other.data is not None and other.data["tracks"] == 11
    db.commit()
    h.run_jobs_inline(dispatched)
    db.commit()
    read()  # the library's own count came after theirs: they are counted once more
    db.commit()
    h.run_jobs_inline(dispatched)
    after = read()
    assert after.state == "ready" and after.data is not None and after.data["people"] == 3


def test_while_insights_is_off_the_stored_numbers_go(
    db: Session, dispatched: Queue, four: dict[str, Any]
) -> None:
    _count(db, dispatched)
    h.set_settings(db, enabled=False)
    data_privacy.delete_history(db, four["dan"])
    db.commit()
    assert _stored(db) is None and not _counting(db)
    h.set_settings(db, enabled=True)
    assert snapshots._daily(db, utcnow()) == 1  # counted again as soon as it is on


def test_deleting_nothing_counts_nothing(db: Session, dispatched: Queue, four: dict[str, Any]) -> None:
    nobody = h.make_user(db, "eve")
    data_privacy.delete_history(db, nobody)
    db.commit()
    assert not _counting(db)
