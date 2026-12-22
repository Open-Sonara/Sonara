/**
 * Sonara Visualizer (Phase 44), editor: the node graph as the editor shows it. In the document an "output" node names what
 * it moves by a path; on the canvas that is a wire into the layer it moves, so layers (and the whole picture) appear as
 * nodes whose inputs are what can be moved. Everything checks with the engine's own `checkGraph`, so what the canvas allows
 * is exactly what runs. Pure: no React, no canvas library.
 * Editor pages only (catalog). Not desktop-synced; no `next/*` imports.
 */
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { checkGraph, portOf } from "@/lib/visualizer/scene/graph";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import { targetIn, type Lookup } from "@/lib/visualizer/scene/live";
import { nodeByType, type PortType } from "@/lib/visualizer/scene/nodes";
import { defaultsOf, round } from "@/lib/visualizer/scene/schema";
import type { Graph, GraphEdge, GraphNode, Scene } from "@/lib/visualizer/scene/types";
import { freeId } from "./edit";
import { movableTargets } from "./targets";

/** Ids on the canvas: graph nodes, and what they move. */
export const nodeKey = (id: string) => `n:${id}`;
export const targetKey = (group: string) => `t:${group}`;

export interface ViewPort {
  id: string;
  label: string;
  type: PortType;
  /** A layer's input that a "React to music" connection moves already: a wire into it would be refused. */
  reacts?: boolean;
}

export interface ViewNode {
  key: string;
  kind: "node" | "target";
  /** The graph node's id, or the target group ("scene", a layer id). */
  id: string;
  /** The node's type ("smooth"), or "target". */
  type: string;
  title: string;
  x: number;
  y: number;
  inputs: ViewPort[];
  outputs: ViewPort[];
  /** Target nodes: how many inputs there are in all (some may be folded away). */
  total?: number;
}

export interface ViewEdge {
  key: string;
  from: { node: string; port: string };
  to: { node: string; port: string };
  type: PortType;
  /** The output node in the document behind a wire into a layer. */
  output?: string;
}

export interface GraphView {
  nodes: ViewNode[];
  edges: ViewEdge[];
}

const isOutput = (n: GraphNode) => nodeByType(n.type)?.group === "output";
const EMPTY: Graph = { nodes: [], edges: [] };

/** Where an output node's wire comes from. */
function feed(graph: Graph, output: string): GraphEdge | undefined {
  return graph.edges.find((e) => portOf(e.to)[0] === output);
}

/**
 * The canvas: graph nodes as they are placed, and one node per layer (and one for the whole picture) to the right of them,
 * with the inputs that are connected and, unless folded, the ones a person usually wants.
 */
