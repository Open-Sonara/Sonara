"""Phase 43: the taste profile (§58.10), how it changes (§58.9), diversity (§58.18), the sound (§58.17), versions (§58.16) and the
way to Time Machine (§58.33). The expected numbers are worked out by hand from the plays above them."""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import QueryTooHeavy, ValidationFailed
from sonara.models import ListeningEvent, MissingOriginalRecord, Mood, RecordingArtistCredit, Track, User
from sonara.services.insights import preferences
from sonara.services.insights import query as engine
from sonara.services.insights.query import Period, datasets
from sonara.services.insights.query.engine import checked_filters
from sonara.services.insights.query.schema import CompareRequest
from sonara.services.insights.taste import diversity, evolution, profile, sound, time_machine, versions
from sonara.services.timemachine import preferences as timemachine_preferences
from tests import insights_helpers as h
from tests.helpers import complete_setup, login
from tests.insights_helpers import NOW, Listen

pytestmark = pytest.mark.integration

FEBRUARY = Period(from_=date(2026, 2, 1), to=date(2026, 2, 28))
MARCH = Period(from_=date(2026, 3, 1), to=date(2026, 3, 18))


def _ctx(db: Session, user: User) -> engine.Context:
    return engine.context(db, user, now=NOW)


def _play(db: Session, user: User, track: Track, first: date, times: int, *, ms: int = 180_000) -> None:
    """``times`` plays from noon of a day on, ten minutes apart."""
    noon = datetime(first.year, first.month, first.day, 12)
    h.listen(db, user, *(Listen(track, noon + timedelta(minutes=10 * n), ms) for n in range(times)))


def _trait(page: dict[str, Any], key: str) -> dict[str, Any]:
    return next(t for t in page["traits"] if t["key"] == key)


