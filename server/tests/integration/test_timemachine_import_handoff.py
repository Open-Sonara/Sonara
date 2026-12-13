"""Sonara Time Machine and Sonara Migration (Phase 41, builder BA; TD1, TD2, TX7): an import of listening history
ends with one ``timemachine.history_import_completed`` per person whose history changed, with counts, emitted from
the engine's finalize step outside the import's context; the rollup rebuild is queued once; nothing else from Time
Machine (no per-item events, before or after the rebuild). Runs a real import through the Migration engine with the
Migration history tests' feed."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.models import MigrationJob
from sonara.services.timemachine import aggregates as timemachine_aggregates
from sonara.services.timemachine import imports
from tests.integration.test_migrate_history import (  # noqa: F401  (fixtures used by name)
    counts,
    emitted,
    feed,
    history_plan,
    lib,
    listen,
    native,
    plan_for,
    run,
    source,
)
from tests.timemachine_helpers import run_jobs_inline, set_prefs, set_settings, set_timezone

pytestmark = pytest.mark.integration
Dispatched = list[tuple[str, dict[str, Any]]]


def tm_events(seen: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    return [(name, payload) for name, payload in seen if name.startswith("timemachine.")]


def test_an_import_ends_with_one_summary_event_and_one_rebuild(
    lib: dict[str, Any], db: Session, feed: dict[str, Any], dispatched: Dispatched,  # noqa: F811
    emitted: list[tuple[str, dict[str, Any]]],  # noqa: F811
) -> None:  # fmt: skip
    user, teardrop = lib["user"], lib["tracks"]["Teardrop"]
    set_timezone(db, user, "America/Los_Angeles")
    native(db, user.id, teardrop, datetime(2025, 1, 10, 12, tzinfo=UTC))
    db.commit()
    timemachine_aggregates.rebuild_now(db, user)  # the person used Time Machine before
    dispatched.clear()
    june = datetime(2025, 6, 30, tzinfo=UTC)
    feed["diary"] = [
        listen("Teardrop", datetime(2025, 3, 10, 3, tzinfo=UTC)),  # 9 March in Los Angeles
        listen("Roads", datetime(2025, 7, 1, 12, tzinfo=UTC)),
        listen("Waterloo", datetime(2019, 2, 3, tzinfo=UTC), precision="day"),  # keeps its date
        counts("Dancing Queen", 40, june),
    ]  # fmt: skip
    src = source(db, user, "history_feed", "diary", name="Diary")
    db.commit()
    plan = plan_for(db, user, src, {"history": {"enabled": True}, "play_counts": {"enabled": True}})
    job = run(db, user, plan)
    events = tm_events(emitted)
    assert events == [("timemachine.history_import_completed", {
        "job_id": str(job.id), "source_ids": [str(src.id)], "events": 3, "aggregates": 1,
        "first_day": "2019-02-03", "last_day": "2025-07-01"})]  # fmt: skip
    # one rollup rebuild for the import, however many batches it had
    assert sum(1 for name, _ in dispatched if name == "timemachine.job") == 1
    assert run_jobs_inline(dispatched) == ["completed"]
    assert tm_events(emitted) == events  # the rebuild after an import emits nothing per item


def test_people_without_new_history_hear_nothing(
    lib: dict[str, Any], db: Session, feed: dict[str, Any], dispatched: Dispatched,  # noqa: F811
    emitted: list[tuple[str, dict[str, Any]]],  # noqa: F811
) -> None:  # fmt: skip
    user = lib["user"]
    src = source(db, user, "history_feed", "empty", name="Empty")
    job = MigrationJob(source_id=src.id, owner_id=user.id, kind="import", state="completed")
    db.add(job)
    db.commit()
    assert imports.import_completed(db, job) == 0
    assert not tm_events(emitted)


def test_nothing_is_announced_while_time_machine_is_off(
    lib: dict[str, Any], db: Session, feed: dict[str, Any], dispatched: Dispatched,  # noqa: F811
    emitted: list[tuple[str, dict[str, Any]]],  # noqa: F811
) -> None:  # fmt: skip
    user = lib["user"]
    feed["off"] = [listen("Roads", datetime(2025, 7, 1, 12, tzinfo=UTC))]
    set_prefs(db, user, enabled=False)
    src = source(db, user, "history_feed", "off", name="Off")
    db.commit()
    run(db, user, history_plan(db, user, src))
    assert not tm_events(emitted)
    set_prefs(db, user, enabled=True)
    set_settings(db, enabled=False)
    feed["off2"] = [listen("Roads", datetime(2025, 7, 2, 12, tzinfo=UTC))]
    src2 = source(db, user, "history_feed", "off2", name="Off 2")
    db.commit()
    run(db, user, history_plan(db, user, src2))
    assert not tm_events(emitted)
    set_settings(db, enabled=True)


def test_the_summary_counts_a_job_by_its_own_rows(
    lib: dict[str, Any], db: Session, feed: dict[str, Any], dispatched: Dispatched,  # noqa: F811
) -> None:  # fmt: skip
    user = lib["user"]
    feed["mine"] = [listen("Teardrop", datetime(2024, 12, 31, 23, 30, tzinfo=UTC))]
    src = source(db, user, "history_feed", "mine", name="Mine")
    db.commit()
    job = run(db, user, history_plan(db, user, src))
    set_timezone(db, user, "Pacific/Auckland")  # the local day follows the person's zone
    assert imports.summary(db, job) == {user.id: {"events": 1, "aggregates": 0, "first_day": date(2025, 1, 1),
                                                  "last_day": date(2025, 1, 1)}}  # fmt: skip
