"""Sonara Blend (Phase 42): comparing two people's music (decisions §6.5), without a database. No score from nothing; nothing
known is never "different"; how much someone listens changes nothing."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from sonara.services.blend import registry
from sonara.services.blend.taste import compatibility as c
from sonara.services.blend.taste.build import Known
from sonara.services.blend.taste.document import Habits, MemberTaste, TasteProfile, TrackAffinity, Window
from sonara.services.blend.taste.fit import Fit, alike, average_sound, known_share
from tests.blend_helpers import make_profile

ROCK, POP, METAL, JAZZ = ("genre-rock", "genre-pop", "genre-metal", "genre-jazz")


def _taste(
    profile: TasteProfile, *, off: tuple[str, ...] = (), confidence: float | None = None
) -> MemberTaste:
    return MemberTaste(
        uuid.uuid4(), None, "user", "participant", profile, frozenset(registry.SWITCHES) - set(off),
        confidence=profile.confidence if confidence is None else confidence,
    )  # fmt: skip


def _tracks(prefix: str, n: int) -> dict[Any, float]:
    return {f"t:{uuid.uuid5(uuid.NAMESPACE_DNS, f'{prefix}{i}')}": 0.8 for i in range(n)}


def _everything(**more: Any) -> TasteProfile:
    """Someone about whom everything is known."""
    given: dict[str, Any] = {
        "tracks": _tracks("a", 10), "artists": {"ada": 0.6, "bo": 0.4}, "genres": {ROCK: 0.7, POP: 0.3},
        "subgenres": {"grunge": 1}, "decades": {"1990": 0.8, "2000": 0.2}, "languages": {"en": 1},
        "moods": {"happy": 1}, "version_types": {"original": 1},
        "sound": {"energy": 0.6, "danceability": 0.5, "loudness": -9, "bpm": 120},
    }  # fmt: skip
    return make_profile(**{**given, **more})


def test_the_same_taste_is_a_hundred() -> None:
    pair = c.compare(_taste(_everything()), _taste(_everything()))
    assert pair.score == 100 and pair.reason is None
    assert set(pair.categories) == set(registry.COMPATIBILITY_CATEGORIES)
    assert {k.score for k in pair.categories.values()} == {100}
    assert pair.categories["artists"].shared == ("ada", "bo") and len(pair.categories["tracks"].shared) == 10
    assert pair.categories["sound"].basis == "estimated" and pair.categories["artists"].basis == "measured"


def test_nothing_in_common_is_a_low_score_with_its_reasons() -> None:
    other = _everything(
        tracks=_tracks("b", 10), artists={"cy": 1}, genres={METAL: 1}, subgenres={"doom": 1}, decades={"1950": 1},
        languages={"ja": 1}, moods={"dark": 1}, version_types={"live": 1}, habits=Habits(0.4, 0.5, 0.1, 0.8, 1.0, 1.0),
        sound={"energy": 0.1, "danceability": 0.0, "loudness": -20, "bpm": 60},
    )  # fmt: skip
    pair = c.compare(_taste(_everything()), _taste(other))
    assert pair.score == 0 and pair.reason is None
    for code, category in pair.categories.items():
        assert category.score == 0 and category.reason is None and category.shared == (), code


def test_it_says_the_same_both_ways_round() -> None:
    a = _taste(_everything())
    b = _taste(
        _everything(
            artists={"ada": 0.2, "cy": 0.8}, decades={"1980": 1}, tracks=_tracks("a", 6) | _tracks("b", 9)
        )
    )
    one, other = c.compare(a, b), c.compare(b, a)
    assert one.score == other.score
    assert {k: v.score for k, v in one.categories.items()} == {
        k: v.score for k, v in other.categories.items()
    }


def test_what_is_not_known_is_never_different() -> None:
    """No tags and no analysis on one side: no score for those, with the reason, and the rest still counts."""
    untagged = _everything(genres=None, subgenres=None, decades=None, languages=None, moods=None, sound=None)
    pair = c.compare(_taste(_everything()), _taste(untagged))
    for code in ("genres", "subgenres", "eras", "languages"):
        assert (pair.categories[code].score, pair.categories[code].reason) == (None, "not_known"), code
    assert pair.categories["sound"].reason == "not_analyzed"
    assert pair.score == 100  # artists, tracks, versions and habits are the same


def test_tags_for_a_small_part_of_the_music_are_not_enough() -> None:
    sparse = _everything()
    for name, window in sparse.windows.items():
        if name != "chosen":
            window.known["genres"] = 0.1
            window.sound_known = 0.1
    sparse.chosen = Window(plays=0)
    pair = c.compare(_taste(_everything(genres={JAZZ: 1})), _taste(sparse))
    assert pair.categories["genres"].reason == "not_known"
    assert known_share(sparse, "genres") == pytest.approx(0.1)


def test_too_little_music_gets_no_score() -> None:
    few = _everything(plays=5, tracks={})
    pair = c.compare(_taste(_everything()), _taste(few))
    assert pair.score is None and pair.reason == "too_little"
    assert pair.categories["artists"].reason == "too_little"
    some = _everything(plays=30)  # enough for a category, not for a score
    pair = c.compare(_taste(_everything()), _taste(some))
    assert pair.score is None and pair.reason == "too_little" and pair.categories["artists"].score == 100
    assert c.compare(_taste(TasteProfile()), _taste(TasteProfile())).score is None


def test_a_score_needs_several_categories_and_one_about_the_music() -> None:
    off = ("artists", "tracks", "genres")
    pair = c.compare(_taste(make_profile(), off=off), _taste(_everything()))
    assert pair.categories["artists"].reason == "not_shared"
    assert pair.score is None and pair.reason == "few_categories"


def test_sixty_plays_against_a_million() -> None:
    """The same taste at very different sizes is close to the same: the short list can't have what the long one has."""
    artists = {f"artist-{i}": 1 / (i + 1) for i in range(400)}
    tracks = {f"t:{uuid.uuid5(uuid.NAMESPACE_DNS, str(i))}": max(0.26, 1 / (1 + i / 60)) for i in range(1500)}
    common = {"genres": {ROCK: 0.7, POP: 0.3}, "decades": {"1990": 1}}
    huge = make_profile(plays=1_000_000, artists=artists, tracks=tracks, **common)
    small = make_profile(
        plays=60, artists=dict(list(artists.items())[:12]), tracks=dict(list(tracks.items())[:20]), **common
    )
    stranger = make_profile(plays=60, artists={f"other-{i}": 1 for i in range(12)}, tracks=_tracks("z", 20), genres={JAZZ: 1},
                            decades={"1950": 1})  # fmt: skip
    near = c.compare(_taste(huge), _taste(small))
    far = c.compare(_taste(huge), _taste(stranger))
    assert near.score is not None and far.score is not None
    assert near.categories["artists"].score > 70 and near.categories["tracks"].score > 70  # type: ignore[operator]
    assert near.score > 75 and far.score < 25


