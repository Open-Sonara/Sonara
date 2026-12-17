"""Sonara Blend (Phase 42), what stays out (decisions §9.2, spec §57.15): recordings, songs in every version, artists,
genres with their subgenres, languages, version types and explicit music; the Blend's rules, which act at once, and a
person's own, which nobody else learns about; until a day, in the Blend's time zone."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendExclusion, Track, User
from sonara.services.blend import exclusions, recordings, voting
from tests import blend_helpers as h
from tests import blend_voting_helpers as v

pytestmark = pytest.mark.integration


@pytest.fixture
def world(db: Session) -> Any:
    """Two people and a playlist with something for every kind of exclusion."""
    ana, ben = v.people(db, 2)
    metal = h.genre(db, "Test metal")
    h.genre(db, "Test doom", metal)
    loud = h.make_artist(db, "Loud")
    db.commit()
    plain, live = (
        h.song(db, "Plain", artist="Calm"),
        h.song(db, "Plain (live)", artist="Calm", versions=["live"]),
    )
    h.work(db, "Plain", plain, live)
    tracks = {
        "plain": plain,
        "live": live,
        "loud": h.song(db, "Shout", artist=loud),
        "with": h.song(db, "Duet", artist="Calm", featured=[loud]),
        "doom": h.song(db, "Slow", genres=["Test doom"]),
        "german": h.song(db, "Lied", languages=["de"]),
        "explicit": h.song(db, "Rude", explicit=True),
        "other": h.song(db, "Other"),
    }
    blend = h.make_blend(db, ana, ben)
    h.snapshot(db, blend, [h.entry(t) for t in tracks.values()])
    return blend, ana, ben, tracks, {"loud": loud.id, "metal": metal.id}


def _out(
    db: Session, blend: Blend, who: User | None, by: User, kind: str, ref: Any = None, **more: Any
) -> BlendExclusion:
    member = v.membership(db, blend, who) if who is not None else None
    row = exclusions.add(db, blend, member, by, kind, str(ref) if ref is not None else None, **more)
    db.commit()
    return row


CASES = [
    ("recording", lambda t, ids: v.key(t["plain"]), {"plain"}),
    ("work", lambda t, ids: v.key(t["live"]), {"plain", "live"}),
    ("artist", lambda t, ids: ids["loud"], {"loud", "with"}),
    ("genre", lambda t, ids: ids["metal"], {"doom"}),
    ("language", lambda t, ids: "de", {"german"}),
    ("version_type", lambda t, ids: "live", {"live"}),
    ("explicit", lambda t, ids: None, {"explicit"}),
]


@pytest.mark.parametrize(("kind", "ref", "gone"), CASES, ids=[c[0] for c in CASES])
def test_every_kind_for_the_blend(db: Session, world: Any, kind: str, ref: Any, gone: set[str]) -> None:
    blend, ana, _, tracks, ids = world
    titles = {name: track.title for name, track in tracks.items()}
    with h.recorded_signals() as told:
        row = _out(db, blend, None, ana, kind, ref(tracks, ids))
    assert told.names == ["playlist_changed"] and blend.dirty_reasons == ["feedback"]
    assert v.playing(db, blend) == [title for name, title in titles.items() if name not in gone]
    exclusions.remove(db, blend, h.member(db, blend, ana), row.id, configure=True)
    db.commit()
    assert v.playing(db, blend) == list(titles.values())  # they come back to where they were


@pytest.mark.parametrize(("kind", "ref", "gone"), CASES, ids=[c[0] for c in CASES])
def test_every_kind_for_one_person(db: Session, world: Any, kind: str, ref: Any, gone: set[str]) -> None:
    blend, ana, ben, tracks, ids = world
    with h.recorded_signals() as told:
        _out(db, blend, ben, ben, kind, ref(tracks, ids))
        assert voting.blocked(db, blend) == voting.Blocked() and blend.dirty_reasons == []
        v.run_tick(db)
    assert told.sent == [] and len(v.playing(db, blend)) == len(tracks)  # the current playlist stays
    assert blend.dirty_reasons == ["feedback"]
    sieve = recordings.Sieve.of(db, voting.blocked(db, blend))
    traits = recordings.traits(db, [v.key(t) for t in tracks.values()])
    assert {name for name, t in tracks.items() if sieve.left_out(v.key(t), traits[v.key(t)])} == gone
    assert exclusions.shown(db, blend, h.member(db, blend, ana), ana) == ([], 0)


def test_outside_recordings_are_compared_by_what_is_known(db: Session, world: Any) -> None:
    blend, ana, _, _, ids = world
    for kind, ref in (
        ("artist", ids["loud"]),
        ("genre", ids["metal"]),
        ("explicit", None),
        ("version_type", "live"),
    ):
        _out(db, blend, None, ana, kind, ref)
    rows = {
        "artist": h.make_external(db, "A", ["LOUD"]),
        "genre": h.make_external(db, "B", ["Someone"]),
        "live": h.make_external(db, "C (Live)", ["Someone"]),
        "fine": h.make_external(db, "D", ["Someone"]),
    }
    rows["genre"].genres = ["test doom"]
    db.commit()
    sieve = recordings.Sieve.of(db, voting.blocked(db, blend))
    traits = recordings.traits(db, [v.key(r) for r in rows.values()])
    assert {n for n, r in rows.items() if sieve.left_out(v.key(r), traits[v.key(r)])} == {
        "artist",
        "genre",
        "live",
    }


def test_until_a_day_where_the_blend_is(db: Session) -> None:
    ana, ben = v.people(db, 2)
    track = h.song(db, "One")
    blend = h.make_blend(db, ana, ben, timezone=h.EAST)  # it's tomorrow there already
    h.snapshot(db, blend, [h.entry(track)])
    now = datetime.combine(utcnow().date(), datetime.min.time(), UTC) + timedelta(hours=20)
    today = now.date()
    with pytest.raises(ValidationFailed):
        exclusions.add(db, blend, None, ana, "recording", v.key(track), until=today, now=now)
    with pytest.raises(ValidationFailed):
        exclusions.add(
            db, blend, None, ana, "recording", v.key(track), until=date(today.year + 11, 1, 1), now=now
        )
    row = exclusions.add(
        db, blend, None, ana, "recording", v.key(track), until=today + timedelta(days=1), now=now
    )
    db.commit()
    assert v.playing(db, blend) == []
    v.run_tick(db, now + timedelta(hours=10))  # still that day in the Blend's time zone
    assert db.get(BlendExclusion, row.id) is not None
    v.run_tick(db, now + timedelta(days=1))
    assert db.scalar(select(BlendExclusion)) is None and voting.blocked(db, blend) == voting.Blocked()


def test_the_same_thing_again_changes_its_last_day(db: Session, world: Any) -> None:
    blend, ana, ben, tracks, _ = world
    first = _out(db, blend, None, ana, "recording", v.key(tracks["plain"]))
    day = utcnow().date() + timedelta(days=30)
    again = _out(db, blend, None, ana, "recording", v.key(tracks["plain"]), until=day)
    assert again.id == first.id and again.until == day
    mine = _out(db, blend, ben, ben, "recording", v.key(tracks["plain"]))
    assert mine.id != first.id  # for himself as well: the Blend's rule may go
    exclusions.remove(
        db, blend, h.member(db, blend, ben), mine.id, configure=False
    )  # nobody saw it: it's gone
    db.commit()
    assert db.get(BlendExclusion, mine.id) is None


def test_taking_it_back_and_leaving_it_out_again(db: Session, world: Any) -> None:
    blend, _, ben, tracks, _ = world
    key = v.key(tracks["plain"])
    row = _out(db, blend, ben, ben, "recording", key)
    v.run_tick(db)
    exclusions.remove(db, blend, h.member(db, blend, ben), row.id, configure=False)
    db.commit()
    assert key in voting.blocked(db, blend).recordings  # until the tick
    with pytest.raises(NotFound):
        exclusions.remove(db, blend, h.member(db, blend, ben), row.id, configure=False)
    assert _out(db, blend, ben, ben, "recording", key).id == row.id
    v.run_tick(db)
    assert key in voting.blocked(db, blend).recordings
    (shown,), hidden = exclusions.shown(db, blend, h.member(db, blend, ben), ben)
    assert (shown.scope, shown.pending, shown.label, hidden) == ("me", False, "Plain by Calm", 0)


def test_what_cant_be_left_out(db: Session, world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    blend, ana, _, tracks, _ = world
    nobody = "00000000-0000-4000-8000-000000000000"
    for kind, ref, error in (
        ("mood", "sad", ValidationFailed), ("recording", None, ValidationFailed), ("recording", "what?", NotFound),
        ("recording", f"t:{nobody}", NotFound), ("artist", nobody, NotFound), ("artist", "Loud", NotFound),
        ("genre", nobody, NotFound), ("work", nobody, NotFound), ("work", v.key(tracks["other"]), ValidationFailed),
        ("language", "klingonish", ValidationFailed), ("version_type", "nothing", ValidationFailed),
    ):  # fmt: skip
        with pytest.raises(error):
            exclusions.add(db, blend, None, ana, kind, ref)
    monkeypatch.setattr(exclusions, "MAX_PER_PERSON", 1)
    _out(db, blend, None, ana, "language", "en")
    with pytest.raises(ValidationFailed):
        _out(db, blend, None, ana, "language", "fr")


def test_people_with_library_restrictions(db: Session, world: Any) -> None:
    """They can't leave out (or learn the name of) what they may not see; how many there are is told."""
    from sonara.services import restrictions

    blend, ana, _, tracks, _ = world
    rude = h.make_artist(db, "Rude")
    hidden = h.song(db, "Hidden", artist=rude, explicit=True)
    h.work(db, "Hidden", hidden, h.song(db, "Hidden again", artist=rude, explicit=True))
    kid = h.make_user(db, "kid", hide_explicit=True)
    me = h.join(db, blend, kid)
    for kind, ref in (("recording", v.key(hidden)), ("artist", rude.id), ("work", v.key(hidden))):
        _out(db, blend, None, ana, kind, ref)
        with restrictions.scoped(db, kid), pytest.raises(NotFound):
            exclusions.add(db, blend, me, kid, kind, str(ref))
    _out(db, blend, None, ana, "recording", v.key(tracks["other"]))
    _out(db, blend, None, ana, "language", "de")
    with restrictions.scoped(db, kid):
        rows, count = exclusions.shown(db, blend, me, kid)
    assert {row.label for row in rows} == {"Other by Artist", "de"} and count == 3


