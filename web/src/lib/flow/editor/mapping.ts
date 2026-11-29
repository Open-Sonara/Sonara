/**
 * Graph ⇄ React Flow. Our graph (contract §3) is the source of truth; React Flow nodes and edges are derived from it on
 * every change and React Flow's change events are folded back into it.
 *
 * - A workflow node becomes a `flowNode` with the same id; its `data` is the FlowNode itself, so an unchanged node
 *   keeps its identity and its (memoised) component doesn't re-render. Ports become handles: `in` on the left,
 *   outputs (`out`, `true`/`false`, `case:<key>`, `error`…) on the right, with the port id as the handle id.
 * - A group becomes a `flowGroup` (id `group:<id>`) drawn behind the nodes. Node positions stay absolute (no React
 *   Flow parent nodes); moving a group moves its nodes. A collapsed group is one small box: its nodes are hidden and
 *   edges between a hidden node and the outside are drawn to the group's own handles instead.
 * - A note becomes a `flowNote` (id `note:<id>`), resizable, drawn behind the steps.
 * - An edge keeps its id; `source_port`/`target_port` are the handles.
 */
import type { Edge, Node } from "@xyflow/react";
import type { FlowGraph, FlowGroup, FlowNode, FlowNote, FlowPoint } from "../types";
import { COLLAPSED_GROUP_SIZE, type Selection, collapsedGroupOf, roundPoint } from "./graph";

export const GROUP_PREFIX = "group:";
export const NOTE_PREFIX = "note:";
/** Handles of a collapsed group, which stand in for its hidden nodes' ports. */
export const GROUP_IN = "group-in";
export const GROUP_OUT = "group-out";

export interface GroupData extends Record<string, unknown> {
  group: FlowGroup;
  count: number;
}

export type FlowRFNode = Node<FlowNode & Record<string, unknown>, "flowNode">;
export type GroupRFNode = Node<GroupData, "flowGroup">;
export type NoteRFNode = Node<FlowNote & Record<string, unknown>, "flowNote">;
export type EditorRFNode = FlowRFNode | GroupRFNode | NoteRFNode;

export interface EdgeData extends Record<string, unknown> {
  sourcePort: string;
  /** Drawn to a collapsed group instead of the hidden node. */
  rerouted: boolean;
}
export type EditorRFEdge = Edge<EdgeData>;

export type ItemKind = "node" | "group" | "note";

export function rfId(kind: ItemKind, id: string): string {
  return kind === "group" ? `${GROUP_PREFIX}${id}` : kind === "note" ? `${NOTE_PREFIX}${id}` : id;
}

/** Node ids never contain `:`, so the prefixes can't collide with them. */
export function parseRfId(id: string): { kind: ItemKind; id: string } {
  if (id.startsWith(GROUP_PREFIX)) return { kind: "group", id: id.slice(GROUP_PREFIX.length) };
  if (id.startsWith(NOTE_PREFIX)) return { kind: "note", id: id.slice(NOTE_PREFIX.length) };
  return { kind: "node", id };
}

export interface Measured {
  width: number;
  height: number;
}

export interface ToFlowOptions {
  /** Selected React Flow node ids (prefixed for groups and notes). */
  selectedNodes: ReadonlySet<string>;
  selectedEdges: ReadonlySet<string>;
  /** Sizes React Flow measured, by node id, handed back so it doesn't measure (and hide) nodes again. */
  measured: Readonly<Record<string, Measured>>;
}

export function toFlowNodes(graph: FlowGraph, options: ToFlowOptions): EditorRFNode[] {
  const out: EditorRFNode[] = [];
  const counts = new Map<string, number>();
  for (const n of graph.nodes) if (n.group) counts.set(n.group, (counts.get(n.group) ?? 0) + 1);
  for (const group of graph.groups) {
    const id = rfId("group", group.id);
    const size = group.collapsed ? COLLAPSED_GROUP_SIZE : group.size;
    out.push({
      id,
      type: "flowGroup",
      position: group.position,
      data: { group, count: counts.get(group.id) ?? 0 },
      width: size.w,
      height: size.h,
      // Known sizes count as measured, so React Flow neither hides nor re-measures them.
      measured: { width: size.w, height: size.h },
      zIndex: group.collapsed ? 0 : -1,
      selected: options.selectedNodes.has(id),
      ariaLabel: `Group ${group.label}`,
    });
  }
  for (const node of graph.nodes) {
    const measured = options.measured[node.id];
    const hidden = collapsedGroupOf(graph, node) !== null;
    out.push({
      id: node.id,
      type: "flowNode",
      position: node.position,
      data: node as FlowNode & Record<string, unknown>,
      selected: options.selectedNodes.has(node.id),
      hidden,
      ...(measured ? { measured } : {}),
    });
  }
  for (const note of graph.notes) {
    const id = rfId("note", note.id);
    out.push({
      id,
      type: "flowNote",
      position: note.position,
      data: note as FlowNote & Record<string, unknown>,
      width: note.size.w,
      height: note.size.h,
      measured: { width: note.size.w, height: note.size.h },
      // Behind the steps (but above groups): a note never hides a step or its ports.
      zIndex: -1,
      selected: options.selectedNodes.has(id),
      ariaLabel: "Note",
    });
  }
  return out;
}

