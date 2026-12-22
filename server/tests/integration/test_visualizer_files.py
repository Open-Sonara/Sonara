"""Sonara Visualizer (Phase 44), presets in and out: copies, files of Sonara's own and of other programs, pictures with
their files, and who may open what."""

from __future__ import annotations

import base64
import io
import json
import uuid
from copy import deepcopy
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import User, VisualizerImage, VisualizerPreset
from sonara.services.visualizer import catalog, documents, images, refs, registry, tick
from tests import visualizer_helpers as v
from tests.helpers import ApiClient, complete_setup
from tests.visualizer_helpers import API, document

pytestmark = pytest.mark.integration


class World:
    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))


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


def _png(width: int = 8, height: int = 8, color: str = "#1f7a6d", kind: str = "PNG", **more: Any) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), color).save(out, kind, **more)
    return out.getvalue()


def _upload(api: ApiClient, data: bytes, kind: str = "texture", name: str = "photo.png") -> Any:
    return api.post(f"{API}/images", files={"file": (name, data, "image/png")}, data={"kind": kind})


def _import(api: ApiClient, value: Any, **more: Any) -> Any:
    return api.post(f"{API}/presets/import", json={"document": value, **more})


def _with_image(asset: str, name: str = "With a picture") -> dict[str, Any]:
    kind, spec = v.layer_with("image")
    out = document(name)
    out["scene"]["layers"].append({"id": "picture", "type": kind.type, "params": {spec["key"]: asset}})
    return out


def _files(user: User) -> list[str]:
    folder = images.images_dir() / str(user.id)
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


# --- pictures ---------------------------------------------------------------------------------------------------------------


def test_a_picture_is_kept_small_and_without_its_past(world: World) -> None:
    exif = Image.Exif()
    exif[0x010F] = "Secret camera"
    made = _ok(_upload(world.ana, _png(3000, 1500, kind="JPEG", exif=exif), name="IMG_2041.jpg"), 201)
    assert (made["width"], made["height"], made["kind"], made["used"]) == (2048, 1024, "texture", False)
    assert made["asset"] == f"asset:{made['id']}" and "IMG_2041" not in json.dumps(made)
    opened = world.ana.get(made["url"])
    assert opened.status_code == 200 and opened.headers["content-type"] == "image/webp"
    assert (
        opened.headers["cache-control"].startswith("private")
        and opened.headers["x-content-type-options"] == "nosniff"
    )
    picture = Image.open(io.BytesIO(opened.content))
    assert picture.format == "WEBP" and not picture.getexif() and b"Secret camera" not in opened.content
    again = world.ana.client.get(made["url"], headers={"If-None-Match": opened.headers["etag"]})
    assert again.status_code == 304 and not again.content
    small = _ok(_upload(world.ana, _png(1600, 900), "preview"), 201)
    assert (small["width"], small["height"]) == (640, 360)
    listed = _ok(world.ana.get(f"{API}/images"))
    assert [i["id"] for i in listed["items"]] == [small["id"], made["id"]] and listed["textures"] == 1
    assert listed["limit"] == 200 and listed["bytes"] == made["bytes"] + small["bytes"]
    assert [i["id"] for i in _ok(world.ana.get(f"{API}/images", params={"kind": "preview"}))["items"]] == [
        small["id"]
    ]


def test_the_same_picture_is_kept_once(world: World) -> None:
    first, second = (_ok(_upload(world.ana, _png()), 201) for _ in range(2))
    assert first["id"] == second["id"] and len(_files(world.users["ana"])) == 1
    theirs = _ok(_upload(world.ben, _png()), 201)
    assert theirs["id"] != first["id"]  # who has the same one is nobody's business


@pytest.mark.parametrize(
    "data",
    [b"", b"GIF89a", b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
     b"\x89PNG\r\n\x1a\n" + b"\x00" * 200, _png()[:60]],
    ids=["nothing", "half a gif", "svg", "broken", "cut off"],
)  # fmt: skip
def test_what_is_no_picture(world: World, data: bytes) -> None:
    _fails(_upload(world.ana, data), 422, "validation_error")
    assert _files(world.users["ana"]) == []


