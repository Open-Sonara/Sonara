"""Phase 43 (§58.15): what became of recommendations steers the next ones only for somebody who turned that on, and never
against what they said themselves. Also ID17: the recommendation index of one set of restrictions never serves another."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Favorite, ListeningEvent, RecommendationHide, RecommendationOffer, User, UserRating
from sonara.providers.catalog.base import ExternalTrack
from sonara.services import restrictions
from sonara.services.discovery import library_index, profile, recommend
from sonara.services.external_discovery import engine
from sonara.services.insights.discovery import learning, offers
from tests import insights_helpers as h

pytestmark = pytest.mark.integration


@pytest.fixture
def music(db: Session) -> dict[str, Any]:
    """Four genres of twelve tracks by four artists each, and somebody who plays house and jazz."""
    user = h.make_user(db, "ana")
    found: dict[str, Any] = {"user": user, "tracks": {}, "genres": {}}
    for name in ("House", "Techno", "Jazz", "Folk"):
        genre = found["genres"][name] = h.genre(db, name)
        for a in range(4):
            artist = h.make_artist(db, f"{name} Act {a}")
            for n in range(3):
                title = f"{name} {a}{n}"
                found["tracks"][title] = h.song(db, title, artist=artist, genres=[genre])
    db.commit()
    for title, plays in {"House 00": 6, "House 10": 5, "House 20": 4, "Jazz 20": 3, "Jazz 30": 2}.items():
        for n in range(plays):
            _play(db, user, found["tracks"][title], days_ago=20 + n)
    db.commit()
    library_index.clear_cache()
    return found


def _play(
    db: Session, user: User, track: Any, *, days_ago: float, skipped: bool = False, **more: Any
) -> None:
    db.add(ListeningEvent(user_id=user.id, track_id=track.id, client_event_id=uuid.uuid4().hex,
                          started_at=utcnow() - timedelta(days=days_ago), played_ms=4_000 if skipped else 190_000,
                          duration_ms=200_000, counted=not skipped, completed=not skipped, skipped=skipped, **more))  # fmt: skip


def _mixes(db: Session, user: User) -> dict[str, list[str]]:
    return {m.id: list(m.track_ids) for m in recommend.generate(db, user)[1]}


def _ignored_for_weeks(db: Session, user: User, algorithm: str, surface: str = "mix", *, count: int = 120,
                       days: int = 20) -> None:  # fmt: skip
    """``count`` recordings of this algorithm were on the screen from ``days`` ago on, and nothing was chosen."""
    for n in range(2):
        at = utcnow() - timedelta(days=days if n == 0 else 1)
        offers.record(db, user, surface, [offers.Offer(f"t:{uuid.uuid4()}", algorithm, f"{algorithm}-1")
                                          for _ in range(count // 2)], now=at)  # fmt: skip
        for row in db.scalars(select(RecommendationOffer).where(RecommendationOffer.user_id == user.id,
                                                                RecommendationOffer.shown_at.is_(None))):  # fmt: skip
            row.shown_at = at
    db.commit()


# --- off is off -------------------------------------------------------------------------------------------------------------


def test_nothing_changes_while_it_is_off(db: Session, music: dict[str, Any]) -> None:
    user = music["user"]
    skipped = music["tracks"]["House 30"]
    _play(db, user, skipped, days_ago=2, skipped=True)
    db.commit()
    before = _mixes(db, user)
    _ignored_for_weeks(db, user, "daily_mix")
    _ignored_for_weeks(db, user, "discover_mix")
    assert learning.ignored(db, user) == frozenset()
    assert _mixes(db, user) == before
    assert str(skipped.id) not in {
        t for tracks in before.values() for t in tracks
    }  # one skip keeps it out for two weeks

    h.set_preferences(db, user, learn_from_outcomes=True)
    assert learning.ignored(db, user) == {"daily_mix", "discover_mix"}
    assert _mixes(db, user) != before
    h.set_preferences(db, user, learn_from_outcomes=False)
    assert _mixes(db, user) == before


@pytest.mark.parametrize("off", ["insights", "server", "outcomes"])
def test_it_needs_insights_and_what_it_remembers(db: Session, music: dict[str, Any], off: str) -> None:
    user = music["user"]
    _ignored_for_weeks(db, user, "daily_mix")
    h.set_preferences(db, user, learn_from_outcomes=True)
    if off == "insights":
        h.set_preferences(db, user, enabled=False)
    elif off == "outcomes":
        h.set_preferences(db, user, record_outcomes=False)
    else:
        h.set_settings(db, enabled=False)
    assert learning.ignored(db, user) == frozenset()
    assert learning.on(db, user) is (off == "outcomes")  # skips say less also without remembered lists


# --- what is never chosen from ----------------------------------------------------------------------------------------------


def test_what_is_never_chosen_from_gets_half_the_room(db: Session, music: dict[str, Any]) -> None:
    user = music["user"]
    h.set_preferences(db, user, learn_from_outcomes=True)
    before = _mixes(db, user)
    assert [i for i in before if i.startswith("daily-")] == ["daily-1", "daily-2"]
    size = len(before["discover"])
    assert size >= 8

    _ignored_for_weeks(db, user, "daily_mix")
    _ignored_for_weeks(db, user, "discover_mix")
    after = _mixes(db, user)
    assert [i for i in after if i.startswith("daily-")] == ["daily-1"]  # one of two mixes
    assert after["daily-1"] == before["daily-1"]
    assert after["discover"] == before["discover"][: (size + 1) // 2]  # the best half of the one list
    assert after["new"] == before["new"]  # and nothing else changes

    # choosing from it once gives it its room back
    track = music["tracks"]["House 31"]
    offers.record(db, user, "mix", [offers.Offer(f"t:{track.id}", "daily_mix", "daily-2")],
                  now=utcnow() - timedelta(days=3))  # fmt: skip
    _play(db, user, track, days_ago=2, source_kind="mix", source_ref="daily-2")
    db.commit()
    assert learning.ignored(db, user) == {"discover_mix"}
    assert {"daily-1", "daily-2"} <= set(_mixes(db, user))


def test_it_takes_enough_of_them_for_long_enough(db: Session, music: dict[str, Any]) -> None:
    user = music["user"]
    h.set_preferences(db, user, learn_from_outcomes=True)
    _ignored_for_weeks(db, user, "daily_mix", count=98)  # under a hundred
    _ignored_for_weeks(db, user, "discover_mix", days=13)  # under two weeks
    _ignored_for_weeks(db, user, "track_radio", "radio")  # no list that could have been ignored
    assert learning.ignored(db, user) == frozenset()


def test_somebody_elses_choices_say_nothing(db: Session, music: dict[str, Any]) -> None:
    user, other = music["user"], h.make_user(db, "ben")
    for person in (user, other):
        h.set_preferences(db, person, learn_from_outcomes=True)
    _ignored_for_weeks(db, other, "daily_mix")
    assert learning.ignored(db, user) == frozenset()
    assert learning.ignored(db, other) == {"daily_mix"}


# --- skips ------------------------------------------------------------------------------------------------------------------


def _profile(db: Session, user: User) -> profile.Profile:
    return profile.build(db, user, library_index.load(db))


def test_a_skip_says_less_and_two_still_keep_a_track_out(db: Session, music: dict[str, Any]) -> None:
    user, tracks = music["user"], music["tracks"]
    once, twice = tracks["Jazz 00"], tracks["Jazz 10"]
    _play(db, user, once, days_ago=1, skipped=True)
    for days_ago in (1, 2):
        _play(db, user, twice, days_ago=days_ago, skipped=True)
    db.commit()
    assert _profile(db, user).recently_skipped == {once.id, twice.id}
    h.set_preferences(db, user, learn_from_outcomes=True)
    assert _profile(db, user).recently_skipped == {twice.id}


def test_what_the_person_said_always_wins(db: Session, music: dict[str, Any]) -> None:
    user, tracks = music["user"], music["tracks"]
    hidden, hated, loved = tracks["House 00"], tracks["House 10"], tracks["Jazz 00"]
    db.add(RecommendationHide(user_id=user.id, entity_type="track", entity_id=hidden.id))
    db.add(UserRating(user_id=user.id, track_id=hated.id, rating=1))
    db.add(Favorite(user_id=user.id, entity_type="track", entity_id=loved.id))
    db.commit()
    plain = _profile(db, user)
    h.set_preferences(db, user, learn_from_outcomes=True)
    _ignored_for_weeks(db, user, "daily_mix")
    learned = _profile(db, user)
    # without a skip in the history, the two profiles are the same: likes, ratings and hides count as before
    assert learned.hidden_tracks == plain.hidden_tracks == {hidden.id}
    assert learned.track_scores[loved.id] == pytest.approx(plain.track_scores[loved.id]) == pytest.approx(3.0)
    assert learned.track_scores.get(hated.id, 0) == pytest.approx(
        plain.track_scores.get(hated.id, 0), abs=1e-3
    )
    assert str(hidden.id) not in {t for tracks in _mixes(db, user).values() for t in tracks}


# --- Discover ---------------------------------------------------------------------------------------------------------------


def test_discover_keeps_the_room_of_what_they_asked_for(db: Session, music: dict[str, Any],
                                                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    user = music["user"]

    def found(*_: Any) -> list[engine.Found]:
        return [engine.Found(ExternalTrack("deezer", f"{section}{seed}{n}", f"{section} {seed} {n}",
                                           [f"{section} artist {n}"]), section, {"code": "x", "text": "x"}, 1.0 - n * 0.01,
                             seed=seed) for section, seed in (("trending_genres", "Polka"), ("trending_genres", "House"),
                                                              ("artists_like", None), ("new_releases", None))
                for n in range(30)]  # fmt: skip

    monkeypatch.setattr(engine, "_collect", found)
    from sonara.models import UserDiscoveryPreferences

    db.add(UserDiscoveryPreferences(user_id=user.id, interests={"genres": ["Polka"]}))
    db.commit()

    def sizes() -> dict[str, int]:
        engine.generate(db, user)
        db.commit()
        return {s["id"]: len(s["items"]) for s in engine.sections(db, user)}

    full = {"trending_genres:Polka": 30, "trending_genres:House": 30, "artists_like": 30, "new_releases": 30}
    assert sizes() == full
    for section in ("trending_genres", "artists_like", "new_releases"):
        _ignored_for_weeks(db, user, section, "discover")
    assert sizes() == full  # off
    h.set_preferences(db, user, learn_from_outcomes=True)
    assert learning.ignored(db, user) == {"trending_genres", "artists_like", "new_releases"}
    # they named the genre Polka and follow the artists themselves
    assert sizes() == {**full, "trending_genres:House": 15, "artists_like": 15}


# --- ID17: one index per set of restrictions --------------------------------------------------------------------------------


def test_the_index_of_one_restriction_never_serves_another(db: Session, music: dict[str, Any],
                                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    tracks = music["tracks"]
    for title, track in tracks.items():
        track.explicit = title.startswith("House")
    db.commit()
    restricted = h.make_user(db, "kid")
    restricted.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    built: list[int] = []
    build = library_index.build
    monkeypatch.setattr(library_index, "build", lambda s: built.append(1) or build(s))

    house = {t.id for title, t in tracks.items() if title.startswith("House")}
    for _ in range(3):  # in turns, without building each time
        assert house <= set(library_index.load(db).tracks)
        with restrictions.scoped(db, restricted):
            assert not house & set(library_index.load(db).tracks)
    assert len(built) == 2


def test_equal_counts_under_two_restrictions_are_two_indexes(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The case behind ID17: the same number of tracks and the same newest change, different music."""
    artist = h.make_artist(db, "One")
    clean, explicit = h.song(db, "Clean", artist=artist), h.song(db, "Explicit", artist=artist, explicit=True)
    db.commit()
    monkeypatch.setattr(library_index, "_signature", lambda _db: (1, None))
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    ben.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    with restrictions.scoped(db, ana):
        assert set(library_index.load(db).tracks) == {clean.id, explicit.id}
    with restrictions.scoped(db, ben):
        assert set(library_index.load(db).tracks) == {clean.id}


def test_only_a_few_indexes_are_kept(
    db: Session, music: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(library_index.CACHE_SLOTS + 3):
        monkeypatch.setattr(library_index, "_restriction", lambda _db, n=n: (False, (str(n),)))
        library_index.load(db)
    assert len(library_index._cache) == library_index.CACHE_SLOTS
    clock = library_index.time.monotonic()
    monkeypatch.setattr(library_index.time, "monotonic", lambda: clock + library_index.CACHE_SECONDS + 1)
    library_index.load(db)
    assert len(library_index._cache) == 1  # the old ones don't stay in memory
