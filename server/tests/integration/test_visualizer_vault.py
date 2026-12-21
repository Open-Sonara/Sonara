"""Sonara Visualizer (Phase 44) and the Vault: presets and collections in the recycle bin with their pictures, their earlier
versions, single ones from a recovery point, and what an account export holds. Restores from a point skip without
CREATEDB."""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    User,
    VaultRecycleBin,
    VaultStagingDatabase,
    VisualizerCollection,
    VisualizerImage,
    VisualizerPreset,
)
from sonara.services.vault import engine_catalog, restore_index, restore_staging
from sonara.services.visualizer import catalog, images, refs, templates
from sonara.services.visualizer import presets as preset_service
from tests import visualizer_helpers as v
from tests.helpers import complete_setup
from tests.integration import recycle_helpers
from tests.integration.test_blend_vault_restore import _restore
from tests.integration.test_vault_restore_explorer import catalog_point
from tests.vault_helpers import builtin_destination, make_point, run_jobs_inline
from tests.visualizer_helpers import API, document

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal", "vault_dir")]
journal = recycle_helpers.journal

VAULT = "/api/v1/vault"
BIN = f"{VAULT}/recycle-bin"
PACKAGE = "io.github.ana.dusk"


class World:
    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))

    @property
    def me(self) -> User:
        return self.users["ana"]

    def with_picture(self, name: str = "Night") -> str:
        """A preset of Ana's that draws with a picture, the file of it on the disk."""
        body = {"document": v.with_picture(document(name))}
        ref: str = _ok(self.ana.post(f"{API}/presets/import", json=body), 201)["preset"]["ref"]
        return ref

    def install(self, version: str = "1.0.0", value: dict[str, Any] | None = None) -> str:
        made = templates.apply(self.db, self.me, "visualizer_preset", value or document("Dusk"), name="Dusk",
                               ref=PACKAGE, version=version)  # fmt: skip
        self.db.commit()
        return str(made["preset_ref"])

    def collection(self, *names: str, name: str = "Evening") -> dict[str, Any]:
        config = {"items": [{"ref": ref} for ref in names]}
        made: dict[str, Any] = _ok(
            self.ana.post(f"{API}/collections", json={"name": name, "config": config}), 201
        )
        return made


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


@pytest.fixture
def staging(db_clean: None, vault_dir: Path) -> Any:
    from sonara.db.session import session_scope

    if not restore_staging.can_create():
        pytest.skip("the test database role can't create databases")
    yield
    with session_scope() as db:
        for stage in db.scalars(select(VaultStagingDatabase).where(VaultStagingDatabase.state != "dropped")):
            restore_staging._drop_database(stage.database_name)
            stage.state = "dropped"


def _ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def _fails(answer: Any, status: int, code: str) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    return error


def _id(ref: str) -> str:
    return ref.partition(":")[2]


def _entry(db: Session, entity_id: str) -> VaultRecycleBin:
    return db.scalars(select(VaultRecycleBin).where(VaultRecycleBin.entity_id == entity_id,
                                                    VaultRecycleBin.state == "trashed")).one()  # fmt: skip


def _count(db: Session, model: Any) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


# --- the recycle bin --------------------------------------------------------------------------------------------------------


def test_a_deleted_preset_comes_back_with_its_picture(world: World) -> None:
    db, ref = world.db, world.with_picture()
    before = _ok(world.ana.get(f"{API}/presets/{ref}"))
    collection = world.collection(ref, catalog.default_ref())["id"]
    _ok(world.ana.delete(f"{API}/presets/{ref}"), 204)
    _fails(world.ana.get(f"{API}/presets/{ref}"), 404, "not_found")
    assert _ok(world.ana.get(f"{API}/collections/{collection}"))["missing"] == [ref]
    entry = _entry(db, _id(ref))
    assert (entry.entity_type, entry.owner_id, entry.label) == ("visualizer_preset", world.me.id, "Night")
    shown = _ok(world.ana.get(f"{BIN}/{entry.id}"))
    assert shown["relationships"]["category"] == before["category"]
    # its picture has no preset any more, but the entry needs it
    (image,) = db.scalars(select(VisualizerImage))
    image.created_at = image.attached_at = utcnow() - timedelta(days=30)
    db.commit()
    assert images.prune(db) == 0 and images.file_path(image).is_file()
    _fails(world.ben.post(f"{BIN}/{entry.id}/restore"), 404, "not_found")
    _ok(world.ana.post(f"{BIN}/{entry.id}/restore"))
    back = _ok(world.ana.get(f"{API}/presets/{ref}"))
    assert back["document"] == before["document"] and back["name"] == "Night"
    assert _ok(world.ana.get(f"{API}/collections/{collection}"))["missing"] == []


