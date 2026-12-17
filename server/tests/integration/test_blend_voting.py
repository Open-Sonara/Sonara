"""Sonara Blend (Phase 42), votes and what they decide (decisions §9.1 to §9.3, spec §57.14, §57.15): every rule in real
Blends of 2, 3 and 10 people, with guests, and with someone leaving, pausing or joining while a vote is open; what
everyone likes; what feedback asks of the next playlist; and feedback that also counts for the person themselves."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendFeedback,
    BlendLedgerEntry,
    BlendMember,
    DiscoveryFeedback,
    Favorite,
    ListeningEvent,
    RecommendationHide,
    User,
)
from sonara.services.blend import access, config, feedback, service, signals, voting
from tests import blend_helpers as h
from tests import blend_voting_helpers as v

pytestmark = pytest.mark.integration


def _blend(
    db: Session, size: int, rule: str, applies_to: str = "everything", **more: Any
) -> tuple[Any, Blend]:
    people = v.people(db, size)
    return people, h.make_blend(db, people[0], *people[1:], settings=v.rules(rule, applies_to, **more))


def _change(db: Session, blend: Blend, owner: User, **changes: Any) -> None:
    service.update_settings(db, blend, changes, actor=owner, granted=access.get_blend(db, owner, blend.id)[1])
    db.commit()


# --- vetoes -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("size", [2, 3, 10])
def test_one_veto_takes_the_track_out_now(db: Session, size: int) -> None:
    people, blend = _blend(db, size, "any")
    one, two = h.song(db, "One"), h.song(db, "Two")
    h.snapshot(db, blend, [h.entry(one), h.entry(two)])
    with h.recorded_signals() as seen:
        assert v.say(db, blend, people[-1], one, "veto")
    assert v.playing(db, blend) == ["Two"]
    assert v.standing(db, blend, one).state == "vetoed" and v.standing(db, blend, one).vetoes == 1
    assert v.standing(db, blend, two) == voting.VoteState(eligible=size)
    assert voting.blocked(db, blend).recordings == {v.key(one)}
    assert seen.names == ["feedback_changed", "playlist_changed"]
    assert blend.dirty_reasons == ["feedback"]
    # taken back by mistake or on second thought: it is where it was
    v.unsay(db, blend, people[-1], one, "veto")
    assert v.playing(db, blend) == ["One", "Two"] and not voting.blocked(db, blend).recordings


def test_enough_negative_votes(db: Session) -> None:
    people, blend = _blend(db, 10, "threshold", threshold={"unit": "percent", "value": 25})
    one = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(one)])
    v.say(db, blend, people[1], one, "dislike")
    v.say(db, blend, people[2], one, "veto")
    assert v.playing(db, blend) == ["One"] and v.standing(db, blend, one).state == "none"
    v.say(db, blend, people[3], one, "dislike")
    assert v.playing(db, blend) == [] and v.standing(db, blend, one).state == "vetoed"
    v.say(db, blend, people[3], one, "like")  # a changed mind counts too
    assert v.playing(db, blend) == ["One"]


def test_without_a_rule_there_are_no_vetoes(db: Session) -> None:
    people, blend = _blend(db, 2, "none")
    one = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(one)])
    for value in ("veto", "approve"):
        with pytest.raises(ValidationFailed):
            v.say(db, blend, people[1], one, value)
    v.say(db, blend, people[1], one, "dislike")
    assert v.playing(db, blend) == ["One"] and v.standing(db, blend, one).dislikes == 1


def test_turning_voting_off_lets_vetoes_go(db: Session) -> None:
    people, blend = _blend(db, 2, "any")
    one = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(one)])
    v.say(db, blend, people[1], one, "veto")
    assert v.playing(db, blend) == []
    _change(db, blend, people[0], voting={"enabled": False})
    assert v.playing(db, blend) == ["One"]
    _change(db, blend, people[0], voting={"enabled": True})
    assert v.playing(db, blend) == []


def test_what_a_rule_is_about(db: Session) -> None:
    people, blend = _blend(db, 3, "any", "suggestions")
    generated, found, proposed = (h.song(db, t) for t in ("Generated", "Found", "Proposed"))
    h.snapshot(db, blend, [h.entry(generated)])
    v.discovery(db, blend, found)
    v.suggest(db, blend, people[1], proposed)
    for what in (generated, found):
        with pytest.raises(ValidationFailed):
            v.say(db, blend, people[2], what, "veto")
    v.say(db, blend, people[2], proposed, "veto")
    assert v.suggestions_of(db, blend)[0].status == "rejected"
    with pytest.raises(Conflict):  # the veto still stands
        v.suggest(db, blend, people[1], proposed)
    blend.voting = {**blend.voting, "applies_to": "discoveries"}
    db.commit()
    v.say(db, blend, people[2], found, "veto")
    assert v.standing(db, blend, found).state == "vetoed"
    with pytest.raises(ValidationFailed):
        v.say(db, blend, people[2], generated, "veto")


# --- approval ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("size", "more"), [(2, 1), (3, 1), (10, 5)])
def test_a_majority_approves(db: Session, size: int, more: int) -> None:
    """Whoever suggests a track is for it, so that many others are needed."""
    people, blend = _blend(db, size, "majority", "suggestions")
    track = h.song(db, "Proposed")
    with h.recorded_signals() as seen:
        v.suggest(db, blend, people[1], track)
        for person in people[2 : 1 + more]:
            v.say(db, blend, person, track, "approve")
    assert v.suggestions_of(db, blend)[0].status == "pending" and "approved" not in seen.names
    with h.recorded_signals() as seen:
        v.say(db, blend, people[0], track, "approve")
    row = v.suggestions_of(db, blend)[0]
    assert (row.status, row.decided_by_member_id) == ("approved", None)
    assert seen.of("approved")[0].by_vote and v.playing(db, blend) == ["Proposed"]


@pytest.mark.parametrize(("size", "against"), [(2, 1), (3, 2), (10, 5)])
def test_a_majority_turns_it_down(db: Session, size: int, against: int) -> None:
    people, blend = _blend(db, size, "majority", "suggestions")
    track = h.song(db, "Proposed")
    v.suggest(db, blend, people[0], track)
    for person in people[1:against]:
        v.say(db, blend, person, track, "reject")
    assert v.suggestions_of(db, blend)[0].status == "pending"
    with h.recorded_signals() as seen:
        v.say(db, blend, people[-1], track, "reject")
    assert v.suggestions_of(db, blend)[0].status == "rejected"
    assert seen.of("rejected")[0].by_vote and not seen.of("rejected")[0].expired


@pytest.mark.parametrize("size", [2, 3, 10])
def test_everyone_has_to_agree(db: Session, size: int) -> None:
    people, blend = _blend(db, size, "unanimous", "suggestions")
    good, bad = h.song(db, "Good"), h.song(db, "Bad")
    v.suggest(db, blend, people[0], good)
    v.suggest(db, blend, people[0], bad)
    for person in people[1:-1]:
        v.say(db, blend, person, good, "approve")
        v.say(db, blend, person, bad, "approve")
    assert {s.status for s in v.suggestions_of(db, blend)} == {"pending"}
    v.say(db, blend, people[-1], good, "approve")
    v.say(db, blend, people[-1], bad, "reject")
    assert [s.status for s in v.suggestions_of(db, blend)] == ["approved", "rejected"]
    assert v.playing(db, blend) == ["Good"]


@pytest.mark.parametrize("size", [2, 3, 10])
def test_the_host_decides(db: Session, size: int) -> None:
    people, blend = _blend(db, size, "host", "suggestions")
    track = h.song(db, "Proposed")
    v.suggest(db, blend, people[1], track)
    with pytest.raises(Forbidden):
        v.say(db, blend, people[1], track, "approve")
    assert v.suggestions_of(db, blend)[0].status == "pending"
    v.say(db, blend, people[0], track, "approve")
    assert v.playing(db, blend) == ["Proposed"]
    v.suggest(db, blend, people[0], h.song(db, "The host's own"))  # their word is enough
    assert v.playing(db, blend) == ["Proposed", "The host's own"]


# --- generated tracks that need approval ------------------------------------------------------------------------------


def test_a_generated_track_stays_while_the_vote_is_open(db: Session) -> None:
    people, blend = _blend(db, 3, "majority", open_days=7)
    wanted, unwanted, ignored, added = (h.song(db, t) for t in ("Wanted", "Unwanted", "Ignored", "Added"))
    came = utcnow() - timedelta(days=6)
    h.snapshot(db, blend, [h.entry(t) for t in (wanted, unwanted, ignored)], at=came)
    from sonara.services.blend import curation

    curation.add(db, blend, h.member(db, blend, people[0]), [v.recording(added)])
    v.say(db, blend, people[0], wanted, "approve")
    v.say(db, blend, people[1], wanted, "approve")
    v.say(db, blend, people[0], unwanted, "reject")
    v.say(db, blend, people[1], unwanted, "reject")
    assert v.standing(db, blend, wanted).state == "approved"
    assert v.standing(db, blend, unwanted).state == "rejected"
    assert v.standing(db, blend, ignored).state == "open"
    # turned down: not taken away now, but out of the next one
    assert v.playing(db, blend) == ["Added", "Wanted", "Unwanted", "Ignored"]
    assert voting.blocked(db, blend).recordings == {v.key(unwanted)}
    for entry in blend_entries(db, blend):
        entry.first_added_at = utcnow() - timedelta(days=8)
    db.commit()
    assert v.standing(db, blend, ignored).state == "rejected"  # nobody approved it in time
    assert voting.blocked(db, blend).recordings == {v.key(unwanted), v.key(ignored)}
    assert v.standing(db, blend, added).state == "none"  # added by someone: it needs nobody's approval
    for person in people[:2]:
        v.say(db, blend, person, ignored, "approve")  # late, but before the next playlist
    assert voting.blocked(db, blend).recordings == {v.key(unwanted)}
    for person in people[:2]:
        v.say(db, blend, person, added, "reject")
    assert v.key(added) in voting.blocked(db, blend).recordings


def blend_entries(db: Session, blend: Blend) -> Any:
    from sonara.services.blend import generate

    return generate.current(db, blend)


def test_discoveries_that_wait_for_approval(db: Session) -> None:
    people, blend = _blend(db, 3, "majority", "discoveries")
    here, outside = h.song(db, "Here"), h.make_external(db, "Outside", ["Someone"])
    for what in (here, outside):
        v.discovery(db, blend, what)
    assert voting.waiting(db, blend) == {v.key(here), v.key(outside)}
    assert not voting.blocked(db, blend).recordings  # they may be shown, just not played from the playlist
    for person in people[:2]:
        v.say(db, blend, person, outside, "approve")
    assert voting.waiting(db, blend) == {v.key(here)}
    for person in people[:2]:
        v.say(db, blend, person, here, "reject")
    assert voting.blocked(db, blend).recordings == {v.key(here)}
    blend.voting = {**blend.voting, "applies_to": "everything"}
    db.commit()
    assert voting.waiting(db, blend) == frozenset()


# --- who may vote -----------------------------------------------------------------------------------------------------


def test_guests_vote_when_the_owner_lets_them(db: Session) -> None:
    people, blend = _blend(db, 2, "majority", "suggestions")
    gwen = h.guest(db, blend, "Gwen")
    track = h.song(db, "Proposed")
    assert v.standing(db, blend, track).eligible == 3
    v.suggest(db, blend, people[1], track)
    v.say(db, blend, gwen, track, "approve")
    assert v.suggestions_of(db, blend)[0].status == "approved"
    blend.permissions = {**blend.permissions, "guest": {"vote": False}}
    db.commit()
    other = h.song(db, "Another")
    v.suggest(db, blend, people[1], other)
    assert v.standing(db, blend, other).eligible == 2
    feedback_before = v.standing(db, blend, track).approvals
    assert feedback_before == 1  # Gwen's earlier vote doesn't count anymore


def _write(
    db: Session,
    blend: Blend,
    member: BlendMember,
    what: Any,
    aspect: str,
    value: str | None,
    *,
    anonymous: bool,
) -> None:
    """Store a guest's vote as the page for guests does (builder BQ): its own rows, then the signal."""
    row = db.scalar(
        select(BlendFeedback).where(BlendFeedback.blend_id == blend.id, BlendFeedback.member_id == member.id,
                                    BlendFeedback.recording_key == v.key(what), BlendFeedback.aspect == aspect)
    )  # fmt: skip
    if value is None:
        assert row is not None
        db.delete(row)
    elif row is None:
        db.add(BlendFeedback(blend_id=blend.id, member_id=member.id, aspect=aspect, value=value, anonymous=anonymous,
                             **v.recording(what).columns()))  # fmt: skip
    else:
        row.value, row.anonymous = value, anonymous
    db.flush()
    signals.send(db, blend, "feedback_changed", recording_key=v.key(what), anonymous=anonymous)
    db.commit()


