"""The Visualizer on the pages of playlists, Collections, Blends and Time Machine (Phase 44): one rule per thing, whose it is
and who sees it, and the colors that fit. What needs the rules (builder S1) or the colors of covers (S2) runs once they are
part of this server; until then the answers say so."""

from __future__ import annotations

import io
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from importlib.util import find_spec
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artwork,
    Permission,
    Role,
    TimeMachineChapter,
    TimeMachineEra,
    TimeMachineImage,
    User,
    VisualizerRule,
)
from sonara.services.visualizer import neighbors
from tests import timemachine_helpers as tm
from tests import visualizer_helpers as v
from tests.blend_helpers import make_blend
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration
VIZ = "/api/v1/visualizer"


def _here(name: str) -> bool:
    return find_spec(f"sonara.services.visualizer.{name}") is not None


needs_rules = pytest.mark.skipif(not _here("rules"), reason="the Visualizer's rules (builder S1) aren't here")
needs_palettes = pytest.mark.skipif(not _here("palettes"), reason="colors of covers (builder S2) aren't here")


class World:
    """Ana and Ben with a playlist, a Collection and a Blend of Ana's, and an era and a chapter of hers."""

    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.ana_user, self.ben_user = v.make_user(db, "ana"), v.make_user(db, "ben")
        self.ana, self.ben = v.as_user(app, "ana"), v.as_user(app, "ben")
        self.playlist = self._made("/api/v1/playlists", {"name": "Late nights"})
        self.collection = self._made("/api/v1/collections", {"kind": "custom", "name": "Sea songs"})
        self.blend = str(make_blend(db, self.ana_user, name="Kitchen").id)
        era = TimeMachineEra(user_id=self.ana_user.id, start_day=date(2025, 3, 1), end_day=date(2025, 5, 31),
                             title="Synthwave era", origin="user", status="accepted")  # fmt: skip
        chapter = TimeMachineChapter(user_id=self.ana_user.id, title="Lisbon", start_day=date(2025, 3, 1))
        db.add_all([era, chapter])
        db.commit()
        self.era, self.chapter = str(era.id), str(chapter.id)

    def _made(self, url: str, body: dict[str, Any]) -> str:
        r = self.ana.post(url, json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def all(self) -> list[tuple[str, str, str]]:
        return [("playlist", self.playlist, "Late nights"), ("collection", self.collection, "Sea songs"),
                ("blend", self.blend, "Kitchen"), ("era", self.era, "Synthwave era"),
                ("chapter", self.chapter, "Lisbon")]  # fmt: skip


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


def look(api: ApiClient, kind: str, ident: str) -> dict[str, Any]:
    r = api.get(f"{VIZ}/for/{kind}/{ident}")
    assert r.status_code == 200, r.text
    return dict(r.json())


def use(api: ApiClient, kind: str, ident: str, status: int = 200, enabled: bool = True, **action: Any) -> dict[str, Any]:  # fmt: skip
    r = api.put(f"{VIZ}/for/{kind}/{ident}", json={"action": action, "enabled": enabled})
    assert r.status_code == status, r.text
    return dict(r.json())


# --- who sees what ------------------------------------------------------------------------------------------------------------


def test_only_what_somebody_can_see(world: World) -> None:
    for kind, ident, name in world.all():
        found = look(world.ana, kind, ident)
        assert (found["kind"], found["id"], found["name"]) == (kind, ident, name)
        assert found["rule"] is None and found["other_rules"] == 0
        assert found["rules_available"] is _here("rules")
        for other in (world.ben, world.admin):
            assert other.get(f"{VIZ}/for/{kind}/{ident}").status_code == 404, kind
            sent = {"action": {"preset": "builtin:aurora"}}
            assert other.put(f"{VIZ}/for/{kind}/{ident}", json=sent).status_code == 404, kind
    assert world.ana.get(f"{VIZ}/for/playlist/{uuid.uuid4()}").status_code == 404
    assert world.ana.get(f"{VIZ}/for/track/{uuid.uuid4()}").status_code == 422


def test_who_may_and_when_its_off(world: World) -> None:
    db, url = world.db, f"{VIZ}/for/playlist/{world.playlist}"
    sent = {"action": {"preset": "builtin:aurora"}}
    with TestClient(world.app) as nobody:
        assert nobody.get(url).status_code == 401
        key = v.api_key(world.ana, "visualizer:read")
        assert nobody.get(url, headers=key).status_code == 403
        assert nobody.put(url, json=sent, headers=key).status_code == 403
    role = db.scalar(select(Role).where(Role.code == "user"))
    assert role is not None
    before = list(role.permissions)
    role.permissions = [p for p in before if p.code != "visualizer.use"]
    db.commit()
    assert world.ana.get(url).status_code == 200
    assert world.ana.put(url, json=sent).status_code == 403 and world.ana.delete(url).status_code == 403
    role.permissions = before
    db.commit()
    # Time Machine is off for this person: its eras aren't there, playlists are
    tm.set_prefs(db, world.ana_user, enabled=False)
    off = world.ana.get(f"{VIZ}/for/era/{world.era}")
    assert off.status_code == 409 and off.json()["error"]["code"] == "timemachine_disabled"
    assert world.ana.get(url).status_code == 200
    v.set_settings(db, enabled=False)
    assert world.ana.get(url).json()["error"]["code"] == "visualizer_disabled"
    assert db.scalar(select(Permission).where(Permission.code == "visualizer.use")) is not None


@pytest.mark.skipif(_here("rules"), reason="the rules are here")
def test_without_rules_nothing_pretends(world: World) -> None:
    refused = world.ana.put(
        f"{VIZ}/for/playlist/{world.playlist}", json={"action": {"preset": "builtin:aurora"}}
    )
    assert refused.status_code == 409 and refused.json()["error"]["details"]["reason"] == "not_available"
    assert world.ana.delete(f"{VIZ}/for/playlist/{world.playlist}").status_code == 409
    assert world.db.scalars(select(VisualizerRule)).all() == []


# --- the rule -------------------------------------------------------------------------------------------------------------------


@needs_rules
def test_one_rule_per_thing(world: World) -> None:
    db = world.db
    general = world.ana.post(
        f"{VIZ}/rules", json={"conditions": {"all": []}, "action": {"preset": "builtin:minimal"}}
    )
    assert general.status_code == 201, general.text
    for kind, ident, name in world.all():
        made = use(world.ana, kind, ident, preset="builtin:aurora", intensity=0.5)
        rule = made["rule"]
        assert rule["name"] == name and rule["enabled"] is True and rule["preset"] == "Aurora"
        assert rule["preset_preview_url"] and rule["problem"] is None and rule["collection"] is None
        assert "Aurora" in rule["then"]
        # again: the same rule does something else
        again = use(world.ana, kind, ident, palette="artwork", enabled=False)["rule"]
        assert again["id"] == rule["id"] and again["enabled"] is False and again["preset"] is None
        assert again["action"].get("palette") == "artwork" and "preset" not in {
            k for k, a in again["action"].items() if a
        }
        assert look(world.ana, kind, ident)["rule"]["id"] == rule["id"]
    db.expire_all()
    rows = list(db.scalars(select(VisualizerRule).order_by(VisualizerRule.position)))
    # what is about one thing comes before what is about everything
    assert len(rows) == 6 and rows[-1].conditions == {"all": []}
    assert {r.user_id for r in rows} == {world.ana_user.id}
    assert rows[-2].conditions == neighbors.conditions("playlist", uuid.UUID(world.playlist))
    # gone, and only this one
    assert world.ana.delete(f"{VIZ}/for/playlist/{world.playlist}").status_code == 204
    assert look(world.ana, "playlist", world.playlist)["rule"] is None
    assert world.ana.delete(f"{VIZ}/for/playlist/{world.playlist}").status_code == 404
    db.expire_all()
    assert len(db.scalars(select(VisualizerRule)).all()) == 5


@needs_rules
def test_a_rule_somebody_extended_is_theirs(world: World) -> None:
    """A page only takes over the rule that says nothing but "played from this"."""
    playlist = {"field": "playlist", "op": "is", "value": [world.playlist]}
    evening = {"all": [playlist, {"field": "time", "op": "between", "value": ["20:00", "23:00"]}]}
    r = world.ana.post(f"{VIZ}/rules", json={"conditions": evening, "action": {"preset": "builtin:minimal"}})
    assert r.status_code == 201, r.text
    found = look(world.ana, "playlist", world.playlist)
    assert found["rule"] is None and found["other_rules"] == 1
    use(world.ana, "playlist", world.playlist, preset="builtin:aurora")
    found = look(world.ana, "playlist", world.playlist)
    assert found["rule"]["preset"] == "Aurora" and found["other_rules"] == 1


@needs_rules
def test_what_a_rule_cant_do(world: World) -> None:
    db, theirs = world.db, v.make_preset(world.db, world.ben_user, "Private one")
    playlist = world.playlist
    for action in ({}, {"preset": "builtin:nothing"}, {"preset": f"preset:{theirs.id}"}, {"intensity": 9},
                   {"preset": "builtin:aurora", "collection": str(uuid.uuid4())}, {"run": "rm -rf /"},
                   {"palette": "custom"}, {"preset": ["builtin:aurora"]}):  # fmt: skip
        r = world.ana.put(f"{VIZ}/for/playlist/{playlist}", json={"action": action})
        assert r.status_code == 422, (action, r.text)
    big = {"action": {"preset": "x" * 100_000}}
    assert world.ana.put(f"{VIZ}/for/playlist/{playlist}", json=big).status_code == 413
    assert db.scalars(select(VisualizerRule)).all() == []
    # the playlist is gone: its rule can still be taken away
    use(world.ana, "playlist", playlist, preset="builtin:aurora")
    assert world.ana.delete(f"/api/v1/playlists/{playlist}").status_code in (200, 204)
    assert world.ana.get(f"{VIZ}/for/playlist/{playlist}").status_code == 404
    assert world.ana.delete(f"{VIZ}/for/playlist/{playlist}").status_code == 204


@needs_rules
def test_a_preset_that_is_gone_is_said(world: World) -> None:
    mine = v.make_preset(world.db, world.ana_user, "Night")
    use(world.ana, "blend", world.blend, preset=f"preset:{mine.id}")
    assert world.ana.delete(f"{VIZ}/presets/preset:{mine.id}").status_code == 204
    rule = look(world.ana, "blend", world.blend)["rule"]
    assert rule["problem"] == "missing" and rule["preset"] is None


# --- colors ---------------------------------------------------------------------------------------------------------------------


def _cover(db: Session, album: Album, *colors: str) -> None:
    row = Artwork(sha256=uuid.uuid4().bytes * 2, mime_type="image/webp", width=600, height=600, source="user",
                  storage_path=f"test/{uuid.uuid4()}.webp",
                  dominant_colors={"primary": colors[0], "vivid": colors[1], "palette": list(colors)})  # fmt: skip
    db.add(row)
    db.flush()
    album.artwork_id = row.id


def test_colors_of_an_era_are_those_of_its_albums(world: World) -> None:
    db = world.db
    assert look(world.ana, "era", world.era)["colors"] == {
        "basis": "none",
        "primary": None,
        "vivid": None,
        "palette": [],
    }
    first, second, late = (tm.make_album(db, title, "Artist") for title in ("Most", "Less", "Later"))
    _cover(db, first, "#101010", "#ff0000", "#222222")
    _cover(db, second, "#202020", "#00ff00")
    _cover(db, late, "#303030", "#0000ff")
    songs = [tm.make_track(db, f"Song {n}", album=album) for n, album in enumerate((first, second, late))]
    spring = datetime(2025, 4, 1, 18, tzinfo=UTC)
    plays = [tm.Play(spring + timedelta(hours=n), songs[0]) for n in range(5)]
    plays += [tm.Play(spring + timedelta(days=1, hours=n), songs[1]) for n in range(2)]
    plays += [tm.Play(datetime(2025, 9, 1, 12 + n, tzinfo=UTC), songs[2]) for n in range(9)]
    tm.seed_events(db, world.ana_user, plays)
    colors = look(world.ana, "era", world.era)["colors"]
    assert colors["basis"] == "covers" and colors["primary"] == "#101010" and colors["vivid"] == "#ff0000"
    assert colors["palette"] == ["#ff0000", "#00ff00", "#101010", "#202020", "#222222"]
    # a chapter that goes on until now has the album of the summer too, and it's the one played most
    assert look(world.ana, "chapter", world.chapter)["colors"]["vivid"] == "#0000ff"


def test_colors_of_a_chapter_are_those_of_its_picture(world: World) -> None:
    db = world.db
    out = io.BytesIO()
    Image.new("RGB", (80, 80), "#c02040").save(out, "PNG")
    sent = {"file": ("photo.png", out.getvalue(), "application/octet-stream")}
    image = world.ana.post("/api/v1/timemachine/images", files=sent)
    assert image.status_code == 201, image.text
    row = db.get(TimeMachineChapter, uuid.UUID(world.chapter))
    assert row is not None
    row.image_id = uuid.UUID(image.json()["id"])
    db.commit()
    colors = look(world.ana, "chapter", world.chapter)["colors"]
    assert colors["basis"] == "artwork"
    red, green, blue = (int(colors["primary"][i : i + 2], 16) for i in (1, 3, 5))
    assert abs(red - 0xC0) < 12 and abs(green - 0x20) < 12 and abs(blue - 0x40) < 12
    # the file is gone: not an error, the albums of the time (here none)
    from sonara.services.timemachine import images

    stored = db.get(TimeMachineImage, row.image_id)
    assert stored is not None
    images.file_path(stored).unlink()
    assert look(world.ana, "chapter", world.chapter)["colors"]["basis"] == "none"


@needs_palettes
def test_colors_of_a_blends_cover(world: World) -> None:
    from sonara.models import Blend

    db, blend = world.db, world.db.get(Blend, uuid.UUID(world.blend))
    assert blend is not None
    assert look(world.ana, "blend", world.blend)["colors"]["basis"] == "none"
    cover = Artwork(sha256=uuid.uuid4().bytes * 2, mime_type="image/webp", width=600, height=600, source="user",
                    storage_path=f"test/{uuid.uuid4()}.webp",
                    dominant_colors={"primary": "#123456", "vivid": "#abcdef", "palette": ["#123456", "#abcdef"]})  # fmt: skip
    db.add(cover)
    db.flush()
    blend.artwork_id = cover.id
    db.commit()
    assert look(world.ana, "blend", world.blend)["colors"] == {
        "basis": "artwork", "primary": "#123456", "vivid": "#abcdef", "palette": ["#123456", "#abcdef"]}  # fmt: skip


@pytest.mark.skipif(_here("palettes"), reason="colors of covers are here")
def test_colors_nobody_can_say_are_null(world: World) -> None:
    for kind, ident in (
        ("playlist", world.playlist),
        ("collection", world.collection),
        ("blend", world.blend),
    ):
        assert look(world.ana, kind, ident)["colors"] is None


def test_broken_colors_are_left_out() -> None:
    mixed = neighbors._mixed("covers", [None, {}, {"palette": ["red", 7, "#GGGGGG"]}, {"vivid": "#ABCDEF"},
                                        {"primary": "url(x)", "palette": ["#112233"]}])  # fmt: skip
    assert mixed.palette == ["#abcdef", "#112233"] and mixed.vivid == "#abcdef" and mixed.primary == "#abcdef"
    assert json.dumps(neighbors._mixed("covers", [{"palette": None}]).palette) == "[]"


def test_everybody_has_their_own(world: World) -> None:
    """Nothing of one person's reaches another through a thing both can see."""
    db = world.db
    r = world.ana.patch(f"/api/v1/playlists/{world.playlist}", json={"visibility": "authenticated"})
    assert r.status_code == 200, r.text
    if _here("rules"):
        use(world.ana, "playlist", world.playlist, preset="builtin:aurora")
    seen = look(world.ben, "playlist", world.playlist)
    assert seen["name"] == "Late nights" and seen["rule"] is None and seen["other_rules"] == 0
    if _here("rules"):
        use(world.ben, "playlist", world.playlist, preset="builtin:minimal")
        assert look(world.ana, "playlist", world.playlist)["rule"]["preset"] == "Aurora"
        owners = set(
            db.scalars(select(User.username).join(VisualizerRule, VisualizerRule.user_id == User.id))
        )
        assert owners == {"ana", "ben"}
