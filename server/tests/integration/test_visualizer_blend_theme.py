"""The look a Blend shares (Phase 44, spec §59.33): who may set it, who sees it and in which order, who chose it, turning it
off for oneself, and that it goes with the Blend."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import AuditLog, Blend, VaultRecycleBin, VisualizerBlendTheme, VisualizerBlendThemeOff
from sonara.services.blend import service as blends
from sonara.services.vault import recycle
from sonara.services.visualizer import catalog, presets, refs
from tests import visualizer_helpers as v
from tests.blend_helpers import join, keep, make_blend, share, song
from tests.helpers import ApiClient, complete_setup
from tests.integration import recycle_helpers

pytestmark = pytest.mark.integration
journal = recycle_helpers.journal
VIZ = "/api/v1/visualizer"


class World:
    """Ana owns the Blend "Kitchen", Ben takes part, Dan is an administrator of it, Cleo isn't in it."""

    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben", "cleo", "dan")}
        self.ana, self.ben, self.cleo, self.dan = (v.as_user(app, n) for n in ("ana", "ben", "cleo", "dan"))
        self.blend = make_blend(db, self.users["ana"], self.users["ben"], name="Kitchen")
        join(db, self.blend, self.users["dan"], role="administrator")
        self.id = str(self.blend.id)
        calm = [
            f"builtin:{i}" for i in catalog.builtin_documents() if f"builtin:{i}" != catalog.default_ref()
        ]
        briefs = presets.brief(db, self.users["ana"], calm)
        self.calm = [ref for ref in calm if briefs[ref].flashing == "none"]
        self.track = song(db, "Alpha")

    @property
    def url(self) -> str:
        return f"{VIZ}/for/blend/{self.id}/shared"

    def shared(self, api: ApiClient) -> dict[str, Any]:
        r = api.get(f"{VIZ}/for/blend/{self.id}")
        assert r.status_code == 200, r.text
        found: dict[str, Any] = r.json()["shared"]
        return found

    def share(self, api: ApiClient, status: int = 200, **action: Any) -> Any:
        r = api.put(self.url, json={"action": action})
        assert r.status_code == status, r.text
        return r.json()

    def pick(self, api: ApiClient, kind: str = "blend", ident: str | None = None) -> dict[str, Any]:
        body = {"track_id": str(self.track.id), "context": {"type": kind, "id": ident or self.id}}
        r = api.post(f"{VIZ}/pick", json=body)
        assert r.status_code == 200, r.text
        found: dict[str, Any] = r.json()
        return found


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


def _code(answer: Any, status: int, code: str) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    return error


# --- who may -------------------------------------------------------------------------------------------------------------


def test_nobody_outside_the_blend_sees_or_sets_it(world: World) -> None:
    first = world.calm[0]
    world.share(world.ana, preset=first)
    for api in (world.cleo, world.admin):  # also a server administrator who isn't in it
        assert api.get(f"{VIZ}/for/blend/{world.id}").status_code == 404
        _code(api.put(world.url, json={"action": {"preset": first}}), 404, "not_found")
        _code(api.delete(world.url), 404, "not_found")
        _code(api.put(f"{world.url}/me", json={"off": True}), 404, "not_found")
    _code(
        world.ana.put(f"{VIZ}/for/blend/{uuid.uuid4()}/shared", json={"action": {"preset": first}}),
        404,
        "not_found",
    )
    # what Cleo plays from it with the id in hand isn't the Blend's either
    assert world.pick(world.cleo)["by"] != "blend"
    assert world.db.scalar(select(func.count()).select_from(VisualizerBlendThemeOff)) == 0


def test_only_who_may_change_the_blends_settings_sets_it(world: World) -> None:
    db, first, second = world.db, world.calm[0], world.calm[1]
    mine, theirs = world.shared(world.ana), world.shared(world.ben)
    assert mine["action"] is None and mine["can_change"] is True and mine["off"] is False
    assert theirs["action"] is None and theirs["can_change"] is False
    _code(world.ben.put(world.url, json={"action": {"preset": first}}), 403, "forbidden")
    answer = world.share(world.ana, preset=first)["shared"]
    assert answer["action"] == {"preset": first} and answer["set_by"] == {"name": "You", "you": True}
    assert answer["then"] and answer["preset"] and answer["problem"] is None and answer["updated_at"]
    seen = world.shared(world.ben)
    assert seen["set_by"] == {"name": "Ana", "you": False} and seen["can_change"] is False
    _code(world.ben.delete(world.url), 403, "forbidden")
    # administrators change the settings while the owner lets them
    assert world.share(world.dan, preset=second)["shared"]["set_by"] == {"name": "You", "you": True}
    assert world.shared(world.ana)["set_by"] == {"name": "Dan", "you": False}
    r = world.ana.patch(
        f"/api/v1/blends/{world.id}",
        json={"settings": {"permissions": {"administrator": {"configure": False}}}},
    )
    assert r.status_code == 200, r.text
    _code(world.dan.put(world.url, json={"action": {"preset": first}}), 403, "forbidden")
    assert world.shared(world.dan)["can_change"] is False
    audited = db.scalars(
        select(AuditLog.details).where(AuditLog.action == "blend.update", AuditLog.target_id == world.id)
    )
    assert sum(1 for d in audited if d == {"fields": ["visualizer"]}) == 2
    assert world.ana.delete(world.url).status_code == 204
    assert world.shared(world.ben)["action"] is None
    _code(world.ana.delete(world.url), 404, "not_found")
    # an archived Blend changes nothing until it's restored
    blend = db.get_one(Blend, world.blend.id)
    blends.archive(db, blend, actor=world.users["ana"])
    db.commit()
    _code(world.ana.put(world.url, json={"action": {"preset": first}}), 409, "blend_archived")


