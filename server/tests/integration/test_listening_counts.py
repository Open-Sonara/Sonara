"""Counting listening (Phase 43): whatever a person's history looks like, the raw events, the rollups and a plain
Python count written here from the definitions (decisions §3) give the same numbers.

Random histories hold what real ones do: time zones whose clocks change and half-hour zones, plays around midnight and
around the clock change, imports known to the minute or only to the day, plays without a duration, recordings that
aren't in the library, skips, plays that went on on another device, removed devices, excluded sources, recordings and
date ranges, and months whose rollups are out of date. Sessions: put together in Python, in SQL and stored.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import ListeningSession, TimeMachineDirty, TimeMachineExclusion, TimeMachineState
from sonara.services import imported_history
from sonara.services.timemachine import aggregates, history, keys, sessions
from sonara.services.timemachine.history import Only
from tests.listening_worlds import (
    FIRST,
    LAST,
    LENGTH,
    NOW,
    Counted,
    World,
    added_up,
    answers,
    expected,
    listed,
    same,
    split,
    world,
)
from tests.timemachine_helpers import (
    Play,
    forget_rollups,
    make_track,
    make_user,
    rebuild_now,
    run_jobs_inline,
    seed_events,
    set_prefs,
    set_settings,
)

pytestmark = pytest.mark.integration


def both(db: Session, w: World, want: dict[str, Any], only: Only | None = None, *, scope: Any = None) -> None:
    """Read from raw events, then from rollups."""
    read = scope or history.statistics_scope
    forget_rollups(db, w.user)
    same(answers(db, read(db, w.user, ensure=False, now=NOW), only), want, "raw events")
    rebuild_now(db, w.user, now=NOW)
    sc = read(db, w.user, ensure=False, now=NOW)
    assert sc.complete_through == date(2026, 5, 1) and not sc.dirty
    same(answers(db, sc, only), want, "rollups")


@pytest.mark.parametrize("seed", range(6))
def test_raw_events_rollups_and_a_plain_count_agree(db: Session, seed: int) -> None:
    w = world(db, seed)
    both(db, w, expected(w.events))
    # months that are out of date are read from raw events until they're counted again
    w.add(db, [w.draw() for _ in range(25)])
    for month in {e.day.replace(day=1) for e in w.events[-25:]}:
        db.merge(TimeMachineDirty(user_id=w.user.id, month=month))
    db.commit()
    sc = history.statistics_scope(db, w.user, ensure=False, now=NOW)
    assert sc.dirty and sc.complete_through is not None
    same(answers(db, sc), expected(w.events), "out of date")
    rebuild_now(db, w.user, now=NOW)
    sc = history.statistics_scope(db, w.user, ensure=False, now=NOW)
    assert not sc.dirty
    same(answers(db, sc), expected(w.events), "counted again")


@pytest.mark.parametrize("seed", range(6, 11))
def test_narrowed_reads_agree(db: Session, seed: int) -> None:
    w = world(db, seed, events=260)
    some = sorted({e.key for e in w.events})[::3]
    client = next(e.client for e in w.events if e.client.startswith("d:"))

    def lossless(e: Counted) -> bool:
        return e.play.context_type == "album" and e.quality in ("lossless", "lossy")

    def remote_mix(e: Counted) -> bool:
        return e.play.source_kind == "mix" and e.network == "remote" and e.key in some

    only, keep = [
        (Only(keys=some), lambda e: e.key in some),
        (Only(clients=[client, ""]), lambda e: e.client in (client, "")),
        (Only(contexts=["album"], qualities=["lossless", "lossy"]), lossless),
        (Only(source_kinds=["mix"], networks=["remote"], keys=some), remote_mix),
        (Only(keys=[]), lambda _e: False),
    ][seed - 6]
    both(db, w, expected([e for e in w.events if keep(e)]), only)


@pytest.mark.parametrize("seed", range(12, 16))
def test_preferences_and_exclusions_agree(db: Session, seed: int) -> None:
    """Imported history a person left out, and Time Machine's own exclusions (only in its scope)."""
    w = world(db, seed, events=260)
    spotify, _lastfm = w.sources
    imported = seed % 2 == 0
    imported_history.save(
        db, w.user, {"excluded_source_ids": [str(spotify.id)], "timemachine": imported, "statistics": True}
    )
    db.commit()
    counts = [e for e in w.events if e.source != str(spotify.id)]
    both(db, w, expected(counts))
    lost = keys.snapshot_key("Lost 1", "Nobody")
    db.add_all([
        TimeMachineExclusion(user_id=w.user.id, kind="track", ref_id=w.tracks[0].id),
        TimeMachineExclusion(user_id=w.user.id, kind="recording", ref_key=lost),
        TimeMachineExclusion(user_id=w.user.id, kind="range", range_start=date(2025, 10, 20),
                             range_end=date(2025, 12, 31)),
    ])  # fmt: skip
    db.commit()
    both(db, w, expected(counts))  # Statistics, Rewind and Insights don't have them
    gone = {f"t:{w.tracks[0].id}", lost}
    theirs = [e for e in counts if e.key not in gone and not date(2025, 10, 20) <= e.day <= date(2025, 12, 31)
              and (imported or e.source == "native")]  # fmt: skip
    both(db, w, expected(theirs), scope=history.scope)


