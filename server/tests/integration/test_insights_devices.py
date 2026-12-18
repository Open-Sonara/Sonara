"""Phase 43, one's own devices in Insights (58.29): plays by device, app, group, quality, source and network, what was sent to each, and
the page. Expected numbers are worked out by hand from a few plays."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Device, SubsonicCredential, Track, User
from sonara.services import devices
from sonara.services.insights.query import InsightsQuery, Period
from sonara.services.insights.query.context import Context
from sonara.services.settings import put_group
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.infrastructure_helpers import MB, SECRET, sent

pytestmark = pytest.mark.integration
URL = "/api/v1/insights"
WEEK: dict[str, Any] = {"period": "last_7"}


def ago(days: int) -> date:
    return utcnow().date() - timedelta(days=days)


def at(days: int, hour: int = 12) -> datetime:
    return datetime.combine(ago(days), time(hour), UTC)


@dataclass
class World:
    api: ApiClient
    admin: ApiClient
    ana: User
    ben: User
    phone: Device
    laptop: Device
    app: SubsonicCredential
    song: Track


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    """Ana's eight plays on a phone, a laptop, an external app, a device that is gone, one an import names and one that says nothing;
    and Ben's."""
    admin = complete_setup(client)
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    phone, laptop = h.make_device(db, ana, "Pixel", "mobile"), h.make_device(db, ana, "Laptop")
    phone.group_name, phone.quality_override = "Pocket", "high"
    theirs = h.make_device(db, ben, f"{SECRET} phone", "mobile")
    sign_in = SubsonicCredential(
        user_id=ana.id,
        kind="password",
        name="Car",
        secret_encrypted=b"x",
        hint="abcd",
        last_client="DSub",
        last_used_at=at(1),
    )
    db.add(sign_in)
    db.commit()
    song, other = h.song(db, "Alpha", artist="A"), h.song(db, "Beta", artist="B")
    spotify = h.make_source(db, ana, "spotify")

    def play(track: Track, day: int, hour: int, ms: int, **more: Any) -> h.Listen:
        return h.Listen(track, at(day, hour), ms, more=more)

    lossless = {"lossless": True, "network": "remote"}
    h.listen(
        db, ana,
        play(song, 1, 8, 180_000, device_id=phone.id, client="web", delivered=lossless, source_kind="mix"),
        play(song, 1, 9, 180_000, device_id=phone.id, client="web", delivered=lossless, source_kind="mix"),
        play(song, 2, 8, 180_000, device_id=phone.id, client="web", delivered={"transcoded": True, "lossless": False, "network": "local"}),
        play(other, 2, 9, 100_000, device_id=laptop.id, client="web"),
        play(other, 2, 10, 60_000, device_label="DSub", client="subsonic:DSub"),
        play(other, 2, 11, 60_000, device_label="Old radio", client="web"),
        play(other, 2, 12, 60_000),
        h.Listen(other, ago(3), None, source=spotify, more={"device_label": "Android 11"}),
    )  # fmt: skip
    h.listen(db, ben, play(song, 1, 8, 180_000, device_id=theirs.id, client="web"))
    sent(db, ago(1), user=ana, device=phone.id, exact=5 * MB, delivery="transcoded")
    sent(db, ago(1), user=ana, device=phone.id, estimated=MB, delivery="direct")
    sent(db, ago(1), user=ana, device=sign_in.id, exact=2 * MB, delivery="local", network="local")
    sent(db, ago(1), user=ben, device=theirs.id, exact=9 * MB)
    return World(login(TestClient(app), "ana", h.PASSWORD), admin, ana, ben, phone, laptop, sign_in, song)


def page(api: ApiClient, **asked: Any) -> dict[str, Any]:
    response = api.get(f"{URL}/devices", params={**WEEK, **asked})
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def data(found: dict[str, Any], section: str) -> Any:
    assert found[section]["status"] == "ok", found[section]
    return found[section]["data"]


def totals(answer: dict[str, Any]) -> dict[str, Any]:
    return {k: v["value"] for k, v in answer["totals"].items()}


def values(answer: dict[str, Any], metric: str) -> dict[str, Any]:
    return {" ".join(k["label"] for k in r["keys"].values()): r["values"][metric]["value"] for r in answer["rows"]}  # fmt: skip