def test_exclusions_of_people_who_dont_vote_rest(db: Session, world: Any) -> None:
    """Like their votes: they are kept, and count again when the person does."""
    blend, _, ben, tracks, _ = world
    _out(db, blend, ben, ben, "recording", v.key(tracks["plain"]))
    v.run_tick(db)
    me = h.member(db, blend, ben)
    for role, counts in (("viewer", False), ("participant", True)):
        me.role = role
        db.commit()
        assert voting.blocked(db, blend).recordings == ({v.key(tracks["plain"])} if counts else set())
    h.deactivate(db, ben)
    assert voting.blocked(db, blend).recordings == set()
    ben.is_active = True
    db.commit()
    assert voting.blocked(db, blend).recordings == {v.key(tracks["plain"])}
    h.leave(db, blend, ben)
    assert voting.blocked(db, blend).recordings == set()


def test_a_merged_or_deleted_thing_is_harmless(db: Session, world: Any) -> None:
    blend, ana, _, tracks, _ = world
    _out(db, blend, None, ana, "recording", v.key(tracks["plain"]))
    db.delete(db.get(Track, tracks["plain"].id))
    db.commit()
    (row,), hidden = exclusions.shown(db, blend, h.member(db, blend, ana), ana)
    assert row.label == "Plain by Calm" and hidden == 0
    assert "Plain" not in v.playing(db, blend)
