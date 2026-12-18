"""Phase 43: how plays are recorded — wrong clocks, other speeds, plays at the same time, plays that go on on another
device or after a reload, plays nobody ended, deleted history and the server's thresholds. The optional fields,
batches and diagnostics are in ``test_play_protocol.py``."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ListeningEvent, TimeMachineDirty, TimeMachineState, User, UserTrackStatistics
from sonara.services import playback
from tests.helpers import ApiClient
from tests.integration.play_helpers import (
    API,
    EVENTS,
    MINUTE,
    SONG,
    Clock,
    event_of,
    outcome,
    send,
    song_of,
    stats_of,
    thresholds,
)

pytestmark = pytest.mark.integration


# --- clocks (IL2) -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ahead", [
    timedelta(minutes=7), timedelta(hours=3), timedelta(days=400), -timedelta(minutes=7), -timedelta(hours=3),
    -timedelta(days=20_000),
])  # fmt: skip
def test_a_wrong_clock_loses_no_play(api: ApiClient, db: Session, clock: Clock, ahead: timedelta) -> None:
    """The player's clock is ahead or behind: the play counts, at its real time, and the error is kept."""
    song = song_of(db)
    began = clock.now
    send(api, song, "a", began + ahead, 0, client_time=began + ahead)
    now = clock.forward(SONG)
    done = send(api, song, "a", began + ahead, SONG, final=True, client_time=now + ahead, wall_ms=SONG)
    assert outcome(done) == (True, True, False)
    event = event_of(db, "a")
    assert abs(event.started_at - began) < timedelta(seconds=1)
    assert event.ended_at is not None and abs(event.ended_at - now) < timedelta(seconds=1)
    assert event.detail is not None and abs(event.detail["skew_ms"] - ahead.total_seconds() * 1000) < 1000
    assert stats_of(db, song) == (1, 1, 0, 0)


def test_a_clock_that_goes_right_changes_nothing(api: ApiClient, db: Session, clock: Clock) -> None:
    """A request that took two seconds isn't a wrong clock."""
    song = song_of(db)
    began = clock.now - timedelta(seconds=2)
    send(api, song, "a", began, 0, client_time=began)
    assert event_of(db, "a").started_at == began and event_of(db, "a").detail is None


def test_a_clock_set_back_during_a_play(api: ApiClient, db: Session, clock: Clock) -> None:
    """Only the last report arrives, and by then the client's clock says the play starts in an hour."""
    song = song_of(db)
    now = clock.now
    done = send(api, song, "a", now + timedelta(hours=1), SONG, final=True, client_time=now, wall_ms=SONG)
    assert outcome(done) == (True, True, False)
    assert abs(event_of(db, "a").started_at - (now - timedelta(milliseconds=SONG))) < timedelta(seconds=1)


def test_a_date_out_of_any_range_costs_no_play(api: ApiClient, db: Session, clock: Clock) -> None:
    """A start at the end of the calendar from a clock in 1971: no sum of the two is a date."""
    song = song_of(db)
    done = send(api, song, "a", datetime(9999, 12, 1, tzinfo=UTC), SONG, final=True,
                client_time=datetime(1971, 1, 1, tzinfo=UTC), wall_ms=SONG)  # fmt: skip
    assert outcome(done) == (True, True, False)
    began = clock.now - timedelta(milliseconds=SONG)
    assert abs(event_of(db, "a").started_at - began) < timedelta(seconds=1)


def test_a_client_without_its_own_time_keeps_the_old_rules(api: ApiClient, db: Session, clock: Clock) -> None:
    song = song_of(db)
    body = {"track_id": song, "played_ms": 0}
    for ahead, status in (
        (timedelta(minutes=4), 200),
        (timedelta(minutes=6), 422),
        (-timedelta(days=31), 422),
    ):
        started = (clock.now + ahead).isoformat()
        r = api.post(EVENTS, json={"client_event_id": str(ahead), "started_at": started, **body})
        assert r.status_code == status, (ahead, r.text)
    # with the client's time its age decides: more than 31 days is too old, whatever the date says
    r = api.post(EVENTS, json={"client_event_id": "old", "started_at": (clock.now - timedelta(days=40)).isoformat(),
                               "client_time": clock.now.isoformat(), **body})  # fmt: skip
    assert r.status_code == 422


