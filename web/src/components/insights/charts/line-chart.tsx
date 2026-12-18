"use client";

/**
 * LineChart: how something runs over time, for one to seven series on one axis. AreaChart: the same for one series,
 * or parts stacked to a whole. Steps that weren't recorded break the line and are hatched; estimated stretches are dotted.
 */
import { useMemo } from "react";
import {
  changeOf,
  changeText,
  type ChartData,
  type ChartSeries,
  describeChart,
  fitText,
  formatValue,
  marksUsed,
  NOT_RECORDED,
  pointValue,
  prepare,
  QUIET_COLOR,
  seriesColors,
  spreadLabels,
  stackSeries,
  startsAtZero,
  textWidth,
  thinLine,
  timeTicks,
  unknownRuns,
  valueScale,
  type WeekStart,
} from "@/lib/insights/chart";
import { type Area, AXIS_TEXT, PlaceLabels, tickRoom, UnknownBands, ValueAxis } from "./axes";
import { ChartFrame, type ChartProps, type LegendEntry, NO_DATA } from "./chart-frame";
import { PatternDefs, textureUrl, usePatternId } from "./patterns";
import { type Mark, Plot, type PlotSize, type TipRow, usePlotSize } from "./plot";

export interface LineChartProps extends ChartProps {
  /** Start the value axis at 0. Default: yes, except for levels such as tempo or loudness. */
  zero?: boolean;
  /** A fixed top of the axis (1 for shares, 100 for scores). */
  max?: number;
  /** Weekly ticks fall on this day. */
  weekStarts?: WeekStart;
}

/** More places than this are thinned to the ones that carry the line's shape. */
const MOST = 400;

interface Stroke {
  d: string;
  estimated: boolean;
}

interface LineLayout {
  area: Area;
  scale: ReturnType<typeof valueScale>;
  lines: { series: ChartSeries; color: string; slot: number | null; strokes: Stroke[]; previous: string; fill: string; dots: { x: number; y: number; estimated: boolean }[]; end: { x: number; y: number } | null }[];
  bands: { from: number; to: number }[];
  labels: { x: number; text: string }[];
  ends: { text: string; x: number; y: number; from: number; color: string }[];
  marks: Mark[];
  /** The x of each mark, and the dots to draw when it's active. */
  at: { x: number; dots: { y: number; color: string; row: number }[] }[];
  notes: string[];
  /** So many points that a full-width line would be a solid block. */
  dense: boolean;
}

export const slotOf = (s: ChartSeries, i: number, count: number): number | null => (count === 1 && s.slot === undefined ? null : s.key === "other" ? null : (s.slot ?? i + 1));

const px = (n: number) => n.toFixed(1);

/** Which places to draw: all of them, or per recorded stretch the ones that keep its peaks and dips. */
function keptPlaces(series: readonly ChartSeries[], count: number): Set<number> | null {
  if (count <= MOST) return null;
  const keep = new Set<number>();
  for (const s of series) {
    const unknown = s.points.map((p) => p.value === null);
    const known = unknown.filter((u) => !u).length || 1;
    let from = 0;
    for (let i = 0; i <= count; i++) {
      if (i < count && !unknown[i]) continue;
      if (i > from) {
        const run = s.points.slice(from, i).map((p, k) => ({ x: k, y: p.value! }));
        for (const k of thinLine(run, Math.max(3, Math.round((MOST / series.length) * (run.length / known))))) keep.add(from + k);
      }
      from = i + 1;
    }
  }
  return keep;
}