export function toFlowEdges(graph: FlowGraph, options: Pick<ToFlowOptions, "selectedEdges">): EditorRFEdge[] {
  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const out: EditorRFEdge[] = [];
  for (const e of graph.edges) {
    const source = byId.get(e.source);
    const target = byId.get(e.target);
    if (!source || !target) continue;
    const sg = collapsedGroupOf(graph, source);
    const tg = collapsedGroupOf(graph, target);
    if (sg && tg && sg.id === tg.id) continue; // inside one collapsed group: hidden with it
    out.push({
      id: e.id,
      source: sg ? rfId("group", sg.id) : e.source,
      sourceHandle: sg ? GROUP_OUT : e.source_port,
      target: tg ? rfId("group", tg.id) : e.target,
      targetHandle: tg ? GROUP_IN : e.target_port,
      selected: options.selectedEdges.has(e.id),
      data: { sourcePort: e.source_port, rerouted: Boolean(sg || tg) },
    });
  }
  return out;
}

// --- back from React Flow ----------------------------------------------------------------------------------------

/** The editor's selection from React Flow's selected node and edge ids. */
export function toSelection(selectedNodes: Iterable<string>, selectedEdges: Iterable<string>): Selection {
  const s: Selection = { nodes: [], edges: [...selectedEdges], groups: [], notes: [] };
  for (const raw of selectedNodes) {
    const { kind, id } = parseRfId(raw);
    if (kind === "group") s.groups.push(id);
    else if (kind === "note") s.notes.push(id);
    else s.nodes.push(id);
  }
  return s;
}

export function fromSelection(s: Selection): { nodes: Set<string>; edges: Set<string> } {
  return {
    nodes: new Set([...s.nodes, ...s.groups.map((id) => rfId("group", id)), ...s.notes.map((id) => rfId("note", id))]),
    edges: new Set(s.edges),
  };
}

/**
 * Applies React Flow position changes (React Flow ids, new top-left positions). A moved group carries its nodes along
 * unless those nodes moved themselves in the same batch (both were selected and dragged together).
 */
export function applyPositions(graph: FlowGraph, changes: { id: string; position: FlowPoint }[]): FlowGraph {
  if (changes.length === 0) return graph;
  const nodeMoves = new Map<string, FlowPoint>();
  const groupMoves = new Map<string, FlowPoint>();
  const noteMoves = new Map<string, FlowPoint>();
  for (const c of changes) {
    const { kind, id } = parseRfId(c.id);
    const p = roundPoint(c.position);
    if (kind === "group") groupMoves.set(id, p);
    else if (kind === "note") noteMoves.set(id, p);
    else nodeMoves.set(id, p);
  }
  const deltas = new Map<string, FlowPoint>();
  const groups = graph.groups.map((g) => {
    const p = groupMoves.get(g.id);
    if (!p || (p.x === g.position.x && p.y === g.position.y)) return g;
    deltas.set(g.id, { x: p.x - g.position.x, y: p.y - g.position.y });
    return { ...g, position: p };
  });
  const nodes = graph.nodes.map((n) => {
    const own = nodeMoves.get(n.id);
    if (own) return own.x === n.position.x && own.y === n.position.y ? n : { ...n, position: own };
    const d = n.group ? deltas.get(n.group) : undefined;
    return d ? { ...n, position: { x: n.position.x + d.x, y: n.position.y + d.y } } : n;
  });
  const notes = graph.notes.map((a) => {
    const p = noteMoves.get(a.id);
    return p && (p.x !== a.position.x || p.y !== a.position.y) ? { ...a, position: p } : a;
  });
  return { ...graph, nodes, groups, notes };
}

/** Applies a resize of a group or a note (from the resize handles). */
export function applyResize(graph: FlowGraph, rfNodeId: string, size: { width: number; height: number }, position?: FlowPoint): FlowGraph {
  const { kind, id } = parseRfId(rfNodeId);
  const s = { w: Math.round(size.width), h: Math.round(size.height) };
  const p = position ? roundPoint(position) : undefined;
  if (kind === "group") return { ...graph, groups: graph.groups.map((g) => (g.id === id && !g.collapsed ? { ...g, size: s, ...(p ? { position: p } : {}) } : g)) };
  if (kind === "note") return { ...graph, notes: graph.notes.map((a) => (a.id === id ? { ...a, size: s, ...(p ? { position: p } : {}) } : a)) };
  return graph;
}
