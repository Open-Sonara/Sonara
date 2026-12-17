"""Sonara Blend (Phase 42), what people put into the playlist by hand (decisions §9.4, spec §57.14, §57.23): added tracks
and their order, pins, notes, suggestions of tracks and of other versions, and what keeps them out or brings them back."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendCurated, BlendEntry, BlendNote, BlendSnapshot, Track, User
from sonara.services.blend import (
    access,
    curation,
    exclusions,
    generate,
    recordings,
    service,
    signals,
    suggestions,
    voting,
)
from tests import blend_helpers as h
from tests import blend_voting_helpers as v

pytestmark = pytest.mark.integration


@pytest.fixture
def trio(db: Session) -> Any:
    """Ana's Blend with Ben and Cleo: One, Two and Three were generated; Four and Five are in the library."""
    people = [h.make_user(db, name) for name in ("ana", "ben", "cleo")]
    songs = {t: h.song(db, t, artist=f"{t} band") for t in ("One", "Two", "Three", "Four", "Five")}
    blend = h.make_blend(db, *people, settings=v.rules("any"))
    ana = h.member(db, blend, people[0])
    h.snapshot(db, blend, [h.entry(songs[t], members=[ana]) for t in ("One", "Two", "Three")])
    return blend, people, songs


def _add(db: Session, blend: Blend, who: User, *tracks: v.Music, **more: Any) -> dict[str, str]:
    """Reasons of the ones left out, by key."""
    _, skipped = curation.add(
        db, blend, v.membership(db, blend, who), [v.recording(t) for t in tracks], **more
    )
    db.commit()
    return {row.key: row.reason for row in skipped}


def _entries(db: Session, blend: Blend) -> dict[str, BlendEntry]:
    db.expire_all()
    return {entry.title or "": entry for entry in generate.current(db, blend)}


def _change(db: Session, blend: Blend, owner: User, **changes: Any) -> None:
    service.update_settings(db, blend, changes, actor=owner, granted=access.get_blend(db, owner, blend.id)[1])
    db.commit()


def _generated(db: Session, blend: Blend, *tracks: Track) -> None:
    """A generation finishes with these tracks (builder BG's part, as far as curation sees it)."""
    row = h.snapshot(db, blend, [h.entry(t) for t in tracks])
    signals.send(db, blend, "generated", job_id=None, snapshot_id=row.id)
    db.commit()


# --- adding ---------------------------------------------------------------------------------------------------------------


def test_added_tracks_stand_first_in_their_own_section(db: Session, trio: Any) -> None:
    blend, (ana, ben, _), songs = trio
    version, snapshot = blend.curation_version, blend.current_snapshot_id
    with h.recorded_signals() as told:
        assert _add(db, blend, ben, songs["Four"]) == {}
    assert told.names == ["playlist_changed"] and told.sent[0][1].snapshot_id == snapshot
    assert v.playing(db, blend) == ["Four", "One", "Two", "Three"]
    assert blend.curation_version == version + 1 and blend.current_snapshot_id == snapshot  # no new playlist
    four = _entries(db, blend)["Four"]
    assert (four.section, four.reason, four.pinned) == ("curated", "curated", False)
    assert four.sources == {"members": [str(h.member(db, blend, ben).id)]}
    assert _add(db, blend, ana, songs["Five"], position=0, hide_name=True) == {}
    assert v.playing(db, blend) == ["Five", "Four", "One", "Two", "Three"]
    assert _entries(db, blend)["Five"].sources == {
        "members": [str(h.member(db, blend, ana).id)],
        "hide_name": True,
    }
    assert [(r.key, r.kind, r.reason, r.position) for r in curation.rows(db, blend)] == [
        (v.key(songs["Five"]), "added", "curated", 0), (v.key(songs["Four"]), "added", "curated", 1)]  # fmt: skip