def test_another_time_zone_is_read_from_raw_events(db: Session) -> None:
    w = world(db, 20, events=200)
    rebuild_now(db, w.user, now=NOW)
    sc = history.in_zone(history.statistics_scope(db, w.user, ensure=False, now=NOW), "Asia/Tokyo", now=NOW)
    for e in w.events:
        e.tz = "Asia/Tokyo"
    same(answers(db, sc), expected(w.events), "another zone")


# --- sessions -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(30, 34))
def test_sessions_are_the_same_stored_in_sql_and_in_python(db: Session, seed: int) -> None:
    w = world(db, seed, events=150)
    phones = [e.play.device_id for e in w.events if e.play.device_id][:6]
    evenings = []
    for _ in range(
        30
    ):  # evenings of plays one after another, some past midnight, on one device or two at once
        day = FIRST + timedelta(days=w.rng.randrange((LAST - FIRST).days))
        at = datetime(
            day.year, day.month, day.day, w.rng.randrange(19, 24), 5, tzinfo=ZoneInfo(w.tz)
        ).astimezone(UTC)
        for _ in range(w.rng.randrange(2, 14)):
            evenings.append(
                Play(at, w.rng.choice(w.tracks), played_ms=LENGTH, device_id=w.rng.choice(phones))
            )
            at += timedelta(milliseconds=LENGTH, minutes=w.rng.choice((0, 0, 1, 12, 29, 31, 50)))
    w.add(db, evenings)
    forget_rollups(db, w.user)

    def read(gap: int | None = None) -> list[tuple[Any, ...]]:
        sc = history.statistics_scope(db, w.user, ensure=False, now=NOW)
        found = history.sessions(db, sc, FIRST - timedelta(days=5), LAST, gap_min=gap, max_live_days=2000)
        assert found.complete
        if gap is None:  # added up without reading each: the same
            added = sessions.totals(db, sc, FIRST - timedelta(days=5), LAST, max_live_days=2000)
            assert added == added_up(found)
        return listed(found)

    for gap in (5, 30, 45):
        assert read(gap) == split(w.events, gap)  # in SQL, nothing stored
    sc = history.statistics_scope(db, w.user, ensure=False, now=NOW)
    together = sessions._sessionize(
        history.events(db, sc, NOW - timedelta(days=700), NOW), timedelta(minutes=30)
    )
    in_python = sessions.PeriodSessions([sessions._row(b, 30) for b in together], 30)
    assert listed(in_python) == split(w.events, 30)
    rebuild_now(db, w.user, now=NOW)
    kept = db.scalars(select(ListeningSession.day).where(ListeningSession.user_id == w.user.id)).all()
    assert kept and max(kept) < date(2026, 5, 1)
    assert read() == split(w.events, 30)
    # another gap: the sessions alone start over, and every answer is right meanwhile
    set_prefs(db, w.user, session_gap_min=45)
    state = db.get(TimeMachineState, w.user.id)
    assert state is not None
    version = state.data_version
    assert read() == split(w.events, 45)
    result = rebuild_now(db, w.user, now=NOW)
    assert result["months"] == 0 and result["sessions"] > 10 and result["data_version"] == version
    assert read() == split(w.events, 45)
    # plays around a month's edge change the sessions of the days around it
    edge = datetime(2025, 8, 31, 23, 50, tzinfo=ZoneInfo(w.tz)).astimezone(UTC)
    evening = [Play(edge + timedelta(minutes=4 * n), w.tracks[0], played_ms=LENGTH) for n in range(6)]
    for part in (evening[3:], evening[:3]):
        w.add(db, part)
        aggregates.invalidate(db, w.user.id, spans=[(edge, edge + timedelta(hours=1))])
        db.commit()
        assert read() == split(w.events, 45)
        rebuild_now(db, w.user, now=NOW)
        assert read() == split(w.events, 45)