# --- speed (IL3, IL4) ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("speed", [0.5, 0.75, 1.25, 1.5, 2.0])
def test_a_play_at_another_speed(api: ApiClient, db: Session, clock: Clock, speed: float) -> None:
    """At 2x the song is over after half its length: all of it was heard, and its repeat is a play of its own."""
    song = song_of(db)
    took = round(SONG / speed)
    for n in range(3):  # repeat one
        began = clock.now
        send(api, song, f"p{n}", began, 0, client_time=began, speed=speed)
        done = send(api, song, f"p{n}", began, SONG, final=True, client_time=clock.forward(took), speed=speed,
                    wall_ms=took, covered_ms=SONG, ended_at=clock.now)  # fmt: skip
        assert outcome(done) == (True, True, False), n
        event = event_of(db, f"p{n}")
        assert (event.played_ms, event.wall_ms) == (SONG, took)
        assert event.speed == pytest.approx(speed)
    assert stats_of(db, song) == (3, 3, 0, 0)


def test_a_speed_that_changes_during_a_play(api: ApiClient, db: Session, clock: Clock) -> None:
    """Half of it at normal speed, half at 2x: the average counts, and the repeat after it is a play."""
    song = song_of(db)
    took = SONG // 2 + SONG // 4
    for n in range(2):
        began = clock.now
        send(api, song, f"p{n}", began, 0, client_time=began)
        done = send(api, song, f"p{n}", began, SONG, final=True, client_time=clock.forward(took), wall_ms=took,
                    covered_ms=SONG)  # fmt: skip
        assert outcome(done) == (True, True, False)
        assert event_of(db, f"p{n}").speed == pytest.approx(1.333, abs=0.001)
    assert stats_of(db, song)[0] == 2


def test_time_cannot_be_made_up(api: ApiClient, db: Session, clock: Clock) -> None:
    """More than the time since the start allows isn't believed, at any speed."""
    song = song_of(db)
    began = clock.now
    send(api, song, "a", began, 0, client_time=began)
    clock.forward(10_000)
    done = send(api, song, "a", began, SONG, client_time=clock.now, wall_ms=SONG, speed=1.5, covered_ms=SONG)
    event = event_of(db, "a")
    assert event.played_ms == 25_000 and event.covered_ms == 25_000 and event.wall_ms == 20_000
    assert done["counted"] is False


# --- the same song at the same time (IL5) -------------------------------------------------------------------------


@pytest.mark.parametrize("later_first", [False, True])
def test_two_devices_playing_a_song_at_once_count_once(
    api: ApiClient, db: Session, clock: Clock, later_first: bool
) -> None:
    """Whichever of them is told first: a phone that was offline reports the earlier play afterwards."""
    song = song_of(db)
    now = clock.now
    plays = [("phone", now - timedelta(minutes=10)), ("desktop", now - timedelta(minutes=8))]
    for cid, began in reversed(plays) if later_first else plays:
        send(api, song, cid, began, SONG, final=True)
    assert stats_of(db, song)[0] == 1
    assert sum(event_of(db, cid).counted for cid, _ in plays) == 1
    # one after the other, they're two plays
    send(api, song, "later", now - timedelta(minutes=4), SONG - 10_000, final=True)
    assert stats_of(db, song)[0] == 2


def test_a_play_in_slow_motion_is_still_going_on(api: ApiClient, db: Session, clock: Clock) -> None:
    """At 0.5x the song takes eight minutes: a second device starting it in the sixth plays it at the same time."""
    song = song_of(db)
    began = clock.now
    send(api, song, "slow", began, 0, client_time=began, speed=0.5)
    clock.forward(6 * MINUTE)
    send(api, song, "slow", began, 3 * MINUTE, client_time=clock.now, speed=0.5, wall_ms=6 * MINUTE)
    second = clock.now - timedelta(minutes=1)
    assert send(api, song, "other", second, MINUTE, client_time=clock.now, wall_ms=MINUTE)["counted"] is False
    assert stats_of(db, song)[0] == 1


