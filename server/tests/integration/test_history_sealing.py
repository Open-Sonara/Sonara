"""Phase 43, IP: summarizing old plays (``services/timemachine/sealing.py``). Random histories and a plain Python count of
them (``tests/listening_worlds.py``): every number the readers give is the same before and after the single plays are gone,
apart from what needs single plays, which ``docs/API.md`` names. And small histories counted by hand."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from sonara.models import (
    ListeningEvent,
    ListeningSession,
    TimeMachineExclusion,
    TimeMachineMonth,
    TimeMachineState,
    User,
)
from sonara.services import privacy
from sonara.services.timemachine import aggregates, history, sealing, sessions
from sonara.services.timemachine.history import Only, SourceFilter
from tests.listening_worlds import NOW, PERIODS, Counted, World, answers, expected, listed, same, split, world
from tests.timemachine_helpers import (
    Play,
    forget_rollups,
    make_track,
    make_user,
    rebuild_now,
    seed_events,
    set_timezone,
)

BORDER = date(2026, 1, 1)


def _scope(db: Session, user: User) -> history.HistoryScope:
    db.expire_all()
    return history.statistics_scope(db, user, ensure=False, now=NOW)


def _seal(db: Session, user: User, before: date = BORDER) -> list[sealing.Outcome]:
    """As the job does: month by month, each in its own transaction."""
    out = []
    while (month := sealing.first_open_month(db, user.id, before)) is not None:
        found = sealing.seal(db, user, month)
        db.commit()
        out.append(found)
        assert found.status == "sealed", found
    return out


def _cut(span: tuple[date, date]) -> bool:
    return any(d != history.month_start(d) for d in (span[0], span[1] + timedelta(days=1)) if d < BORDER)


def _without_times(found: dict[Any, Any]) -> dict[Any, Any]:
    """Of a month only a part of which is read, the moment of a recording's first and last play isn't known any more (the
    day is: "played on" has it)."""
    out = dict(found)
    for name, value in found.items():
        if name[0] == "recordings" and _cut(name[1]):
            out[name] = {k: (*v[:10], v[12]) for k, v in value.items()}
    return out


def _numbers(db: Session, user: User) -> dict[Any, Any]:
    return _without_times(answers(db, _scope(db, user)))


@pytest.mark.parametrize("seed", range(6))
def test_every_number_stays(db: Session, seed: int) -> None:
    w = world(db, seed)
    rebuild_now(db, w.user, now=NOW)
    want = _without_times(expected(w.events))
    same(_numbers(db, w.user), want, "before")
    split_before = listed(sessions.rows(db, _scope(db, w.user), date(2025, 1, 1), date(2026, 6, 15)))
    privacy.rebuild_track_statistics(db, w.user.id)
    stats = _statistics(db, w.user)
    done = _seal(db, w.user)
    old = [e for e in w.events if e.day < BORDER]
    assert sum(o.events for o in done) == len(old) and sum(o.plays for o in done) == sum(
        e.is_play for e in old
    )
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == len(w.events) - len(old)
    same(_numbers(db, w.user), want, "sealed")
    assert _scope(db, w.user).sealed_before == BORDER
    assert listed(sessions.rows(db, _scope(db, w.user), date(2025, 1, 1), date(2026, 6, 15))) == split_before
    assert sorted(split_before) == sorted(split(w.events, 30))
    privacy.rebuild_track_statistics(db, w.user.id)
    assert _statistics(db, w.user) == stats

    # counted again from nothing: the sums stay, the rest is built beside them
    aggregates.invalidate(db, w.user.id, everything=True)
    db.commit()
    same(_numbers(db, w.user), want, "waiting to be built again")
    rebuild_now(db, w.user, now=NOW)
    same(_numbers(db, w.user), want, "built again")
    assert listed(sessions.rows(db, _scope(db, w.user), date(2025, 1, 1), date(2026, 6, 15))) == split_before


def _statistics(db: Session, user: User) -> dict[Any, Any]:
    return {r[0]: tuple(r[1:]) for r in db.execute(text("""SELECT track_id, play_count, complete_count, partial_count,
  skip_count, total_listened_ms, last_played_at, imported_play_count, imported_listened_ms FROM user_track_statistics
