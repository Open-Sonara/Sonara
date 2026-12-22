/**
 * Sonara Visualizer (Phase 44), editor: arranging a graph left to right with dagre, for any boxes and wires. Flow has its
 * own (`lib/flow/editor/layout.ts`, with groups); this one knows nothing of either editor. The arranged block keeps the
 * top-left corner the boxes had, so the canvas doesn't jump.
 * Not desktop-synced; no `next/*` imports.
 */
import { Graph, layout } from "@dagrejs/dagre";

export interface Box {
  id: string;
  x: number;
  y: number;
  width: number;
  height: number;
}

export function arrange(boxes: readonly Box[], wires: readonly { from: string; to: string }[], gap = { nodes: 32, columns: 80 }): Record<string, { x: number; y: number }> {
  if (boxes.length === 0) return {};
  const g = new Graph();
  g.setGraph({ rankdir: "LR", nodesep: gap.nodes, ranksep: gap.columns, marginx: 0, marginy: 0 });
  g.setDefaultEdgeLabel(() => ({}));
  const ids = new Set(boxes.map((b) => b.id));
  for (const b of boxes) g.setNode(b.id, { width: b.width, height: b.height });
  for (const w of wires) if (ids.has(w.from) && ids.has(w.to) && w.from !== w.to) g.setEdge(w.from, w.to);
  layout(g);
  const left = Math.min(...boxes.map((b) => b.x));
  const top = Math.min(...boxes.map((b) => b.y));
  const placed = boxes.map((b) => {
    const n = g.node(b.id) as { x: number; y: number };
    return { id: b.id, x: n.x - b.width / 2, y: n.y - b.height / 2 };
  });
  const minX = Math.min(...placed.map((p) => p.x));
  const minY = Math.min(...placed.map((p) => p.y));
  return Object.fromEntries(placed.map((p) => [p.id, { x: Math.round(p.x - minX + left), y: Math.round(p.y - minY + top) }]));
}