def test_an_ended_blend_shares_its_look_again_only_once_its_restored(world: World) -> None:
    db, ana = world.db, world.users["ana"]
    world.share(world.ana, preset=world.calm[0])
    assert world.pick(world.ben)["by"] == "blend"
    assert world.shared(world.ben)["problem"] is None
    for status in ("archived", "expired"):
        blend = db.get_one(Blend, world.blend.id)
        if status == "archived":
            blends.archive(db, blend, actor=ana)
        else:
            blend.status = "expired"
        db.commit()
        # nobody's picture follows it, and its page says why
        assert world.pick(world.ben)["by"] == "default", status
        assert world.pick(world.ana)["by"] == "default", status
        assert world.shared(world.ben)["problem"] == "ended", status
        assert world.shared(world.ben)["action"] == {"preset": world.calm[0]}, status
        blends.restore(db, db.get_one(Blend, world.blend.id), actor=ana)
        db.commit()
        assert world.pick(world.ben)["by"] == "blend", status
        assert world.shared(world.ben)["problem"] is None, status


def test_what_a_blend_can_share(world: World) -> None:
    db, ana = world.db, world.users["ana"]
    private = refs.to_row(v.make_preset(db, ana, "Mine").id)
    error = _code(world.ana.put(world.url, json={"action": {"preset": private}}), 422, "validation_error")
    assert "action.preset" in error["details"]["fields"]
    shared = refs.to_row(v.make_preset(db, ana, "Ours", visibility="server").id)
    assert world.share(world.ana, preset=shared)["shared"]["preset"] == "Ours"
    for action, field in (({"intensity": 0.5}, "action.intensity"), ({"mode": "video"}, "action.mode"),
                          ({}, "action")):  # fmt: skip
        error = _code(world.ana.put(world.url, json={"action": action}), 422, "validation_error")
        assert field in error["details"]["fields"], action
    made = world.ana.post(
        f"{VIZ}/collections", json={"name": "Evenings", "config": {"items": [{"ref": shared}]}}
    )
    assert made.status_code == 201, made.text
    collection = made.json()
    error = _code(
        world.ana.put(world.url, json={"action": {"collection": collection["id"]}}), 422, "validation_error"
    )
    assert "action.collection" in error["details"]["fields"]
    r = world.ana.patch(
        f"{VIZ}/collections/{collection['id']}",
        json={"version": collection["version"], "visibility": "server"},
    )
    assert r.status_code == 200, r.text
    assert world.share(world.ana, collection=collection["id"])["shared"]["collection"] == "Evenings"
    found = world.share(world.ana, palette="custom", colors=["#112233", "#445566"])["shared"]
    assert found["action"] == {"palette": "custom", "colors": ["#112233", "#445566"]}


# --- who sees it, and in which order ---------------------------------------------------------------------------------------