def test_pictures_that_are_too_large(world: World) -> None:
    error = _fails(_upload(world.ana, b"\x00" * (images.MAX_BYTES + 200_000)), 413, "payload_too_large")
    assert error["details"]["max_bytes"] >= images.MAX_BYTES
    bomb = io.BytesIO()
    Image.new("1", (30_000, 30_000)).save(bomb, "PNG")  # 900 million dots in a few kilobytes
    _fails(_upload(world.ana, bomb.getvalue()), 422, "validation_error")
    assert _fails(_upload(world.ana, _png(), "wallpaper"), 422, "validation_error")
    v.set_settings(world.db, max_images=1)
    _ok(_upload(world.ana, _png()), 201)
    assert _fails(_upload(world.ana, _png(color="#ff0000")), 409, "conflict")["details"]["limit"] == 1
    _ok(_upload(world.ana, _png(color="#ff0000"), "preview"), 201)  # these count for themselves


def test_who_opens_a_picture(world: World) -> None:
    made = _ok(_upload(world.ana, _png()), 201)
    ref = _ok(world.ana.post(f"{API}/presets", json={"document": _with_image(made["asset"])}), 201)["preset"][
        "ref"
    ]
    assert _ok(world.ana.get(f"{API}/images"))["items"][0]["used"] is True
    for api in (world.ben, world.admin):
        _fails(api.get(made["url"]), 404, "not_found")
    # nobody uses somebody else's picture, also not when they know its id
    _fails(
        world.ben.post(f"{API}/presets", json={"document": _with_image(made["asset"])}),
        422,
        "validation_error",
    )
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "visibility": "server"}))
    assert world.ben.get(made["url"]).status_code == 200
    _fails(world.ben.delete(made["url"]), 404, "not_found")
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 2, "visibility": "private"}))
    _fails(world.ben.get(made["url"]), 404, "not_found")
    _fails(world.ana.get(f"{API}/images/{uuid.uuid4()}"), 404, "not_found")
    key = v.api_key(world.ana, registry.SCOPE)
    with TestClient(world.app, base_url="http://testserver") as raw:
        assert raw.get(made["url"], headers=key).status_code == 403
        assert raw.get(made["url"]).status_code == 401


def test_a_picture_in_use_stays(world: World) -> None:
    made = _ok(_upload(world.ana, _png()), 201)
    ref = _ok(world.ana.post(f"{API}/presets", json={"document": _with_image(made["asset"])}), 201)["preset"][
        "ref"
    ]
    assert _fails(world.ana.delete(made["url"]), 409, "conflict")["details"]["reason"] == "in_use"
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "document": document()}))
    _ok(world.ana.delete(made["url"]), 204)
    assert _files(world.users["ana"]) == [] and _ok(world.ana.get(f"{API}/images"))["items"] == []


def test_the_picture_lists_show(world: World) -> None:
    preview = _ok(_upload(world.ana, _png(), "preview"), 201)
    texture = _ok(_upload(world.ana, _png()), 201)
    ref = _ok(world.ana.post(f"{API}/presets", json={"document": document()}), 201)["preset"]["ref"]
    url = f"{API}/presets/{ref}"
    _fails(
        world.ana.patch(url, json={"version": 1, "preview_image_id": texture["id"]}), 422, "validation_error"
    )
    _fails(
        world.ana.patch(url, json={"version": 1, "preview_image_id": str(uuid.uuid4())}),
        422,
        "validation_error",
    )
    saved = _ok(world.ana.patch(url, json={"version": 1, "preview_image_id": preview["id"]}))["preset"]
    assert saved["preview_url"] == preview["url"]
    assert (
        _ok(world.ana.patch(url, json={"version": 2, "name": "Other"}))["preset"]["preview_url"]
        == preview["url"]
    )
    assert (
        _ok(world.ana.patch(url, json={"version": 3, "preview_image_id": None}))["preset"]["preview_url"]
        is None
    )