def _drills(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        if set(value) == {"dataset", "filters"}:
            yield value
        for inner in value.values():
            yield from _drills(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _drills(inner)


def _check_drills(db: Session, user: User, page: dict[str, Any]) -> None:
    """Every filter a page gives can be asked (those of ``listening`` once that dataset is there)."""
    ctx, found = _ctx(db, user), list(_drills(page))
    assert found
    for item in found:
        ds = datasets.get(item["dataset"])
        if ds is None:
            assert item["dataset"] == "listening"
        elif item["filters"] is not None:
            assert checked_filters(ctx, item["dataset"], item["filters"]) is not None


# --- the profile --------------------------------------------------------------------------------------------------------------


def _profile_world(db: Session, user: User) -> None:
    """40 plays in March: 20 of a rock song of 2010 (120 BPM, energy 0.8), 10 of a jazz cover of 2020 (90 BPM, energy
    0.2), 10 of a jazz song whose year and sound aren't known. One other song was played in 2025."""
    rock = h.song(db, "Rock song", artist="Rocker", genres=["Rock"], year=2010, bpm=120, energy=0.8,
                  versions=["original"])  # fmt: skip
    jazz = h.song(db, "Jazz cover", artist="Jazzer", genres=["Jazz"], year=2020, bpm=90, energy=0.2,
                  versions=["cover"])  # fmt: skip
    plain = h.song(db, "Plain", artist="Jazzer", genres=["Jazz"], versions=["original"])
    _play(db, user, h.song(db, "Old", artist="Rocker", genres=["Rock"]), date(2025, 12, 1), 1)
    _play(db, user, rock, date(2026, 3, 2), 20)
    _play(db, user, jazz, date(2026, 3, 3), 10)
    _play(db, user, plain, date(2026, 3, 4), 10)


def test_every_trait_rests_on_its_plays(db: Session) -> None:
    ana = h.make_user(db, "ana")
    _profile_world(db, ana)
    page = profile.taste_page(_ctx(db, ana), MARCH)
    assert (page["plays"], page["recordings"], page["since"]) == (40, 3, None)
    genres = _trait(page, "genre_diversity")  # half rock, half jazz: as varied as two
    assert genres["value"] == 2.0
    assert genres["sentence"] == "Your plays are spread as if you listened to 2 genres equally often."
    assert [e["value"] for e in _trait(page, "artist_diversity")["evidence"]] == [2, 50.0, 50.0]
    assert (
        _trait(page, "exploration")["value"] == 100.0
    )  # all three for the first time, and December is known
    older = _trait(
        page, "older_music"
    )  # 2010 is more than ten years before 2026, 2020 isn't; ten plays don't say
    assert (older["value"], older["coverage"]["known"], older["coverage"]["total"]) == (66.7, 30, 40)
    assert older["evidence"][0]["value"] == "2010"
    assert _trait(page, "repeats")["value"] == 92.5  # 37 of 40 weren't the first of their song
    energy = _trait(page, "energy")  # (20 · 0.8 + 10 · 0.2) / 30
    assert (energy["value"], energy["basis"], energy["coverage"]["known"]) == (0.6, "estimated", 30)
    assert (
        energy["sentence"] == "66.7% of your plays are of songs with high energy, more than any other level."
    )
    tempo = _trait(page, "tempo")  # by tempo: ten at 90, twenty at 120
    assert (tempo["value"], tempo["sentence"]) == (
        120,
        "Half of your plays are of songs between 90 and 120 BPM.",
    )
    version = _trait(page, "versions")
    assert (version["value"], version["evidence"][0]["label"]) == (25.0, "Cover")
    months = _trait(page, "consistency")
    assert months["value"] is None and not months["enough_data"] and "3 months with 20" in months["sentence"]
    assert [n["key"] for n in page["not_measured"]] == ["popularity", "acousticness"]
    assert "nothing about you as a person" in page["note"]
    _check_drills(db, ana, page)


def test_the_same_genres_from_month_to_month(db: Session) -> None:
    """January all rock, February half rock half jazz (50 % in common), March all jazz (50 %)."""
    ana = h.make_user(db, "ana")
    rock, jazz = h.song(db, "R", genres=["Rock"]), h.song(db, "J", genres=["Jazz"])
    _play(db, ana, rock, date(2026, 1, 10), 20)
    _play(db, ana, rock, date(2026, 2, 10), 10)
    _play(db, ana, jazz, date(2026, 2, 11), 10)
    _play(db, ana, jazz, date(2026, 3, 10), 20)
    page = profile.taste_page(_ctx(db, ana), Period(preset="last_90"))
    trait = _trait(page, "consistency")
    assert (trait["value"], trait["coverage"]["known"]) == (50.0, 3)
    new = _trait(page, "exploration")  # nothing is known from before: everything would count as new
    assert new["value"] is None and "nothing is known from before" in new["sentence"]


def test_too_little_is_not_enough_and_unknown_is_not_zero(db: Session) -> None:
    ana, bea = h.make_user(db, "ana"), h.make_user(db, "bea")
    track = h.song(db, "One")
    _play(db, ana, track, date(2026, 3, 2), 19)
    _play(db, bea, track, date(2026, 3, 2), 30)
    few = profile.taste_page(_ctx(db, ana), MARCH)
    assert "too_little_data" in [w["code"] for w in few["warnings"]]
    assert all(t["value"] is None and not t["enough_data"] and not t["evidence"] for t in few["traits"])
    said = _trait(few, "repeats")["sentence"]
    assert said == "Not enough data: 19 plays say something about this, and it takes 20."
    bare = profile.taste_page(_ctx(db, bea), MARCH)  # enough plays of a song nothing is known about
    for key in ("genre_diversity", "older_music", "energy", "tempo"):
        assert _trait(bare, key)["value"] is None and _trait(bare, key)["coverage"]["known"] == 0, key
    one = _trait(bare, "artist_diversity")
    assert one["sentence"] == "Almost all of your plays are of one artist: Artist."
    nobody = profile.taste_page(_ctx(db, h.make_user(db, "cleo")), Period(preset="last_365"))
    assert nobody["plays"] == 0 and all(t["value"] is None for t in nobody["traits"])


def test_starting_the_profile_over_keeps_the_history(db: Session) -> None:
    ana = h.make_user(db, "ana")
    _profile_world(db, ana)
    events = db.scalar(select(func.count()).select_from(ListeningEvent))
    assert profile.reset(db, ana, date(2026, 3, 3), date(2026, 3, 18)) == date(2026, 3, 3)
    db.commit()
    page = profile.taste_page(_ctx(db, ana), MARCH)
    assert (page["since"], page["from_day"], page["plays"]) == ("2026-03-03", "2026-03-03", 20)
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == events
    earlier = profile.taste_page(_ctx(db, ana), FEBRUARY)
    assert earlier["plays"] == 0 and earlier["from_day"] == "2026-02-28"
    profile.undo_reset(db, ana)
    db.commit()
    assert profile.taste_page(_ctx(db, ana), MARCH)["plays"] == 40
    assert preferences.get(db, ana).taste_since is None


# --- how it changes -------------------------------------------------------------------------------------------------------------


def test_a_lasting_change_and_one_that_may_be_temporary(db: Session) -> None:
    """The 90 days to 18 March (from 19 December) against the 90 before. Jazz takes over from rock in every month; metal
    only appears in March."""
    ana = h.make_user(db, "ana")
    rock = h.song(db, "R", artist="Rocker", genres=["Rock"], bpm=140)
    jazz = h.song(db, "J", artist="Jazzer", genres=["Jazz"], bpm=100)
    metal = h.song(db, "M", artist="Metalhead", genres=["Metal"], bpm=100)
    _play(db, ana, rock, date(2025, 8, 1), 1)
    _play(db, ana, rock, date(2025, 10, 1), 40)
    _play(db, ana, jazz, date(2025, 10, 2), 10)
    for month in (1, 2):
        _play(db, ana, jazz, date(2026, month, 5), 30)
    _play(db, ana, jazz, date(2026, 3, 5), 20)
    _play(db, ana, metal, date(2026, 3, 6), 20)
    page = evolution.evolution_page(_ctx(db, ana), Period(preset="last_90"), None)
    plays = page["plays"]
    assert (plays["value"], plays["previous"], plays["percent"]) == (100, 50, 100.0)
    genres = {s["name"]: s for s in page["shifts"]["genres"]}
    assert (genres["Jazz"]["now"], genres["Jazz"]["then"], genres["Jazz"]["holds"]) == (80.0, 20.0, "lasting")
    assert [m["holds"] for m in genres["Jazz"]["months"]] == [True, True, True]
    assert genres["Jazz"]["holds_because"] == "It was so in all of the last three months."
    down = genres["Rock"]
    assert (down["now"], down["direction"], down["holds"]) == (0.0, "down", "lasting")
    assert (genres["Metal"]["now"], genres["Metal"]["holds"]) == (20.0, "recent")
    assert [m["holds"] for m in genres["Metal"]["months"]] == [False, False, True]
    assert "temporary" in genres["Metal"]["holds_because"]
    emerging = {a["name"]: a for a in page["artists"]["emerging"]}
    assert set(emerging) == {"Jazzer", "Metalhead"}
    assert emerging["Metalhead"]["sentence"] == "Metalhead is new among your plays: 20% of them."
    assert [a["name"] for a in page["artists"]["declining"]] == ["Rocker"]
    tempo = next(s for s in page["sound"] if s["id"] == "bpm")  # 100 now, (40 · 140 + 10 · 100) / 50 before
    assert (tempo["now"], tempo["then"], tempo["direction"]) == (100.0, 132.0, "down")
    assert tempo["holds"] == "lasting"
    assert tempo["sentence"] == "The songs you play are slower on average: 100 BPM, 132 BPM before."
    energy = next(s for s in page["sound"] if s["id"] == "energy")
    assert energy["now"] is None and not energy["enough_data"] and energy["direction"] is None
    graph = page["over_time"]
    assert graph["grain"] == "month"
    assert [s["id"] for s in graph["steps"]][0::7] == ["2025-08", "2026-03"]
    lines = next(d for d in graph["dimensions"] if d["id"] == "genres")["series"]
    jazz_line = next(s for s in lines if s["name"] == "Jazz")
    assert jazz_line["values"] == [None, None, 20.0, None, None, 100.0, 100.0, 50.0]
    _check_drills(db, ana, page)


def test_a_short_period_never_lasts(db: Session) -> None:
    ana = h.make_user(db, "ana")
    rock, jazz = h.song(db, "R", genres=["Rock"]), h.song(db, "J", genres=["Jazz"])
    _play(db, ana, rock, date(2026, 1, 25), 30)
    _play(db, ana, jazz, date(2026, 2, 20), 30)
    _play(db, ana, jazz, date(2026, 3, 10), 30)
    page = evolution.evolution_page(_ctx(db, ana), Period(preset="last_30"), "previous")
    assert {s["holds"] for s in page["shifts"]["genres"]} == {"recent"}


def test_new_subgenres_and_interests_that_came_back(db: Session) -> None:
    ana = h.make_user(db, "ana")
    rock = h.genre(db, "Rock")
    shoegaze, grunge = h.genre(db, "Shoegaze", parent=rock), h.genre(db, "Grunge", parent=rock)
    back_artist = h.make_artist(db, "Back")
    once = h.song(db, "Once", artist=back_artist, genres=[grunge])
    again = h.song(db, "Again", artist=back_artist, genres=[grunge])
    fresh = h.song(db, "Fresh", artist="Other", genres=[shoegaze])
    steady = h.song(db, "Steady", artist="Always")
    _play(db, ana, once, date(2025, 2, 10), 12)  # then nothing of them for twelve months
    _play(db, ana, steady, date(2025, 10, 10), 25)
    _play(db, ana, steady, date(2026, 3, 1), 14)
    _play(db, ana, again, date(2026, 3, 2), 6)
    _play(db, ana, fresh, date(2026, 3, 3), 7)
    page = evolution.evolution_page(_ctx(db, ana), Period(preset="last_90"), None)
    found = [(g["name"], g["plays"], g["first_day"]) for g in page["new_subgenres"]]
    assert found == [("Shoegaze", 7, "2026-03-03")]
    (back,) = page["rediscovered"]
    assert (back["name"], back["plays"], back["plays_before"], back["months_without"]) == ("Back", 6, 12, 12)
    assert back["sentence"] == "Back is back: 6 plays after 12 months without one."
    assert back["back_on"] == "2026-03-02"


def test_a_page_has_the_time_of_one_question(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every read of it is fast enough, but there are several: all of them together have the time limit."""
    from sonara.services.timemachine import history, spread

    ana = h.make_user(db, "ana")
    for month in range(1, 13):
        _play(db, ana, h.song(db, f"Song {month}", genres=["Rock"]), date(2025, month, 10), 2)
    year = Period(spec="year:2025")

    def slowly(read: Any) -> Any:
        def slow(db: Session, *args: Any, **options: Any) -> Any:
            db.execute(select(func.pg_sleep(0.7)))
            return read(db, *args, **options)

        return slow

    monkeypatch.setattr(history, "recordings", slowly(history.recordings))  # the year
    monkeypatch.setattr(spread, "by_recording", slowly(spread.by_recording))  # the steps of its graph
    ctx = _ctx(db, ana)
    ctx.timeout_s = 1
    with pytest.raises(QueryTooHeavy) as late:
        diversity.diversity_page(ctx, year, None)
    assert late.value.details == {"reason": "timeout", "can_queue": False}
    monkeypatch.undo()
    assert diversity.diversity_page(ctx, year, None)["over_time"]["grain"] == "month"  # and it goes on


def test_restrictions_apply_to_taste(db: Session) -> None:
    ana = h.make_user(db, "ana", hide_explicit=True)
    clean = h.song(db, "Clean", artist="Open", genres=["Rock"])
    secret = h.song(db, "Secret", artist="Hidden", genres=["Jazz"], explicit=True, versions=["cover"])
    for track in (secret, clean):
        _play(db, ana, track, date(2025, 2, 10), 12)
        _play(db, ana, track, date(2026, 1, 25), 30)
        _play(db, ana, track, date(2026, 3, 10), 30)
    ctx = _ctx(db, ana)
    pages = [
        profile.taste_page(ctx, MARCH),
        evolution.evolution_page(ctx, Period(preset="last_30"), None),
        diversity.diversity_page(ctx, MARCH, None),
        sound.sound_page(ctx, MARCH, None),
        versions.versions_page(ctx, MARCH, None),
    ]
    for page in pages:
        text = str(page)
        assert "Hidden" not in text and "Secret" not in text and "Jazz" not in text
        assert "hidden" in [w["code"] for w in page["warnings"]]
    assert pages[0]["plays"] == 30


# --- diversity --------------------------------------------------------------------------------------------------------------------


def test_diversity_counts_and_the_optional_score(db: Session) -> None:
    """30 plays: 15 by A (rock), 10 by B (rock), 5 by C (jazz)."""
    ana = h.make_user(db, "ana")
    for name, genre, day, times in (("A", "Rock", 2, 15), ("B", "Rock", 3, 10), ("C", "Jazz", 4, 5)):
        _play(db, ana, h.song(db, name, artist=name, genres=[genre]), date(2026, 3, day), times)
    page = diversity.diversity_page(_ctx(db, ana), MARCH, None)
    unique = {k: v["value"] for k, v in page["unique"].items()}
    assert unique == {"tracks": 3, "artists": 3, "albums": 0, "genres": 2, "subgenres": 0}
    entropy = -(0.5 * math.log(0.5) + 1 / 3 * math.log(1 / 3) + 1 / 6 * math.log(1 / 6))
    artists = page["dimensions"][0]
    assert artists["effective"]["value"] == round(math.exp(entropy), 1) == 2.7
    assert [t["share"] for t in artists["top"]] == [50.0, 33.3, 16.7]
    assert artists["top_share"]["value"] == 100.0
    assert page["repetition"]["replay_rate"]["value"] == 90.0
    assert page["repetition"]["plays_per_track"]["value"] == 10.0
    curve = page["listening_time"]
    assert not curve["enough_data"] and curve["songs"] == 3 and {p["share"] for p in curve["parts"]} == {None}
    assert page["new_music"]["new_tracks"] == 3
    assert page["new_music"]["share_of_songs"] is None  # nothing is known from before
    assert page["score"] is None and "isn't worse" in page["note"]
    h.set_preferences(db, ana, diversity_score=True)
    score = diversity.diversity_page(_ctx(db, ana), MARCH, None)["score"]
    # different artists: 1 - (15·14 + 10·9 + 5·4) / (30·29) = 550/870; genres: 1 - (25·24 + 5·4) / 870 = 250/870
    raw = 100 * (550 / 870 + 250 / 870) / 2
    assert score["value"]["value"] == round(50 + (raw - 50) * 30 / 130, 1)
    assert "of different artists in 63.2%" in score["sentence"]


def test_the_score_moves_with_the_size_of_the_sample() -> None:
    one = {"a": 1000}
    assert diversity.score(one, one, 19) is None
    assert diversity.score(one, one, 20) == 41.7 and diversity.score(one, one, 900) == 5.0
    assert diversity.chance_of_difference({"a": 1}) is None
    assert diversity.chance_of_difference({"a": 1, "b": 1}) == 1.0


def test_how_the_time_is_spread_over_songs(db: Session) -> None:
    """20 songs heard for 180 seconds, the first of them five times: 24 parts, and the top tenth (2 songs) has 6."""
    ana = h.make_user(db, "ana")
    for n in range(20):
        _play(db, ana, h.song(db, f"S{n}"), date(2026, 3, 2), 5 if n == 0 else 1)
    curve = diversity.diversity_page(_ctx(db, ana), MARCH, None)["listening_time"]
    assert [(p["songs"], p["count"], p["share"]) for p in curve["parts"]] == [
        (10, 2, 25.0), (25, 5, 37.5), (50, 10, 58.3)]  # fmt: skip


def test_diversity_by_listening_time(db: Session) -> None:
    ana = h.make_user(db, "ana")
    long = h.song(db, "Long", artist="L", duration_ms=600_000)
    short = h.song(db, "Short", artist="S", duration_ms=60_000)
    _play(db, ana, long, date(2026, 3, 2), 10, ms=540_000)
    _play(db, ana, short, date(2026, 3, 3), 10, ms=60_000)
    by_plays = diversity.diversity_page(_ctx(db, ana), MARCH, None, "plays")["dimensions"][0]["top"]
    by_time = diversity.diversity_page(_ctx(db, ana), MARCH, None, "time")["dimensions"][0]["top"]
    assert [t["share"] for t in by_plays] == [50.0, 50.0]
    assert [t["share"] for t in by_time] == [90.0, 10.0]


# --- the sound ---------------------------------------------------------------------------------------------------------------------


def test_songs_of_2023_to_2025_at_140_to_180_bpm_with_high_energy(db: Session) -> None:
    """The example of §58.17."""
    ana = h.make_user(db, "ana")
    inside = h.song(db, "Inside", bpm=150, energy=0.9, camelot="8A")
    edge = h.song(db, "Edge", bpm=180, energy=0.7, camelot="8B")
    others = [h.song(db, "Slow", bpm=139.9, energy=0.9), h.song(db, "Fast", bpm=181, energy=0.9),
              h.song(db, "Quiet", bpm=160, energy=0.69)]  # fmt: skip
    half_known, unknown = h.song(db, "Half", bpm=150), h.song(db, "Unknown")
    for n, track in enumerate((inside, edge, *others, half_known, unknown)):
        _play(db, ana, track, date(2023, 5, 1) + timedelta(days=n), 4)
        _play(db, ana, track, date(2025, 5, 1) + timedelta(days=n), 1)
    _play(db, ana, inside, date(2022, 5, 1), 7)  # before and after the period
    _play(db, ana, edge, date(2026, 1, 1), 7)
    period = Period(from_=date(2023, 1, 1), to=date(2025, 12, 31))
    wanted = sound.Combination(bpm_min=140, bpm_max=180, energy_level="high")
    page = sound.sound_page(_ctx(db, ana), period, None, only=wanted)
    found = page["combination"]
    assert sorted((i["title"], i["plays"]) for i in found["items"]) == [("Edge", 5), ("Inside", 5)]
    assert (found["tracks"], found["plays"], found["share"]) == (2, 10, 28.6)  # of 35
    assert found["unknown"] == {"tracks": 2, "plays": 10}  # one without an energy, one without anything
    assert found["drill"] == {"dataset": "listening", "filters": {"all": [
        {"field": "exact_bpm", "op": "between", "value": [140, 180]},
        {"field": "exact_energy", "op": "gte", "value": 0.7}]}}  # fmt: skip
    tempo = page["features"][0]
    assert (tempo["known_plays"], tempo["plays"]) == (30, 35) and page["basis"] == "estimated"
    buckets = {b["id"]: b["plays"] for b in tempo["buckets"]}
    assert buckets == {"130": 5, "140": 0, "150": 10, "160": 5, "170": 0, "180": 10}
    assert tempo["average"]["value"] == round((150 + 150 + 180 + 139.9 + 181 + 160) / 6, 1)
    assert page["keys"]["known_plays"] == 10
    assert not page["keys"]["enough_data"] and page["keys"]["minor_share"] is None
    missing = {n["key"] for n in page["not_measured"]}
    assert missing == {"acousticness", "instrumentalness", "embeddings"}
    assert "not how you feel" in page["note"]
    coverage = {c["key"]: (c["known"], c["total"]) for c in page["coverage"]}
    assert coverage["energy"] == (25, 35) and coverage["danceability"] == (0, 35)
    _check_drills(db, ana, page)


def test_the_sound_over_time_by_key_and_mood(db: Session) -> None:
    ana = h.make_user(db, "ana")
    dark = h.song(db, "Dark", moods=["dark"], camelot="8A", bpm=100)
    light = h.song(db, "Light", moods=["energetic"], camelot="8B", bpm=140)
    _play(db, ana, dark, date(2026, 2, 2), 20)
    _play(db, ana, light, date(2026, 3, 2), 20)
    ctx = _ctx(db, ana)
    page = sound.sound_page(ctx, MARCH, "previous", only=sound.Combination(key="8B"))
    assert page["features"][0]["average"]["value"] == 140 and page["keys"]["minor_share"] == 0.0
    assert page["combination"]["tracks"] == 1
    assert [m["name"] for m in page["moods"]["items"]] == ["Energetic"]
    tempo = next(f for f in page["over_time"]["features"] if f["id"] == "bpm")
    assert tempo["values"] == [100.0, 140.0]
    mood = db.scalar(select(Mood.id).where(Mood.slug == "dark"))
    by_mood = sound.sound_page(ctx, FEBRUARY, None, only=sound.Combination(mood=mood))
    assert by_mood["combination"]["tracks"] == 1
    with pytest.raises(ValidationFailed):
        sound.Combination(bpm_min=150, bpm_max=140)
    with pytest.raises(ValidationFailed):
        sound.Combination(key="13A")
    with pytest.raises(ValidationFailed):
        sound.sound_page(ctx, MARCH, None, only=sound.Combination(mood=ana.id))


# --- versions ----------------------------------------------------------------------------------------------------------------------


def test_the_six_examples_about_versions(db: Session) -> None:
    ana = h.make_user(db, "ana")
    song_a, song_b = h.work(db, "Song A"), h.work(db, "Song B")
    first = h.make_artist(db, "First")
    original = h.song(db, "Song A", artist=first, work=song_a, versions=["original"])
    cover = h.song(db, "Song A (cover)", artist="Coverband", work=song_a, versions=["cover"])
    live = h.song(db, "Song B (live)", artist=first, work=song_b, versions=["live"])
    remix = h.song(db, "Song B (remix)", artist=first, work=song_b, versions=["remix"])
    core = h.song(db, "Alone (nightcore)", artist="Editor", versions=["nightcore"])
    db.add(
        RecordingArtistCredit(track_id=remix.id, role="remixer", name="DJ Nobody", position=0, origin="user")
    )
    db.add(MissingOriginalRecord(track_id=core.id, status="missing", original_title="Alone", original_artist="Somebody",
                                 evidence={}))  # fmt: skip
    db.commit()
    for day, (track, times) in enumerate(((original, 4), (cover, 10), (live, 6), (remix, 6), (core, 14)), 2):
        _play(db, ana, track, date(2026, 3, day), times)
    page = versions.versions_page(_ctx(db, ana), MARCH, None)
    assert page["covers"]["share_of_time"] == 25.0
    assert page["covers"]["sentence"] == "25% of your listening time is of covers."
    kinds = {t["id"]: t["plays"] for t in page["types"]}
    assert kinds == {"nightcore": 14, "cover": 10, "live": 6, "remix": 6, "original": 4}
    assert page["types"][0]["share"]["value"] == 35.0
    works = {w["title"]: w for w in page["works"]["items"]}
    assert works["Song A"]["most_played"] == str(cover.id) and works["Song A"]["plays"] == 14
    assert works["Song B"]["most_played"] is None and works["Song B"]["recordings"] == 2  # six plays each
    (over,) = page["covers_over_originals"]
    assert (over["title"], over["cover"]["plays"], over["original"]["plays"]) == ("Song A", 10, 4)
    assert over["sentence"] == "You play the version by Coverband more than the original: 10 plays against 4."
    assert [(r["name"], r["artist_id"], r["plays"]) for r in page["remixers"]] == [("DJ Nobody", None, 6)]
    assert page["nightcore"]["plays"] == 14
    assert page["nightcore"]["direction"] is None  # one month is no trend
    missing = page["missing_originals"]
    assert missing["total"] == 1 and missing["items"][0]["original_title"] == "Alone"
    assert "wishlist" in missing["actions"]
    (track,) = (item["track_id"] for item in missing["items"])
    assert missing["drill"]["filters"] == {"field": "track", "op": "in", "value": [track]}  # no others
    _check_drills(db, ana, page)


def test_a_cover_of_an_original_nobody_played(db: Session) -> None:
    """The original is in the library with no plays at all; a cover without its original there isn't compared."""
    ana = h.make_user(db, "ana")
    here, gone = h.work(db, "Here"), h.work(db, "Gone")
    h.song(db, "Here", artist="First", work=here, versions=["original"])
    band = h.make_artist(db, "C")
    for work in (here, gone):
        cover = h.song(db, f"{work.title} (cover)", artist=band, work=work, versions=["cover"])
        _play(db, ana, cover, date(2026, 3, 2), 5)
    found = versions.versions_page(_ctx(db, ana), MARCH, None)["covers_over_originals"]
    assert [(f["title"], f["original"]["plays"]) for f in found] == [("Here", 0)]


def test_the_trend_of_nightcore(db: Session) -> None:
    ana = h.make_user(db, "ana")
    core = h.song(db, "Core", versions=["nightcore"])
    plain = h.song(db, "Plain", versions=["original"])
    for month, times in ((12, 0), (1, 2), (2, 10), (3, 10)):  # 0 %, 10 %, 50 %, 50 %
        day = date(2025 if month == 12 else 2026, month, 5)
        _play(db, ana, plain, day, 20 - times)
        if times:
            _play(db, ana, core, day + timedelta(days=1), times)
    found = versions.versions_page(_ctx(db, ana), Period(preset="last_365"), None)["nightcore"]
    assert found["values"] == [0.0, 10.0, 50.0, 50.0]
    assert found["direction"] == "up" and found["sentence"] == "The share of nightcore in your plays goes up."


# --- to Time Machine -----------------------------------------------------------------------------------------------------------------


def test_a_period_becomes_soundtracks(db: Session) -> None:
    from sonara.services.timemachine import strategies

    ana = h.make_user(db, "ana")
    track = h.song(db, "One")
    h.days(db, ana, {date(2018, 3, 5): 3, date(2018, 7, 5): 9, date(2024, 3, 5): 2}, track=track)
    h.imported(db, ana, h.make_source(db, ana), track, date(2018, 9, 1))
    found = time_machine.experiences(_ctx(db, ana), Period(spec="year:2018"))
    assert (found["spec"], found["available"]) == ("year:2018", True)
    assert (found["basis"]["recorded_plays"], found["basis"]["imported_plays"]) == (12, 1)
    configs = {e["key"]: e["config"] for e in found["experiences"]}
    assert set(configs) == {"best_tracks", "top_artists", "stopped", "albums", "genres", "active_month"}
    assert configs["active_month"]["periods"] == ["month:2018-07"]
    assert configs["top_artists"]["strategy"] == "top_artists"
    for config in configs.values():
        assert strategies.validate(config).periods
    assert configs["best_tracks"]["name"] == "What you played most in 2018"
    assert configs["active_month"]["name"] == "What you played in July 2018, your most active month"
    # "my most played artists before 2024": from the first day anything is known
    until = Period(from_=date(2000, 1, 1), to=date(2023, 12, 31))
    before = time_machine.experiences(_ctx(db, ana), until)
    assert before["spec"] == "range:2018-03-05..2023-12-31"
    decade = time_machine.experiences(_ctx(db, ana), Period(spec="decade:2010"))["experiences"][0]["label"]
    assert decade == "What you played most in the 2010s"
    # the soundtrack keeps its name, so it says which days and not "this month" or "last 90 days"
    for preset, words in (("month", "in March 2026"), ("last_90", "from 19 December 2025 to 18 March 2026"), ("today", "on 18 March 2026")):  # fmt: skip
        _play(db, ana, track, date(2026, 3, 18), 1)
        named = time_machine.experiences(_ctx(db, ana), Period(preset=preset))["experiences"][0]["config"][
            "name"
        ]
        assert named == f"What you played most {words}"
    empty = time_machine.experiences(_ctx(db, ana), Period(spec="year:2020"))
    assert empty["experiences"] == [] and empty["basis"]["recorded_plays"] == 0
    timemachine_preferences.update(db, ana, {"enabled": False})
    db.commit()
    off = time_machine.experiences(_ctx(db, ana), Period(spec="year:2018"))
    assert (off["available"], off["reason"], off["experiences"]) == (False, "off", [])
    assert profile.taste_page(_ctx(db, ana), Period(spec="year:2018"))["time_machine"] is None


# --- comparing, and the API ------------------------------------------------------------------------------------------------------------


def test_the_comparison_has_a_section_about_taste(db: Session) -> None:
    from sonara.services.insights import compare

    ana = h.make_user(db, "ana")
    rock, jazz = h.song(db, "R", genres=["Rock"]), h.song(db, "J", genres=["Jazz"])
    _play(db, ana, rock, date(2026, 2, 5), 25)
    _play(db, ana, jazz, date(2026, 3, 5), 25)
    request = CompareRequest(period=MARCH, to=FEBRUARY, sections=["taste", "discoveries", "recommendations"])
    found = {s["key"]: s for s in compare.page(_ctx(db, ana), request)["sections"]}
    assert found["taste"]["status"] == "ready" and found["discoveries"]["status"] == "ready", found
    moved = {s["name"]: s["direction"] for s in found["taste"]["data"]["shifts"]["genres"]}
    assert moved == {"Jazz": "up", "Rock": "down"}
    assert found["recommendations"]["status"] == "empty"


def test_the_pages_through_the_api(client: TestClient, app: Any, db: Session) -> None:
    complete_setup(client)
    ana = h.make_user(db, "ana")
    song = h.work(db, "Song")
    track = h.song(db, "Uno", genres=["Rock"], bpm=150, energy=0.9, danceability=0.5, camelot="8A", year=2001, moods=["dark"],
                   languages=["en"], versions=["cover"], work=song)  # fmt: skip
    other = h.song(db, "Due", artist="Other", genres=["Jazz"], bpm=90, energy=0.3, year=2020,
                   versions=["original"], work=song)  # fmt: skip
    today = datetime.now(UTC).date()
    for back, found in ((1, track), (40, other), (70, track), (130, other)):
        h.days(db, ana, {today - timedelta(days=back): 30}, track=found)
    h.make_user(db, "ben")
    api, theirs = login(TestClient(app), "ana", h.PASSWORD), login(TestClient(app), "ben", h.PASSWORD)
    for name in (
        "taste",
        "taste/evolution",
        "taste/diversity",
        "taste/audio",
        "taste/versions",
        "time-machine",
    ):
        url = f"/api/v1/insights/{name}"
        body = api.get(url)
        assert body.status_code == 200, (name, body.text)
        assert api.get(url, params={"from": "2026-02-01", "to": "2026-01-01"}).status_code == 422
        assert api.get(url, params={"period": "lifetime"}).status_code == 200, name
        seen = theirs.get(url)
        assert seen.status_code == 200 and "Uno" not in seen.text and str(track.id) not in seen.text, name
    for name in ("taste/evolution", "taste/diversity", "taste/audio", "taste/versions"):
        asked = {"period": "last_90", "compare": "previous"}
        compared = api.get(f"/api/v1/insights/{name}", params=asked)
        assert compared.status_code == 200 and compared.json()["comparison"] is not None, name
    assert api.get("/api/v1/insights/taste/evolution").json()["artists"]["declining"]
    url = "/api/v1/insights/taste/audio"
    wanted = {"bpm_min": 140, "bpm_max": 180, "energy_level": "high"}
    audio = api.get(url, params=wanted).json()
    assert audio["combination"]["tracks"] == 1 and audio["combination"]["asked"] == wanted
    assert api.get(url, params={"bpm_min": 180, "bpm_max": 140}).status_code == 422
    assert api.get(url, params={"energy_level": "extreme"}).status_code == 422
    h.set_preferences(db, ana, diversity_score=True)
    assert api.get("/api/v1/insights/taste/diversity").json()["score"]["enough_data"]


def test_the_reset_through_the_api(client: TestClient, app: Any, db: Session) -> None:
    complete_setup(client)
    h.make_user(db, "ana")
    api = login(TestClient(app), "ana", h.PASSWORD)
    url, mine = "/api/v1/insights/taste/reset", "/api/v1/insights/preferences"
    today = datetime.now(UTC).date()
    assert api.post(url).json() == {"since": today.isoformat()}
    assert api.get("/api/v1/insights/taste").json()["since"] == today.isoformat()
    assert api.get(mine).json()["taste_since"] == today.isoformat()
    assert api.post(url, json={"since": "2020-01-01"}).json() == {"since": "2020-01-01"}
    later = (today + timedelta(days=2)).isoformat()
    assert api.post(url, json={"since": later}).status_code == 422
    assert api.put(mine, json={"diversity_score": True}).json()["taste_since"] == "2020-01-01"
    assert api.delete(url).json() == {"since": None}
