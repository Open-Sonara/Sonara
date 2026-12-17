"""Sonara Blend (Phase 42): the periodic work (``blend.tick``, decisions §5.3, §7.7): refreshes that are due, what ends on a
date, Blends without an owner, and steps that fail alone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendExclusion,
    BlendFeedback,
    BlendGuest,
    BlendInvitation,
    BlendJob,
    BlendMember,
    BlendSuggestion,
)
from sonara.services.blend import config, jobs, service, tick
from tests import blend_helpers as h


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


def _weekly(db: Session, blend: Blend, **rules: Any) -> None:
    blend.refresh = config.dump(config.Refresh(**{"cadence": "weekly", "weekday": 0, "hour": 6, **rules}))
    db.commit()


def test_refreshes_that_are_due_the_longest_waiting_first(db: Session) -> None:
    ana = h.make_user(db, "ana")
    now = utcnow()
    blends = [h.make_blend(db, ana, name=f"B{n}") for n in range(4)]
    for n, blend in enumerate(blends):
        _weekly(db, blend)
        blend.next_refresh_at = now - timedelta(hours=n)
        blend.last_generated_at = now - timedelta(days=8)
    blends[0].next_refresh_at = now + timedelta(minutes=1)  # not yet
    paused = h.make_blend(db, ana, name="Paused")
    paused.status, paused.next_refresh_at = "paused", now - timedelta(days=1)
    db.commit()
    h.set_settings(db, refreshes_per_tick=2)
    assert tick.run(now=now, only="refresh") == {"refresh": 2}
    started = {j.blend_id for j in db.scalars(select(BlendJob))}
    assert started == {blends[3].id, blends[2].id}
    db.expire_all()
    assert all(b.next_refresh_at > now for b in blends[2:]) and blends[1].next_refresh_at < now
    assert {j.params["trigger"] for j in db.scalars(select(BlendJob))} == {"schedule"}
    assert tick.run(now=now, only="refresh") == {"refresh": 1}  # the rest with the next tick
    assert tick.run(now=now, only="refresh") == {"refresh": 0}


def test_a_refresh_says_what_it_is_for(db: Session) -> None:
    ana = h.make_user(db, "ana")
    blend = h.make_blend(db, ana)
    _weekly(db, blend, on_taste_change=True, on_new_music=False)
    blend.last_generated_at = utcnow() - timedelta(days=1)
    db.commit()
    service.mark_dirty(db, [blend.id], "new_music")
    service.mark_dirty(db, [blend.id], "taste")
    db.commit()
    assert tick.run(only="refresh") == {"refresh": 1}
    job = db.scalar(select(BlendJob))
    assert job is not None and job.params["trigger"] == "taste"


def test_the_regular_time_stays_when_the_clocks_change(db: Session) -> None:
    """6 o'clock in Berlin is 05:00 UTC in winter and 04:00 UTC in summer; two ticks around it start one refresh."""
    ana = h.make_user(db, "ana")
    blend = h.make_blend(db, ana, timezone="Europe/Berlin")
    _weekly(db, blend, weekday=0, hour=6)
    blend.last_generated_at = datetime(2027, 3, 20, tzinfo=UTC)
    blend.next_refresh_at = service.next_regular(blend, datetime(2027, 3, 22, 4, 30, tzinfo=UTC))
    assert blend.next_refresh_at == datetime(2027, 3, 22, 5, tzinfo=UTC)
    db.commit()
    assert tick.run(now=datetime(2027, 3, 22, 4, 59, tzinfo=UTC), only="refresh") == {"refresh": 0}
    assert tick.run(now=datetime(2027, 3, 22, 5, 1, tzinfo=UTC), only="refresh") == {"refresh": 1}
    db.refresh(blend)
    assert blend.next_refresh_at == datetime(2027, 3, 29, 4, tzinfo=UTC)  # summer time since the 28th
    assert tick.run(now=datetime(2027, 3, 22, 5, 16, tzinfo=UTC), only="refresh") == {"refresh": 0}


def test_blends_end_on_their_date_and_are_not_refreshed_once_more(db: Session) -> None:
    ana = h.make_user(db, "ana")
    now = utcnow()
    blend = h.make_blend(db, ana, type_="temporary", expires_at=now + timedelta(hours=1))
    _weekly(db, blend)
    blend.next_refresh_at = now
    db.commit()
    with h.recorded_signals() as seen:
        done = tick.run(now=now + timedelta(hours=2))
    assert done["blends.expire"] == 1 and done["refresh"] == 0
    assert seen.names == ["archived"] and seen.of("archived")[0].expired
    db.refresh(blend)
    assert blend.status == "expired"