def test_different_songs_at_once_both_count(api: ApiClient, db: Session, clock: Clock) -> None:
    one, two = song_of(db, "One"), song_of(db, "Two")
    began = clock.now - timedelta(minutes=5)
    for cid, song in (("a", one), ("b", two)):
        assert send(api, song, cid, began, SONG, final=True)["counted"] is True


def test_a_second_play_of_a_heard_song_is_no_skip(api: ApiClient, db: Session, clock: Clock) -> None:
    """Heard long enough but told twice: it counts once, and the other isn't a skip either."""
    song = song_of(db, duration_ms=40_000)  # a play from 20 seconds on
    began = clock.now - timedelta(minutes=2)
    send(api, song, "a", began, 25_000, final=True)
    assert outcome(send(api, song, "b", began, 25_000, final=True)) == (False, False, False)
    assert stats_of(db, song) == (1, 0, 1, 0)


# --- plays that go on elsewhere (IL7) -----------------------------------------------------------------------------


def test_a_play_that_goes_on_after_a_reload(api: ApiClient, db: Session, clock: Clock) -> None:
    """The page reloads after 20 seconds: no skip, and the song that ends is one completed play."""
    song = song_of(db)
    began = clock.now
    send(api, song, "a", began, 0, client_time=began)
    cut = clock.forward(20_000)
    first = send(api, song, "a", began, 20_000, final=True, client_time=cut, wall_ms=20_000, covered_ms=20_000,
                 start_position_ms=0, end_position_ms=20_000, interrupted=True, ended_at=cut)  # fmt: skip
    assert first["skipped"] is True and stats_of(db, song) == (0, 0, 0, 1)
    again = clock.forward(2_000)
    send(api, song, "b", again, 0, client_time=again, continues="a", start_position_ms=20_000)
    assert event_of(db, "a").continued_by == "b" and event_of(db, "a").skipped is False
    assert stats_of(db, song) == (0, 0, 0, 0)
    rest = SONG - 20_000
    done = send(api, song, "b", again, rest, final=True, client_time=clock.forward(rest), wall_ms=rest, covered_ms=rest,
                start_position_ms=20_000, end_position_ms=SONG, continues="a")  # fmt: skip
    assert outcome(done) == (True, True, False)
    assert stats_of(db, song) == (1, 1, 0, 0)
    stats = db.scalar(select(UserTrackStatistics))
    assert stats is not None and stats.total_listened_ms == SONG


def test_a_play_moved_to_another_device(api: ApiClient, db: Session, clock: Clock) -> None:
    """It counted on the phone already; on the desktop it goes on. One play, and the phone's last words come late."""
    song = song_of(db)
    began = clock.now
    send(api, song, "phone", began, 0, client_time=began)
    moved = clock.forward(MINUTE)
    assert send(api, song, "phone", began, MINUTE, client_time=moved, wall_ms=MINUTE, covered_ms=MINUTE,
                end_position_ms=MINUTE)["counted"] is True  # fmt: skip
    send(api, song, "desk", moved, 0, client_time=moved, continues="phone", start_position_ms=MINUTE + 5_000)
    assert stats_of(db, song) == (1, 0, 0, 0) and event_of(db, "desk").counted is True
    # the phone's final report arrives after the desktop's first, with five seconds more
    clock.forward(5_000)
    late = send(api, song, "phone", began, MINUTE + 5_000, final=True, client_time=clock.now, wall_ms=MINUTE + 5_000,
                covered_ms=MINUTE + 5_000, end_position_ms=MINUTE + 5_000, interrupted=True)  # fmt: skip
    assert outcome(late) == (False, False, False)
    rest = SONG - MINUTE - 5_000
    done = send(api, song, "desk", moved, rest, final=True, client_time=clock.forward(rest), wall_ms=rest,
                covered_ms=rest, end_position_ms=SONG)  # fmt: skip
    assert outcome(done) == (True, True, False)
    assert stats_of(db, song) == (1, 1, 0, 0)
    stats = db.scalar(select(UserTrackStatistics))
    assert stats is not None and stats.total_listened_ms == SONG


