"""The soundtracks Insights links to (Phase 43, §58.33): by the artists played most before a year, albums played a lot and
then not for a long time, and genres listened to often then and rarely now. Every expectation is counted by hand."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import TimeMachineMixEntry, TimeMachineMixSnapshot, Track
from sonara.services.timemachine import history, mixes, strategies
from tests.insights_helpers import genre, song
from tests.timemachine_helpers import Play, make_album, make_track, make_user, rebuild_now, seed_events

pytestmark = pytest.mark.integration

TODAY = datetime.now(UTC).replace(hour=9, minute=0, second=0, microsecond=0)


def ago(days: int, n: int = 0) -> datetime:
    return TODAY - timedelta(days=days) + timedelta(minutes=5 * n)


def made(db: Session, user: Any, **config: Any) -> list[TimeMachineMixEntry]:
    snap = mixes.generate(db, user, config)
    assert isinstance(snap, TimeMachineMixSnapshot)
    return list(db.scalars(select(TimeMachineMixEntry).where(TimeMachineMixEntry.snapshot_id == snap.id)
                           .order_by(TimeMachineMixEntry.position)))  # fmt: skip


def keys(entries: list[TimeMachineMixEntry]) -> list[str]:
    return [e.recording_key for e in entries]


def t(track: Track) -> str:
    return f"t:{track.id}"


def test_artists_played_most_before_a_year_take_turns(db: Session) -> None:
    user = make_user(db, "ana", tz="UTC")
    a = [make_track(db, f"A{n}", artist="Most") for n in range(3)]
    b = [make_track(db, f"B{n}", artist="Second") for n in range(2)]
    later = make_track(db, "Later", artist="Later")
    plays = [Play(datetime(2019, 3, 1 + n, 12, tzinfo=UTC), a[0]) for n in range(6)]
    plays += [Play(datetime(2019, 4, 1 + n, 12, tzinfo=UTC), a[1]) for n in range(5)]
    plays += [Play(datetime(2019, 5, 1, 12, tzinfo=UTC), a[2])]
    plays += [Play(datetime(2020, 6, 1 + n, 12, tzinfo=UTC), b[0]) for n in range(3)]
    plays += [Play(datetime(2020, 7, 1 + n, 12, tzinfo=UTC), b[1]) for n in range(2)]
    # the artist played most of all, but only from 2024 on
    plays += [Play(datetime(2024, 2, 1 + n, 12, tzinfo=UTC), later) for n in range(20)]
    seed_events(db, user, plays)
    rebuild_now(db, user)

    entries = made(db, user, strategy="top_artists", periods=["range:2019-01-01..2023-12-31"])
    # Most has 12 plays, Second 5: their first songs, then their second ones, then what is left
    assert keys(entries) == [t(a[0]), t(b[0]), t(a[1]), t(b[1]), t(a[2])]
    assert [e.evidence["artist_rank"] for e in entries] == [1, 2, 1, 2, 1]
    assert entries[0].evidence["plays"] == 6 and entries[0].evidence["kinds"] == ["played"]
    assert entries[0].evidence["reason_label"] == "By one of the artists you played most then"


def test_a_duet_comes_once(db: Session) -> None:
    user = make_user(db, "ana", tz="UTC")
    duet = song(db, "Duet", artist="One", featured=["Two"])
    other = song(db, "Alone", artist="Two")
    seed_events(db, user, [Play(ago(900, n), duet) for n in range(3)] + [Play(ago(901), other)])
    entries = made(db, user, strategy="top_artists")
    assert sorted(keys(entries)) == sorted([t(duet), t(other)])


def test_forgotten_albums_come_in_their_order_and_one_late_song_keeps_an_album(db: Session) -> None:
    user = make_user(db, "ana", tz="UTC")
    albums: dict[str, list[Track]] = {}
    for title, artist in (("Gone", "Left"), ("Kept", "Stays"), ("Single", "Hit")):
        album = make_album(db, title, artist)
        albums[title] = [make_track(db, f"{title} {n}", artist=artist, album=album) for n in (1, 2, 3)]
        for n, track in enumerate(albums[title], start=1):
            track.disc_number, track.track_number = 1, 4 - n  # in the opposite order on the album
    db.commit()
    gone, kept, single = albums["Gone"], albums["Kept"], albums["Single"]
    plays = [Play(ago(800 - d, n), track) for d in range(4) for n, track in enumerate(gone)]  # 12 plays
    plays += [Play(ago(700 - d, n), track) for d in range(5) for n, track in enumerate(kept)]  # 15 plays…
    plays += [Play(ago(20), kept[2])]  # …and one last month
    plays += [Play(ago(600 - d), single[0]) for d in range(30)]  # one song of an album isn't the album
    seed_events(db, user, plays)
    rebuild_now(db, user)

    entries = made(db, user, strategy="forgotten_albums")
    assert keys(entries) == [t(gone[2]), t(gone[1]), t(gone[0])]
    assert {e.evidence["album_plays"] for e in entries} == {12}
    assert entries[0].evidence["last_known_play"] == ago(797).date().isoformat()
    # with fewer plays it wasn't a favorite
    assert made(db, user, strategy="forgotten_albums", forgotten={"min_plays": 13}) == []


def test_genres_left_behind(db: Session) -> None:
    user = make_user(db, "ana", tz="UTC")
    jazz, rock, pop = genre(db, "Test jazz"), genre(db, "Test rock"), genre(db, "Test pop")
    blue = [song(db, f"Blue {n}", artist="Blue", genres=[jazz]) for n in (1, 2)]
    stone = song(db, "Stone", artist="Stone", genres=[rock])
    bubble = song(db, "Bubble", artist="Bubble", genres=[pop])
    plays = [Play(ago(900 - n), blue[0]) for n in range(25)] + [
        Play(ago(860 - n), blue[1]) for n in range(15)
    ]
    plays += [Play(ago(800 - n), stone) for n in range(40)] + [Play(ago(700 - n), bubble) for n in range(10)]
    plays += [Play(ago(300 - n), stone) for n in range(38)] + [Play(ago(200 - n), blue[0]) for n in range(2)]
    seed_events(db, user, plays)
    rebuild_now(db, user)

    # then: jazz 40 of 90, rock 40, pop 10 (too few plays to have been a habit). Now: jazz 2 of 40, rock 38 of 40.
    sc = history.statistics_scope(db, user)
    then = history.recordings(db, sc, date(2000, 1, 1), ago(365).date())
    (left,) = strategies.past_genres(db, sc, then)
    assert (left.id, left.plays, left.share) == (jazz.id, 40, round(40 / 90, 4))
    assert (left.recent_plays, left.recent_share) == (2, 0.05)

    entries = made(db, user, strategy="past_genres")
    assert keys(entries) == [t(blue[0]), t(blue[1])]
    # the plays of the last 12 months aren't "then"
    assert entries[0].evidence["plays"] == 25


def test_without_recent_listening_no_genre_was_left(db: Session) -> None:
    user = make_user(db, "ana", tz="UTC")
    jazz = genre(db, "Test jazz")
    track = song(db, "Blue", artist="Blue", genres=[jazz])
    seed_events(db, user, [Play(ago(900 - n), track) for n in range(40)])
    assert made(db, user, strategy="past_genres") == []
    assert made(db, make_user(db, "new", tz="UTC"), strategy="top_artists") == []


def test_hidden_music_stays_hidden(db: Session) -> None:
    user = make_user(db, "kid", tz="UTC", hide_explicit=True)
    album = make_album(db, "Loud", "Loud")
    tracks = [song(db, f"Loud {n}", artist="Loud", album=album, explicit=n == 3) for n in (1, 2, 3)]
    seed_events(db, user, [Play(ago(800 - d, n), x) for d in range(6) for n, x in enumerate(tracks)])
    from sonara.services import restrictions

    with restrictions.scoped(db, user):
        # two visible songs are too few for an album
        assert made(db, user, strategy="forgotten_albums") == []
        assert t(tracks[2]) not in keys(made(db, user, strategy="top_artists"))
