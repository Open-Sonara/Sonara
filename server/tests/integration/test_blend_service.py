"""Sonara Blend (Phase 42): Blends themselves: creating, changing, archiving, deleting, when a playlist is out of date
and what a generation leaves behind (decisions §5.1, §7.7)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import BlendFull, Conflict, Forbidden, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendConsent, BlendJob, BlendMember, BlendSnapshot, Notification, User
from sonara.services.blend import access, config, consent, jobs, service
from tests import blend_helpers as h

NOW = datetime(2027, 6, 1, 12, tzinfo=UTC)  # a Tuesday


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def trio(db: Session) -> tuple[Blend, User, User, User]:
    ana, ben, cleo = (h.make_user(db, name) for name in ("ana", "ben", "cleo"))
    return h.make_blend(db, ana, ben, cleo), ana, ben, cleo


def _change(db: Session, blend: Blend, user: User, **changes: Any) -> list[str]:
    _, granted = access.get_blend(db, user, blend.id, "configure", lock=True)
    out = service.update_settings(db, blend, changes, actor=user, granted=granted)
    db.commit()
    return out


# --- creating ---------------------------------------------------------------------------------------------------------


def test_creating_is_joining(db: Session) -> None:
    ana = h.make_user(db, "ana", tz="Pacific/Auckland")
    choices = consent.Choices(
        sharing=config.Sharing(history=False), anonymous=True, history_from=date(2027, 1, 1)
    )
    with h.recorded_signals() as seen:
        blend = service.create(db, ana, name="  Road \n trip ", type_="party", choices=choices,
                               settings={"mode": "comfort", "rules": {"length": {"value": 30}}}, now=NOW)  # fmt: skip
        db.commit()
    assert seen.names == ["created"]
    assert (blend.name, blend.type, blend.mode, blend.status) == ("Road trip", "party", "comfort", "active")
    assert blend.timezone == "Pacific/Auckland" and blend.dirty_reasons == ["created"]
    settings = config.load(blend)
    assert settings.rules.length.value == 30  # the rest comes from the type
    assert settings.rules.order == config.defaults("party", config.settings(db)).rules.order
    me = h.member(db, blend, ana)
    assert (me.role, me.sharing["history"], me.anonymous, me.history_from) == (
        "owner",
        False,
        True,
        date(2027, 1, 1),
    )
    (record,) = consent.mine(db, ana.id)
    assert (
        record.sharing["anonymous"] is True
        and record.blend_name == "Road trip"
        and record.withdrawn_at is None
    )
    assert blend.next_refresh_at is None or blend.next_refresh_at > NOW
    assert jobs.active_generation(db, blend.id) is None  # nothing to blend yet


def test_what_creating_refuses(db: Session) -> None:
    ana = h.make_user(db, "ana")

    def create(**changes: Any) -> Blend:
        given = {"name": "X", "type_": "group", "choices": consent.Choices(), **changes}
        return service.create(db, ana, now=NOW, **given)

    for changes, field in (
        ({"name": " \n "}, "name"),
        ({"type_": "banquet"}, "type"),
        ({"timezone": "Mars/Base"}, "timezone"),
        ({"type_": "temporary"}, "expires_at"),
        ({"type_": "temporary", "expires_at": NOW - timedelta(days=1)}, "expires_at"),
    ):
        with pytest.raises(ValidationFailed) as refused:
            create(**changes)
        assert field in refused.value.details["fields"], changes
    h.set_settings(db, max_blends_per_person=2)
    create()
    second = create()
    with pytest.raises(Conflict):
        create()
    service.archive(db, second, actor=ana)  # only open ones count
    third = create()
    with pytest.raises(Conflict):
        service.restore(db, second, actor=ana)
    assert third.id != second.id


# --- listing ----------------------------------------------------------------------------------------------------------


def test_lists_and_search_hold_only_ones_own(db: Session, trio: Any) -> None:
    blend, ana, ben, cleo = trio
    other = h.make_blend(db, ben, name="50% off_beat")
    old = h.make_blend(db, ben, cleo, name="Old one")
    service.archive(db, old, actor=ben)
    db.commit()
    assert [b.id for b in service.list_for(db, ana)] == [blend.id]
    assert [b.id for b in service.list_for(db, ben)] == [other.id, blend.id]
    assert [b.id for b in service.list_for(db, ben, status="archived")] == [old.id]
    assert [b.id for b in service.list_for(db, ben, status="all", limit=2)] == [old.id, other.id]
    assert [b.id for b in service.list_for(db, ben, before=(other.created_at, other.id))] == [blend.id]
    assert service.search(db, ana, "o") == [blend]
    assert service.search(db, ben, "0% OFF_") == [other] and service.search(db, ben, "%%") == []
    assert service.search(db, cleo, "o") == [blend, old] and service.search(db, cleo, "  ") == []
    h.deactivate(db, cleo)
    assert service.list_for(db, cleo, status="all") == []


def test_counts(db: Session, trio: Any) -> None:
    blend, _, _, cleo = trio
    dee = h.make_user(db, "dee")
    h.join(db, blend, dee, role="viewer")
    h.guest(db, blend, "Gwen")
    h.guest(db, blend, "Late", expires_in=timedelta(seconds=-5))
    empty = h.make_blend(db, dee, name="Empty")
    h.deactivate(db, cleo)
    assert service.participant_counts(db, [blend.id, empty.id]) == {
        blend.id: {"participants": 3, "guests": 1, "viewers": 1},
        empty.id: {"participants": 1, "guests": 0, "viewers": 0},
    }


def test_room(db: Session) -> None:
    ana, ben, cleo = (h.make_user(db, name) for name in ("ana", "ben", "cleo"))
    duo = h.make_blend(db, ana, type_="duo")
    service.check_room(db, duo, "participant")
    h.join(db, duo, ben)
    with pytest.raises(BlendFull):
        service.check_room(db, duo, "participant")
    service.check_room(db, duo, "viewer")  # someone may listen along
    h.set_settings(db, max_participants=3, guests_per_blend=1)
    group = h.make_blend(db, ana, ben)
    h.guest(db, group)
    with pytest.raises(BlendFull):
        service.check_room(db, group, "viewer")
    h.set_settings(db, max_participants=10)
    with pytest.raises(BlendFull):
        service.check_room(db, group, "guest")
    service.check_room(db, group, "participant")
    h.join(db, group, cleo)
    with pytest.raises(ValidationFailed) as refused:  # too many for a Duo now
        _change(db, group, ana, type="duo")
    assert "type" in refused.value.details["fields"]


# --- changing ---------------------------------------------------------------------------------------------------------


def test_changing_settings(db: Session, trio: Any) -> None:
    blend, ana, ben, _ = trio
    h.member(db, blend, ben).role = "administrator"
    db.commit()
    with h.recorded_signals() as seen:
        assert _change(db, blend, ben, name="New name", description=" d ") == ["name", "description"]
        assert (blend.version, blend.dirty_reasons) == (2, [])
        assert _change(db, blend, ben, name="New name") == []  # nothing changed: nothing told
        assert blend.version == 2
        assert set(_change(db, blend, ben, mode="comfort", rules={"length": {"value": 25}})) == {
            "mode",
            "rules",
        }
        assert config.load(blend).rules.length.value == 25 and blend.dirty_reasons == ["rules"]
    assert [(d.actor_id, d.fields) for d in seen.of("updated")] == [
        (ben.id, ("name", "description")), (ben.id, ("mode", "rules"))]  # fmt: skip
    with pytest.raises(Forbidden):
        _change(db, blend, ben, permissions={"participant": {"generate": True}})
    assert _change(db, blend, ana, permissions={"participant": {"generate": True}}) == ["permissions"]
    _, granted = access.get_blend(db, ana, blend.id, "configure", lock=True)
    with pytest.raises(Conflict) as conflict:
        service.update_settings(db, blend, {"name": "Y"}, actor=ana, granted=granted, expected_version=1)
    assert conflict.value.details == {"current_version": blend.version}
    for bad in (
        {"color": 1},
        {"rules": {"magic": True}},
        {"mode": "wild"},
        {"rules": {"length": {"value": 0}}},
    ):
        with pytest.raises(ValidationFailed):
            _change(db, blend, ana, **bad)


def test_asking_for_more_needs_everyones_yes_again(db: Session, trio: Any) -> None:
    blend, ana, ben, _ = trio
    before = dict(h.member(db, blend, ben).sharing)
    _change(db, blend, ana, sharing_request={"statistics": False})  # asking for less
    assert blend.consent_version == 1 and not consent.outdated(blend, h.member(db, blend, ben))
    _change(db, blend, ana, sharing_request={"statistics": True, "modules": True})
    assert blend.consent_version == 2 and consent.outdated(blend, h.member(db, blend, ben))
    assert h.member(db, blend, ben).sharing == before  # nothing is shared that they didn't agree to
    consent.record(db, blend, h.member(db, blend, ben), consent.current(h.member(db, blend, ben)))
    assert not consent.outdated(blend, h.member(db, blend, ben))


def test_pausing_keeps_the_playlist_and_stops_automatic_refreshes(db: Session, trio: Any) -> None:
    blend, ana, *_ = trio
    _change(db, blend, ana, refresh={"cadence": "daily"})
    assert blend.next_refresh_at is not None
    assert _change(db, blend, ana, paused=True) == ["paused"]
    assert blend.status == "paused" and blend.next_refresh_at is None
    service.mark_dirty(db, [blend.id], "taste")
    assert blend.next_refresh_at is None and blend.dirty_reasons == ["taste"]
    assert _change(db, blend, ana, paused=False) == ["paused"]
    assert blend.status == "active" and blend.next_refresh_at is not None


def test_changing_my_choices(db: Session, trio: Any) -> None:
    blend, _, ben, _ = trio
    _generated(db, blend)
    with h.recorded_signals() as seen:
        consent.change(db, blend, h.member(db, blend, ben),
                       consent.Choices(sharing=config.Sharing(history=False, modules=True)))  # fmt: skip
        db.commit()
    (data,) = seen.of("consent_changed")
    assert (data.lowered, data.raised, data.member_id) == (
        ("history",),
        ("modules",),
        h.member(db, blend, ben).id,
    )
    assert blend.dirty_reasons == ["rules"]  # nobody can tell that a person changed something
    records = consent.mine(db, ben.id, blend.id)
    assert [r.withdrawn_at is None for r in records] == [True, False]


# --- archive, end, restore, delete ------------------------------------------------------------------------------------


def test_archive_and_restore(db: Session, trio: Any) -> None:
    blend, ana, *_ = trio
    job = jobs.request_refresh(db, blend, "manual", actor=ana)
    assert job is not None
    with h.recorded_signals() as seen:
        service.archive(db, blend, actor=ana)
        service.archive(db, blend, actor=ana)  # twice is once
        db.commit()
        assert (blend.status, blend.next_refresh_at, job.status) == ("archived", None, "cancelled")
        service.mark_dirty(db, [blend.id], "taste")
        assert jobs.active_generation(db, blend.id) is None
        service.restore(db, blend, actor=ana)
        db.commit()
    assert seen.names == ["archived", "restored"] and blend.status == "active" and blend.archived_at is None


def test_an_ended_blend_needs_a_new_end(db: Session) -> None:
    ana = h.make_user(db, "ana")
    blend = h.make_blend(db, ana, type_="temporary", expires_at=NOW + timedelta(days=2), now=NOW)
    service.expire(db, blend, now=NOW + timedelta(days=3))
    assert blend.status == "expired"
    later = NOW + timedelta(days=4)
    for end in (None, NOW + timedelta(days=3)):
        with pytest.raises(ValidationFailed):
            service.restore(db, blend, actor=ana, expires_at=end, now=later)
    service.restore(db, blend, actor=ana, expires_at=NOW + timedelta(days=9), now=later)
    assert blend.status == "active" and blend.expires_at == NOW + timedelta(days=9)
    plain = h.make_blend(db, ana, expires_at=NOW + timedelta(days=2), now=NOW)
    service.expire(db, plain, now=later)
    service.restore(db, plain, actor=ana, now=later)
    assert plain.expires_at is None  # it doesn't end anymore


def test_deleting_takes_everything_but_peoples_own_record(db: Session, trio: Any) -> None:
    blend, ana, ben, cleo = trio
    blend_id = blend.id
    h.snapshot(db, blend, [h.entry(h.song(db, "One"))], at=utcnow() - timedelta(days=1))
    jobs.request_refresh(db, blend, "manual", actor=ana)
    for person, data in ((ben, {"blend_id": str(blend_id)}), (ben, {"blend_id": "other"})):
        db.add(Notification(user_id=person.id, category="blend", title="T", body="B", data=data))
    db.commit()
    with h.recorded_signals() as seen:
        service.delete(db, blend, actor=ana)
        db.commit()
    assert set(seen.of("deleted")[0].user_ids) == {ana.id, ben.id, cleo.id}
    for model in (Blend, BlendMember, BlendSnapshot, BlendJob):
        assert db.scalar(select(func.count()).select_from(model)) == 0, model
    records = db.scalars(select(BlendConsent)).all()
    assert len(records) == 3 and all(r.withdrawn_at is not None and r.blend_name for r in records)
    assert [n.data["blend_id"] for n in db.scalars(select(Notification))] == ["other"]


# --- out of date ------------------------------------------------------------------------------------------------------


def _generated(db: Session, blend: Blend, at: datetime | None = None) -> BlendSnapshot:
    snapshot = h.snapshot(db, blend, [], current=False, at=at)
    service.record_generated(db, blend, snapshot, now=at)
    db.commit()
    return snapshot


def test_what_makes_a_playlist_out_of_date(db: Session, trio: Any) -> None:
    blend, *_ = trio
    blend.refresh = config.dump(config.Refresh(cadence="weekly", weekday=0, hour=6, on_taste_change=True, on_join=True,
                                               on_new_music=False))  # fmt: skip
    _generated(db, blend, NOW)
    regular = datetime(2027, 6, 7, 6, tzinfo=UTC)
    assert blend.next_refresh_at == regular and blend.dirty_since is None
    later = NOW + timedelta(hours=1)
    assert service.mark_dirty(db, [blend.id], "new_music", now=later) == 1
    assert (blend.next_refresh_at, blend.dirty_reasons, blend.dirty_since) == (regular, ["new_music"], later)
    h.set_settings(db, min_interval_hours=6)
    hours = 6
    service.mark_dirty(db, [blend.id], "taste", now=later + timedelta(minutes=5))
    assert blend.next_refresh_at == NOW + timedelta(hours=hours)  # sooner, but not too often
    assert blend.dirty_reasons == ["new_music", "taste"] and blend.dirty_since == later
    assert jobs.active_generation(db, blend.id) is None  # the tick spreads them
    # a join long after the last playlist refreshes at once
    service.mark_dirty(db, [blend.id], "join", now=NOW + timedelta(hours=hours, minutes=1))
    job = jobs.active_generation(db, blend.id)
    assert job is not None and job.params["trigger"] == "join" and job.origin == "system"
    with pytest.raises(ValueError, match="trigger"):
        service.mark_dirty(db, [blend.id], "boredom")
    assert service.mark_dirty(db, [], "taste") == 0


def test_manual_blends_wait_for_someone(db: Session, trio: Any) -> None:
    blend, *_ = trio
    blend.refresh = config.dump(
        config.Refresh(cadence="manual", on_join=False, on_leave=False, on_taste_change=False)
    )
    _generated(db, blend, NOW)
    for reason in ("rules", "join", "taste", "leave"):
        service.mark_dirty(db, [blend.id], reason, now=NOW + timedelta(days=3))
    assert blend.next_refresh_at is None and jobs.active_generation(db, blend.id) is None
    assert blend.dirty_reasons == ["rules", "join", "taste", "leave"]


def test_a_finished_generation_becomes_the_playlist(db: Session, trio: Any) -> None:
    blend, *_ = trio
    blend.last_error = {"code": "no_tracks"}
    first = _generated(db, blend, NOW)
    second = h.snapshot(db, blend, [], current=False, trigger="join", at=NOW)
    second.warnings = [{"code": "few_shared_interests", "message": "…"}]
    with h.recorded_signals() as seen:
        service.record_generated(db, blend, second, tracks=12, new_tracks=3, now=NOW + timedelta(days=1))
        db.commit()
    assert seen.names == ["snapshot_created", "generated"]
    data = seen.of("generated")[0]
    assert (data.trigger, data.tracks, data.new_tracks, data.warnings) == (
        "join",
        12,
        3,
        ("few_shared_interests",),
    )
    db.refresh(first)
    assert first.current_to == second.current_from == NOW + timedelta(days=1) and second.current_to is None
    assert blend.current_snapshot_id == second.id and blend.last_error is None


def test_a_failed_generation_leaves_the_playlist(db: Session, trio: Any) -> None:
    blend, *_ = trio
    first = _generated(db, blend, NOW)
    with h.recorded_signals() as seen:
        service.record_failure(db, blend, "internal_error", "KeyError: 'ana'")
        assert "ana" not in str(blend.last_error) and blend.last_error["hint"]
        service.record_failure(db, blend, "internal_error", "again")
        service.record_failure(db, blend, "no_tracks", "No track fits.")
    assert [(d.code, d.first) for d in seen.of("generation_failed")] == [
        ("internal_error", True), ("internal_error", False), ("no_tracks", True)]  # fmt: skip
    assert blend.current_snapshot_id == first.id and blend.last_error["message"] == "No track fits."
    _generated(db, blend)
    with h.recorded_signals() as seen:  # after a success the same cause is news again
        service.record_failure(db, blend, "no_tracks", "No track fits.")
    assert seen.of("generation_failed")[0].first


# --- the server's administrator ---------------------------------------------------------------------------------------


def test_the_administration_list_shows_only_that_a_blend_exists(db: Session, trio: Any) -> None:
    blend, ana, *_ = trio
    _generated(db, blend)
    second = h.make_blend(db, ana, name="Second")
    rows = service.administration(db)
    assert [(r.id, r.owner, r.participants, r.snapshots) for r in rows] == [
        (second.id, "Ana", 1, 0), (blend.id, "Ana", 3, 1)]  # fmt: skip
    assert [r.id for r in service.administration(db, before=(second.created_at, second.id))] == [blend.id]
    assert set(service.AdminBlend.__dataclass_fields__) == {
        "id", "name", "owner", "status", "participants", "snapshots", "created_at", "last_generated_at"}  # fmt: skip


def test_covers_come_from_the_first_tracks_one_may_see(db: Session) -> None:
    ana = h.make_user(db, "ana")
    blend = h.make_blend(db, ana)
    assert service.cover_artwork_ids(db, [blend]) == {}
    h.snapshot(db, blend, [h.entry(h.song(db, "No cover", album="A"))])
    assert service.cover_artwork_ids(db, [blend]) == {}