def test_what_ends_by_itself(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    now = utcnow()
    blend = h.make_blend(db, ana, ben, timezone="Pacific/Auckland")
    gwen, gil = h.guest(db, blend, "Gwen"), h.guest(db, blend, "Gil", expires_in=timedelta(hours=-1))
    key = f"t:{h.song(db, 'One').id}"
    me = h.member(db, blend, ana)
    db.add(
        BlendFeedback(blend_id=blend.id, member_id=gil.id, recording_key=key, aspect="reaction", value="like")
    )
    invitations = [
        BlendInvitation(blend_id=blend.id, invited_user_id=person, role="participant", created_by_member_id=me.id,
                        token_hash=token, expires_at=now + when)
        for person, token, when in ((ben.id, None, -timedelta(hours=1)), (None, b"x" * 32, -timedelta(hours=1)),
                                    (None, b"y" * 32, timedelta(days=1)))
    ]  # fmt: skip
    db.add_all(invitations)
    db.add(
        BlendSuggestion(
            blend_id=blend.id, member_id=me.id, recording_key=key, closes_at=now - timedelta(hours=1)
        )
    )
    db.add(
        BlendSuggestion(
            blend_id=blend.id, member_id=me.id, recording_key=f"{key}x", closes_at=now + timedelta(days=2)
        )
    )
    today = datetime.now(UTC).astimezone(service.refresh._zone("Pacific/Auckland")).date()
    for n, until in enumerate((today - timedelta(days=1), today, None)):
        db.add(
            BlendExclusion(
                blend_id=blend.id, member_id=me.id, kind="recording", ref_key=f"{key}{n}", until=until
            )
        )
    db.commit()
    with h.recorded_signals() as seen:
        done = tick.run(now=now)
    assert {k: v for k, v in done.items() if v} == {
        "invitations.expire": 2, "guests.expire": 1, "suggestions.expire": 1, "exclusions.expire": 1}  # fmt: skip
    assert seen.names == ["invitation_closed", "member_left", "rejected"]
    closed = seen.of("invitation_closed")[0]
    assert (closed.user_id, closed.status) == (ben.id, "expired")
    assert seen.of("member_left")[0].participants == 3 and seen.of("rejected")[0].expired
    db.expire_all()
    assert [i.revoked_at is not None for i in invitations] == [True, True, False]
    assert (gwen.status, gil.status) == ("active", "left")
    assert (
        db.scalars(select(BlendGuest.member_id)).all() == [gwen.id]
        and not db.scalars(select(BlendFeedback)).all()
    )
    assert (
        len(db.scalars(select(BlendExclusion)).all()) == 2
    )  # "until today" holds all day, in the Blend's own zone
    assert set(blend.dirty_reasons) == {"leave", "feedback"}
    assert not any(tick.run(now=now).values())


def test_blends_without_an_owner(db: Session) -> None:
    """After a restore, or when an account went without its Blends being settled: the longest-serving administrator
    takes over, else a curator, else a participant, if their account may run Blends."""
    ana, ben, cleo, kid = (h.make_user(db, n) for n in ("ana", "ben", "cleo", "dee"))
    restricted = h.make_user(db, "kid", role="restricted")
    blend = h.make_blend(db, ana, ben, cleo)
    alone = h.make_blend(db, ana, restricted, name="Nobody left")
    h.join(db, blend, kid, role="curator")
    h.member(db, blend, ana)
    db.execute(update(BlendMember).where(BlendMember.user_id == ana.id).values(user_id=None))
    db.commit()
    blend_id, alone_id = blend.id, alone.id
    with h.recorded_signals() as seen:
        assert tick.run(only="blends.ownerless") == {"blends.ownerless": 2}
    db.expire_all()
    assert h.member(db, blend, kid).role == "owner" and db.get(Blend, alone_id) is None
    assert sorted(seen.names) == ["deleted", "member_left", "owner_changed"]
    roles = db.scalars(
        select(BlendMember.role).where(BlendMember.blend_id == blend_id, BlendMember.status == "left")
    )
    assert roles.all() == ["participant"]
    # someone who isn't the owner: their membership ends, the owner stays
    db.execute(update(BlendMember).where(BlendMember.user_id == ben.id).values(user_id=None))
    db.commit()
    with h.recorded_signals() as seen:
        assert tick.run(only="blends.ownerless") == {"blends.ownerless": 1}
    assert seen.names == ["member_left"] and seen.of("member_left")[0].user_id is None
    assert tick.run(only="blends.ownerless") == {"blends.ownerless": 0}


def test_a_step_that_fails_stops_nothing(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tick, "_steps", dict(tick._steps))
    ana = h.make_user(db, "ana")
    blend = h.make_blend(db, ana)
    blend_id = blend.id
    calls: list[str] = []

    @tick.step("test.broken", order=1)
    def _broken(session: Session, now: datetime) -> int:
        session.execute(update(Blend).values(name="Changed"))
        raise RuntimeError("no")

    @tick.step("test.daily", every=timedelta(days=1), order=2)
    def _daily(session: Session, now: datetime) -> int:
        calls.append("daily")
        if len(calls) == 1:
            raise RuntimeError("again, please")
        return 7

    assert tick.steps()[:2] == ["test.broken", "test.daily"]
    first, second, third = tick.run(), tick.run(), tick.run()
    assert first["test.broken"] == first["test.daily"] == -1 and first["refresh"] == 0
    assert second["test.daily"] == 7 and "test.daily" not in third  # once a day, after it worked
    db.expire_all()
    found = db.get(Blend, blend_id)
    assert found is not None and found.name == "Our Blend"
    h.set_settings(db, enabled=False)
    assert tick.run() == {"guests.expire": 0}  # guests were told when they're deleted; nothing else runs
    with pytest.raises(ValueError, match="name"):
        tick.register("", _daily)


def test_the_steps_and_the_task(db: Session) -> None:
    from sonara.worker import tasks_blend

    jobs.load_modules()
    assert [s for s in tick.steps() if not s.startswith("test.")][:4] == [
        "blends.expire", "blends.ownerless", "invitations.expire", "guests.expire"]  # fmt: skip
    assert tasks_blend.blend_tick.name == tick.TASK and tasks_blend.blend_job.name == jobs.TASK
