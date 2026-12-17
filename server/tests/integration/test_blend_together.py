"""Sonara Blend (Phase 42), its parts together, without stand-ins between them: votes that make a goal and a milestone, and a
new playlist with everything that follows from it in order."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import BlendAppearance, BlendEntry, Track
from sonara.services.blend import (
    appearances,
    challenges,
    curation,
    evolution,
    generate,
    service,
    signals,
    tick,
    voting,
)
from sonara.services.blend.challenges import Wanted
from tests import blend_experience_helpers as x
from tests import blend_helpers as h
from tests import blend_voting_helpers as v

pytestmark = pytest.mark.integration


@pytest.fixture
def trio(db: Session) -> SimpleNamespace:
    """Ana, Ben and Cleo, whose name isn't shown beside things; twelve tracks in the playlist."""
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = x.make_blend(db, ana, ben, cleo, age=20, settings=v.rules("any"))
    h.share(db, blend, cleo, attribution=False)
    tracks = [h.song(db, f"Track {n}", artist=f"Artist {n}") for n in range(12)]
    h.snapshot(db, blend, [h.entry(t, members=[h.member(db, blend, ana)]) for t in tracks], at=x.days_ago(10))
    return SimpleNamespace(db=db, blend=blend, ana=ana, ben=ben, cleo=cleo, tracks=tracks)


def _all_like(t: SimpleNamespace, track: Track) -> None:
    for who in (t.ana, t.ben, t.cleo):
        v.say(t.db, t.blend, who, track, "like")


def _goal(t: SimpleNamespace, challenge_id: Any) -> dict[str, Any]:
    t.db.expire_all()
    return challenges.get(t.db, t.blend, t.ben, challenge_id)


def test_tracks_everyone_likes_reach_a_goal(trio: SimpleNamespace, db: Session) -> None:
    """What somebody likes without their name counts with the next tick, for the goal too."""
    t = trio
    _all_like(t, t.tracks[0])
    v.run_tick(db)  # before the challenge
    made = challenges.create(
        db, t.blend, t.ana, h.member(db, t.blend, t.ana).id, Wanted("like_together", target=2)
    )
    db.commit()
    assert _goal(t, made.id)["goal"]["progress"] == 0
    _all_like(t, t.tracks[1])
    _all_like(t, t.tracks[2])
    assert _goal(t, made.id)["goal"]["progress"] == 0  # Cleo's likes wait
    v.run_tick(db)
    view = _goal(t, made.id)
    assert view["goal"]["progress"] == 2 and view["goal"]["reached"] is True
    assert sorted(x.titles(view["tracks"])) == ["Track 1", "Track 2"]
    v.unsay(db, t.blend, t.ben, t.tracks[1], "reaction")
    v.say(db, t.blend, t.ben, t.tracks[1], "love")  # it happened once
    assert _goal(t, made.id)["goal"]["progress"] == 2


def test_ten_tracks_everyone_likes_are_a_milestone(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    for track in t.tracks[:9]:
        _all_like(t, track)
    v.run_tick(db)
    with h.recorded_signals() as seen:
        tick.run(now=utcnow(), only="milestones")
    assert seen.of("milestone") == []
    _all_like(t, t.tracks[9])
    v.run_tick(db)
    with h.recorded_signals() as seen:
        tick.run(now=utcnow() + timedelta(hours=2), only="milestones")
    assert [(s.kind, s.value) for s in seen.of("milestone")] == [
        ("shared_favorites", evolution.SHARED_FAVORITES)
    ]
    db.expire_all()
    assert "10 tracks everyone likes" in str(evolution.history(db, t.blend, t.ana)["milestones"])


def test_a_new_playlist_is_put_right_before_it_is_written_down(trio: SimpleNamespace, db: Session) -> None:
    """Someone adds a track and someone vetoes one while a generation runs. Curation puts the new playlist right first; then
    the last one is written down as it was, and what was vetoed was never in the new one."""
    t = trio
    order = [
        r.fn.__module__.rsplit(".", 1)[-1]
        for r in sorted(signals._handlers["generated"], key=lambda r: r.order)
    ]
    assert (
        order.index("curation") < order.index("appearances") < order.index("events") < order.index("notify")
    )
    before = t.blend.current_snapshot_id
    added, vetoed, fresh = (h.song(db, n, artist=n) for n in ("Added", "Vetoed", "Fresh"))
    snapshot = h.snapshot(db, t.blend, [h.entry(s) for s in (vetoed, fresh, t.tracks[0])])
    t.blend.current_snapshot_id = before  # it's being made
    snapshot.current_from = None
    old = db.get(type(snapshot), before)
    assert old is not None
    old.current_to = None
    db.commit()

    curation.add(db, t.blend, h.member(db, t.blend, t.ben), [v.recording(added)])
    db.commit()
    v.say(db, t.blend, t.ben, vetoed, "veto")
    blocked = voting.blocked_now(db, t.blend, keys={v.key(vetoed)})
    assert v.key(vetoed) in blocked.recordings
    db.expire_all()
    service.record_generated(db, t.blend, snapshot, tracks=3, new_tracks=2)
    db.commit()
    db.expire_all()

    assert [e.title for e in generate.current(db, t.blend)] == ["Added", "Fresh", "Track 0"]
    gone = db.scalars(
        select(BlendEntry).where(BlendEntry.snapshot_id == snapshot.id, BlendEntry.title == "Vetoed")
    ).one()
    assert gone.removed_at == snapshot.current_from
    past = {a.title: a for a in db.scalars(select(BlendAppearance))}
    assert set(past) == {"Added", *(s.title for s in t.tracks)}
    assert all(a.shown_to == snapshot.current_from for a in past.values())
    shown = {s.title: s for s in appearances.shown(db, t.blend).values()}
    assert "Vetoed" not in shown and shown["Fresh"].spans == ((snapshot.current_from, None),)
    assert (
        len(shown["Added"].spans) == 1 and len(shown["Track 0"].spans) == 1
    )  # in both playlists, without a gap
    assert shown["Track 1"].spans[0][1] == snapshot.current_from