export function graphView(scene: Scene, lookup: Lookup = CATALOG, unfolded: ReadonlySet<string> = new Set()): GraphView {
  const graph = scene.graph ?? EMPTY;
  const nodes: ViewNode[] = [];
  const edges: ViewEdge[] = [];
  let right = 0;
  for (const node of graph.nodes) {
    const definition = nodeByType(node.type);
    if (!definition || isOutput(node)) continue;
    right = Math.max(right, node.x + 260);
    nodes.push({
      key: nodeKey(node.id),
      kind: "node",
      id: node.id,
      type: node.type,
      title: definition.label,
      x: node.x,
      y: node.y,
      inputs: definition.inputs.map((p) => ({ id: p.id, label: p.label, type: p.type })),
      outputs: definition.outputs.map((p) => ({ id: p.id, label: p.label, type: p.type })),
    });
  }
  for (const edge of graph.edges) {
    const [a, out] = portOf(edge.from);
    const [b, input] = portOf(edge.to);
    const target = graph.nodes.find((n) => n.id === b);
    if (!target || isOutput(target)) continue;
    const type = nodeByType(target.type)?.inputs.find((p) => p.id === input)?.type ?? "number";
    edges.push({ key: `e:${edge.from}>${edge.to}`, from: { node: nodeKey(a), port: out }, to: { node: nodeKey(b), port: input }, type });
  }
  // What output nodes move, by path.
  const moved = new Map<string, { output: GraphNode; edge: GraphEdge }>();
  for (const node of graph.nodes) {
    if (!isOutput(node) || !node.params.target) continue;
    const edge = feed(graph, node.id);
    if (edge) moved.set(String(node.params.target), { output: node, edge });
  }
  const reacting = new Set(scene.mappings.filter((m) => m.enabled).map((m) => m.target));
  const groups = new Map<string, { title: string; ports: (ViewPort & { main: boolean })[] }>();
  for (const option of movableTargets(scene, lookup, ["number", "color"])) {
    const group = option.groupKey.startsWith("effects.") || option.groupKey === "camera" ? "scene" : option.groupKey;
    const entry = groups.get(group) ?? { title: group === "scene" ? "Whole picture" : option.group, ports: [] };
    const label = group === "scene" && option.group !== "Whole picture" ? `${option.group}: ${option.label}` : option.label;
    entry.ports.push({ id: option.path, label, type: option.spec.type === "color" ? "color" : "number", main: !option.spec.advanced && option.spec.type !== "color" });
    groups.set(group, entry);
  }
  let y = 0;
  for (const [group, { title, ports }] of groups) {
    const shown = unfolded.has(group) ? ports : ports.filter((p) => moved.has(p.id) || p.main).slice(0, 10);
    // Connected ones always show, also when folded.
    for (const p of ports) if (moved.has(p.id) && !shown.includes(p)) shown.push(p);
    nodes.push({ key: targetKey(group), kind: "target", id: group, type: "target", title, x: right + 120, y, inputs: shown.map((p): ViewPort => ({ id: p.id, label: p.label, type: p.type, ...(reacting.has(p.id) && { reacts: true }) })), outputs: [], total: ports.length });
    y += 80 + shown.length * 28;
  }
  for (const [path, { output, edge }] of moved) {
    const option = [...groups.entries()].find(([, g]) => g.ports.some((p) => p.id === path));
    if (!option) continue;
    const [a, out] = portOf(edge.from);
    edges.push({ key: `o:${output.id}`, from: { node: nodeKey(a), port: out }, to: { node: targetKey(option[0]), port: path }, type: output.type === "output_color" ? "color" : "number", output: output.id });
  }
  return { nodes, edges };
}

/** The type of a port on the canvas. */
export function portType(view: GraphView, node: string, port: string, side: "in" | "out"): PortType | null {
  const found = view.nodes.find((n) => n.key === node);
  return (side === "in" ? found?.inputs : found?.outputs)?.find((p) => p.id === port)?.type ?? null;
}

export type Connected = { graph: Graph } | { problem: string };

