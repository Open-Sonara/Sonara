"use client";

/**
 * ScatterPlot: whether two measures go together (tempo against energy, track by track). At most three groups, each
 * with its own shape as well as its color. Thousands of points become dots whose size says how many they stand for.
 */
import { useMemo } from "react";
import { binPoints2d, type ChartData, type ChartPoint, type ChartSeries, CROSSING_SLOTS, describeChart, formatValue, pointName, pointValue, seriesColors, startsAtZero, textWidth, valueScale, type ValueScale } from "@/lib/insights/chart";
import { type Area, AXIS_TEXT, tickRoom, ValueAxis } from "./axes";
import { ChartFrame, type ChartProps, type LegendEntry, NO_DATA } from "./chart-frame";
import { SHAPES, shapePath } from "./patterns";
import { type Mark, Plot, type PlotSize, usePlotSize } from "./plot";

export interface ScatterPlotProps extends ChartProps {
  /** Start the axes at 0. Default: yes, except for levels such as tempo. */
  zero?: { x?: boolean; y?: boolean };
}

/** More points than this are gathered into bins. */
const MOST = 800;

interface Dot {
  x: number;
  y: number;
  r: number;
  series: number;
  count: number;
}

function layoutScatter(data: ChartData, size: PlotSize, zero: ScatterPlotProps["zero"]) {
  const text = AXIS_TEXT * size.scale;
  const series = data.series.slice(0, 3);
  const known = series.flatMap((s, i) => s.points.filter((p) => p.value !== null && typeof p.x === "number").map((p) => ({ p, s, i })));
  const left = data.series.reduce((n, s) => n + s.points.length, 0) - known.length;
  const ys = valueScale(known.map(({ p }) => p.value), data.unit, { count: Math.max(2, Math.min(5, Math.round(size.height / 52))), zero: zero?.y ?? startsAtZero(data.unit) });
  const room = tickRoom(ys.ticks, text);
  const area: Area = { left: room, top: text * 1.9, width: Math.max(20, size.width - room - 10), height: Math.max(20, size.height - text * 3.4 - 18) };
  const xs = valueScale(known.map(({ p }) => p.x), data.xUnit ?? "count", { count: Math.max(2, Math.min(7, Math.floor(area.width / (70 * size.scale)))), zero: zero?.x ?? startsAtZero(data.xUnit ?? "count") });
  const at = ({ p }: { p: ChartPoint }) => ({ x: area.left + area.width * xs.at(p.x!), y: area.top + area.height * (1 - ys.at(p.value!)) });
  const dots: Dot[] = [];
  const marks: Mark[] = [];
  const add = (dot: Dot, tip: Mark["tip"], choose?: Mark["choose"]) => {
    dots.push(dot);
    marks.push({ row: 0, col: 0, box: { x: dot.x - dot.r, y: dot.y - dot.r, w: dot.r * 2, h: dot.r * 2 }, tip, choose });
  };
  const binned = known.length > MOST;
  if (binned) {
    series.forEach((s: ChartSeries, i) => {
      const own = known.filter((k) => k.i === i);
      const bins = binPoints2d(own.map(at), 22);
      const most = Math.max(1, ...bins.map((b) => b.members.length));
      for (const b of bins) {
        const members = b.members.map((m) => own[m].p);
        const range = (values: number[], unit: string) => `${formatValue(Math.min(...values), unit)} to ${formatValue(Math.max(...values), unit)}`;
        add(
          { x: b.x, y: b.y, r: 2.5 + 7.5 * Math.sqrt(b.members.length / most), series: i, count: members.length },
          { title: members.length === 1 ? pointName(members[0]) : `${members.length.toLocaleString("en-US")} together${series.length > 1 ? `, ${s.label}` : ""}`, rows: [{ label: data.xLabel ?? "Across", value: range(members.map((p) => p.x!), data.xUnit ?? "count") }, { label: data.valueLabel, value: range(members.map((p) => p.value!), data.unit) }] },
          members.length === 1 ? { series: s, point: members[0], label: pointName(members[0]), drill: members[0].drill ?? null } : undefined,
        );
      }
    });
  } else {
    for (const k of known) {
      add(
        { ...at(k), r: 4.5, series: k.i, count: 1 },
        { title: pointName(k.p), rows: [{ label: data.xLabel ?? "Across", value: formatValue(k.p.x, data.xUnit ?? "count") }, { label: data.valueLabel, value: pointValue(k.p, data.unit) }, ...(k.p.also ?? []).map((a) => ({ label: a.label, value: formatValue(a.value, a.unit) })), ...(series.length > 1 ? [{ label: data.seriesLabel ?? "Group", value: k.s.label }] : [])], notes: k.p.note ? [k.p.note] : [] },
        { series: k.s, point: k.p, label: pointName(k.p), drill: k.p.drill ?? null },
      );
    }
  }
  // The keyboard goes from left to right, whatever order the points came in.
  [...marks.keys()].sort((a, b) => dots[a].x - dots[b].x || dots[a].y - dots[b].y).forEach((i, order) => (marks[i].col = order));
  const notes = [
    binned ? `${known.length.toLocaleString("en-US")} points gathered into ${dots.length.toLocaleString("en-US")} dots, larger where there are more; the table has every one` : null,
    left > 0 ? `${left.toLocaleString("en-US")} without both values are left out` : null,
  ];
  return { area, xs, ys, dots, marks, notes };
}

