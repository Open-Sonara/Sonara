"""Working out a Blend's playlist (decisions §7, spec 57.7 to 57.11): who gets which part, what each mode, weighting and rule
does, what people may play, and that nothing is in it or said about it that someone's switches don't allow.

People's profiles are made up (``blend_helpers.make_profile``); votes, exclusions, what people added and pinned, the
comparison of tastes and the extensions are the real ones."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    BlendCompatibility,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendSnapshot,
    Track,
    TrackGenre,
)
from sonara.services.blend import (
    config,
    extensions,
    generate,
    generate_extensions,
    generate_plan,
    registry,
    tick,
)
from sonara.services.blend.taste.document import GuestInput, TasteProfile, TrackAffinity
from tests import blend_helpers as h
from tests import blend_voting_helpers as v
from tests.blend_automation_helpers import FakeBlendModule, blender, choose, extension, install
from tests.blend_generation_helpers import add, exclude, external, fan, keys, pin, plan, scene, vote

__all__ = ["blender"]

pytestmark = pytest.mark.integration

SMALL = {"length": {"unit": "tracks", "value": 20}, "artist_max": 5}
TEN = {"length": {"unit": "tracks", "value": 10}, "artist_max": 5}


def by_genre(rows: Any, *scenes: Any) -> dict[str, int]:
    """How many rows come from each scene."""
    where = {f"t:{t.id}": s.genre.name for s in scenes for t in s.all}
    return dict(Counter(where[r.key] for r in rows))


# --- people ---------------------------------------------------------------------------------------------------------


def test_completely_different_tastes(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock, rap = scene(db, "rock", artists=6, each=6), scene(db, "rap", artists=6, each=6)
    h.store_profile(db, ana, fan(rock))
    h.store_profile(db, ben, fan(rap))
    blend = h.make_blend(db, ana, ben)
    made = plan(db, blend, rules=SMALL)
    assert by_genre(made.rows, rock, rap) == {"rock music": 10, "rap music": 10}
    assert "few_shared_interests" in made.warnings
    shares = {p["member_id"]: p["share"] for p in made.participants}
    assert shares[str(h.member(db, blend, ana).id)] == pytest.approx(0.5, abs=0.05)
    assert {r.reason for r in made.rows} == {"member_favorite", "recently_enjoyed"}


def test_one_huge_and_one_tiny_history(db: Session) -> None:
    """Somebody with a hundred times as many plays doesn't take over (spec 57.8)."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock, rap = scene(db, "rock", artists=20, each=8), scene(db, "rap", artists=3, each=4)
    h.store_profile(db, ana, fan(rock, plays=40_000))
    h.store_profile(db, ben, fan(rap, plays=60))
    blend = h.make_blend(db, ana, ben)
    for weighting, least in (("equal", 9), ("listening_history", 6)):
        counts = by_genre(plan(db, blend, weighting=weighting, rules=SMALL).rows, rock, rap)
        assert counts["rap music"] >= least, weighting
    assert counts["rock music"] > counts["rap music"]


