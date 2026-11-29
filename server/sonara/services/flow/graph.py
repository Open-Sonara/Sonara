"""Workflow graphs (schema 1, contract §3): structure helpers for the engine and validation for the editor.

:func:`validate` returns ``{"errors": [...], "warnings": [...]}``; each problem is
``{node_id, field, message, position}``. Drafts are saved whatever they contain; publishing needs no errors.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import deque
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any

from croniter import croniter

from sonara.services.flow import conditions, expr
from sonara.services.flow.nodes import ENTITY_FIELDS, Field, NodeType, get
from sonara.services.flow.nodes.base import MAX_USERS

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

SCHEMA = 1
MAX_NODES = 300
MAX_EDGES = 600
MAX_NODE_CONFIG = 64 * 1024
MAX_GRAPH = 1024 * 1024
MAX_LOOP_NESTING = 4
NODE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
VARIABLE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
VARIABLE_TYPES = ("text", "number", "boolean", "date", "duration", "bytes", "list", "enum", "object")
SECRET_SET = "__set__"  # noqa: S105 - the placeholder the API shows for a stored secret
_ENCRYPTED = "enc:v1:"


def empty_graph() -> dict[str, Any]:
    return {"schema": SCHEMA, "nodes": [], "edges": [], "groups": [], "notes": [], "variables": []}


def canonical(graph: dict[str, Any]) -> str:
    return json.dumps(graph, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def checksum(graph: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(graph).encode("utf-8")).hexdigest()


def normalize(graph: Any) -> dict[str, Any]:
    """Fill missing lists and node keys so the rest of the code can rely on the shape (no validation)."""
    if not isinstance(graph, dict):
        return empty_graph()
    out = {**empty_graph(), **{k: v for k, v in graph.items() if k in empty_graph()}}
    for key in ("nodes", "edges", "groups", "notes", "variables"):
        if not isinstance(out[key], list):
            out[key] = []
    nodes = []
    for node in out["nodes"]:
        if isinstance(node, dict):
            nodes.append({"label": None, "position": {"x": 0, "y": 0}, "config": {}, "group": None,
                          "disabled": False, **node})  # fmt: skip
    out["nodes"] = nodes
    out["edges"] = [e for e in out["edges"] if isinstance(e, dict)]
    return out


# --- structure -------------------------------------------------------------------------------------------------


@dataclass
class Graph:
    """A parsed graph: nodes by id, edges by endpoint, and the derived structure the engine needs."""

    raw: dict[str, Any]
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    out_edges: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    in_edges: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    @classmethod
    def of(cls, raw: dict[str, Any]) -> Graph:
        graph = cls(normalize(raw))
        for node in graph.raw["nodes"]:
            if isinstance(node.get("id"), str):
                graph.nodes.setdefault(node["id"], node)
        for edge in graph.raw["edges"]:
            source, target = edge.get("source"), edge.get("target")
            if source in graph.nodes and target in graph.nodes:
                graph.out_edges.setdefault(source, []).append(edge)
                graph.in_edges.setdefault(target, []).append(edge)
        return graph

    def node_type(self, node_id: str) -> NodeType | None:
        node = self.nodes.get(node_id)
        return get(str(node.get("type"))) if node else None

    def type_of(self, node_id: str) -> str:
        return str(self.nodes[node_id].get("type") or "")

    def triggers(self) -> list[dict[str, Any]]:
        out = []
        for node in self.nodes.values():
            node_type = get(str(node.get("type")))
            if node_type is not None and node_type.category == "trigger":
                out.append(node)
        return out

    def successors(self, node_id: str) -> list[str]:
        return [e["target"] for e in self.out_edges.get(node_id, [])]

    def reachable(self, start: str, *, port: str | None = None) -> set[str]:
        """Nodes reachable from ``start`` (not including it); ``port`` limits the first hop to one port."""
        first = [
            e["target"] for e in self.out_edges.get(start, []) if port is None or e.get("source_port") == port
        ]
        seen: set[str] = set()
        queue = deque(first)
        while queue:
            current = queue.popleft()
            if current in seen:
                continue
            seen.add(current)
            queue.extend(self.successors(current))
        return seen

    @cached_property
    def loops(self) -> dict[str, set[str]]:
        """For Each node id -> its body (every node reachable from its ``item`` port)."""
        return {nid: self.reachable(nid, port="item") for nid, node in self.nodes.items()
                if node.get("type") == "logic.foreach"}  # fmt: skip

    def enclosing_loops(self, node_id: str) -> list[str]:
        """The For Each nodes whose body holds ``node_id``, outermost first."""
        loops = [loop for loop, body in self.loops.items() if node_id in body]
        return sorted(loops, key=lambda loop: len(self.loops[loop]), reverse=True)

    def sinks(self, loop_id: str) -> list[str]:
        body = self.loops.get(loop_id, set())
        return sorted(n for n in body if not self.out_edges.get(n))

    @cached_property
    def branches(self) -> dict[str, list[tuple[str, set[str]]]]:
        """Parallel node id -> [(branch head, nodes only that head reaches, head included)]."""
        out: dict[str, list[tuple[str, set[str]]]] = {}
        for nid, node in self.nodes.items():
            if node.get("type") != "logic.parallel":
                continue
            heads = list(dict.fromkeys(e["target"] for e in self.out_edges.get(nid, [])))
            reach = {h: {h} | self.reachable(h) for h in heads}
            branches = []
            for head in heads:
                others = set().union(*(reach[h] for h in heads if h != head)) if len(heads) > 1 else set()
                branches.append((head, reach[head] - others))
            out[nid] = branches
        return out

    def cycle(self) -> list[str] | None:
        """One cycle's nodes, or None for a DAG (iterative DFS)."""
        color: dict[str, int] = {}
        parent: dict[str, str] = {}
        for start in self.nodes:
            if color.get(start):
                continue
            stack: list[tuple[str, int]] = [(start, 0)]
            color[start] = 1
            while stack:
                current, index = stack[-1]
                successors = self.successors(current)
                if index < len(successors):
                    stack[-1] = (current, index + 1)
                    nxt = successors[index]
                    if color.get(nxt) == 1:
                        path = [nxt]
                        walk = current
                        while walk != nxt:
                            path.append(walk)
                            walk = parent[walk]
                        return list(reversed(path))
                    if not color.get(nxt):
                        color[nxt] = 1
                        parent[nxt] = current
                        stack.append((nxt, 0))
                else:
                    color[current] = 2
                    stack.pop()
        return None