def test_several_at_once_and_what_doesnt_come_in(db: Session, trio: Any) -> None:
    blend, (ana, ben, cleo), songs = trio
    _add(db, blend, ana, songs["Four"])
    v.say(db, blend, ben, songs["Two"], "veto")
    kid = h.song(db, "Loud", explicit=True)
    _change(db, blend, ana, rules={"content": {"explicit": "clean_only"}})
    assert _add(db, blend, cleo, songs["Five"], songs["Four"], songs["Two"], kid, songs["Three"]) == {
        v.key(songs["Four"]): "It was added already.",
        v.key(songs["Two"]): curation.LEFT_OUT,
        v.key(kid): "This Blend only takes clean music.",
    }
    assert v.playing(db, blend) == ["Four", "Five", "Three", "One"]  # Three moved up from the generated ones
    three = _entries(db, blend)["Three"]
    assert (three.section, three.reason) == ("curated", "curated")
    assert (
        db.scalar(select(BlendEntry.id).where(BlendEntry.title == "Three", BlendEntry.id != three.id)) is None
    )


def test_there_is_a_limit(db: Session, trio: Any) -> None:
    blend, (ana, *_), songs = trio
    h.set_settings(db, max_tracks=20)
    more = [h.song(db, f"More {n}") for n in range(20)]
    skipped = _add(db, blend, ana, *more, songs["Four"])
    assert skipped == {v.key(songs["Four"]): "People can add at most 20 tracks."}
    assert len(curation.rows(db, blend)) == 20


def test_a_blend_without_a_playlist_gets_one(db: Session) -> None:
    ana, ben = v.people(db, 2)
    blend = h.make_blend(db, ana, ben)
    assert curation.rows(db, blend) == []
    curation.apply(db, blend)  # nothing to put in: no empty playlist
    assert blend.current_snapshot_id is None
    with h.recorded_signals() as told:
        _add(db, blend, ana, h.song(db, "First"))
    assert told.names == ["snapshot_created", "playlist_changed"]
    (row,) = db.scalars(select(BlendSnapshot))
    assert (row.id, row.number, row.kind, row.trigger) == (
        blend.current_snapshot_id,
        1,
        "generated",
        "manual",
    )
    assert v.playing(db, blend) == ["First"]


def test_taking_tracks_out(db: Session, trio: Any) -> None:
    blend, (ana, *_), songs = trio
    _add(db, blend, ana, songs["Four"], songs["Five"])
    for gone, left in (("Four", ["Five", "One", "Two", "Three"]), ("Two", ["Five", "One", "Three"])):
        with h.recorded_signals() as told:
            curation.remove(db, blend, v.key(songs[gone]))
            db.commit()
        assert told.names == ["playlist_changed"] and v.playing(db, blend) == left
    assert [e.position for e in _entries(db, blend).values()] == [0, 1, 2]
    with pytest.raises(NotFound):
        curation.remove(db, blend, v.key(songs["Two"]))
    kept = db.scalars(select(BlendEntry).where(BlendEntry.removed_at.is_not(None))).all()
    assert {e.title for e in kept} == {"Four", "Two"}  # plays before that still find their entry
    _generated(db, blend, songs["Two"], songs["One"])  # only the playlist of then, not a ban
    assert v.playing(db, blend) == ["Five", "Two", "One"]


def test_an_outside_recording_can_be_added_once_the_blend_knows_it(db: Session, trio: Any) -> None:
    blend, (ana, *_), _ = trio
    new = h.make_external(db, "From outside", ["Someone"])
    v.discovery(db, blend, new)
    _add(db, blend, ana, new)
    assert v.playing(db, blend)[0] == "From outside"
    new.local_track_id = h.song(db, "From outside").id  # now it is in the library
    db.commit()
    v.say(db, blend, ana, db.get(Track, new.local_track_id), "veto")
    assert "From outside" not in v.playing(db, blend)