/** A wire from an output to an input; refused with a reason when the engine wouldn't run it. */
export function connectPorts(scene: Scene, view: GraphView, from: { node: string; port: string }, to: { node: string; port: string }, lookup: Lookup = CATALOG): Connected {
  const graph = scene.graph ?? EMPTY;
  const source = view.nodes.find((n) => n.key === from.node);
  const sink = view.nodes.find((n) => n.key === to.node);
  const gives = source?.outputs.find((p) => p.id === from.port);
  const takes = sink?.inputs.find((p) => p.id === to.port);
  if (!source || source.kind !== "node" || !sink || !gives || !takes) return { problem: "That connection leads nowhere." };
  if (gives.type !== takes.type) return { problem: `${source.title}: ${gives.label} gives ${article(gives.type)}, ${sink.title}: ${takes.label} takes ${article(takes.type)}.` };
  if (sink.kind === "target") {
    if (graph.nodes.filter((n) => !isOutput(n)).length > LIMITS.nodes - 1) return { problem: `A preset has at most ${LIMITS.nodes} nodes.` };
    const path = to.port;
    const already = graph.nodes.find((n) => isOutput(n) && n.params.target === path && feed(graph, n.id));
    if (already) return { problem: `${takes.label} is already moved by another node. Take that wire away first.` };
    if (scene.mappings.some((m) => m.enabled && m.target === path)) return { problem: `${takes.label} already reacts to the music. Two things that move it would fight; take that away first.` };
    const found = targetIn(scene, path, lookup);
    const type = takes.type === "color" ? "output_color" : "output";
    const definition = nodeByType(type)!;
    const id = freeId("out", graph.nodes.map((n) => n.id));
    const now = typeof found?.value === "number" ? found.value : 0;
    const spec = found?.spec;
    const far = spec && (spec.type === "number" || spec.type === "integer") ? (spec.max - now >= now - spec.min ? spec.max : spec.min) : 1;
    const params = { ...defaultsOf(definition.params), target: path, ...(type === "output" ? { mode: "set", min: now, max: round(now + (far - now) / 2) } : {}) };
    const node: GraphNode = { id, type, x: sink.x - 60, y: sink.y, params };
    const edge = { from: `${source.id}.${from.port}`, to: `${id}.${definition.inputs[0].id}` };
    return checked({ nodes: [...graph.nodes, node], edges: [...graph.edges, edge] }, edge);
  }
  const edge = { from: `${source.id}.${from.port}`, to: `${sink.id}.${to.port}` };
  if (graph.edges.some((e) => e.to === edge.to)) return { problem: `${sink.title}: ${takes.label} already has a connection. Take it away first.` };
  return checked({ nodes: graph.nodes, edges: [...graph.edges, edge] }, edge);
}

function article(type: PortType): string {
  return type === "trigger" ? "a trigger" : type === "color" ? "a color" : "a number";
}

/** The graph with the new edge, or why the engine wouldn't take it. */
function checked(graph: Graph, edge: GraphEdge): Connected {
  if (graph.edges.length > LIMITS.edges) return { problem: `A preset has at most ${LIMITS.edges} connections.` };
  const { edges, problems } = checkGraph(graph);
  if (edges.some((e) => e.from === edge.from && e.to === edge.to)) return { graph };
  return { problem: problems.at(-1)?.message ?? "That connection isn’t possible." };
}

/** A wire away. A wire into a layer takes its output node with it. */
export function disconnect(scene: Scene, key: string): Graph {
  const graph = scene.graph ?? EMPTY;
  if (key.startsWith("o:")) {
    const id = key.slice(2);
    return { nodes: graph.nodes.filter((n) => n.id !== id), edges: graph.edges.filter((e) => portOf(e.to)[0] !== id) };
  }
  const [from, to] = key.slice(2).split(">");
  return { nodes: graph.nodes, edges: graph.edges.filter((e) => !(e.from === from && e.to === to)) };
}

export function canAddNode(graph: Graph | undefined): boolean {
  return (graph?.nodes.length ?? 0) < LIMITS.nodes;
}

/** A node of a type where the person put it. */
export function addNode(graph: Graph | undefined, type: string, x: number, y: number): { graph: Graph; id: string } | null {
  const definition = nodeByType(type);
  const base = graph ?? EMPTY;
  if (!definition || definition.group === "output" || !canAddNode(base)) return null;
  const id = freeId(type, base.nodes.map((n) => n.id));
  return { graph: { nodes: [...base.nodes, { id, type, x: Math.round(x), y: Math.round(y), params: defaultsOf(definition.params) }], edges: base.edges }, id };
}

/** Nodes away, with their wires; output nodes that lose what fed them go too. */
export function removeNodes(graph: Graph | undefined, ids: readonly string[]): Graph {
  const base = graph ?? EMPTY;
  const gone = new Set(ids);
  let edges = base.edges.filter((e) => !gone.has(portOf(e.from)[0]) && !gone.has(portOf(e.to)[0]));
  const orphans = base.nodes.filter((n) => isOutput(n) && !gone.has(n.id) && !edges.some((e) => portOf(e.to)[0] === n.id));
  for (const n of orphans) gone.add(n.id);
  edges = edges.filter((e) => !gone.has(portOf(e.to)[0]));
  return { nodes: base.nodes.filter((n) => !gone.has(n.id)), edges };
}

