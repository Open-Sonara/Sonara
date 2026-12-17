"""Sonara Blend (Phase 42): what a taste profile says (decisions §6.1). Keeping them: ``test_blend_taste_keeping.py``."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    DiscoveryFeedback,
    Genre,
    PublicProfile,
    RecommendationHide,
    UserDiscoveryPreferences,
)
from sonara.services import imported_history
from sonara.services.blend import jobs
from sonara.services.blend.taste import build
from sonara.services.blend.taste.document import TasteProfile
from tests import blend_helpers as h
from tests import timemachine_helpers as tm
from tests.blend_taste_helpers import built, key


def _id(thing: Any) -> str:
    return str(thing.id)


def _affinity(found: TasteProfile, track: Any) -> Any:
    return next((a for a in found.affinities if a.key == key(track)), None)


def test_plays_fall_into_the_window_they_belong_to(db: Session) -> None:
    ana = h.make_user(db, "ana")
    rock, jazz, pop = h.genre(db, "Rock"), h.genre(db, "Jazz"), h.genre(db, "Pop")
    new = h.song(db, "New", artist="Ada", genres=[rock], year=2021, languages=["en"], moods=["peaceful"], bpm=120,
                 energy=0.8, danceability=0.6, camelot="8A")  # fmt: skip
    last = h.song(db, "Last year", artist="Bo", genres=[jazz], year=1994)
    old = h.song(db, "Old", artist="Cy", genres=[pop], year=1987)
    h.plays(db, ana, new, 10, days_ago=2)
    h.plays(db, ana, last, 8, days_ago=100)
    h.plays(db, ana, old, 12, days_ago=700)
    h.rebuild_now(db, ana)

    found = built(db, ana)
    now, year, earlier = (found.windows[w] for w in ("now", "year", "earlier"))
    assert (now.plays, year.plays, earlier.plays) == (10, 8, 12)
    assert now.of("artists") == {_id(new.display_artists[0]): 1.0}
    assert now.of("genres") == {_id(rock): 1.0}
    assert year.of("genres") == {_id(jazz): 1.0}
    assert earlier.of("genres") == {_id(pop): 1.0}
    assert [w.of("decades") for w in (now, year, earlier)] == [{"2020": 1.0}, {"1990": 1.0}, {"1980": 1.0}]
    assert (
        now.of("languages") == {"en": 1.0}
        and now.of("moods") == {"peaceful": 1.0}
        and now.of("keys") == {"8A": 1.0}
    )
    assert now.sound == {"bpm": 120.0, "energy": 0.8, "danceability": 0.6} and now.sound_known == 1.0
    # what isn't known is unknown, not different
    assert year.known["languages"] == 0.0 and year.of("languages") == {} and year.sound_known == 0.0
    mine = _affinity(found, new)
    assert mine.now > 0 and mine.year == mine.earlier == 0 and mine.plays == mine.plays_year == 10
    older = _affinity(found, old)
    assert older.earlier > 0 and older.now == older.year == 0 and older.plays_year == 0
    assert found.basis.source == "time_machine" and found.basis.plays == 30 and found.basis.plays_year == 18
    assert found.confidence == pytest.approx(30 / 80) and not found.basis.imported
    assert found.windows["now"].listened_ms == 10 * 180_000


def test_counted_months_and_raw_events_say_the_same(db: Session) -> None:
    ana = h.make_user(db, "ana", tz=h.EAST)
    tracks = [
        h.song(db, f"T{n}", artist=f"Artist {n % 3}", genres=["Rock" if n % 2 else "Jazz"]) for n in range(6)
    ]
    for n, track in enumerate(tracks):
        h.plays(db, ana, track, 5 + n, days_ago=20 + 55 * n, every=2)
    raw = built(db, ana)
    assert raw.basis.source == "recent_plays"
    h.rebuild_now(db, ana)
    counted = built(db, ana)
    assert counted.basis.source == "time_machine"
    raw_data, counted_data = raw.to_json(), counted.to_json()
    for part in ("windows", "chosen", "likes", "dislikes", "versions"):
        assert raw_data[part] == counted_data[part], part
    assert {a.key: (a.plays, a.first_on, a.last_on) for a in raw.affinities} == {
        a.key: (a.plays, a.first_on, a.last_on) for a in counted.affinities
    }


def test_without_time_machine_only_the_last_year_is_read(db: Session) -> None:
    ana = h.make_user(db, "ana")
    new, old = h.song(db, "New"), h.song(db, "Old")
    h.plays(db, ana, new, 25, days_ago=2)
    h.plays(db, ana, old, 40, days_ago=500)
    tm.set_prefs(db, ana, enabled=False)
    found = built(db, ana)
    assert found.basis.source == "recent_plays" and found.basis.warnings == ["time_machine_off"]
    assert found.basis.plays == 25 and _affinity(found, old) is None and found.windows["earlier"].empty
    # what is new or played again can't be told without the years before
    assert (
        found.habits.discovery is None
        and found.habits.repeats is None
        and found.habits.completion is not None
    )

    tm.set_prefs(db, ana, enabled=True)
    counting = built(db, ana)
    assert counting.basis.warnings == ["history_counting"] and counting.basis.plays == 25
    h.rebuild_now(db, ana)
    full = built(db, ana)
    assert full.basis.warnings == [] and full.basis.plays == 65 and _affinity(full, old) is not None


def test_someone_new_without_older_listening_gets_no_warning(db: Session) -> None:
    ana = h.make_user(db, "ana")
    h.plays(db, ana, h.song(db, "New"), 5)
    assert built(db, ana).basis.warnings == []


def test_imported_history_follows_what_recommendations_may_use(db: Session) -> None:
    ana = h.make_user(db, "ana")
    spotify, other = h.make_source(db, ana), h.make_source(db, ana, "Deezer", "deezer")
    track, theirs = h.song(db, "Here"), h.song(db, "Imported")
    h.plays(db, ana, track, 10, days_ago=3)
    h.plays(db, ana, theirs, 10, days_ago=4, source=spotify)
    h.plays(db, ana, theirs, 3, days_ago=4, source=other)
    h.rebuild_now(db, ana)
    everything = built(db, ana)
    assert everything.basis.plays == 23 and everything.basis.imported

    imported_history.save(db, ana, {"excluded_source_ids": [str(other.id)]})
    db.commit()
    assert built(db, ana).basis.plays == 20
    scopes = {**dict.fromkeys(imported_history.SCOPES, True), "recommendations": False}
    imported_history.save(db, ana, scopes)
    db.commit()
    mine = built(db, ana)
    assert mine.basis.plays == 10 and not mine.basis.imported and _affinity(mine, theirs) is None


def test_unmatched_imports_count_by_artist_but_are_no_tracks(db: Session) -> None:
    ana = h.make_user(db, "ana")
    ada = h.song(db, "Known", artist="Ada").display_artists[0]
    source = h.make_source(db, ana)
    at = utcnow() - timedelta(days=5)
    h.seed_events(db, ana, [h.Play(at=at + timedelta(minutes=5 * n), title="Lost", artist="Ada", source=source)
                            for n in range(6)])  # fmt: skip
    ext = h.make_external(db, "Outside", "Someone")
    db.commit()
    h.plays(db, ana, ext, 4, source=source)
    found = built(db, ana)
    # 6 of the 10 plays count for Ada; Someone isn't in the library, so nobody knows who that is
    assert found.windows["now"].of("artists") == {_id(ada): 1.0}
    assert 0 < found.windows["now"].known["artists"] < 1
    assert [a.key for a in found.affinities] == [f"x:{ext.id}"]

    arrived = h.song(db, "Outside", artist="Someone")
    ext.local_track_id = arrived.id
    db.commit()
    assert [a.key for a in built(db, ana).affinities] == [f"t:{arrived.id}"]


def test_an_import_without_lengths_says_nothing_about_finishing(db: Session) -> None:
    ana = h.make_user(db, "ana")
    source = h.make_source(db, ana)
    track = h.song(db, "One")
    h.plays(db, ana, track, 30, days_ago=3, source=source, played_ms=None, completed=False)
    found = built(db, ana)
    assert found.habits.completion is None and _affinity(found, track).completion is None
    h.plays(db, ana, track, 30, days_ago=3, completed=True)
    assert built(db, ana).habits.completion == 1.0


def test_private_plays_are_left_out_unless_shared(db: Session) -> None:
    ana = h.make_user(db, "ana")
    open_, secret = h.song(db, "Open"), h.song(db, "Secret")
    noon = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    for at in (noon - timedelta(days=200), noon - timedelta(days=5)):
        h.seed_events(db, ana, [h.Play(at=at + timedelta(minutes=4 * n), track=secret) for n in range(10)])
        h.seed_events(
            db, ana, [h.Play(at=at + timedelta(hours=3, minutes=4 * n), track=open_) for n in range(6)]
        )
        h.private_session(db, ana, at - timedelta(minutes=1), at + timedelta(hours=1))
    for counted in (False, True):
        if counted:
            h.rebuild_now(db, ana)
        without = built(db, ana)
        assert _affinity(without, secret) is None and without.basis.plays == 12, counted
        assert without.windows["year"].plays == 6 and without.windows["now"].plays == 6
        assert without.habits.plays_per_day == 6.0
        with_them = built(db, ana, with_private=True)
        assert (
            with_them.basis.plays == 32
            and _affinity(with_them, secret).plays == 20
            and with_them.with_private
        )
        assert without.basis.warnings == []


def test_a_private_session_from_before_windows_were_kept_is_said(db: Session) -> None:
    ana = h.make_user(db, "ana")
    h.plays(db, ana, h.song(db, "One"), 5, days_ago=30)
    db.add(PublicProfile(user_id=ana.id, private_until=utcnow() - timedelta(days=20)))
    db.commit()
    assert built(db, ana).basis.warnings == ["private_plays_unknown"]
    assert built(db, ana, with_private=True).basis.warnings == []


def test_only_listening_from_the_chosen_day_on(db: Session) -> None:
    ana = h.make_user(db, "ana")
    before, after = h.song(db, "Before"), h.song(db, "After")
    h.plays(db, ana, before, 10, days_ago=40)
    h.plays(db, ana, after, 10, days_ago=3)
    h.like(db, ana, before)
    h.rebuild_now(db, ana)
    since = utcnow().date() - timedelta(days=20)
    found = built(db, ana, since=since)
    assert found.since == since and found.basis.plays == 10
    # what they said about music isn't listening: the like stays, without its plays
    liked = _affinity(found, before)
    assert liked.liked and liked.plays == 0 and liked.first_on is None and liked.now == 0
    assert found.basis.first_on is not None and found.basis.first_on >= since
    assert found.habits.discovery is None


def test_opinions(db: Session) -> None:
    ana = h.make_user(db, "ana")
    rock = h.genre(db, "Rock")
    loved, good, bad, hidden = (
        h.song(db, t, artist=f"A {t}", genres=[rock]) for t in ("Loved", "Good", "Bad", "Hid")
    )
    album = h.make_album(db, "Record", "Ada")
    h.song(db, "On it", artist="Ada", album=album)
    artist, no, cy = h.make_artist(db, "Bo"), h.song(db, "By No", artist="No"), h.make_artist(db, "Cy")
    db.commit()
    h.like(db, ana, loved, album, artist)
    h.rate(db, ana, good, 4)
    h.rate(db, ana, bad, 1)
    h.plays(db, ana, hidden, 30)
    h.plays(db, ana, no, 30)
    db.add(RecommendationHide(user_id=ana.id, entity_type="track", entity_id=hidden.id))
    db.add(RecommendationHide(user_id=ana.id, entity_type="artist", entity_id=no.display_artists[0].id))
    db.add(DiscoveryFeedback(user_id=ana.id, subject="genre", subject_key="jazz", action="hide"))
    db.add(DiscoveryFeedback(user_id=ana.id, subject="artist", subject_key="bo", action="more"))
    db.add(UserDiscoveryPreferences(user_id=ana.id, interests={
        "artists": ["Cy"], "genres": ["Pop"], "periods": ["1980s", "1995-2004"], "languages": ["German"]}))  # fmt: skip
    db.commit()
    jazz, pop = (db.scalar(select(Genre).where(Genre.name == n)) for n in ("Jazz", "Pop"))

    found = built(db, ana)
    assert set(found.likes.tracks) == {key(loved), key(good)}
    assert found.likes.albums == [_id(album)] and found.likes.artists == [_id(artist)]
    assert set(found.dislikes.tracks) == {key(bad), key(hidden)}
    assert found.dislikes.artists == [_id(no.display_artists[0])] and found.dislikes.genres == [_id(jazz)]
    assert {a.key for a in found.affinities} == {key(loved), key(good)}
    assert _affinity(found, good).rating == 4 and _affinity(found, loved).said == 0.6
    chosen = found.chosen
    assert {"1980", "1990", "2000"} <= set(chosen.of("decades")) and chosen.of("languages") == {"de": 1.0}
    assert {_id(cy), _id(artist)} <= set(chosen.of("artists")) and {_id(rock), _id(pop)} <= set(
        chosen.of("genres")
    )
    assert found.basis.likes == 4


def test_artists_hidden_on_the_public_profile_are_nowhere(db: Session) -> None:
    ana = h.make_user(db, "ana")
    album = h.make_album(db, "Guilty album", "Shame")
    shame, fine = h.song(db, "Guilty", artist="Shame", album=album), h.song(db, "Fine", artist="Fine")
    artist = shame.display_artists[0]
    h.plays(db, ana, shame, 20)
    h.plays(db, ana, fine, 5)
    h.like(db, ana, shame, artist, album)
    db.add(PublicProfile(user_id=ana.id, hidden_artist_ids=[artist.id]))
    db.commit()
    raw = str(built(db, ana).to_json())
    for gone in (shame, artist, album):
        assert _id(gone) not in raw
    assert _id(fine) in raw


def test_a_restricted_person_only_has_what_they_may_see(db: Session) -> None:
    ana = h.make_user(db, "ana", hide_explicit=True)
    clean, explicit = h.song(db, "Clean", artist="Ada"), h.song(db, "Explicit", artist="Rude", explicit=True)
    h.plays(db, ana, clean, 5)
    h.plays(db, ana, explicit, 50)
    h.like(db, ana, explicit)
    found = built(db, ana)
    assert [a.key for a in found.affinities] == [key(clean)] and found.basis.plays == 5
    assert _id(explicit) not in str(found.to_json()) and _id(explicit.display_artists[0]) not in str(
        found.to_json()
    )


def test_sixty_plays_and_a_hundred_times_as_many_compare(db: Session) -> None:
    """The same music: the shares and the strongest tracks agree, only the confidence tells them apart."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    tracks = [
        h.song(db, f"T{n}", artist=f"Artist {n}", genres=["Rock" if n < 7 else "Jazz"]) for n in range(10)
    ]
    start = utcnow() - timedelta(days=30)
    for user, times in ((ana, 6), (ben, 600)):
        h.seed_events(db, user, [h.Play(at=start + timedelta(minutes=n), track=tracks[n % 10])
                                 for n in range(10 * times)])  # fmt: skip
    small, big = built(db, ana), built(db, ben)
    assert small.windows["now"].of("genres") == big.windows["now"].of("genres")
    for track in tracks:
        a, b = _affinity(small, track), _affinity(big, track)
        assert abs(a.now - b.now) < 0.01
    assert small.confidence >= 0.5 and big.confidence > 0.98


