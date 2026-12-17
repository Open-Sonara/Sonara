"""Sonara Blend (Phase 42): votes that wait for the next tick (migration 0098) are in nobody's numbers before it: not in the
statistics, recaps, challenges, what people found through each other, Sonara Flow or the next playlist. Neither a new vote
nor a change of one that counts already; and nothing about the stored vote that counts says a change waits."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import BlendFeedback, BlendInfluence
from sonara.services.blend import (
    challenge_questions,
    feedback,
    influence,
    period,
    recaps,
    statistics,
)
from sonara.services.flow.entities import Entities
from tests import blend_experience_helpers as x
from tests import blend_helpers as h
from tests import blend_voting_helpers as v

pytestmark = pytest.mark.integration


@pytest.fixture
def trio(db: Session) -> SimpleNamespace:
    """Ana, Ben and Cleo show their names; six tracks come from Ana's taste."""
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = x.make_blend(db, ana, ben, cleo, age=100)
    tracks = [h.song(db, f"Track {n}", artist=f"Artist {n}", genres=["Rock"]) for n in range(6)]
    h.snapshot(db, blend, [h.entry(t, members=[h.member(db, blend, ana)]) for t in tracks], at=x.days_ago(90))
    return SimpleNamespace(db=db, blend=blend, ana=ana, ben=ben, cleo=cleo, tracks=tracks)


def _numbers(t: SimpleNamespace) -> dict[str, Any]:
    """What everything that reads other people's votes makes of them."""
    db, blend = t.db, t.blend
    job, _ = influence.start(db, blend)
    assert x.finish(db, job).status == "completed"
    blend = t.blend
    always = period.parse(blend, "all")
    found = statistics.of_blend(db, blend, t.ana, always)
    facts = recaps._facts(db, blend, period.recap(blend, "lifetime", "all"))
    flow = Entities(db, t.ana)
    data = [{"blend_id": str(blend.id), "recording_key": v.key(s)} for s in t.tracks]
    values = [flow.named_by("blend_track", d) for d in data]
    steering = feedback.steering(db, blend)
    out = {
        "statistics": (found["totals"], found["people"], found["others"]),
        "recap": facts["likes"],
        "shared": sorted(str(q["track"]) if "track" in q else str(q["choices"][q["answer"]])
                         for q in challenge_questions.make(db, blend, "shared_favorite", 10)),
        "predict": sorted((q["track"], q["members"][0], q["answer"])
                          for q in challenge_questions.make(db, blend, "predict_like", 20)),
        "influence": sorted((str(i.listener_id), i.kind, i.subject_key) for i in db.scalars(select(BlendInfluence))),
        "flow": [(e["likes"], e["dislikes"], e["all_liked"], e["state"]) for e in values if e is not None],
        "steering": (dict(steering.recordings), dict(steering.artists), dict(steering.genres)),
    }  # fmt: skip
    db.commit()
    return out


def test_votes_that_wait_are_in_no_numbers(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    first, second, third, fourth = t.tracks[:4]
    for who, what, value in ((t.ana, first, "like"), (t.ben, first, "love"), (t.ben, second, "like"),
                             (t.cleo, third, "dislike"), (t.ben, third, "like")):  # fmt: skip
        assert v.say(db, t.blend, who, what, value)
    before = _numbers(t)
    assert before["statistics"][0]["likes"] == 4 and before["statistics"][0]["dislikes"] == 1
    assert (
        len(before["predict"]) == 5 and before["recap"] and before["influence"] and len(before["flow"]) == 6
    )
    dates = {f.id: f.updated_at for f in db.scalars(select(BlendFeedback))}

    # one is new, two change, one of them to the opposite
    assert not v.say(db, t.blend, t.cleo, fourth, "love", anonymous=True)
    assert not v.say(db, t.blend, t.cleo, first, "like", anonymous=True)
    assert not v.say(db, t.blend, t.ben, second, "dislike", anonymous=True)
    assert _numbers(t) == before
    db.expire_all()
    assert {f.id: f.updated_at for f in db.scalars(select(BlendFeedback)) if f.id in dates} == dates

    v.run_tick(db)
    after = _numbers(t)
    # What was said without a name is in no number about people, and in those about the playlist it counts for everyone.
    assert after["statistics"][0]["likes"] == 3 and after["statistics"][0]["dislikes"] == 1
    assert (
        len(after["predict"]) == 4
        and after["flow"] != before["flow"]
        and after["steering"] != before["steering"]
    )
    assert [row[0] for row in after["flow"][:4]] == [3, 0, 1, 1] and after["flow"][1][1] == 1
    assert [f.anonymous for f in db.scalars(select(BlendFeedback).where(BlendFeedback.recording_key == v.key(second)))] == [True]  # fmt: skip