def test_a_play_moved_twice(api: ApiClient, db: Session, clock: Clock) -> None:
    """Phone, desktop, phone: three parts, one play; the history shows it once."""
    from sonara.models import Track

    song = song_of(db)
    assert db.get(Track, uuid.UUID(song)) is not None
    third = SONG // 3
    for n, cid in enumerate(("a", "b", "c")):
        began = clock.now
        more: dict[str, Any] = {"continues": "ab"[n - 1]} if n else {}
        done = send(api, song, cid, began, third, final=True, client_time=clock.forward(third), wall_ms=third,
                    covered_ms=third, start_position_ms=n * third, end_position_ms=(n + 1) * third,
                    interrupted=n < 2, **more)  # fmt: skip
        assert done["counted"] is True
    assert stats_of(db, song) == (1, 1, 0, 0)
    assert [event_of(db, c).continued_by for c in "abc"] == ["b", "c", None]
    assert playback.recount(db).changed == 0  # counting again comes to the same


def test_parts_heard_twice_do_not_complete_a_play(api: ApiClient, db: Session, clock: Clock) -> None:
    """The second part starts over: what both heard is one half of the song, not all of it."""
    song = song_of(db)
    half = SONG // 2
    for n in range(2):
        more: dict[str, Any] = {"continues": "p0"} if n else {}
        began = clock.now
        send(api, song, f"p{n}", began, 0, client_time=began, start_position_ms=0, **more)
        send(api, song, f"p{n}", began, half, final=True, client_time=clock.forward(half), wall_ms=half,
             covered_ms=half, start_position_ms=0, end_position_ms=half, **more)  # fmt: skip
    assert stats_of(db, song) == (1, 0, 1, 0)


def test_the_first_part_arriving_last(api: ApiClient, db: Session, clock: Clock) -> None:
    """Its reports waited on the device while the part after it was told live."""
    song = song_of(db)
    began = clock.now
    cut = clock.forward(MINUTE)
    rest = SONG - MINUTE
    done = send(api, song, "b", cut, rest, final=True, client_time=clock.forward(rest), wall_ms=rest,
                covered_ms=rest, start_position_ms=MINUTE, end_position_ms=SONG, continues="a", schema_version=2)  # fmt: skip
    assert outcome(done) == (True, False, False)  # three quarters, as far as anyone knows
    send(api, song, "a", began, MINUTE, final=True, client_time=clock.now, wall_ms=MINUTE, covered_ms=MINUTE,
         start_position_ms=0, end_position_ms=MINUTE, interrupted=True, ended_at=cut, schema_version=2)  # fmt: skip
    assert event_of(db, "a").continued_by == "b" and event_of(db, "b").completed is True
    assert stats_of(db, song) == (1, 1, 0, 0)


def test_what_cannot_be_continued(api: ApiClient, db: Session, clock: Clock) -> None:
    """Another song, a day later, or a play that went on elsewhere already: both stay plays of their own."""
    one, two = song_of(db, "One"), song_of(db, "Two")
    began = clock.now
    send(api, one, "a", began, 10_000, final=True, client_time=clock.forward(10_000), wall_ms=10_000)
    send(api, two, "other-song", clock.now, 0, client_time=clock.now, continues="a")
    assert event_of(db, "a").continued_by is None
    clock.forward(25 * 3600 * 1000)
    send(api, one, "next-day", clock.now, 0, client_time=clock.now, continues="a")
    assert event_of(db, "a").continued_by is None and event_of(db, "a").skipped is True
    began = clock.now
    send(api, one, "b", began, 10_000, final=True, client_time=clock.forward(10_000), wall_ms=10_000)
    send(api, one, "c", clock.now, 0, client_time=clock.now, continues="b")
    send(api, one, "d", clock.now, 0, client_time=clock.now, continues="b")
    assert event_of(db, "b").continued_by == "c" and (event_of(db, "d").detail or {}).get("before") is None


