"""Achievements (``services/insights/achievements.py``): the days they were reached, counted by hand on small histories; what is
told, once and only when it just happened; deleted, corrected and imported history; what others may see of them."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.models import (
    InsightsAchievement,
    InsightsAchievementState,
    InsightsJob,
    ListeningEvent,
    Notification,
    User,
)
from sonara.services.insights import achievements, merges, notify, outside, scope, signals
from sonara.services.timemachine import preferences as timemachine_preferences
from tests.helpers import complete_setup, login
from tests.insights_helpers import (
    NOW,
    PASSWORD,
    Listen,
    Signals,
    days,
    forget_rollups,
    genre,
    listen,
    make_album,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    recorded_signals,
    run_jobs_inline,
    set_preferences,
    song,
)
from tests.insights_sharing_helpers import at, world

pytestmark = pytest.mark.integration
HOUR = 3_600_000
TODAY = NOW.date()


@pytest.fixture(autouse=True)
def _strict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signals, "strict", True)


@pytest.fixture
def told() -> Iterator[Signals]:
    with recorded_signals() as seen:
        yield seen


def found(db: Session, user: User, *, now: datetime = NOW) -> list[achievements.Found]:
    with scope.as_person(db, user):
        return achievements.compute(db, scope.listening_scope(db, user, now=now))


def reached(db: Session, user: User, *families: str) -> dict[str, date]:
    return {f.key: f.day for f in found(db, user) if not families or f.family in families}


def stored(db: Session, user: User) -> dict[str, date]:
    rows = db.scalars(select(InsightsAchievement).where(InsightsAchievement.user_id == user.id).execution_options(
        populate_existing=True))  # fmt: skip
    return {f"{r.key}:{r.subject_key}".rstrip(":"): r.reached_on for r in rows}


def check(db: Session, user: User, now: datetime = NOW) -> dict[str, Any]:
    answer = achievements.check(db, user, now=now)
    db.commit()
    return answer


def day(text: str) -> date:
    return date.fromisoformat(text)


# --- the day each was reached -----------------------------------------------------------------------------------------------


def test_plays_and_hours(db: Session) -> None:
    ana = make_user(db, "ana")
    # 40 plays of 3 minutes a day: 2 hours each; then 20: the 100th play is on the 3rd, with 5 hours
    track = days(db, ana, {day("2026-01-01"): 40, day("2026-01-02"): 40, day("2026-01-03"): 20})
    listen(db, ana, Listen(track, at(1, 1, 8), 5_000))  # too short to be a play, but it was listened to
    listen(
        db, ana, *(Listen(track, at(1, 5, n), HOUR, duration_ms=HOUR) for n in range(4))
    )  # 9 hours and 5 seconds
    listen(db, ana, Listen(track, at(1, 7), HOUR, duration_ms=HOUR))  # 10 hours
    expected = {"plays_100": day("2026-01-03"), "hours_10": day("2026-01-07")}
    assert reached(db, ana, "plays", "hours") == expected
    rebuild_now(db, ana, now=NOW)
    assert reached(db, ana, "plays", "hours") == expected
    forget_rollups(db, ana)
    db.execute(delete(ListeningEvent).where(ListeningEvent.played_ms == 5_000))
    db.execute(
        update(ListeningEvent).where(ListeningEvent.started_at == at(1, 7)).values(played_ms=HOUR - 1_000)
    )
    db.commit()
    assert reached(db, ana, "plays", "hours") == {"plays_100": day("2026-01-03")}  # a second is missing


def test_days_are_the_persons(db: Session) -> None:
    ana, ben = make_user(db, "ana", tz="Pacific/Auckland"), make_user(db, "ben")
    track = make_track(db, "Late")
    for user in (ana, ben):
        listen(db, user, *(Listen(track, at(1, 1, 6) + timedelta(minutes=n)) for n in range(99)))
        listen(db, user, Listen(track, at(1, 3, 20)))  # the 4th in Auckland
    assert reached(db, ana, "plays") == {"plays_100": day("2026-01-04")}
    assert reached(db, ben, "plays") == {"plays_100": day("2026-01-03")}


def test_years_of_listening(db: Session) -> None:
    ana = make_user(db, "ana")
    days(db, ana, {day("2023-03-10"): 1, day("2024-06-01"): 1, day("2026-03-09"): 1})
    rows = [f for f in found(db, ana) if f.key == "anniversary"]
    assert [(f.day, f.value) for f in rows] == [(day("2024-03-10"), 1), (day("2025-03-10"), 2)]
    days(db, ana, {day("2026-03-10"): 1})  # listening again on the day itself reaches the third
    assert [f.day for f in found(db, ana) if f.key == "anniversary"][-1] == day("2026-03-10")


def test_artists_and_decades(db: Session) -> None:
    ana = make_user(db, "ana")
    years = {0: 1964, 1: 1975, 2: 1983, 3: 1999, 4: 1991}  # four decades
    early = [song(db, f"S{n}", artist=f"Artist {n}", year=years.get(n)) for n in range(98)]
    listen(db, ana, *(Listen(t, at(1, 2, 8) + timedelta(minutes=4 * n)) for n, t in enumerate(early)))
    listen(db, ana, Listen(song(db, "Fifth", artist="Artist 5", year=2001), at(1, 4)))
    assert reached(db, ana, "artists", "decades") == {"decades_5": day("2026-01-04")}
    both = song(db, "Together", artist="Artist 98", featured=["Artist 99"])  # two more at once
    listen(db, ana, Listen(both, at(1, 9)), Listen(both, at(1, 8), 5_000))
    assert reached(db, ana, "artists", "decades") == {
        "decades_5": day("2026-01-04"), "artists_100": day("2026-01-09")}  # fmt: skip


def _album(db: Session, name: str, artist: str, tracks: int = 4, **about: Any) -> list[Any]:
    album = make_album(db, name, artist)
    for key, value in about.items():
        setattr(album, key, value)
    made = [song(db, f"{name} {n}", artist=artist, album=album) for n in range(tracks)]
    db.commit()
    return made


def test_albums_in_full(db: Session) -> None:
    ana = make_user(db, "ana")
    first = _album(db, "First", "One")
    second, third = _album(db, "Second", "One"), _album(db, "Third", "One")
    _album(db, "Never played", "One", album_type="ep")  # an EP isn't asked for
    for n, when in enumerate(("01-01", "01-02", "01-09", "01-04")):
        listen(db, ana, Listen(first[n], datetime.fromisoformat(f"2026-{when}T10:00:00+00:00")))
    # none of these counts
    short = _album(db, "Short", "Two", 3)
    sampler = _album(db, "Sampler", "Two", compilation=True)
    part = _album(db, "Tracks are missing", "Two", total_tracks=5)
    listen(db, ana, *(Listen(t, at(1, 3)) for t in (*short, *sampler, *part)))
    listen(db, ana, *(Listen(t, at(1, 20)) for t in second), *(Listen(t, at(2, 3)) for t in third[:3]))
    assert reached(db, ana, "first_album", "discography") == {"first_album": day("2026-01-09")}
    listen(db, ana, Listen(third[3], at(2, 8)))
    rows = [f for f in found(db, ana) if f.family in ("first_album", "discography")]
    assert [(f.key, f.day, f.value) for f in rows] == [
        ("first_album", day("2026-01-09"), None), ("discography", day("2026-02-08"), 3)]  # fmt: skip
    assert rows[0].data == {"album_id": str(first[0].album_id)}
    assert rows[1].subject == str(first[0].artist_links[0].artist_id)


def test_new_genres_once_the_history_is_a_month_old(db: Session) -> None:
    ana = make_user(db, "ana")
    rock, jazz, folk = genre(db, "Test rock"), genre(db, "Test jazz"), genre(db, "Test folk")
    listen(
        db, ana, Listen(song(db, "A", genres=[rock]), at(1, 1)), Listen(song(db, "B", genres=[jazz]), at(1, 30)),
        Listen(song(db, "C", genres=[genre(db, "Test bebop", jazz)]), at(2, 20)),  # still jazz
        Listen(song(db, "D", genres=[folk]), at(2, 25)), Listen(song(db, "E", genres=[folk]), at(1, 31, 23)),
        Listen(song(db, "No genre"), at(3, 1)),
    )  # fmt: skip
    rows = [f for f in found(db, ana) if f.key == "new_genre"]
    assert [(f.subject, f.day) for f in rows] == [
        (str(folk.id), day("2026-01-31"))
    ]  # the first day it may be


def test_a_favorite_from_before(db: Session) -> None:
    ana = make_user(db, "ana")
    often = {day("2025-01-01") + timedelta(days=n): 2 for n in range(8)}
    again = days(db, ana, {**often, day("2025-07-09"): 1, day("2026-02-01"): 1})  # 182 days after January 8
    days(db, ana, {**often, day("2025-07-08"): 1})  # a day too soon
    days(db, ana, {**dict(list(often.items())[:7]), day("2025-12-01"): 1})  # on seven days only
    rows = [f for f in found(db, ana) if f.key == "favorite_again"]
    assert [(f.subject, f.day, f.value) for f in rows] == [(str(again.id), day("2025-07-09"), 182)]


def test_nobody_played_anything(db: Session, told: Signals) -> None:
    ana = make_user(db, "ana")
    assert found(db, ana) == []
    assert not achievements.ready(db, ana)
    assert check(db, ana) == {"reached": 0, "new": 0, "told": 0, "full": True}
    assert (achievements.ready(db, ana), told.sent) == (True, [])


# --- what is told -----------------------------------------------------------------------------------------------------------


def _ninety_nine(db: Session, user: User) -> Any:
    return days(db, user, {day("2026-01-10"): 99})


def test_told_once_and_only_when_it_just_happened(db: Session, told: Signals) -> None:
    ana, ben = make_user(db, "ana"), make_user(db, "ben")
    set_preferences(db, ana, achievement_notifications=True)
    track = _ninety_nine(db, ana)
    days(db, ben, {day("2026-01-10"): 120, TODAY: 1})
    for user in (ana, ben):
        check(db, user)
    assert told.sent == []  # the first count says nothing, whatever it finds
    assert stored(db, ben) == {"plays_100": day("2026-01-10")}
    listen(db, ana, Listen(track, NOW - timedelta(hours=1)))
    answer = check(db, ana)
    assert (answer["new"], answer["told"]) == (1, 1)
    (one,) = told.of("milestone")
    assert (one.key, one.value, one.day, one.announce) == ("plays_100", 100, TODAY, True)
    note = db.scalars(select(Notification).where(Notification.user_id == ana.id)).one()
    assert (note.title, note.body) == notify.TEXTS["achievement"]
    assert set(note.data or {}) == {"event", "key", "achievement_id"}
    # counted again, gone and back again: not told a second time
    check(db, ana)
    db.execute(delete(ListeningEvent).where(ListeningEvent.started_at == NOW - timedelta(hours=1)))
    check(db, ana)
    assert stored(db, ana) == {}
    listen(db, ana, Listen(track, NOW - timedelta(minutes=30)))
    check(db, ana)
    assert stored(db, ana) == {"plays_100": TODAY}
    assert len(told.of("milestone")) == 1
    assert achievements.summary(db, ben)["unseen"] == 0
    assert achievements.summary(db, ana)["unseen"] == 1


def test_notifications_are_off_unless_turned_on(db: Session, told: Signals) -> None:
    ana = make_user(db, "ana")
    track = _ninety_nine(db, ana)
    check(db, ana)
    listen(db, ana, Listen(track, NOW - timedelta(hours=1)))
    check(db, ana)
    assert told.names == ["milestone"]
    assert db.scalar(select(func.count()).select_from(Notification)) == 0


def test_plays_that_arrive_late_are_not_told(db: Session, told: Signals) -> None:
    """Played offline three days ago, sent today: it is in the list with its day, and nobody hears of it."""
    ana = make_user(db, "ana")
    track = _ninety_nine(db, ana)
    check(db, ana)
    listen(db, ana, Listen(track, NOW - timedelta(days=3)))
    assert check(db, ana)["new"] == 1
    assert (stored(db, ana), told.of("milestone")) == ({"plays_100": TODAY - timedelta(days=3)}, [])


def test_an_import_is_never_told(db: Session, told: Signals) -> None:
    ana = make_user(db, "ana")
    track = _ninety_nine(db, ana)
    check(db, ana)
    source = make_source(db, ana)
    listen(db, ana, *(Listen(track, NOW - timedelta(minutes=5 * n + 5), source=source) for n in range(5)))
    check(db, ana)
    assert stored(db, ana) == {"plays_100": TODAY}
    assert (told.sent, db.scalar(select(InsightsAchievement.basis))) == ([], "history")
    # on a day with imported plays, nobody can say which of them reached it
    listen(
        db, ana, *(Listen(track, NOW - timedelta(minutes=n + 1), HOUR, duration_ms=HOUR) for n in range(10))
    )
    check(db, ana)
    assert stored(db, ana) == {"plays_100": TODAY, "hours_10": TODAY}
    assert told.of("milestone") == []


def test_at_most_three_at_once(db: Session, told: Signals) -> None:
    ana = make_user(db, "ana")
    old = song(db, "Old", artist="Zero", year=1960)
    listen(db, ana, Listen(old, at(1, 1)))
    check(db, ana)
    news = _album(db, "New", "New one")
    for n, track in enumerate(news):
        track.release_year = 1970 + 10 * n
    db.commit()
    listen(
        db,
        ana,
        *(
            Listen(t, NOW - timedelta(hours=n + 1), 3 * HOUR, duration_ms=3 * HOUR)
            for n, t in enumerate(news)
        ),
    )
    listen(db, ana, *(Listen(old, NOW - timedelta(minutes=n)) for n in range(95)))
    achievements.count_again(db, ana.id)  # everything, not only what is cheap
    check(db, ana)
    assert stored(db, ana) == dict.fromkeys(("hours_10", "plays_100", "first_album", "decades_5"), TODAY)
    assert [m.key for m in told.of("milestone")] == ["hours_10", "plays_100", "first_album"]


def test_time_machine_tells_about_the_first_listen_itself(db: Session, told: Signals) -> None:
    ana, ben = make_user(db, "ana"), make_user(db, "ben")
    timemachine_preferences.update(db, ben, {"enabled": False})
    for user in (ana, ben):
        track = days(db, user, {day("2025-03-18"): 1})
        check(db, user)
        listen(db, user, Listen(track, NOW - timedelta(hours=1)))
        check(db, user)
        assert stored(db, user) == {"anniversary:1": TODAY}
    assert [(name, user) for name, user, _ in told.sent] == [("milestone", ben.id)]


def test_a_streak_once(db: Session, told: Signals) -> None:
    ana = make_user(db, "ana")
    track = days(
        db, ana, {TODAY - timedelta(days=n): 1 for n in range(2, 7)}
    )  # five days until the day before yesterday
    check(db, ana, NOW - timedelta(days=1))
    listen(db, ana, Listen(track, NOW - timedelta(days=1, hours=1)))
    check(db, ana)
    assert told.of("streak") == []  # six, as yesterday counts
    listen(db, ana, Listen(track, NOW - timedelta(hours=1)))
    for hour in (0, 1):
        check(db, ana, NOW + timedelta(hours=hour))
    ((_, user_id, data),) = [s for s in told.sent if s[0] == "streak"]
    assert (user_id, data.days, data.day) == (ana.id, 7, TODAY)
    listen(db, ana, Listen(track, NOW + timedelta(hours=23)))
    check(db, ana, NOW + timedelta(days=1))  # eight
    assert len(told.of("streak")) == 1


def test_another_favorite_artist(db: Session, told: Signals) -> None:
    ana = make_user(db, "ana")
    one, two = song(db, "One", artist="One"), song(db, "Two", artist="Two")
    first, second = one.artist_links[0].artist_id, two.artist_links[0].artist_id
    days(db, ana, {day("2026-03-01"): 12}, one)
    days(db, ana, {day("2025-11-01"): 50}, two)  # more than 90 days ago
    check(db, ana)
    listen(db, ana, *(Listen(two, NOW - timedelta(minutes=5 * n + 5)) for n in range(12)))
    check(db, ana)
    assert told.of("favorite_artist") == []  # as many as the other one
    listen(db, ana, Listen(two, NOW - timedelta(minutes=2)))
    check(db, ana)
    check(db, ana)
    (change,) = told.of("favorite_artist")
    assert (change.artist_id, change.previous_artist_id, change.plays) == (second, first, 13)
    listen(db, ana, *(Listen(one, NOW + timedelta(minutes=n)) for n in range(3)))
    check(db, ana, NOW + timedelta(hours=1))
    assert told.of("favorite_artist")[-1].artist_id == first
    listen(db, ana, *(Listen(two, NOW + timedelta(minutes=70 + n)) for n in range(5)))
    check(db, ana, NOW + timedelta(hours=2))  # back and forth in the same month: enough was said
    assert len(told.of("favorite_artist")) == 2


def test_a_new_genre_once(db: Session, told: Signals) -> None:
    ana = make_user(db, "ana")
    days(db, ana, {day("2026-01-01"): 1}, song(db, "A", genres=["Test rock"]))
    check(db, ana)
    folk = song(db, "B", genres=["Test folk"])
    listen(db, ana, Listen(folk, NOW - timedelta(hours=1)))
    achievements.count_again(db, ana.id)
    check(db, ana)
    achievements.count_again(db, ana.id)
    check(db, ana)
    (new,) = told.of("genre_discovered")
    assert (new.genre_id, new.track_id, new.day) == (genre(db, "Test folk").id, folk.id, TODAY)
    assert [m.key for m in told.of("milestone")] == ["new_genre"]


# --- when the history changes ------------------------------------------------------------------------------------------------


def test_deleted_and_corrected_history(db: Session, told: Signals) -> None:
    ana = make_user(db, "ana")
    track = days(db, ana, {day("2026-01-10"): 60, day("2026-01-20"): 60})
    album = _album(db, "First", "One")
    listen(db, ana, *(Listen(t, at(2, 1)) for t in album))
    check(db, ana)
    assert stored(db, ana) == {"plays_100": day("2026-01-20"), "first_album": day("2026-02-01")}
    row = db.scalar(select(InsightsAchievement.id).where(InsightsAchievement.key == "plays_100"))
    # corrected: 40 of them were earlier
    ids = list(db.scalars(select(ListeningEvent.id).where(ListeningEvent.started_at >= at(1, 20), ListeningEvent.track_id == track.id)
                          .order_by(ListeningEvent.started_at).limit(40)))  # fmt: skip
    db.execute(update(ListeningEvent).where(ListeningEvent.id.in_(ids)).values(started_at=at(1, 12)))
    check(db, ana)
    assert stored(db, ana) == {"plays_100": day("2026-01-12"), "first_album": day("2026-02-01")}
    assert db.scalar(select(InsightsAchievement.id).where(InsightsAchievement.key == "plays_100")) == row
    # deleted: an album's play and half of the rest, noticed the same hour
    db.execute(delete(ListeningEvent).where(ListeningEvent.track_id == album[0].id))
    db.execute(delete(ListeningEvent).where(ListeningEvent.id.in_(ids)))
    check(db, ana)
    assert (stored(db, ana), told.sent) == ({}, [])


def test_a_changed_library_takes_nothing_away(db: Session) -> None:
    ana = make_user(db, "ana")
    for name in ("First", "Second", "Third"):
        listen(db, ana, *(Listen(t, at(2, 1)) for t in _album(db, name, "One")))
    check(db, ana)
    before = stored(db, ana)
    assert len(before) == 2
    _album(db, "Fourth", "One")  # bought since: not every album was heard any more
    achievements.count_again(db, ana.id)
    check(db, ana)
    assert stored(db, ana) == before
    achievements.count_again(db, ana.id, strict=True)  # the history itself changed: worked out from nothing
    check(db, ana)
    assert list(stored(db, ana)) == ["first_album"]


def test_deleted_history(db: Session, dispatched: list[tuple[str, dict[str, Any]]]) -> None:
    """What the deletion of a part of the history calls: what was reached in it is gone at once."""
    ana, ben = make_user(db, "ana"), make_user(db, "ben")
    for user in (ana, ben):
        track = days(db, user, {day("2026-01-10"): 100})
        listen(db, user, *(Listen(track, at(2, 1, n), HOUR, duration_ms=HOUR) for n in range(5)))
        check(db, user)
    assert stored(db, ana) == {"plays_100": day("2026-01-10"), "hours_10": day("2026-02-01")}
    db.execute(
        delete(ListeningEvent).where(ListeningEvent.user_id == ana.id, ListeningEvent.started_at >= at(2, 1))
    )
    achievements.history_deleted(db, ana.id, since=day("2026-02-01"), until=day("2026-02-28"))
    db.commit()
    assert stored(db, ana) == {"plays_100": day("2026-01-10")}
    assert len(stored(db, ben)) == 2
    assert run_jobs_inline(dispatched) == ["completed"]
    state = db.get(InsightsAchievementState, ana.id, populate_existing=True)
    assert state is not None and "strict" not in state.data
    achievements.history_deleted(db, ana.id)
    assert stored(db, ana) == {}


def test_turned_off(db: Session, told: Signals, dispatched: list[tuple[str, dict[str, Any]]]) -> None:
    ana = make_user(db, "ana")
    track = _ninety_nine(db, ana)
    check(db, ana)
    set_preferences(db, ana, achievements=False)
    listen(db, ana, Listen(track, NOW - timedelta(hours=1)))
    check(db, ana)
    assert (stored(db, ana), told.sent) == ({}, [])
    set_preferences(db, ana, enabled=False)
    rebuild_now(db, ana, now=NOW)
    assert achievements._due(db, NOW + timedelta(hours=1)) == 0
    assert (
        db.scalar(select(func.count()).select_from(InsightsJob).where(InsightsJob.kind == "achievements"))
        == 0
    )


def test_who_is_looked_at_every_hour(db: Session, dispatched: list[tuple[str, dict[str, Any]]]) -> None:
    now = datetime.now(UTC)
    ana, ben = make_user(db, "ana"), make_user(db, "ben")
    make_user(db, "nobody")
    for user in (ana, ben):
        listen(db, user, Listen(make_track(db, user.username), now - timedelta(days=2)))
    assert achievements._due(db, now) == 2
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed", "completed"]
    later = datetime.now(UTC) + timedelta(minutes=10)
    for user in (ana, ben):
        db.execute(
            update(InsightsAchievementState)
            .where(InsightsAchievementState.user_id == user.id)
            .values(checked_at=later)
        )
    assert achievements._due(db, later) == 0
    db.execute(
        update(InsightsAchievementState)
        .where(InsightsAchievementState.user_id == ana.id)
        .values(checked_at=now - timedelta(hours=1))
    )
    assert achievements._due(db, later) == 1  # only Ana's play came after she was looked at


# --- the list --------------------------------------------------------------------------------------------------------------------


def _rows(db: Session, user: User) -> list[InsightsAchievement]:
    return achievements.listing(db, user)


def test_the_list_in_words(db: Session) -> None:
    ana, ben = make_user(db, "ana"), make_user(db, "ben")
    tracks = _album(db, "First", "One")
    listen(db, ana, *(Listen(t, at(2, 1)) for t in tracks))
    days(db, ana, {day("2026-01-10"): 100}, tracks[0])
    listen(db, ana, Listen(song(db, "B", genres=["Test folk"]), at(3, 1)))
    check(db, ana)
    rows = _rows(db, ana)
    about = achievements.describe(db, ana, rows)
    assert [(about[r.id].title, about[r.id].detail, about[r.id].reached) for r in rows] == [
        ("A genre you hadn't played before", "Test folk", "1 March 2026"),
        ("First album heard in full", "First by One", "1 February 2026"),
        ("100 plays", "", "10 January 2026"),
    ]  # fmt: skip
    subject = about[rows[1].id].subject
    assert subject is not None and (subject["kind"], subject["label"]) == ("album", "First")
    # pages, one family, and whose they are
    assert achievements.listing(db, ana, limit=1) == rows[:1]
    assert achievements.listing(db, ana, before=(rows[0].reached_on, rows[0].id)) == rows[1:]
    assert achievements.listing(db, ana, family="plays") == rows[2:]
    assert _rows(db, ben) == []
    assert achievements.summary(db, ana)["families"] == {
        **dict.fromkeys(achievements.FAMILIES, 0), "new_genre": 1, "first_album": 1, "plays": 1}  # fmt: skip
    with pytest.raises(NotFound):
        achievements.for_card(db, ben, rows[0].id)


def test_names_the_person_may_not_see_any_more(db: Session) -> None:
    ana = make_user(db, "ana", role="restricted", hide_explicit=True)
    tracks = _album(db, "First", "One")
    listen(db, ana, *(Listen(t, at(2, 1)) for t in tracks))
    check(db, ana)
    for t in tracks:
        t.explicit = True
    db.commit()
    (row,) = _rows(db, ana)
    about = achievements.describe(db, ana, [row])[row.id]
    assert (about.detail, about.subject) == (achievements.GONE, None)


def test_seen(db: Session) -> None:
    ana, ben = make_user(db, "ana"), make_user(db, "ben")
    for user in (ana, ben):
        for n in range(3):
            db.add(InsightsAchievement(user_id=user.id, key="anniversary", subject_key=str(n), reached_on=TODAY, value=n, data={}))  # fmt: skip
    db.commit()
    mine, theirs = _rows(db, ana), _rows(db, ben)
    assert achievements.mark_seen(db, ana, [mine[0].id, theirs[0].id]) == 1
    assert achievements.mark_seen(db, ana) == 2
    assert achievements.summary(db, ben)["unseen"] == 3


def test_merged_music_keeps_them(db: Session) -> None:
    ana = make_user(db, "ana")
    old, new, track, kept, other, album, some = (uuid.uuid4() for _ in range(7))
    for key, subject, data in (
        ("discography", str(old), {"artist_id": str(old)}), ("new_genre", str(some), {"genre_id": str(some)}),
        ("favorite_again", str(track), {"track_id": str(track)}), ("favorite_again", str(kept), {"track_id": str(kept)}),
        ("first_album", "", {"album_id": str(other)}),
    ):  # fmt: skip
        db.add(InsightsAchievement(user_id=ana.id, key=key, subject_key=subject, reached_on=TODAY, data=data))
    db.add(InsightsAchievementState(user_id=ana.id, data={"favorite_artist": str(old)}))
    db.commit()
    merges.merged(db, "artist", old, new)
    merges.merged(db, "track", track, kept)
    merges.merged(db, "album", other, album)
    db.commit()
    assert sorted((r.key, r.subject_key, r.data) for r in _rows(db, ana)) == [
        ("discography", str(new), {"artist_id": str(new)}), ("favorite_again", str(kept), {"track_id": str(kept)}),
        ("first_album", "", {"album_id": str(album)}), ("new_genre", str(some), {"genre_id": str(some)}),
    ]  # fmt: skip
    state = db.get(InsightsAchievementState, ana.id, populate_existing=True)
    assert state is not None and state.data == {"favorite_artist": str(new)}


# --- for others -------------------------------------------------------------------------------------------------------------------


def test_public_achievements(db: Session) -> None:
    """61 plays others may see and 39 more on March 12: the 100th was played in March. With her hidden plays, Ana had 100 in
    February, and the date would say so."""
    extra = datetime.combine(day("2026-03-12"), time(8), tzinfo=UTC)
    w = world(db)
    for user in (w.ana, w.twin):
        listen(db, user, *(Listen(w.lib["Gamma 2"], extra + timedelta(minutes=4 * n)) for n in range(39)))
    said = {}
    for user in (w.ana, w.twin):
        with scope.as_person(db, user):
            said[user.username] = achievements.public(db, outside.scope_for(db, user, now=NOW))
    assert [(a.title, a.reached, a.reached_on) for a in said["ana"]] == [
        ("100 plays", "March 2026", day("2026-03-01"))
    ]
    assert said["ana"] == said["twin"]
    assert reached(db, w.ana, "plays")["plays_100"] < day("2026-03-01")


PUSHING = re.compile(
    r"!|almost|only \d|to go\b|keep (it|going|up)|don't (stop|lose|miss)|next (one|goal|level)|unlock|earn|badge|reward|congrat|"
    r"well done|great|amazing|awesome|impressive|goal|challenge|compet|beat |rank|better than|more than others|level|score|"
    r"hurry|remind|come back|lose|lost|fail|share (it|this)",
    re.I,
)


def test_nothing_pushes_anybody() -> None:
    texts = [achievements.DIFFERENCE, *notify.TEXTS["achievement"]]
    for family in achievements.FAMILIES.values():
        texts += [family.label, family.description]
    for key, family_key in achievements.KEYS.items():
        data = {"first_day": "2024-01-01"}
        for names in ({}, {(kind, "x"): _label() for kind in ("album", "artist", "genre", "track")}):
            row = InsightsAchievement(key=key, subject_key="", reached_on=TODAY, value=600,
                                      data={**data, **{f"{k}_id": "x" for k in ("album", "artist", "genre", "track")}})  # fmt: skip
            about = achievements._about(row, names)
            texts += [about.title, about.detail, about.reached]
        assert family_key in achievements.FAMILIES
    for said in texts:
        assert not PUSHING.search(said), said


def _label() -> Any:
    from sonara.services.insights.query.datasets import Label

    return Label("Name", detail="Somebody")


# --- in the API ------------------------------------------------------------------------------------------------------


def test_the_list_in_the_api(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    ana = make_user(db, "ana")
    make_user(db, "ben")
    url = "/api/v1/insights/achievements"
    api, other = (login(TestClient(app), name, PASSWORD) for name in ("ana", "ben"))
    empty = api.get(url).json()
    assert (
        empty["enabled"]
        and not empty["ready"]
        and empty["items"] == []
        and empty["note"] == achievements.DIFFERENCE
    )

    _ninety_nine(db, ana)
    check(db, ana)
    listen(db, ana, Listen(song(db, "Last"), NOW - timedelta(hours=2)))
    check(db, ana)
    body = api.get(url).json()
    assert body["ready"] and body["unseen"] == len([i for i in body["items"] if not i["seen"]]) > 0
    plays = next(i for i in body["items"] if i["key"] == "plays_100")
    assert (plays["title"], plays["reached_on"], plays["basis"], plays["outside"]) == (
        "100 plays",
        "2026-03-18",
        "native",
        True,
    )
    assert plays["drill"] == {"dataset": "history_days", "period": {"from": "2026-03-18", "to": "2026-03-18"}}
    behind = api.post("/api/v1/insights/items", json=plays["drill"])
    assert behind.status_code == 200 and behind.json()["items"]
    assert [f["count"] for f in body["families"] if f["key"] == "plays"] == [1]
    assert other.get(url).json()["items"] == []

    first = api.get(f"{url}?limit=1").json()
    rest = (
        api.get(f"{url}?limit=100&cursor={first['next_cursor']}").json()["items"]
        if first["next_cursor"]
        else []
    )
    assert [i["id"] for i in (*first["items"], *rest)] == [i["id"] for i in body["items"]]
    assert [i["key"] for i in api.get(f"{url}?family=plays").json()["items"]] == ["plays_100"]
    assert api.get(f"{url}?family=nope").status_code == 422 and api.get(f"{url}?cursor=x").status_code == 400

    assert other.post(f"{url}/seen", json={"ids": [plays["id"]]}).json() == {"marked": 0, "unseen": 0}
    assert api.post(f"{url}/seen", json={"ids": [plays["id"]]}).json()["marked"] == 1
    assert api.post(f"{url}/seen", json={}).json()["unseen"] == 0
    card = {"card": {"kind": "achievement", "subject_id": plays["id"]}}
    assert (
        api.post("/api/v1/insights/cards/preview", json=card).json()["content"]["lead"]["title"]
        == "100 plays"
    )
    assert other.post("/api/v1/insights/cards/preview", json=card).json()["reason"] == "gone"

    set_preferences(db, ana, achievements=False)
    off = api.get(url).json()
    assert not off["enabled"] and off["items"] == [] and off["unseen"] == 0
