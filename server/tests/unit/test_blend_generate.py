"""Making a Blend's playlist, the parts that need no database: shares, how modes combine opinions, limits, turnover,
order, what a taste mark tells."""

from __future__ import annotations

import itertools
import random
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from sonara.core.timeutil import utcnow
from sonara.services.blend import generate_fairness as fairness
from sonara.services.blend import generate_modes as modes
from sonara.services.blend import generate_order as order
from sonara.services.blend import registry
from sonara.services.blend.config import Rules
from sonara.services.blend.generate_filters import Filters
from sonara.services.blend.generate_pick import TYPICAL_MS, Limits, Pick, Picker, Room
from sonara.services.blend.generate_pools import Candidate, Origin
from sonara.services.blend.generate_scoring import Fit, Voice
from sonara.services.blend.taste import marks
from sonara.services.blend.taste.document import MemberTaste
from sonara.services.blend.voting import Blocked
from tests import blend_helpers as h
from tests.blend_generation_helpers import facts

ANA, BEN, CLEO = (uuid.UUID(int=n) for n in (1, 2, 3))


def rules(**changes: Any) -> Rules:
    return Rules.model_validate({"length": {"unit": "tracks", "value": 20}, "artist_max": 50, "album_max": 50,
                                 "turnover": {"min": 0, "max": 100}, **changes})  # fmt: skip


def candidate(
    key: str,
    fits: Mapping[uuid.UUID, float],
    pool: str = "own_favorites",
    *,
    current: bool = False,
    **what: Any,
) -> Candidate:
    """A recording with everyone's opinion; whoever likes it most is why a pool offers it."""
    known = pool in modes.FAMILIAR
    opinions = {i: Fit(v, known and v > 0.2) for i, v in fits.items()}
    best = max(fits, key=lambda i: fits[i])
    what.setdefault("artists", (f"artist of {key}",))
    made = Candidate(facts(key, **what), {pool: Origin(pool, "member_favorite", (best,), strength=fits[best])},
                     fits=opinions, current=current)  # fmt: skip
    made.parts = fairness.credit(opinions)
    made.value = sum(fits.values()) / len(fits)
    return made


def pick(
    candidates: Sequence[Candidate], target: Mapping[uuid.UUID, float], chosen: Rules | None = None, *,
    mode: str = "balanced", current: int = 0,
) -> Picker:  # fmt: skip
    chosen = chosen or rules()
    picker = Picker(candidates, strategy=modes.strategy(mode, chosen), rules=chosen, target=target,
                    room=Room(chosen.length.unit, chosen.length.value), limits=Limits(chosen))  # fmt: skip
    picker.run(current=current)
    return picker


def picked(picker: Picker) -> list[str]:
    return [p.candidate.key for p in picker.picks]


# --- shares -----------------------------------------------------------------------------------------------------------


def test_a_track_counts_for_the_people_who_like_it() -> None:
    parts = fairness.credit({ANA: Fit(1.0), BEN: Fit(1.0), CLEO: Fit(0.0)})
    assert parts == {ANA: 0.5, BEN: 0.5, CLEO: 0.0}
    mostly = fairness.credit({ANA: Fit(0.9), BEN: Fit(0.3)})
    assert mostly[ANA] == pytest.approx(0.9)
    assert fairness.credit({ANA: Fit(0), BEN: Fit(0)}) == {ANA: 0.5, BEN: 0.5}
    assert fairness.credit({}) == {}


def test_nobody_gets_less_than_half_of_an_equal_share() -> None:
    raw = {ANA: 100.0, BEN: 1.0, CLEO: 1.0}
    fair = fairness.shares(raw, guaranteed=True)
    assert fair[BEN] == fair[CLEO] == pytest.approx(1 / 6) and fair[ANA] == pytest.approx(2 / 3)
    plain = fairness.shares(raw, guaranteed=False)
    assert plain[ANA] == pytest.approx(100 / 102)
    assert fairness.shares({ANA: 0.0, BEN: 0.0}, guaranteed=False) == {ANA: 0.5, BEN: 0.5}
    assert fairness.shares({}, guaranteed=True) == {}


