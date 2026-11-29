"""Helpers for Sonara Flow tests: graph builders, workflow setup over the API, and running flow tasks."""

from __future__ import annotations

import uuid
from typing import Any

from sonara.db.session import session_scope
from tests.helpers import ApiClient

_FLOW = "/api/v1/flow"


def node(node_id: str, type_name: str, *, disabled: bool = False, label: str | None = None,
         **config: Any) -> dict[str, Any]:  # fmt: skip
    return {"id": node_id, "type": type_name, "label": label, "position": {"x": 0, "y": 0}, "config": config,
            "group": None, "disabled": disabled}  # fmt: skip


def graph(nodes: list[dict[str, Any]], edges: list[tuple[str, str] | tuple[str, str, str]],
          variables: list[dict[str, Any]] | None = None) -> dict[str, Any]:  # fmt: skip
    out_edges = []
    for i, edge in enumerate(edges):
        source, target = edge[0], edge[1]
        port = edge[2] if len(edge) > 2 else "out"
        out_edges.append({"id": f"e{i}", "source": source, "source_port": port, "target": target,
                          "target_port": "in"})  # fmt: skip
    return {
        "schema": 1,
        "nodes": nodes,
        "edges": out_edges,
        "groups": [],
        "notes": [],
        "variables": variables or [],
    }


def manual_graph(nodes: list[dict[str, Any]], edges: list[Any], **kw: Any) -> dict[str, Any]:
    return graph([node("start", "trigger.manual"), *nodes], edges, **kw)


def create(api: ApiClient, g: dict[str, Any], *, name: str = "Test flow", scope: str = "personal",
           options: dict[str, Any] | None = None, publish: bool = True, enable: bool = True) -> dict[str, Any]:  # fmt: skip
    body: dict[str, Any] = {"name": name, "scope": scope, "graph": g}
    if options:
        body["options"] = options
    r = api.post(f"{_FLOW}/workflows", json=body)
    assert r.status_code == 201, r.text
    workflow = r.json()
    if publish:
        r = api.post(f"{_FLOW}/workflows/{workflow['id']}/publish")
        assert r.status_code == 200, r.text
        workflow = r.json()["workflow"] | {"webhooks": r.json()["webhooks"]}
    if enable:
        r = api.patch(f"{_FLOW}/workflows/{workflow['id']}", json={"enabled": True})
        assert r.status_code == 200, r.text
        workflow = r.json() | {"webhooks": workflow.get("webhooks", [])}
    return workflow


def drain(dispatched: list[tuple[str, dict[str, Any]]], *, limit: int = 2000) -> int:
    """Run captured ``flow.*`` tasks synchronously (and the ones they queue) until none are left."""
    from sonara.services.flow import engine, intake

    ran = 0
    while True:
        tasks = [(name, kwargs) for name, kwargs in dispatched if name.startswith("flow.")]
        if not tasks:
            return ran
        dispatched[:] = [(name, kwargs) for name, kwargs in dispatched if not name.startswith("flow.")]
        for name, kwargs in tasks:
            ran += 1
            assert ran < limit, "flow tasks didn't settle"
            if name == "flow.step":
                engine.run_step(uuid.UUID(kwargs["step_id"]))
            elif name == "flow.match":
                intake.match_event(uuid.UUID(kwargs["event_id"]))
            elif name == "flow.dispatch":
                with session_scope() as db:
                    engine.dispatch_pending(db)


def run(api: ApiClient, workflow_id: str, dispatched: list[tuple[str, dict[str, Any]]], *, settle: bool = True,
        **body: Any) -> dict[str, Any]:  # fmt: skip
    r = api.post(f"{_FLOW}/workflows/{workflow_id}/run", json=body)
    assert r.status_code == 200, r.text
    if settle:
        drain(dispatched)
    return execution(api, r.json()["id"])


def execution(api: ApiClient, execution_id: str) -> dict[str, Any]:
    r = api.get(f"{_FLOW}/executions/{execution_id}")
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def steps(ex: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Steps by node id (top-level scope), and ``node@scope`` for For Each iterations."""
    out = {}
    for step in ex["steps"]:
        out[step["node_id"] if not step["scope"] else f"{step['node_id']}@{step['scope']}"] = step
    return out


def set_flow_settings(api: ApiClient, **values: Any) -> None:
    current = api.get("/api/v1/settings/flow").json()
    r = api.put("/api/v1/settings/flow", json={**current, **values})
    assert r.status_code == 200, r.text
