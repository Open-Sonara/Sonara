"""Sonara Blend (Phase 42): signals and what comes of them (decisions §5.4, §12.2, §14): handlers that fail alone, realtime
events with ids only, hook events once per participant, and votes nobody can be recognized by."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import Blend, User
from sonara.services.blend import events, ledger, registry, signals, tick
from tests import blend_helpers as h

KEY = f"t:{uuid.uuid4()}"


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def duo(db: Session) -> tuple[Blend, User, User]:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    return h.make_blend(db, ana, ben), ana, ben


# --- signals ----------------------------------------------------------------------------------------------------------


def test_handlers_run_in_order_and_fail_alone(db: Session, duo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    blend, *_ = duo
    ran: list[str] = []

    @signals.on("updated", order=10)
    def _second(session: Session, b: Blend, data: signals.Updated) -> None:
        ran.append("second")
        session.execute(update(Blend).where(Blend.id == b.id).values(description="half done"))
        raise RuntimeError("no")

    @signals.on("updated", order=1)
    def _first(session: Session, b: Blend, data: signals.Updated) -> None:
        ran.append(f"first {data.fields}")

    @signals.on("updated", order=20)
    def _third(session: Session, b: Blend, data: signals.Updated) -> None:
        ran.append("third")

    try:
        monkeypatch.setattr(signals, "strict", False)
        signals.on("updated", order=1)(_first)  # registering it again isn't running it twice
        signals.send(db, blend, "updated", fields=("name",))
        db.commit()
        assert ran == ["first ('name',)", "second", "third"]
        assert db.scalar(select(Blend.description)) == ""  # what it did is undone, the sender's work isn't
        monkeypatch.setattr(signals, "strict", True)
        with pytest.raises(RuntimeError):
            signals.send(db, blend, "updated")
    finally:
        for fn in (_first, _second, _third):
            signals.off(fn)
    assert not [name for name in signals.handlers("updated") if "test_" in name]


def test_what_send_refuses(db: Session, duo: Any) -> None:
    blend, *_ = duo
    with pytest.raises(ValueError, match="unknown"):
        signals.send(db, blend, "exploded")
    with pytest.raises(ValueError, match="names"):
        signals.send(db, blend, "consent_changed", member_id=uuid.uuid4(), names=["ana"])
    with pytest.raises(ValueError, match="unknown"):
        signals.on("exploded")


def test_things_that_happen_once(db: Session, duo: Any) -> None:
    blend, *_ = duo
    assert ledger.once(db, blend.id, "shared_favorite", KEY)
    assert not ledger.once(db, blend.id, "shared_favorite", KEY)
    db.rollback()
    assert ledger.once(db, blend.id, "shared_favorite", KEY)  # not if it was undone
    db.commit()
    assert not ledger.once(db, blend.id, "shared_favorite", KEY)
    assert ledger.once(db, blend.id, "milestone", KEY)  # another kind of thing
    ledger.forget(db, blend.id, "shared_favorite")
    assert ledger.once(db, blend.id, "shared_favorite", KEY)


# --- what may leave the server ----------------------------------------------------------------------------------------


def test_clean_keeps_names_and_times_inside() -> None:
    one = uuid.uuid4()
    assert events.clean({"a": one, "b": 3, "c": None, "d": date(2027, 1, 2), "e": "no_tracks", "f": KEY, "g": True,
                         "h": [one, "x"], "i": f"s:{'0' * 32}", "j": str(one).upper()}) == {
        "a": str(one), "b": 3, "c": None, "d": "2027-01-02", "e": "no_tracks", "f": KEY, "g": True,
        "h": [str(one), "x"], "i": f"s:{'0' * 32}", "j": str(one)}  # fmt: skip
    for bad in (
        "Ana",
        "my song",
        "a" * 65,
        datetime.now(UTC),
        {"nested": 1},
        [["deeper"]],
        ["Ana B"],
        object(),
        "",
    ):
        with pytest.raises(ValueError, match="Blend event payloads"):
            events.clean({"x": bad})


def test_every_signals_events(db: Session, duo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each signal with everything it can carry: only what the registry lists goes out, and only ids."""
    blend, ana, ben = duo
    track = h.song(db, "One")
    me = h.member(db, blend, ana)
    one = uuid.uuid4()
    values: dict[str, Any] = {
        "member_id": me.id, "user_id": ben.id, "track_id": track.id, "recording_key": f"t:{track.id}",
        "participants": 2, "actor_id": ana.id, "snapshot_id": one, "job_id": one, "suggestion_id": one,
        "discovery_id": one, "discovery_ids": (one,), "recap_id": one, "challenge_id": one, "invitation_id": one,
        "user_ids": (ana.id,), "before": "participant", "after": "curator", "day": date(2027, 1, 1), "value": 100,
        "code": "no_tracks", "threshold": 50, "score": 55, "period_key": "2027-05", "fields": ("name",),
        "status": "declined", "previous_member_id": one,
    }  # fmt: skip
    kinds = {"snapshot_created": "generated", "recap_ready": "month", "milestone": "plays", "suggested": "track",
             "challenge_created": "who_added"}  # fmt: skip
    for name, payload in signals.PAYLOADS.items():
        data = {f: v for f, v in values.items() if f in payload.__dataclass_fields__}
        if name in kinds:
            data["kind"] = kinds[name]
        get_redis().flushall()
        with h.recorded_events(monkeypatch) as seen:
            signals.send(db, blend, name, **data)
            db.commit()
        for to, event_type, body in seen.realtime:
            assert event_type in registry.REALTIME_TYPES and body["blend_id"] == str(blend.id) and to, name
            assert not {"user_id", "actor_id", "name", "anonymous"} & set(body), name
            assert str(ana.id) not in str(body) and str(ben.id) not in str(body), name
        hooks: dict[str, list[dict[str, Any]]] = {}
        for hook, body, user_id in seen.hooks:
            assert hook in registry.EVENTS and set(body) == set(registry.EVENTS[hook].payload), (name, hook)
            assert str(ana.id) not in str(body) and str(me.id) not in str(body), name
            hooks.setdefault(hook, []).append({**body, "to": user_id})
        for copies in hooks.values():  # one for each person, all about the same occurrence
            assert {c["to"] for c in copies} == {ana.id, ben.id} and len(copies) == 2, name
            assert len({c["occurrence_id"] for c in copies}) == 1
    # consent: others learn that something changed, never who or what
    with h.recorded_events(monkeypatch) as seen:
        signals.send(db, blend, "consent_changed", member_id=me.id, lowered=("history",))
    assert seen.hooks == [] and [(t, p) for _, t, p in seen.realtime] == [
        ("blend.updated", {"blend_id": str(blend.id), "version": blend.version, "status": "active"})]  # fmt: skip