function layoutLines(data: ChartData, size: PlotSize, opts: { area: boolean; zero?: boolean; max?: number; weekStarts?: WeekStart }): LineLayout {
  const text = AXIS_TEXT * size.scale;
  const { places, series, unknown } = prepare(data);
  const n = places.length;
  const colors = seriesColors(series);
  const stacked = opts.area && series.length > 1;
  const columns = stacked ? stackSeries(series) : null;
  const values = columns ? columns.flatMap((c) => [c.high, c.low]) : series.flatMap((s) => s.points.flatMap((p) => [p.value, p.previous]));
  const scale = valueScale(values, data.unit, { count: Math.max(2, Math.min(5, Math.round(size.height / 52))), zero: opts.zero ?? (opts.area || startsAtZero(data.unit)), max: opts.max });
  const left = tickRoom(scale.ticks, text);
  const bottom = text + 10;
  const top = text * 0.6;

  const last = (s: ChartSeries) => s.points.findLastIndex((p) => p.value !== null);
  // Names at the ends of two to four lines, where there's room for them beside the plot.
  const named = !stacked && series.length >= 2 && series.length <= 4 && size.width >= 520 * size.scale;
  const nameRoom = named ? Math.min(140 * size.scale, Math.max(...series.map((s) => textWidth(s.label, text)))) + 16 : 6;
  const area: Area = { left, top, width: Math.max(20, size.width - left - nameRoom), height: Math.max(20, size.height - top - bottom) };
  const t0 = places[0]?.t;
  const t1 = places[n - 1]?.t;
  const timed = data.axis === "time" && data.bucket && t0 !== undefined && t1 !== undefined;
  const fraction = (i: number) => (n < 2 ? 0.5 : timed && t1 > t0 ? (places[i].t! - t0) / (t1 - t0) : i / (n - 1));
  const x = (i: number) => area.left + 4 + fraction(i) * (area.width - 8);
  const y = (v: number) => area.top + area.height * (1 - scale.at(v));
  const kept = keptPlaces(series, n);
  const shown = places.map((_, i) => i).filter((i) => !kept || kept.has(i) || unknown[i]);

  const lines = series.map((s, row) => {
    const heightOf = (i: number): number | null => {
      if (!columns) return s.points[i].value;
      const p = s.points[i];
      if (p.value === null) return null;
      const before = series.slice(0, row).reduce((sum, b) => sum + Math.max(0, b.points[i].value ?? 0), 0);
      return before + Math.max(0, p.value);
    };
    const strokes: Stroke[] = [];
    const dots: { x: number; y: number; estimated: boolean }[] = [];
    const fills: string[] = [];
    let run: number[] = [];
    const flush = () => {
      if (run.length === 0) return;
      const at = run.map((i) => ({ i, x: x(i), y: y(heightOf(i)!) }));
      if (run.length === 1) dots.push({ x: at[0].x, y: at[0].y, estimated: Boolean(s.points[run[0]].estimated) });
      for (let k = 1; k < at.length; k++) {
        const estimated = Boolean(s.points[at[k].i].estimated || s.points[at[k - 1].i].estimated);
        const current = strokes[strokes.length - 1];
        if (k > 1 && current?.estimated === estimated) current.d += `L${px(at[k].x)},${px(at[k].y)}`;
        else strokes.push({ estimated, d: `M${px(at[k - 1].x)},${px(at[k - 1].y)}L${px(at[k].x)},${px(at[k].y)}` });
      }
      if (opts.area && run.length > 1) {
        const floor = run.map((i) => (columns ? series.slice(0, row).reduce((sum, b) => sum + Math.max(0, b.points[i].value ?? 0), 0) : Math.min(scale.max, Math.max(scale.min, 0))));
        fills.push(`M${at.map((a) => `${px(a.x)},${px(a.y)}`).join("L")}L${at.map((a, k) => `${px(a.x)},${px(y(floor[k]))}`).reverse().join("L")}Z`);
      }
      run = [];
    };
    let before: number | null = null;
    for (const i of kept ? shown : places.keys()) {
      const gap = before !== null && s.points.slice(before + 1, i).some((p) => p.value === null);
      if (heightOf(i) === null || gap) flush();
      if (heightOf(i) !== null) run.push(i);
      before = i;
    }
    flush();
    const previous: string[] = [];
    let open = false;
    for (const i of shown) {
      const v = s.points[i].previous;
      if (typeof v === "number") previous.push(`${open ? "L" : "M"}${px(x(i))},${px(y(v))}`);
      open = typeof v === "number";
    }
    const e = last(s);
    return { series: s, color: colors[row], slot: slotOf(s, row, series.length), strokes, dots, fill: fills.join(""), previous: stacked ? "" : previous.join(""), end: e >= 0 ? { x: x(e), y: y(heightOf(e)!) } : null };
  });

  const half = n > 1 ? (x(1) - x(0)) / 2 : area.width / 2;
  const runs = unknownRuns(unknown);
  const bands = runs.map(([a, b]) => ({ from: Math.max(area.left, a === 0 ? area.left : x(a) - half), to: Math.min(area.left + area.width, b === n - 1 ? area.left + area.width : x(b) + half) }));

  const labels = timed
    ? timeTicks(t0, t1, data.bucket!, Math.max(2, Math.floor(area.width / (64 * size.scale))), { weekStarts: opts.weekStarts }).map((t) => ({ x: area.left + 4 + (t1 > t0 ? (t.t - t0) / (t1 - t0) : 0.5) * (area.width - 8), text: t.label }))
    : places.map((p, i) => ({ x: x(i), text: p.label }));

  const ends: LineLayout["ends"] = [];
  if (named) {
    const alive = lines.filter((l) => l.end);
    const spread = spreadLabels(alive.map((l) => l.end!.y), text * 1.25, area.top + text / 2, area.top + area.height - text / 2);
    if (spread) alive.forEach((l, i) => ends.push({ text: l.series.label, x: area.left + area.width + 10, y: spread[i], from: l.end!.y, color: l.color }));
  }

  const marks: Mark[] = [];
  const at: LineLayout["at"] = [];
  const rowAt = (i: number, row: number) => {
    const s = series[row];
    const p = s.points[i];
    const line = lines[row];
    return { s, p, swatch: { kind: "line" as const, color: line.color, slot: line.slot } };
  };
  let skip = -1;
  for (const i of shown) {
    if (i <= skip) continue;
    if (unknown[i]) {
      const [a, b] = runs.find(([from, to]) => i >= from && i <= to)!;
      skip = b;
      const why = series[0].points[a].missing;
      marks.push({ row: 0, col: i, box: { x: x(a) - 1, y: area.top, w: Math.max(2, x(b) - x(a)), h: area.height }, tip: { title: a === b ? places[a].longLabel : `${places[a].longLabel} – ${places[b].longLabel}`, rows: [{ value: why ?? data.missingLabel ?? NOT_RECORDED }] } });
      at.push({ x: (x(a) + x(b)) / 2, dots: [] });
      continue;
    }
    const dots = lines.flatMap((l, row) => {
      const p = l.series.points[i];
      if (p.value === null) return [];
      const base = columns ? series.slice(0, row).reduce((sum, b) => sum + Math.max(0, b.points[i].value ?? 0), 0) : 0;
      return [{ row, color: l.color, y: y(base + p.value) }];
    });
    for (const dot of dots) {
      const { s, p } = rowAt(i, dot.row);
      const single = series.length === 1;
      const rows: TipRow[] = single
        ? [
            { label: data.valueLabel, value: pointValue(p, data.unit), swatch: typeof p.previous === "number" ? { kind: "line" as const, color: colors[0] } : undefined, strong: true },
            ...(p.previous !== undefined ? [{ label: data.previousLabel ?? "Earlier period", value: formatValue(p.previous, data.unit), swatch: { kind: "previous-line" as const } }] : []),
          ]
        : series.map((_, row) => {
            const r = rowAt(i, row);
            return { label: r.s.label, value: pointValue(r.p, data.unit), swatch: r.swatch, strong: row === dot.row };
          });
      if (columns && columns[i].total !== null) rows.push({ label: "Together", value: formatValue(columns[i].total, data.unit) });
      const change = typeof p.previous === "number" ? [`${single ? "" : `${s.label}: `}${changeText(changeOf(p.value, p.previous), data.unit, data.percentages)}${single ? "" : ` from ${formatValue(p.previous, data.unit)}, ${data.previousLabel ?? "earlier period"}`}`] : [];
      marks.push({
        row: dot.row,
        col: i,
        box: { x: x(i) - 5, y: dot.y - 5, w: 10, h: 10 },
        tip: { title: places[i].longLabel, rows, notes: [...change, ...(p.note ? [p.note] : [])] },
        choose: p.grouped ? undefined : { series: s, point: p, label: single ? places[i].longLabel : `${s.label}, ${places[i].longLabel}`, drill: p.drill ?? null },
      });
      at.push({ x: x(i), dots });
    }
  }
  return { area, scale, lines, bands, labels, ends, marks, at, dense: shown.length > area.width / 2.5, notes: kept ? [`Drawn from ${kept.size.toLocaleString("en-US")} of ${n.toLocaleString("en-US")} values; the table has all of them`] : [] };
}