def _with_guest(db: Session, rule: str, **more: Any) -> tuple[list[User], Blend, BlendMember]:
    people, blend = _blend(db, 2, rule, **more)
    return people, blend, h.guest(db, blend, "Gwen")


def test_a_guests_vote_settles_like_everybodys(db: Session) -> None:
    people, blend, gwen = _with_guest(db, "majority")
    track = h.song(db, "Proposed")
    h.snapshot(db, blend, [])
    v.suggest(db, blend, people[0], track)
    with h.recorded_signals() as told:
        _write(db, blend, gwen, track, "approval", "approve", anonymous=False)
    assert told.names == ["feedback_changed", "playlist_changed", "approved"]  # two of three
    assert v.suggestions_of(db, blend)[0].status == "approved" and v.playing(db, blend) == ["Proposed"]
    assert blend.dirty_reasons == ["feedback"]


def test_a_guests_rating_settles_like_everybodys(db: Session) -> None:
    people, blend, gwen = _with_guest(db, "threshold", threshold={"unit": "votes", "value": 2})
    bad, good = h.song(db, "Bad"), h.song(db, "Good")
    h.snapshot(db, blend, [h.entry(bad), h.entry(good)])
    v.say(db, blend, people[0], bad, "dislike")
    for person in people:
        v.say(db, blend, person, good, "like")
    with h.recorded_signals() as told:
        _write(db, blend, gwen, bad, "reaction", "dislike", anonymous=False)
        _write(db, blend, gwen, good, "reaction", "love", anonymous=False)
    assert v.playing(db, blend) == ["Good"]
    assert told.names == ["feedback_changed", "playlist_changed", "feedback_changed", "shared_favorite"]
    _write(db, blend, gwen, bad, "reaction", None, anonymous=False)
    assert v.playing(db, blend) == ["Bad", "Good"]