/** Ticks under the plot, with the measure's name at the right end. */
function AcrossAxis({ scale, area, size }: { scale: ValueScale; area: Area; size: number }) {
  return (
    <g>
      {scale.ticks.map((t) => {
        const x = area.left + area.width * scale.at(t.value);
        const half = textWidth(t.label, size) / 2;
        return (
          <g key={t.value}>
            <line x1={x} x2={x} y1={area.top} y2={area.top + area.height} stroke={t.value === 0 ? "var(--ins-base)" : "var(--ins-grid)"} />
            <text x={Math.min(x, area.left + area.width + 10 - half)} y={area.top + area.height + size + 4} textAnchor="middle" fontSize={size} fill="var(--ins-ink-quiet)" className="tabular-nums">
              {t.label}
            </text>
          </g>
        );
      })}
      <line x1={area.left} x2={area.left + area.width} y1={area.top + area.height} y2={area.top + area.height} stroke="var(--ins-base)" />
    </g>
  );
}

export function ScatterPlot({ data: given, zero, height = 280, onSelect, ...frame }: ScatterPlotProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const layout = useMemo(() => layoutScatter(data, size, zero), [data, size, zero]);
  const series = data.series.slice(0, 3);
  const colors = seriesColors(series, CROSSING_SLOTS);
  const text = AXIS_TEXT * size.scale;
  const legend: LegendEntry[] = series.length > 1 ? series.map((s, i) => ({ label: s.label, kind: SHAPES[i], color: colors[i] })) : [];
  return (
    <ChartFrame {...frame} type="scatter" data={data} height={height} summary={describeChart("scatter", data, layout.notes)} notes={layout.notes} legend={legend}>
      {(ids) => (
        <Plot frame={ref} size={size} marks={layout.marks} title={frame.title} describedBy={ids.summary} onSelect={onSelect}>
          {(active) => (
            <>
              <ValueAxis scale={layout.ys} area={layout.area} size={text} />
              <AcrossAxis scale={layout.xs} area={layout.area} size={text} />
              <text x={0} y={text} fontSize={text} fill="var(--ins-ink-quiet)">
                ↑ {data.valueLabel}
              </text>
              <text x={size.width} y={size.height - 3} textAnchor="end" fontSize={text} fill="var(--ins-ink-quiet)">
                {data.xLabel ?? ""} →
              </text>
              {layout.dots.map((d, i) => (
                <path key={i} d={shapePath(SHAPES[d.series], d.x, d.y, active === i ? d.r + 2 : d.r)} fill={colors[d.series]} fillOpacity={0.82} stroke="var(--ins-paper)" strokeWidth={1.25} data-testid="chart-dot" />
              ))}
              {active !== null && <path d={shapePath(SHAPES[layout.dots[active].series], layout.dots[active].x, layout.dots[active].y, layout.dots[active].r + 2)} fill={colors[layout.dots[active].series]} stroke="var(--ins-ink)" strokeWidth={1.5} />}
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}
