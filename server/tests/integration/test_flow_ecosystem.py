"""Sonara Flow ecosystem (Phase 29): export, import with review, workflow templates from the registry, and
module-provided triggers and actions."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import socket
import uuid
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.core.redis import get_redis
from sonara.models import FlowWorkflow, Notification
from sonara.services import hooks
from sonara.services.flow import nodes
from sonara.services.flow.nodes import Field, NodeResult, NodeType
from sonara.services.modules import automation, client, registry
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.flow_helpers import create, drain, execution, graph, manual_graph, node, run, steps

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"
MODULE_ID = "community.example.podcasts"
SOME_ID = "0b7c9d1e-2f3a-4b5c-8d6e-7f8091a2b3c4"
MANIFEST: dict[str, Any] = {
    "id": MODULE_ID, "name": "Podcasts", "version": "1.2.0", "description": "Podcast episodes.",
    "sonara_api_version": "1", "minimum_sonara_version": "0.1.0", "runtime": "container",
    "entrypoint": "http://podcast-module:8080", "capabilities": ["automation_integration"],
    "permissions": ["automation:triggers", "automation:actions"],
    "automation": {
        "triggers": [{"id": "new_episode", "label": "New episode", "description": "A show published an episode.",
                      "produces": [{"path": "title", "type": "text", "label": "Title"}]}],
        "actions": [
            {"id": "tag", "label": "Tag the episode", "idempotent": True, "dry_run": True, "timeout_ms": 2000,
             "fields": [{"key": "tag", "label": "Tag", "type": "text", "required": True},
                        {"key": "token", "label": "Token", "type": "text", "secret": True}],
             "produces": [{"path": "tagged", "type": "boolean", "label": "Tagged"}]},
            {"id": "purge", "label": "Purge downloads", "destructive": True,
             "fields": [{"key": "confirm_permanent", "label": "Delete for good", "type": "boolean"}]},
        ],
    },
}  # fmt: skip


# --- test node types ---------------------------------------------------------------------------------------------


class Shred(NodeType):
    """A destructive action with a confirmation option (what imports must turn off)."""

    type = "test.shred"
    category = "action"
    group = "Test"
    label = "Shred"
    destructive = True
    idempotent = True
    dry_run = "safe"
    fields = (Field("confirm_permanent", "Permanently", "boolean", default=False, expressions=False),
              Field("note", "Note", "text"))  # fmt: skip

    def run(self, ctx: Any, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={"shredded": bool(config.get("confirm_permanent"))})


class SystemOnly(NodeType):
    type = "test.system_only"
    category = "action"
    group = "Test"
    label = "System only"
    scopes = ("system",)
    idempotent = True
    dry_run = "safe"

    def run(self, ctx: Any, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={})


class PickPlaylist(NodeType):
    """Has a stored-id picker (a playlist), like the playlist actions."""

    type = "test.pick_playlist"
    category = "action"
    group = "Test"
    label = "Pick a playlist"
    permission = "playlists.create"
    idempotent = True
    dry_run = "safe"
    fields = (Field("playlist_id", "Playlist", "playlist", required=True),
              Field("track_id", "Track", "track", default="{{trigger.track.id}}"),
              Field("as_user", "For whom (system workflows)", "user"),
              Field("subscription_id", "Subscription", "text"))  # fmt: skip

    def run(self, ctx: Any, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={})


class Retag(NodeType):
    """A metadata action that can override metadata locks (not destructive)."""

    type = "test.retag"
    category = "action"
    group = "Test"
    label = "Retag"
    idempotent = True
    dry_run = "safe"
    fields = (
        Field("change_locked", "Change locked fields too", "boolean", default=False, expressions=False),
    )

    def run(self, ctx: Any, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={})


@pytest.fixture(autouse=True)
def test_nodes() -> Any:
    nodes.get("logic.if")
    for node_type in (Shred(), SystemOnly(), PickPlaylist(), Retag()):
        nodes.register(node_type)
    yield
    for name in ("test.shred", "test.system_only", "test.pick_playlist", "test.retag"):
        nodes.NODES.pop(name, None)


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _user(admin: ApiClient, client: TestClient, name: str) -> tuple[ApiClient, str]:
    r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                          "display_name": name.capitalize(), "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    return login(TestClient(client.app, base_url="http://testserver"), name, f"{name}-password-1"), r.json()[
        "id"
    ]


def _import(api: ApiClient, file: dict[str, Any], **extra: Any) -> Any:
    return api.post(f"{FLOW}/import", json={"file": file, **extra})


# --- export and import -------------------------------------------------------------------------------------------


def _rich_graph(owner_id: str, other_workflow: str) -> dict[str, Any]:
    condition = {"all": [{"field": "expr:trigger.input.playlist", "op": "eq", "value": SOME_ID},
                         {"field": "track.genre", "op": "contains", "value": "Rock"}]}  # fmt: skip
    items = [
        node("hook", "trigger.webhook", secret="hook-signing-secret"),
        node("start", "trigger.manual"),
        node("check", "logic.if", condition=condition),
        node("ask", "logic.approval", message="Go on with {{trigger.input.name}}?", approvers="users",
             users=[owner_id]),
        node("child", "action.flow.run_workflow", workflow_id=other_workflow, inputs={"who": SOME_ID, "n": 1}),
        node("pick", "test.pick_playlist", playlist_id=SOME_ID, as_user=owner_id, subscription_id="sub-17"),
        node("shred", "test.shred", confirm_permanent=True, note="keep"),
        node("tell", "action.notify.in_app", title="Done {{trigger.input.name}}", label="Tell me"),
    ]  # fmt: skip
    edges = [("hook", "check"), ("start", "check"), ("check", "ask", "true"), ("ask", "child", "approved"),
             ("child", "pick"), ("pick", "shred"), ("shred", "tell")]  # fmt: skip
    variables = [{"name": "target", "type": "text", "value": SOME_ID, "description": None},
                 {"name": "greeting", "type": "text", "value": "hello", "description": None}]  # fmt: skip
    return graph(items, edges, variables=variables)


def test_export_strips_secrets_ids_and_owner_data(admin: ApiClient) -> None:
    me = admin.get("/api/v1/auth/me").json()
    me = me.get("user", me)
    other = create(admin, manual_graph([], []), name="Helper", enable=False)
    workflow = create(admin, _rich_graph(me["id"], other["id"]), name="Rich", enable=False,
                      options={"cooldown_s": 30, "concurrency": 2})  # fmt: skip
    r = admin.get(f"{FLOW}/workflows/{workflow['id']}/export")
    assert r.status_code == 200, r.text
    file = r.json()
    text = json.dumps(file)
    assert file["format"] == "sonara-flow" and file["format_version"] == 1 and file["name"] == "Rich"
    assert file["scope"] == "personal" and file["author"] is None and file["options"] == {"cooldown_s": 30,
                                                                                         "concurrency": 2}  # fmt: skip
    for leaked in ("hook-signing-secret", "enc:v1:", SOME_ID, me["id"], other["id"], "admin"):
        assert leaked not in text, leaked
    assert not ({"owner", "shares", "created_by", "last_execution"} & set(file))
    by_id = {n["id"]: n for n in file["graph"]["nodes"]}
    assert by_id["hook"]["config"]["secret"] is None
    assert by_id["ask"]["config"]["users"] == [] and by_id["ask"]["config"]["message"].startswith("Go on")
    assert by_id["child"]["config"]["workflow_id"] is None and by_id["child"]["config"]["inputs"] == {"who": None,
                                                                                                       "n": 1}  # fmt: skip
    assert by_id["pick"]["config"]["playlist_id"] is None
    assert by_id["pick"]["config"]["as_user"] is None and by_id["pick"]["config"]["subscription_id"] is None
    assert by_id["check"]["config"]["condition"]["all"][0]["value"] is None
    assert by_id["check"]["config"]["condition"]["all"][1]["value"] == "Rock"
    assert by_id["shred"]["config"] == {"confirm_permanent": True, "note": "keep"}  # the file says what it is
    assert {v["name"]: v["value"] for v in file["graph"]["variables"]} == {
        "target": None,
        "greeting": "hello",
    }
    assert {(s["node_id"], s["field"]) for s in file["needs_setup"]} == {
        ("hook", "secret"), ("check", "condition"), ("ask", "users"), ("child", "workflow_id"), ("child", "inputs"),
        ("pick", "playlist_id"), ("pick", "as_user"), ("pick", "subscription_id"),
        (None, "variables.target")}  # fmt: skip
    assert file["requires"] == {"permissions": ["flow.use", "playlists.create"], "modules": []}
    # A published version can be exported too.
    assert admin.get(f"{FLOW}/workflows/{workflow['id']}/export?version=1").json()["graph"] == file["graph"]
    assert admin.get(f"{FLOW}/workflows/{workflow['id']}/export?version=9").status_code == 404


def test_import_round_trip_review_and_never_runs_before_publishing(
    admin: ApiClient, client: TestClient, db: Session, dispatched: list[Any]
) -> None:
    me = admin.get("/api/v1/auth/me").json()
    me = me.get("user", me)
    other = create(admin, manual_graph([], []), name="Helper", enable=False)
    source = create(admin, _rich_graph(me["id"], other["id"]), name="Rich", enable=False)
    file = admin.get(f"{FLOW}/workflows/{source['id']}/export").json()

    lee, lee_id = _user(admin, client, "lee")
    r = _import(lee, file)
    assert r.status_code == 201, r.text
    imported, review = r.json()["workflow"], r.json()["review"]
    assert imported["enabled"] is False and imported["origin"] == "import" and imported["version"] is None
    assert (
        imported["scope"] == "personal" and imported["owner"]["id"] == lee_id and imported["name"] == "Rich"
    )
    # The same graph, minus what was stripped, and the "permanently" option turned off.
    original = {n["id"]: n for n in file["graph"]["nodes"]}
    draft = {n["id"]: n for n in imported["draft"]["nodes"]}
    assert set(draft) == set(original)
    assert [(e["source"], e["target"]) for e in imported["draft"]["edges"]] == [
        (e["source"], e["target"]) for e in file["graph"]["edges"]
    ]
    for node_id, n in original.items():
        assert draft[node_id]["type"] == n["type"]
        if node_id != "shred":
            assert draft[node_id]["config"] == n["config"], node_id
    assert draft["shred"]["config"] == {"confirm_permanent": False, "note": "keep"}
    # The review.
    assert review["permissions"] == ["flow.use", "playlists.create"]
    assert review["permissions_missing"] == []
    assert review["destructive"] == [{"node_id": "shred", "label": "Shred", "message": "Turned off on import: "
                                      "confirm_permanent. Turn it on in the editor only if you mean it."}]  # fmt: skip
    assert [e["node_id"] for e in review["external"]] == ["hook"]
    assert review["modules_missing"] == []
    setup = {(s["node_id"], s["field"]) for s in review["needs_setup"]}
    assert {("hook", "secret"), ("pick", "playlist_id"), ("child", "workflow_id"), ("ask", "users"),
            (None, "variables.target")} <= setup  # fmt: skip
    assert review["validation"]["errors"]  # required settings are empty: it can't be published yet
    # It never runs before the person reviews, publishes and enables it.
    assert lee.patch(f"{FLOW}/workflows/{imported['id']}", json={"enabled": True}).status_code == 409
    assert lee.post(f"{FLOW}/workflows/{imported['id']}/run", json={}).status_code == 409
    assert lee.post(f"{FLOW}/workflows/{imported['id']}/publish").status_code == 422
    row = db.get(FlowWorkflow, uuid.UUID(imported["id"]))
    assert row is not None and row.current_version is None and row.enabled is False


def test_import_refuses_bad_files_and_system_scope_for_non_admins(
    admin: ApiClient, client: TestClient
) -> None:
    good = {"format": "sonara-flow", "format_version": 1, "name": "Hello", "scope": "personal",
            "graph": manual_graph([node("tell", "action.notify.in_app", title="Hi")], [("start", "tell")])}  # fmt: skip
    assert _import(admin, good).status_code == 201

    def refused(change: Any, status: int = 422) -> dict[str, Any]:
        bad = copy.deepcopy(good)
        change(bad)
        r = _import(admin, bad)
        assert r.status_code == status, r.text
        return r.json()["error"]  # type: ignore[no-any-return]

    assert "file.format" in refused(lambda f: f.update(format="n8n"))["details"]["fields"]
    assert "newer Sonara" in str(refused(lambda f: f.update(format_version=2))["details"])
    assert "file.name" in refused(lambda f: f.pop("name"))["details"]["fields"]
    assert "file.surprise" in refused(lambda f: f.update(surprise=True))["details"]["fields"]
    assert "file.min_sonara" in refused(lambda f: f.update(min_sonara="99.0.0"))["details"]["fields"]
    assert (
        "Unknown node type"
        in refused(lambda f: f["graph"]["nodes"].append(node("x", "action.nope")))["message"]
    )
    loop = refused(lambda f: f["graph"]["edges"].append({"id": "back", "source": "tell", "source_port": "out",
                                                         "target": "tell", "target_port": "in"}))  # fmt: skip
    assert "connected to itself" in loop["message"]
    assert (
        "Add a trigger"
        in refused(lambda f: (f["graph"]["nodes"].pop(0), f["graph"]["edges"].clear()))["message"]
    )
    assert refused(lambda f: f.update(options={"concurrency": 99}))["details"]["fields"]
    huge = refused(lambda f: f["graph"]["variables"].append(
        {"name": "big", "type": "text", "value": "x" * (2 * 1024 * 1024 + 10)}), status=413)  # fmt: skip
    assert huge["code"] == "payload_too_large"
    assert _import(admin, "not an object").status_code == 422  # type: ignore[arg-type]

    # System files: system for people who manage Flow, personal for others, refused when it needs system steps.
    system = {**copy.deepcopy(good), "scope": "system"}
    r = _import(admin, system)
    assert r.json()["workflow"]["scope"] == "system" and r.json()["review"]["scope_changed"] is False
    lee, _ = _user(admin, client, "lee")
    r = _import(lee, system)
    assert r.status_code == 201 and r.json()["workflow"]["scope"] == "personal"
    assert r.json()["review"]["scope_changed"] is True
    system["graph"]["nodes"].append(node("sys", "test.system_only"))
    system["graph"]["edges"].append({"id": "e9", "source": "tell", "source_port": "out", "target": "sys",
                                     "target_port": "in"})  # fmt: skip
    r = _import(lee, system)
    assert r.status_code == 403 and r.json()["error"]["details"]["missing"] == ["flow.manage"]
    assert _import(admin, system).status_code == 201
    # Options only Flow administrators may raise are dropped for others.
    raised = {**copy.deepcopy(good), "options": {"max_runs_per_hour": 9000, "cooldown_s": 5}}
    assert _import(lee, raised).json()["workflow"]["options"] == {"cooldown_s": 5}


def test_destructive_options_are_forced_off_on_import(admin: ApiClient) -> None:
    file = {"format": "sonara-flow", "format_version": 1, "name": "Cleanup",
            "graph": manual_graph([node("shred", "test.shred", confirm_permanent=True),
                                   node("gone", "module.community.example.gone.wipe", delete_files=True, keep=True),
                                   node("hook", "test.shred", confirm_permanent=False),
                                   node("retag", "test.retag", change_locked=True, confirm_permanent=True)],
                                  [("start", "shred"), ("shred", "gone"), ("gone", "hook"), ("hook", "retag")])}  # fmt: skip
    r = _import(admin, file)
    assert r.status_code == 201, r.text
    draft = {n["id"]: n["config"] for n in r.json()["workflow"]["draft"]["nodes"]}
    assert draft["shred"]["confirm_permanent"] is False
    assert draft["gone"] == {"delete_files": False, "keep": True}
    assert draft["retag"] == {"change_locked": False, "confirm_permanent": False}  # in any node
    review = r.json()["review"]
    assert [(d["node_id"], d["message"].split(".")[0]) for d in review["destructive"]] == [
        ("shred", "Turned off on import: confirm_permanent"), ("gone", "Turned off on import: delete_files"),
        ("hook", "Can make changes that can't be undone"),
        ("retag", "Turned off on import: change_locked, confirm_permanent")]  # fmt: skip
    assert review["modules_missing"] == [{"id": "community.example.gone", "version": ""}]
    assert [e["node_id"] for e in review["external"]] == ["gone"]
    assert any("isn't installed" in w["message"] for w in review["validation"]["warnings"])


def test_import_drops_secrets_a_file_carries(admin: ApiClient) -> None:
    file = {"format": "sonara-flow", "format_version": 1, "name": "Hook",
            "graph": graph([node("hook", "trigger.webhook", secret="plain-text-secret"),
                            node("tell", "action.notify.in_app", title="Hi")], [("hook", "tell")])}  # fmt: skip
    r = _import(admin, file)
    hook = next(n for n in r.json()["workflow"]["draft"]["nodes"] if n["id"] == "hook")
    assert hook["config"]["secret"] is None
    assert {"node_id": "hook", "field": "secret"} in r.json()["review"]["needs_setup"]


# --- templates ---------------------------------------------------------------------------------------------------

REGISTRY_URL = "https://registry.example.org/registry.json"


class FakeRegistry:
    """A Sonara registry (v2) with its release files behind fake DNS, official entries signed."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.files: dict[str, bytes] = {}
        self.entries: list[dict[str, Any]] = []

    @property
    def public_key(self) -> str:
        raw = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def add(self, template: dict[str, Any], *, official: bool, **entry_extra: Any) -> None:
        url = f"https://files.example.org/{template['id']}/{template['version']}/template.json"
        raw = json.dumps(template).encode()
        self.files[url] = raw
        release = {"version": template["version"], "manifest_url": url,
                   "manifest_sha256": hashlib.sha256(raw).hexdigest(), "minimum_sonara_version": "1.0.0"}  # fmt: skip
        if official:
            release["manifest_signature"] = base64.b64encode(self.key.sign(raw)).decode()
        entry = {"type": "template", "kind": template["kind"], "id": template["id"], "name": template["name"],
                 "description": template.get("description", ""), "license": "AGPL-3.0-only",
                 "repository": "https://github.com/Open-Sonara/Sonara-Templates", "releases": [release],
                 **entry_extra}  # fmt: skip
        if official:
            entry["official_signature"] = base64.b64encode(self.key.sign(registry.canonical(entry))).decode()
        self.entries.append(entry)

    def publish(self) -> None:
        raw = json.dumps({"registry_version": 2, "name": "Sonara registry", "entries": self.entries}).encode()
        self.files[REGISTRY_URL] = raw
        self.files[REGISTRY_URL + ".sig"] = base64.b64encode(self.key.sign(raw))

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = f"https://{request.headers.get('host') or request.url.host}{request.url.path}"
        return httpx.Response(200, content=self.files[url]) if url in self.files else httpx.Response(404)