def test_an_unnamed_guests_vote_waits_like_everybodys(db: Session) -> None:
    people, blend, gwen = _with_guest(db, "majority")
    track = h.song(db, "Proposed")
    h.snapshot(db, blend, [])
    v.suggest(db, blend, people[0], track)
    blend.dirty_reasons, blend.dirty_since = [], None
    db.commit()
    db.refresh(blend)
    changed = blend.updated_at
    with h.recorded_signals() as told:
        _write(db, blend, gwen, track, "approval", "approve", anonymous=True)
    assert told.names == ["feedback_changed"] and told.sent[0][1].actor_id is None
    db.refresh(blend)
    assert blend.updated_at == changed and blend.dirty_reasons == []
    assert v.standing(db, blend, track).approvals == 1 and v.suggestions_of(db, blend)[0].status == "pending"
    with h.recorded_signals() as told:
        assert v.run_tick(db)["votes.publish"] == 1
    assert told.names == ["feedback_changed", "playlist_changed", "approved"]
    assert v.suggestions_of(db, blend)[0].status == "approved" and v.run_tick(db)["votes.publish"] == 0


def test_an_unnamed_guest_changes_a_vote_that_counts(db: Session) -> None:
    """What follows waits. (The page for guests overwrites its row, so the number itself moves at once.)"""
    people, blend, gwen = _with_guest(db, "threshold", threshold={"unit": "votes", "value": 2})
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    v.say(db, blend, people[0], track, "dislike")
    _write(db, blend, gwen, track, "reaction", "like", anonymous=True)
    v.run_tick(db)
    _write(db, blend, gwen, track, "reaction", "dislike", anonymous=True)
    assert v.playing(db, blend) == ["One"]
    v.run_tick(db)
    assert v.playing(db, blend) == []


