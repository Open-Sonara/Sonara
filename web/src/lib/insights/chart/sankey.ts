/** Sankey layout: columns of nodes as tall as what flows through them, and bands between them as thick as their value. */
import type { ChartSeries, FlowData } from "./types";

export interface SankeyNode {
  key: string;
  label: string;
  layer: number;
  value: number;
  x: number;
  y: number;
  h: number;
}

export interface SankeyLink {
  /** The link's place in the input. */
  index: number;
  from: SankeyNode;
  to: SankeyNode;
  value: number;
  /** Middle of the band at each end. */
  y0: number;
  y1: number;
  thickness: number;
}

export interface SankeyLayout {
  nodes: SankeyNode[];
  links: SankeyLink[];
}

/** The flow between a chart's series (left) and their points (right). The same name on both sides stays two nodes. */
export function flowOf(series: readonly ChartSeries[]): FlowData {
  const right = new Map<string, { key: string; label: string; layer: number }>();
  const links: FlowData["links"] = [];
  for (const s of series) {
    for (const p of s.points) {
      if (!right.has(p.key)) right.set(p.key, { key: `1:${p.key}`, label: p.label, layer: 1 });
      if (p.value !== null && p.value > 0) links.push({ from: `0:${s.key}`, to: `1:${p.key}`, value: p.value, ...(p.estimated ? { estimated: true } : {}), drill: p.drill });
    }
  }
  return { nodes: [...series.map((s) => ({ key: `0:${s.key}`, label: s.label, layer: 0 })), ...right.values()], links };
}

/**
 * Nodes are placed in their layers (largest first, then moved towards the middle of what they are connected to so
 * that bands cross less) and centered in the height. Nodes without any flow are left out.
 */
export function sankeyLayout(flow: FlowData, width: number, height: number, opts: { nodeWidth?: number; gap?: number } = {}): SankeyLayout {
  const nodeWidth = opts.nodeWidth ?? 10;
  const links = flow.links.map((l, index) => ({ ...l, index })).filter((l) => l.value > 0 && Number.isFinite(l.value));
  const sums = new Map<string, { in: number; out: number }>();
  for (const l of links) {
    const a = sums.get(l.from) ?? { in: 0, out: 0 };
    a.out += l.value;
    sums.set(l.from, a);
    const b = sums.get(l.to) ?? { in: 0, out: 0 };
    b.in += l.value;
    sums.set(l.to, b);
  }
  const nodes: SankeyNode[] = flow.nodes
    .filter((n) => sums.has(n.key))
    .map((n) => ({ ...n, value: Math.max(sums.get(n.key)!.in, sums.get(n.key)!.out), x: 0, y: 0, h: 0 }));
  if (nodes.length === 0) return { nodes: [], links: [] };
  const byKey = new Map(nodes.map((n) => [n.key, n]));
  const real = links.filter((l) => byKey.has(l.from) && byKey.has(l.to));
  const used = [...new Set(nodes.map((n) => n.layer))].sort((a, b) => a - b);
  const layers = used.map((layer) => nodes.filter((n) => n.layer === layer).sort((a, b) => b.value - a.value));
  const longest = Math.max(...layers.map((l) => l.length));
  const gap = longest > 1 ? Math.min(opts.gap ?? 12, (height * 0.5) / (longest - 1)) : 0;
  const scale = Math.min(...layers.map((l) => (height - gap * (l.length - 1)) / l.reduce((s, n) => s + n.value, 0)));
  layers.forEach((layer, i) => {
    for (const n of layer) {
      n.h = n.value * scale;
      n.x = layers.length > 1 ? (i * (width - nodeWidth)) / (layers.length - 1) : 0;
    }
  });
  const stackLayer = (layer: SankeyNode[]) => {
    const tall = layer.reduce((s, n) => s + n.h, 0) + gap * (layer.length - 1);
    let y = (height - tall) / 2;
    for (const n of layer) {
      n.y = y;
      y += n.h + gap;
    }
  };
  layers.forEach(stackLayer);
  const middle = (n: SankeyNode) => n.y + n.h / 2;
  for (let round = 0; round < 4; round++) {
    const forward = round % 2 === 0;
    (forward ? layers.slice(1) : layers.slice(0, -1).reverse()).forEach((layer) => {
      const pull = new Map(
        layer.map((n) => {
          const mine = real.filter((l) => (forward ? l.to : l.from) === n.key);
          const weight = mine.reduce((s, l) => s + l.value, 0);
          return [n.key, weight ? mine.reduce((s, l) => s + l.value * middle(byKey.get(forward ? l.from : l.to)!), 0) / weight : middle(n)];
        }),
      );
      layer.sort((a, b) => pull.get(a.key)! - pull.get(b.key)! || b.value - a.value);
      stackLayer(layer);
    });
  }
  const leaving = new Map(nodes.map((n) => [n.key, n.y]));
  const arriving = new Map(nodes.map((n) => [n.key, n.y]));
  const placed: SankeyLink[] = real.map((l) => ({ index: l.index, from: byKey.get(l.from)!, to: byKey.get(l.to)!, value: l.value, y0: 0, y1: 0, thickness: l.value * scale }));
  for (const l of [...placed].sort((a, b) => middle(a.to) - middle(b.to))) {
    const y = leaving.get(l.from.key)!;
    l.y0 = y + l.thickness / 2;
    leaving.set(l.from.key, y + l.thickness);
  }
  for (const l of [...placed].sort((a, b) => middle(a.from) - middle(b.from))) {
    const y = arriving.get(l.to.key)!;
    l.y1 = y + l.thickness / 2;
    arriving.set(l.to.key, y + l.thickness);
  }
  return { nodes, links: placed };
}

/** The outline of a band between two nodes. */
export function bandPath(link: SankeyLink, nodeWidth = 10): string {
  const x0 = link.from.x + nodeWidth;
  const x1 = link.to.x;
  const mid = (x0 + x1) / 2;
  const half = link.thickness / 2;
  const n = (v: number) => v.toFixed(2);
  return `M${n(x0)},${n(link.y0 - half)}C${n(mid)},${n(link.y0 - half)} ${n(mid)},${n(link.y1 - half)} ${n(x1)},${n(link.y1 - half)}L${n(x1)},${n(link.y1 + half)}C${n(mid)},${n(link.y1 + half)} ${n(mid)},${n(link.y0 + half)} ${n(x0)},${n(link.y0 + half)}Z`;
}