def test_pictures_nobody_uses_go(world: World) -> None:
    loose, used, preview = (_ok(_upload(world.ana, _png(color=c), k), 201)
                            for c, k in (("#111111", "texture"), ("#222222", "texture"), ("#333333", "preview")))  # fmt: skip
    ref = _ok(world.ana.post(f"{API}/presets", json={"document": _with_image(used["asset"])}), 201)["preset"][
        "ref"
    ]
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "preview_image_id": preview["id"]}))

    def later(days: int) -> set[str]:
        tick.run(now=utcnow() + timedelta(days=days))
        world.db.expire_all()
        return {str(i) for i in world.db.scalars(select(VisualizerImage.id))}

    assert later(0) == {loose["id"], used["id"], preview["id"]}  # somebody may still be at it
    assert later(2) == {used["id"], preview["id"]} and len(_files(world.users["ana"])) == 2
    _ok(world.ana.delete(f"{API}/presets/{ref}"), 204)
    assert later(4) == {used["id"], preview["id"]}  # the recycle bin still has the preset


def test_pictures_of_a_guest_and_an_account_that_goes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services import accounts

    _ok(_upload(world.ana, _png()), 201)
    ana = world.users["ana"]
    assert len(_files(ana)) == 1
    admin = world.db.scalars(select(User).where(User.id.not_in([u.id for u in world.users.values()]))).one()
    accounts.delete_user(world.db, world.db.get_one(User, ana.id), actor=admin)
    world.db.commit()
    assert _files(ana) == []
    guest = v.demo_guest(world.app, monkeypatch)
    _fails(_upload(guest, _png()), 403, "demo_restricted")
    _fails(_import(guest, document()), 403, "demo_restricted")


# --- files ------------------------------------------------------------------------------------------------------------------


def test_a_preset_goes_out_and_comes_back_the_same(world: World) -> None:
    value = v.with_picture(document("Aurora/../Night: “ä”"))
    done = _ok(_import(world.ana, value), 201)
    preset = done["preset"]
    assert preset["origin"] == "import" and preset["requirements"]["images"] == 1
    (asset,) = documents.asset_ids(preset["document"])
    assert world.ana.get(f"{API}/images/{asset}").status_code == 200
    answer = world.ana.get(f"{API}/presets/{preset['ref']}/export")
    assert answer.status_code == 200 and answer.headers["content-type"] == "application/json"
    assert (
        answer.headers["content-disposition"]
        == 'attachment; filename="aurora-night-a.sonara-visualizer.json"'
    )
    file = answer.json()
    text = answer.text
    assert refs.preset_id(preset["ref"]) and str(refs.preset_id(preset["ref"])) not in text
    assert str(asset) not in text and "asset:" in text and str(world.users["ana"].id) not in text
    assert len(file["assets"]) == 1 and file["assets"][0]["mime"] == "image/webp"
    theirs = _ok(_import(world.ben, file), 201)["preset"]
    (copy,) = documents.asset_ids(theirs["document"])
    assert copy != asset and world.ben.get(f"{API}/images/{copy}").status_code == 200

    def plain(document: dict[str, Any]) -> str:
        return json.dumps(document, sort_keys=True)

    assert plain(theirs["document"]).replace(str(copy), "x") == plain(preset["document"]).replace(
        str(asset), "x"
    )
    back = world.ben.get(f"{API}/presets/{theirs['ref']}/export").json()
    assert back == file


def _using(*assets: str) -> dict[str, Any]:
    kind, spec = v.layer_with("image")
    out = document("Many pictures")
    out["scene"]["layers"] += [
        {"id": f"picture-{n}", "type": kind.type, "params": {spec["key"]: asset}}
        for n, asset in enumerate(assets)
    ]
    return out


def test_a_preset_names_as_many_pictures_as_a_file_carries(world: World) -> None:
    most = catalog.catalog().limits["assets"]
    made = [_ok(_upload(world.ana, _png(color=f"#{n:02x}7a6d")), 201)["asset"] for n in range(most + 1)]
    error = _fails(
        world.ana.post(f"{API}/presets", json={"document": _using(*made)}), 422, "validation_error"
    )
    said = [line for lines in error["details"]["fields"].values() for line in lines]
    assert any("one picture too many" in line for line in said), error
    # The same picture again counts once, and so every copy and export of it fits into a file.
    _ok(world.ana.post(f"{API}/presets", json={"document": _using(*made[:most], made[0])}), 201)