def test_a_guest_whose_time_is_over_doesnt_count(db: Session) -> None:
    _, blend = _blend(db, 2, "any")
    gwen = h.guest(db, blend, "Gwen", expires_in=timedelta(hours=1))
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    v.say(db, blend, gwen, track, "veto")
    assert voting.blocked(db, blend).recordings == {v.key(track)}
    from sonara.models import BlendGuest

    db.get(BlendGuest, gwen.id).expires_at = utcnow() - timedelta(minutes=1)  # type: ignore[union-attr]
    db.commit()
    assert not voting.blocked(db, blend).recordings and v.standing(db, blend, track).eligible == 2


def test_someone_leaves_while_the_vote_is_open(db: Session) -> None:
    people, blend = _blend(db, 4, "majority", "suggestions")
    track = h.song(db, "Proposed")
    v.suggest(db, blend, people[1], track)
    v.say(db, blend, people[2], track, "approve")  # two of four aren't more than half
    v.run_tick(db)
    assert v.suggestions_of(db, blend)[0].status == "pending"
    h.leave(db, blend, people[3])
    with h.recorded_signals() as seen:
        v.run_tick(db)  # two of three are
    assert v.suggestions_of(db, blend)[0].status == "approved" and seen.of("approved")[0].by_vote
    assert v.playing(db, blend) == ["Proposed"]