def test_the_guarantee_holds_for_any_weights() -> None:
    random_ = random.Random(7)
    for _ in range(300):
        people = [uuid.UUID(int=n) for n in range(1, random_.randint(2, 11))]
        found = fairness.shares({i: random_.random() ** 4 for i in people}, guaranteed=True)
        assert sum(found.values()) == pytest.approx(1)
        assert min(found.values()) >= 0.5 / len(people) - 1e-9


# --- how opinions are combined ----------------------------------------------------------------------------------------


def test_each_mode_asks_another_question() -> None:
    split = {ANA: Fit(1.0, True), BEN: Fit(0.1)}
    agreed = {ANA: Fit(0.5, True), BEN: Fit(0.5)}
    equal = {ANA: 0.5, BEN: 0.5}
    assert modes.least(agreed, equal) > 3 * modes.least(split, equal)
    assert modes.contrast(split, equal) > modes.contrast(agreed, equal)
    assert modes.weighted_mean(split, equal) == pytest.approx(0.55)
    assert modes.weighted_mean(split, {ANA: 0.1, BEN: 0.9}) == pytest.approx(0.19)
    disliked = {ANA: Fit(1.0, True), BEN: Fit(0, False, True)}
    assert modes.least(disliked, equal) == 0  # nobody has to hear what they said they don't like
    assert modes.weighted_mean(disliked, equal) == pytest.approx(0.1)


def test_every_mode_is_built() -> None:
    chosen = Rules()
    for name in registry.MODES:
        found = modes.strategy(name, chosen)
        assert found.pools and set(found.pools) <= set(registry.POOLS), name
    assert modes.strategy("comfort", chosen).familiarity == 1
    assert modes.strategy("discovery", rules(familiarity=90)).familiarity == 0.4
    assert modes.strategy("equal_representation", chosen).equal
    assert modes.strategy("balanced", rules(allow_unfamiliar=False)).familiarity == 1
    assert "bridges" not in modes.strategy("experimental", rules(bridges=False)).pools
    only = rules(pools={p: (5 if p == "recent" else 0) for p in registry.POOLS})
    assert dict(modes.strategy("custom", only).pools) == {"recent": 5}


# --- picking ------------------------------------------------------------------------------------------------------------


def crowd(sizes: Mapping[uuid.UUID, int], random_: random.Random) -> list[Candidate]:
    """Favorites of people who don't have much in common, as many of each person as ``sizes`` says."""
    out = []
    for who, many in sizes.items():
        for n in range(many):
            fits = {i: random_.uniform(0, 0.12) for i in sizes}
            fits[who] = random_.uniform(0.5, 1.0)
            out.append(candidate(f"{who.int}-{n:04d}", fits))
    return out


def test_the_shares_hold_over_many_playlists() -> None:
    """Decisions §7.3 as a measured property: whoever listens a hundred times as much doesn't get more than their part."""
    off = []
    for seed in range(60):
        random_ = random.Random(seed)
        people = [uuid.UUID(int=n) for n in range(1, random_.randint(2, 10) + 1)]
        sizes = {i: random_.choice((60, 90, 600)) for i in people}
        target = fairness.shares({i: random_.uniform(0.3, 2) for i in people}, guaranteed=True)
        chosen = rules(length={"unit": "tracks", "value": 50})
        done = pick(crowd(sizes, random_), target, chosen)
        assert len(done.picks) == 50
        got = done.tally.shares()
        off += [abs(got[i] - target[i]) for i in people]
        assert min(got.values()) >= 0.5 / len(people) * 0.75, (seed, got)
    assert max(off) < 0.05 and sum(off) / len(off) < 0.015