def _flow_adds(db: Session, blend: Blend, who: User, what: Track) -> str:
    """Flow's "Add a track" with the functions of this area (merge note for builder BA)."""
    key = v.key(what)
    if any(row.recording_key == key for row in curation.stored(db, blend)):
        return "already"
    curation.refuse(db, blend, key)
    _, skipped = curation.add(
        db, blend, h.member(db, blend, who), [recordings.find(db, who, blend, key, library=True)]
    )
    if skipped:
        raise Conflict(skipped[0].reason)
    return "added"


def test_what_flow_relies_on(db: Session, trio: Any) -> None:
    """Flow adds a track and asks :func:`curation.rows` whether it may be there; "everyone likes it" compares likes with
    ``eligible``."""
    blend, (ana, ben, cleo), songs = trio
    guest = h.guest(db, blend, "Gwen")
    h.join(db, blend, h.make_user(db, "vera"), role="viewer")
    assert v.standing(db, blend, songs["Five"]).eligible == 4  # nobody said anything about it yet
    for person in (ana, ben, cleo):
        v.say(db, blend, person, songs["One"], "like")
    it = v.standing(db, blend, songs["One"])
    assert it.likes + it.loves < it.eligible
    v.say(db, blend, guest, songs["One"], "love")
    it = v.standing(db, blend, songs["One"])
    assert it.likes + it.loves == it.eligible

    exclusions.add(db, blend, None, ana, "recording", v.key(songs["Four"]))
    v.say(db, blend, ben, songs["Two"], "veto")
    for title in ("Four", "Two", "Five"):  # written without this module's functions
        db.add(BlendCurated(blend_id=blend.id, kind="added", position=0, member_id=h.member(db, blend, ana).id,
                            **v.recording(songs[title]).columns()))  # fmt: skip
    db.flush()
    assert [row.key for row in curation.rows(db, blend)] == [v.key(songs["Five"])]
    db.rollback()

    version = blend.curation_version
    assert (
        _flow_adds(db, blend, ana, songs["Five"]) == "added"
        and _flow_adds(db, blend, ana, songs["Five"]) == "already"
    )
    with pytest.raises(Conflict, match="left out"):
        _flow_adds(db, blend, ana, songs["Four"])
    curation.remove(db, blend, v.key(songs["Five"]))
    assert blend.curation_version == version + 2  # an open website notices both
    assert v.playing(db, blend) == ["One", "Three"]


# --- order ------------------------------------------------------------------------------------------------------------------


def test_order_with_a_version(db: Session, trio: Any) -> None:
    blend, (ana, ben, _), songs = trio
    _add(db, blend, ana, songs["Four"], songs["Five"])
    keys = [v.key(songs["Five"]), v.key(songs["Four"])]
    seen = blend.curation_version
    curation.reorder(db, blend, ana, keys, expected_version=seen)
    db.commit()
    assert v.playing(db, blend)[:2] == ["Five", "Four"] and blend.curation_version == seen + 1
    with pytest.raises(Conflict) as stale:
        curation.reorder(db, blend, ben, keys[::-1], expected_version=seen)
    assert stale.value.details == {"current_version": seen + 1}
    with pytest.raises(Conflict):
        curation.reorder(db, blend, ben, keys[:1], expected_version=seen + 1)
    with pytest.raises(ValidationFailed):
        curation.reorder(db, blend, ben, [keys[0], *keys], expected_version=seen + 1)
    assert v.playing(db, blend)[:2] == ["Five", "Four"]