def test_amounts_do_not_count() -> None:
    a = _taste(_everything(plays=100))
    assert (
        c.compare(a, _taste(_everything(plays=100))).score
        == c.compare(a, _taste(_everything(plays=500_000))).score
    )


def test_with_statistics_off_the_confidence_decides() -> None:
    """Without counts (``None``) a profile still says whether there is enough behind it."""
    hidden = _everything()
    hidden.basis.plays = hidden.basis.plays_year = hidden.basis.likes = None
    for window in hidden.windows.values():
        window.plays = window.listened_ms = window.recordings = None
    for a in hidden.affinities:
        a.plays = a.plays_year = None
    hidden.habits.plays_per_day = None
    assert c.compare(_taste(_everything()), _taste(hidden, off=("statistics",), confidence=0.9)).score == 100
    assert c.compare(_taste(_everything()), _taste(hidden, off=("statistics",), confidence=0.4)).score is None


def test_neighboring_decades_are_closer_than_distant_ones() -> None:
    def eras(a: str, b: str) -> int:
        one, other = _everything(decades={a: 1}), _everything(decades={b: 1})
        score = c.compare(_taste(one), _taste(other)).categories["eras"].score
        assert score is not None
        return score

    assert eras("1980", "1980") == 100
    assert 100 > eras("1980", "1990") > eras("1980", "2000") >= eras("1980", "2020") == 0


def test_other_recordings_of_a_song_count_for_less_than_the_same() -> None:
    works = [uuid.uuid4() for _ in range(6)]

    def versions(prefix: str) -> TasteProfile:
        return make_profile(tracks={
            f"{prefix}{i}": TrackAffinity(f"t:{uuid.uuid5(uuid.NAMESPACE_DNS, f'{prefix}{i}')}", work, now=0.8, year=0.8)
            for i, work in enumerate(works)
        })  # fmt: skip

    def tracks(a: TasteProfile, b: TasteProfile) -> int:
        score = c.compare(_taste(a), _taste(b)).categories["tracks"].score
        assert score is not None
        return score

    assert tracks(versions("x"), versions("x")) == 100
    assert 50 < tracks(versions("x"), versions("y")) < 90


