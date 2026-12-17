"""Sonara Blend in Sonara Flow (Phase 42, builder BA; decisions §12.1, §12.2, spec §57.29): what a workflow knows about a Blend
and its tracks (as its owner, in counts), the eleven actions with the owner's role checked when they run, asking too
often, jobs a step waits for, no loops, nothing about people in a run's record, and the spec's example from the event to
the notification. Voting, curation, generation and acquisition are other builders' and stood in for here
(``blend_automation_helpers``)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    AuditLog,
    Blend,
    BlendCollection,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendJob,
    BlendLedgerEntry,
    BlendRecap,
    BlendSnapshot,
    CollectionRequirement,
    FlowExecution,
    FlowStep,
    QualityJob,
    RecordingQualityStatus,
    User,
)
from sonara.services.blend import acquire, config, flow, jobs, registry, service, signals, snapshots
from sonara.services.blend.taste import compatibility
from sonara.services.flow import engine, fields, portable
from sonara.services.flow.context import TriggerMapping
from sonara.services.flow.entities import Entities
from sonara.services.flow.nodes.actions_blend import ACTIONS
from sonara.services.quality import decoding
from tests import blend_automation_helpers as a
from tests import blend_helpers as h
from tests import blend_voting_helpers as v
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.flow_action_helpers import action_graph, dry_run, one_action
from tests.integration.flow_helpers import create, drain, execution, graph, node, steps
from tests.timemachine_helpers import make_external

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"


@pytest.fixture
def group(db: Session, client: TestClient, app: Any) -> dict[str, Any]:
    """Ana (owner), Ben, Cleo (anonymous), Dora (her account hides explicit music) and Eve (a viewer), signed in."""
    admin = complete_setup(client)
    people: dict[str, User] = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "eve")}
    people["dora"] = h.make_user(db, "dora", hide_explicit=True)
    blend = h.make_blend(db, people["ana"], people["ben"], name="Road trip")
    h.join(db, blend, people["cleo"], anonymous=True)
    h.join(db, blend, people["dora"])
    h.join(db, blend, people["eve"], role="viewer")
    h.set_settings(db, manual_cooldown_minutes=0)
    api = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {"blend": blend, "api": api, "admin": admin, **people}


def _jobs() -> Select[tuple[BlendJob]]:
    """The jobs a workflow can start. Taste profiles and compatibility are built for whoever joins, whatever runs."""
    return select(BlendJob).where(BlendJob.kind.not_in(("profile", "compatibility")))


def act(
    group: dict[str, Any], who: str, dispatched: list[Any], which: str, /, **config_: Any
) -> dict[str, Any]:
    """Run one action as a manual workflow of ``who``."""
    if which != "request_acquisition":
        config_.setdefault("blend_id", str(group["blend"].id))
    return one_action(group["api"][who], dispatched, f"action.blend.{which}", **config_)


def done(*args: Any, **config_: Any) -> dict[str, Any]:
    step = act(*args, **config_)
    assert step["state"] == "completed", step
    return step["output"]  # type: ignore[no-any-return]


def failed(*args: Any, **config_: Any) -> str:
    step = act(*args, **config_)
    assert step["state"] == "failed", step
    return str(step["error"]["code"])


def wake(dispatched: list[Any]) -> None:
    """The time every waiting step waits for has come."""
    with session_scope() as db:
        db.execute(update(FlowStep).where(FlowStep.state == "waiting", FlowStep.wake_at.isnot(None))
                   .values(wake_at=utcnow() - timedelta(seconds=1)))  # fmt: skip
    engine.wake_due()
    drain(dispatched)


def send(db: Session, blend: Blend, name: str, **data: Any) -> None:
    signals.send(db, blend, name, **data)
    db.commit()


def runs(db: Session, workflow: dict[str, Any]) -> list[FlowExecution]:
    db.expire_all()
    return list(
        db.scalars(
            select(FlowExecution)
            .where(FlowExecution.workflow_id == uuid.UUID(workflow["id"]))
            .order_by(FlowExecution.created_at)
        )
    )


def playlist(db: Session, blend: Blend) -> list[str]:
    db.expire_all()
    return list(db.scalars(
        select(BlendEntry.title)
        .where(BlendEntry.snapshot_id == db.get(Blend, blend.id).current_snapshot_id, BlendEntry.removed_at.is_(None))
        .order_by(BlendEntry.position)
    ))  # fmt: skip


# --- what a workflow knows --------------------------------------------------------------------------------------------


def test_a_blend_as_its_people_see_it(
    db: Session, group: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend = group["blend"]
    h.snapshot(db, blend, [h.entry(h.song(db, "One")), h.entry(h.song(db, "Two"))])
    seen = []
    monkeypatch.setattr(compatibility, "latest", lambda db, blend, viewer: seen.append(viewer.username) or
                        compatibility.Latest(compatibility.Score(None, None, 62.0, utcnow().date())))  # fmt: skip
    found = Entities(db, group["ben"]).get("blend", blend.id)
    assert found is not None
    assert (found["name"], found["type"], found["role"], found["open"]) == (
        "Road trip",
        "group",
        "participant",
        True,
    )
    assert (found["participants"], found["viewers"], found["guests"], found["tracks"]) == (4, 1, 0, 2)
    assert (
        found["outdated"] is False and found["days_left"] is None and not seen
    )  # the score is only asked for when read
    assert found["compatibility"] == 62.0 and seen == ["ben"]
    service.mark_dirty(db, [blend.id], "rules")
    blend.expires_at = utcnow() + timedelta(days=2, hours=1)
    db.commit()
    found = Entities(db, group["ana"]).get("blend", blend.id)
    assert (
        found is not None
        and found["outdated"] is True
        and found["days_left"] == 3
        and found["role"] == "owner"
    )


def test_nobody_else_sees_a_blend(db: Session, group: dict[str, Any]) -> None:
    blend, track = group["blend"], h.song(db, "One")
    row = a.discovery(db, blend, track)
    data = {"blend_id": str(blend.id), "recording_key": row.recording_key}
    admin = db.scalar(select(User).where(User.username == "admin"))
    stranger = h.make_user(db, "zed")
    h.leave(db, blend, group["ben"])
    for viewer in (None, admin, stranger, group["ben"]):  # None: a system workflow
        entities = Entities(db, viewer)
        assert entities.get("blend", blend.id) is None
        assert entities.get("blend_track", row.id) is None and entities.named_by("blend_track", data) is None
    assert Entities(db, group["cleo"]).get("blend_track", row.id) is not None
    h.set_settings(db, enabled=False)
    config.invalidate()
    assert Entities(db, group["ana"]).get("blend", blend.id) is None
    assert Entities(db, group["ana"]).get("blend_track", row.id) is None


def test_a_track_in_counts_only(db: Session, group: dict[str, Any]) -> None:
    blend, track = group["blend"], h.song(db, "One", artist="Ida")
    row = a.discovery(db, blend, track)
    for who, value in (("ana", "like"), ("ben", "love"), ("cleo", "like")):
        a.vote(db, blend, group[who], track, value)
    found = Entities(db, group["ana"]).get("blend_track", row.id)
    assert found is not None and found["likes"] == 2  # Cleo takes part without a name: from the next tick on
    v.run_tick(db)
    found = Entities(db, group["ana"]).get("blend_track", row.id)
    assert found is not None
    assert (found["title"], found["artist"], found["track_id"]) == ("One", "Ida", str(track.id))
    assert (found["participants"], found["likes"], found["dislikes"], found["all_liked"]) == (4, 3, 0, False)
    assert (found["state"], found["available"], found["discovery_status"]) == ("none", True, "new")
    assert found["in_playlist"] is False and found["suggestion_id"] is None
    a.vote(db, blend, group["dora"], track, "like")
    found = Entities(db, group["ana"]).get("blend_track", row.id)
    assert found is not None and found["all_liked"] is True
    everything = json.dumps(found)  # whoever opens a run sees at most this
    for who in ("ana", "ben", "cleo", "dora", "eve"):
        assert str(group[who].id) not in everything and group[who].display_name not in everything
        assert str(h.member(db, blend, group[who]).id) not in everything


def test_a_track_someone_may_not_see_is_nothing(db: Session, group: dict[str, Any]) -> None:
    blend, rude = group["blend"], h.song(db, "Rude", explicit=True)
    row = a.discovery(db, blend, rude)
    data = {"blend_id": str(blend.id), "recording_key": row.recording_key}
    assert Entities(db, group["ana"]).named_by("blend_track", data) is not None
    hidden = Entities(db, group["dora"])
    assert hidden.get("blend_track", row.id) is None and hidden.named_by("blend_track", data) is None


def test_the_trigger_names_the_track_by_discovery_suggestion_or_recording(
    db: Session, group: dict[str, Any]
) -> None:
    blend, ana = group["blend"], group["ana"]
    one, two, three = (h.song(db, t) for t in ("One", "Two", "Three"))
    found = a.discovery(db, blend, one)
    asked = a.suggestion(db, blend, h.member(db, blend, group["ben"]), two)
    h.snapshot(db, blend, [h.entry(three)])

    def titles(**data: Any) -> Any:
        mapping = TriggerMapping({"blend_id": str(blend.id), **data}, Entities(db, ana))
        track = mapping.get("blend_track")
        assert mapping.get("blend")["name"] == "Road trip"
        assert "blend" in set(mapping.keys())
        assert ("blend_track" in set(mapping.keys())) is (track is not None)
        return track and track["title"]

    assert titles(discovery_id=str(found.id), recording_key=found.recording_key) == "One"
    assert titles(suggestion_id=str(asked.id), recording_key=asked.recording_key) == "Two"
    assert titles(recording_key=f"t:{three.id}") == "Three"
    assert titles() is None
    other = h.make_blend(db, group["ben"], name="Other")
    assert TriggerMapping({"blend_id": str(other.id), "recording_key": f"t:{three.id}"},
                          Entities(db, ana)).get("blend_track") is None  # fmt: skip


def test_a_discovery_from_outside_until_it_arrives(db: Session, group: dict[str, Any]) -> None:
    blend, outside = group["blend"], make_external(db, "Far", ["Ida"])
    row = a.discovery(db, blend, outside)
    found = Entities(db, group["ana"]).get("blend_track", row.id)
    assert found is not None
    assert (found["available"], found["track_id"], found["title"]) == (False, None, "Far")
    assert found["external_recording_id"] == str(outside.id) and found["quality_compliance"] is None
    arrived = h.song(db, "Far", artist="Ida")
    row.resolved_track_id = arrived.id
    db.add(RecordingQualityStatus(track_id=arrived.id, compliance="preferred", dirty=False))
    db.commit()
    found = Entities(db, group["ana"]).get("blend_track", row.id)
    assert found is not None
    assert (found["available"], found["track_id"]) == (True, str(arrived.id))
    assert found["recording_key"] == row.recording_key  # votes stay with it
    assert found["quality_compliance"] == "preferred"
    arrived.explicit = True  # known only now: gone for whoever may not see it
    db.commit()
    assert Entities(db, group["dora"]).get("blend_track", row.id) is None


def test_the_catalogue(group: dict[str, Any], db: Session) -> None:
    body = group["api"]["ana"].get(f"{FLOW}/nodes").json()
    nodes = {n["type"]: n for n in body["nodes"]}
    ours = {t: n for t, n in nodes.items() if t.startswith("action.blend.")}
    assert set(ours) == {cls.type for cls in ACTIONS} and len(ours) == 11
    for spec in ours.values():
        assert (spec["group"], spec["scopes"], spec["permission"]) == ("Blend", ["personal"], "blend.use")
        assert spec["dry_run"] == "simulated" and spec["available"] is True
    liked = {p["path"] for p in nodes["trigger.blend.discovery_liked"]["produces"]}
    assert {"blend.name", "blend.participants", "blend_track.all_liked", "blend_track.available"} <= liked
    assert "blend_track.title" in {p["path"] for p in nodes["trigger.blend.shared_favorite"]["produces"]}
    assert "blend_track.title" not in {p["path"] for p in nodes["trigger.blend.refreshed"]["produces"]}
    shown = {f["id"]: f for f in body["fields"] if f["group"] == "Blend"}
    assert shown["blend_track.all_liked"]["subject"] == "blend_track" and shown["blend.mode"]["options"]
    assert {o["value"] for o in shown["blend.mode"]["options"]} == set(registry.MODES)
    assert len(shown) == len([f for f in fields.catalogue() if f["group"] == "Blend"]) == 19


def test_a_blend_is_never_exported(group: dict[str, Any], dispatched: list[Any]) -> None:
    api = group["api"]["ana"]
    wf = create(api, action_graph("action.blend.generate", blend_id=str(group["blend"].id)), enable=False)
    r = api.get(f"{FLOW}/workflows/{wf['id']}/export")
    assert r.status_code == 200 and str(group["blend"].id) not in r.text
    assert "blend" in portable.STORED_FIELDS


# --- who may do what ------------------------------------------------------------------------------------------------


def test_system_workflows_cant_use_blends(group: dict[str, Any]) -> None:
    admin: ApiClient = group["admin"]
    r = admin.post(f"{FLOW}/workflows", json={"name": "Everyone's Blends", "scope": "system", "graph": action_graph(
        "action.blend.archive", blend_id=str(group["blend"].id))})  # fmt: skip
    assert r.status_code == 201, r.text
    published = admin.post(f"{FLOW}/workflows/{r.json()['id']}/publish")
    assert published.status_code == 422 and "can't be used in a system workflow" in published.text


def test_a_workflow_cant_do_more_than_its_owners_role(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend = group["blend"]
    track, row = h.song(db, "One"), a.discovery(db, blend, make_external(db, "Far", ["Ida"]))
    h.snapshot(db, blend, [h.entry(track)])
    monkeypatch.setattr(
        acquire, "request", lambda *args: pytest.fail("asked although the role doesn't allow it")
    )
    needs_role = {
        "generate": {}, "refresh": {}, "add_track": {"recording": str(track.id)},
        "remove_track": {"recording": str(track.id)}, "create_snapshot": {}, "archive": {},
        "update_settings": {"familiarity": 10},
    }  # fmt: skip
    for which, config_ in needs_role.items():
        assert failed(group, "ben", dispatched, which, **config_) == "forbidden", which
    for which, config_ in {
        "notify": {"message": "Hi"},
        "request_acquisition": {"discovery_id": str(row.id)},
    }.items():
        assert failed(group, "eve", dispatched, which, **config_) == "forbidden", which
    # the same answers for a Blend that isn't there and one they aren't in
    other = h.make_blend(db, group["ana"], name="Secret")
    for which, config_ in {**needs_role, "recap": {}, "notify": {"message": "Hi"}}.items():
        for blend_id in (str(other.id), str(uuid.uuid4())):
            step = act(group, "ben", dispatched, which, **{**config_, "blend_id": blend_id})
            assert step["error"]["code"] == "not_found", which
            assert "Secret" not in json.dumps(step["execution"])
    db.expire_all()
    assert db.get(Blend, blend.id).status == "active" and playlist(db, blend) == ["One"]
    assert not db.scalars(_jobs()).all() and not a.told(db, group["ana"])


def test_the_role_counts_when_the_step_runs(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Published as a curator, run as a participant, then as someone who isn't there anymore."""
    blend, ben = group["blend"], group["ben"]
    h.member(db, blend, ben).role = "curator"
    db.commit()
    a.generates(monkeypatch, h.song(db, "One"))
    wf = create(group["api"]["ben"], graph([node("start", "trigger.blend.member_joined"),
                                            node("act", "action.blend.generate")], [("start", "act")]))  # fmt: skip

    def after(change: Any) -> dict[str, Any]:
        change()
        db.commit()
        send(db, blend, "member_joined", member_id=h.member(db, blend, group["ana"]).id, participants=4)
        drain(dispatched)
        return steps(execution(group["api"]["ben"], str(runs(db, wf)[-1].id)))["act"]

    assert after(lambda: None)["state"] == "completed"
    h.run_jobs_inline(dispatched)
    assert (
        after(lambda: setattr(h.member(db, blend, ben), "role", "participant"))["error"]["code"]
        == "forbidden"
    )
    ben.roles = []
    db.commit()
    count = len(runs(db, wf))
    send(db, blend, "member_joined", member_id=h.member(db, blend, group["ana"]).id, participants=4)
    drain(dispatched)
    assert [r.state for r in runs(db, wf)[count:]] in (
        [],
        ["failed"],
    )  # no permission: nothing runs to the end


