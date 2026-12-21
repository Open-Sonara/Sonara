"""Sonara Visualizer (Phase 44), what a person used: "Recent" always, numbers by day only when they switched them on, nothing
in a private session, never for anybody else, and gone when they say so."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import UserPreferences, VisualizerMark, VisualizerUsage
from sonara.services.visualizer import catalog, refs, tick
from tests import visualizer_helpers as v
from tests.helpers import complete_setup
from tests.visualizer_helpers import API

pytestmark = pytest.mark.integration
AURORA = catalog.default_ref()


class World:
    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))

    def used(self, ref: str = AURORA, api: Any = None, **body: Any) -> dict[str, Any]:
        done: dict[str, Any] = _ok((api or self.ana).post(f"{API}/presets/{ref}/used", json=body or None))
        return done

    def numbers(self, api: Any = None, **params: Any) -> dict[str, Any]:
        found: dict[str, Any] = _ok((api or self.ana).get(f"{API}/usage", params=params))
        return found

    def counting(self, on: bool = True, api: Any = None) -> None:
        _ok((api or self.ana).patch(f"{API}/settings", json={"privacy": {"usage": on}}))


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


def _ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def _fails(answer: Any, status: int, code: str) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    return error


def _rows(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(VisualizerUsage)) or 0


def test_recent_is_kept_and_numbers_only_when_asked_for(world: World) -> None:
    said = world.used()
    assert said["counted"] is False and said["marks"]["uses"] == 1 and said["marks"]["last_used_at"]
    assert _rows(world.db) == 0
    (recent,) = _ok(world.ana.get(f"{API}/presets", params={"recent": True}))["items"]
    assert recent["ref"] == AURORA
    assert world.numbers()["enabled"] is False and world.numbers()["presets"] == []

    world.counting()
    own = refs.to_row(v.make_preset(world.db, world.users["ana"], "Night").id)
    assert world.used(own, starts=1)["counted"] is True
    world.used(own, starts=0, seconds=90)
    world.used(seconds=30)
    found = world.numbers(days=7)
    assert found["available"] and found["enabled"] and found["until"] == found["first_day"]
    assert date.fromisoformat(found["until"]) - date.fromisoformat(found["since"]) == timedelta(days=6)
    assert [(p["ref"], p["name"], p["starts"], p["seconds"]) for p in found["presets"]] == [
        (own, "Night", 1, 90), (AURORA, "Aurora", 1, 30)]  # fmt: skip
    assert found["days"] == [{"day": found["until"], "starts": 2, "seconds": 120}]
    # what it holds: presets and seconds per day, no song, no device, no time of day
    (row,) = world.db.scalars(select(VisualizerUsage).where(VisualizerUsage.preset_ref == own))
    columns = {c.key for c in VisualizerUsage.__table__.columns}
    assert columns == {"user_id", "day", "preset_ref", "starts", "seconds"}
    assert row.starts == 1


def test_a_day_is_the_persons_own(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    from sonara.services.visualizer import usage

    monkeypatch.setattr(usage, "utcnow", lambda: datetime(2026, 12, 31, 23, 30, tzinfo=UTC))
    world.db.get_one(UserPreferences, world.users["ana"].id).timezone = "Asia/Tokyo"
    world.db.commit()
    world.counting()
    world.used()
    assert world.db.scalars(select(VisualizerUsage.day)).one() == date(2027, 1, 1)


def test_nothing_in_a_private_session(world: World) -> None:
    world.counting()
    v.private_now(world.db, world.users["ana"])
    said = world.used()
    assert said["counted"] is False and said["marks"]["uses"] == 0 and said["marks"]["last_used_at"] is None
    assert _rows(world.db) == 0 and world.db.scalar(select(VisualizerMark)) is None


def test_switching_off_deletes_them(world: World) -> None:
    world.counting()
    world.used(seconds=10)
    world.used(api=world.ben)
    assert _rows(world.db) == 1  # Ben counts nothing
    world.counting(False)
    assert _rows(world.db) == 0 and world.numbers()["presets"] == []
    assert world.used()["counted"] is False and _rows(world.db) == 0
    mine = select(VisualizerMark.uses).where(VisualizerMark.user_id == world.users["ana"].id)
    assert world.db.scalar(mine) == 2  # "Recent" stays


def test_deleting_them_by_hand(world: World) -> None:
    world.counting()
    world.used()
    world.used(api=world.ben)
    assert _ok(world.ana.delete(f"{API}/usage")) == {"deleted": 1}
    assert world.numbers()["presets"] == [] and world.numbers()["enabled"] is True
    assert len(_ok(world.ana.get(f"{API}/presets", params={"recent": True}))["items"]) == 1
    assert _ok(world.ana.delete(f"{API}/usage", params={"recent": True})) == {"deleted": 0}
    assert _ok(world.ana.get(f"{API}/presets", params={"recent": True}))["items"] == []
    assert len(_ok(world.ben.get(f"{API}/presets", params={"recent": True}))["items"]) == 1


def test_when_the_server_counts_nothing(world: World) -> None:
    world.counting()
    world.used()
    v.set_settings(world.db, usage_statistics=False)
    caps = _ok(world.ana.get(f"{API}/capabilities"))
    assert caps["usage"] is False
    assert (
        world.used()["counted"] is False and _rows(world.db) == 1
    )  # nothing new; what was counted stays theirs
    found = world.numbers()
    assert found["available"] is False and len(found["presets"]) == 1
    assert _ok(world.ana.delete(f"{API}/usage")) == {"deleted": 1}


def test_the_visualizer_off_and_numbers_still_there(world: World) -> None:
    world.counting()
    world.used()
    v.set_settings(world.db, enabled=False)
    _fails(world.ana.post(f"{API}/presets/{AURORA}/used"), 409, "visualizer_disabled")
    assert len(world.numbers()["presets"]) == 1  # one may look at and delete one's own numbers
    assert _ok(world.ana.delete(f"{API}/usage")) == {"deleted": 1}


def test_nobody_else_sees_them(world: World) -> None:
    world.counting()
    world.used()
    assert world.numbers(world.admin)["presets"] == []  # an administrator's own, which are none
    key = v.api_key(world.ana, "visualizer:read")
    with TestClient(world.app, base_url="http://testserver") as raw:
        for method, path in (("GET", "usage"), ("DELETE", "usage"), ("POST", f"presets/{AURORA}/used")):
            assert raw.request(method, f"{API}/{path}", headers=key).status_code == 403, path
    theirs = refs.to_row(v.make_preset(world.db, world.users["ben"], "Private").id)
    _fails(world.ana.post(f"{API}/presets/{theirs}/used"), 404, "not_found")


def test_hostile_reports(world: World) -> None:
    world.counting()
    for body in ({"starts": -1}, {"seconds": 86_401}, {"seconds": 1.5}, {"other": 1}):
        _fails(world.ana.post(f"{API}/presets/{AURORA}/used", json=body), 422, "validation_error")
    _fails(world.ana.post(f"{API}/presets/builtin:nothing/used"), 404, "not_found")
    for _ in range(3):
        world.used(starts=0, seconds=86_400)
    assert world.numbers()["presets"][0]["seconds"] == 2 * 86_400  # a day can't hold more than that
    _fails(world.ana.get(f"{API}/usage", params={"days": 400}), 422, "validation_error")


def test_old_days_go_by_themselves(world: World) -> None:
    world.counting()
    world.used()
    row = world.db.scalars(select(VisualizerUsage)).one()
    row.day = (utcnow() - timedelta(days=400)).date()
    world.db.commit()
    assert tick.run(only="usage.prune")["usage.prune"] == 1 and _rows(world.db) == 0