# --- secrets ---------------------------------------------------------------------------------------------------


def secret_fields(node_type: NodeType | None) -> list[str]:
    return [f.key for f in node_type.fields if f.secret] if node_type else []


def is_encrypted(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(_ENCRYPTED)


def encrypt(value: str) -> str:
    from sonara.core.crypto import encrypt_secret

    return _ENCRYPTED + encrypt_secret(value).decode("ascii")


def decrypt(value: Any) -> Any:
    if not is_encrypted(value):
        return value
    from sonara.core.crypto import CredentialDecryptionError, decrypt_secret

    try:
        return decrypt_secret(value[len(_ENCRYPTED) :].encode("ascii"))
    except CredentialDecryptionError:
        return None


def seal_secrets(graph: dict[str, Any], previous: list[dict[str, Any] | None]) -> dict[str, Any]:
    """Encrypt new secret values; ``"__set__"`` keeps the stored one (looked up by node id in ``previous``)."""
    graph = normalize(graph)
    lookups = [Graph.of(p) for p in previous if p]
    for node in graph["nodes"]:
        keys = secret_fields(get(str(node.get("type"))))
        if not keys or not isinstance(node.get("config"), dict):
            continue
        config = dict(node["config"])
        for key in keys:
            value = config.get(key)
            if value == SECRET_SET:
                kept = None
                for lookup in lookups:
                    old = lookup.nodes.get(node.get("id"), {}).get("config") or {}
                    if is_encrypted(old.get(key)):
                        kept = old[key]
                        break
                config[key] = kept
            elif isinstance(value, str) and value and not is_encrypted(value):
                config[key] = encrypt(value)
            elif not value:
                config[key] = None
        node["config"] = config
    return graph


def mask_secrets(graph: dict[str, Any] | None, *, strip: bool = False) -> dict[str, Any] | None:
    """The graph as the API shows it: secret values become ``"__set__"`` (or ``None`` with ``strip``)."""
    if graph is None:
        return None
    graph = json.loads(json.dumps(normalize(graph)))
    for node in graph["nodes"]:
        for key in secret_fields(get(str(node.get("type")))):
            config = node.get("config")
            if isinstance(config, dict) and config.get(key):
                config[key] = None if strip else SECRET_SET
    return graph


def secret_values(graph: dict[str, Any]) -> list[str]:
    """Decrypted secrets of a graph (to scrub them from stored outputs)."""
    out = []
    for node in normalize(graph)["nodes"]:
        for key in secret_fields(get(str(node.get("type")))):
            value = decrypt((node.get("config") or {}).get(key))
            if isinstance(value, str) and len(value) >= 4:
                out.append(value)
    return out


# --- validation ------------------------------------------------------------------------------------------------


class _Problems:
    def __init__(self) -> None:
        self.errors: list[dict[str, Any]] = []
        self.warnings: list[dict[str, Any]] = []

    def error(self, message: str, node_id: str | None = None, field_key: str | None = None,
              position: int | None = None) -> None:  # fmt: skip
        self.errors.append({"node_id": node_id, "field": field_key, "message": message, "position": position})

    def warn(self, message: str, node_id: str | None = None, field_key: str | None = None) -> None:
        self.warnings.append({"node_id": node_id, "field": field_key, "message": message, "position": None})

    def out(self) -> dict[str, list[dict[str, Any]]]:
        return {"errors": self.errors[:500], "warnings": self.warnings[:500]}


def validate(graph: Any, *, scope: str, publish: bool = False, db: Session | None = None) -> dict[str, Any]:
    """Validate a graph for a workflow of ``scope``. ``publish`` makes missing module nodes errors."""
    problems = _Problems()
    if not isinstance(graph, dict):
        problems.error("The graph must be an object.")
        return problems.out()
    if graph.get("schema") != SCHEMA:
        problems.error("Unknown graph schema; expected schema 1.")
    try:
        size = len(canonical(graph).encode("utf-8"))
    except (TypeError, ValueError):
        problems.error("The graph holds values that aren't JSON.")
        return problems.out()
    if size > MAX_GRAPH:
        problems.error(f"The graph is larger than {MAX_GRAPH // 1024} KB.")
        return problems.out()
    for key in ("nodes", "edges", "groups", "notes", "variables"):
        if key in graph and not isinstance(graph[key], list):
            problems.error(f"“{key}” must be a list.")
            return problems.out()
    raw_nodes = graph.get("nodes") or []
    raw_edges = graph.get("edges") or []
    if len(raw_nodes) > MAX_NODES:
        problems.error(f"A workflow can have at most {MAX_NODES} nodes.")
    if len(raw_edges) > MAX_EDGES:
        problems.error(f"A workflow can have at most {MAX_EDGES} connections.")

    group_ids = _validate_decorations(graph, problems)
    node_types = _validate_nodes(raw_nodes, scope, publish, group_ids, problems, db)
    g = Graph.of(graph)
    _validate_edges(raw_edges, g, node_types, problems)
    _validate_variables(graph.get("variables") or [], problems)

    triggers = [nid for nid, t in node_types.items() if t is not None and t.category == "trigger"]
    # a trigger of a missing module is still a trigger (its own problem says why it can't be used)
    module_triggers = [nid for nid, t in node_types.items() if t is None
                       and str(g.nodes.get(nid, {}).get("type", "")).startswith("trigger.module.")]  # fmt: skip
    if not triggers and not module_triggers:
        problems.error("Add a trigger: every workflow starts with one.")
    cycle = g.cycle()
    if cycle:
        problems.error("These nodes form a loop: " + " → ".join([*cycle, cycle[0]]) +
                       ". Use For Each or Wait Until to repeat things.", cycle[0])  # fmt: skip
    else:
        _validate_structure(g, node_types, triggers + module_triggers, problems)
    return problems.out()


def _validate_decorations(graph: dict[str, Any], problems: _Problems) -> set[str]:
    ids: set[str] = set()
    for kind, label in (("groups", "group"), ("notes", "note")):
        for item in graph.get(kind) or []:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not NODE_ID.fullmatch(item["id"])
            ):
                problems.error(f"A {label} needs an id of 1-64 letters, digits, - or _.")
                continue
            if kind == "groups":
                ids.add(item["id"])
            text = item.get("label") if kind == "groups" else item.get("text")
            if text is not None and (not isinstance(text, str) or len(text) > 5000):
                problems.error(f"A {label}'s text must be at most 5,000 characters.")
    return ids