@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    fake = FakeRegistry()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    cfg = get_settings()
    monkeypatch.setattr(cfg, "registry_url", REGISTRY_URL)
    monkeypatch.setattr(cfg, "registry_public_key", fake.public_key)
    monkeypatch.setattr(cfg, "official_public_key", fake.public_key)
    get_redis().delete(*(list(get_redis().keys("modules:registry*")) or ["none"]))
    return fake


def _flow_template(template_id: str, name: str, file: dict[str, Any]) -> dict[str, Any]:
    return {"id": template_id, "type": "template", "kind": "workflow", "name": name, "version": "1.0.0",
            "author": "Zoey Hart", "license": "AGPL-3.0-only", "description": f"{name}.",
            "minimum_sonara_version": "1.0.0", "content": file}  # fmt: skip


def test_templates_are_listed_and_used_through_the_review(admin: ApiClient, client: TestClient,
                                                          reg: FakeRegistry) -> None:  # fmt: skip
    assert (
        admin.get(f"{FLOW}/templates").json()["items"] == []
    )  # nothing published yet (or nothing configured)
    file = {"format": "sonara-flow", "format_version": 1, "name": "Gym playlist", "scope": "personal",
            "min_sonara": "1.1.0",
            "graph": graph([node("imported", "trigger.track.imported"),
                            node("pick", "test.pick_playlist", playlist_id=None),
                            node("shred", "test.shred", confirm_permanent=True)],
                           [("imported", "pick"), ("pick", "shred")]),
            "requires": {"permissions": ["playlists.create"], "modules": []},
            "needs_setup": [{"node_id": "pick", "field": "playlist_id"},
                            {"node_id": "shred", "field": "confirm_permanent"}]}  # fmt: skip
    reg.add(_flow_template("io.github.open-sonara.flow.gym", "Gym playlist", file), official=True,
            categories=["playlists", "library"], requires={"permissions": ["playlists.create"], "modules": []})  # fmt: skip
    reg.add(_flow_template("community.someone.flow.gym-copy", "Gym copy", file), official=False)
    reg.add({"id": "io.github.open-sonara.focus", "type": "template", "kind": "layout", "name": "Focus",
             "version": "1.0.0", "content": {"panels": []}}, official=True)  # fmt: skip
    broken = copy.deepcopy(file)
    broken["format_version"] = 7
    reg.add(_flow_template("community.someone.flow.broken", "Broken", broken), official=False)
    reg.publish()
    get_redis().delete(*(list(get_redis().keys("modules:registry*")) or ["none"]))

    listed = admin.get(f"{FLOW}/templates").json()
    assert listed["configured"] is True
    items = {t["id"]: t for t in listed["items"]}
    assert set(items) == {
        "io.github.open-sonara.flow.gym",
        "community.someone.flow.gym-copy",
        "community.someone.flow.broken",
    }  # layouts aren't workflow templates
    official = items["io.github.open-sonara.flow.gym"]
    assert official["source"] == "official" and official["signed"] is True
    assert official["tags"] == ["playlists", "library"] and official["requires"]["permissions"] == [
        "playlists.create"
    ]
    assert listed["items"][0]["id"] == "io.github.open-sonara.flow.gym"  # official first
    community = items["community.someone.flow.gym-copy"]
    assert community["source"] == "registry" and community["signed"] is False
    assert community["requires"] == {"permissions": [], "modules": []}

    lee, lee_id = _user(admin, client, "lee")
    r = lee.post(f"{FLOW}/templates/io.github.open-sonara.flow.gym/use")
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["enabled"] is False and made["origin"] == "template" and made["version"] is None
    assert made["owner"]["id"] == lee_id and made["name"] == "Gym playlist"
    assert {"node_id": "pick", "field": "playlist_id"} in made["review"]["needs_setup"]
    assert {"node_id": "shred", "field": "confirm_permanent"} in made["review"]["needs_setup"]  # to turn on
    assert made["review"]["destructive"][0]["node_id"] == "shred"
    shred = next(n for n in made["draft"]["nodes"] if n["id"] == "shred")
    assert shred["config"]["confirm_permanent"] is False
    r = lee.post(f"{FLOW}/templates/community.someone.flow.gym-copy/use", json={"name": "Mine"})
    assert r.status_code == 201 and r.json()["origin"] == "registry" and r.json()["name"] == "Mine"
    assert lee.post(f"{FLOW}/templates/io.github.open-sonara.focus/use").status_code == 404
    assert lee.post(f"{FLOW}/templates/community.someone.flow.broken/use").status_code == 422
    assert lee.post(f"{FLOW}/templates/community.nobody.nothing/use").status_code == 404
    # The registry's own template endpoint applies workflow templates the same way.
    applied = lee.post("/api/v1/registry/templates/io.github.open-sonara.flow.gym/apply", json={}).json()
    assert applied["kind"] == "workflow" and applied["review"]["needs_setup"]
    assert lee.get(f"{FLOW}/workflows/{applied['workflow_id']}").json()["enabled"] is False


