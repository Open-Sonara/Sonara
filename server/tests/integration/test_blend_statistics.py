"""What a Blend showed and when (``appearances``), which plays came from it (``plays``), and the numbers made of them
(``statistics``): §57.17, §57.40 "statistics", decisions §10.1."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import BlendAppearance, BlendSnapshot, ListeningEvent
from sonara.services.blend import appearances, period, plays, service, signals, statistics, tick
from tests import blend_experience_helpers as x
from tests import blend_helpers as h

pytestmark = pytest.mark.integration


@pytest.fixture
def trio(db: Session) -> SimpleNamespace:
    """Ana, Ben and Cleo in a Blend that is 100 days old, with a playlist of four tracks for 90 days."""
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = x.make_blend(db, ana, ben, cleo, age=100)
    a, b, c = (h.member(db, blend, u) for u in (ana, ben, cleo))
    tracks = [h.song(db, f"Track {n}", artist=f"Artist {n % 2}", genres=["Rock" if n % 2 else "Jazz"]) for n in range(4)]  # fmt: skip
    shot = h.snapshot(
        db, blend,
        [h.entry(tracks[0], members=[a]), h.entry(tracks[1], members=[b]),
         h.entry(tracks[2], "shared_favorite", members=[a, b]), h.entry(tracks[3], "curated", members=[c])],
        at=x.days_ago(90),
    )  # fmt: skip
    return SimpleNamespace(
        db=db, blend=blend, ana=ana, ben=ben, cleo=cleo, a=a, b=b, c=c, tracks=tracks, snapshot=shot
    )


def _all(t: SimpleNamespace) -> list[plays.BlendPlay]:
    return plays.for_blend(t.db, t.blend, t.blend.created_at, utcnow())


def _counted(t: SimpleNamespace) -> dict[tuple[str, str], int]:
    """``{(person, track): plays}``."""
    people = {t.a.id: "ana", t.b.id: "ben", t.c.id: "cleo"}
    songs = {f"t:{track.id}": track.title for track in t.tracks}
    return {(people[p.member_id], songs.get(p.key, p.key)): p.plays for p in _all(t) if p.plays}


# --- which plays count -------------------------------------------------------------------------------------------------


def test_plays_from_the_blend_and_from_a_kept_playlist_count(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    kept = h.keep(db, t.blend, t.ben, t.tracks)
    other = h.keep(db, t.blend, t.cleo, t.tracks)
    x.play(db, t.ana, t.tracks[0], x.days_ago(50), 3, blend=t.blend)
    x.play(db, t.ben, t.tracks[0], x.days_ago(49), 2, playlist=kept)
    x.play(db, t.ben, t.tracks[1], x.days_ago(48), 4)  # from somewhere else
    x.play(
        db, t.ana, t.tracks[1], x.days_ago(47), 5, playlist=other
    )  # somebody else's copy isn't this person's
    assert _counted(t) == {("ana", "Track 0"): 3, ("ben", "Track 0"): 2}


def test_only_what_was_in_the_playlist_then(trio: SimpleNamespace, db: Session) -> None:
    """The context belongs to the whole queue: what somebody puts into it with "Play next" isn't the Blend's."""
    t = trio
    stranger = h.song(db, "Put in by hand")
    x.play(db, t.ana, stranger, x.days_ago(50), blend=t.blend)
    x.play(db, t.ana, t.tracks[0], x.days_ago(95), blend=t.blend)  # before there was a playlist
    later = h.song(db, "Later")
    h.snapshot(db, t.blend, [h.entry(later, members=[t.a])], at=x.days_ago(40))
    x.play(db, t.ana, later, x.days_ago(41), blend=t.blend)  # not yet
    x.play(db, t.ana, t.tracks[0], x.days_ago(40) + timedelta(hours=3), blend=t.blend)  # a queue goes on
    x.play(db, t.ana, t.tracks[1], x.days_ago(39), blend=t.blend)  # long gone
    x.play(db, t.ana, later, x.days_ago(39), 2, blend=t.blend)
    found = _counted(t)
    assert found == {("ana", "Track 0"): 1, ("ana", f"t:{later.id}"): 2}


def test_a_track_taken_out_by_hand_counts_until_then(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    entry = next(iter(db.scalars(select(h.BlendEntry).where(h.BlendEntry.track_id == t.tracks[0].id))))
    entry.removed_at = x.days_ago(30)
    db.commit()
    x.play(db, t.ana, t.tracks[0], x.days_ago(31), blend=t.blend)
    x.play(db, t.ana, t.tracks[0], x.days_ago(29), blend=t.blend)
    assert _counted(t) == {("ana", "Track 0"): 1}


def test_what_was_shown_is_kept_when_snapshots_go(trio: SimpleNamespace, db: Session) -> None:
    """Old snapshots are pruned; the plays they explain still count."""
    t = trio
    x.play(db, t.ana, t.tracks[0], x.days_ago(80), 2, blend=t.blend)
    for n, day in enumerate((60, 50, 40)):
        shot = h.snapshot(
            db, t.blend, [h.entry(t.tracks[0], members=[t.b]), h.entry(h.song(db, f"New {n}"), members=[t.c])],
            current=False,
        )  # fmt: skip
        blend = db.get(type(t.blend), t.blend.id, with_for_update=True)
        assert blend is not None
        service.record_generated(db, blend, shot, now=x.days_ago(day))
        for entry in db.scalars(select(h.BlendEntry).where(h.BlendEntry.snapshot_id == shot.id)):
            entry.first_added_at = x.days_ago(day)
        db.commit()
    kept = db.scalars(select(BlendAppearance).where(BlendAppearance.track_id == t.tracks[0].id)).all()
    assert len(kept) == 1  # it was there the whole time: one stretch
    assert set(kept[0].member_ids) == {t.a.id, t.b.id}
    assert kept[0].shown_from == x.days_ago(90) and kept[0].shown_to == x.days_ago(40)
    before = _counted(t)
    for old in db.scalars(select(BlendSnapshot).where(BlendSnapshot.current_to.is_not(None))).all():
        db.delete(old)
    db.commit()
    assert _counted(t) == before == {("ana", "Track 0"): 2}
    shown = appearances.shown(db, t.blend)[f"t:{t.tracks[0].id}"]
    assert shown.spans == ((x.days_ago(90), None),)


def test_the_tick_writes_down_what_no_generation_did(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    h.snapshot(db, t.blend, [h.entry(h.song(db, "Next"))], at=x.days_ago(5))  # no "generated" signal
    assert db.scalar(select(BlendAppearance.id)) is None
    assert tick.run(now=utcnow(), only="appearances") == {"appearances": 1}
    db.expire_all()
    assert len(db.scalars(select(BlendAppearance)).all()) == 4
    assert tick.run(now=utcnow() + timedelta(days=2), only="appearances") in ({"appearances": 0}, {})


def test_an_outside_recording_counts_once_it_arrives(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    outside = h.make_external(db, "Found outside", ["Someone"])
    h.snapshot(db, t.blend, [h.entry(outside, "discovery")], at=x.days_ago(20))
    arrived = h.song(db, "Found outside", artist="Someone")
    outside.local_track_id = arrived.id
    db.commit()
    x.play(db, t.ana, arrived, x.days_ago(3), 2, blend=t.blend)
    assert _counted(t) == {("ana", f"t:{arrived.id}"): 2}


# --- whose ------------------------------------------------------------------------------------------------------------


def test_nothing_before_joining_and_nothing_beyond_the_switches(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    dan, eve = h.make_user(db, "dan"), h.make_user(db, "eve")
    d = h.join(db, t.blend, dan, joined_at=x.days_ago(20))
    h.join(db, t.blend, eve, role="viewer", joined_at=x.days_ago(80))
    for user in (t.ana, t.ben, t.cleo, dan, eve):
        x.play(db, user, t.tracks[2], x.days_ago(50), blend=t.blend)
        x.play(db, user, t.tracks[2], x.days_ago(10), blend=t.blend)
    h.share(db, t.blend, t.ben, statistics=False)
    h.share(db, t.blend, t.cleo, history=False)
    found = {p.member_id: p.plays for p in _all(t)}
    assert found == {t.a.id: 2, d.id: 1}  # Dan's first one was before they joined; Eve is a viewer
    h.member(db, t.blend, t.ana).history_from = x.days_ago(30).date()
    db.commit()
    assert {p.member_id: p.plays for p in _all(t)}[t.a.id] == 1
    h.deactivate(db, dan)
    assert {p.member_id for p in _all(t)} == {t.a.id}


def test_private_sessions_stay_out_unless_they_are_shared(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.play(db, t.ana, t.tracks[0], x.days_ago(10), 2, blend=t.blend)
    x.play(db, t.ana, t.tracks[0], x.days_ago(9), 3, blend=t.blend)
    h.private_session(db, t.ana, x.days_ago(9) - timedelta(hours=1), x.days_ago(9) + timedelta(hours=1))
    assert _counted(t) == {("ana", "Track 0"): 2}
    h.share(db, t.blend, t.ana, private_sessions=True)
    assert _counted(t) == {("ana", "Track 0"): 5}


def test_without_earlier_years_only_the_last_twelve_months(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = x.make_blend(db, ana, ben, age=800)
    track = h.song(db, "Old friend")
    h.snapshot(db, blend, [h.entry(track)], at=x.days_ago(790))
    x.play(db, ana, track, x.days_ago(700), blend=blend)
    x.play(db, ana, track, x.days_ago(7), blend=blend)
    assert sum(p.plays for p in plays.for_blend(db, blend, blend.created_at, utcnow())) == 2
    h.share(db, blend, ana, historical=False)
    assert sum(p.plays for p in plays.for_blend(db, blend, blend.created_at, utcnow())) == 1


# --- the numbers ------------------------------------------------------------------------------------------------------


def _stats(t: SimpleNamespace, viewer: Any = None, key: str = "all") -> dict[str, Any]:
    return statistics.of_blend(t.db, t.blend, viewer or t.ana, period.parse(t.blend, key))


def test_the_numbers_of_a_blend(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.play(db, t.ana, t.tracks[0], x.days_ago(50), 3, blend=t.blend)
    x.play(db, t.ben, t.tracks[0], x.days_ago(49), 2, blend=t.blend)
    x.play(db, t.ben, t.tracks[1], x.days_ago(48), 1, blend=t.blend)
    x.play(db, t.cleo, t.tracks[3], x.days_ago(47), 1, blend=t.blend, counted=False, listened_ms=5_000)
    x.added(db, t.c, t.tracks[3], at=x.days_ago(60))
    x.vote(db, t.b, t.tracks[0], "love")
    x.vote(db, t.c, t.tracks[0], "dislike")
    x.vote(db, t.a, t.tracks[1], "dislike", anonymous=True)
    out = _stats(t)
    assert out["counted"] == {"participants": 3, "of": 3}
    assert out["totals"] == {"plays": 6, "listened_ms": 6 * 180_000 + 5_000, "recordings": 2, "listeners": 2,
                             "added": 1, "likes": 1, "dislikes": 1}  # fmt: skip
    top = out["most_played"]["items"]
    assert [(i["track"]["title"], i["plays"], i["listeners"]) for i in top] == [("Track 0", 5, 2), ("Track 1", 1, 1)]  # fmt: skip
    assert [(a["name"], a["plays"]) for a in out["artists"]] == [("Artist 0", 5), ("Artist 1", 1)]
    assert [(g["name"], g["plays"], g["share"]) for g in out["genres"]] == [("Jazz", 5, 0.8333), ("Rock", 1, 0.1667)]  # fmt: skip
    assert sum(m["plays"] for m in out["months"]) == 6
    assert x.names(out["people"]) == ["You", "Ben", "Cleo"] and out["others"] is None
    by_name = {r["person"]["name"]: r for r in out["people"]}
    assert by_name["You"]["plays"] == 3 and by_name["You"]["votes"] == 0  # an anonymous vote isn't counted
    assert by_name["You"]["playlist_share"] == 0.375 and by_name["Cleo"]["playlist_share"] == 0.25
    assert by_name["Cleo"]["added"] == 1 and by_name["Ben"]["votes"] == 1
    assert "Subsonic" in out["note"]


def test_switching_statistics_off_takes_someone_out_at_once(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    for user in (t.ana, t.ben, t.cleo):
        x.play(db, user, t.tracks[0], x.days_ago(10), 2, blend=t.blend)
    h.share(db, t.blend, t.ben, statistics=False)
    for viewer in (t.ana, t.ben, t.cleo):
        out = _stats(t, viewer)
        assert out["totals"]["plays"] == 4 and out["counted"] == {"participants": 2, "of": 3}
        assert "Ben" not in x.names(out["people"])
    x.gone(db, t.blend, t.cleo)
    out = _stats(t)
    assert out["totals"]["plays"] == 2 and out["counted"] == {"participants": 1, "of": 2}
    assert "leo" not in str(out)


def test_who_shares_no_history_is_not_shown_with_zero_plays(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.play(db, t.ben, t.tracks[0], x.days_ago(10), 2, blend=t.blend)
    h.share(db, t.blend, t.ben, history=False)
    assert x.names(_stats(t)["people"]) == ["You", "Cleo"]
    mine = next(r for r in _stats(t, t.ben)["people"] if r["person"]["you"])
    assert mine["plays"] is None and mine["listened_ms"] is None  # they know their own switches


def test_guests_are_not_shown_with_zero_plays(trio: SimpleNamespace, db: Session) -> None:
    h.guest(db, trio.blend, "Gwen")
    out = _stats(trio)
    assert out["counted"] == {"participants": 3, "of": 4} and "Gwen" not in x.names(out["people"])


def test_lists_respect_their_own_switches(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.play(db, t.ana, t.tracks[0], x.days_ago(10), blend=t.blend)
    x.play(db, t.ben, t.tracks[1], x.days_ago(10), 4, blend=t.blend)
    h.share(db, t.blend, t.ben, tracks=False, artists=False, genres=False)
    out = _stats(t)
    assert out["totals"]["plays"] == 5  # the number is what ``statistics`` shares; what was played isn't
    assert [g["name"] for g in out["genres"]] == ["Jazz"]
    h.share(db, t.blend, t.ben, genres=True)
    out = _stats(t)
    assert x.titles(out["most_played"]) == ["Track 0"] and [a["name"] for a in out["artists"]] == ["Artist 0"]
    assert {g["name"] for g in out["genres"]} == {"Jazz", "Rock"}


def test_people_without_a_name_are_added_up_and_in_small_groups_everyone_is(
    trio: SimpleNamespace, db: Session
) -> None:
    t = trio
    for n, user in enumerate((t.ana, t.ben, t.cleo), start=1):
        x.play(db, user, t.tracks[0], x.days_ago(10), n, blend=t.blend)
    h.share(db, t.blend, t.cleo, anonymous=True)
    out = _stats(t)  # two named people and one without a name: naming Ben would say who the other is
    assert x.names(out["people"]) == ["You"]
    assert out["others"]["participants"] == 2 and out["others"]["plays"] == 5
    assert "leo" not in str(out)
    for name, anonymous in (("dan", False), ("eve", True), ("finn", False)):
        user = h.make_user(db, name)
        h.join(db, t.blend, user, anonymous=anonymous, joined_at=x.days_ago(30))
        x.play(db, user, t.tracks[0], x.days_ago(5), blend=t.blend)
    out = _stats(t)
    assert x.names(out["people"]) == ["You", "Ben", "Dan", "Finn"]
    assert out["others"]["participants"] == 2 and out["others"]["plays"] == 4
    hers = _stats(t, t.cleo)
    assert next(r for r in hers["people"] if r["person"]["you"])["plays"] == 3


def test_a_restricted_viewer_never_reads_what_is_hidden_from_them(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    kid = x.restricted(db, "kid")
    h.join(db, t.blend, kid, joined_at=x.days_ago(50))
    rude = h.song(db, "Rude words", artist="Rude Person", explicit=True, genres=["Rock"])
    h.snapshot(db, t.blend, [h.entry(rude, members=[t.a]), h.entry(t.tracks[0], members=[t.a])], at=x.days_ago(30))  # fmt: skip
    x.play(db, t.ana, rude, x.days_ago(10), 5, blend=t.blend)
    x.play(db, t.ana, t.tracks[0], x.days_ago(10), 1, blend=t.blend)
    out = _stats(t, kid)
    assert x.titles(out["most_played"]) == ["Track 0"] and out["most_played"]["hidden"] == 1
    assert "Rude" not in str(out)
    assert out["totals"]["plays"] == 6  # numbers are the Blend's, not a list of titles
    assert x.titles(_stats(t)["most_played"]) == ["Rude words", "Track 0"]


def test_periods(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.play(db, t.ana, t.tracks[0], x.days_ago(50), 3, blend=t.blend)
    x.play(db, t.ana, t.tracks[0], x.days_ago(2), 1, blend=t.blend)
    assert _stats(t, key="30d")["totals"]["plays"] == 1
    month = period.month_key(x.days_ago(50).date())
    assert _stats(t, key=month)["totals"]["plays"] >= 3
    empty = _stats(t, key="1d")
    assert empty["totals"]["plays"] == 0 and empty["most_played"] == {"items": [], "hidden": 0}


def test_a_failing_absorb_never_stops_a_generation(
    trio: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Signals run in savepoints: a fault in the bookkeeping is logged, the new playlist stays, the tick catches up."""
    t = trio
    monkeypatch.setattr(signals, "strict", False)
    monkeypatch.setattr(appearances, "_absorb", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    shot = h.snapshot(db, t.blend, [h.entry(h.song(db, "Next"))], current=False)
    blend = db.get(type(t.blend), t.blend.id, with_for_update=True)
    assert blend is not None
    service.record_generated(db, blend, shot)
    db.commit()
    assert blend.current_snapshot_id == shot.id and db.scalar(select(BlendAppearance.id)) is None
    monkeypatch.undo()
    tick.run(now=utcnow(), only="appearances")
    db.expire_all()
    assert len(db.scalars(select(BlendAppearance)).all()) == 4


def test_nothing_private_is_read_for_somebody_elses_numbers(trio: SimpleNamespace, db: Session) -> None:
    """Plays outside the Blend never move its numbers, however many there are."""
    t = trio
    x.play(db, t.ana, t.tracks[0], x.days_ago(40), 30)
    assert db.scalar(select(ListeningEvent.id).limit(1)) is not None
    out = _stats(t)
    assert out["totals"]["plays"] == 0 and out["months"] == []