def test_a_picture_goes_with_its_preset_for_good(world: World) -> None:
    db, ref = world.db, world.with_picture()
    _ok(world.ana.delete(f"{API}/presets/{ref}"), 204)
    (image,) = db.scalars(select(VisualizerImage))
    path = images.file_path(image)
    entry = _entry(db, _id(ref))
    preview = _ok(world.ana.post(f"{BIN}/{entry.id}/purge/preview"))
    _ok(world.ana.post(f"{BIN}/{entry.id}/purge", json={"confirm": preview["count"]}))
    image.created_at = image.attached_at = utcnow() - timedelta(days=30)
    db.commit()
    assert images.prune(db) == 1
    db.commit()  # the file goes once nothing can bring the row back
    assert not path.exists() and _count(db, VisualizerImage) == 0


def test_a_deleted_collection_comes_back(world: World) -> None:
    made = world.collection(catalog.default_ref())
    url = f"{API}/collections/{made['id']}"
    _ok(world.ana.patch(url, json={"version": 1, "rotation": True}))
    _ok(world.ana.delete(url), 204)
    assert _ok(world.ana.post(f"{API}/pick", json={}))["by"] == "default"
    entry = _entry(world.db, made["id"])
    assert (entry.entity_type, entry.label) == ("visualizer_collection", "Evening")
    _ok(world.ana.post(f"{BIN}/{entry.id}/restore"))
    back = _ok(world.ana.get(url))
    assert back["config"] == made["config"] and back["name"] == "Evening"
    listed = _ok(world.ana.get(f"{API}/settings"))["settings"]
    assert back["rotation"] is (listed["rotation_collection"] == made["id"])  # both say the same


def test_no_more_come_back_than_there_is_room_for(world: World) -> None:
    ref = refs.to_row(v.make_preset(world.db, world.me, "First").id)
    _ok(world.ana.delete(f"{API}/presets/{ref}"), 204)
    second = refs.to_row(v.make_preset(world.db, world.me, "Second").id)
    v.set_settings(world.db, max_presets=1)
    url = f"{BIN}/{_entry(world.db, _id(ref)).id}/restore"
    error = _fails(world.ana.post(url), 409, "conflict")
    assert error["details"]["limit"] == 1 and "1 presets" in error["message"]
    _ok(world.ana.delete(f"{API}/presets/{second}"), 204)
    _ok(world.ana.post(url))
    assert _ok(world.ana.get(f"{API}/presets/{ref}"))["name"] == "First"


def test_one_whose_package_is_there_again(world: World) -> None:
    ref = world.install()
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "name": "My dusk"}))
    _ok(world.ana.delete(f"{API}/presets/{ref}"), 204)
    again = world.install("2.0.0")
    assert again != ref
    _ok(world.ana.post(f"{BIN}/{_entry(world.db, _id(ref)).id}/restore"))
    back = _ok(world.ana.get(f"{API}/presets/{ref}"))
    assert back["name"] == "My dusk" and back["package"] is None and back["changes"] == []
    assert _ok(world.ana.get(f"{API}/presets/{again}"))["package"]["version"] == "2.0.0"
    # without the package it stays connected, with what was changed on it
    _ok(world.ana.delete(f"{API}/presets/{again}"), 204)
    _ok(world.ana.post(f"{BIN}/{_entry(world.db, _id(again)).id}/restore"))
    assert _ok(world.ana.get(f"{API}/presets/{again}"))["package"]["id"] == PACKAGE