def test_someone_nothing_is_known_about(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock = scene(db, "rock", artists=6, each=6)
    h.store_profile(db, ana, fan(rock))
    h.store_profile(db, ben, h.make_profile(plays=0))
    blend = h.make_blend(db, ana, ben)
    made = plan(db, blend, rules=SMALL)
    assert len(made.rows) == 20 and "no_history" in made.warnings
    shares = {p["member_id"]: p["share"] for p in made.participants}
    assert shares[str(h.member(db, blend, ben).id)] == 0  # measured, not made up
    assert made.coverage["participants"] == 2 and made.coverage["contributing"] == 1


def test_nobody_has_a_history(db: Session) -> None:
    """Something different for everyone, where that's allowed, and never a made-up reason."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    scene(db, "rock", artists=8, each=5)
    for user in (ana, ben):
        h.store_profile(db, user, h.make_profile(plays=0))
    blend = h.make_blend(db, ana, ben)
    made = plan(db, blend, rules=SMALL)
    assert len(made.rows) == 20 and {r.reason for r in made.rows} == {"exploration"}
    with pytest.raises(generate_plan.Cannot) as caught:
        plan(db, blend, rules={**SMALL, "allow_unfamiliar": False})
    assert caught.value.code == "no_participants"


def test_someone_with_everything_switched_off(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock, rap = scene(db, "rock"), scene(db, "rap")
    h.store_profile(db, ana, fan(rock))
    h.store_profile(db, ben, fan(rap))
    blend = h.make_blend(db, ana)
    row = h.join(db, blend, ben, sharing=dict.fromkeys(registry.SWITCHES, False))
    made = plan(db, blend, rules=TEN)
    assert by_genre(made.rows, rock, rap) == {"rock music": 10}
    assert str(row.id) not in json.dumps(made.participants, default=str) and row.id not in made.marks
    h.share(db, blend, ana, **dict.fromkeys(registry.SWITCHES, False))
    with pytest.raises(generate_plan.Cannot) as caught:
        plan(db, blend, rules=SMALL)
    assert caught.value.code == "no_participants"


def test_ten_people(db: Session) -> None:
    people = [h.make_user(db, f"person{n}") for n in range(10)]
    scenes = [scene(db, f"style{n}", artists=3, each=4) for n in range(10)]
    for user, style in zip(people, scenes, strict=True):
        h.store_profile(db, user, fan(style))
    blend = h.make_blend(db, people[0], *people[1:])
    made = plan(db, blend, rules={"length": {"unit": "tracks", "value": 50}})
    counts = by_genre(made.rows, *scenes)
    assert len(counts) == 10 and set(counts.values()) <= {4, 5, 6}
    assert sum(p["weight"] for p in made.participants) == pytest.approx(1, abs=0.01)


def test_shares_hold_over_many_seeds(db: Session) -> None:
    """Decisions §7.3 measured on whole plans: three people, one of them with a hundred times the plays."""
    people = [h.make_user(db, n) for n in ("ana", "ben", "cleo")]
    scenes = [scene(db, n, artists=a, each=5) for n, a in (("rock", 16), ("rap", 8), ("folk", 8))]
    for user, style, n in zip(people, scenes, (20_000, 200, 200), strict=True):
        h.store_profile(db, user, fan(style, plays=n))
    blend = h.make_blend(db, people[0], *people[1:])
    ids = [str(h.member(db, blend, u).id) for u in people]
    got: list[dict[str, float]] = []
    different = set()
    for seed in range(12):
        made = plan(db, blend, seed=seed, rules={"length": {"unit": "tracks", "value": 30}})
        got.append({p["member_id"]: p["share"] for p in made.participants})
        different.add(tuple(keys(made.rows)))
    for i in ids:
        assert all(abs(one[i] - 1 / 3) < 0.07 for one in got)
        assert sum(one[i] for one in got) / len(got) == pytest.approx(1 / 3, abs=0.03)
    assert len(different) == 12  # (and no two of them are the same playlist)


def test_a_guest_takes_part(db: Session) -> None:
    ana = h.make_user(db, "ana")
    rock, rap = scene(db, "rock"), scene(db, "rap")
    h.store_profile(db, ana, fan(rock))
    blend = h.make_blend(db, ana, allow_guests=True)
    said = {"genres": [rap.genre.id], "artists": [{"name": a.name, "id": a.id} for a in rap.artists]}
    gwen = h.guest(db, blend, "Gwen", taste=GuestInput.model_validate(said))
    made = plan(db, blend, rules={**TEN, "familiarity": 50})
    theirs = [r for r in made.rows if str(gwen.id) in r.sources["members"]]
    assert 3 <= len(theirs) <= 7
    assert {r.reason for r in theirs} == {"similar_artist"}  # they never played it: nothing says they did


# --- same input, same playlist --------------------------------------------------------------------------------------


@pytest.fixture
def pair(db: Session) -> dict[str, Any]:
    """Ana and Ben share pop, Ana has rock and Ben rap beside it; jazz is something nobody knows."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    pop, rock, rap, jazz = (scene(db, n, artists=5, each=6) for n in ("pop", "rock", "rap", "jazz"))

    def both(own: Any) -> Any:
        tracks = {t: 0.8 for a in pop.artists for t in pop.tracks[a.id][:3]}
        tracks |= {t: 0.7 for a in own.artists for t in own.tracks[a.id][:3]}
        artists = {**dict.fromkeys(pop.artists, 1.0), **dict.fromkeys(own.artists, 1.0)}
        return h.make_profile(tracks=tracks, artists=artists, genres={pop.genre: 1, own.genre: 1})

    h.store_profile(db, ana, both(rock))
    h.store_profile(db, ben, both(rap))
    blend = h.make_blend(db, ana, ben, settings={"rules": SMALL})
    return {"ana": ana, "ben": ben, "pop": pop, "rock": rock, "rap": rap, "jazz": jazz, "blend": blend,
            "a": h.member(db, blend, ana).id, "b": h.member(db, blend, ben).id}  # fmt: skip


def test_the_same_seed_gives_the_same_playlist(db: Session, pair: dict[str, Any]) -> None:
    now = utcnow()
    first, again = (plan(db, pair["blend"], seed=5, now=now) for _ in range(2))
    assert keys(first.rows) == keys(again.rows) and first.participants == again.participants
    assert keys(plan(db, pair["blend"], seed=6, now=now).rows) != keys(first.rows)


# --- modes ----------------------------------------------------------------------------------------------------------


def test_what_the_modes_do(db: Session, pair: dict[str, Any]) -> None:
    blend, scenes = pair["blend"], (pair["pop"], pair["rock"], pair["rap"], pair["jazz"])
    modes = [m for m in registry.MODES if m not in ("nostalgia", "experimental")]
    made = {mode: plan(db, blend, mode=mode, rules={"familiarity": 70}) for mode in modes}
    for mode, found in made.items():
        assert len(found.rows) == 20, mode
    shared = {m: by_genre(p.rows, *scenes).get("pop music", 0) for m, p in made.items()}
    assert shared["maximum_compatibility"] > shared["balanced"]  # both like pop, only one rock or rap
    assert shared["maximum_compatibility"] >= 15
    assert made["comfort"].counts["unknown"] == 0
    assert made["discovery"].counts["known"] == 8  # at most 40 %
    assert made["balanced"].counts["known"] == 14
    assert {p["weight"] for p in made["equal_representation"].participants} == {0.5}


def test_experimental_builds_on_bridges(db: Session, pair: dict[str, Any]) -> None:
    """Ana plays rock and Ben rap: what belongs to both (``analysis.bridges``) comes first."""
    jazz = pair["jazz"]
    both = h.genre(
        db, "rap music crossover", parent=pair["rock"].genre
    )  # (its name says rap, its family is rock)
    for track in jazz.all[:12]:
        db.add(TrackGenre(track_id=track.id, genre_id=both.id, source="embedded"))
    db.commit()
    made = plan(db, pair["blend"], mode="experimental", rules={"familiarity": 40})
    bridges = [r for r in made.rows if r.reason == "bridge"]
    assert len(bridges) >= 5
    assert {f"t:{t.id}" for t in jazz.all[:12]} >= {r.key for r in bridges}
    assert bridges[0].sources["seed"] == {"kind": "genre", "id": str(both.id), "label": "rap music crossover"}
    assert set(bridges[0].sources["members"]) == {str(pair["a"]), str(pair["b"])}
    off = plan(db, pair["blend"], mode="experimental", rules={"familiarity": 40, "bridges": False})
    assert all(r.reason != "bridge" for r in off.rows)


def test_nostalgia(db: Session) -> None:
    ana = h.make_user(db, "ana")
    today = utcnow().date()
    old, new = scene(db, "old", year=1998), scene(db, "new", year=today.year)
    profile = fan(new)
    for a in profile.affinities:
        a.earlier, a.first_on = 0.0, today - timedelta(days=60)
    for t in old.all[:8]:
        profile.affinities.append(
            TrackAffinity(key=f"t:{t.id}", earlier=0.9, plays=50, completion=0.9,
                          first_on=today.replace(year=2010, day=1), last_on=today.replace(year=2012, day=1))
        )  # fmt: skip
    profile.forgotten = h.make_profile(forgotten=old.all[8:12]).forgotten
    for f in profile.forgotten:
        f.year = 2011
    h.store_profile(db, ana, profile)
    blend = h.make_blend(db, ana)
    made = plan(db, blend, mode="nostalgia", rules=TEN)
    assert by_genre(made.rows, old, new) == {"old music": 10}
    years = {r.sources["year"] for r in made.rows if r.reason == "nostalgia"}
    assert years == {2011}
    since = {**TEN, "nostalgia": {"from_year": 2020}, "allow_unfamiliar": False}
    later = plan(db, blend, mode="nostalgia", rules=since)
    assert set(by_genre(later.rows, old, new)) == {"new music"}


def test_a_custom_mix_takes_only_what_was_chosen(db: Session, pair: dict[str, Any]) -> None:
    none = dict.fromkeys(registry.POOLS, 0)
    made = plan(db, pair["blend"], mode="custom", rules={"pools": {**none, "shared_favorites": 10}})
    assert {r.reason for r in made.rows} == {"shared_favorite"} and len(made.rows) == 15
    assert "not_enough_tracks" in made.warnings  # the playlist is shorter, the rules stay


# --- weightings ----------------------------------------------------------------------------------------------------


def weights_of(made: generate_plan.Plan) -> dict[uuid.UUID, float]:
    return {uuid.UUID(p["member_id"]): p["weight"] for p in made.participants}


def test_weightings(db: Session, pair: dict[str, Any]) -> None:
    blend, a, b = pair["blend"], pair["a"], pair["b"]
    cleo = h.make_user(db, "cleo")
    h.store_profile(db, cleo, fan(pair["jazz"]))
    c = h.join(db, blend, cleo).id

    def weights(weighting: str, **changes: Any) -> dict[uuid.UUID, float]:
        return weights_of(plan(db, blend, weighting=weighting, **changes))

    third = pytest.approx(1 / 3, abs=0.001)
    assert weights("equal") == {a: third, b: third, c: third}
    assert weights("round_robin") == {a: third, b: third, c: third}
    host = weights("host_priority")
    assert host[a] == 0.5 and host[b] == host[c] == 0.25
    near = weights("compatibility_first")
    assert near[a] == pytest.approx(near[b], abs=0.02) and near[a] > 1.5 * near[c]
    assert near[c] >= 1 / 6 - 0.001
    h.member(db, blend, pair["ana"]).weight = 1
    h.member(db, blend, pair["ben"]).weight = 0
    h.member(db, blend, cleo).weight = 3
    db.commit()
    assert weights("custom") == {a: 0.25, b: 0.0, c: 0.75}
    assert weights("custom", mode="equal_representation") == {a: third, b: third, c: third}


def test_stored_comparisons_count_before_a_guess(db: Session, pair: dict[str, Any]) -> None:
    blend, a, b = pair["blend"], pair["a"], pair["b"]
    cleo = h.make_user(db, "cleo")
    h.store_profile(db, cleo, fan(pair["jazz"]))
    c = h.join(db, blend, cleo).id
    for one, two, score in ((a, b, 10), (a, c, 90), (b, c, 15)):
        first, second = sorted((one, two), key=str)
        db.add(BlendCompatibility(blend_id=blend.id, member_a=first, member_b=second, day=utcnow().date(),
                                  score=score))  # fmt: skip
    db.commit()
    weights = weights_of(plan(db, blend, weighting="compatibility_first"))
    assert weights[c] == pytest.approx(weights[a], abs=0.03) and weights[a] > 1.4 * weights[b]


def test_numbers_only_from_people_who_share_them(db: Session, pair: dict[str, Any]) -> None:
    blend = pair["blend"]
    h.store_profile(db, pair["ben"], fan(pair["rap"], plays=50_000))
    h.store_profile(db, pair["ana"], fan(pair["rock"], plays=100))
    more = weights_of(plan(db, blend, weighting="listening_history"))
    assert more[pair["b"]] == pytest.approx(2 / 3, abs=0.001)  # twice as much at most
    h.share(db, blend, pair["ben"], statistics=False)
    assert weights_of(plan(db, blend, weighting="listening_history"))[pair["b"]] == 0.5


def test_whoever_got_little_gets_more(db: Session, pair: dict[str, Any]) -> None:
    blend = pair["blend"]
    for _ in range(2):
        shot = h.snapshot(db, blend, [])
        shot.participants = [
            {"member_id": str(pair["a"]), "share": 0.8},
            {"member_id": str(pair["b"]), "share": 0.2},
        ]
    db.commit()
    found = weights_of(plan(db, blend, weighting="least_represented"))
    assert found[pair["b"]] > 1.5 * found[pair["a"]]


# --- votes, exclusions, pins ---------------------------------------------------------------------------------------


def test_vetoes_and_exclusions(db: Session, pair: dict[str, Any]) -> None:
    blend, pop, ana, ben = pair["blend"], pair["pop"], pair["ana"], pair["ben"]
    first = plan(db, blend)
    h.snapshot(db, blend, [h.entry(r.key, r.reason, title=r.title) for r in first.rows])
    blend.voting = {**blend.voting, "rule": "any", "applies_to": "everything"}
    db.commit()
    shown = [db.get_one(Track, r.track_id) for r in first.rows]
    gone = keys(first.rows)[:3]
    for track in shown[:3]:
        vote(db, blend, ana, track, "veto")
    vote(db, blend, ben, shown[4], "veto")
    exclude(db, blend, "artist", str(pop.artists[0].id), by=ana)
    exclude(db, blend, "genre", str(pair["rap"].genre.id), by=ana)
    theirs = pop.tracks[pop.artists[0].id]
    added = next(t for t in pair["rock"].all if f"t:{t.id}" not in keys(first.rows))
    add(db, blend, ana, added, position=0)
    db.add(BlendCurated(blend_id=blend.id, kind="pinned", recording_key=f"t:{theirs[0].id}", track_id=theirs[0].id,
                        title=theirs[0].title))  # (pinned before the artist was left out)  # fmt: skip
    db.commit()
    made = plan(db, blend)
    assert not set(keys(made.rows[1:])) & {*gone, keys(first.rows)[4]}
    assert "rap music" not in by_genre(made.rows, pop, pair["rock"], pair["rap"], pair["jazz"])
    assert not {f"t:{t.id}" for t in theirs} & set(keys(made.rows))  # not even a pin
    assert made.rows[0].key == f"t:{added.id}"
    assert made.rows[0].section == "curated" and made.rows[0].reason == "curated"
    # what one person leaves out for themselves counts from the next tick on, for the next playlist
    exclude(db, blend, "artist", str(pop.artists[1].id), who=ben)
    assert {f"t:{t.id}" for t in pop.tracks[pop.artists[1].id]} & set(keys(plan(db, blend).rows))
    tick.run(only="votes.publish")
    db.expire_all()
    assert not {f"t:{t.id}" for t in pop.tracks[pop.artists[1].id]} & set(keys(plan(db, blend).rows))


def test_more_and_less_like_this(db: Session, pair: dict[str, Any]) -> None:
    blend, pop = pair["blend"], pair["pop"]
    wanted, unwanted = pop.artists[0], pop.artists[1]

    def counts() -> dict[uuid.UUID, int]:
        rows = [k for seed in range(5) for k in keys(plan(db, blend, seed=seed).rows)]
        return {a.id: sum(rows.count(f"t:{t.id}") for t in pop.tracks[a.id]) for a in pop.artists}

    before = counts()
    one, other = (pop.tracks[a.id][0] for a in (wanted, unwanted))
    for who in ("ana", "ben"):
        vote(db, blend, pair[who], one, "more")
        vote(db, blend, pair[who], other, "less")
    after = counts()
    assert after[wanted.id] >= before[wanted.id] and after[unwanted.id] < before[unwanted.id]


def test_less_like_this_outlives_the_playlist_it_was_said_in(
    db: Session, pair: dict[str, Any], dispatched: list[Any]
) -> None:
    """Old playlists are pruned (``generate.prune``); what people asked for stays until they take it back."""
    blend, pop = pair["blend"], pair["pop"]
    unwanted = pop.artists[1]
    other = pop.tracks[unwanted.id][0]
    then = utcnow() - timedelta(days=90)
    said_in = h.snapshot(db, blend, [h.entry(other, "shared_favorite")], at=then).id
    h.snapshot(
        db, blend, [h.entry(other, "shared_favorite")], at=then + timedelta(minutes=1)
    )  # (its month's last)
    for who in ("ana", "ben"):
        vote(db, blend, pair[who], other, "less")

    def theirs() -> int:
        rows = [k for seed in range(5) for k in keys(plan(db, blend, seed=seed).rows)]
        return sum(rows.count(f"t:{t.id}") for t in pop.tracks[unwanted.id])

    fewer = theirs()
    for n in range(3):
        h.snapshot(db, blend, [h.entry(t, "shared_favorite") for t in pop.all[n : n + 3]])
    assert generate.prune(db, db.get_one(type(blend), blend.id), 1) >= 1
    db.commit()
    assert (
        db.scalar(select(BlendSnapshot.id).where(BlendSnapshot.id == said_in)) is None
    )  # that playlist is gone
    assert theirs() == fewer
    for who in ("ana", "ben"):
        v.unsay(db, blend, pair[who], other, "steer")
    assert theirs() > fewer


def test_a_wish_counts_once_for_a_recording_with_two_keys(db: Session, pair: dict[str, Any]) -> None:
    """What was outside when people said "less like this" and came into the library since has the same votes twice."""
    blend, pop = pair["blend"], pair["pop"]
    track = pop.tracks[pop.artists[0].id][0]
    outside = external(db, track.title, pop.artists[0].name)

    def factor() -> float:
        db.expire_all()
        maker = generate_plan._Maker(
            db, db.get_one(type(blend), blend.id), config.load(blend), [], seed=1, now=utcnow(),
            step=generate_plan._no_step,
        )  # fmt: skip
        maker.catalog.load([f"t:{track.id}"])
        facts = maker.catalog.get(f"t:{track.id}")
        assert facts is not None
        return maker._steering()(facts)

    vote(db, blend, pair["ana"], track, "less")
    once = factor()
    assert 0.3 < once < 1
    vote(db, blend, pair["ana"], outside, "less")  # (before it came into the library: another key)
    outside.local_track_id = track.id
    db.commit()
    assert factor() == once


def test_pins_survive_turnover(db: Session, pair: dict[str, Any]) -> None:
    blend = pair["blend"]
    first = plan(db, blend)
    h.snapshot(db, blend, [h.entry(r.key, r.reason, title=r.title) for r in first.rows])
    chosen = [db.get_one(Track, first.rows[n].track_id) for n in (3, 7)]
    pin(db, blend, pair["ben"], *chosen)
    made = plan(
        db,
        blend,
        seed=9,
        rules={"turnover": {"min": 100, "max": 100}, "no_repeat_days": 0, "familiarity": 50},
    )
    assert set(keys(made.rows)) & set(keys(first.rows)) == {first.rows[3].key, first.rows[7].key}
    pins = [r for r in made.rows if r.pinned]
    assert len(pins) == 2 and all(r.section == "generated" and not r.is_new for r in pins)
    assert len(made.rows) == 20


def test_what_people_added_counts_toward_length_and_limits(db: Session, pair: dict[str, Any]) -> None:
    blend, pop = pair["blend"], pair["pop"]
    mine = pop.tracks[pop.artists[0].id]
    add(db, blend, pair["ana"], *mine[:4])
    made = plan(db, blend, rules={"artist_max": 3})
    assert len(made.rows) == 20
    assert [r.section for r in made.rows[:5]] == [*["curated"] * 4, "generated"]
    assert len({f"t:{t.id}" for t in mine} & set(keys(made.rows))) == 4  # all four, and no more of them
    db.execute(delete(BlendCurated).where(BlendCurated.blend_id == blend.id))
    db.commit()
    live = h.song(db, "Live one", versions=["live"])
    add(db, blend, pair["ben"], live, position=0)
    assert f"t:{live.id}" in keys(plan(db, blend).rows)
    strict = plan(db, blend, rules={"versions": {"exclude": ["live"]}})
    assert f"t:{live.id}" not in keys(strict.rows)


def test_outside_music_people_added_stays_a_reference(db: Session, pair: dict[str, Any]) -> None:
    wish = external(db, "A wish")
    add(db, pair["blend"], pair["ana"], wish)
    made = plan(db, pair["blend"])
    assert made.rows[0].external_recording_id == wish.id and made.rows[0].track_id is None
    assert made.rows[0].title == "A wish"


def test_approval_before_discoveries_come_in(db: Session, pair: dict[str, Any]) -> None:
    blend, jazz = pair["blend"], pair["jazz"]
    for n, track in enumerate(jazz.all[:10]):
        db.add(BlendDiscovery(blend_id=blend.id, recording_key=f"t:{track.id}", track_id=track.id,
                              title=track.title, source="library", reason="exploration", sources={"members": []},
                              score=0.9 - n / 100, status="rejected" if n == 0 else "new",
                              first_shown_at=utcnow() - timedelta(days=10)))  # fmt: skip
    db.commit()
    found = {f"t:{t.id}" for t in jazz.all[:10]}

    def discoveries(**changes: Any) -> set[str]:
        return {r.key for r in plan(db, blend, mode="discovery", **changes).rows if r.reason == "discovery"}

    free = discoveries()
    assert free and free <= found - {f"t:{jazz.all[0].id}"}
    rule = {"rule": "majority", "applies_to": "discoveries"}
    blend.voting = {**blend.voting, **rule}
    db.commit()
    assert discoveries() == set()
    for who in ("ana", "ben"):
        vote(db, blend, pair[who], jazz.all[3], "approve")
    assert discoveries() == {f"t:{jazz.all[3].id}"}
    # where people vote on everything, discoveries come in like the rest, also when nobody decided about them in time
    blend.voting = {**blend.voting, "applies_to": "everything"}
    db.commit()
    assert discoveries() == free


def test_a_discovery_turned_down_leaves(db: Session, pair: dict[str, Any]) -> None:
    blend, track = pair["blend"], pair["jazz"].all[0]
    h.snapshot(db, blend, [h.entry(track, "discovery", pool="discoveries")])
    stay = {"turnover": {"min": 0, "max": 0}, "familiarity": 30}
    assert f"t:{track.id}" in keys(plan(db, blend, rules=stay).rows)
    db.add(BlendDiscovery(blend_id=blend.id, recording_key=f"t:{track.id}", track_id=track.id, title=track.title,
                          source="library", reason="exploration", sources={}, score=0.9, status="rejected",
                          first_shown_at=utcnow()))  # fmt: skip
    db.commit()
    assert f"t:{track.id}" not in keys(plan(db, blend, rules=stay).rows)


def test_voting_on_everything(db: Session, pair: dict[str, Any]) -> None:
    """Generated tracks come in and stay while the vote is open; without approval they leave with the next playlist."""
    blend = pair["blend"]
    rule = {"rule": "majority", "applies_to": "everything", "open_days": 7}
    blend.voting = {**blend.voting, **rule}
    db.commit()
    first = plan(db, blend)
    shot = h.snapshot(
        db, blend, [h.entry(r.key, r.reason) for r in first.rows], at=utcnow() - timedelta(days=8)
    )
    liked, waiting = first.rows[0].key, first.rows[1].key
    db.execute(update(BlendEntry).where(BlendEntry.snapshot_id == shot.id, BlendEntry.recording_key == waiting)
               .values(first_added_at=utcnow() - timedelta(days=2)))  # (came in later: its vote is open)  # fmt: skip
    db.commit()
    for who in ("ana", "ben"):
        vote(db, blend, pair[who], db.get_one(Track, first.rows[0].track_id), "approve")
    vote(db, blend, pair["ana"], db.get_one(Track, first.rows[1].track_id), "approve")
    stay = {"turnover": {"min": 0, "max": 0}, "no_repeat_days": 0}
    stayed = set(keys(plan(db, blend, rules=stay).rows)) & set(keys(first.rows))
    assert stayed == {liked, waiting}
    blend.voting = {**blend.voting, "rule": "none"}
    db.commit()
    free = set(keys(plan(db, blend, rules=stay).rows)) & set(keys(first.rows))
    assert len(free) > 10  # (without a vote nearly all of them may stay)


def test_a_voting_module_speaks_for_those_who_allow_it(
    db: Session, pair: dict[str, Any], blender: FakeBlendModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A voting extension decides for the people whose votes it was given (decisions §12.3); everyone else's votes go
    through the Blend's rule, and a track stays only when both keep it. A module that fails leaves the rule to decide."""
    blend, ana, ben = pair["blend"], pair["ana"], pair["ben"]
    blend.voting = {**blend.voting, "rule": "majority", "applies_to": "everything", "open_days": 7}
    db.commit()
    first = plan(db, blend)
    h.snapshot(db, blend, [h.entry(r.key, r.reason) for r in first.rows], at=utcnow() - timedelta(days=8))
    shown = [db.get_one(Track, r.track_id) for r in first.rows]
    both, theirs, against, loved = shown[:4]
    for track, said in ((both, ("approve", "approve")), (theirs, ("reject", "approve")),
                        (against, ("approve", "reject")), (loved, ("approve", "approve"))):  # fmt: skip
        for who, value in zip((ana, ben), said, strict=True):
            vote(db, blend, who, track, value)
    vote(db, blend, ana, loved, "love")
    four = {v.key(t) for t in (both, theirs, against, loved)}
    stay = {"turnover": {"min": 0, "max": 0}, "no_repeat_days": 0}

    def stayed() -> set[str]:
        return set(keys(plan(db, blend, rules=stay).rows)) & four

    assert stayed() == {v.key(both), v.key(loved)}  # the Blend's own rule
    install(db, extension("voting", "jury"))
    choose(db, blend, "jury")
    asked = asking(monkeypatch)
    assert stayed() == {v.key(both), v.key(loved)} and blender.calls == []  # nobody allows modules yet
    h.share(db, blend, ana, modules=True)
    blender.answers["jury"] = lambda body: {"keep": {r["ref"]: "love" not in r["counts"]
                                                     for r in body["recordings"]}}  # fmt: skip
    got = stayed()
    call = blender.calls[-1]
    counts = sorted(sorted(r["counts"].items()) for r in call["body"]["recordings"])
    assert counts == [[("approve", 1)], [("approve", 1)], [("approve", 1), ("love", 1)], [("reject", 1)]]
    assert call["body"]["voters"] == 1  # Ana's votes only, as counts
    assert str(ben.id) not in call["raw"] and str(ana.id) not in call["raw"]
    assert got == {v.key(both), v.key(theirs)}  # Ana's word is the module's; Ben's reject counts by the rule
    blender.answers["jury"] = 500
    made = plan(db, blend, rules=stay)
    assert "module_failed:jury" in made.warnings and set(keys(made.rows)) & four == {
        v.key(both),
        v.key(loved),
    }
    assert [kind for kind, _ in asked].count("voting") == 3


# --- limits, versions, repeats -------------------------------------------------------------------------------------


def test_one_version_per_song(db: Session) -> None:
    """Which recording of a song comes in is what the group prefers (``analysis.group_version``): everyone's version
    preferences, then what they play."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock = scene(db, "rock", artists=4, each=4)
    songs = []
    for n, track in enumerate(rock.all[:8]):
        artist = rock.artists[n // 4]
        live = h.song(db, f"{track.title} (Live)", artist=artist, genres=[rock.genre], versions=["live"])
        songs.append((track, live, h.work(db, track.title, track, live)))
    rest = dict.fromkeys(rock.all[8:], 0.5)

    def tastes(first: dict[str, Any], second: dict[str, Any]) -> None:
        h.store_profile(db, ana, fan(rock, tracks={t: 0.9 for t, _, _ in songs} | rest, **first))
        h.store_profile(db, ben, fan(rock, tracks={live: 0.9 for _, live, _ in songs} | rest, **second))

    tastes({}, {})
    rules = {"length": {"unit": "tracks", "value": 12}, "artist_max": 50}
    blend = h.make_blend(db, ana, ben, settings={"rules": rules})

    def found(**changes: Any) -> tuple[Counter[uuid.UUID], set[str]]:
        rows = set(keys(plan(db, blend, rules=changes).rows))
        return Counter(w.id for t, live, w in songs for x in (t, live) if f"t:{x.id}" in rows), rows

    one, _ = found()
    assert one and set(one.values()) == {1}
    live_first = {"mode": "prefer_types", "preferred_types": ["live"]}
    tastes(live_first, live_first)
    _, rows = found()
    assert not rows & {f"t:{t.id}" for t, _, _ in songs}  # the one the group prefers, whoever likes the other
    tastes({"excluded_types": ["live"]}, live_first)  # two groups that clearly differ
    longer = {"length": {"unit": "tracks", "value": 20}}
    both, _ = found(versions={"choice": "both"}, **longer)
    assert 2 in both.values()
    every, _ = found(versions={"one_per_work": False}, **longer)
    assert 2 in every.values()


def test_a_chosen_version_says_why_it_is_there(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock = scene(db, "rock")
    song = rock.all[0]
    live = h.song(db, "Live", artist=rock.artists[0], genres=[rock.genre], versions=["live"])
    h.work(db, song.title, song, live)
    h.store_profile(db, ana, fan(rock, mode="prefer_types", preferred_types=["live"]))
    h.store_profile(db, ben, h.make_profile(plays=0))
    blend = h.make_blend(db, ana, ben)
    made = plan(db, blend, rules={**SMALL, "familiarity": 100})  # (or "Live" comes in by itself)
    row = next(r for r in made.rows if r.key == f"t:{live.id}")
    assert row.reason == "related_recording"  # nobody has heard this one
    assert row.sources["seed"] == {"kind": "track", "id": str(song.id), "label": song.title}


def test_nothing_comes_back_too_soon(db: Session, pair: dict[str, Any]) -> None:
    blend = pair["blend"]
    then = plan(db, blend)
    h.snapshot(db, blend, [h.entry(r.key, r.reason) for r in then.rows], at=utcnow() - timedelta(days=9))
    other = [h.entry(t, "exploration") for t in pair["jazz"].all[:5]]
    h.snapshot(db, blend, other, at=utcnow() - timedelta(days=2))
    week = plan(db, blend, rules={"no_repeat_days": 7})
    assert not set(keys(week.rows)) & set(keys(then.rows))
    assert set(keys(plan(db, blend, rules={"no_repeat_days": 1}).rows)) & set(keys(then.rows))


def test_what_was_taken_out_by_hand_stays_out(db: Session, pair: dict[str, Any]) -> None:
    blend = pair["blend"]
    wide = {
        "length": {"unit": "tracks", "value": 40},
        "no_repeat_days": 0,
        "turnover": {"min": 0, "max": 0},  # (otherwise it may leave by itself)
    }
    shared = [h.entry(t, "shared_favorite") for t in pair["pop"].all[:3]]
    h.snapshot(db, blend, shared)
    key = shared[0].recording_key
    assert key in keys(plan(db, blend, rules=wide).rows)
    db.scalars(select(BlendEntry).where(BlendEntry.recording_key == key)).one().removed_at = utcnow()
    db.commit()
    assert key not in keys(plan(db, blend, rules=wide).rows)


def test_tracks_stay_only_as_long_as_their_reason_holds(db: Session, pair: dict[str, Any]) -> None:
    blend, jazz = pair["blend"], pair["jazz"]
    mine = h.entry(jazz.all[0], "similar_artist", members=[pair["b"]], pool="similar_artists",
                   seed={"kind": "artist", "id": str(uuid.uuid4()), "label": "Somebody"})  # fmt: skip
    h.snapshot(db, blend, [mine])
    stay = {"turnover": {"min": 0, "max": 0}}
    row = next(r for r in plan(db, blend, rules=stay).rows if r.key == mine.recording_key)
    assert row.reason == "similar_artist" and row.sources["members"] == [str(pair["b"])] and not row.is_new
    h.leave(db, blend, pair["ben"])
    assert mine.recording_key not in keys(plan(db, blend, rules=stay).rows)


# --- who can play it -----------------------------------------------------------------------------------------------


def test_availability(db: Session, pair: dict[str, Any]) -> None:
    """Cleo may hear no explicit music; some of what Ana likes is outside the library."""
    blend, pop = pair["blend"], pair["pop"]
    cleo = h.make_user(db, "cleo", role="restricted", hide_explicit=True)
    h.store_profile(db, cleo, fan(pop))
    for track in pop.all[::2]:
        track.explicit = True
    wished = [external(db, f"Outside {n}", f"Band {n}") for n in range(12)]
    ana = fan(pop, tracks={**dict.fromkeys(pop.all, 0.8), **dict.fromkeys(wished, 0.9)})
    h.store_profile(db, pair["ana"], ana)
    h.join(db, blend, cleo)
    db.commit()
    explicit = {f"t:{t.id}" for t in pop.all if t.explicit}
    outside = {f"x:{w.id}" for w in wished}

    def found(rule: str) -> tuple[bool, bool]:
        rows = set(keys(plan(db, blend, rules={"availability": rule, "artist_max": 4}).rows))
        return bool(rows & explicit), bool(rows & outside)

    assert found("everyone") == (False, False)
    assert found("listener") == (True, False)
    assert found("anyone") == (True, False)
    assert found("external") == (True, True)
    assert found("any") == (True, True)


def test_how_tracks_sound(db: Session, pair: dict[str, Any]) -> None:
    """Rules about sound hold for analyzed tracks; the others may come in, and it's said when most are like that."""
    blend, pop = pair["blend"], pair["pop"]

    def songs(name: str, **sound: Any) -> list[Track]:
        return [
            h.song(db, f"{name} {n}", artist=pop.artists[n], genres=[pop.genre], **sound) for n in range(3)
        ]

    slow, fast = songs("Slow", bpm=70, energy=0.2), songs("Fast", bpm=128, energy=0.9)
    liked = {**dict.fromkeys((*slow, *fast), 0.9), **dict.fromkeys(pop.all, 0.5)}
    h.store_profile(db, pair["ana"], fan(pop, tracks=liked))
    party = {"sound": {"bpm_min": 110, "energy_min": 60}}

    def check(made: generate_plan.Plan) -> None:
        rows = set(keys(made.rows))
        assert not rows & {f"t:{t.id}" for t in slow} and rows >= {f"t:{t.id}" for t in fast}
        assert "analysis_missing" in made.warnings

    check(plan(db, blend, rules=party))
    free = plan(db, blend)
    assert {f"t:{t.id}" for t in slow} & set(keys(free.rows))
    assert any(f.analyzed for f in free.facts.values())
    h.set_settings(db, advanced_analysis=False)  # a small server compares genres and artists only
    assert not any(f.analyzed for f in plan(db, blend).facts.values())
    check(plan(db, blend, rules=party))


def test_deleted_and_missing_tracks_are_left_out(db: Session, pair: dict[str, Any]) -> None:
    blend = pair["blend"]
    gone = plan(db, blend).rows[:6]
    for row in gone:
        db.get_one(Track, row.track_id).available = False
    db.commit()
    assert not set(keys(plan(db, blend).rows)) & set(keys(gone))


def test_nothing_fits(db: Session, pair: dict[str, Any]) -> None:
    with pytest.raises(generate_plan.Cannot) as caught:
        plan(db, pair["blend"], rules={"content": {"decades": [1920]}})
    assert caught.value.code == "no_tracks"
    for track in db.scalars(select(Track)):
        track.available = False
    db.commit()
    with pytest.raises(generate_plan.Cannot) as caught:
        plan(db, pair["blend"])
    assert caught.value.code == "empty_library"


# --- extensions ----------------------------------------------------------------------------------------------------


def asking(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """What ``extensions.run`` is asked (it still runs)."""
    asked: list[tuple[str, dict[str, Any]]] = []
    real = extensions.run

    def run(db: Session, blend: Any, kind: str, payload: Any) -> Any:
        asked.append((kind, dict(payload)))
        return real(db, blend, kind, payload)

    monkeypatch.setattr(extensions, "run", run)
    return asked


def test_extensions_rate_and_leave_out(
    db: Session, pair: dict[str, Any], blender: FakeBlendModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rule takes tracks away, a strategy's scores replace Sonara's; people's shares and the limits still hold."""
    blend, jazz = pair["blend"], pair["jazz"]
    for track in jazz.all:  # (to the library jazz is like pop: ``analysis.similar_artists``)
        db.add(TrackGenre(track_id=track.id, genre_id=pair["pop"].genre.id, source="embedded"))
    db.commit()
    asked = asking(monkeypatch)
    loose = {"familiarity": 50}
    before = plan(db, blend, rules=loose)
    assert [kind for kind, _ in asked] == []  # nobody chose one: nothing is asked
    install(db, extension("rule", "late"), extension("rule", "x"), extension("strategy", "calm"))
    choose(db, blend, "late", "x", "calm")
    plan(db, blend, rules=loose)
    assert blender.calls == []  # nobody here allows extensions: no module hears anything
    h.share(db, blend, pair["ana"], modules=True)
    plan(db, blend, rules=loose)
    assert [kind for kind, _ in asked][-3:] == ["voting", "rule", "strategy"]
    payload = asked[-2][1]
    assert set(payload) == {"candidates", "length"} and payload["length"] == 20
    assert {r.key for r in before.rows} <= {c.key for c in payload["candidates"]}
    assert {i for c in payload["candidates"] for i in c.weights} == {pair["a"]}  # nothing about Ben
    sent = blender.calls[0]["body"]["recordings"]
    assert len({ref for r in sent for ref in r["weights"]}) == 1

    blender.answers = {
        "late": lambda body: {"exclude": [r["ref"] for r in body["recordings"] if "rock music" in r["genres"]]},
        "x": 500,
        "calm": lambda body: {"scores": {r["ref"]: 1.0 if "jazz music" in r["genres"] else 0.0
                                         for r in body["recordings"]}},
    }  # fmt: skip
    asked.clear()
    made = plan(db, blend, rules=loose)
    rock = {f"t:{t.id}" for t in pair["rock"].all}
    assert not rock & set(keys(made.rows)) and "module_failed:x" in made.warnings
    assert not rock & {c.key for c in asked[-1][1]["candidates"]}  # (the strategy isn't asked about them)
    scenes = (pair["pop"], pair["rock"], pair["rap"], jazz)
    assert by_genre(made.rows, *scenes)["jazz music"] > by_genre(before.rows, *scenes).get("jazz music", 0)
    assert len(made.rows) == 20 and all(0.35 < p["share"] < 0.65 for p in made.participants)


def test_a_rule_holds_for_what_it_hasnt_seen(
    db: Session, pair: dict[str, Any], blender: FakeBlendModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only so many tracks are asked about: the others can't slip in past a rule, also not as another version."""
    blend, song = pair["blend"], pair["pop"].all[0]
    install(db, extension("rule", "late"))
    choose(db, blend, "late")
    h.share(db, blend, pair["ana"], modules=True)
    monkeypatch.setattr(generate_extensions, "ASKED", 12)
    blender.answers["late"] = 503
    unanswered = plan(db, blend)
    assert len(unanswered.rows) == 20 and "module_failed:late" in unanswered.warnings  # the built-in way
    blender.answers["late"] = {"exclude": []}
    live = h.song(db, "Live", artist=pair["pop"].artists[0], genres=[pair["pop"].genre], versions=["live"])
    h.work(db, song.title, song, live)
    for who in ("ana", "ben"):  # (both would rather hear it live)
        taste = _stored(db, pair[who])
        taste.versions.mode, taste.versions.preferred_types = "prefer_types", ["live"]
        h.store_profile(db, pair[who], taste)
    asked = asking(monkeypatch)
    made = plan(db, blend)
    assert set(keys(made.rows)) <= {c.key for c in asked[-1][1]["candidates"]}
    assert f"t:{live.id}" not in keys(made.rows)
    assert "not_enough_tracks" in made.warnings


def _stored(db: Session, user: Any) -> TasteProfile:
    from sonara.models import BlendTasteProfile

    row = db.scalar(select(BlendTasteProfile).where(BlendTasteProfile.user_id == user.id))
    assert row is not None
    return TasteProfile.from_json(row.data)


# --- what is kept about it -----------------------------------------------------------------------------------------


def test_reasons_name_everyone_they_are_true_for_and_no_numbers(db: Session, pair: dict[str, Any]) -> None:
    made = plan(db, pair["blend"], rules={"familiarity": 50})
    pop = {f"t:{t.id}" for a in pair["pop"].artists for t in pair["pop"].tracks[a.id][:3]}
    for row in made.rows:
        assert set(row.sources) <= {"members", "pool", "seed", "year"}, row
        assert set(row.sources["members"]) <= {str(pair["a"]), str(pair["b"])}
        if row.key in pop:
            assert row.reason == "shared_favorite" and len(row.sources["members"]) == 2
    assert not any(isinstance(v, float) for r in made.rows for v in r.sources.values())
    assert made.counts["reasons"]["shared_favorite"] > 0
    assert made.config["mode"] == "balanced" and made.config["rules"]["familiarity"] == 50


def test_hidden_artists_dont_come_back(db: Session, pair: dict[str, Any]) -> None:
    """Somebody who doesn't like an artist doesn't get them where everyone's opinion counts."""
    pop = pair["pop"]
    h.store_profile(db, pair["ben"], fan(pair["rap"], dislikes=[pop.artists[0]]))
    made = plan(db, pair["blend"], mode="maximum_compatibility")
    assert not {f"t:{t.id}" for t in pop.tracks[pop.artists[0].id]} & set(keys(made.rows))


def test_people_whose_account_is_off(db: Session, pair: dict[str, Any]) -> None:
    h.deactivate(db, pair["ben"])
    made = plan(db, pair["blend"])
    assert "participants_paused" in made.warnings and len(made.participants) == 1
    assert len(made.rows) == 20