def test_blend_off_and_archived(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    blend = group["blend"]
    service.archive(db, blend, actor=group["ana"])
    db.commit()
    assert failed(group, "ana", dispatched, "generate") == "blend_archived"
    assert failed(group, "ana", dispatched, "update_settings", familiarity=10) == "blend_archived"
    assert done(group, "ana", dispatched, "archive")["status"] == "already"
    h.set_settings(db, enabled=False)
    config.invalidate()
    assert failed(group, "ana", dispatched, "archive") == "blends_disabled"


# --- the playlist ---------------------------------------------------------------------------------------------------


def test_generating_and_waiting_for_it(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend = group["blend"]
    made = a.generates(monkeypatch, h.song(db, "One"))
    out = done(group, "ana", dispatched, "generate")
    assert out["status"] == "queued" and not made
    job = db.get(BlendJob, uuid.UUID(out["job_id"]))
    assert job is not None and (job.origin, job.params["trigger"], job.requested_by_id) == (
        "flow", "flow", group["ana"].id)  # fmt: skip
    again = act(group, "ana", dispatched, "generate", wait=True)
    assert again["state"] == "waiting"
    h.run_jobs_inline(dispatched)  # (a first playlist asks for discoveries too)
    db.refresh(job)
    assert job.status == "completed"
    wake(dispatched)
    ex = execution(group["api"]["ana"], again["execution"]["id"])
    out = steps(ex)["act"]["output"]
    assert out == {"status": "completed", "job_id": str(job.id), "snapshot_id": str(made[0])}
    assert playlist(db, blend) == ["One"]


def test_refresh_only_when_out_of_date(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend = group["blend"]
    a.generates(monkeypatch, h.song(db, "One"))
    shot = h.snapshot(db, blend, [h.entry(h.song(db, "Old"))])
    assert done(group, "ana", dispatched, "refresh") == {"status": "up_to_date", "job_id": None,
                                                         "snapshot_id": str(shot.id)}  # fmt: skip
    service.mark_dirty(db, [blend.id], "new_music")
    db.commit()
    assert done(group, "ana", dispatched, "refresh")["status"] == "queued"


def test_asking_too_soon_waits(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend = group["blend"]
    a.generates(monkeypatch, h.song(db, "One"))
    h.set_settings(db, manual_cooldown_minutes=10)
    h.snapshot(db, blend, [h.entry(h.song(db, "Old"))])
    step = act(group, "ana", dispatched, "generate")
    assert step["state"] == "waiting"
    assert db.scalars(_jobs()).all() == []
    db.execute(update(Blend).values(last_generated_at=utcnow() - timedelta(minutes=11)))
    db.commit()
    wake(dispatched)
    ex = execution(group["api"]["ana"], step["execution"]["id"])
    assert ex["state"] == "completed" and steps(ex)["act"]["output"]["status"] == "queued"
    # a server that allows one a day: the workflow doesn't hang around for it
    h.set_settings(db, manual_cooldown_minutes=1440)
    db.execute(update(BlendJob).values(status="completed"))
    db.execute(update(Blend).values(last_generated_at=utcnow()))
    db.commit()
    assert failed(group, "ana", dispatched, "generate") == "blend_refresh_too_soon"


def test_a_refresh_doesnt_start_itself_again(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """blend.refreshed → generate → blend.refreshed …"""
    blend = group["blend"]
    made = a.generates(monkeypatch, h.song(db, "One"))
    wf = create(group["api"]["ana"], graph([node("start", "trigger.blend.refreshed"),
                                            node("act", "action.blend.generate")], [("start", "act")]))  # fmt: skip
    jobs.request_refresh(db, blend, "manual", actor=group["ben"])
    db.commit()
    for _ in range(6):
        h.run_jobs_inline(dispatched)
        drain(dispatched)
    assert (
        len(runs(db, wf)) == 1 and len(made) == 2
    )  # the one a person asked for, the workflow's, and no more


def test_adding_a_track(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    blend, ben = group["blend"], group["ben"]
    blend.voting = {**blend.voting, "rule": "any", "applies_to": "everything"}
    track, vetoed = h.song(db, "One", artist="Ida"), h.song(db, "Vetoed")
    h.snapshot(db, blend, [h.entry(h.song(db, "Old")), h.entry(vetoed)])
    a.vote(db, blend, group["ana"], vetoed, "veto")
    assert playlist(db, blend) == ["Old"]
    h.member(db, blend, ben).role = "curator"
    db.commit()
    version = blend.curation_version
    out = done(group, "ben", dispatched, "add_track", recording=str(track.id), hide_name=True)
    assert out == {"status": "added", "recording_key": f"t:{track.id}"}
    row = db.scalar(select(BlendCurated))
    assert row is not None and row.member_id == h.member(db, blend, ben).id and row.hide_name is True
    assert (row.kind, row.position, row.title, row.artist) == ("added", 0, "One", "Ida")
    assert sorted(playlist(db, blend)) == ["Old", "One"]
    db.refresh(blend)
    assert blend.curation_version == version + 1  # an open website doesn't reorder over it
    assert done(group, "ben", dispatched, "add_track", recording=f"t:{track.id}")["status"] == "already"
    step = act(group, "ben", dispatched, "add_track", recording=f"t:{vetoed.id}")
    assert step["error"]["code"] == "track_blocked"
    assert "veto" not in step["error"]["message"].lower()  # in a Duo that would say whose
    assert failed(group, "ben", dispatched, "add_track", recording=str(uuid.uuid4())) == "not_found"
    assert failed(group, "ben", dispatched, "add_track", recording=f"x:{uuid.uuid4()}") == "not_found"
    assert failed(group, "ben", dispatched, "add_track", recording="Song 2") == "config_invalid"
    rude = h.song(db, "Rude", explicit=True)
    h.member(db, blend, group["dora"]).role = "curator"
    db.commit()
    assert failed(group, "dora", dispatched, "add_track", recording=str(rude.id)) == "not_found"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(BlendCurated)) == 1


def test_removing_a_track(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    blend = group["blend"]
    added, made, other = (h.song(db, t) for t in ("Added", "Made", "Other"))
    h.snapshot(db, blend, [h.entry(added, "curated", section="curated"), h.entry(made), h.entry(other)])
    db.add(BlendCurated(blend_id=blend.id, kind="added", position=0, recording_key=f"t:{added.id}",
                        track_id=added.id, title="Added"))  # fmt: skip
    db.commit()
    with h.recorded_signals() as seen:
        assert done(group, "ana", dispatched, "remove_track", recording=str(added.id))["removed"] is True
        assert done(group, "ana", dispatched, "remove_track", recording=str(made.id))["removed"] is True
    assert seen.names == ["playlist_changed", "playlist_changed"]
    assert playlist(db, blend) == ["Other"] and not db.scalars(select(BlendCurated)).all()
    assert done(group, "ana", dispatched, "remove_track", recording=str(made.id))["removed"] is False


def test_keeping_a_copy(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy is ``snapshots.save``'s, as on the Blend's page; Flow only leaves out a copy of what didn't change."""
    blend = group["blend"]
    assert failed(group, "ana", dispatched, "create_snapshot") == "no_playlist"
    one = h.song(db, "One")
    current = h.snapshot(db, blend, [h.entry(one), h.entry(h.song(db, "Two"))])
    with h.recorded_signals() as seen:
        out = done(group, "ana", dispatched, "create_snapshot", title="Before the party")
    assert [(s.kind, str(s.snapshot_id), s.actor_id) for s in seen.of("snapshot_created")] == [
        ("saved", out["snapshot_id"], group["ana"].id)
    ]
    kept = db.get(BlendSnapshot, uuid.UUID(out["snapshot_id"]))
    assert out["created"] is True and kept is not None and kept.id != current.id
    assert (kept.kind, kept.keep, kept.title, kept.current_from) == ("saved", True, "Before the party", None)
    assert kept.counts["copied_from"] == str(current.id) and kept.trigger == current.trigger
    assert db.scalar(select(func.count()).where(BlendEntry.snapshot_id == kept.id)) == 2
    same = done(group, "ana", dispatched, "create_snapshot")
    assert same == {"snapshot_id": str(kept.id), "created": False}  # nothing changed since
    flow.remove_track(db, db.get(Blend, blend.id), f"t:{one.id}")
    db.commit()
    assert done(group, "ana", dispatched, "create_snapshot")["created"] is True
    db.expire_all()
    assert db.get(Blend, blend.id).current_snapshot_id == current.id
    monkeypatch.setattr(snapshots, "MAX_SAVED", 2)
    more = h.entry(h.song(db, "Three"))
    more.snapshot_id, more.position, more.first_added_at = current.id, 5, utcnow()
    db.add(more)
    db.commit()
    assert failed(group, "ana", dispatched, "create_snapshot") == "conflict"  # (as many as a Blend keeps)


# --- collections and acquisition ------------------------------------------------------------------------------------


def _collection(group: dict[str, Any], who: str, name: str) -> uuid.UUID:
    r = group["api"][who].post("/api/v1/collections", json={"kind": "custom", "name": name})
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


def test_adding_to_collections(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    blend, track, outside = group["blend"], h.song(db, "One"), make_external(db, "Far", ["Ida"])
    a.discovery(db, blend, outside)
    assert failed(group, "ana", dispatched, "add_to_collection", recording=str(track.id)) == "not_found"
    linked, own = _collection(group, "ana", "Our favorites"), _collection(group, "ben", "Mine")
    db.add(BlendCollection(blend_id=blend.id, collection_id=linked, role="shared_favorites"))
    db.commit()
    out = done(group, "ana", dispatched, "add_to_collection", recording=str(track.id))
    assert (out["added"], out["collection_id"]) == (1, str(linked))
    assert done(group, "ana", dispatched, "add_to_collection", recording=str(track.id))["added"] == 0
    assert done(group, "ana", dispatched, "add_to_collection", recording=f"x:{outside.id}")["added"] == 1
    wanted = db.scalars(
        select(CollectionRequirement).where(CollectionRequirement.collection_id == linked)
    ).all()
    assert {r.source for r in wanted} == {"flow"} and len(wanted) == 2
    # Ben may use the Blend, but Ana's collection isn't shared with him; his own is his
    assert failed(group, "ben", dispatched, "add_to_collection", recording=str(track.id)) == "not_found"
    out = done(group, "ben", dispatched, "add_to_collection", recording=str(track.id), into="collection",
               collection_id=str(own))  # fmt: skip
    assert out["added"] == 1
    rude = a.discovery(db, blend, h.song(db, "Rude", explicit=True))
    theirs = _collection(group, "dora", "Dora's")
    assert failed(group, "dora", dispatched, "add_to_collection", recording=rude.recording_key, into="collection",
                  collection_id=str(theirs)) == "not_found"  # fmt: skip


def test_requesting_a_discovery(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend, asked = group["blend"], []
    row = a.discovery(db, blend, make_external(db, "Far", ["Ida"]))

    def request(db: Session, blend: Blend, discovery: BlendDiscovery, user: User) -> acquire.Requested:
        asked.append((blend.id, discovery.id, user.username))
        return acquire.Requested("requested", uuid.UUID(int=7))

    monkeypatch.setattr(acquire, "request", request)
    step = act(group, "ben", dispatched, "request_acquisition", discovery_id=str(row.id))
    assert step["output"] == {
        "status": "requested",
        "request_id": str(uuid.UUID(int=7)),
        "discovery_id": str(row.id),
    }
    assert asked == [(blend.id, row.id, "ben")]  # as the workflow's owner, with their permission and limits
    stored = db.get(FlowStep, uuid.UUID(step["id"]))
    assert stored is not None and stored.quota == "acquisition"
    hidden = make_external(db, "Rude", ["Ida"])
    hidden.explicit = True
    db.commit()
    secret = a.discovery(db, blend, hidden)
    assert (
        failed(group, "dora", dispatched, "request_acquisition", discovery_id=str(secret.id)) == "not_found"
    )
    assert (
        failed(group, "ben", dispatched, "request_acquisition", discovery_id=str(uuid.uuid4())) == "not_found"
    )
    assert len(asked) == 1


def test_the_daily_limit_of_acquisitions(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend, asked = group["blend"], []
    rows = [a.discovery(db, blend, make_external(db, f"Far {n}", ["Ida"])) for n in range(3)]
    monkeypatch.setattr(acquire, "request", lambda db, blend, discovery, user: asked.append(discovery.id) or
                        acquire.Requested("requested"))  # fmt: skip
    wf = create(group["api"]["ana"], graph([node("start", "trigger.blend.discovery_liked"),
                                            node("act", "action.blend.request_acquisition")], [("start", "act")]),
                options={"daily_acquisitions": 2})  # fmt: skip
    for row in rows:
        send(db, blend, "discovery_liked", discovery_id=row.id, recording_key=row.recording_key, likes=2,
             participants=4, state="open")  # fmt: skip
        drain(dispatched)
    assert len(asked) == 2
    states = [steps(execution(group["api"]["ana"], str(r.id)))["act"] for r in runs(db, wf)]
    assert [s["state"] for s in states] == ["completed", "completed", "failed"]
    assert states[-1]["error"]["code"] == "limit_reached:daily_acquisitions"


# --- people ---------------------------------------------------------------------------------------------------------


def test_telling_participants_once(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    """Ana and Ben have the same workflow: everyone hears it once."""
    blend, track = group["blend"], h.song(db, "One", artist="Ida")
    g = graph([node("start", "trigger.blend.shared_favorite"),
               node("act", "action.blend.notify", message="Everyone likes it:", recording="{{trigger.recording_key}}")],
              [("start", "act")])  # fmt: skip
    flows = [create(group["api"][who], g) for who in ("ana", "ben")]
    h.snapshot(db, blend, [h.entry(track)])
    send(db, blend, "shared_favorite", recording_key=f"t:{track.id}", track_id=track.id, participants=4)
    drain(dispatched)
    outputs = [steps(execution(group["api"][who], str(runs(db, wf)[0].id)))["act"]["output"]
               for who, wf in zip(("ana", "ben"), flows, strict=True)]  # fmt: skip
    assert sorted(o["status"] for o in outputs) == ["duplicate", "sent"]
    for who in ("ana", "ben", "cleo", "dora", "eve"):
        (seen,) = a.told(db, group[who], "message")
        assert seen.body == "Everyone likes it: “One” by Ida"
    assert "Ana" not in json.dumps(outputs)


@pytest.mark.parametrize("who", ["ben", "cleo"])
def test_the_sender_is_named_as_they_chose(
    db: Session, group: dict[str, Any], dispatched: list[Any], who: str
) -> None:
    out = done(group, who, dispatched, "notify", message="Party on Friday")
    assert out == {"status": "sent", "notified": 5}
    (mine,), (seen,) = a.told(db, group[who], "message"), a.told(db, group["ana"], "message")
    assert mine.title == "“Road trip”: from your workflow"
    assert seen.title == ("“Road trip”: from Ben's workflow" if who == "ben" else
                          "“Road trip”: from a participant's workflow")  # fmt: skip
    if who == "cleo":
        assert "Cleo" not in a.words(db, group["ana"]) and str(group["cleo"].id) not in a.words(
            db, group["ana"]
        )


def test_people_who_may_not_see_the_track_arent_told(
    db: Session, group: dict[str, Any], dispatched: list[Any]
) -> None:
    rude = h.song(db, "Rude", explicit=True)
    h.snapshot(db, group["blend"], [h.entry(rude)])
    out = done(group, "ana", dispatched, "notify", message="Listen:", recording=f"t:{rude.id}")
    assert out["status"] == "sent" and a.told(db, group["ben"], "message") and not a.told(db, group["dora"])
    assert (
        failed(group, "dora", dispatched, "notify", message="Listen:", recording=f"t:{rude.id}")
        == "not_found"
    )


def test_workflows_cant_flood_a_blend(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    for n in range(flow.MESSAGES_PER_DAY):
        assert (
            done(group, "ana" if n % 2 else "ben", dispatched, "notify", message=f"{n}")["status"] == "sent"
        )
    assert done(group, "ana", dispatched, "notify", message="one more") == {
        "status": "limited",
        "notified": 0,
    }
    assert len(a.told(db, group["eve"], "message")) <= flow.MESSAGES_PER_DAY


def test_once_a_day_with_a_key(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    same = {"message": "Today's song", "key": "song of the day", "once_per": "day"}
    assert done(group, "ana", dispatched, "notify", **same)["status"] == "sent"
    assert done(group, "ben", dispatched, "notify", **same)["status"] == "duplicate"
    assert done(group, "ben", dispatched, "notify", **{**same, "key": "another"})["status"] == "sent"


# --- the Blend itself -----------------------------------------------------------------------------------------------


def test_a_rewind(
    db: Session, group: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend = group["blend"]

    def build(ctx: jobs.JobContext) -> dict[str, Any]:
        ctx.db.add(BlendRecap(blend_id=ctx.blend.id, kind=ctx.params["kind"], period_key=ctx.params["period_key"],
                              finalized=True))  # fmt: skip
        return {}

    jobs.load_modules()
    monkeypatch.setitem(jobs._handlers, "recap", build)
    step = act(group, "eve", dispatched, "recap", kind="year", period="2025", wait=True)
    assert step["state"] == "waiting"
    job = db.scalar(_jobs())
    assert job is not None and job.job_key == f"recap:{blend.id}:year:2025" and job.origin == "flow"
    h.run_jobs_inline(dispatched)
    wake(dispatched)
    out = steps(execution(group["api"]["eve"], step["execution"]["id"]))["act"]["output"]
    made = db.scalar(select(BlendRecap))
    assert made is not None and (out["status"], out["recap_id"], out["period_key"]) == (
        "completed",
        str(made.id),
        "2025",
    )
    again = done(group, "ana", dispatched, "recap", kind="year", period="2025")
    assert (again["status"], again["recap_id"], again["job_id"]) == ("ready", str(made.id), None)
    last = done(group, "ana", dispatched, "recap")  # the last month that is over
    assert last["period_key"] == (utcnow().date().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    assert failed(group, "ana", dispatched, "recap", kind="year", period="{{2999}}") == "config_invalid"


def test_changing_settings(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    blend = group["blend"]
    out = done(group, "ana", dispatched, "update_settings", mode="discovery", familiarity=20, length=30,
               cadence="daily", paused="pause")  # fmt: skip
    assert set(out["changed"]) == {"mode", "rules", "refresh", "paused"}
    db.expire_all()
    changed = db.get(Blend, blend.id)
    stored = config.load(changed)
    assert (changed.mode, changed.status, stored.rules.familiarity, stored.rules.length.value) == (
        "discovery", "paused", 20, 30)  # fmt: skip
    assert stored.rules.artist_max == 3 and stored.refresh.cadence == "daily"
    assert done(group, "ana", dispatched, "update_settings", familiarity=20)["changed"] == []
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "blend.update"))
    assert entry is not None and set(entry.details["fields"]) == {"mode", "rules", "refresh", "paused"}
    assert failed(group, "ana", dispatched, "update_settings", familiarity="{{120}}") == "config_invalid"
    # what a workflow never changes isn't even there
    spec = next(cls for cls in ACTIONS if cls.type == "action.blend.update_settings")
    offered = {f.key for f in spec.fields}
    assert offered == {"blend_id", *flow.SETTINGS}
    assert not offered & {
        "permissions",
        "sharing_request",
        "voting",
        "allow_guests",
        "extensions",
        "type",
        "name",
    }


def test_archiving(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    blend = group["blend"]
    h.member(db, blend, group["ben"]).role = "administrator"
    db.commit()
    assert failed(group, "ben", dispatched, "archive") == "forbidden"
    assert done(group, "ana", dispatched, "archive") == {"status": "archived", "blend_id": str(blend.id)}
    db.expire_all()
    assert db.get(Blend, blend.id).status == "archived"
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "blend.archive"))
    assert entry is not None and entry.actor_id == group["ana"].id and "workflow_id" in entry.details


def test_test_runs_change_nothing(db: Session, group: dict[str, Any], dispatched: list[Any]) -> None:
    blend, track = group["blend"], h.song(db, "One")
    row = a.discovery(db, blend, track)
    h.snapshot(db, blend, [h.entry(track)])
    db.execute(AuditLog.__table__.delete())
    db.commit()
    values = {"blend_id": str(blend.id), "recording": str(track.id)}
    for cls in ACTIONS:
        names = {f.key for f in cls.fields}
        config_ = {k: v for k, v in {**values, "discovery_id": str(row.id), "message": "Hi", "familiarity": 10}.items()
                   if k in names}  # fmt: skip
        step = dry_run(group["api"]["ana"], dispatched, cls.type, **config_)
        assert step["state"] == "completed" and step["output"]["simulated"] is True, step
        assert "Road trip" in step["output"]["would"] or cls.type == "action.blend.request_acquisition", step[
            "output"
        ]
    db.expire_all()
    assert db.get(Blend, blend.id).status == "active" and playlist(db, blend) == ["One"]
    assert not db.scalars(_jobs()).all() and not a.told(db, group["ben"])
    assert not [e for e in db.scalars(select(AuditLog)) if e.action.startswith("blend.")]
    assert db.scalar(select(func.count()).select_from(BlendSnapshot)) == 1


# --- the spec's example ---------------------------------------------------------------------------------------------


def _example() -> dict[str, Any]:
    """57.29: everyone likes a discovery; is it available? Otherwise request it, wait, look at its quality; into shared
    favorites when that's fine, onto the watchlist when not; tell the participants."""
    good = {"not": {"any": [{"field": "blend_track.quality_compliance", "op": "eq", "value": v}
                            for v in ("temporary", "below_minimum")]}}  # fmt: skip
    here = {"field": "blend_track.available", "op": "eq", "value": True}
    about = {"recording": "{{trigger.recording_key}}"}
    return graph(
        [node("start", "trigger.blend.discovery_liked",
              filter={"field": "blend_track.all_liked", "op": "eq", "value": True}),
         node("here", "logic.if", condition=here),
         node("ask", "action.blend.request_acquisition"),
         node("arrives", "logic.wait_until", condition=here, check_every=3600, timeout=14 * 86400),
         node("look", "action.quality.analyze", track_id="{{trigger.blend_track.track_id}}", wait=True),
         node("good", "logic.if", condition=good),
         node("favorites", "action.blend.add_to_collection", role="shared_favorites"),
         node("watch", "action.blend.add_to_collection", role="watchlist"),
         node("tell", "action.blend.notify", message="Now in our shared favorites:", **about),
         node("later", "action.blend.notify", message="On our watchlist:", **about)],
        [("start", "here"), ("here", "look", "true"), ("here", "ask", "false"), ("ask", "arrives"),
         ("arrives", "look", "met"), ("arrives", "watch", "timeout"), ("look", "good"),
         ("good", "favorites", "true"), ("good", "watch", "false"), ("favorites", "tell"), ("watch", "later")],
    )  # fmt: skip


def told_likes(db: Session, row: BlendDiscovery) -> int:
    """How many likes the last ``discovery_liked`` told."""
    db.expire_all()
    note = db.scalar(select(BlendLedgerEntry).where(BlendLedgerEntry.kind == "discovery_liked",
                                                    BlendLedgerEntry.subject_key == str(row.id)))  # fmt: skip
    return int(note.data["likes"]) if note is not None else 0


@pytest.mark.parametrize("compliance", ["preferred", "below_minimum"])
def test_the_specs_example_from_event_to_notification(
    db: Session,
    group: dict[str, Any],
    dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    compliance: str,
) -> None:
    blend, asked = group["blend"], []
    favorites, watchlist = (
        _collection(group, "ana", "Our favorites"),
        _collection(group, "ana", "Our watchlist"),
    )
    db.add_all([BlendCollection(blend_id=blend.id, collection_id=favorites, role="shared_favorites"),
                BlendCollection(blend_id=blend.id, collection_id=watchlist, role="watchlist")])  # fmt: skip
    # the workflow is what files it (a Blend that fills its shared favorites itself has the outside recording there
    # as soon as everybody likes it, until Sonara Collections finds it in the library)
    blend.library = {**(blend.library or {}), "fill_shared_favorites": False}
    db.commit()
    monkeypatch.setattr(acquire, "request", lambda db, blend, discovery, user: asked.append(user.username) or
                        acquire.Requested("requested"))  # fmt: skip
    monkeypatch.setattr(decoding, "available", lambda: True)
    api = group["api"]["ana"]
    wf = create(api, _example(), name="When everyone likes a discovery")
    outside = make_external(db, "Far", ["Ida"])
    row = a.discovery(db, blend, outside)
    for likes, who in enumerate(("ana", "ben", "cleo", "dora"), start=1):  # one after another
        a.vote(db, blend, group[who], outside)
        if who == "cleo":  # without a name: nobody is told before the tick
            drain(dispatched)
            assert told_likes(db, row) == 2
            v.run_tick(db)
        assert told_likes(db, row) == likes
        drain(dispatched)
        assert len(runs(db, wf)) == (1 if likes == 4 else 0)  # only when everybody does
    execution_id = str(runs(db, wf)[0].id)
    assert asked == ["ana"]
    assert steps(execution(api, execution_id))["arrives"]["state"] == "waiting"
    wake(dispatched)  # not there yet: it goes on waiting
    assert steps(execution(api, execution_id))["arrives"]["state"] == "waiting"
    # the download was approved, imported and matched
    track = h.song(db, "Far", artist="Ida", file=True)
    db.get(BlendDiscovery, row.id).resolved_track_id = track.id
    db.commit()
    wake(dispatched)
    look = steps(execution(api, execution_id))["look"]
    assert look["state"] == "waiting", look["error"]
    job = db.scalar(select(QualityJob).where(QualityJob.track_id == track.id))
    assert job is not None  # Sonara Quality's worker measures the file
    job.state, job.finished_at = "completed", utcnow()
    db.merge(RecordingQualityStatus(track_id=track.id, compliance=compliance, dirty=False))
    db.commit()
    wake(dispatched)
    done_ = execution(api, execution_id)
    assert done_["state"] == "completed", steps(done_)
    kept, other = (favorites, watchlist) if compliance == "preferred" else (watchlist, favorites)
    assert [r.track_id for r in db.scalars(select(CollectionRequirement).where(
        CollectionRequirement.collection_id == kept))] == [track.id]  # fmt: skip
    assert not db.scalars(
        select(CollectionRequirement).where(CollectionRequirement.collection_id == other)
    ).all()
    words = (
        "Now in our shared favorites: “Far” by Ida"
        if compliance == "preferred"
        else "On our watchlist: “Far” by Ida"
    )
    for who in ("ana", "ben", "cleo", "dora", "eve"):
        (seen,) = a.told(db, group[who], "message")
        assert seen.body == words, who
    # whoever may open the run learns nothing about who likes what
    record = json.dumps(done_)
    for who in ("ben", "cleo", "dora", "eve"):
        assert group[who].display_name not in record and str(group[who].id) not in record
        assert str(h.member(db, blend, group[who]).id) not in record