# --- plays nobody ended (IL6) and when a play ended (IL8) ---------------------------------------------------------


def test_the_sweep_ends_plays_whose_player_went_silent(api: ApiClient, db: Session, clock: Clock) -> None:
    from sonara.services import play_upkeep

    song, skipped, fresh = song_of(db, "Song"), song_of(db, "Skipped"), song_of(db, "Fresh")
    began = clock.now - timedelta(hours=8)
    for cid, track, played in (("a", song, 3 * MINUTE), ("b", skipped, 12_000)):
        clock.now = began
        send(api, track, cid, began, 0, client_time=began)
        send(
            api,
            track,
            cid,
            began,
            played,
            client_time=clock.forward(played),
            wall_ms=played,
            covered_ms=played,
        )
    ended = clock.now
    clock.now = utcnow()
    send(api, fresh, "c", clock.now - timedelta(minutes=1), MINUTE, client_time=clock.now)
    # an open event from before 1.15: nobody knows when it ended
    db.execute(update(ListeningEvent).where(ListeningEvent.client_event_id == "c").values(reported_at=None))
    db.commit()
    assert play_upkeep.close_open(db) == 2
    assert stats_of(db, song) == (1, 0, 1, 0) and stats_of(db, skipped) == (0, 0, 0, 1)
    event = event_of(db, "b")
    assert event.ended_at is not None and abs(event.ended_at - ended) < timedelta(seconds=1)
    assert event_of(db, "c").ended_at is None
    assert play_upkeep.close_open(db) == 0
    # the player wakes up and goes on: the play is open again, and ends when it says so
    clock.forward(MINUTE)
    done = send(api, song, "a", began, SONG, final=True, client_time=clock.now, wall_ms=SONG, covered_ms=SONG)
    assert outcome(done) == (True, True, False) and stats_of(db, song) == (1, 1, 0, 0)