def test_what_this_version_cannot_draw_stays_in_the_bin(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.core.errors import ValidationFailed
    from sonara.services.visualizer import documents

    ref = refs.to_row(v.make_preset(world.db, world.me, "Old").id)
    _ok(world.ana.delete(f"{API}/presets/{ref}"), 204)
    entry = _entry(world.db, _id(ref))

    def refuses(*_: Any, **__: Any) -> Any:
        raise ValidationFailed({"document.scene.layers.0.type": ["this version of Sonara has no layer 'x'"]})

    with monkeypatch.context() as patch:
        patch.setattr(documents, "check", refuses)
        error = _fails(world.ana.post(f"{BIN}/{entry.id}/restore"), 409, "conflict")
    assert error["details"]["reason"] == "invalid_document"
    assert error["details"]["fields"] == ["document.scene.layers.0.type"]
    assert _count(world.db, VisualizerPreset) == 0 and _entry(world.db, _id(ref)).id == entry.id
    _ok(world.ana.post(f"{BIN}/{entry.id}/restore"))


def test_the_vault_deletes_by_the_visualizers_rules(world: World) -> None:
    """The Vault's own "move to the recycle bin" goes through the Visualizer: no one else's, also not a shared one."""
    from sonara.core.errors import Conflict
    from sonara.services.vault import recycle

    db = world.db
    theirs = v.make_preset(db, world.users["ben"], "Ben's", visibility="server")
    mine = v.make_preset(db, world.me, "Mine")
    with pytest.raises(Conflict, match="isn't yours"):
        recycle.trash(db, entity_type="visualizer_preset", entity_ids=[str(theirs.id)], actor=world.me)
    db.rollback()
    recycle.trash(db, entity_type="visualizer_preset", entity_ids=[str(mine.id)], actor=world.me)
    db.commit()
    assert [p.name for p in db.scalars(select(VisualizerPreset))] == ["Ben's"]


# --- earlier versions -------------------------------------------------------------------------------------------------------


def _revisions(api: Any, kind: str, ident: str) -> list[dict[str, Any]]:
    asked = {"entity_type": kind, "entity_id": ident}
    found: list[dict[str, Any]] = _ok(api.get(f"{VAULT}/revisions", params=asked))["items"]
    return found


def test_earlier_versions_of_a_preset(world: World) -> None:
    ref = refs.to_row(v.make_preset(world.db, world.me, "First").id)
    url = f"{API}/presets/{ref}"
    first = _ok(world.ana.get(url))
    changed = deepcopy(first["document"])
    changed["meta"]["name"], changed["scene"]["speed"] = "Second", 0.123
    _ok(world.ana.patch(url, json={"version": 1, "document": changed}))
    (kept,) = _revisions(world.ana, "visualizer_preset", _id(ref))
    assert kept["entity_type"] == "visualizer_preset" and "document" not in json.dumps(kept)
    # somebody else learns nothing of it; who manages the Vault sees every revision, as of playlists
    assert world.ben.get(f"{VAULT}/revisions/{kept['id']}").status_code == 404
    assert _revisions(world.ben, "visualizer_preset", _id(ref)) == []
    _fails(world.ben.post(f"{VAULT}/revisions/{kept['id']}/restore", json={}), 404, "not_found")
    seen = _ok(world.ana.get(f"{VAULT}/revisions/{kept['id']}"))
    assert seen["state"]["document"] == first["document"]
    said = _ok(world.ana.get(f"{VAULT}/revisions/compare", params={"a": kept["id"]}))
    text = json.dumps(said)
    assert (
        "Speed" in text and "0.123" not in text
    )  # what changed in it, never a value: one can be shader text
    _ok(world.ana.post(f"{VAULT}/revisions/{kept['id']}/restore", json={}))
    back = _ok(world.ana.get(url))
    assert back["document"] == first["document"] and back["version"] == 3
    assert len(_revisions(world.ana, "visualizer_preset", _id(ref))) == 2  # the second one is there too


def test_an_earlier_version_without_its_picture(world: World) -> None:
    ref = world.with_picture()
    url = f"{API}/presets/{ref}"
    seen = _ok(world.ana.get(url))
    plain = document("Night")
    _ok(world.ana.patch(url, json={"version": seen["version"], "document": plain}))
    (image,) = world.db.scalars(select(VisualizerImage))
    world.db.delete(image)
    world.db.commit()
    (kept,) = _revisions(world.ana, "visualizer_preset", _id(ref))
    done = _ok(world.ana.post(f"{VAULT}/revisions/{kept['id']}/restore", json={}))
    assert "no longer exists" in json.dumps(done)
    back = _ok(world.ana.get(url))
    assert back["requirements"]["images"] == 0 and len(back["document"]["scene"]["layers"]) == 2


def test_an_earlier_version_of_an_installed_one(world: World) -> None:
    """What was published stays what it is now; the old state becomes the person's changes on top of it."""
    ref = world.install()
    later = document("Dusk")
    later["scene"]["speed"] = 0.5
    assert world.install("2.0.0", later) == ref
    (kept,) = _revisions(world.ana, "visualizer_preset", _id(ref))
    _ok(world.ana.post(f"{VAULT}/revisions/{kept['id']}/restore", json={}))
    back = _ok(world.ana.get(f"{API}/presets/{ref}"))
    assert back["document"]["scene"]["speed"] == 1 and back["package"]["version"] == "2.0.0"
    assert back["changed"] == ["scene.speed"]


def test_earlier_versions_of_a_collection(world: World) -> None:
    one, two = (refs.to_row(v.make_preset(world.db, world.me, n).id) for n in ("One", "Two"))
    made = world.collection(one, two)
    url = f"{API}/collections/{made['id']}"
    config = {"items": [{"ref": two}], "order": "random"}
    _ok(world.ana.patch(url, json={"version": 1, "name": "Late", "config": config}))
    _ok(world.ana.delete(f"{API}/presets/{one}"), 204)
    (kept,) = _revisions(world.ana, "visualizer_collection", made["id"])
    _ok(world.ana.post(f"{VAULT}/revisions/{kept['id']}/restore", json={}))
    back = _ok(world.ana.get(url))
    assert back["name"] == "Evening" and back["config"] == made["config"]
    assert back["missing"] == [one]  # it's in the bin: named, and passed over until it's back


# --- from a recovery point --------------------------------------------------------------------------------------------------


def test_the_explorer_lists_them_to_their_owner(world: World, dispatched: list[Any], tmp_path: Path) -> None:
    secret = document("Secret tunnel")
    preset = v.make_preset(world.db, world.me, value=secret)
    made = world.collection(refs.to_row(preset.id))
    listing = tmp_path / "catalog.jsonl"
    counts = engine_catalog.write_catalog(world.db, listing)["counts"]
    assert (counts["visualizer_preset"], counts["visualizer_collection"]) == (1, 1)
    records = [json.loads(line) for line in listing.read_text(encoding="utf-8").splitlines()]
    (line,) = [r for r in records if r["k"] == "visualizer_preset"]
    assert "scene" not in json.dumps(line)  # a name, never what is in it
    point = catalog_point(world.db, builtin_destination(world.db), records)
    url = f"{VAULT}/recovery-points/{point.id}/contents"
    assert world.ana.get(url).json()["state"] == "preparing"
    run_jobs_inline(dispatched)

    def names(api: Any, kind: str) -> list[str]:
        return [i["name"] for i in api.get(url, params={"kind": kind}).json()["items"]]

    assert names(world.ana, "visualizer_presets") == ["Secret tunnel"]
    assert names(world.ana, "visualizer_collections") == ["Evening"]
    assert names(world.ben, "visualizer_presets") == names(world.ben, "visualizer_collections") == []
    assert world.ben.get(f"{url}/visualizer_presets/{preset.id}").status_code == 404
    assert _ok(world.ana.get(f"{url}/visualizer_collections/{made['id']}"))
    assert restore_index.ENTITY_TYPES["visualizer_presets"] == "visualizer_preset"


@pytest.mark.usefixtures("staging")
def test_one_that_is_gone_comes_back_without_its_picture(world: World, dispatched: list[Any]) -> None:
    ref = world.with_picture()
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "visibility": "server"}))
    point = make_point(world.db, builtin_destination(world.db))
    row = world.db.get_one(VisualizerPreset, uuid.UUID(_id(ref)))
    world.db.delete(row)  # without the bin
    world.db.delete(world.db.scalars(select(VisualizerImage)).one())
    world.db.commit()
    refused = _restore(
        world.ben, dispatched, point.id, "visualizer_preset", uuid.UUID(_id(ref)), "missing_only"
    )
    assert refused["item"]["status"] == "forbidden" and "Night" not in json.dumps(refused)
    done = _restore(world.ana, dispatched, point.id, "visualizer_preset", uuid.UUID(_id(ref)), "missing_only")
    assert (done["item"]["status"], done["outcome"]["outcome"]) == ("missing", "restored"), done
    assert "no longer exists" in done["outcome"]["notes"][0]
    back = _ok(world.ana.get(f"{API}/presets/{ref}"))
    assert back["visibility"] == "private" and back["requirements"]["images"] == 0