def test_a_session_longer_than_is_shown_is_stored_as_it_is_read(db: Session) -> None:
    """Three days of music without a pause over the end of a month: the session stops at two days and says so. One that
    ends just before that doesn't, and neither do the plays of another device at the same time."""
    user, track = make_user(db, "tm-marathon"), make_track(db, "Endless")
    start = datetime(2025, 8, 30, 20, tzinfo=UTC)
    hour = timedelta(hours=1)

    def stream(client: str, hours: int) -> list[Play]:
        return [Play(start + n * hour, track, played_ms=3_500_000, client=client) for n in range(hours)]

    ids = seed_events(db, user, [*stream("web", 72), *stream("android", 48)])
    db.commit()

    def read() -> list[tuple[Any, ...]]:
        sc = history.statistics_scope(db, user, ensure=False, now=NOW)
        found = history.sessions(db, sc, date(2025, 8, 1), date(2025, 9, 30), max_live_days=2000)
        return sorted(
            (r.client_key, r.id, r.day, r.started_at, r.ended_at, r.events, r.truncated) for r in found.rows
        )

    until = start + 47 * hour + timedelta(milliseconds=3_500_000)
    want = [
        ("c:android", ids[72], date(2025, 8, 30), start, until, 48, False),
        ("c:web", ids[0], date(2025, 8, 30), start, until, 48, True),
    ]
    assert read() == want
    sc = history.statistics_scope(db, user, ensure=False, now=NOW)
    built = sessions._sessionize(history.events(db, sc, start, NOW), timedelta(minutes=30))
    assert sorted((r.client_key, r.events, r.truncated) for r in (sessions._row(b, 30) for b in built)) == [
        ("c:android", 48, False), ("c:web", 48, True)]  # fmt: skip
    rebuild_now(db, user, now=NOW)
    assert db.scalars(select(ListeningSession.truncated).where(ListeningSession.user_id == user.id)
                      .order_by(ListeningSession.client_key)).all() == [False, True]  # fmt: skip
    assert read() == want


def test_average_and_longest_session_and_what_isnt_split_yet(db: Session) -> None:
    w = world(db, 40, events=120)
    rebuild_now(db, w.user, now=NOW)
    sc = history.statistics_scope(db, w.user, ensure=False, now=NOW)
    first, last = date(2025, 3, 1), date(2025, 12, 31)
    found = history.sessions(db, sc, first, last)
    want = [s for s in split(w.events, 30) if first <= s[1] <= last]
    assert listed(found) == want
    lengths = [int((s[3] - s[2]).total_seconds() * 1000) for s in want]
    assert found.average_ms == round(sum(lengths) / len(lengths))
    assert found.longest is not None and found.longest.length_ms == max(lengths)
    client = next(s[5] for s in want if s[5].startswith("d:"))
    only = history.sessions(db, sc, first, last, clients=[client])
    assert listed(only) == [s for s in want if s[5] == client]
    # with another gap and little room to work, the older days are said to be missing instead of left out quietly
    other = history.sessions(db, sc, first, last, gap_min=60, max_live_days=31)
    assert not other.complete and other.missing == [(first, date(2025, 11, 30))]
    assert all(r.day >= date(2025, 12, 1) for r in other.rows)
    assert history.sessions(db, sc, last, first).rows == []
    assert sessions.totals(db, sc, first, last) == added_up(found)
    assert sessions.totals(db, sc, last, first) == sessions.SessionTotals()
    set_prefs(db, w.user, session_gap_min=60)  # not split anew yet
    sc = history.statistics_scope(db, w.user, ensure=False, now=NOW)
    short = sessions.totals(db, sc, first, last, max_live_days=31)
    assert short == added_up(other) and short.missing == [(first, date(2025, 11, 30))]
    # only the leading recordings of a lifetime are read for the first few: the same ones, in the same order
    for order in ("plays", "listened"):
        for named, started in ((True, False), (False, False), (False, True)):
            options: dict[str, Any] = {"order": order, "names": named, "played_only": not started}
            every = history.recordings(db, sc, FIRST, LAST, **options)
            assert len(every) > 6
            assert history.recordings(db, sc, FIRST, LAST, limit=0, **options) == []
            assert history.recordings(db, sc, FIRST, LAST, limit=4, offset=2, **options) == every[2:6]
            brief = history.recordings(
                db, sc, FIRST, LAST, limit=4, brief=True, **(options | {"names": False})
            )
            assert [(r.key, r.plays, r.listened_ms, r.skipped, r.first_at, r.last_at) for r in brief] == [
                (r.key, r.plays, r.listened_ms, r.skipped, r.first_at, r.last_at)
                for r in history.recordings(db, sc, FIRST, LAST, **(options | {"names": False}))[:4]]  # fmt: skip
            assert not any(r.wall_ms or r.covered_events or r.sources for r in brief)
    # days read already give the same totals
    assert history.totals(db, sc, first, last, read=history.days(db, sc, first, last)) == history.totals(
        db, sc, first, last)  # fmt: skip