def _validate_nodes(
    raw_nodes: list[Any],
    scope: str,
    publish: bool,
    group_ids: set[str],
    problems: _Problems,
    db: Session | None,
) -> dict[str, NodeType | None]:
    seen: dict[str, NodeType | None] = {}
    for node in raw_nodes:
        if not isinstance(node, dict):
            problems.error("A node must be an object.")
            continue
        node_id = node.get("id")
        if not isinstance(node_id, str) or not NODE_ID.fullmatch(node_id):
            problems.error(
                "A node id must be 1-64 letters, digits, - or _.", str(node_id)[:64] if node_id else None
            )
            continue
        if node_id in seen:
            problems.error(f"Two nodes have the id {node_id}.", node_id)
            continue
        type_name = node.get("type")
        node_type = get(type_name, db) if isinstance(type_name, str) else None
        seen[node_id] = node_type
        if node_type is None:
            if isinstance(type_name, str) and type_name.startswith(("module.", "trigger.module.")):
                from sonara.services.flow.nodes import modules as module_nodes

                why = module_nodes.missing_module(db, type_name) if module_nodes.split(type_name) else None
                message = f"The module that provides “{type_name}” isn't installed or enabled." + (
                    f" {why}" if why else ""
                )
                (problems.error if publish else problems.warn)(message, node_id)
            else:
                problems.error(f"Unknown node type “{type_name}”.", node_id)
            continue
        if node_type.module is not None and publish:
            pass  # module availability is checked by the resolver that returned it
        if scope not in node_type.scopes:
            problems.error(f"“{node_type.label}” can't be used in a {scope} workflow.", node_id)
        label = node.get("label")
        if label is not None and (not isinstance(label, str) or len(label) > 200):
            problems.error("A label must be at most 200 characters.", node_id)
        group = node.get("group")
        if group is not None and group not in group_ids:
            problems.warn("This node belongs to a group that doesn't exist.", node_id)
        config = node.get("config", {})
        if not isinstance(config, dict):
            problems.error("A node's configuration must be an object.", node_id)
            continue
        try:
            config_size = len(json.dumps(config, separators=(",", ":")).encode("utf-8"))
        except (TypeError, ValueError):
            problems.error("The configuration holds values that aren't JSON.", node_id)
            continue
        if config_size > MAX_NODE_CONFIG:
            problems.error(f"A node's configuration can be at most {MAX_NODE_CONFIG // 1024} KB.", node_id)
            continue
        _validate_config(node_id, node_type, config, scope, problems)
    return seen