def test_whoever_leaves_takes_their_votes_along(db: Session) -> None:
    people, blend = _blend(db, 3, "any")
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    v.say(db, blend, people[2], track, "veto")
    h.leave(db, blend, people[2])
    assert not voting.blocked(db, blend).recordings and v.standing(db, blend, track).vetoes == 0
    assert db.scalar(select(BlendFeedback)) is None


def test_someone_pauses_and_comes_back(db: Session) -> None:
    """Deactivated accounts don't count, neither as a voice nor among those who are asked."""
    people, blend = _blend(db, 3, "unanimous", "suggestions")
    track, vetoed = h.song(db, "Proposed"), h.song(db, "No")
    v.suggest(db, blend, people[1], track)
    v.suggest(db, blend, people[1], vetoed)
    v.say(db, blend, people[0], track, "approve")
    h.deactivate(db, people[2])
    v.run_tick(db)
    assert [s.status for s in v.suggestions_of(db, blend)] == ["approved", "pending"]
    people[2].is_active = True
    db.commit()
    v.say(db, blend, people[0], vetoed, "approve")
    assert v.standing(db, blend, vetoed).eligible == 3
    assert v.suggestions_of(db, blend)[1].status == "pending"  # they are asked again


def test_someone_joins_while_the_vote_is_open(db: Session) -> None:
    people, blend = _blend(db, 3, "unanimous", "suggestions")
    track = h.song(db, "Proposed")
    v.suggest(db, blend, people[0], track)
    v.say(db, blend, people[1], track, "approve")
    late = h.make_user(db, "late")
    h.join(db, blend, late)
    v.say(db, blend, people[2], track, "approve")
    assert v.suggestions_of(db, blend)[0].status == "pending"
    v.say(db, blend, late, track, "approve")
    assert v.suggestions_of(db, blend)[0].status == "approved"


def test_a_viewers_old_votes_dont_count(db: Session) -> None:
    people, blend = _blend(db, 3, "any")
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    v.say(db, blend, people[2], track, "veto")
    h.member(db, blend, people[2]).role = "viewer"
    db.commit()
    assert not voting.blocked(db, blend).recordings and v.standing(db, blend, track).eligible == 2


# --- the end of a vote ------------------------------------------------------------------------------------------------