@pytest.mark.usefixtures("staging")
def test_one_that_is_there_gets_its_content_back(world: World, dispatched: list[Any]) -> None:
    db, ref = world.db, world.install()
    url, ident = f"{API}/presets/{ref}", uuid.UUID(_id(ref))
    first = _ok(world.ana.get(url))
    made = world.collection(ref)
    point = make_point(db, builtin_destination(db))
    changed = deepcopy(first["document"])
    changed["scene"]["speed"] = 2
    _ok(world.ana.patch(url, json={"version": 1, "document": changed, "visibility": "server"}))
    now = _ok(world.ana.get(url))
    _ok(world.ana.patch(f"{API}/collections/{made['id']}", json={"version": 1, "name": "Late"}))

    def restore(kind: str, entity: uuid.UUID, policy: str) -> dict[str, Any]:
        return _restore(world.ana, dispatched, point.id, kind, entity, policy)

    assert restore("visualizer_preset", ident, "merge")["outcome"]["outcome"] == "kept_current"
    assert _ok(world.ana.get(url)) == now
    done = restore("visualizer_preset", ident, "use_backup")
    assert done["outcome"]["outcome"] == "replaced"
    back = _ok(world.ana.get(url))
    assert back["document"] == first["document"] and back["changed"] == []
    assert back["visibility"] == "server" and back["version"] == now["version"] + 1  # who sees it is as now
    assert world.ana.post(f"{VAULT}/restores/{done['id']}/undo").status_code == 202
    run_jobs_inline(dispatched)
    assert _ok(world.ana.get(url))["document"] == now["document"]

    done = restore("visualizer_preset", ident, "copy")
    assert done["outcome"]["outcome"] == "copied"
    copy = _ok(world.ana.get(f"{API}/presets/preset:{done['outcome']['live_id']}"))
    assert copy["document"] == first["document"] and copy["package"] is None  # there's one of a package
    done = restore("visualizer_collection", uuid.UUID(made["id"]), "use_backup")
    assert done["outcome"]["outcome"] == "replaced"
    assert _ok(world.ana.get(f"{API}/collections/{made['id']}"))["name"] == "Evening"
    assert _count(db, VisualizerCollection) == 1