def test_a_track_one_may_not_see_is_not_named(db: Session, duo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    blend, ana, _ = duo
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    h.join(db, blend, kid)
    track = h.song(db, "Rude", explicit=True)
    with h.recorded_events(monkeypatch) as seen:
        signals.send(
            db, blend, "shared_favorite", recording_key=f"t:{track.id}", track_id=track.id, participants=3
        )
    copies = {user_id: body for _, body, user_id in seen.hooks}
    assert copies[ana.id]["track_id"] == str(track.id)
    assert copies[kid.id]["track_id"] is None and copies[kid.id]["recording_key"] is None
    assert copies[kid.id]["participants"] == 3


def test_emit_refuses_what_is_not_declared(db: Session, duo: Any) -> None:
    blend, *_ = duo
    with pytest.raises(ValueError, match="declare"):
        events.emit(db, blend, "blend.refreshed", title="x")
    with pytest.raises(ValueError, match="unknown"):
        events.emit(db, blend, "blend.exploded")
    with pytest.raises(ValueError, match="realtime"):
        events.publish(db, blend, "blend.exploded")


def test_only_people_in_it_hear_of_it(db: Session, duo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    blend, ana, ben = duo
    cleo, dee = h.make_user(db, "cleo"), h.make_user(db, "dee")
    h.join(db, blend, cleo)
    h.join(db, blend, dee)
    h.guest(db, blend, "Gwen")
    h.leave(db, blend, cleo)
    h.deactivate(db, dee)
    with h.recorded_events(monkeypatch) as seen:
        signals.send(db, blend, "playlist_changed", snapshot_id=uuid.uuid4())
        signals.send(db, blend, "member_left", member_id=uuid.uuid4(), user_id=cleo.id, participants=3)
        signals.send(db, blend, "invited", invitation_id=uuid.uuid4(), user_id=cleo.id)
    assert [(set(to), name) for to, name, _ in seen.realtime] == [
        ({ana.id, ben.id}, "blend.playlist.updated"), ({ana.id, ben.id}, "blend.member.left"),
        ({cleo.id}, "blend.deleted"), ({cleo.id}, "blend.invitation.updated")]  # fmt: skip
    assert {user_id for *_, user_id in seen.hooks} == {ana.id, ben.id}


# --- votes ------------------------------------------------------------------------------------------------------------


def test_votes_are_announced_now_and_then(db: Session, duo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    blend, ana, _ = duo
    with h.recorded_events(monkeypatch) as seen:
        for _ in range(20):
            signals.send(db, blend, "feedback_changed", recording_key=KEY, actor_id=ana.id)
            db.commit()
    assert seen.of("blend.feedback.updated") == [
        {"blend_id": str(blend.id), "again_in_s": events.FEEDBACK_EVERY_S}
    ]
    assert seen.hooks == []  # a workflow never hears of one vote


def test_an_anonymous_vote_is_announced_with_the_next_batch(
    db: Session, duo: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    blend, *_ = duo
    with h.recorded_events(monkeypatch) as seen:
        signals.send(db, blend, "feedback_changed", recording_key=KEY, anonymous=True)
        db.rollback()  # it didn't happen after all
        assert tick.run(only="votes.held") == {"votes.held": 0}
        signals.send(db, blend, "feedback_changed", recording_key=KEY, anonymous=True)
        db.commit()
        assert seen.realtime == []
        assert tick.run(only="votes.held") == {"votes.held": 1}
        assert len(seen.of("blend.feedback.updated")) == 1
        assert tick.run(only="votes.held") == {"votes.held": 0}


# --- compatibility, jobs ----------------------------------------------------------------------------------------------


def test_a_score_reaches_a_threshold_once(db: Session, duo: Any) -> None:
    blend, *_ = duo
    with h.recorded_signals() as seen:
        for score in (None, 49, 60, 40, 80, 90):
            signals.send(db, blend, "compatibility_updated", score=score)
        db.commit()
    assert [(d.threshold, d.score) for d in seen.of("compatibility_reached")] == [(50, 60), (75, 80)]


def test_jobs_tell_those_they_are_about(db: Session, duo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.blend import jobs

    blend, ana, ben = duo
    with h.recorded_events(monkeypatch) as seen:
        jobs.create(db, "artwork", blend_id=blend.id, params={"who": "Ana"})
        jobs.create(db, "profile", user_id=ben.id)
        jobs.create(db, "member_cleanup", blend_id=blend.id, user_id=ben.id)
        db.commit()
    assert [(set(to), p["kind"]) for to, _, p in seen.realtime] == [
        ({ana.id, ben.id}, "artwork"),
        ({ben.id}, "profile"),
    ]
    for payload in seen.of("blend.job.updated"):
        assert set(payload) == {"blend_id", "job_id", "kind", "status", "step", "waiting_for", "percent"}