def test_plays_by_device(world: World) -> None:
    found = data(page(world.api), "listening")
    assert totals(found["total"]) == {
        "listened_ms": 820_000, "plays": 8, "completed": 3, "skips": 0, "converted_plays": 33.3, "lossless_plays": 66.7,
    }  # fmt: skip
    assert values(found["by_device"], "plays") == {
        "Pixel": 3, "Laptop": 1, "DSub": 1, "Old radio": 1, "Android 11": 1, "Not known": 1,
    }  # fmt: skip
    assert values(found["by_device"], "listened_ms")["Pixel"] == 540_000
    assert values(found["by_type"], "plays") == {
        "Phone": 3, "Web browser": 1, "External app": 1, "Removed device or app": 1, "Named by an import": 1, "Not known": 1,
    }  # fmt: skip
    assert values(found["by_group"], "plays") == {"Pocket": 3, "In no group": 4, "Not known": 1}
    assert values(found["by_quality"], "plays") == {
        "Lossless": 2,
        "Converted by this server": 1,
        "Not known": 5,
    }
    assert values(found["by_source"], "plays") == {"A mix": 2, "Not known": 6}
    assert values(found["by_network"], "plays") == {"Remote": 2, "Home network": 1, "Not known": 5}
    coverage = {c["key"]: (c["known"], c["total"], c["of"]) for c in found["by_device"]["coverage"]}
    assert coverage["device"] == (7, 8, "plays") and coverage["quality"] == (3, 8, "plays")
    assert coverage["listened_ms"] == (7, 8, "starts")  # the import doesn't say how long


def test_the_list_of_devices(world: World, db: Session) -> None:
    idle, away, used = (h.make_device(db, world.ana, n) for n in ("Idle", "Away", "Used once"))
    away.hidden_at = used.hidden_at = utcnow()
    db.commit()
    h.listen(
        db, world.ana, h.Listen(world.song, at(1, 20), 60_000, more={"device_id": used.id, "client": "web"})
    )
    found = data(page(world.api), "devices")
    shown = {d["name"]: d for d in found["items"]}
    assert found["items"][0]["name"] == "Pixel" and found["more"] == 0
    # hidden ones only when something was played on them
    assert "Away" not in shown and shown["Used once"]["hidden"] and shown["Idle"]["plays"] == 0
    pixel = shown["Pixel"]
    assert {k: pixel[k] for k in ("device_id", "type", "group", "quality", "plays", "listened_ms", "mostly", "converted_plays",
                                  "plays_with_quality")} == {
        "device_id": str(world.phone.id), "type": "mobile", "group": "Pocket", "quality": "high", "plays": 3, "listened_ms": 540_000,
        "mostly": "lossless", "converted_plays": 33.3, "plays_with_quality": 3,
    }  # fmt: skip
    # what nobody said about the sound of a play isn't made up, and an app can't be renamed
    assert (shown["Laptop"]["mostly"], shown["Laptop"]["converted_plays"]) == (None, None)
    assert (shown["DSub"]["device_id"], shown["DSub"]["type"], shown["DSub"]["last_active_at"]) == (None, "external", None)  # fmt: skip
    [app] = found["sign_ins"]
    assert (app["name"], app["app"], app["last_used_at"] is not None) == ("Car", "DSub", True)
    assert idle.id is not None


def test_what_was_sent_to_each(world: World, db: Session) -> None:
    found = data(page(world.api), "traffic")
    # 6 of 8 MB went to the phone, 5 of 8 converted, 6 of 8 remote; 1 is an estimate
    assert totals(found["total"]) == {"bytes": 8 * MB, "converted_share": 62.5, "remote_share": 75.0}
    assert [(c["known"], c["total"]) for c in found["total"]["coverage"] if c["key"] == "bytes"] == [(7 * MB, 8 * MB)]  # fmt: skip
    assert values(found["by_device"], "bytes") == {"Pixel": 6 * MB, "Car": 2 * MB}
    assert values(found["by_type"], "bytes") == {"Phone": 6 * MB, "External app": 2 * MB}
    devices.remove(db, world.phone)
    db.commit()
    after = page(world.api)
    assert values(data(after, "traffic")["by_device"], "bytes") == {"Removed device": 6 * MB, "Car": 2 * MB}
    # these plays were told without the device's name, so only the player is known, not on what it ran
    listening = data(after, "listening")
    assert values(listening["by_device"], "plays")["Sonara's website"] == 3 and "Pixel" not in json.dumps(
        after
    )
    assert values(listening["by_type"], "plays")["Not known"] == 4


def test_nobody_elses(world: World, db: Session) -> None:
    mine = json.dumps(page(world.api))
    assert SECRET not in mine and str(world.ben.id) not in mine
    boss = json.dumps(page(world.admin))  # not for an administrator, either
    assert "Pixel" not in boss and "DSub" not in boss and SECRET not in boss
    # asking for somebody's device by its id finds nothing
    asked = {"dataset": "devices", "metrics": ["plays"], "period": {"preset": "last_7"},
             "filters": {"field": "device", "op": "eq", "value": f"d:{world.phone.id}"}}  # fmt: skip
    assert totals(world.api.post(f"{URL}/query", json=asked).json())["plays"] == 3
    assert totals(world.admin.post(f"{URL}/query", json=asked).json())["plays"] in (0, None)