# --- somebody's own copy of everything --------------------------------------------------------------------------------------


def test_the_account_export_has_what_was_installed_and_changed(world: World) -> None:
    from sonara.services import privacy

    ref = world.install()
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "name": "My dusk"}))
    body = {"document": document("Milk"), "source_format": "milkdrop", "source_text": "[preset00]\nzoom=1"}
    _ok(world.ana.post(f"{API}/presets/import", json=body), 201)
    world.collection(ref)
    v.make_preset(world.db, world.users["ben"], "Only Ben's")
    world.db.expire_all()
    held = json.loads("".join(privacy.export(world.db, world.me.id)))
    part = held["visualizer"]
    dusk = next(p for p in part["presets"] if p["name"] == "My dusk")
    assert dusk["ref"] == PACKAGE and dusk["base"]["meta"]["name"] == "Dusk" and dusk["overrides"]
    milk = next(p for p in part["presets"] if p["name"] == "Milk")
    assert milk["source_text"].startswith("[preset00]")
    assert [c["name"] for c in part["collections"]] == ["Evening"]
    assert "Only Ben's" not in json.dumps(held, default=str)


def test_presets_are_listed_once_they_are_back(world: World) -> None:
    """The bin's own copy counts for nothing: neither a limit nor a search finds it."""
    ref = refs.to_row(v.make_preset(world.db, world.me, "Findable").id)
    _ok(world.ana.delete(f"{API}/presets/{ref}"), 204)
    listed = _ok(world.ana.get(f"{API}/presets", params={"q": "Findable"}))["items"]
    assert listed == [] and preset_service.brief(world.db, world.me, [ref]) == {}