export function moveNodes(graph: Graph, places: Readonly<Record<string, { x: number; y: number }>>): Graph {
  return { ...graph, nodes: graph.nodes.map((n) => (places[n.id] ? { ...n, x: Math.round(places[n.id].x), y: Math.round(places[n.id].y) } : n)) };
}

export function setNodeParams(graph: Graph, id: string, params: GraphNode["params"]): Graph {
  return { ...graph, nodes: graph.nodes.map((n) => (n.id === id ? { ...n, params } : n)) };
}

// --- copy and paste -----------------------------------------------------------------------------------------------------

export const CLIP_FORMAT = "sonara.visualizer.nodes";

export interface Clip {
  format: typeof CLIP_FORMAT;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

/** The chosen nodes, the wires between them, and the outputs they feed. */
export function copyNodes(graph: Graph | undefined, ids: readonly string[]): Clip | null {
  const base = graph ?? EMPTY;
  const chosen = new Set(ids.filter((id) => base.nodes.some((n) => n.id === id && !isOutput(n))));
  if (!chosen.size) return null;
  for (const n of base.nodes) if (isOutput(n) && chosen.has(portOf(feed(base, n.id)?.from ?? "")[0])) chosen.add(n.id);
  return {
    format: CLIP_FORMAT,
    nodes: structuredClone(base.nodes.filter((n) => chosen.has(n.id))),
    edges: base.edges.filter((e) => chosen.has(portOf(e.from)[0]) && chosen.has(portOf(e.to)[0])),
  };
}

/** A clip as plain data from the clipboard, or null. */
export function readClip(text: string): Clip | null {
  try {
    const value = JSON.parse(text) as Partial<Clip>;
    if (value.format !== CLIP_FORMAT || !Array.isArray(value.nodes) || !Array.isArray(value.edges)) return null;
    const nodes = value.nodes.filter((n): n is GraphNode => Boolean(n && typeof n.id === "string" && typeof n.type === "string" && nodeByType(n.type) && typeof n.params === "object"));
    const edges = value.edges.filter((e): e is GraphEdge => Boolean(e && typeof e.from === "string" && typeof e.to === "string"));
    return { format: CLIP_FORMAT, nodes, edges };
  } catch {
    return null;
  }
}

/** A clip into the graph with new ids, moved by an offset; outputs into what this scene doesn't have are left out. As much as fits. */
export function pasteNodes(scene: Scene, clip: Clip, dx: number, dy: number, lookup: Lookup = CATALOG): { graph: Graph; ids: string[] } {
  const base = scene.graph ?? EMPTY;
  const taken = base.nodes.map((n) => n.id);
  const renamed = new Map<string, string>();
  const nodes: GraphNode[] = [];
  for (const n of clip.nodes) {
    if (base.nodes.length + nodes.length >= LIMITS.nodes) break;
    if (isOutput(n)) {
      const target = String(n.params.target ?? "");
      const moved = base.nodes.some((o) => isOutput(o) && o.params.target === target);
      if (!target || !targetIn(scene, target, lookup) || moved) continue;
    }
    const id = freeId(n.id.replace(/_\d+$/, ""), [...taken, ...renamed.values()]);
    renamed.set(n.id, id);
    nodes.push({ ...structuredClone(n), id, x: Math.round(n.x + dx), y: Math.round(n.y + dy) });
  }
  const edges = clip.edges.flatMap((e) => {
    const [a, out] = portOf(e.from);
    const [b, input] = portOf(e.to);
    const from = renamed.get(a);
    const to = renamed.get(b);
    return from && to ? [{ from: `${from}.${out}`, to: `${to}.${input}` }] : [];
  });
  const graph = { nodes: [...base.nodes, ...nodes], edges: [...base.edges, ...edges] };
  // What wouldn't run doesn't come in.
  return { graph: { nodes: graph.nodes, edges: checkGraph(graph).edges }, ids: nodes.filter((n) => !isOutput(n)).map((n) => n.id) };
}
