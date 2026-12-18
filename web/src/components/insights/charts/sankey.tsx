"use client";

/** Sankey: where an amount comes from and where it goes, over two or three steps (provider → quality → library). */
import { useMemo } from "react";
import { bandPath, canAdd, type ChartData, type ChartSeries, describeChart, fitText, type FlowData, flowOf, formatValue, sankeyLayout, shortValue, textWidth } from "@/lib/insights/chart";
import { AXIS_TEXT } from "./axes";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { type Mark, Plot, type PlotSize, usePlotSize } from "./plot";

export interface SankeyProps extends ChartProps {
  /** Nodes per step before the smallest become "Other". Default 8. */
  limit?: number;
}

const NODE = 10;

/** The smallest nodes of each step as one "Other", with their bands. */
export function foldFlow(flow: FlowData, limit: number): { flow: FlowData; folded: number } {
  const amount = new Map<string, number>();
  for (const l of flow.links) {
    amount.set(l.from, (amount.get(l.from) ?? 0) + l.value);
    amount.set(l.to, (amount.get(l.to) ?? 0) + l.value);
  }
  const into = new Map<string, string>();
  const nodes: FlowData["nodes"] = [];
  let folded = 0;
  for (const layer of [...new Set(flow.nodes.map((n) => n.layer))]) {
    const own = flow.nodes.filter((n) => n.layer === layer);
    const sorted = [...own].sort((a, b) => (amount.get(b.key) ?? 0) - (amount.get(a.key) ?? 0));
    const keep = new Set(own.length <= limit ? own : sorted.slice(0, limit));
    const other = `${layer}:other`;
    const rest = own.filter((n) => !keep.has(n));
    nodes.push(...own.filter((n) => keep.has(n)));
    if (rest.length === 0) continue;
    if (!nodes.some((n) => n.key === other)) nodes.push({ key: other, label: "Other", layer });
    for (const n of rest) into.set(n.key, other);
    folded += rest.length;
  }
  if (folded === 0) return { flow, folded };
  const links = new Map<string, FlowData["links"][number]>();
  for (const l of flow.links) {
    const from = into.get(l.from) ?? l.from;
    const to = into.get(l.to) ?? l.to;
    const own = from === l.from && to === l.to;
    const id = `${from}→${to}`;
    const have = links.get(id);
    links.set(id, have ? { ...have, value: have.value + l.value, estimated: have.estimated || l.estimated, drill: undefined } : { ...l, from, to, drill: own ? l.drill : undefined });
  }
  return { flow: { nodes, links: [...links.values()] }, folded };
}

function layoutFlow(data: ChartData, size: PlotSize, limit: number) {
  const text = AXIS_TEXT * size.scale;
  const { flow, folded } = foldFlow(data.flow ?? flowOf(data.series), limit);
  const layout = sankeyLayout(flow, size.width, size.height, { nodeWidth: NODE, gap: Math.max(14, text * 1.4) });
  const last = Math.max(0, ...layout.nodes.map((n) => n.layer));
  const first = Math.min(last, ...layout.nodes.map((n) => n.layer));
  const layers = Math.max(1, last - first);
  const room = (size.width - NODE) / layers - NODE;
  const labels = layout.nodes.map((n) => {
    const right = n.layer === last && last > first;
    const value = shortValue(n.value, data.unit);
    const most = room / (layers > 1 ? 1.15 : 2.05) - textWidth(value, text) - 14;
    return { key: n.key, x: right ? n.x - 6 : n.x + NODE + 6, y: n.y + n.h / 2, anchor: right ? ("end" as const) : ("start" as const), text: fitText(n.label, Math.max(24, most), text), value };
  });
  const whole = layout.nodes.filter((n) => n.layer === first).reduce((s, n) => s + n.value, 0);
  const links = [...layout.links].sort((a, b) => b.value - a.value);
  const marks: Mark[] = links.map((l, i) => {
    const source = flow.links[l.index];
    const series: ChartSeries = data.series.find((s) => `0:${s.key}` === l.from.key) ?? { key: l.from.key, label: l.from.label, points: [] };
    const point = series.points.find((p) => `1:${p.key}` === l.to.key) ?? { key: l.to.key, label: l.to.label, value: l.value, drill: source.drill };
    const x = (l.from.x + NODE + l.to.x) / 2;
    const label = `${l.from.label} → ${l.to.label}`;
    return {
      row: 0,
      col: i,
      box: { x: x - 8, y: (l.y0 + l.y1) / 2 - 8, w: 16, h: 16 },
      tip: { title: label, rows: [{ label: data.valueLabel, value: `${formatValue(l.value, data.unit)}${source.estimated ? " (estimated)" : ""}` }, ...(whole > 0 ? [{ label: "Share", value: formatValue(l.value / whole, "share") }] : [])] },
      choose: l.from.key.endsWith(":other") || l.to.key.endsWith(":other") ? undefined : { series, point, label, drill: source.drill ?? null },
    };
  });
  return { nodes: layout.nodes, links, labels, marks, estimated: links.map((l) => Boolean(flow.links[l.index].estimated)), note: folded > 0 ? `Other is ${folded.toLocaleString("en-US")} smaller ones; the table has each of them` : null };
}