WHERE user_id = :u"""), {"u": user.id})}  # fmt: skip


@pytest.mark.parametrize("seed", range(6, 10))
def test_every_question_about_some_of_it(db: Session, seed: int) -> None:
    """Some sources, some recordings, some devices, and Time Machine's own exclusions."""
    w = world(db, seed)
    rebuild_now(db, w.user, now=NOW)

    def read() -> dict[str, Any]:
        sc = _scope(db, w.user)
        out: dict[str, Any] = {
            "native": _without_times(answers(db, replace(sc, sources=SourceFilter(imported=False)))),
            "without one": _without_times(
                answers(db, replace(sc, sources=SourceFilter(excluded=frozenset({str(w.sources[0].id)}))))
            ),
        }
        some = sorted({e.key for e in w.events})[::3]
        for span in PERIODS:
            only = Only(keys=some)
            out[f"some {span}"] = [
                (d.day, d.source_key, d.counts()) for d in history.days(db, sc, *span, only=only)
            ]
            rows = history.recordings(db, sc, *span, only=only, played_only=False)
            out[f"rows {span}"] = {r.key: (r.plays, r.events, r.listened_ms, r.sources) for r in rows}
            out[f"most {span}"] = history.most_in_a_day(db, sc, *span, limit=5)
            out[f"months {span}"] = history.recording_months(db, sc, *span)
            phone = Only(clients=sorted({e.client for e in w.events if e.client})[:2])
            out[f"phone {span}"] = [(d.day, d.counts()) for d in history.days(db, sc, *span, only=phone)]
            out[f"hours {span}"] = [
                (g.by, g.counts()) for g in history.hours(db, sc, *span, by=("hour",), only=phone)
            ]
        out["before"] = history.played_before(db, sc, some, date(2025, 6, 10))
        out["first"] = history.first_days(db, sc, some)
        out["bounds"] = history.first_last(db, sc)
        out["all time"] = {
            k: (r.plays, r.first_at, r.last_at) for k, r in history.recording_totals(db, sc, some).items()
        }
        return out

    before = read()
    _seal(db, w.user)
    after = read()
    assert before.keys() == after.keys()
    for name, value in before.items():
        assert after[name] == value, name


def _excluding(db: Session, w: World) -> history.HistoryScope:
    db.expire_all()
    return history.scope(db, w.user, ensure=False, now=NOW)


@pytest.mark.parametrize("seed", [1, 4])
def test_excluded_recordings(db: Session, seed: int) -> None:
    """Time Machine's exclusions: exact per day and per recording. On a day with an excluded recording the hours of the
    others aren't known any more."""
    w = world(db, seed)
    gone = {w.tracks[2].id, w.tracks[5].id}
    for track in gone:
        db.add(TimeMachineExclusion(user_id=w.user.id, kind="track", ref_id=track))
    db.commit()
    rebuild_now(db, w.user, now=NOW)
    left = [e for e in w.events if e.key not in {f"t:{t}" for t in gone}]
    want = _without_times(expected(left))
    same(_without_times(answers(db, _excluding(db, w))), want, "before")
    _seal(db, w.user)
    got = _without_times(answers(db, _excluding(db, w)))
    by_day = [n for n in want if n[0] in ("days", "recordings", "played on", "totals") or n[0] in
              (("month", "source_key"), ("year",), ())]  # fmt: skip
    same({n: got[n] for n in by_day}, {n: want[n] for n in by_day}, "sealed")
    for name in want:  # nothing is counted that wasn't, and what is missing from an hour is under "not known"
        if name[0] == ("day", "hour"):
            assert _summed(got[name], 0) == _summed(want[name], 0)
            for (day, hour), counts in got[name].items():
                if hour >= 0:
                    assert counts == want[name][(day, hour)]


def _summed(found: dict[Any, dict[str, int]], at: int) -> dict[Any, int]:
    out: dict[Any, int] = {}
    for key, counts in found.items():
        out[key[at]] = out.get(key[at], 0) + counts["plays"]
    return out