/** What a legend says besides the series: the earlier period, estimates, gaps. */
export function legendEntries(data: ChartData, shape: "line" | "bar", opts: { previous?: boolean } = {}): LegendEntry[] {
  const colors = seriesColors(data.series);
  const used = marksUsed(data);
  const several = data.series.length > 1;
  const previous = used.previous && opts.previous !== false;
  const entries: LegendEntry[] = [];
  if (several || previous) data.series.forEach((s, i) => entries.push({ label: several ? s.label : data.valueLabel, kind: shape, color: colors[i], slot: slotOf(s, i, data.series.length) }));
  if (previous) entries.push({ label: data.previousLabel ?? "Earlier period", kind: shape === "line" ? "previous-line" : "previous-bar" });
  if (used.estimated) entries.push({ label: "Estimated", kind: shape === "line" ? "estimated-line" : "estimated", color: several ? undefined : colors[0] });
  // Lines hatch a step only where no series has a value; bars do it bar by bar.
  if ((shape === "bar" && used.missing) || prepare(data).unknown.some(Boolean)) entries.push({ label: data.missingLabel ?? NOT_RECORDED, kind: "missing" });
  return entries;
}

function Lines({ type, data: given, zero, max, weekStarts, height = 220, onSelect, ...frame }: LineChartProps & { type: "line" | "area" }) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const pattern = usePatternId();
  const area = type === "area";
  const layout = useMemo(() => layoutLines(data, size, { area, zero, max, weekStarts }), [data, size, area, zero, max, weekStarts]);
  const text = AXIS_TEXT * size.scale;
  return (
    <ChartFrame {...frame} type={type} data={data} height={height} summary={describeChart(type, data, layout.notes)} notes={layout.notes} legend={legendEntries(data, area && data.series.length > 1 ? "bar" : "line", { previous: !(area && data.series.length > 1) })}>
      {(ids) => (
        <Plot frame={ref} size={size} marks={layout.marks} title={frame.title} describedBy={ids.summary} along="x" start={data.axis === "time" ? "last" : "first"} onSelect={onSelect}>
          {(active) => {
            const on = active === null ? null : layout.at[active];
            return (
              <>
                <PatternDefs id={pattern} />
                <ValueAxis scale={layout.scale} area={layout.area} size={text} />
                <UnknownBands bands={layout.bands} area={layout.area} pattern={pattern} size={text} label={data.missingLabel} />
                <PlaceLabels labels={layout.labels} y={size.height - 3} size={text} min={0} max={size.width} />
                {area &&
                  layout.lines.map((l, i) => (
                    <g key={l.series.key}>
                      <path d={l.fill} fill={l.color} opacity={layout.lines.length > 1 ? 0.38 : 0.14} />
                      {textureUrl(pattern, l.slot) && <path d={l.fill} fill={textureUrl(pattern, l.slot)!} className="ins-texture" data-row={i} />}
                    </g>
                  ))}
                {/* Quiet gray for one series; with several, only the color says whose line from before it is. */}
                {layout.lines.map((l) => l.previous && <path key={`${l.series.key}-previous`} d={l.previous} fill="none" stroke={layout.lines.length > 1 ? l.color : QUIET_COLOR} strokeWidth={layout.lines.length > 1 ? 1.25 : 1.75} strokeDasharray="6 4" strokeLinejoin="round" data-testid="chart-previous" />)}
                {layout.lines.map((l) => (
                  <g key={l.series.key} fill="none" stroke={l.color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" data-testid="chart-line">
                    {l.strokes.map((s, i) => (
                      <path key={i} d={s.d} strokeWidth={layout.dense ? 1.25 : s.estimated ? 2.5 : 2} strokeDasharray={s.estimated ? "0.1 5" : undefined} data-slot-line={s.estimated ? undefined : (l.slot ?? undefined)} data-estimated={s.estimated || undefined} />
                    ))}
                    {l.dots.map((d, i) => (
                      <circle key={`dot${i}`} cx={d.x} cy={d.y} r={4} fill={d.estimated ? "var(--ins-paper)" : l.color} stroke={d.estimated ? l.color : "var(--ins-paper)"} strokeWidth={2} data-testid="chart-dot" />
                    ))}
                  </g>
                ))}
                {layout.ends.map((e) => (
                  <g key={e.text}>
                    {Math.abs(e.y - e.from) > 3 && <path d={`M${e.x - 8},${e.from}L${e.x - 3},${e.y}`} stroke="var(--ins-quiet)" strokeWidth={1} fill="none" />}
                    <circle cx={e.x} cy={e.y} r={2.5} fill={e.color} />
                    <text x={e.x + 6} y={e.y} dy="0.32em" fontSize={text} fill="var(--ins-ink)">
                      {fitText(e.text, size.width - e.x - 6, text)}
                    </text>
                  </g>
                ))}
                {on && (
                  <g>
                    <line x1={on.x} x2={on.x} y1={layout.area.top} y2={layout.area.top + layout.area.height} stroke="var(--ins-quiet)" strokeWidth={1} />
                    {on.dots.map((d) => (
                      <circle key={d.row} cx={on.x} cy={d.y} r={active !== null && layout.marks[active].row === d.row ? 5 : 3.5} fill={d.color} stroke="var(--ins-paper)" strokeWidth={2} />
                    ))}
                  </g>
                )}
              </>
            );
          }}
        </Plot>
      )}
    </ChartFrame>
  );
}

export function LineChart(props: LineChartProps) {
  return <Lines {...props} type="line" />;
}

export function AreaChart(props: LineChartProps) {
  return <Lines {...props} type="area" />;
}