export function Sankey({ data: given, limit = 8, height = 300, onSelect, ...frame }: SankeyProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const layout = useMemo(() => layoutFlow(data, size, canAdd(data) ? limit : Infinity), [data, size, limit]);
  const text = AXIS_TEXT * size.scale;
  /** On the band itself, between its curved edges. */
  const hit = (x: number, y: number): number | null => {
    let best: number | null = null;
    layout.links.forEach((l, i) => {
      const x0 = l.from.x + NODE;
      const t = (x - x0) / (l.to.x - x0 || 1);
      if (t < -0.02 || t > 1.02) return;
      const middle = l.y0 + (l.y1 - l.y0) * t * t * (3 - 2 * t);
      // Thin bands lie on top of thick ones, so the thinnest under the pointer is meant.
      if (Math.abs(y - middle) <= Math.max(6, l.thickness / 2) && (best === null || l.thickness < layout.links[best].thickness)) best = i;
    });
    return best;
  };
  return (
    <ChartFrame {...frame} type="sankey" data={data} height={height} summary={describeChart("sankey", data, [layout.note])} notes={[layout.note]}>
      {(ids) => (
        <Plot frame={ref} size={size} marks={layout.marks} title={frame.title} describedBy={ids.summary} onSelect={onSelect} hit={hit}>
          {(active) => (
            <>
              {layout.links.map((l, i) => (
                <path
                  key={l.index}
                  d={bandPath(l, NODE)}
                  fill={active === i ? "var(--ins-one)" : "var(--ins-quiet)"}
                  fillOpacity={active === i ? 0.55 : active !== null ? 0.14 : 0.26}
                  stroke={active === i ? "var(--ins-one)" : "var(--ins-quiet)"}
                  strokeOpacity={active === i ? 1 : active !== null ? 0.4 : 0.75}
                  strokeWidth={active === i ? 1.5 : 0.75}
                  strokeDasharray={layout.estimated[i] ? "4 3" : undefined}
                  data-testid="chart-band"
                />
              ))}
              {layout.nodes.map((n) => (
                <rect key={n.key} x={n.x} y={n.y} width={NODE} height={Math.max(1.5, n.h)} rx={2} fill={n.key.endsWith(":other") ? "var(--ins-quiet)" : "var(--ins-one)"} data-testid="chart-node" />
              ))}
              {layout.labels.map((l) => (
                <text key={l.key} x={l.x} y={l.y} dy="0.35em" textAnchor={l.anchor} fontSize={text} fill="var(--ins-ink)" className="ins-halo">
                  {l.text}
                  <tspan fill="var(--ins-ink-quiet)" className="tabular-nums" dx="6">
                    {l.value}
                  </tspan>
                </text>
              ))}
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}