def test_who_has_no_more_music_leaves_the_rest_to_the_others() -> None:
    both = crowd({ANA: 100, BEN: 3}, random.Random(1))
    done = pick(both, {ANA: 0.5, BEN: 0.5})
    assert len(done.picks) == 20
    assert sum(1 for k in picked(done) if k.startswith("2-")) == 3  # everything there is of Ben's


def test_turns_go_round() -> None:
    both = crowd({ANA: 40, BEN: 40, CLEO: 40}, random.Random(2))
    done = pick(both, {ANA: 0.8, BEN: 0.1, CLEO: 0.1}, rules(length={"unit": "tracks", "value": 12}),
                mode="equal_representation")  # fmt: skip
    assert [k[0] for k in picked(done)] == list("123123123123")


def test_limits() -> None:
    chosen = rules(artist_max=2, album_max=1)
    same = [candidate(f"a{n}", {ANA: 0.9 - n / 100}, artists=("x",), album_id=f"album {n}") for n in range(5)]
    record = [candidate(f"b{n}", {ANA: 0.5 - n / 100}, artists=(f"y{n}",), album_id="one") for n in range(5)]
    guest = [candidate("c", {ANA: 0.4}, artists=("z", "x"), main=1)]  # x only features
    twin = [candidate("d1", {ANA: 0.3}, same={"isrc:1"}), candidate("d2", {ANA: 0.2}, same={"isrc:1"})]
    song = [candidate("e1", {ANA: 0.19}, works=("w",)), candidate("e2", {ANA: 0.18}, works=("w",))]
    assert picked(pick([*same, *record, *guest, *twin, *song], {ANA: 1.0}, chosen)) == [
        "a0", "a1", "b0", "c", "d1", "e1"
    ]  # fmt: skip
    chosen.versions.one_per_work = False
    assert "e2" in picked(pick(song, {ANA: 1.0}, chosen))


def test_the_length() -> None:
    many = [candidate(f"{n:03d}", {ANA: 0.9}, duration_ms=300_000) for n in range(100)]
    assert len(pick(many, {ANA: 1.0}, rules(length={"unit": "tracks", "value": 30})).picks) == 30
    hour = pick(many, {ANA: 1.0}, rules(length={"unit": "minutes", "value": 60}))
    assert len(hour.picks) == 12  # five minutes each
    unknown = [candidate(f"{n:03d}", {ANA: 0.9}, duration_ms=None) for n in range(100)]
    guessed = pick(unknown, {ANA: 1.0}, rules(length={"unit": "minutes", "value": 60}))
    assert len(guessed.picks) == pytest.approx(3_600_000 / TYPICAL_MS, abs=1)
    room = Room("minutes", 10_000, most=40)
    assert room.wanted == 40 and room.left == 40


def test_turnover_is_kept_to() -> None:
    old = [candidate(f"old{n:02d}", {ANA: 0.4}, current=True) for n in range(20)]
    new = [candidate(f"new{n:02d}", {ANA: 0.9}) for n in range(60)]

    def stayed(least: int, most: int, offered: Sequence[Candidate]) -> int:
        done = pick(offered, {ANA: 1.0}, rules(turnover={"min": least, "max": most}), current=20)
        assert len(done.picks) == 20
        return sum(1 for p in done.picks if p.candidate.current)

    assert stayed(0, 100, [*old, *new]) == 0
    assert stayed(0, 30, [*old, *new]) == 14
    better = [candidate(f"old{n:02d}", {ANA: 1.0}, current=True) for n in range(20)]
    assert stayed(25, 100, [*better, *new]) == 15
    assert stayed(25, 100, [*better, *new[:2]]) == 18  # not enough other music: more of the old ones stay


def test_familiar_and_new_music_come_in_the_part_asked_for() -> None:
    known = [candidate(f"k{n:02d}", {ANA: 0.9, BEN: 0.1}) for n in range(60)]
    new = [candidate(f"n{n:02d}", {ANA: 0.3, BEN: 0.3}, "similar_artists") for n in range(60)]
    for part in (0, 25, 70, 100):
        done = pick([*known, *new], {ANA: 0.5, BEN: 0.5}, rules(familiarity=part))
        assert sum(1 for k in picked(done) if k.startswith("k")) == pytest.approx(part / 5, abs=1), part