# --- for everyone ---------------------------------------------------------------------------------------------------


def test_everyones_rollups_are_built_a_few_people_per_tick(
    db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    """After an update everyone's months are counted again, Time Machine on or off, and reads are right meanwhile."""
    from sonara.services.timemachine import jobs

    people = []
    for n in range(5):
        user = make_user(db, f"person{n}", tz="Europe/London")
        track = make_track(db, f"Song {n}")
        seed_events(db, user, [Play(datetime(2025, 3, d, 12, tzinfo=UTC), track) for d in range(1, 4)])
        people.append(user)
    make_user(db, "nobody")  # never played anything: no work
    set_settings(db, enabled=False)
    set_prefs(db, people[0], enabled=False)
    rebuild_now(db, people[4])
    old = db.get(TimeMachineState, people[4].id)
    assert old is not None
    old.algorithm_version = 1  # as an earlier version of Sonara left it
    db.commit()
    dispatched.clear()
    assert sorted(map(str, aggregates.needing_work(db))) == sorted(str(p.id) for p in people)
    assert aggregates.queue_due(db, full=2) == 2
    db.commit()
    assert aggregates.queue_due(db, full=2) == 2  # the ones waiting already aren't counted again
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"] * 4
    assert aggregates.queue_due(db) == 1
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert aggregates.needing_work(db) == []
    assert jobs.tick(db)["aggregate"] == 0
    for user in people:
        sc = history.statistics_scope(db, user, ensure=False)
        assert sc.day_rollup(date(2025, 3, 1))
        assert history.totals(db, sc, date(2025, 3, 1), date(2025, 3, 31)).plays == 3


def test_removing_a_device_keeps_its_plays_under_its_name(db: Session) -> None:
    """The rollups know devices by id; a removed one leaves its name on its plays, and they're counted again."""
    from sonara.models import Device
    from sonara.services import devices

    w = world(db, 41, events=80)
    rebuild_now(db, w.user, now=NOW)
    device = db.get(Device, next(e.play.device_id for e in w.events if e.play.device_id))
    assert device is not None
    key, span = f"d:{device.id}", (FIRST, LAST)

    def by_client() -> dict[str, int]:
        sc = history.statistics_scope(db, w.user, ensure=False, now=NOW)
        return {g.by[0]: g.plays for g in history.hours(db, sc, *span, by=("client_key",))}

    before = by_client()
    assert before[key] > 0
    devices.remove(db, device)
    db.commit()
    raw = by_client()
    assert key not in raw and sum(raw.values()) == sum(before.values())
    rebuild_now(db, w.user, now=NOW)
    assert by_client() == raw


def test_reading_never_waits_for_another_reader(db: Session) -> None:
    """The first read of somebody's history makes their state row and queues the count. Another read that comes before
    that is committed doesn't wait for it: it reads the raw events."""
    from sqlalchemy import text

    from sonara.db.session import session_scope
    from sonara.models import User

    user = make_user(db, "waits")
    seed_events(
        db, user, [Play(datetime(2025, 3, day, 12, tzinfo=UTC), make_track(db, "Wait")) for day in (1, 2)]
    )
    db.commit()
    history.statistics_scope(db, user)
    assert db.get(TimeMachineState, user.id) is not None  # (not committed)
    with session_scope() as other:
        other.execute(text("SET LOCAL lock_timeout = '2s'"))
        person = other.get(User, user.id)
        assert person is not None
        sc = history.statistics_scope(other, person)
        assert sc.complete_through is None and other.get(TimeMachineState, user.id) is None
        assert history.totals(other, sc, date(2025, 3, 1), date(2025, 3, 31)).plays == 2
    db.commit()
    rebuild_now(db, user)
    assert history.statistics_scope(db, user).day_rollup(date(2025, 3, 1))