def test_when_the_time_is_over(db: Session) -> None:
    people, blend = _blend(db, 10, "majority", "suggestions", open_days=3)
    some, none = h.song(db, "Some voted"), h.song(db, "Nobody voted")
    v.suggest(db, blend, people[0], some)
    v.suggest(db, blend, people[1], none)
    v.unsay(db, blend, people[1], none, "approval")
    later = utcnow() + timedelta(days=3, minutes=1)
    with h.recorded_signals() as seen:
        v.run_tick(db, utcnow() + timedelta(days=2))
        assert seen.of("rejected") == []
        v.run_tick(db, later)
    assert [s.status for s in v.suggestions_of(db, blend)] == ["rejected", "expired"]
    assert [(r.by_vote, r.expired) for r in seen.of("rejected")] == [(True, False), (False, True)]
    v.suggest(db, blend, people[2], none)  # it may be suggested again
    assert v.suggestions_of(db, blend)[-1].status == "pending"


def test_an_archived_blend_decides_nothing(db: Session) -> None:
    people, blend = _blend(db, 3, "majority", "suggestions")
    track = h.song(db, "Proposed")
    v.suggest(db, blend, people[0], track)
    h.deactivate(db, people[2])
    service.archive(db, blend, actor=people[0])
    db.commit()
    with h.recorded_signals() as seen:
        v.run_tick(db)
    assert v.suggestions_of(db, blend)[0].status == "pending" and seen.names == []