def test_order_by_someone_who_doesnt_see_everything(db: Session, trio: Any) -> None:
    blend, (ana, *_), songs = trio
    kid = h.make_user(db, "kid", hide_explicit=True)
    h.join(db, blend, kid, role="curator")
    loud = h.song(db, "Loud", explicit=True)
    _add(db, blend, ana, songs["Four"], loud, songs["Five"])
    version = blend.curation_version
    with pytest.raises(Conflict):  # with the track they don't see: as if it weren't among them
        curation.reorder(
            db,
            blend,
            kid,
            [v.key(loud), v.key(songs["Five"]), v.key(songs["Four"])],
            expected_version=version,
        )
    curation.reorder(db, blend, kid, [v.key(songs["Five"]), v.key(songs["Four"])], expected_version=version)
    db.commit()
    assert v.playing(db, blend)[:3] == ["Five", "Loud", "Four"]


# --- pins --------------------------------------------------------------------------------------------------------------------


def test_pins_hold_a_track(db: Session, trio: Any) -> None:
    blend, (ana, *_), songs = trio
    me = h.member(db, blend, ana)
    curation.pin(db, blend, me, v.key(songs["Two"]))
    curation.pin(db, blend, me, v.key(songs["Two"]))
    db.commit()
    two = _entries(db, blend)["Two"]
    assert (
        two.pinned and two.section == "generated" and two.reason == "member_favorite"
    )  # it stays where it is
    assert [(r.key, r.kind, r.reason) for r in curation.rows(db, blend)] == [
        (v.key(songs["Two"]), "pinned", "pinned")
    ]
    with pytest.raises(NotFound):
        curation.pin(db, blend, me, v.key(songs["Five"]))
    _add(db, blend, ana, songs["Four"])
    with pytest.raises(Conflict):
        curation.pin(db, blend, me, v.key(songs["Four"]))
    _add(db, blend, ana, songs["Two"])  # adding it says more than pinning
    assert [r.kind for r in curation.stored(db, blend)] == ["added", "added"]
    assert not _entries(db, blend)["Two"].pinned


def test_unpinning_leaves_it_until_the_next_playlist(db: Session, trio: Any) -> None:
    blend, (ana, *_), songs = trio
    curation.pin(db, blend, h.member(db, blend, ana), v.key(songs["Two"]))
    curation.unpin(db, blend, v.key(songs["Two"]))
    curation.unpin(db, blend, v.key(songs["Two"]))
    _add(db, blend, ana, songs["Four"])
    curation.unpin(db, blend, v.key(songs["Four"]))  # added, not pinned: it stays
    db.commit()
    assert v.playing(db, blend) == ["Four", "One", "Two", "Three"] and not _entries(db, blend)["Two"].pinned
    assert [r.kind for r in curation.rows(db, blend)] == ["added"]


# --- what keeps them out ----------------------------------------------------------------------------------------------------


def test_a_veto_is_stronger_and_can_be_taken_back(db: Session, trio: Any) -> None:
    blend, (ana, ben, _), songs = trio
    _add(db, blend, ana, songs["Four"])
    curation.pin(db, blend, h.member(db, blend, ana), v.key(songs["Two"]))
    db.commit()
    v.say(db, blend, ben, songs["Four"], "veto")
    v.say(db, blend, ben, songs["Two"], "veto")
    assert v.playing(db, blend) == ["One", "Three"] and curation.rows(db, blend) == []
    assert [r.kind for r in curation.stored(db, blend)] == ["added"]  # the pin is gone, Ana's track waits
    v.unsay(db, blend, ben, songs["Four"], "veto")
    v.unsay(db, blend, ben, songs["Two"], "veto")
    assert v.playing(db, blend) == ["Four", "One", "Two", "Three"] and not _entries(db, blend)["Two"].pinned


def test_the_blends_rules_hold_for_added_tracks_too(db: Session, trio: Any) -> None:
    blend, (ana, *_), _ = trio
    loud = h.song(db, "Loud", explicit=True)
    _add(db, blend, ana, loud)
    _change(db, blend, ana, rules={"content": {"explicit": "clean_only"}})
    assert curation.rows(db, blend) == [] and len(curation.stored(db, blend)) == 1
    curation.apply(db, blend)
    assert "Loud" not in v.playing(db, blend)
    _change(db, blend, ana, rules={"content": {"explicit": "any"}})
    curation.apply(db, blend)
    assert v.playing(db, blend)[0] == "Loud"