def test_equal_candidates_come_in_a_fixed_order() -> None:
    many = [candidate(f"{n:02d}", {ANA: 0.5}) for n in range(40)]
    assert (
        picked(pick(many, {ANA: 1.0}))
        == picked(pick(many[::-1], {ANA: 1.0}))
        == [f"{n:02d}" for n in range(20)]
    )


# --- what may be in it ----------------------------------------------------------------------------------------------------


def test_content_rules() -> None:
    genre, above, artist, song = (str(uuid.uuid4()) for _ in range(4))
    track = facts("t:1", artists=("a", artist), genres={genre, above}, languages={"de"}, versions={"live"},
                  works=(song,), year=1994, explicit=True)  # fmt: skip
    now = utcnow()

    def why(blocked: Blocked | None = None, **changes: Any) -> str | None:
        return Filters(rules(**changes), blocked or Blocked(), now).content(track)

    assert why(versions={"exclude": []}) is None
    assert why(versions={"exclude": ["live"]}) == "version"
    free = {"versions": {"exclude": []}}
    assert why(**free, content={"genres": {"exclude": [above]}}) == "genre"
    assert why(**free, content={"genres": {"include": [str(uuid.uuid4())]}}) == "genre"
    assert why(**free, content={"genres": {"include": [above]}}) is None
    assert why(**free, content={"languages": {"include": ["en"]}}) == "language"
    assert why(**free, content={"artists_exclude": [artist]}) == "artist"  # also when they only feature
    assert why(**free, content={"explicit": "clean_only"}) == "explicit"
    assert why(**free, content={"decades": [1980]}) == "decade"
    assert why(**free, content={"decades": [1990]}) is None
    assert why(Blocked(recordings=frozenset({"t:1"})), **free) == "blocked"
    assert why(Blocked(works=frozenset({uuid.UUID(song)})), **free) == "blocked"
    assert why(Blocked(genres=frozenset({uuid.UUID(above)})), **free) == "genre"
    assert why(Blocked(explicit=True), **free) == "explicit"


# --- opinions -------------------------------------------------------------------------------------------------------------


def voice(**values: Any) -> Voice:
    taste = MemberTaste(
        member_id=ANA, user_id=None, kind="user", role="participant", profile=h.make_profile()
    )
    return Voice(taste=taste, **values)


def test_what_nobody_knows_never_reads_as_dislike() -> None:
    likes_rock = voice(genres={"rock": 1.0}, sound={"bpm": 120, "energy": 0.8})
    plain, heard = facts("a", genres={"rock"}), facts("b", genres={"rock"}, bpm=121, energy=0.8)
    untagged = facts("c")
    assert likes_rock.fit(plain).score == pytest.approx(likes_rock.fit(heard).score, abs=0.3)
    assert likes_rock.fit(plain).score > 0.3
    assert likes_rock.fit(untagged) == Fit(0.0, False, False)
    assert likes_rock.fit(facts("d", genres={"polka"})).score == 0
    for tempo in (0.0, -3.0):  # what an analysis may store when it found no tempo: unknown, not an error
        assert likes_rock.fit(facts("e", genres={"rock"}, bpm=tempo)).score == likes_rock.fit(plain).score


def test_dislikes() -> None:
    picky = voice(artists={"a": 1.0, "b": 1.0}, tracks={"t:kept": 0.9}, no_artists=frozenset("b"),
                  no_tracks=frozenset({"t:no"}), no_albums=frozenset({"album"}))  # fmt: skip
    assert picky.fit(facts("t:no", artists=("a",))).disliked
    assert picky.fit(facts("t:1", artists=("b",))).disliked
    assert not picky.fit(facts("t:2", artists=("a", "b"), main=1)).disliked  # b only features
    assert picky.fit(facts("t:3", artists=("a",), album_id="album")).disliked
    assert not picky.fit(
        facts("t:kept", artists=("b",), album_id="album")
    ).disliked  # they like this one anyway