def test_few_known_tracks_say_nothing_about_tracks() -> None:
    pair = c.compare(_taste(_everything(tracks=_tracks("a", 4))), _taste(_everything()))
    assert pair.categories["tracks"].reason == "too_little"


def test_version_preferences_are_part_of_the_versions_category() -> None:
    agree = _everything(mode="prefer_types", preferred_types=["live"], explicit="clean")
    against = _everything(mode="prefer_original", excluded_types=["live"], explicit="explicit")
    same = c.compare(_taste(agree), _taste(agree)).categories["recordings"]
    apart = c.compare(_taste(agree), _taste(against)).categories["recordings"]
    assert same.score == 100 and apart.score is not None and apart.score < 75
    assert "explicit_preference" in apart.uses[0]
    unsaid = _everything(explicit="clean")
    unsaid.versions.explicit = None  # not shared: not a difference
    silent = c.compare(_taste(unsaid), _taste(_everything(explicit="explicit"))).categories["recordings"]
    assert silent.score == 100 and "explicit_preference" not in silent.uses[0]


def test_a_category_keeps_what_it_rests_on() -> None:
    plain, private = _everything(), _everything(with_private=True)
    uses = c.compare(_taste(plain), _taste(private)).categories["artists"].uses
    assert uses == (
        ("artists", "history", "historical"),
        ("artists", "history", "historical", "private_sessions"),
    )
    guest = make_profile(
        source="chosen", plays=0, artists={"ada": 1}, genres={ROCK: 1}, tracks=_tracks("a", 12)
    )
    found = c.compare(_taste(plain), _taste(guest))
    assert (
        found.categories["artists"].uses[1] == ("artists",) and found.categories["artists"].basis == "chosen"
    )
    assert found.categories["habits"].reason == "no_history"


def test_habits_need_history_on_both_sides() -> None:
    pair = c.compare(_taste(_everything(), off=("history",)), _taste(_everything()))
    assert pair.categories["habits"].reason == pair.categories["discovery"].reason == "not_shared"


# --- how well a recording fits --------------------------------------------------------------------------------------


def test_fit_comes_from_what_is_known() -> None:
    fit = Fit(make_profile(artists={"ada": 0.8, "bo": 0.2}, genres={"g1": 0.9, "g2": 0.1}, moods={"happy": 1},
                           sound={"energy": 0.8, "bpm": 128}))  # fmt: skip
    best = fit.of(Known(artists=["ada"], genres=["g1"], moods=["happy"], sound={"energy": 0.8, "bpm": 128}))
    worst = fit.of(Known(artists=["zed"], genres=["g9"], moods=["dark"], sound={"energy": 0.1, "bpm": 60}))
    assert best is not None and best.score == 1 and best.artists == ("ada",) and best.genres == ("g1",)
    assert worst is not None and worst.score < 0.1 and worst.artists == worst.genres == worst.moods == ()
    unknown_artist = fit.of(Known(artists=["zed"], genres=["g1"]))
    assert unknown_artist is not None and 0.6 < unknown_artist.score < best.score
    assert (
        fit.of(Known()) is None and fit.of(Known(artists=["zed"])) is None
    )  # nothing that could be compared
    assert Fit(TasteProfile()).of(Known(artists=["ada"], genres=["g1"])) is None


def test_fit_knows_what_someone_does_not_want() -> None:
    profile = make_profile(genres={"g1": 1})
    profile.dislikes.tracks, profile.dislikes.artists = ["t:1"], ["bo"]
    profile.dislikes.albums, profile.dislikes.genres = ["album"], ["g2"]
    fit = Fit(profile)
    assert fit.disliked("t:1", Known()) and fit.disliked("t:2", Known(artists=["bo"]))
    assert fit.disliked("t:2", Known(albums=["album"])) and fit.disliked("t:2", Known(subgenres=["g2"]))
    assert not fit.disliked("t:2", Known(artists=["ada"], genres=["g1"]))


def test_sounds_are_compared_by_what_both_have() -> None:
    assert alike({"energy": 0.5}, {"bpm": 120}) is None
    assert alike({"energy": 0.5, "bpm": 100}, {"energy": 0.5}) == 1
    assert alike({"bpm": 120}, {"bpm": 120 * 0.6}) == 0
    assert average_sound(make_profile()) == ({}, 0.0)