def test_what_changed_while_a_playlist_was_made_holds_for_it(db: Session, trio: Any) -> None:
    """A generation reads votes, pins and added tracks when it starts; these came afterwards."""
    blend, (ana, ben, _), songs = trio
    _add(db, blend, ana, songs["Four"])
    curation.pin(db, blend, h.member(db, blend, ana), v.key(songs["Two"]))
    v.say(db, blend, ben, songs["Three"], "veto")
    _generated(db, blend, songs["Three"], songs["Five"], songs["One"])
    assert v.playing(db, blend) == ["Four", "Five", "One", "Two"]
    entries = _entries(db, blend)
    assert (
        entries["Four"].section == "curated" and entries["Two"].pinned and entries["Two"].reason == "pinned"
    )
    assert [e.position for e in entries.values()] == [0, 1, 2, 3]


def test_nothing_is_told_when_nothing_changes(db: Session, trio: Any) -> None:
    blend, (ana, *_), songs = trio
    _add(db, blend, ana, songs["Four"])
    with h.recorded_signals() as told:
        curation.apply(db, blend)
        curation.apply(db, blend)
    assert told.sent == []


# --- suggestions ------------------------------------------------------------------------------------------------------------


def test_suggesting_and_approving_by_hand(db: Session, trio: Any) -> None:
    blend, (ana, ben, cleo), songs = trio
    with h.recorded_signals() as told:
        row = v.suggest(db, blend, ben, songs["Four"], note="For the drive")
    ((name, said),) = told.sent
    assert name == "suggested" and said.suggestion_id == row.id and said.actor_id == ben.id
    assert row.status == "pending" and row.kind == "track"
    with pytest.raises(Conflict, match="suggested already"):
        v.suggest(db, blend, cleo, songs["Four"])
    with pytest.raises(Conflict, match="in the playlist already"):
        v.suggest(db, blend, cleo, songs["One"])
    assert v.playing(db, blend) == ["One", "Two", "Three"]
    with h.recorded_signals() as told:
        suggestions.approve(db, blend, row, h.member(db, blend, ana))
        db.commit()
    assert told.names == ["playlist_changed", "approved"]
    said = told.of("approved")[0]
    assert not said.by_vote and said.actor_id == ana.id
    four = _entries(db, blend)["Four"]
    assert (four.section, four.reason) == ("curated", "suggested")
    assert four.sources["members"] == [str(h.member(db, blend, ben).id)]  # "Suggested by Ben"
    assert curation.stored(db, blend)[0].note == "For the drive"
    with pytest.raises(Conflict, match="decided already"):
        suggestions.reject(db, blend, row, h.member(db, blend, ana))


def test_rejecting_and_withdrawing(db: Session, trio: Any) -> None:
    blend, (ana, ben, cleo), songs = trio
    one, two = v.suggest(db, blend, ben, songs["Four"]), v.suggest(db, blend, ben, songs["Five"])
    with h.recorded_signals() as told:
        suggestions.reject(db, blend, one, h.member(db, blend, ana))
        with pytest.raises(Forbidden):
            suggestions.withdraw(db, two, h.member(db, blend, cleo))
        suggestions.withdraw(db, two, h.member(db, blend, ben))
        db.commit()
    assert told.names == ["rejected"]
    assert [s.status for s in v.suggestions_of(db, blend)] == ["rejected", "withdrawn"]
    assert v.suggest(db, blend, cleo, songs["Four"]).status == "pending"  # somebody may ask again
    with pytest.raises(Conflict):
        suggestions.withdraw(db, two, h.member(db, blend, ben))


