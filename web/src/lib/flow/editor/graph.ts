/**
 * Sonara Flow editor: pure helpers over the stored graph (contract §3–§4). Nothing here touches React or React Flow;
 * the canvas maps the graph with `mapping.ts`. The server validates everything again (it is authoritative), these
 * helpers keep the editor from building graphs we already know are wrong.
 */
import type { FlowCatalog, FlowEdge, FlowGraph, FlowGroup, FlowNode, FlowNodeType, FlowNote, FlowPoint, FlowPort, FlowScope } from "../types";

export type CatalogIndex = Map<string, FlowNodeType>;

export function indexCatalog(catalog: Pick<FlowCatalog, "nodes"> | null | undefined): CatalogIndex {
  return new Map((catalog?.nodes ?? []).map((nt) => [nt.type, nt]));
}

export function isTriggerType(type: string, nt?: FlowNodeType | null): boolean {
  return nt ? nt.category === "trigger" : type.startsWith("trigger.");
}

export function isTriggerNode(node: Pick<FlowNode, "type">, index: CatalogIndex): boolean {
  return isTriggerType(node.type, index.get(node.type));
}

// --- ids ---------------------------------------------------------------------------------------------------------

/** Every id in the graph, across nodes, edges, groups and notes (React Flow needs them distinct per kind only, but
 * keeping them globally unique makes clipboard remapping simpler). */
export function takenIds(graph: FlowGraph): Set<string> {
  const ids = new Set<string>();
  for (const n of graph.nodes) ids.add(n.id);
  for (const e of graph.edges) ids.add(e.id);
  for (const g of graph.groups) ids.add(g.id);
  for (const a of graph.notes) ids.add(a.id);
  return ids;
}

export type IdFactory = (prefix: string) => string;

const ID_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789";

/**
 * Fresh ids like `nk3q7x`: a letter prefix plus random characters (no `-`, so `nodes.<id>.x` is a plain path in
 * expressions). Random rather than counted so a deleted node's id (and its last result) is never reused.
 */
export function createIdFactory(taken: Set<string>, random: () => number = Math.random): IdFactory {
  const used = new Set(taken);
  return (prefix) => {
    for (let length = 5; ; length++) {
      for (let attempt = 0; attempt < 20; attempt++) {
        let id = prefix;
        for (let i = 0; i < length; i++) id += ID_ALPHABET[Math.floor(random() * ID_ALPHABET.length) % ID_ALPHABET.length];
        if (!used.has(id)) {
          used.add(id);
          return id;
        }
      }
    }
  };
}

// --- ports -------------------------------------------------------------------------------------------------------

/** Case keys of a `logic.switch` node: `cases` may be a list of keys, a list of `{key}` objects, or a mapping. */
export function switchCaseKeys(config: Record<string, unknown>): string[] {
  const raw = config.cases;
  const keys: string[] = [];
  if (Array.isArray(raw)) {
    for (const item of raw) {
      if (typeof item === "string") keys.push(item);
      else if (item && typeof item === "object" && typeof (item as { key?: unknown }).key === "string") keys.push((item as { key: string }).key);
    }
  } else if (raw && typeof raw === "object") {
    keys.push(...Object.keys(raw));
  }
  return [...new Set(keys.map((k) => k.trim()).filter(Boolean))];
}

/** The node's input port ids: none for triggers, the catalogue's (normally `in`) otherwise. */
export function inputPorts(node: FlowNode, nt: FlowNodeType | undefined, graph?: FlowGraph): string[] {
  if (nt) return nt.category === "trigger" ? [] : nt.inputs.length > 0 ? nt.inputs : ["in"];
  if (isTriggerType(node.type)) return [];
  // Unknown type (a missing module): keep the ports existing edges use so they still draw.
  const used = new Set((graph?.edges ?? []).filter((e) => e.target === node.id).map((e) => e.target_port));
  return used.size > 0 ? [...used] : ["in"];
}