def test_an_export_that_has_to_make_pictures_smaller_waits_its_turn(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    noise = Image.effect_noise((512, 512), 90).convert("RGB")
    data = io.BytesIO()
    noise.save(data, "PNG")
    asset = _ok(_upload(world.ana, data.getvalue()), 201)["asset"]
    preset = _ok(world.ana.post(f"{API}/presets", json={"document": _using(asset)}), 201)["preset"]
    monkeypatch.setitem(catalog.catalog().limits, "asset_bytes", 4_000)
    monkeypatch.setattr(images, "_SHRINK_WAIT", 0.05)
    for _ in range(2):  # two other exports are making theirs smaller
        assert images._SHRINKING.acquire(timeout=1)
    try:
        error = _fails(world.ana.get(f"{API}/presets/{preset['ref']}/export"), 429, "rate_limited")
        assert error["details"]["retry_after_s"] > 0
    finally:
        images._SHRINKING.release()
        images._SHRINKING.release()
    file = _ok(world.ana.get(f"{API}/presets/{preset['ref']}/export"))
    (picture,) = file["assets"]
    smaller = Image.open(io.BytesIO(base64.b64decode(picture["data"])))
    # Steps that could not be near 4 KB were never made: only the last one, the smallest.
    assert max(smaller.size) == 256


def test_a_builtin_one_as_a_file(world: World) -> None:
    ref = catalog.default_ref()
    file = world.ana.get(f"{API}/presets/{ref}/export").json()
    assert file == catalog.builtin_documents()[ref.partition(":")[2]]
    assert _ok(_import(world.ana, file, name="Mine"), 201)["preset"]["name"] == "Mine"


def test_what_a_file_is_before_it_is_kept(world: World) -> None:
    value = v.foreign(v.with_picture())
    said = _ok(world.ana.post(f"{API}/presets/check", json={"document": value}))
    assert said["name"] == "With a picture" and said["requirements"]["images"] == 1
    assert "dropped" in {n["code"] for n in said["notes"]} and said["flashing"] in ("none", "mild", "strong")
    assert world.db.scalar(select(func.count()).select_from(VisualizerPreset)) == 0
    assert _files(world.users["ana"]) == []
    broken = v.with_picture()
    broken["assets"][0]["data"] = base64.b64encode(b"<svg/>").decode()
    _fails(_import(world.ana, broken), 422, "validation_error")
    assert _files(world.users["ana"]) == [] and world.db.scalar(select(func.count(VisualizerImage.id))) == 0


@pytest.mark.parametrize(
    "name", [n for n in v.HOSTILE if n not in ("pictures smuggled in", "an infinite number")]
)
def test_files_nobody_may_bring(world: World, name: str) -> None:
    # as bytes: some of them can't be written as JSON any other way
    body = json.dumps({"document": v.HOSTILE[name]}).encode()
    headers = {"X-CSRF-Token": world.ana.csrf or "", "Content-Type": "application/json"}
    for path in ("presets/import", "presets/check"):
        answer = world.ana.client.post(f"{API}/{path}", content=body, headers=headers)
        assert answer.status_code == 422, (path, answer.text)
    assert world.db.scalar(select(func.count()).select_from(VisualizerPreset)) == 0


def test_a_preset_of_another_program_keeps_its_file(world: World) -> None:
    source = "void mainImage(out vec4 c, in vec2 p) { c = vec4(0.); } // ünï\n"
    done = _ok(_import(world.ana, document("Shader"), source_format="shadertoy", source_text=source), 201)[
        "preset"
    ]
    assert done["source_format"] == "shadertoy" and "source_text" not in done
    url = f"{API}/presets/{done['ref']}"
    answer = world.ana.get(f"{url}/export", params={"format": "original"})
    assert answer.content == source.encode() and "attachment" in answer.headers["content-disposition"]
    assert "html" not in answer.headers["content-type"]
    # it stays what it was, also when the preset changes, and goes along with a copy
    _ok(world.ana.patch(url, json={"version": 1, "document": document("Shader 2")}))
    copy = _ok(world.ana.post(f"{url}/copy"), 201)["preset"]["ref"]
    assert (
        world.ana.get(f"{API}/presets/{copy}/export", params={"format": "original"}).content
        == source.encode()
    )
    own = _ok(world.ana.post(f"{API}/presets", json={"document": document()}), 201)["preset"]["ref"]
    _fails(world.ana.get(f"{API}/presets/{own}/export", params={"format": "original"}), 404, "not_found")
    _fails(_import(world.ana, document(), source_format="shadertoy"), 422, "validation_error")
    _fails(_import(world.ana, document(), source_format="winamp", source_text="x"), 422, "validation_error")
    large = "x" * (registry.MAX_SOURCE_TEXT + 1)
    _fails(_import(world.ana, document(), source_format="isf", source_text=large), 422, "validation_error")


def test_a_key_takes_files_but_brings_none(world: World) -> None:
    key = v.api_key(world.ana, registry.SCOPE)
    ref = catalog.default_ref()
    with TestClient(world.app, base_url="http://testserver") as raw:
        assert raw.get(f"{API}/presets/{ref}/export", headers=key).status_code == 200
        for path in ("presets/import", "presets/check", f"presets/{ref}/copy", f"presets/{ref}/used"):
            assert raw.post(f"{API}/{path}", headers=key, json={}).status_code == 403, path


# --- copies -----------------------------------------------------------------------------------------------------------------


def test_a_copy_of_a_builtin_one(world: World) -> None:
    ref = catalog.default_ref()
    found = _ok(world.ana.get(f"{API}/presets/{ref}"))
    copy = _ok(world.ana.post(f"{API}/presets/{ref}/copy"), 201)["preset"]
    assert copy["name"] == f"{found['name']} (copy)" and copy["origin"] == "copy" and copy["mine"] is True
    assert copy["license"] == found["license"] and copy["author"] == "" and copy["package"] is None
    assert copy["document"]["meta"]["based_on"] == {"name": found["name"], "author": found["author"]}
    assert copy["document"]["scene"] == found["document"]["scene"]
    named = _ok(world.ana.post(f"{API}/presets/{ref}/copy", json={"name": "Hall"}), 201)["preset"]
    assert named["name"] == "Hall"
    _ok(world.ana.patch(f"{API}/presets/{copy['ref']}", json={"version": 1, "name": "Mine"}))


def test_a_copy_of_a_shared_one_has_its_own_pictures(world: World) -> None:
    preset = _ok(_import(world.ana, v.with_picture()), 201)["preset"]
    url = f"{API}/presets/{preset['ref']}"
    _fails(world.ben.post(f"{url}/copy"), 404, "not_found")
    preview = _ok(_upload(world.ana, _png(), "preview"), 201)
    _ok(world.ana.patch(url, json={"version": 1, "visibility": "server", "preview_image_id": preview["id"]}))
    control = {"controls": {"amount": preset["document"]["scene"]["mappings"][0]["min"]}}
    _ok(world.ben.patch(f"{url}/marks", json={"favorite": True, **control}))
    copy = _ok(world.ben.post(f"{url}/copy"), 201)["preset"]
    (theirs,), (hers,) = (documents.asset_ids(d["document"]) for d in (copy, preset))
    assert theirs != hers and copy["preview_url"] not in (None, preview["url"])
    assert copy["marks"]["controls"] == control["controls"] and copy["marks"]["favorite"] is False
    _ok(world.ana.delete(url), 204)
    assert world.ben.get(f"{API}/images/{theirs}").status_code == 200
    assert world.ben.get(copy["preview_url"]).status_code == 200
    _fails(world.ben.patch(url, json={"version": 2, "name": "x"}), 404, "not_found")


def test_a_copy_counts_like_any_other(world: World) -> None:
    v.set_settings(world.db, max_presets=1)
    ref = catalog.default_ref()
    _ok(world.ana.post(f"{API}/presets/{ref}/copy"), 201)
    assert _fails(world.ana.post(f"{API}/presets/{ref}/copy"), 409, "conflict")["details"]["limit"] == 1
    _fails(_import(world.ana, v.with_picture()), 409, "conflict")
    assert _files(world.users["ana"]) == []  # its picture went with it


def test_files_are_limited_by_the_hour(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [_import(world.ana, {}).status_code for _ in range(32)]
    assert answers[:30] == [422] * 30 and answers[30:] == [429, 429]


def test_who_changed_it_meanwhile(world: World) -> None:
    ref = _ok(world.ana.post(f"{API}/presets", json={"document": document()}), 201)["preset"]["ref"]
    value = deepcopy(document("Two"))
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "document": value}))
    error = _fails(
        world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "document": value}), 409, "conflict"
    )
    assert error["details"] == {"current_version": 2, "reason": "version"}
    assert refs.preset_id(ref) is not None