# --- module-provided nodes ---------------------------------------------------------------------------------------


class FakeModule:
    """The Podcasts module behind fake DNS: activation, health and automation actions (signature checked)."""

    def __init__(self) -> None:
        self.secret: str | None = None
        self.activations: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []
        self.mode = "ok"

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.18.0.9", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if path == "/sonara/v1/activate":
            self.activations.append(body)
            self.secret = body["secret"]
            return httpx.Response(200, json={})
        assert self.secret is not None
        expected = client.signature(self.secret, request.headers["x-sonara-timestamp"], request.method, path,
                                    request.content)  # fmt: skip
        assert hmac.compare_digest(expected, request.headers["x-sonara-signature"]), "bad signature"
        if path == "/sonara/v1/health":
            return httpx.Response(200, json={"status": "ok"})
        if path.startswith("/sonara/v1/automation/actions/"):
            self.calls.append({"path": path, "body": body, "user": request.headers.get("x-sonara-user")})
            if self.mode == "timeout":
                raise httpx.ReadTimeout("no answer", request=request)
            if self.mode == "500":
                return httpx.Response(500, json={"error": "down"})
            if self.mode == "error":
                return httpx.Response(
                    200, json={"error": {"code": "quota", "message": "Out of quota", "retry": False}}
                )
            if self.mode == "huge":
                return httpx.Response(200, json={"outputs": {"blob": "x" * 300_000}})
            if body["context"]["dry_run"]:
                return httpx.Response(
                    200, json={"outputs": {"tagged": False}, "would": f"Tag as {body['config']['tag']}"}
                )
            return httpx.Response(
                200, json={"outputs": {"tagged": True, "echo": body["config"].get("token")}}
            )
        return httpx.Response(404, json={"error": "unknown"})