def test_one_track_on_repeat_doesnt_make_a_taste(db: Session) -> None:
    ana = h.make_user(db, "ana")
    repeat = h.song(db, "Again", artist="Loop", genres=["Pop"])
    others = [h.song(db, f"T{n}", artist=f"A{n}", genres=["Rock"]) for n in range(18)]
    h.plays(db, ana, repeat, 200, days_ago=1, every=0.01)
    for track in others:
        h.plays(db, ana, track, 5)
    shares = built(db, ana).windows["now"].of("artists")
    assert shares[_id(repeat.display_artists[0])] < 0.25


def test_recently_discovered_and_forgotten(db: Session) -> None:
    ana = h.make_user(db, "ana")
    habit, found_, once, gone = (h.song(db, t) for t in ("Habit", "Found", "Once", "Gone"))
    h.plays(db, ana, habit, 60, days_ago=1, every=7)
    h.plays(db, ana, found_, 5, days_ago=3, every=3)
    h.plays(db, ana, once, 4, days_ago=3, every=0.001)
    h.plays(db, ana, gone, 25, days_ago=600, every=2)
    h.rebuild_now(db, ana)
    result = built(db, ana)
    assert [d.key for d in result.discovered] == [key(found_)]
    assert [f.key for f in result.forgotten] == [key(gone)] and result.forgotten[0].plays == 25
    assert result.habits.discovery is not None and result.habits.discovery < 0.3