def test_plays_that_come_later(db: Session) -> None:
    """Imported after the month was summarized: they count at once, and the next run adds them."""
    w = world(db, 11)
    rebuild_now(db, w.user, now=NOW)
    _seal(db, w.user)
    late = [p for p in (w.draw() for _ in range(400)) if Counted(p, w.tz, False).day < BORDER][:60]
    assert len(late) > 40
    w.add(db, late)
    aggregates.invalidate_at(db, w.user.id, [e.start for e in w.events[-len(late) :]])
    db.commit()
    want = _without_times(expected(w.events))
    same(_numbers(db, w.user), want, "as events beside the sums")
    rebuild_now(db, w.user, now=NOW)
    same(_numbers(db, w.user), want, "counted beside the sums")
    assert sum(o.events for o in _seal(db, w.user)) == len(late)
    same(_numbers(db, w.user), want, "added to the sums")
    assert db.scalar(select(func.count()).select_from(ListeningEvent).where(ListeningEvent.user_id == w.user.id,
                     ListeningEvent.started_at < datetime(2025, 12, 31, tzinfo=UTC))) == 0  # fmt: skip


def test_another_time_zone(db: Session) -> None:
    """What is summarized keeps the days it had; the rest is counted in the new zone; nothing is lost or doubled."""
    w = world(db, 2)
    rebuild_now(db, w.user, now=NOW)
    _seal(db, w.user)
    total = history.totals(db, _scope(db, w.user), date(2025, 1, 1), date(2026, 12, 31))
    set_timezone(db, w.user, "Pacific/Honolulu")
    for how in ("not built yet", "built"):
        sc = _scope(db, w.user)
        got = history.totals(db, sc, date(2025, 1, 1), date(2026, 12, 31))
        assert (got.counts(), got.recordings) == (total.counts(), total.recordings), how
        old = history.days(db, sc, date(2025, 1, 1), BORDER - timedelta(days=2))
        assert sum(d.plays for d in old) == sum(
            e.is_play for e in w.events if e.day < BORDER - timedelta(days=1)
        ), how
        rebuild_now(db, w.user, now=NOW)