# --- order ----------------------------------------------------------------------------------------------------------------


def picks_of(many: int, artists: int = 8, **what: Any) -> list[Pick]:
    random_ = random.Random(3)
    return [
        Pick(candidate(f"{n:03d}", {ANA: random_.random(), BEN: random_.random()}, artists=(f"a{n % artists}",),
                       bpm=random_.uniform(80, 170), energy=random_.random(), genres={random_.choice("rst")}, **what))
        for n in range(many)
    ]  # fmt: skip


@pytest.mark.parametrize("how", registry.ORDERS)
def test_every_order_keeps_artists_apart(how: str) -> None:
    given = picks_of(60)
    out = order.arrange(given, how, seed=5)
    assert Counter(p.candidate.key for p in out) == Counter(p.candidate.key for p in given)
    by = [p.candidate.facts.by for p in out]
    # (one or two at the end may have nowhere else to go)
    assert sum(1 for a, b in itertools.pairwise(by) if a == b) <= 1
    again = order.arrange(given[::-1] if how != "alternate" else given, how, seed=5)
    assert [p.candidate.key for p in again] == [p.candidate.key for p in out]


def test_smooth_is_smoother_than_shuffled() -> None:
    given = picks_of(60)

    def jumps(found: list[Pick]) -> float:
        tempo = [p.candidate.facts.energy or 0 for p in found]
        return sum(abs(a - b) for a, b in itertools.pairwise(tempo))

    assert jumps(order.arrange(given, "smooth", seed=1)) < 0.8 * jumps(
        order.arrange(given, "shuffle", seed=1)
    )


def test_alternate_takes_turns() -> None:
    given = [Pick(c) for c in crowd({ANA: 6, BEN: 6}, random.Random(4))]
    whose = [p.candidate.key[0] for p in order.arrange(given, "alternate", seed=1)]
    assert all(a != b for a, b in itertools.pairwise(whose))


def test_few_tracks() -> None:
    assert order.arrange([], "smooth", seed=1) == []
    assert len(order.arrange(picks_of(2, artists=1), "shuffle", seed=1)) == 2
    assert len(order.arrange(picks_of(9, artists=1), "smooth", seed=1)) == 9  # all by one artist


# --- marks ------------------------------------------------------------------------------------------------------------------


def taste_of(**profile: Any) -> MemberTaste:
    return MemberTaste(
        member_id=ANA, user_id=None, kind="user", role="participant", profile=h.make_profile(**profile)
    )


def test_marks_tell_how_far_a_taste_moved_and_nothing_else() -> None:
    artists = {f"artist {n}": 1 / (n + 1) for n in range(40)}
    before = marks.mark(taste_of(artists=artists, genres={"rock": 3, "jazz": 1}, decades={"1990": 1}))
    assert len(before) == 64 and int(before, 16) >= 0
    same = marks.mark(taste_of(artists=artists, genres={"rock": 3, "jazz": 1}, decades={"1990": 1}))
    assert marks.distance(before, same) == 0
    little = {**artists, "artist 3": 0.4, "artist new": 0.1}
    near = marks.mark(taste_of(artists=little, genres={"rock": 3, "jazz": 1}, decades={"1990": 1}))
    other = marks.mark(
        taste_of(
            artists={f"someone {n}": 1 / (n + 1) for n in range(40)}, genres={"rap": 1}, decades={"2020": 1}
        )
    )
    assert marks.distance(before, near) < 0.15 < marks.distance(before, other)
    assert marks.distance(before, other) > 0.7
    assert marks.mark(taste_of(plays=0)) == ""
    assert marks.distance(before, "") == 1 and marks.distance("", "") == 0