@pytest.fixture
def mod(monkeypatch: pytest.MonkeyPatch) -> FakeModule:
    fake = FakeModule()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    hooks.forget_targets()
    return fake


def _install(admin: ApiClient, mod: FakeModule, *, grant: tuple[str, ...] = ("automation:triggers",
                                                                             "automation:actions")) -> str:  # fmt: skip
    """Register, review and enable the module; returns its service API key."""
    assert admin.post("/api/v1/modules", json={"manifest": MANIFEST}).status_code == 201
    deny = [p for p in MANIFEST["permissions"] if p not in grant]
    r = admin.post(f"/api/v1/modules/{MODULE_ID}/permissions", json={"grant": list(grant), "deny": deny})
    assert r.status_code == 200, r.text
    r = admin.post(f"/api/v1/modules/{MODULE_ID}/enable")
    assert r.status_code == 200 and r.json()["module"]["status"] == "enabled", r.text
    return str(mod.activations[-1]["api_key"] or "")


def _fire(admin: ApiClient, key: str, **body: Any) -> Any:
    return admin.client.post("/api/v1/modules/self/automation/events", json=body,
                             headers={"Authorization": f"Bearer {key}"})  # fmt: skip


def test_module_trigger_fires_an_execution(admin: ApiClient, client: TestClient, mod: FakeModule, db: Session,
                                           dispatched: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    key = _install(admin, mod)
    assert key.startswith("snr_")
    report = admin.post("/api/v1/modules/validate", json={"manifest": MANIFEST}).json()
    assert report["automation"]["triggers"] == [{"id": "new_episode", "label": "New episode"}]
    assert {"automation:triggers", "automation:actions"} <= {p["id"] for p in report["permissions"]}
    trigger_type = f"trigger.module.{MODULE_ID}.new_episode"
    catalogue = {n["type"]: n for n in admin.get(f"{FLOW}/nodes").json()["nodes"]}
    assert (
        catalogue[trigger_type]["available"] is True and catalogue[trigger_type]["module"]["id"] == MODULE_ID
    )
    assert {"title", "event.id"} <= {p["path"] for p in catalogue[trigger_type]["produces"]}

    g = graph([node("ep", trigger_type), node("tell", "action.notify.in_app", title="New: {{trigger.title}}")],
              [("ep", "tell")])  # fmt: skip
    workflow = create(admin, g, name="Episodes", scope="system")
    lee, lee_id = _user(admin, client, "lee")
    personal = create(lee, g, name="Lee's episodes")

    r = _fire(admin, key, trigger="new_episode", payload={"title": "Episode 1"})
    assert r.status_code == 202, r.text
    assert r.json()["listening"] is True and r.json()["trigger"] == trigger_type
    drain(dispatched)
    runs = admin.get(f"{FLOW}/executions?workflow_id={workflow['id']}").json()["items"]
    assert [x["state"] for x in runs] == ["completed"]
    done = execution(admin, runs[0]["id"])
    assert steps(done)["tell"]["output"]["title"] == "New: Episode 1"
    # A system event: a personal workflow whose owner may see the library gets it too.
    assert [
        x["state"] for x in lee.get(f"{FLOW}/executions?workflow_id={personal['id']}").json()["items"]
    ] == ["completed"]

    # Checks: declared triggers only, reserved keys, people who share their activity, sessions can't fire.
    assert _fire(admin, key, trigger="unknown").status_code == 422
    assert _fire(admin, key, trigger="new_episode", payload={"user_id": "x"}).status_code == 422
    assert _fire(admin, key, trigger="new_episode", payload={"blob": "x" * 70_000}).status_code == 413
    refused = _fire(admin, key, trigger="new_episode", payload={"title": "Mine"}, user_id=lee_id)
    assert refused.status_code == 403 and refused.json()["error"]["details"]["reason"] == "not_shared"
    assert lee.put("/api/v1/me/module-sharing", json={"share_activity": True}).status_code == 200
    me = admin.get("/api/v1/auth/me").json()
    admin_id = me.get("user", me)["id"]
    assert admin.put("/api/v1/me/module-sharing", json={"share_activity": True}).status_code == 200
    assert (
        _fire(admin, key, trigger="new_episode", payload={"title": "For admin"}, user_id=admin_id).status_code
        == 202
    )
    drain(dispatched)
    lee_runs = lee.get(f"{FLOW}/executions?workflow_id={personal['id']}").json()["items"]
    assert len(lee_runs) == 1  # an event about the admin never reaches Lee's workflow
    assert (
        _fire(admin, key, trigger="new_episode", payload={"title": "For Lee"}, user_id=lee_id).status_code
        == 202
    )
    drain(dispatched)
    lee_runs = lee.get(f"{FLOW}/executions?workflow_id={personal['id']}").json()["items"]
    assert len(lee_runs) == 2
    assert steps(execution(lee, lee_runs[0]["id"]))["tell"]["output"]["title"] == "New: For Lee"
    assert (
        admin.post("/api/v1/modules/self/automation/events", json={"trigger": "new_episode"}).status_code
        == 403
    )
    # Rate limit per module.
    monkeypatch.setattr(automation, "FIRE_RATE", (1, 60))
    get_redis().flushall()
    assert _fire(admin, key, trigger="new_episode").status_code == 202
    assert _fire(admin, key, trigger="new_episode").status_code == 429


def test_module_action_is_signed_honours_timeouts_errors_and_dry_runs(admin: ApiClient, mod: FakeModule, db: Session,
                                                                      dispatched: list[Any]) -> None:  # fmt: skip
    _install(admin, mod)
    tag, purge = f"module.{MODULE_ID}.tag", f"module.{MODULE_ID}.purge"
    catalogue = {n["type"]: n for n in admin.get(f"{FLOW}/nodes").json()["nodes"]}
    assert catalogue[tag]["dry_run"] == "simulated" and catalogue[purge]["dry_run"] == "skipped"
    assert catalogue[purge]["destructive"] is True and catalogue[purge]["permission"] is None
    assert [f["key"] for f in catalogue[tag]["fields"]] == ["tag", "token"] and catalogue[tag]["fields"][1][
        "secret"
    ]
    g = manual_graph([node("tag", tag, tag="{{trigger.input.label}}", token="t0ken-s3cret"),
                      node("purge", purge, confirm_permanent=True)], [("start", "tag"), ("tag", "purge")])  # fmt: skip
    workflow = create(admin, g, name="Tagger")
    draft_tag = next(n for n in admin.get(f"{FLOW}/workflows/{workflow['id']}").json()["draft"]["nodes"]
                     if n["id"] == "tag")  # fmt: skip
    assert draft_tag["config"]["token"] == "__set__"

    done = run(admin, workflow["id"], dispatched, input={"label": "news"})
    assert done["state"] == "completed", done
    call = mod.calls[0]
    me = admin.get("/api/v1/auth/me").json()
    assert call["path"] == "/sonara/v1/automation/actions/tag"
    assert call["body"]["action"] == "tag" and call["body"]["config"] == {
        "tag": "news",
        "token": "t0ken-s3cret",
    }
    context = call["body"]["context"]
    assert context["execution_id"] == done["id"] and context["workflow_id"] == workflow["id"]
    assert context["test"] is False and context["dry_run"] is False and context["node_id"] == "tag"
    assert context["user_id"] == me.get("user", me)["id"] == call["user"] and context["scope"] == "personal"
    output = steps(done)["tag"]["output"]
    assert output["tagged"] is True and "t0ken-s3cret" not in json.dumps(output)  # secrets are scrubbed
    assert [c["path"] for c in mod.calls] == [
        "/sonara/v1/automation/actions/tag",
        "/sonara/v1/automation/actions/purge",
    ]

    # A test run: tag declares dry runs (called with dry_run: true), purge doesn't (skipped).
    mod.calls.clear()
    r = admin.post(
        f"{FLOW}/workflows/{workflow['id']}/test", json={"sample": {"payload": {"input": {"label": "x"}}}}
    )
    assert r.status_code == 200, r.text
    drain(dispatched)
    tested = execution(admin, r.json()["id"])
    assert [c["body"]["context"]["dry_run"] for c in mod.calls] == [True]
    assert mod.calls[0]["body"]["context"]["test"] is True
    assert steps(tested)["tag"]["output"] == {"tagged": False, "simulated": True, "would": "Tag as x"}
    assert steps(tested)["purge"]["output"] == {"simulated": True, "skipped": True}

    # Failures: the module's own error, a timeout, HTTP 500, an answer that's too large.
    for mode, code in (("error", "quota"), ("timeout", "module_timeout"), ("500", "module_error"),
                       ("huge", "module_bad_response")):  # fmt: skip
        mod.mode = mode
        failed = run(admin, workflow["id"], dispatched, input={"label": "news"})
        assert failed["state"] == "failed", (mode, failed)
        assert steps(failed)["tag"]["error"]["code"] == code, mode
    mod.mode = "ok"


def test_module_nodes_are_unavailable_when_the_module_is_disabled(admin: ApiClient, mod: FakeModule,
                                                                  dispatched: list[Any]) -> None:  # fmt: skip
    _install(admin, mod)
    tag = f"module.{MODULE_ID}.tag"
    g = manual_graph([node("tag", tag, tag="x")], [("start", "tag")])
    workflow = create(admin, g, name="Tagger", enable=False)
    # Export names the module it needs.
    file = admin.get(f"{FLOW}/workflows/{workflow['id']}/export").json()
    assert file["requires"]["modules"] == [{"id": MODULE_ID, "version": ">=1.2.0"}]

    assert admin.post(f"/api/v1/modules/{MODULE_ID}/disable").status_code == 200
    catalogue = {n["type"]: n for n in admin.get(f"{FLOW}/nodes").json()["nodes"]}
    assert catalogue[tag]["available"] is False and "isn't enabled" in catalogue[tag]["unavailable_reason"]
    validation = admin.post(f"{FLOW}/workflows/{workflow['id']}/validate", json={"graph": g}).json()
    assert any("isn't enabled" in w["message"] for w in validation["warnings"]) and not validation["errors"]
    r = admin.post(f"{FLOW}/workflows/{workflow['id']}/publish")
    assert r.status_code == 422 and "isn't enabled" in json.dumps(r.json())
    r = admin.patch(f"{FLOW}/workflows/{workflow['id']}", json={"enabled": True})
    assert r.status_code == 422  # the published version uses a node that's gone
    failed = run(admin, workflow["id"], dispatched)
    assert failed["state"] == "failed" and steps(failed)["tag"]["error"]["code"] == "unknown_node"
    # Importing it now lists the module as missing.
    review = _import(admin, file).json()["review"]
    assert review["modules_missing"] == [{"id": MODULE_ID, "version": ">=1.2.0"}]


def test_module_nodes_need_their_permission(admin: ApiClient, mod: FakeModule) -> None:
    _install(admin, mod, grant=("automation:triggers",))
    catalogue = {n["type"]: n for n in admin.get(f"{FLOW}/nodes").json()["nodes"]}
    action = catalogue[f"module.{MODULE_ID}.tag"]
    assert action["available"] is False and "automation:actions" in action["unavailable_reason"]
    assert catalogue[f"trigger.module.{MODULE_ID}.new_episode"]["available"] is True


def test_notifications_from_module_triggers_reach_the_owner(admin: ApiClient, mod: FakeModule, db: Session,
                                                            dispatched: list[Any]) -> None:  # fmt: skip
    key = _install(admin, mod)
    g = graph([node("ep", f"trigger.module.{MODULE_ID}.new_episode"),
               node("tell", "action.notify.in_app", title="Episode {{trigger.title}}")], [("ep", "tell")])  # fmt: skip
    create(admin, g, name="Tell me")
    assert _fire(admin, key, trigger="new_episode", payload={"title": "42"}).status_code == 202
    drain(dispatched)
    db.expire_all()
    assert db.scalar(select(Notification).where(Notification.title == "Episode 42")) is not None
