"""How a Blend changes over time (``evolution``): stored scores, what became shared, milestones; nothing from before it and
nothing about people who don't allow it now (decisions §10.1, §57.17)."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import BlendLedgerEntry, Genre, User
from sonara.services.blend import evolution, ledger, tick
from sonara.services.blend.taste.document import Window
from tests import blend_experience_helpers as x
from tests import blend_helpers as h

pytestmark = pytest.mark.integration


@pytest.fixture
def trio(db: Session) -> SimpleNamespace:
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = x.make_blend(db, ana, ben, cleo, age=100)
    a, b, c = (h.member(db, blend, u) for u in (ana, ben, cleo))
    return SimpleNamespace(db=db, blend=blend, ana=ana, ben=ben, cleo=cleo, a=a, b=b, c=c)


def _history(t: SimpleNamespace, viewer: User) -> dict[str, Any]:
    return evolution.history(t.db, t.blend, viewer)


# --- compatibility ----------------------------------------------------------------------------------------------------


def test_the_score_over_time_rests_on_the_pairs_that_allow_it_now(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    for day, (ab, ac, bc) in ((60, (40, 60, 50)), (30, (50, 70, 60)), (2, (70, 80, 60))):
        for one, two, score in ((t.a, t.b, ab), (t.a, t.c, ac), (t.b, t.c, bc)):
            x.scored(db, t.blend, one, two, score, x.days_ago(day), {"artists": score, "habits": score},
                     note="Ben joined" if day == 30 else None)  # fmt: skip
    out = _history(t, t.ana)["compatibility"]
    assert [(p["score"], p["pairs"], p["note"]) for p in out["points"]] == [(50, 3, None), (60, 3, "Ben joined"), (70, 3, None)]  # fmt: skip
    assert (out["trend"], out["change"], out["since"]) == ("growing", 10, x.days_ago(30).date().isoformat())
    assert {c["id"]: (c["before"], c["after"]) for c in out["categories"]} == {"artists": (60, 70), "habits": (60, 70)}  # fmt: skip
    assert [(r["person"]["name"], [p["score"] for p in r["points"]]) for r in out["yours"]] == [
        ("Ben", [40, 50, 70]), ("Cleo", [60, 70, 80])
    ]  # fmt: skip
    # a category stops being told when what it rests on isn't shared, the score goes on
    h.share(db, t.blend, t.ben, history=False)
    out = _history(t, t.ana)["compatibility"]
    assert {c["id"]: c["after"] for c in out["categories"]} == {"artists": 70, "habits": 80}
    # and who switches the score off is out of the past as well
    h.share(db, t.blend, t.ben, compatibility=False)
    out = _history(t, t.cleo)["compatibility"]
    assert [p["score"] for p in out["points"]] == [60, 70, 80] and [r["person"]["name"] for r in out["yours"]] == ["Ana"]  # fmt: skip
    x.gone(db, t.blend, t.ana)
    assert _history(t, t.cleo)["compatibility"]["points"] == []


def test_a_pair_without_a_new_point_keeps_its_last_one(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.scored(db, t.blend, t.a, t.b, 40, x.days_ago(10))
    x.scored(db, t.blend, t.a, t.c, 80, x.days_ago(5))
    out = _history(t, t.ana)["compatibility"]
    assert [(p["score"], p["pairs"]) for p in out["points"]] == [(40, 1), (60, 2)]
    assert out["trend"] is None and out["categories"] == []  # less than four weeks: too little to say


def test_pairs_of_people_without_a_name_are_not_told_apart(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.scored(db, t.blend, t.a, t.b, 40, x.days_ago(10))
    x.scored(db, t.blend, t.a, t.c, 80, x.days_ago(10))
    h.share(db, t.blend, t.cleo, anonymous=True)
    assert (
        _history(t, t.ana)["compatibility"]["yours"] == []
    )  # with one unnamed of three, Ben's line gives Cleo's away
    for name in ("dan", "eve"):
        h.join(db, t.blend, h.make_user(db, name), anonymous=name == "dan")
    assert [r["person"]["name"] for r in _history(t, t.ana)["compatibility"]["yours"]] == ["Ben"]


# --- what became shared, what people play more of ---------------------------------------------------------------------


def _genres(db: Session, *names: str) -> list[Genre]:
    return [h.genre(db, n) for n in names]


def test_only_what_became_shared_in_the_blend_is_new(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    rock, jazz, folk = _genres(db, "Rock", "Jazz", "Folk")
    h.store_profile(db, t.ana, h.make_profile(genres={rock: 0.7, jazz: 0.3}))
    h.store_profile(db, t.ben, h.make_profile(genres={rock: 1.0}))
    assert evolution.note_shared(db, t.blend) == 0  # Rock is what they came with
    db.commit()
    assert _history(t, t.ana)["shared_genres"] == []
    # Cleo's first profile: what they share with the others was theirs before
    h.store_profile(db, t.cleo, h.make_profile(genres={jazz: 0.5, folk: 0.5}))
    assert evolution.note_shared(db, t.blend) == 0
    h.store_profile(db, t.ben, h.make_profile(genres={rock: 0.5, jazz: 0.2, folk: 0.3}))
    assert evolution.note_shared(db, t.blend) == 1  # Folk; Jazz was shared already
    db.commit()
    out = _history(t, t.ana)["shared_genres"]
    assert [(g["name"], g["participants"], x.names([{"person": p} for p in g["people"]])) for g in out] == [
        ("Folk", 2, ["Ben", "Cleo"])
    ]  # fmt: skip
    assert evolution.note_shared(db, t.blend) == 0  # told once
    h.share(db, t.blend, t.cleo, genres=False)
    assert _history(t, t.ana)["shared_genres"] == []


def test_a_restricted_viewer_does_not_read_hidden_artists(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    h.song(db, "Rude", artist="Rude Person", explicit=True)
    h.song(db, "Nice", artist="Nice Person")
    kid = x.restricted(db, "kid")
    h.join(db, t.blend, kid)
    for user in (t.ana, t.ben):
        h.store_profile(db, user, h.make_profile(artists={"other": 1}))
    evolution.note_shared(db, t.blend)
    for user in (t.ana, t.ben):
        h.store_profile(
            db,
            user,
            h.make_profile(artists={x.artist(db, "Rude Person"): 0.5, x.artist(db, "Nice Person"): 0.5}),
        )
    assert evolution.note_shared(db, t.blend) == 2
    db.commit()
    assert {a["name"] for a in _history(t, t.ana)["shared_artists"]} == {"Rude Person", "Nice Person"}
    assert [a["name"] for a in _history(t, kid)["shared_artists"]] == ["Nice Person"]


def test_taste_changes_are_about_people_who_allow_statistics(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    rock, jazz = _genres(db, "Rock", "Jazz")
    moved = h.make_profile(genres={rock: 1})
    for name, plays, weights in (("now", 60, {rock: 0.4, jazz: 0.6}), ("year", 200, {rock: 0.9, jazz: 0.1})):
        moved.windows[name] = Window(plays=plays, listened_ms=1)
        moved.windows[name].put("genres", {str(g.id): v for g, v in weights.items()})
    for user in (t.ana, t.ben):
        h.store_profile(db, user, moved)
    evolution.note_shared(db, t.blend)
    db.commit()
    out = _history(t, t.ana)["changes"]
    assert x.names(out) == ["You", "Ben"]
    assert {(g["name"], g["before"], g["now"]) for g in out[1]["genres"]} == {("Rock", 0.9, 0.4), ("Jazz", 0.1, 0.6)}  # fmt: skip
    x.change(db, t.blend, t.ben, statistics=False)
    assert x.names(_history(t, t.ana)["changes"]) == ["You"]
    assert not db.scalars(
        select(BlendLedgerEntry).where(
            BlendLedgerEntry.kind == "taste_shift", BlendLedgerEntry.subject_key == str(t.b.id)
        )
    ).all()


# --- milestones -------------------------------------------------------------------------------------------------------


def test_milestones_are_told_once(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    track = h.song(db, "Often")
    h.snapshot(db, t.blend, [h.entry(track)], at=x.days_ago(90))
    x.play(db, t.ana, track, x.days_ago(80), 60, blend=t.blend)
    x.play(db, t.ben, track, x.days_ago(80), 39, blend=t.blend)
    with h.recorded_signals() as seen:
        tick.run(now=utcnow(), only="milestones")
    assert [(s.kind, s.value) for s in seen.of("milestone")] == [("months", 1)]
    x.play(db, t.ben, track, x.days_ago(1), blend=t.blend)
    with h.recorded_signals() as seen:
        tick.run(now=utcnow() + timedelta(hours=2), only="milestones")
        tick.run(now=utcnow() + timedelta(hours=4), only="milestones")
    assert [(s.kind, s.value) for s in seen.of("milestone")] == [("plays", 100)]
    db.expire_all()
    told = _history(t, t.ana)["milestones"]
    assert [m["text"] for m in told] == ["100 plays from this Blend", "One month of this Blend"]
    assert told[1]["day"] == evolution._after(x.days_ago(100).date(), months=1).isoformat()


def test_only_the_highest_of_a_kind_is_told_at_once(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    t.blend.created_at = x.days_ago(800)
    for n in range(10):
        ledger.once(db, t.blend.id, "shared_favorite", f"t:{n}")
    ledger.once(db, t.blend.id, "compatibility_reached", "50")
    db.commit()
    with h.recorded_signals() as seen:
        tick.run(now=utcnow(), only="milestones")
    assert {(s.kind, s.value) for s in seen.of("milestone")} == {
        ("months", 1), ("years", 2), ("shared_favorites", 10)
    }  # fmt: skip
    db.expire_all()
    assert {m["text"] for m in _history(t, t.ana)["milestones"]} == {
        "One month of this Blend", "One year of this Blend", "2 years of this Blend", "10 tracks everyone likes",
        "Musical compatibility reached 50",
    }  # fmt: skip


def test_no_milestones_for_one_person_or_an_archived_blend(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.make_blend(db, t.ana, age=400)
    t.blend.status = "archived"
    db.commit()
    with h.recorded_signals() as seen:
        tick.run(now=utcnow(), only="milestones")
    assert seen.of("milestone") == []


def test_a_blend_without_anything_yet(trio: SimpleNamespace, db: Session) -> None:
    out = _history(trio, trio.ana)
    assert out["compatibility"]["points"] == [] and out["compatibility"]["trend"] is None
    assert out["recommendations"] == {"items": [], "hidden": 0}
    assert out["shared_artists"] == out["shared_genres"] == out["changes"] == out["milestones"] == []
    assert out["note"] == evolution.NOTE and out["since"] == x.days_ago(100).date().isoformat()