def _evening(day: date, hour: int, minute: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def _few(db: Session) -> tuple[User, list[Any]]:
    """Six plays of three songs: two in March, one over the end of April into May, three in May and June."""
    user = make_user(db, "few", tz="UTC")
    a, b, c = (make_track(db, t, artist=t * 2) for t in ("A", "B", "C"))
    at = [(date(2025, 3, 3), 10, 0, a), (date(2025, 3, 3), 10, 10, b), (date(2025, 4, 30), 23, 50, a),
          (date(2025, 5, 1), 0, 0, b), (date(2025, 5, 1), 0, 10, c), (date(2025, 6, 9), 8, 0, a)]  # fmt: skip
    seed_events(db, user, [Play(_evening(d, h, m), t, played_ms=200_000, counted=True, completed=True)
                           for d, h, m, t in at])  # fmt: skip
    rebuild_now(db, user, now=NOW)
    return user, [a, b, c]


def test_a_session_over_the_end_of_the_month(db: Session) -> None:
    """23:50, 0:00 and 0:10 are one session, also when the first of them is summarized and the others aren't."""
    user, _ = _few(db)
    span = (date(2025, 1, 1), date(2025, 12, 31))
    want = [(date(2025, 3, 3), 2), (date(2025, 4, 30), 3), (date(2025, 6, 9), 1)]
    assert [(s.day, s.plays) for s in sessions.rows(db, _scope(db, user), *span).rows] == want
    for before in (date(2025, 5, 1), date(2025, 6, 1), date(2025, 7, 1)):
        _seal(db, user, before)
        aggregates.invalidate(db, user.id, spans=[(date(2025, 4, 1), date(2025, 6, 30))])
        db.commit()
        assert [(s.day, s.plays) for s in sessions.rows(db, _scope(db, user), *span).rows] == want, before
        rebuild_now(db, user, now=NOW)
        assert [(s.day, s.plays) for s in sessions.rows(db, _scope(db, user), *span).rows] == want, before
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 0
    assert history.first_last(db, _scope(db, user)) == (date(2025, 3, 3), date(2025, 6, 9))


def test_numbers_that_differ_refuse(db: Session) -> None:
    """A rollup row that doesn't say what the events say: nothing is deleted, the month is put right, and the next run
    goes on."""
    user, tracks = _few(db)
    db.execute(update(TimeMachineMonth).where(TimeMachineMonth.track_id == tracks[0].id,
                                              TimeMachineMonth.month == date(2025, 3, 1)).values(plays=7))  # fmt: skip
    db.commit()
    month = sealing.first_open_month(db, user.id, BORDER)
    assert month == date(2025, 3, 1)
    found = sealing.seal(db, user, month)
    db.commit()
    assert (found.status, found.reason) == ("refused", "rollups")
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 6 and not sealing.held(db, user.id)
    assert history.totals(db, _scope(db, user), date(2025, 3, 1), date(2025, 3, 31)).plays == 2
    assert sealing.seal(db, user, month).status == "sealed"


def test_a_month_that_is_being_counted_waits(db: Session) -> None:
    user, _ = _few(db)
    aggregates.invalidate(db, user.id, spans=[(date(2025, 4, 2), date(2025, 4, 2))], queue_job=False)
    db.commit()
    assert sealing.seal(db, user, date(2025, 3, 1)).status == "waiting"
    forget_rollups(db, user)
    assert sealing.seal(db, user, date(2025, 3, 1)).reason == "not_counted"
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 6


def test_only_the_month_asked_for(db: Session) -> None:
    user, _ = _few(db)
    other, _ = make_user(db, "other", tz="UTC"), None
    seed_events(db, other, [Play(_evening(date(2025, 3, 3), 9, 0), make_track(db, "D"), counted=True)])
    _seal(db, user, date(2025, 4, 1))
    left = list(db.scalars(select(ListeningEvent.started_at).where(ListeningEvent.user_id == user.id)))
    assert len(left) == 4 and min(left) >= datetime(2025, 4, 1, tzinfo=UTC)
    assert (
        db.scalar(select(func.count()).select_from(ListeningEvent).where(ListeningEvent.user_id == other.id))
        == 1
    )
    assert db.get(TimeMachineState, other.id) is None
    assert db.scalar(select(func.count()).select_from(ListeningSession).where(ListeningSession.sealed)) == 1


# --- what changes summarized plays afterwards ------------------------------------------------------------------------

_BY_DAY = ("days", "recordings", "played on", "totals", ("month", "source_key"), ("year",), ())
_PRECISE = ("day_precision", "minute_precision")


def _exact(found: dict[Any, Any]) -> dict[Any, Any]:
    """What stays exact when some plays of a day go: everything per day, recording and source. How precisely the others of
    that day are known is said more carefully than it was (by day), and their hours aren't known."""

    def counts(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: counts(v) for k, v in value.items() if k not in _PRECISE}
        return (
            (counts(value[0]), *value[1:])
            if isinstance(value, tuple) and isinstance(value[0], dict)
            else value
        )

    out = {}
    for name, value in found.items():
        if name[0] not in _BY_DAY:
            continue
        if name[0] == "recordings":
            value = {k: (*v[:10], v[-1]) for k, v in value.items()}
        out[name] = counts(value)
    return out


def _deleted(db: Session, w: World, gone: list[Counted]) -> None:
    """The single plays among them, as ``privacy`` deletes them."""
    db.execute(delete(ListeningEvent).where(ListeningEvent.id.in_([e.id for e in gone])))
    aggregates.invalidate_at(db, w.user.id, [e.start for e in gone])
    w.events = [e for e in w.events if e not in gone]


@pytest.mark.parametrize("seed", range(20, 28))
def test_deleting_in_summarized_months(db: Session, seed: int) -> None:
    """Days, recordings and sources, alone and together: exactly those plays go, and what is left is still right."""
    w = world(db, seed)
    rebuild_now(db, w.user, now=NOW)
    _seal(db, w.user)
    keys = sorted({e.key for e in w.events})
    for step in range(3):
        days = (
            (date(2025, 4, 1), date(2025, 4, 30)),
            (date(2025, 8, 11), date(2025, 10, 5)),
            (date(2025, 11, 2), date(2025, 11, 2)),
        )[step]
        ask = {
            0: {"spans": [days]},
            1: {"recordings": w.rng.sample(keys, 3)},
            2: {"spans": [days], "recordings": w.rng.sample(keys, 5)},
            3: {"sources": {str(w.sources[0].id)}, "spans": [days]},
        }[(seed + step) % 4]
        gone = [
            e for e in w.events
            if ("spans" not in ask or days[0] <= e.day <= days[1]) and ("recordings" not in ask or e.key in ask["recordings"])
            and ("sources" not in ask or e.source in ask["sources"])
        ]  # fmt: skip
        old = [e for e in gone if e.day < BORDER]
        counted = sealing.forget(db, w.user.id, dry_run=True, **ask)
        found = sealing.forget(db, w.user.id, **ask)
        assert (counted.events, counted.plays, counted.listened_ms, counted.first, counted.last) == (
            found.events, found.plays, found.listened_ms, found.first, found.last)  # fmt: skip
        assert (found.events, found.plays) == (len(old), sum(e.is_play for e in old))
        assert found.listened_ms == sum(e.play.played_ms or 0 for e in old)
        assert (found.first, found.last) == (
            min((e.day for e in old), default=None),
            max((e.day for e in old), default=None),
        )
        assert found.tracks == {e.play.track.id for e in old if e.play.track is not None}  # type: ignore[attr-defined]
        _deleted(db, w, gone)
        db.commit()
        want = _exact(expected(w.events))
        same(_exact(_numbers(db, w.user)), want, f"step {step}")
        rebuild_now(db, w.user, now=NOW)
        same(_exact(_numbers(db, w.user)), want, f"step {step}, counted again")
        # an hour says only what is still true of it, and the rest of the day is "not known"
        sc = _scope(db, w.user)
        per_hour: dict[tuple[date, int], int] = {}
        for e in w.events:
            per_hour[(e.day, e.hour)] = per_hour.get((e.day, e.hour), 0) + e.is_play
        for g in history.hours(db, sc, date(2025, 1, 1), date(2026, 6, 15), by=("day", "hour")):
            assert g.by[1] == -1 or g.plays <= per_hour[g.by]
        kept = {s[0]: s for s in split(w.events, 30)}
        for s in listed(sessions.rows(db, sc, date(2025, 1, 1), date(2026, 6, 15))):
            assert s == kept[s[0]]
    privacy.rebuild_track_statistics(db, w.user.id)
    mine = {}
    for e in w.events:
        if e.play.track is not None and e.is_play:
            mine[e.play.track.id] = mine.get(e.play.track.id, 0) + 1  # type: ignore[attr-defined]
    stored = _statistics(db, w.user)
    for (
        track,
        plays,
    ) in mine.items():  # (a play that went on elsewhere is two in this table, as it always was)
        assert stored[track][0] >= plays
    sealing.forget(db, w.user.id)
    db.execute(delete(ListeningEvent).where(ListeningEvent.user_id == w.user.id))
    db.commit()
    assert not sealing.held(db, w.user.id)
    assert history.first_last(db, _scope(db, w.user)) is None or not history.days(
        db, _scope(db, w.user), date(2025, 1, 1), date(2026, 6, 15))  # fmt: skip
    for table in ("timemachine_days", "timemachine_months", "listening_hours", "listening_sessions"):
        assert db.scalar(text(f"SELECT count(*) FROM {table} WHERE sealed")) == 0  # noqa: S608


@pytest.mark.parametrize("seed", [40, 41])
def test_merged_detached_and_renamed(db: Session, seed: int) -> None:
    """Two recordings become one, one is deleted for good, a device goes: the sums follow as the plays would have."""
    w = world(db, seed)
    rebuild_now(db, w.user, now=NOW)
    _seal(db, w.user)
    one, other, gone = w.tracks[1], w.tracks[2], w.tracks[3]
    assert sealing.renamed(db, f"t:{one.id}", f"t:{other.id}") == {w.user.id}
    db.execute(update(ListeningEvent).where(ListeningEvent.track_id == one.id).values(track_id=other.id))
    phone = next(e.play.device_id for e in w.events if e.play.device_id)
    sealing.client_renamed(db, w.user.id, f"d:{phone}", "l:Sold")
    db.execute(update(ListeningEvent).where(ListeningEvent.device_id == phone)
               .values(device_id=None, device_label="Sold"))  # fmt: skip
    assert sealing.detached(db, {gone.id: ("Song 3", "Artist 3", "Album 3")}) == {w.user.id}
    db.execute(update(ListeningEvent).where(ListeningEvent.track_id == gone.id).values(
        track_id=None, title_snapshot="Song 3", artist_snapshot="Artist 3", album_snapshot="Album 3",
        duration_ms=200_000))  # fmt: skip
    for e in w.events:
        if e.play.track is one:
            e.play.track = other
        elif e.play.track is gone:
            e.play.track, e.play.title, e.play.artist, e.play.duration_ms = (
                None,
                "Song 3",
                "Artist 3",
                200_000,
            )
        if e.play.device_id == phone:
            e.play.device_id, e.play.device_label = None, "Sold"
    aggregates.invalidate(db, w.user.id, everything=True)
    db.commit()
    rebuild_now(db, w.user, now=NOW)
    want = _without_times(expected(w.events))
    got = _numbers(db, w.user)
    for found in (want, got):  # the hours of the deleted recording's plays aren't known: no hour says it
        for name, value in found.items():
            if isinstance(name[0], tuple):
                found[name] = {k: {n: c for n, c in v.items() if n != "unmatched"} for k, v in value.items()}
    same(got, want, "afterwards")
    split_now = sorted(split(w.events, 30))
    assert [s[:-1] for s in sorted(listed(sessions.rows(db, _scope(db, w.user), date(2025, 1, 1),
                                                        date(2026, 6, 15))))] == [s[:-1] for s in split_now]  # fmt: skip


def test_what_one_play_says_goes_from_the_sums_too(db: Session) -> None:
    w = world(db, 50)
    rebuild_now(db, w.user, now=NOW)
    _seal(db, w.user)
    edge = date(2025, 9, 1)
    assert (
        sealing.clients_cleared(db, w.user.id, edge) > 0 and sealing.clients_cleared(db, w.user.id, edge) == 0
    )
    db.commit()
    sc = _scope(db, w.user)
    old = history.hours(db, sc, date(2025, 1, 1), date(2025, 8, 31), by=("client_key",))
    assert {g.by for g in old} <= {("",), ("c:web",), ("c:desktop",)}  # an app's name isn't a device's
    assert sum(g.plays for g in old) == sum(e.is_play for e in w.events if e.day < edge)
    later = history.hours(db, sc, edge, date(2025, 12, 31), by=("client_key",))
    assert len(later) > 2
    assert sealing.sessions_cleared(db, w.user.id, edge) > 0
    db.commit()
    left = listed(sessions.rows(db, _scope(db, w.user), date(2025, 1, 1), date(2026, 6, 15)))
    assert left == [s for s in split(w.events, 30) if s[1] >= edge]


def test_a_session_that_cannot_be_counted_again(db: Session) -> None:
    """The play after midnight goes: the summarized session it belonged to isn't three plays any more, and nobody can say
    what it is, so it goes too. The plays of the month stay counted."""
    user, _ = _few(db)
    _seal(db, user, date(2025, 5, 1))
    event = db.scalars(select(ListeningEvent).order_by(ListeningEvent.started_at)).first()
    assert event is not None and event.started_at == _evening(date(2025, 5, 1), 0, 0)
    assert sealing.session_changed(db, user.id, "native", "", event.started_at, event.started_at) == 1
    db.delete(event)
    aggregates.invalidate_at(db, user.id, [event.started_at])
    db.commit()
    rebuild_now(db, user, now=NOW)
    span = (date(2025, 1, 1), date(2025, 12, 31))
    assert [(s.day, s.plays) for s in sessions.rows(db, _scope(db, user), *span).rows] == [
        (date(2025, 3, 3), 2), (date(2025, 5, 1), 1), (date(2025, 6, 9), 1)]  # fmt: skip
    assert history.totals(db, _scope(db, user), *span).plays == 5