def test_when_a_play_ended(api: ApiClient, db: Session, clock: Clock) -> None:
    """A report that waited says when the play ended; the server used to write down when the report came."""
    song = song_of(db)
    began = clock.now - timedelta(hours=5)
    ended = began + timedelta(milliseconds=SONG + 30_000)  # paused for half a minute
    send(api, song, "told", began, SONG, final=True, client_time=clock.now, ended_at=ended, wall_ms=SONG)
    assert event_of(db, "told").ended_at == ended
    began -= timedelta(hours=1)
    send(api, song, "measured", began, SONG, final=True, client_time=clock.now, wall_ms=SONG // 2, speed=2)
    assert event_of(db, "measured").ended_at == began + timedelta(milliseconds=SONG // 2)
    began -= timedelta(hours=1)
    send(api, song, "old client", began, MINUTE, final=True)
    assert event_of(db, "old client").ended_at == began + timedelta(minutes=1)


# --- deleted history (IL15) ---------------------------------------------------------------------------------------


def test_deleting_history_while_a_song_plays(api: ApiClient, db: Session) -> None:
    song = song_of(db)
    began = utcnow() - timedelta(minutes=2)
    send(api, song, "a", began, 90_000)
    assert api.delete(f"{API}/me/history").status_code == 204
    gone = send(api, song, "a", began, 120_000, final=True)
    assert gone["recorded"] is False and gone["reason"] == "deleted"
    assert db.scalar(select(ListeningEvent)) is None and stats_of(db, song)[0] == 0
    # what starts afterwards is recorded again
    assert send(api, song, "b", utcnow(), 0)["recorded"] is True


def test_deleting_the_last_hour_lets_older_plays_come(api: ApiClient, db: Session) -> None:
    song = song_of(db)
    now = utcnow()
    since = (now - timedelta(hours=1)).isoformat()
    assert api.delete(f"{API}/me/history", params={"since": since}).status_code == 204
    assert send(api, song, "in", now - timedelta(minutes=30), SONG, final=True)["recorded"] is False
    assert send(api, song, "before", now - timedelta(hours=3), SONG, final=True)["recorded"] is True


# --- thresholds (§5.4) --------------------------------------------------------------------------------------------


def test_the_servers_thresholds_decide_for_new_plays(api: ApiClient, db: Session, clock: Clock) -> None:
    song = song_of(db)
    began = clock.now - timedelta(hours=3)
    assert send(api, song, "a", began, 45_000, final=True)["counted"] is True
    thresholds(db, play_min_seconds=60, complete_percent=80)
    assert event_of(db, "a").counted is True  # what's recorded stays
    assert outcome(send(api, song, "b", began + timedelta(hours=1), 45_000, final=True)) == (
        False,
        False,
        True,
    )
    done = send(api, song, "c", began + timedelta(hours=2), round(SONG * 0.82), final=True)
    assert outcome(done) == (True, True, False)
    short = song_of(db, "Short", duration_ms=40_000)
    thresholds(db, play_min_percent=25)
    assert send(api, short, "d", clock.now - timedelta(minutes=5), 10_000, final=True)["counted"] is True


def test_a_play_from_long_ago_is_counted_into_its_month(db: Session, me: User) -> None:
    """Time Machine's sums of old months were made without it: they're made again. Recent months have no sums yet."""
    db.add(TimeMachineState(user_id=me.id, tz="UTC"))
    db.commit()
    now = utcnow()
    for cid, started in (("recent", now - timedelta(hours=1)), ("old", now - timedelta(days=90))):
        playback.record_event(db, me, client_event_id=cid, track_id=uuid.UUID(song_of(db, cid)), started_at=started,
                              played_ms=SONG, final=True, keep_date=True)  # fmt: skip
    db.commit()
    months = set(db.scalars(select(TimeMachineDirty.month)))
    assert (now - timedelta(days=90)).date().replace(day=1) in months
    assert now.date().replace(day=1) not in months


def test_recount_applies_todays_rules_to_native_history(api: ApiClient, db: Session, me: User) -> None:
    song, other = song_of(db), song_of(db, "Other")
    base = utcnow().replace(microsecond=0) - timedelta(days=3)

    def add(
        cid: str, track: str, after: timedelta, played: int, *, took: int | None = None, **more: Any
    ) -> None:
        at = base + after
        db.add(ListeningEvent(user_id=me.id, track_id=uuid.UUID(track), client_event_id=cid, started_at=at,
                              ended_at=at + timedelta(milliseconds=took or played), played_ms=played,
                              duration_ms=SONG, **more))  # fmt: skip

    hour = timedelta(hours=1)
    add("short", song, 0 * hour, 35_000, counted=True)
    add("long", song, 1 * hour, round(SONG * 0.85), counted=True)
    add("full", other, 2 * hour, SONG, counted=True, completed=True)
    add("imported", other, 3 * hour, 35_000, counted=True, origin="migration")
    for n in range(3):  # at 2x in a row: they counted once before 1.15
        add(f"fast{n}", other, 24 * hour + n * timedelta(milliseconds=SONG // 2), SONG, took=SONG // 2,
            counted=n == 0, completed=n == 0, speed=2.0)  # fmt: skip
    db.commit()
    thresholds(db, play_min_seconds=60, complete_percent=80)
    seen: list[int] = []
    result = playback.recount(db, [me.id], on_batch=lambda p: seen.append(p.events))
    assert (result.people, result.people_total, result.events, result.stopped) == (1, 1, 6, False)
    assert result.changed == 4 and seen
    assert event_of(db, "short").skipped and not event_of(db, "short").counted
    assert event_of(db, "long").completed and event_of(db, "imported").counted
    assert [event_of(db, f"fast{n}").counted for n in range(3)] == [True, True, True]
    assert stats_of(db, song) == (1, 1, 0, 1) and stats_of(db, other)[:2] == (5, 4)
    assert playback.recount(db).changed == 0  # running it again changes nothing
    assert playback.recount(db, on_batch=lambda p: False).stopped is True