def test_one_blend_that_fails_doesnt_stop_the_others(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.blend import signals

    people, broken = _blend(db, 3, "majority", "suggestions")
    fine = h.make_blend(db, people[0], *people[1:], settings=v.rules("majority", "suggestions"))
    track = h.song(db, "Proposed")
    for blend in (broken, fine):
        v.suggest(db, blend, people[1], track)
        v.say(db, blend, people[2], track, "approve", anonymous=True)
    real = feedback.publish

    def publish(session: Session, blend: Blend) -> list[str]:
        if blend.id == broken.id:
            raise RuntimeError("boom")
        return real(session, blend)

    monkeypatch.setattr(signals, "strict", False)
    monkeypatch.setattr(feedback, "publish", publish)
    assert v.run_tick(db)["votes.publish"] == 1
    assert [v.suggestions_of(db, b)[0].status for b in (broken, fine)] == ["pending", "approved"]
    monkeypatch.setattr(feedback, "publish", real)
    v.run_tick(db)  # nothing was lost
    assert v.suggestions_of(db, broken)[0].status == "approved"


# --- one recording under two keys -------------------------------------------------------------------------------------


def test_votes_follow_an_outside_recording_into_the_library(db: Session) -> None:
    people, blend = _blend(db, 3, "any")
    outside = h.make_external(db, "Song", ["Someone"])
    v.discovery(db, blend, outside)
    v.say(db, blend, people[0], outside, "like")
    v.say(db, blend, people[1], outside, "veto")
    track = h.song(db, "Song", artist="Someone")
    outside.local_track_id = track.id
    db.commit()
    assert voting.blocked(db, blend).recordings == {v.key(outside), v.key(track)}
    found = voting.state(db, blend, [v.key(track), v.key(outside)])
    assert found[v.key(track)] == found[v.key(outside)]
    assert (found[v.key(track)].state, found[v.key(track)].likes) == ("vetoed", 1)
    v.unsay(db, blend, people[1], track, "veto")  # taken back under its new key
    assert not voting.blocked(db, blend).recordings
    v.say(db, blend, people[0], track, "love")  # one person, one reaction
    assert (v.standing(db, blend, outside).likes, v.standing(db, blend, outside).loves) == (0, 1)
    assert len(db.scalars(select(BlendFeedback)).all()) == 1


# --- what everyone likes ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("size", [2, 3, 10])
def test_a_shared_favorite_is_told_once(db: Session, size: int) -> None:
    people, blend = _blend(db, size, "none")
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    with h.recorded_signals() as seen:
        for person in people[:-1]:
            v.say(db, blend, person, track, "like")
        assert seen.of("shared_favorite") == []
        v.say(db, blend, people[-1], track, "love")
        v.say(db, blend, people[0], track, "dislike")
        v.say(db, blend, people[0], track, "like")
    (told,) = seen.of("shared_favorite")
    assert (told.recording_key, told.track_id, told.participants) == (v.key(track), track.id, size)
    assert told.actor_id is None


def test_a_shared_favorite_is_one_row_in_the_ledger(db: Session) -> None:
    """Milestones and challenges count these rows, by recording."""

    def noted() -> list[str]:
        return list(
            db.scalars(select(BlendLedgerEntry.subject_key).where(BlendLedgerEntry.blend_id == blend.id,
                                                                  BlendLedgerEntry.kind == "shared_favorite"))
        )  # fmt: skip

    people, blend = _blend(db, 2, "none")
    outside = h.make_external(db, "Song", ["Someone"])
    v.discovery(db, blend, outside)
    for person in people:
        v.say(db, blend, person, outside, "like")
    assert noted() == [v.key(outside)]
    track = h.song(db, "Song", artist="Someone")
    outside.local_track_id = track.id  # now it's in the library, under another key
    db.commit()
    with h.recorded_signals() as seen:
        v.say(db, blend, people[0], track, "love")
        v.unsay(db, blend, people[1], track, "reaction")
        v.say(db, blend, people[1], track, "like", anonymous=True)
        v.run_tick(db)
    assert seen.of("shared_favorite") == [] and noted() == [v.key(outside)]


@pytest.mark.parametrize("anonymous", [False, True])
def test_a_vote_taken_back_is_gone(db: Session, anonymous: bool) -> None:
    """No trace stays in ``blend_feedback`` (quizzes look there): at once, or from the tick on when it had no name."""
    people, blend = _blend(db, 3, "any")
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    for value in ("like", "more", "veto"):
        v.say(db, blend, people[1], track, value, anonymous=anonymous)
    v.run_tick(db)
    assert len(db.scalars(select(BlendFeedback)).all()) == 3
    for aspect in ("reaction", "steer", "veto"):
        v.unsay(db, blend, people[1], track, aspect)
    if anonymous:
        v.run_tick(db)
    assert db.scalars(select(BlendFeedback)).all() == []


def test_alone_nothing_is_shared(db: Session) -> None:
    people, blend = _blend(db, 1, "none")
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    with h.recorded_signals() as seen:
        v.say(db, blend, people[0], track, "love")
    assert seen.of("shared_favorite") == []


def test_a_discovery_people_like(db: Session) -> None:
    people, blend = _blend(db, 3, "none")
    outside = h.make_external(db, "New", ["Someone"])
    row = v.discovery(db, blend, outside)
    with h.recorded_signals() as seen:
        v.say(db, blend, people[0], outside, "like")
        v.say(db, blend, people[0], outside, "love")  # nobody new
        v.unsay(db, blend, people[0], outside, "reaction")
        v.say(db, blend, people[0], outside, "like")  # nor this
        v.say(db, blend, people[1], outside, "like")
    assert [(d.likes, d.participants, d.state) for d in seen.of("discovery_liked")] == [
        (1, 3, "new"),
        (2, 3, "new"),
    ]
    db.refresh(row)
    assert row.everyone_liked_at is None
    with h.recorded_signals() as seen:
        v.say(db, blend, people[2], outside, "love")
    db.refresh(row)
    assert row.everyone_liked_at is not None
    assert seen.of("discovery_liked")[0].likes == 3 and seen.of("shared_favorite")[0].track_id is None


# --- what it asks of the next playlist --------------------------------------------------------------------------------


def test_steering(db: Session) -> None:
    people, blend = _blend(db, 2, "none")
    rock, jazz = h.genre(db, "Rock"), h.genre(db, "Jazz")
    loud, calm = h.make_artist(db, "Loud"), h.make_artist(db, "Calm")
    one, two = h.song(db, "One", artist=loud, genres=[rock]), h.song(db, "Two", artist=loud, genres=[jazz])
    three = h.song(db, "Three", artist=calm, genres=[jazz])
    h.snapshot(db, blend, [h.entry(t) for t in (one, two, three)])
    for person, what, value in (
        (0, one, "love"), (1, one, "like"), (0, two, "dislike"), (1, three, "skip"),
        (0, one, "more"), (0, two, "less"), (1, three, "more"),
    ):  # fmt: skip
        v.say(db, blend, people[person], what, value)
    found = feedback.steering(db, blend)
    assert found.recordings == {v.key(one): 0.8, v.key(two): -0.5, v.key(three): -0.15}
    assert found.artists == {loud.id: 0.0, calm.id: 0.5}  # more of one track, less of the other
    assert found.genres == {rock.id: 0.5, jazz.id: 0.0}  # one person for it, one against
    h.deactivate(db, people[0])
    assert feedback.steering(db, blend).recordings == {v.key(one): 0.6, v.key(three): -0.3}


# --- for the person themselves ----------------------------------------------------------------------------------------


def test_feedback_stays_in_the_blend(db: Session) -> None:
    people, blend = _blend(db, 2, "any")
    track, outside = h.song(db, "One"), h.make_external(db, "Out", ["Someone"])
    h.snapshot(db, blend, [h.entry(track), h.entry(outside)])
    for what in (track, outside):
        for value in ("love", "more", "dislike", "veto"):
            v.say(db, blend, people[0], what, value)
    for model in (Favorite, RecommendationHide, DiscoveryFeedback, ListeningEvent):
        assert db.scalar(select(model)) is None, model.__name__


def test_also_for_my_own_recommendations(db: Session) -> None:
    people, _ = _blend(db, 2, "any")
    me = people[0]
    track, other = h.song(db, "One", artist="Loud"), h.song(db, "Two")
    outside = h.make_external(db, "Out", ["Someone"])

    def use(what: Any, value: str) -> str | None:
        done = feedback.apply_globally(db, me, v.recording(what), v.ASPECT[value], value)
        db.commit()
        return done

    assert use(track, "like") == "favorite"
    assert db.scalars(select(Favorite.entity_id).where(Favorite.user_id == me.id)).all() == [track.id]
    assert use(other, "veto") == "hidden"
    assert db.scalars(
        select(RecommendationHide.entity_id).where(RecommendationHide.user_id == me.id)
    ).all() == [other.id]
    assert use(outside, "dislike") == "discover" and use(track, "more") == "discover"
    said = {(f.subject, f.action) for f in db.scalars(select(DiscoveryFeedback))}
    assert said == {("recording", "dislike"), ("artist", "more")}
    assert use(track, "skip") is None and use(track, "approve") is None
    assert db.scalar(select(Favorite).where(Favorite.user_id != me.id)) is None


# --- storage ----------------------------------------------------------------------------------------------------------


def test_a_vote_is_one_row_that_changes(db: Session) -> None:
    people, blend = _blend(db, 2, "none")
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    assert v.say(db, blend, people[0], track, "like")
    with h.recorded_signals() as seen:
        assert not v.say(db, blend, people[0], track, "like")  # nothing new to tell
    assert seen.names == []
    v.say(db, blend, people[0], track, "dislike")
    v.say(db, blend, people[0], track, "more")
    rows = db.scalars(select(BlendFeedback).order_by(BlendFeedback.aspect)).all()
    assert [(r.aspect, r.value, r.title) for r in rows] == [
        ("reaction", "dislike", "One"),
        ("steer", "more", "One"),
    ]
    with pytest.raises(ValidationFailed):
        feedback.give(db, blend, h.member(db, blend, people[0]), v.recording(track), "reaction", "veto")
    with pytest.raises(ValidationFailed):
        feedback.give(db, blend, h.member(db, blend, people[0]), v.recording(track), "mood", "like")
    db.rollback()
    assert {e.kind for e in db.scalars(select(BlendLedgerEntry))} <= {"discovery_liked", "shared_favorite"}


def test_the_defaults_of_a_family(db: Session) -> None:
    people = v.people(db, 3)
    blend = h.make_blend(db, *people, type_="family")
    assert config.load(blend).voting.rule == "any" and config.load(blend).voting.applies_to == "everything"
    track = h.song(db, "One")
    h.snapshot(db, blend, [h.entry(track)])
    v.say(db, blend, people[2], track, "veto")
    assert v.playing(db, blend) == []
