"""Sonara Flow playlist actions: they run through the engine as the workflow's owner, dry runs change nothing, the
owner needs ``playlists.create``, system workflows name the person, and other people's playlists stay untouched."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import sonara.services.flow.nodes.actions_playlists  # noqa: F401  (registers the nodes)
from sonara.models import Permission, Playlist, Role
from sonara.services.flow.nodes.actions_playlists import export_dir
from tests.audio import make_mp3, png_bytes
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import action_graph, build_library, dry_run, make_user, one_action
from tests.integration.flow_helpers import create, graph, node, run, steps

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"


@pytest.fixture
def lib(client: TestClient, db: Session, music_dir: Path) -> dict[str, Any]:
    make_mp3(music_dir / "C" / "01.mp3", title="Foxtrot", artist="Band C", album="Third", picture=png_bytes())
    admin = complete_setup(client)
    return {"admin": admin, **build_library(admin, db, music_dir)}


def limited_user(admin: ApiClient, client: TestClient, db: Session, name: str) -> tuple[ApiClient, str]:
    """Someone who may use automations and browse, but has no playlists.create and no library.stream."""
    if db.scalar(select(Role).where(Role.code == "flow_only")) is None:
        db.add(Role(code="flow_only", name="Flow only", permissions=[db.get(Permission, "flow.use"),
                                                                     db.get(Permission, "library.view")]))  # fmt: skip
        db.commit()
    return make_user(admin, client, name, roles=["flow_only"])


def titles(api: ApiClient, playlist_id: str) -> list[str]:
    items = api.get(f"/api/v1/playlists/{playlist_id}/entries").json()["items"]
    return [e["track"]["title"] for e in items]


def test_playlist_actions_run_as_the_owner(
    lib: dict[str, Any], client: TestClient, dispatched: list[Any]
) -> None:
    pat, pat_id = make_user(lib["admin"], client, "pat")
    t = {name: track["id"] for name, track in lib["tracks"].items()}
    g = graph([
        node("start", "trigger.manual"),
        node("make", "action.playlist.create", name="Flow {{user.name}}", folder_name="Automatic",
             track_ids=[t["Alpha"], t["Bravo"]]),
        node("add", "action.playlist.add_track", playlist_id="{{nodes.make.playlist_id}}",
             track_id="{{vars.two}}"),
        node("remove", "action.playlist.remove_track", playlist_id="{{nodes.make.playlist_id}}", track_id=t["Alpha"]),
        node("folder", "action.playlist.create_folder", name="Automatic"),
        node("copy", "action.playlist.duplicate", playlist_id="{{nodes.make.playlist_id}}", name="Backup"),
        node("cover", "action.playlist.artwork", playlist_id="{{nodes.make.playlist_id}}", track_id=t["Foxtrot"]),
        node("export", "action.playlist.export", playlist_id="{{nodes.make.playlist_id}}", format="json"),
        node("again", "action.playlist.create", name="Flow {{user.name}}", folder_name="Automatic", reuse=True,
             track_ids=[t["Bravo"], t["Delta"]]),
    ], [("start", "make"), ("make", "add"), ("add", "remove"), ("remove", "folder"), ("folder", "copy"),
        ("copy", "cover"), ("cover", "export"), ("export", "again")],
       variables=[{"name": "two", "type": "list", "value": [t["Bravo"], t["Charlie"]]}])  # fmt: skip
    wf = create(pat, g)
    ex = run(pat, wf["id"], dispatched)
    assert ex["state"] == "completed", ex
    by = steps(ex)
    playlist_id = by["make"]["output"]["playlist_id"]
    assert by["make"]["output"] == {
        "playlist_id": playlist_id,
        "name": "Flow Pat",
        "created": True,
        "added": 2,
    }
    assert by["add"]["output"]["added"] == 1 and by["add"]["output"]["skipped"] == 1
    assert by["remove"]["output"] == {"removed": 1}
    assert by["folder"]["output"]["created"] is False  # create found the folder "Automatic" already
    assert by["again"]["output"] == {
        "playlist_id": playlist_id,
        "name": "Flow Pat",
        "created": False,
        "added": 1,
    }
    assert titles(pat, playlist_id) == ["Bravo", "Charlie", "Delta"]
    mine = pat.get(f"/api/v1/playlists/{playlist_id}").json()
    assert mine["owner"]["id"] == pat_id and mine["folder_id"] == by["folder"]["output"]["folder_id"]
    assert mine["artwork_url"] and by["cover"]["output"]["artwork_id"]
    copy = by["copy"]["output"]
    assert copy["name"] == "Backup" and titles(pat, copy["playlist_id"]) == ["Bravo", "Charlie"]
    exported = by["export"]["output"]
    assert exported["file"].startswith(f"exports/playlists/{pat_id}/") and exported["format"] == "json"
    assert '"Charlie"' in exported["content"]
    assert (export_dir() / pat_id / exported["filename"]).read_text(encoding="utf-8") == exported["content"]
    # back to the generated cover
    reset = one_action(pat, dispatched, "action.playlist.artwork", playlist_id=playlist_id, mode="reset")
    assert reset["state"] == "completed" and reset["output"] == {"artwork_id": None}
    # a track without artwork
    bare = one_action(
        pat, dispatched, "action.playlist.artwork", playlist_id=playlist_id, track_id=t["Alpha"]
    )
    assert bare["state"] == "failed" and bare["error"]["code"] == "not_found"


def test_smart_playlists_refresh(lib: dict[str, Any], dispatched: list[Any]) -> None:
    admin = lib["admin"]
    rules = {"match": "all", "rules": [{"field": "artist", "op": "contains", "value": "Band A"}]}
    r = admin.post("/api/v1/smart-playlists", json={"name": "Band A", "rules": rules})
    assert r.status_code == 201, r.text
    smart_id = r.json()["playlist"]["id"]
    out = one_action(admin, dispatched, "action.playlist.refresh_smart", playlist_id=smart_id)
    assert out["state"] == "completed" and out["output"]["matched"] == 3 and out["output"]["error"] is None
    manual = admin.post("/api/v1/playlists", json={"name": "Plain"}).json()
    wrong = one_action(admin, dispatched, "action.playlist.refresh_smart", playlist_id=manual["id"])
    assert wrong["state"] == "failed" and wrong["error"]["code"] == "not_found"


def test_dry_runs_change_nothing(lib: dict[str, Any], db: Session, dispatched: list[Any]) -> None:
    admin = lib["admin"]
    gym = admin.post("/api/v1/playlists", json={"name": "Gym"}).json()
    before = db.scalar(select(func.count()).select_from(Playlist))
    made = dry_run(admin, dispatched, "action.playlist.create", name="Nope", folder_name="Folder")
    assert made["state"] == "completed" and made["simulated"] is True
    assert made["output"] == {"simulated": True, "would": "Create the playlist “Nope” in the folder “Folder”"}
    alpha = lib["tracks"]["Alpha"]["id"]
    added = dry_run(admin, dispatched, "action.playlist.add_track", playlist_id=gym["id"], track_id=alpha)
    assert added["output"]["would"] == "Add “Alpha” to “Gym”"
    exported = dry_run(admin, dispatched, "action.playlist.export", playlist_id=gym["id"])
    assert exported["output"]["would"].startswith("Export “Gym” as m3u8")
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Playlist)) == before
    assert admin.get(f"/api/v1/playlists/{gym['id']}").json()["entry_count"] == 0
    assert admin.get("/api/v1/playlists").json()["folders"] == []


def test_permissions_scopes_and_other_peoples_playlists(lib: dict[str, Any], client: TestClient, db: Session,
                                                        dispatched: list[Any]) -> None:  # fmt: skip
    admin = lib["admin"]
    pat, pat_id = make_user(admin, client, "pat")
    alpha = lib["tracks"]["Alpha"]["id"]
    # the owner needs playlists.create when the node runs
    nora, _ = limited_user(admin, client, db, "nora")
    out = one_action(nora, dispatched, "action.playlist.create", name="Mine")
    assert out["state"] == "failed" and out["error"]["code"] == "permission_missing"
    # system workflows must name the person; personal ones can't
    for scope, extra in (("system", {}), ("personal", {"as_user": pat_id})):
        wf = admin.post(f"{FLOW}/workflows", json={"name": "S", "scope": scope, "graph": action_graph(
            "action.playlist.create", name="X", **extra)}).json()  # fmt: skip
        r = admin.post(f"{FLOW}/workflows/{wf['id']}/publish")
        assert r.status_code == 422, r.text
    # a system workflow acting for pat makes pat's playlist
    done = one_action(
        admin, dispatched, "action.playlist.create", scope="system", name="For Pat", as_user=pat_id
    )
    assert done["state"] == "completed", done
    playlist = db.get(Playlist, done["output"]["playlist_id"])
    assert playlist is not None and str(playlist.owner_id) == pat_id
    # pat's personal workflow can't reach the admin's private playlist, nor change one it can only view
    private = admin.post("/api/v1/playlists", json={"name": "Private"}).json()
    public = admin.post("/api/v1/playlists", json={"name": "Public", "visibility": "authenticated"}).json()
    hidden = one_action(
        pat, dispatched, "action.playlist.add_track", playlist_id=private["id"], track_id=alpha
    )
    assert hidden["state"] == "failed" and hidden["error"]["code"] == "not_found"
    viewed = one_action(
        pat, dispatched, "action.playlist.add_track", playlist_id=public["id"], track_id=alpha
    )
    assert viewed["state"] == "failed" and viewed["error"]["code"] == "forbidden"
    art = one_action(pat, dispatched, "action.playlist.artwork", playlist_id=public["id"], mode="reset")
    assert art["state"] == "failed" and art["error"]["code"] == "forbidden"
    assert admin.get(f"/api/v1/playlists/{public['id']}").json()["entry_count"] == 0
    # but it can duplicate a playlist it can open into its own
    copied = one_action(pat, dispatched, "action.playlist.duplicate", playlist_id=public["id"])
    assert copied["state"] == "completed"
    copy = db.get(Playlist, copied["output"]["playlist_id"])
    assert copy is not None and str(copy.owner_id) == pat_id and copy.name == "Public (copy)"