def test_a_veto_turns_a_suggestion_down(db: Session, trio: Any) -> None:
    blend, (_, ben, cleo), songs = trio
    v.suggest(db, blend, ben, songs["Four"])
    v.say(db, blend, cleo, songs["Four"], "veto")
    (row,) = v.suggestions_of(db, blend)
    assert row.status == "rejected" and row.decided_by_member_id is None
    with pytest.raises(Conflict, match="left out"):
        v.suggest(db, blend, ben, songs["Four"])


def test_adding_a_suggested_track_approves_it(db: Session, trio: Any) -> None:
    blend, (ana, ben, _), songs = trio
    v.suggest(db, blend, ben, songs["Four"])
    _add(db, blend, ana, songs["Four"])
    (row,) = v.suggestions_of(db, blend)
    assert row.status == "approved" and row.decided_by_member_id == h.member(db, blend, ana).id


@pytest.mark.parametrize("where", ["generated", "added"])
def test_another_version_takes_its_place(db: Session, trio: Any, where: str) -> None:
    blend, (ana, ben, _), songs = trio
    live = h.song(db, "One (live)", versions=["live"])
    h.work(db, "One", songs["One"], live)
    if where == "added":
        _add(db, blend, ana, songs["Four"], songs["One"], songs["Five"])
    with pytest.raises(ValidationFailed):
        v.suggest(db, blend, ben, h.song(db, "Not a version"), replaces=v.key(songs["One"]))
    with pytest.raises(NotFound):
        v.suggest(db, blend, ben, live, replaces=v.key(h.song(db, "Elsewhere")))
    row = v.suggest(db, blend, ben, live, replaces=v.key(songs["One"]))
    assert row.kind == "version"
    suggestions.approve(db, blend, row, h.member(db, blend, ana))
    db.commit()
    expected = (
        ["One (live)", "Two", "Three"]
        if where == "generated"
        else ["Four", "One (live)", "Five", "Two", "Three"]
    )
    assert v.playing(db, blend) == expected


def test_versions_need_a_confirmed_link(db: Session, trio: Any) -> None:
    from sonara.models import RecordingRelationship

    blend, (_, ben, _), songs = trio
    cover = h.song(db, "One again")
    h.work(db, "One", songs["One"], cover)
    for link in db.scalars(select(RecordingRelationship)):
        link.status = "suggested"
    db.commit()
    with pytest.raises(ValidationFailed):
        v.suggest(db, blend, ben, cover, replaces=v.key(songs["One"]))


def test_a_track_that_is_gone(db: Session, trio: Any) -> None:
    blend, (ana, ben, _), songs = trio
    row = v.suggest(db, blend, ben, songs["Four"])
    songs["Four"].deleted_at = utcnow()
    db.commit()
    with pytest.raises(ValidationFailed):
        suggestions.approve(db, blend, row, h.member(db, blend, ana))
    db.rollback()
    assert v.suggestions_of(db, blend)[0].status == "pending" and v.playing(db, blend) == [
        "One",
        "Two",
        "Three",
    ]
    suggestions.reject(db, blend, row, h.member(db, blend, ana))  # it can be cleared away