def _validate_config(node_id: str, node_type: NodeType, config: dict[str, Any], scope: str,
                     problems: _Problems) -> None:  # fmt: skip
    for spec in node_type.fields:
        value = config.get(spec.key)
        if not spec.shown(config):
            continue
        if value is None or value == "" or value == [] or value == {}:
            if spec.required and spec.default is None:
                problems.error(f"“{spec.label}” is required.", node_id, spec.key)
            continue
        if spec.key in node_type.custom_fields:
            continue
        _validate_value(node_id, spec, value, problems)
    retry = config.get("retry")
    if retry is not None and not _valid_retry(retry):
        problems.error("Retry needs attempts 0-5 and a backoff of 1-3600 seconds.", node_id, "retry")
    for key, message in node_type.check(config, scope):
        problems.error(message, node_id, key)


def _valid_retry(retry: Any) -> bool:
    if not isinstance(retry, dict):
        return False
    attempts, backoff = retry.get("attempts", 0), retry.get("backoff_s", 30)
    return (isinstance(attempts, int) and not isinstance(attempts, bool) and 0 <= attempts <= 5
            and expr.is_number(backoff) and 1 <= backoff <= 3600)  # fmt: skip


def _template_errors(node_id: str, spec: Field, value: Any, problems: _Problems, depth: int = 0) -> bool:
    """Report template syntax errors in ``value``; True when it holds expressions."""
    if depth > 20:
        return False
    if isinstance(value, str):
        if not expr.has_expressions(value):
            return False
        if not spec.expressions:
            problems.error(f"“{spec.label}” doesn't take expressions.", node_id, spec.key)
            return True
        error = expr.check_template(value)
        if error is not None:
            problems.error(f"{spec.label}: {error.message}", node_id, spec.key, error.position)
        return True
    found = False
    if isinstance(value, list):
        for item in value[:1000]:
            found = _template_errors(node_id, spec, item, problems, depth + 1) or found
    elif isinstance(value, dict):
        for item in list(value.values())[:1000]:
            found = _template_errors(node_id, spec, item, problems, depth + 1) or found
    return found