/** The node's output ports, including a switch's configured `case:<key>` ports (before `default`). */
export function outputPorts(node: FlowNode, nt: FlowNodeType | undefined, graph?: FlowGraph): FlowPort[] {
  if (!nt) {
    const used = [...new Set((graph?.edges ?? []).filter((e) => e.source === node.id).map((e) => e.source_port))];
    return used.map((id) => ({ id, label: id }));
  }
  const ports = [...nt.outputs];
  if (node.type === "logic.switch") {
    const have = new Set(ports.map((p) => p.id));
    const cases = switchCaseKeys(node.config)
      .map((key) => ({ id: `case:${key}`, label: key }))
      .filter((p) => !have.has(p.id));
    const at = ports.findIndex((p) => p.id === "default");
    ports.splice(at < 0 ? ports.length : at, 0, ...cases);
  }
  return ports;
}

// --- reachability ------------------------------------------------------------------------------------------------

function adjacency(edges: FlowEdge[], direction: "forward" | "backward"): Map<string, string[]> {
  const map = new Map<string, string[]>();
  for (const e of edges) {
    const [from, to] = direction === "forward" ? [e.source, e.target] : [e.target, e.source];
    const list = map.get(from);
    if (list) list.push(to);
    else map.set(from, [to]);
  }
  return map;
}

/** True when `to` can be reached from `from` by following edges forwards. */
export function reaches(edges: FlowEdge[], from: string, to: string): boolean {
  if (from === to) return true;
  const next = adjacency(edges, "forward");
  const seen = new Set<string>([from]);
  const stack = [from];
  while (stack.length > 0) {
    const id = stack.pop() as string;
    for (const t of next.get(id) ?? []) {
      if (t === to) return true;
      if (!seen.has(t)) {
        seen.add(t);
        stack.push(t);
      }
    }
  }
  return false;
}

/** An edge source → target closes a cycle when the target already reaches the source (or it's a self-loop). */
export function wouldCreateCycle(graph: Pick<FlowGraph, "edges">, source: string, target: string): boolean {
  return source === target || reaches(graph.edges, target, source);
}

/** Node ids upstream of `nodeId` (its ancestors), nearest first. */
export function upstreamOf(graph: Pick<FlowGraph, "edges">, nodeId: string): string[] {
  const prev = adjacency(graph.edges, "backward");
  const seen = new Set<string>([nodeId]);
  const order: string[] = [];
  const queue = [nodeId];
  while (queue.length > 0) {
    const id = queue.shift() as string;
    for (const s of prev.get(id) ?? []) {
      if (!seen.has(s)) {
        seen.add(s);
        order.push(s);
        queue.push(s);
      }
    }
  }
  return order;
}

/** True when the graph has a cycle (the server refuses those; imported or hand-edited graphs might have one). */
export function hasCycle(graph: Pick<FlowGraph, "nodes" | "edges">): boolean {
  const next = adjacency(graph.edges, "forward");
  const state = new Map<string, 1 | 2>();
  const visit = (start: string): boolean => {
    const stack: [string, number][] = [[start, 0]];
    state.set(start, 1);
    while (stack.length > 0) {
      const top = stack[stack.length - 1];
      const children = next.get(top[0]) ?? [];
      if (top[1] < children.length) {
        const child = children[top[1]++];
        const s = state.get(child);
        if (s === 1) return true;
        if (!s) {
          state.set(child, 1);
          stack.push([child, 0]);
        }
      } else {
        state.set(top[0], 2);
        stack.pop();
      }
    }
    return false;
  };
  const ids = new Set([...graph.nodes.map((n) => n.id), ...graph.edges.map((e) => e.source)]);
  for (const id of ids) if (!state.has(id) && visit(id)) return true;
  return false;
}

// --- connections -------------------------------------------------------------------------------------------------

export interface ConnectionRequest {
  source: string;
  sourcePort: string;
  target: string;
  targetPort: string;
}

export type ConnectionCheck = { ok: true } | { ok: false; reason: string };

/**
 * Whether an edge may be added: an output port into an input port of another node, never into a trigger, never twice,
 * and never closing a loop (contract §3: the graph is a DAG; repetition goes through For Each and Wait Until).
 */
