/** Automatic arrangement: dagre lays the nodes out left to right; groups are refitted around their nodes. */
import { Graph, layout } from "@dagrejs/dagre";
import type { FlowGraph } from "../types";
import { boundsOf, fitGroups, type SizeOf } from "./graph";

export interface ArrangeOptions {
  /** Gap between nodes in the same column. */
  nodesep?: number;
  /** Gap between columns. */
  ranksep?: number;
  /** Arrange only these nodes (the rest stay put). Default: all. */
  only?: string[];
}

/**
 * Lays the graph out left to right. The arranged block keeps the top-left corner the nodes had, so the canvas
 * doesn't jump. Notes stay where they are.
 */
export function autoArrange(graph: FlowGraph, sizeOf: SizeOf, options: ArrangeOptions = {}): FlowGraph {
  const only = options.only ? new Set(options.only) : null;
  const nodes = graph.nodes.filter((n) => !only || only.has(n.id));
  if (nodes.length === 0) return graph;
  const ids = new Set(nodes.map((n) => n.id));
  // A compound graph keeps each group's nodes together.
  const g = new Graph({ compound: true });
  g.setGraph({ rankdir: "LR", nodesep: options.nodesep ?? 48, ranksep: options.ranksep ?? 96, marginx: 0, marginy: 0 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const n of nodes) {
    const size = sizeOf(n.id);
    g.setNode(n.id, { width: size.w, height: size.h });
  }
  for (const group of graph.groups) {
    const members = nodes.filter((n) => n.group === group.id);
    if (members.length === 0) continue;
    const clusterId = `cluster:${group.id}`;
    g.setNode(clusterId, {});
    for (const m of members) g.setParent(m.id, clusterId);
  }
  for (const e of graph.edges) if (ids.has(e.source) && ids.has(e.target)) g.setEdge(e.source, e.target);
  layout(g);

  const before = boundsOf(nodes, sizeOf);
  const placed = new Map<string, { x: number; y: number }>();
  let minX = Infinity;
  let minY = Infinity;
  for (const n of nodes) {
    const p = g.node(n.id) as { x: number; y: number } | undefined;
    if (!p) continue;
    const size = sizeOf(n.id);
    const pos = { x: p.x - size.w / 2, y: p.y - size.h / 2 };
    placed.set(n.id, pos);
    minX = Math.min(minX, pos.x);
    minY = Math.min(minY, pos.y);
  }
  const dx = (before?.x ?? 0) - minX;
  const dy = (before?.y ?? 0) - minY;
  const arranged: FlowGraph = {
    ...graph,
    nodes: graph.nodes.map((n) => {
      const p = placed.get(n.id);
      return p ? { ...n, position: { x: Math.round(p.x + dx), y: Math.round(p.y + dy) } } : n;
    }),
  };
  return fitGroups(arranged, sizeOf);
}