def _validate_value(node_id: str, spec: Field, value: Any, problems: _Problems) -> None:
    if spec.type == "condition":
        for problem in conditions.validate(value):
            where = f" ({problem.path})" if problem.path else ""
            problems.error(f"{spec.label}{where}: {problem.message}", node_id, spec.key)
        return
    if spec.secret:
        if not isinstance(value, str):
            problems.error(f"“{spec.label}” must be text.", node_id, spec.key)
        return
    if _template_errors(node_id, spec, value, problems):
        return
    kind = spec.type
    if kind in ("number", "duration"):
        number = expr.to_number(value) if kind == "number" else conditions.parse_duration(value)
        if number is None:
            problems.error(f"“{spec.label}” must be a {'number' if kind == 'number' else 'duration'}.", node_id,
                           spec.key)  # fmt: skip
        elif (spec.min is not None and number < spec.min) or (spec.max is not None and number > spec.max):
            problems.error(
                f"“{spec.label}” must be between {_n(spec.min)} and {_n(spec.max)}.", node_id, spec.key
            )
    elif kind == "boolean":
        if not isinstance(value, bool):
            problems.error(f"“{spec.label}” must be on or off.", node_id, spec.key)
    elif kind == "select":
        if spec.options and value not in {o.value for o in spec.options}:
            problems.error(f"“{spec.label}” must be one of the listed choices.", node_id, spec.key)
    elif kind == "multiselect":
        allowed = {o.value for o in spec.options or ()}
        if not isinstance(value, list) or (allowed and any(v not in allowed for v in value)):
            problems.error(f"“{spec.label}” must be a list of the listed choices.", node_id, spec.key)
    elif kind == "cron":
        if not isinstance(value, str) or not croniter.is_valid(value):
            problems.error(f"“{spec.label}” isn't a valid cron expression.", node_id, spec.key)
    elif kind == "datetime":
        if expr.parse_date(value) is None:
            problems.error(f"“{spec.label}” must be a date and time.", node_id, spec.key)
    elif kind == "key_value":
        if not isinstance(value, dict) or len(value) > 100:
            problems.error(f"“{spec.label}” must be a list of names and values.", node_id, spec.key)
    elif kind == "list":
        if not isinstance(value, list) or len(value) > 1000:
            problems.error(f"“{spec.label}” must be a list.", node_id, spec.key)
    elif kind == "users":
        if (
            not isinstance(value, list)
            or len(value) > MAX_USERS
            or any(not isinstance(v, str) or not v.strip() for v in value)
        ):
            problems.error(f"“{spec.label}” must be a list of people.", node_id, spec.key)
    elif kind == "variable_name":
        if not isinstance(value, str) or not VARIABLE_NAME.fullmatch(value):
            problems.error(f"“{spec.label}” must start with a letter and use letters, digits and _.", node_id,
                           spec.key)  # fmt: skip
    elif kind in ENTITY_FIELDS:
        if not isinstance(value, str | int) or isinstance(value, bool):
            problems.error(f"Choose a value for “{spec.label}”.", node_id, spec.key)
    elif kind in ("text", "textarea", "event"):
        if not isinstance(value, str):
            problems.error(f"“{spec.label}” must be text.", node_id, spec.key)
        elif len(value) > 20000:
            problems.error(f"“{spec.label}” is too long.", node_id, spec.key)
    elif kind == "template" and isinstance(value, str) and len(value) > 20000:
        problems.error(
            f"“{spec.label}” is too long.", node_id, spec.key
        )  # other JSON values are literal values


def _n(value: float | None) -> str:
    if value is None:
        return "any"
    return str(int(value)) if float(value).is_integer() else str(value)