export function checkConnection(graph: FlowGraph, index: CatalogIndex, c: ConnectionRequest): ConnectionCheck {
  const source = graph.nodes.find((n) => n.id === c.source);
  const target = graph.nodes.find((n) => n.id === c.target);
  if (!source || !target) return { ok: false, reason: "That node no longer exists." };
  if (source.id === target.id) return { ok: false, reason: "A node can’t connect to itself." };
  const targetType = index.get(target.type);
  if (isTriggerType(target.type, targetType)) return { ok: false, reason: "Triggers start a workflow, so nothing connects into them." };
  if (!outputPorts(source, index.get(source.type), graph).some((p) => p.id === c.sourcePort)) {
    return { ok: false, reason: "Connections start from an output (the right side of a node)." };
  }
  if (!inputPorts(target, targetType, graph).includes(c.targetPort)) {
    return { ok: false, reason: "Connections end at an input (the left side of a node)." };
  }
  if (graph.edges.some((e) => e.source === c.source && e.source_port === c.sourcePort && e.target === c.target && e.target_port === c.targetPort)) {
    return { ok: false, reason: "These ports are already connected." };
  }
  if (wouldCreateCycle(graph, c.source, c.target)) {
    return { ok: false, reason: "That would make a loop. Workflows run one way; use For Each to repeat steps." };
  }
  return { ok: true };
}

export function addEdge(graph: FlowGraph, c: ConnectionRequest, newId: IdFactory): FlowGraph {
  const edge: FlowEdge = { id: newId("e"), source: c.source, source_port: c.sourcePort, target: c.target, target_port: c.targetPort };
  return { ...graph, edges: [...graph.edges, edge] };
}

/** Nodes an output port of `sourceId` may connect to (for the keyboard "Connect to…" menu). */
export function connectableTargets(graph: FlowGraph, index: CatalogIndex, sourceId: string, sourcePort: string): { node: FlowNode; port: string }[] {
  const out: { node: FlowNode; port: string }[] = [];
  for (const node of graph.nodes) {
    for (const port of inputPorts(node, index.get(node.type), graph)) {
      if (checkConnection(graph, index, { source: sourceId, sourcePort, target: node.id, targetPort: port }).ok) out.push({ node, port });
    }
  }
  return out;
}

// --- nodes -------------------------------------------------------------------------------------------------------

export function defaultConfig(nt: FlowNodeType): Record<string, unknown> {
  const config: Record<string, unknown> = {};
  for (const field of nt.fields) {
    if (field.secret) continue;
    if (field.default !== null && field.default !== undefined) config[field.key] = structuredClone(field.default);
  }
  return config;
}

export function createNode(nt: FlowNodeType, position: FlowPoint, newId: IdFactory): FlowNode {
  return { id: newId("n"), type: nt.type, label: null, position: roundPoint(position), config: defaultConfig(nt), group: null, disabled: false };
}

export function roundPoint(p: FlowPoint): FlowPoint {
  return { x: Math.round(p.x), y: Math.round(p.y) };
}

export function updateNode(graph: FlowGraph, id: string, patch: Partial<Omit<FlowNode, "id">>): FlowGraph {
  return { ...graph, nodes: graph.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n)) };
}

export function updateNodeConfig(graph: FlowGraph, id: string, key: string, value: unknown): FlowGraph {
  return {
    ...graph,
    nodes: graph.nodes.map((n) => {
      if (n.id !== id) return n;
      const config = { ...n.config };
      if (value === undefined) delete config[key];
      else config[key] = value;
      return { ...n, config };
    }),
  };
}

/** A node type can be added when the server marks it available and it's allowed in this workflow's scope. */
export function unavailableReason(nt: FlowNodeType, scope: FlowScope): string | null {
  if (!nt.available) return nt.unavailable_reason ?? "Not available on this server.";
  if (nt.scopes.length > 0 && !nt.scopes.includes(scope)) {
    return scope === "system" ? "Not available in system workflows." : scope === "shared" ? "Not available in shared workflows." : "Only available in system workflows.";
  }
  return null;
}

export function nodeTitle(node: FlowNode, nt: FlowNodeType | undefined): string {
  return node.label?.trim() || nt?.label || node.type;
}