def test_too_many_open_suggestions(db: Session, trio: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    blend, (_, ben, cleo), songs = trio
    monkeypatch.setattr(suggestions, "MAX_OPEN", 1)
    v.suggest(db, blend, ben, songs["Four"])
    with pytest.raises(ValidationFailed):
        v.suggest(db, blend, ben, songs["Five"])
    v.suggest(db, blend, cleo, songs["Five"])


def test_a_suggestion_nobody_decides_expires(db: Session, trio: Any) -> None:
    blend, (_, ben, _), songs = trio
    row = v.suggest(db, blend, ben, songs["Four"], now=utcnow() - timedelta(days=8))
    assert row.closes_at is not None and row.closes_at < utcnow()
    v.run_tick(db)
    assert v.suggestions_of(db, blend)[0].status == "expired" and v.playing(db, blend) == [
        "One",
        "Two",
        "Three",
    ]


def test_leaving_takes_open_suggestions_along(db: Session, trio: Any) -> None:
    blend, (ana, ben, _), songs = trio
    suggestions.approve(db, blend, v.suggest(db, blend, ben, songs["Four"]), h.member(db, blend, ana))
    v.suggest(db, blend, ben, songs["Five"])
    h.leave(db, blend, ben)
    assert [(s.title, s.status) for s in v.suggestions_of(db, blend)] == [("Four", "approved")]
    assert v.playing(db, blend) == ["Four", "One", "Two", "Three"]


# --- notes, changing, leaving ----------------------------------------------------------------------------------------------


def test_notes_are_one_per_person(db: Session, trio: Any) -> None:
    blend, (ana, ben, _), songs = trio
    a, b, key = h.member(db, blend, ana), h.member(db, blend, ben), v.key(songs["One"])
    curation.note(db, blend, a, key, "First")
    curation.note(db, blend, a, key, "Second")
    curation.note(db, blend, b, key, "Mine")
    db.commit()
    assert set(db.scalars(select(BlendNote.text))) == {"Second", "Mine"}
    curation.note(db, blend, a, key, None)
    curation.note(db, blend, a, key, None)
    assert db.scalars(select(BlendNote.text)).all() == ["Mine"]


def test_changing_an_added_track(db: Session, trio: Any) -> None:
    blend, (ana, ben, _), songs = trio
    key = v.key(songs["Four"])
    _add(db, blend, ben, songs["Four"])
    curation.update(db, blend, h.member(db, blend, ana), key, fields={"note": "From a curator"})
    with pytest.raises(ValidationFailed):
        curation.update(db, blend, h.member(db, blend, ana), key, fields={"hide_name": True})
    curation.update(db, blend, h.member(db, blend, ben), key, fields={"hide_name": True, "note": None})
    db.commit()
    assert _entries(db, blend)["Four"].sources["hide_name"] is True
    assert curation.stored(db, blend)[0].note is None
    with pytest.raises(NotFound):
        curation.update(db, blend, h.member(db, blend, ben), v.key(songs["One"]), fields={"note": "x"})


def test_added_tracks_outlive_who_added_them(db: Session, trio: Any) -> None:
    blend, (_, ben, _), songs = trio
    _add(db, blend, ben, songs["Four"])
    left = h.leave(db, blend, ben)
    curation.apply(db, blend)
    db.commit()
    (row,) = db.scalars(select(BlendCurated))
    assert row.member_id in (None, left.id) and v.playing(db, blend)[0] == "Four"


def test_a_personal_exclusion_waits_for_the_next_playlist(db: Session, trio: Any) -> None:
    """Nobody should see a track go when somebody says they don't want it."""
    blend, (ana, ben, cleo), songs = trio
    _add(db, blend, ana, songs["Four"])
    for key in (v.key(songs["Four"]), v.key(songs["One"])):
        exclusions.add(db, blend, h.member(db, blend, cleo), cleo, "recording", key)
    db.commit()
    v.run_tick(db)
    assert v.playing(db, blend) == ["Four", "One", "Two", "Three"]
    assert voting.blocked(db, blend).recordings == {v.key(songs["Four"]), v.key(songs["One"])}
    assert curation.rows(db, blend) == []
    _generated(db, blend, songs["Two"], songs["Five"])
    assert v.playing(db, blend) == ["Two", "Five"]
    assert _add(db, blend, ben, songs["One"]) == {v.key(songs["One"]): curation.LEFT_OUT}


def _sections(entries: Sequence[BlendEntry]) -> list[str]:
    return [entry.section for entry in entries]


def test_sections_stay_apart(db: Session, trio: Any) -> None:
    blend, (ana, *_), songs = trio
    _add(db, blend, ana, songs["Three"], songs["Five"])
    assert _sections(generate.current(db, blend)) == ["curated", "curated", "generated", "generated"]