def _validate_edges(raw_edges: list[Any], g: Graph, node_types: dict[str, NodeType | None],
                    problems: _Problems) -> None:  # fmt: skip
    seen_ids: set[str] = set()
    seen_links: set[tuple[Any, ...]] = set()
    for edge in raw_edges:
        if not isinstance(edge, dict):
            problems.error("A connection must be an object.")
            continue
        edge_id = edge.get("id")
        if not isinstance(edge_id, str) or not NODE_ID.fullmatch(edge_id):
            problems.error("A connection id must be 1-64 letters, digits, - or _.")
            continue
        if edge_id in seen_ids:
            problems.error(f"Two connections have the id {edge_id}.")
            continue
        seen_ids.add(edge_id)
        source, target = edge.get("source"), edge.get("target")
        source_port, target_port = edge.get("source_port", "out"), edge.get("target_port", "in")
        if source not in g.nodes or target not in g.nodes:
            problems.error(
                "A connection points to a node that doesn't exist.", source if source in g.nodes else None
            )
            continue
        if source == target:
            problems.error("A node can't be connected to itself.", source)
            continue
        source_type, target_type = node_types.get(source), node_types.get(target)
        if source_type is not None:
            config = g.nodes[source].get("config") or {}
            ports = {p.id for p in source_type.output_ports(config if isinstance(config, dict) else {})}
            if source_port not in ports:
                problems.error(f"“{source_type.label}” has no output “{source_port}”.", source)
        if target_type is not None:
            if target_type.category == "trigger":
                problems.error("Nothing can connect into a trigger.", target)
            elif target_port not in target_type.input_ports():
                problems.error(f"“{target_type.label}” has no input “{target_port}”.", target)
        link = (source, source_port, target, target_port)
        if link in seen_links:
            problems.warn("Two connections join the same ports.", source)
        seen_links.add(link)


def _validate_variables(variables: list[Any], problems: _Problems) -> None:
    names: set[str] = set()
    for variable in variables:
        if not isinstance(variable, dict):
            problems.error("A variable must be an object.")
            continue
        name = variable.get("name")
        if not isinstance(name, str) or not VARIABLE_NAME.fullmatch(name):
            problems.error(
                "A variable name must start with a letter and use letters, digits and _.", None, "variables"
            )
            continue
        if name in names:
            problems.error(f"Two variables are called {name}.", None, "variables")
        names.add(name)
        if variable.get("type", "text") not in VARIABLE_TYPES:
            problems.error(f"Variable {name} has an unknown type.", None, "variables")
        if variable.get("secret"):
            problems.error("Variables can't hold secrets; use a secret field instead.", None, "variables")


def _validate_structure(g: Graph, node_types: dict[str, NodeType | None], triggers: list[str],
                        problems: _Problems) -> None:  # fmt: skip
    reachable: set[str] = set()
    for trigger in triggers:
        reachable |= g.reachable(trigger)
    for node_id, node_type in node_types.items():
        if node_type is None or node_type.category == "trigger":
            continue
        if not g.in_edges.get(node_id):
            problems.warn("Nothing connects into this node, so it never runs.", node_id)
        elif node_id not in reachable:
            problems.warn("No trigger leads to this node, so it never runs.", node_id)
        if node_type.type == "logic.merge" and len(g.in_edges.get(node_id, [])) < 2:
            problems.warn("Merge combines two or more branches; connect another one.", node_id)
    for loop, body in g.loops.items():
        if not body:
            problems.warn("Connect what to do for each item to the “item” output.", loop)
        for member in body:
            for edge in g.in_edges.get(member, []):
                source = edge["source"]
                inside = source in body or (source == loop and edge.get("source_port") == "item")
                if not inside:
                    problems.error(
                        "A node inside a For Each loop can only be connected from inside the loop.", member
                    )
                    break
        if len(g.enclosing_loops(loop)) >= MAX_LOOP_NESTING:
            problems.error(f"For Each loops can be nested at most {MAX_LOOP_NESTING} deep.", loop)
    known = set(g.nodes)
    for node_id, node in g.nodes.items():
        node_type = node_types.get(node_id)
        config = node.get("config")
        if node_type is None or not isinstance(config, dict):
            continue
        for spec in node_type.fields:
            value = config.get(spec.key)
            for text in _strings(value):
                for root, key in expr.references(text):
                    if root == "nodes" and key is not None and key not in known:
                        problems.warn(
                            f"{spec.label} refers to a node “{key}” that doesn't exist.", node_id, spec.key
                        )


def _strings(value: Any, depth: int = 0) -> list[str]:
    if depth > 10:
        return []
    if isinstance(value, str):
        return [value] if "{{" in value else []
    if isinstance(value, list):
        return [s for item in value[:200] for s in _strings(item, depth + 1)]
    if isinstance(value, dict):
        out = []
        for key, item in list(value.items())[:200]:
            if key == "field" and isinstance(item, str) and item.startswith("expr:"):
                out.append("{{" + item[5:] + "}}")
            else:
                out.extend(_strings(item, depth + 1))
        return out
    return []