// --- selection and deletion --------------------------------------------------------------------------------------

export interface Selection {
  nodes: string[];
  edges: string[];
  groups: string[];
  notes: string[];
}

export const EMPTY_SELECTION: Selection = { nodes: [], edges: [], groups: [], notes: [] };

export function selectionSize(s: Selection): number {
  return s.nodes.length + s.edges.length + s.groups.length + s.notes.length;
}

export function selectAll(graph: FlowGraph): Selection {
  return { nodes: graph.nodes.map((n) => n.id), edges: graph.edges.map((e) => e.id), groups: graph.groups.map((g) => g.id), notes: graph.notes.map((a) => a.id) };
}

/** Removes the selection. Deleting a group deletes its nodes too ("Ungroup" keeps them). */
export function deleteSelection(graph: FlowGraph, s: Selection): FlowGraph {
  const groups = new Set(s.groups);
  const nodes = new Set(s.nodes);
  for (const n of graph.nodes) if (n.group && groups.has(n.group)) nodes.add(n.id);
  const edges = new Set(s.edges);
  const notes = new Set(s.notes);
  return {
    ...graph,
    nodes: graph.nodes.filter((n) => !nodes.has(n.id)),
    edges: graph.edges.filter((e) => !edges.has(e.id) && !nodes.has(e.source) && !nodes.has(e.target)),
    groups: graph.groups.filter((g) => !groups.has(g.id)),
    notes: graph.notes.filter((a) => !notes.has(a.id)),
  };
}

// --- groups ------------------------------------------------------------------------------------------------------

export interface Size {
  w: number;
  h: number;
}

export type SizeOf = (nodeId: string) => Size;

export const DEFAULT_NODE_SIZE: Size = { w: 248, h: 104 };
export const COLLAPSED_GROUP_SIZE: Size = { w: 248, h: 72 };
const GROUP_PAD = 28;
const GROUP_HEADER = 40;

export function boundsOf(nodes: FlowNode[], sizeOf: SizeOf): { x: number; y: number; w: number; h: number } | null {
  if (nodes.length === 0) return null;
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const n of nodes) {
    const size = sizeOf(n.id);
    minX = Math.min(minX, n.position.x);
    minY = Math.min(minY, n.position.y);
    maxX = Math.max(maxX, n.position.x + size.w);
    maxY = Math.max(maxY, n.position.y + size.h);
  }
  return { x: minX, y: minY, w: maxX - minX, h: maxY - minY };
}

function frameAround(nodes: FlowNode[], sizeOf: SizeOf): Pick<FlowGroup, "position" | "size"> | null {
  const b = boundsOf(nodes, sizeOf);
  if (!b) return null;
  return {
    position: { x: Math.round(b.x - GROUP_PAD), y: Math.round(b.y - GROUP_PAD - GROUP_HEADER) },
    size: { w: Math.round(b.w + GROUP_PAD * 2), h: Math.round(b.h + GROUP_PAD * 2 + GROUP_HEADER) },
  };
}

/** Wraps nodes in a new group sized around them. Nodes leave any group they were in (groups don't nest). */
export function wrapInGroup(graph: FlowGraph, nodeIds: string[], label: string, newId: IdFactory, sizeOf: SizeOf): { graph: FlowGraph; groupId: string | null } {
  const ids = new Set(nodeIds);
  const members = graph.nodes.filter((n) => ids.has(n.id));
  const frame = frameAround(members, sizeOf);
  if (!frame) return { graph, groupId: null };
  const group: FlowGroup = { id: newId("g"), label, collapsed: false, ...frame };
  const nodes = graph.nodes.map((n) => (ids.has(n.id) ? { ...n, group: group.id } : n));
  const used = new Set(nodes.map((n) => n.group).filter(Boolean));
  // A group left without members disappears.
  const groups = [...graph.groups.filter((g) => used.has(g.id)), group];
  return { graph: { ...graph, nodes, groups }, groupId: group.id };
}