def test_it_comes_after_your_own_rules_and_before_your_settings(world: World) -> None:
    db, first, own = world.db, world.calm[0], world.calm[1]
    assert world.pick(world.ben)["by"] == "default"
    world.share(world.ana, preset=first)
    found = world.pick(world.ben)
    assert (found["by"], found["preset"]["ref"]) == ("blend", first)
    assert found["reason"] == "The Blend 'Kitchen' shares it, chosen by Ana"  # what "Why this preset?" says
    assert world.pick(world.ana)["reason"] == "The Blend 'Kitchen' shares it, chosen by you"
    # before the collection he rotates through
    made = world.ben.post(f"{VIZ}/collections", json={"name": "Mine", "config": {"items": [{"ref": own}]}})
    assert made.status_code == 201, made.text
    r = world.ben.patch(f"{VIZ}/settings", json={"rotation_collection": made.json()["id"]})
    assert r.status_code == 200, r.text
    assert world.pick(world.ben)["by"] == "blend"
    # after his own rule
    r = world.ben.put(f"{VIZ}/for/blend/{world.id}", json={"action": {"preset": own}})
    assert r.status_code == 200, r.text
    found = world.pick(world.ben)
    assert (found["by"], found["preset"]["ref"]) == ("rule", own)
    r = world.ben.put(f"{VIZ}/for/blend/{world.id}", json={"action": {"preset": own}, "enabled": False})
    assert r.status_code == 200, r.text
    assert world.pick(world.ben)["by"] == "blend"
    # a rule that only says colors keeps them, and its reason; the Blend's preset shows
    r = world.ben.put(f"{VIZ}/for/blend/{world.id}", json={"action": {"palette": "artwork"}})
    assert r.status_code == 200, r.text
    found = world.pick(world.ben)
    assert (found["by"], found["preset"]["ref"], found["palette_from"]) == ("blend", first, "rule")
    assert found["reason"] == "Rule 'Kitchen' matched: blend Kitchen"
    assert world.ben.delete(f"{VIZ}/for/blend/{world.id}").status_code == 204
    # from the playlist he keeps the Blend in too, but not from somewhere else
    kept = keep(db, world.blend, world.users["ben"], [world.track])
    assert world.pick(world.ben, "playlist", str(kept.id))["by"] == "blend"
    assert world.pick(world.ben, "album", str(uuid.uuid4()))["by"] == "rotation"
    # turned off for himself: his own settings again, the others still see it
    off = world.ben.put(f"{world.url}/me", json={"off": True})
    assert off.status_code == 200, off.text
    assert off.json()["shared"]["off"] is True
    assert world.pick(world.ben)["by"] == "rotation" and world.pick(world.ana)["by"] == "blend"
    # it stays off while the Blend chooses another look, until he wants it again
    world.share(world.ana, preset=own)
    assert world.pick(world.ben)["by"] == "rotation"
    assert world.ben.put(f"{world.url}/me", json={"off": False}).json()["shared"]["off"] is False
    assert world.pick(world.ben)["preset"]["ref"] == own


def test_colors_alone_and_what_cant_be_shown(world: World) -> None:
    db, ana = world.db, world.users["ana"]
    world.share(world.ana, palette="playlist")
    found = world.pick(world.ben)
    assert found["by"] == "default" and found["palette"] == {"source": "playlist", "colors": []}
    assert found["palette_from"] == "blend"
    row = v.make_preset(db, ana, "Ours", visibility="server")
    world.share(world.ana, preset=refs.to_row(row.id))
    assert world.pick(world.ben)["by"] == "blend"
    row.visibility = "private"  # Ana takes it back: Ben can't see it any more
    db.commit()
    found = world.pick(world.ben)
    assert found["by"] == "default"
    assert [(s["by"], s["reason"]) for s in found["skipped"]] == [("blend", "missing")]
    assert world.shared(world.ben)["problem"] == "missing"


def test_who_chose_it_is_said_as_the_blend_says_people(world: World) -> None:
    world.share(world.ana, preset=world.calm[0])
    share(world.db, world.blend, world.users["ana"], anonymous=True)
    assert world.shared(world.ben)["set_by"] == {"name": "A participant", "you": False}
    assert world.pick(world.ben)["reason"] == "The Blend 'Kitchen' shares it, chosen by a participant"
    assert world.shared(world.ana)["set_by"] == {"name": "You", "you": True}


def _count(db: Session, model: Any) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


@pytest.mark.usefixtures("journal")
def test_it_goes_with_the_blend_and_comes_back_with_it(world: World) -> None:
    db, ana = world.db, world.users["ana"]
    world.share(world.ana, preset=world.calm[0])
    assert world.ben.put(f"{world.url}/me", json={"off": True}).status_code == 200
    blends.delete(db, db.get_one(Blend, world.blend.id), actor=ana)  # into Ana's recycle bin
    db.commit()
    assert (_count(db, VisualizerBlendTheme), _count(db, VisualizerBlendThemeOff)) == (0, 0)
    entry = db.scalar(select(VaultRecycleBin).where(VaultRecycleBin.entity_type == "blend"))
    assert entry is not None
    recycle.restore(db, entry.id, actor=ana)
    db.commit()
    db.expire_all()
    assert world.shared(world.ana)["action"] == {"preset": world.calm[0]}
    assert world.shared(world.ben)["off"] is True
    blends.delete(db, db.get_one(Blend, world.blend.id))  # for good
    db.commit()
    assert (_count(db, VisualizerBlendTheme), _count(db, VisualizerBlendThemeOff)) == (0, 0)