def test_the_songs_behind_a_row(world: World) -> None:
    def songs(*leaves: dict[str, Any], any_: bool = False, status: int = 200) -> Any:
        node = {"any" if any_ else "all": list(leaves)}
        body = {"dataset": "devices", "period": {"preset": "last_7"}, "filters": node, "limit": 10}
        response = world.api.post(f"{URL}/items", json=body)
        assert response.status_code == status, response.text
        if status != 200:
            return response.json()["error"]["code"]
        return {i["title"]: i["values"]["plays"] for i in response.json()["items"]}

    def leaf(field: str, value: Any, op: str = "eq") -> dict[str, Any]:
        return {"field": field, "op": op, "value": value}

    assert songs(leaf("type", "mobile")) == {"Alpha": 3}
    assert songs(leaf("type", "mobile"), leaf("quality", "transcoded")) == {"Alpha": 1}
    assert songs(leaf("type", ["browser", "removed"], "in")) == {"Beta": 2}
    assert songs(leaf("source", "radio")) == {}
    # "on the phone or converted" is no list of values the reader can narrow by: refused, not answered wrong
    either = (leaf("source", "mix"), leaf("device", f"d:{world.laptop.id}"))
    assert songs(*either, any_=True, status=422) == "validation_error"


def test_a_row_leads_to_its_songs(world: World) -> None:
    """Every row's drill filter gives exactly the plays the row counts."""
    answer = data(page(world.api), "listening")
    for part in ("by_device", "by_type", "by_group", "by_quality", "by_source", "by_network"):
        for row in answer[part]["rows"]:
            body = {
                "dataset": "devices",
                "period": {"preset": "last_7"},
                "filters": row["drill"],
                "limit": 50,
            }
            response = world.api.post(f"{URL}/items", json=body)
            assert response.status_code == 200, (part, row["keys"], response.text)
            assert sum(i["values"]["plays"] for i in response.json()["items"]) == row["values"]["plays"]["value"], part  # fmt: skip


def test_renaming_shows_at_once(world: World, db: Session) -> None:
    asked = InsightsQuery(
        dataset="devices", metrics=["plays"], dimensions=["device"], period=Period(preset="last_7")
    )
    from sonara.services.insights.query import engine

    assert "Pixel" in json.dumps(engine.answer(Context(db, world.ana), asked))
    answer = world.api.patch(f"/api/v1/devices/{world.phone.id}", json={"name": "Old Pixel", "group_name": "Drawer"})  # fmt: skip
    assert answer.status_code == 200, answer.text
    db.expire_all()
    assert "Old Pixel" in json.dumps(engine.answer(Context(db, world.ana), asked))


def test_somebody_new(app: Any, client: TestClient, db: Session) -> None:
    complete_setup(client)
    put_group(db, "insights", {"meter_local_streams": False})
    h.make_user(db, "cleo")
    found = page(login(TestClient(app), "cleo", h.PASSWORD))
    assert [found[s]["status"] for s in ("devices", "listening", "traffic")] == ["empty"] * 3
    assert [limit["code"] for limit in data(found, "limits")] == ["playback_not_per_device", "not_counted"]


def test_a_restricted_person(app: Any, client: TestClient, db: Session) -> None:
    """Their own plays count, also of what they may no longer open; the song's name isn't given away."""
    complete_setup(client)
    dora = h.make_user(db, "dora", role="restricted", hide_explicit=True)
    tablet = h.make_device(db, dora, "Tablet", "tablet")
    secret = h.song(db, f"{SECRET} song", artist="A", explicit=True)
    clean = h.song(db, "Clean", artist="A")
    h.listen(db, dora, *(h.Listen(t, at(1, 8 + n), 180_000, more={"device_id": tablet.id}) for n, t in enumerate((secret, clean, clean))))  # fmt: skip
    api = login(TestClient(app), "dora", h.PASSWORD)
    assert values(data(page(api), "listening")["by_device"], "plays") == {"Tablet": 3}
    body = {"dataset": "devices", "period": {"preset": "last_7"}, "limit": 10}
    items = api.post(f"{URL}/items", json=body).json()
    assert [(i["title"], i["values"]["plays"]) for i in items["items"]] == [("Clean", 2)] and items[
        "hidden"
    ] == 1
    assert SECRET not in json.dumps([items, page(api)])