export function ungroup(graph: FlowGraph, groupId: string): FlowGraph {
  return {
    ...graph,
    groups: graph.groups.filter((g) => g.id !== groupId),
    nodes: graph.nodes.map((n) => (n.group === groupId ? { ...n, group: null } : n)),
  };
}

export function updateGroup(graph: FlowGraph, groupId: string, patch: Partial<Omit<FlowGroup, "id">>): FlowGraph {
  return { ...graph, groups: graph.groups.map((g) => (g.id === groupId ? { ...g, ...patch } : g)) };
}

export function updateNote(graph: FlowGraph, noteId: string, patch: Partial<Omit<FlowNote, "id">>): FlowGraph {
  return { ...graph, notes: graph.notes.map((a) => (a.id === noteId ? { ...a, ...patch } : a)) };
}

export function groupMembers(graph: FlowGraph, groupId: string): FlowNode[] {
  return graph.nodes.filter((n) => n.group === groupId);
}

/** The collapsed group hiding this node, if any. */
export function collapsedGroupOf(graph: FlowGraph, node: FlowNode): FlowGroup | null {
  if (!node.group) return null;
  const group = graph.groups.find((g) => g.id === node.group);
  return group?.collapsed ? group : null;
}

/** Resizes groups to fit their members again (after auto-arrange). Collapsed groups keep their place at the top left. */
export function fitGroups(graph: FlowGraph, sizeOf: SizeOf): FlowGraph {
  return {
    ...graph,
    groups: graph.groups.map((g) => {
      const frame = frameAround(groupMembers(graph, g.id), sizeOf);
      return frame ? { ...g, ...frame } : g;
    }),
  };
}

/**
 * After nodes were dragged, each joins the expanded group its centre landed in (the smallest one), or leaves its group
 * when it was dragged out.
 */
export function regroupAfterMove(graph: FlowGraph, movedIds: string[], sizeOf: SizeOf): FlowGraph {
  const moved = new Set(movedIds);
  const open = graph.groups.filter((g) => !g.collapsed);
  let changed = false;
  const nodes = graph.nodes.map((n) => {
    if (!moved.has(n.id) || collapsedGroupOf(graph, n)) return n;
    const size = sizeOf(n.id);
    const cx = n.position.x + size.w / 2;
    const cy = n.position.y + size.h / 2;
    let best: FlowGroup | null = null;
    for (const g of open) {
      if (cx >= g.position.x && cx <= g.position.x + g.size.w && cy >= g.position.y && cy <= g.position.y + g.size.h) {
        if (!best || g.size.w * g.size.h < best.size.w * best.size.h) best = g;
      }
    }
    const group = best?.id ?? null;
    if (group === n.group) return n;
    changed = true;
    return { ...n, group };
  });
  return changed ? { ...graph, nodes } : graph;
}

// --- misc --------------------------------------------------------------------------------------------------------

/** A deep copy of a graph with every list present (drafts from older servers may omit empty lists). */
export function normalizeGraph(graph: Partial<FlowGraph> | null | undefined): FlowGraph {
  return {
    schema: 1,
    nodes: (graph?.nodes ?? []).map((n) => ({
      id: n.id,
      type: n.type,
      label: n.label ?? null,
      position: { x: Number(n.position?.x) || 0, y: Number(n.position?.y) || 0 },
      config: n.config && typeof n.config === "object" ? n.config : {},
      group: n.group ?? null,
      disabled: Boolean(n.disabled),
    })),
    edges: [...(graph?.edges ?? [])],
    groups: [...(graph?.groups ?? [])],
    notes: [...(graph?.notes ?? [])],
    variables: [...(graph?.variables ?? [])],
  };
}

/** Stable JSON for comparing two graphs (key order of objects doesn't matter). */
export function graphFingerprint(graph: FlowGraph | null | undefined): string {
  const sort = (value: unknown): unknown => {
    if (Array.isArray(value)) return value.map(sort);
    if (value && typeof value === "object") {
      return Object.fromEntries(
        Object.keys(value as Record<string, unknown>)
          .sort()
          .map((k) => [k, sort((value as Record<string, unknown>)[k])]),
      );
    }
    return value;
  };
  return graph ? JSON.stringify(sort(graph)) : "";
}
