/**
 * Copy, cut, paste and duplicate. The clipboard holds our own JSON (`sonara-flow-clipboard`), so a selection can be
 * pasted into another workflow or another tab. Pasting gives every node, edge, group and note a new id and keeps the
 * edges between copied nodes.
 */
import type { FlowEdge, FlowGraph, FlowGroup, FlowNode, FlowNote, FlowPoint } from "../types";
import { type IdFactory, type Selection } from "./graph";

export const CLIPBOARD_FORMAT = "sonara-flow-clipboard";

export interface ClipboardPayload {
  format: typeof CLIPBOARD_FORMAT;
  version: 1;
  nodes: FlowNode[];
  edges: FlowEdge[];
  groups: FlowGroup[];
  notes: FlowNote[];
}

/** The selection as a clipboard payload, or null when nothing copyable is selected. Selected groups bring their nodes. */
export function copySelection(graph: FlowGraph, selection: Selection): ClipboardPayload | null {
  const groupIds = new Set(selection.groups);
  const nodeIds = new Set(selection.nodes);
  for (const n of graph.nodes) if (n.group && groupIds.has(n.group)) nodeIds.add(n.id);
  const noteIds = new Set(selection.notes);
  const nodes = graph.nodes.filter((n) => nodeIds.has(n.id)).map((n) => ({ ...n, group: n.group && groupIds.has(n.group) ? n.group : null }));
  const groups = graph.groups.filter((g) => groupIds.has(g.id));
  const notes = graph.notes.filter((a) => noteIds.has(a.id));
  if (nodes.length === 0 && groups.length === 0 && notes.length === 0) return null;
  const edges = graph.edges.filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target));
  return structuredClone({ format: CLIPBOARD_FORMAT, version: 1, nodes, edges, groups, notes });
}

export function serializeClipboard(payload: ClipboardPayload): string {
  return JSON.stringify(payload);
}

const isObject = (v: unknown): v is Record<string, unknown> => Boolean(v) && typeof v === "object" && !Array.isArray(v);
const isPoint = (v: unknown): v is FlowPoint => isObject(v) && typeof v.x === "number" && typeof v.y === "number";
const isSize = (v: unknown): v is { w: number; h: number } => isObject(v) && typeof v.w === "number" && typeof v.h === "number";

/** Parses clipboard text; anything that isn't our payload (plain text, another app's JSON) gives null. */
export function parseClipboard(text: string | null | undefined): ClipboardPayload | null {
  if (!text || !text.includes(CLIPBOARD_FORMAT)) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    return null;
  }
  if (!isObject(raw) || raw.format !== CLIPBOARD_FORMAT || raw.version !== 1) return null;
  const list = (key: string) => (Array.isArray(raw[key]) ? (raw[key] as unknown[]) : []);
  const nodes = list("nodes").filter(
    (n): n is FlowNode => isObject(n) && typeof n.id === "string" && typeof n.type === "string" && isPoint(n.position),
  );
  const nodeIds = new Set(nodes.map((n) => n.id));
  const edges = list("edges").filter(
    (e): e is FlowEdge =>
      isObject(e) &&
      typeof e.id === "string" &&
      typeof e.source === "string" &&
      typeof e.target === "string" &&
      typeof e.source_port === "string" &&
      typeof e.target_port === "string" &&
      nodeIds.has(e.source) &&
      nodeIds.has(e.target),
  );
  const groups = list("groups").filter((g): g is FlowGroup => isObject(g) && typeof g.id === "string" && isPoint(g.position) && isSize(g.size));
  const notes = list("notes").filter((a): a is FlowNote => isObject(a) && typeof a.id === "string" && isPoint(a.position) && isSize(a.size));
  if (nodes.length === 0 && groups.length === 0 && notes.length === 0) return null;
  return {
    format: CLIPBOARD_FORMAT,
    version: 1,
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.type,
      label: typeof n.label === "string" ? n.label : null,
      position: { x: n.position.x, y: n.position.y },
      config: isObject(n.config) ? n.config : {},
      group: typeof n.group === "string" ? n.group : null,
      disabled: Boolean(n.disabled),
    })),
    edges,
    groups: groups.map((g) => ({ id: g.id, label: typeof g.label === "string" ? g.label : "Group", collapsed: Boolean(g.collapsed), position: g.position, size: g.size })),
    notes: notes.map((a) => ({ id: a.id, text: typeof a.text === "string" ? a.text : "", position: a.position, size: a.size })),
  };
}

/** The top-left corner of everything in the payload. */
export function payloadOrigin(payload: ClipboardPayload): FlowPoint {
  const points = [...payload.nodes.map((n) => n.position), ...payload.groups.map((g) => g.position), ...payload.notes.map((a) => a.position)];
  if (points.length === 0) return { x: 0, y: 0 };
  return { x: Math.min(...points.map((p) => p.x)), y: Math.min(...points.map((p) => p.y)) };
}

/**
 * Adds the payload to the graph with fresh ids, moved by `offset`. Returns the new graph and the pasted items as the
 * new selection.
 */
export function pastePayload(graph: FlowGraph, payload: ClipboardPayload, newId: IdFactory, offset: FlowPoint): { graph: FlowGraph; selection: Selection } {
  const move = (p: FlowPoint): FlowPoint => ({ x: Math.round(p.x + offset.x), y: Math.round(p.y + offset.y) });
  const groupIds = new Map(payload.groups.map((g) => [g.id, newId("g")]));
  const nodeIds = new Map(payload.nodes.map((n) => [n.id, newId("n")]));
  const groups = payload.groups.map((g) => ({ ...structuredClone(g), id: groupIds.get(g.id) as string, position: move(g.position) }));
  const nodes = payload.nodes.map((n) => ({
    ...structuredClone(n),
    id: nodeIds.get(n.id) as string,
    position: move(n.position),
    group: n.group ? (groupIds.get(n.group) ?? null) : null,
  }));
  const edges = payload.edges
    .filter((e) => nodeIds.has(e.source) && nodeIds.has(e.target))
    .map((e) => ({ ...e, id: newId("e"), source: nodeIds.get(e.source) as string, target: nodeIds.get(e.target) as string }));
  const notes = payload.notes.map((a) => ({ ...structuredClone(a), id: newId("a"), position: move(a.position) }));
  return {
    graph: { ...graph, nodes: [...graph.nodes, ...nodes], edges: [...graph.edges, ...edges], groups: [...graph.groups, ...groups], notes: [...graph.notes, ...notes] },
    selection: { nodes: nodes.map((n) => n.id), edges: edges.map((e) => e.id), groups: groups.map((g) => g.id), notes: notes.map((a) => a.id) },
  };
}
