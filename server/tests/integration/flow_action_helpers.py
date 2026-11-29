"""Helpers for the Sonara Flow action tests: a small scanned library, people with roles, and running one action
node through the engine (for real, as a dry run, or expecting a failure)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, login
from tests.integration.flow_helpers import create, drain, execution, graph, node, run, steps

FLOW = "/api/v1/flow"


def run_scans(db: Session) -> None:
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"


def build_library(admin: ApiClient, db: Session, music_dir: Path, *, managed: bool = False) -> dict[str, Any]:
    """Five tracks by two artists in one library root; returns ``{root, tracks: {title: track}, albums}``."""
    for i, name in enumerate(["Alpha", "Bravo", "Charlie"], 1):
        make_mp3(music_dir / "A" / f"{i:02}.mp3", title=name, artist="Band A", album="First", track=f"{i}/3",
                 seconds=60 + i)  # fmt: skip
    for i, name in enumerate(["Delta", "Echo"], 1):
        make_mp3(music_dir / "B" / f"{i:02}.mp3", title=name, artist="Band B", album="Second", track=f"{i}/2",
                 seconds=90)  # fmt: skip
    r = admin.post(
        "/api/v1/library/roots", json={"name": "Music", "path": str(music_dir), "managed": managed}
    )
    assert r.status_code == 201, r.text
    run_scans(db)
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 100}).json()["items"]}
    albums = {a["title"]: a for a in admin.get("/api/v1/albums").json()["items"]}
    return {"root": r.json(), "tracks": tracks, "albums": albums}


def make_user(
    admin: ApiClient, client: TestClient, name: str, roles: list[str] | None = None
) -> tuple[ApiClient, str]:
    """A person with ``roles`` (default ``user``), logged in on their own client; returns ``(api, id)``."""
    r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                          "display_name": name.capitalize(), "roles": roles or ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    api = login(TestClient(client.app, base_url="http://testserver"), name, f"{name}-password-1")
    return api, r.json()["id"]


def action_graph(type_name: str, *, entity: str = "none", **config: Any) -> dict[str, Any]:
    """``start`` (a manual trigger on ``entity``: none, track, album, artist or playlist) → ``act``."""
    return graph([node("start", "trigger.manual", entity=entity), node("act", type_name, **config)],
                 [("start", "act")])  # fmt: skip


def one_action(api: ApiClient, dispatched: list[Any], type_name: str, *, scope: str = "personal",
               entity: str = "none", body: dict[str, Any] | None = None, **config: Any) -> dict[str, Any]:  # fmt: skip
    """Publish a manual workflow ``start → act`` with one action node and run it (``body``: ``entity_type``,
    ``entity_id``, ``input``); returns the ``act`` step plus ``state`` (the execution's state) and ``execution``."""
    wf = create(api, action_graph(type_name, entity=entity, **config), scope=scope)
    ex = run(api, wf["id"], dispatched, **(body or {}))
    step = steps(ex).get("act", {})
    return {**step, "state": ex["state"], "execution": ex, "workflow": wf}


def dry_run(api: ApiClient, dispatched: list[Any], type_name: str, *, scope: str = "personal",
            entity: str = "none", sample: dict[str, Any] | None = None, **config: Any) -> dict[str, Any]:  # fmt: skip
    """A test run (dry run) of ``start → act`` (``sample``: ``entity_type``, ``entity_id`` or ``payload``): the
    ``act`` step plus ``state``."""
    wf = create(api, action_graph(type_name, entity=entity, **config), scope=scope, enable=False)
    r = api.post(f"{FLOW}/workflows/{wf['id']}/test", json={"sample": sample} if sample else {})
    assert r.status_code == 200, r.text
    drain(dispatched)
    ex = execution(api, r.json()["id"])
    step = steps(ex).get("act", {})
    return {**step, "state": ex["state"], "execution": ex}