def test_paused_history_isnt_a_change_of_taste(db: Session) -> None:
    ana = h.make_user(db, "ana")
    h.plays(db, ana, h.song(db, "Old"), 30, days_ago=500)
    h.rebuild_now(db, ana)
    ana.history_enabled = False
    db.commit()
    found = built(db, ana)
    assert found.basis.warnings == ["history_paused"] and found.forgotten == []


def test_what_time_machine_leaves_out_is_left_out(db: Session) -> None:
    from sonara.services.timemachine import exclusions

    ana = h.make_user(db, "ana")
    sleep, music = h.song(db, "White noise"), h.song(db, "Music")
    h.plays(db, ana, sleep, 100, days_ago=2, every=1)
    h.plays(db, ana, music, 10)
    exclusions.create(db, ana, {"kind": "track", "id": sleep.id})
    db.commit()
    assert built(db, ana).basis.plays == 10
    h.rebuild_now(db, ana)
    assert built(db, ana).basis.plays == 10


def test_an_empty_history(db: Session) -> None:
    ana = h.make_user(db, "ana")
    found = built(db, ana)
    assert found.empty and found.confidence == 0 and found.basis.warnings == []


def test_nobody_elses_listening_is_read(db: Session) -> None:
    """BT9: every statement that touches people's plays, likes or ratings names the one person."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    track, theirs = h.song(db, "Mine"), h.song(db, "Theirs", artist="Ben's")
    h.plays(db, ana, track, 30)
    h.plays(db, ben, theirs, 300)
    h.like(db, ben, theirs, theirs.display_artists[0])
    h.rebuild_now(db, ana)
    seen: list[tuple[str, Any]] = []

    def record(conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool) -> None:
        seen.append((statement, parameters))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        found = built(db, ana)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    personal = ("listening_events", "timemachine_months", "timemachine_days", "favorites", "user_ratings",
                "user_track_statistics", "recommendation_hides", "discovery_feedback", "private_sessions")  # fmt: skip
    checked = 0
    for statement, parameters in seen:
        if any(f" {name}" in statement for name in personal):
            assert "user_id" in statement and str(ana.id) in str(parameters), statement
            checked += 1
    assert checked > 5
    assert _id(theirs.display_artists[0]) not in str(found.to_json())


def test_days_are_the_persons_own(db: Session) -> None:
    """Windows end at the person's midnight, not the server's."""
    east = h.make_user(db, "east", tz="Pacific/Auckland")
    track = h.song(db, "One")
    now = datetime(2027, 3, 1, 20, 0, tzinfo=UTC)  # already the 2nd over there
    h.seed_events(db, east, [h.Play(at=datetime(2027, 1, 16, 5, 0, tzinfo=UTC), track=track)])
    with jobs.as_person(db, east):
        rd = build.reading(db, east, now=now)
    assert rd.sc.today == date(2027, 3, 2) and rd.now_start == date(2027, 1, 17)
    assert built(db, east, now=now).windows["year"].plays == 1
