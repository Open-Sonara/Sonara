"use client";

/**
 * BarChart: amounts side by side. Upright for steps in order (days, hours, weekdays), lying for names, which then have
 * room and their value at the tip. Up to four series next to each other; the earlier period is a quiet bar behind.
 * A bar that's estimated is striped, one that wasn't recorded is hatched from top to bottom, a zero is a line on the
 * baseline: three different things.
 */
import { useMemo } from "react";
import {
  bandScale,
  canAdd,
  changeOf,
  changeText,
  type ChartData,
  type ChartPoint,
  type ChartSeries,
  describeChart,
  fitText,
  formatValue,
  gather,
  parseTimeKey,
  pointName,
  pointValue,
  prepare,
  seriesColors,
  shortValue,
  textWidth,
  timeTicks,
  topPoints,
  unknownRuns,
  valueScale,
  type ValueScale,
  type WeekStart,
} from "@/lib/insights/chart";
import { type Area, AXIS_TEXT, barPath, PlaceLabels, tickRoom, UnknownBands, ValueAxis } from "./axes";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { legendEntries, slotOf } from "./line-chart";
import { PatternDefs, textureUrl, usePatternId } from "./patterns";
import { type Mark, Plot, type PlotSize, type TipRow, usePlotSize } from "./plot";

export interface BarChartProps extends ChartProps {
  /** Default: lying for names, upright for steps in order. */
  orientation?: "vertical" | "horizontal";
  /** Lying bars: how many to draw before the rest becomes "Other" or is left to the table. Default 15. */
  limit?: number;
  /** A fixed top of the axis (1 for shares). */
  max?: number;
  weekStarts?: WeekStart;
}

export interface Bar {
  key: string;
  /** null: not recorded while other series were, hatched by itself. "": nothing to fill. */
  path: string | null;
  missing: boolean;
  box: { x: number; y: number; w: number; h: number };
  color: string;
  slot: number | null;
  estimated: boolean;
  zero: boolean;
  previous: { x: number; y: number; w: number; h: number; edge: string } | null;
  mark: number;
}

function barTip(data: ChartData, series: readonly ChartSeries[], row: number, index: number, colors: readonly string[]): Mark["tip"] {
  const p = series[row].points[index];
  const several = series.length > 1;
  const rows: TipRow[] = several
    ? series.map((s, i) => ({ label: s.label, value: pointValue(s.points[index], data.unit), swatch: { kind: "bar" as const, color: colors[i], slot: slotOf(s, i, series.length) }, strong: i === row }))
    : [{ label: p.value === null ? undefined : data.valueLabel, value: pointValue(p, data.unit), strong: true }];
  if (p.previous !== undefined) rows.push({ label: several ? `${series[row].label}, ${data.previousLabel ?? "earlier period"}` : (data.previousLabel ?? "Earlier period"), value: formatValue(p.previous, data.unit), swatch: { kind: "previous-bar" } });
  const change = changeOf(p.value, p.previous);
  return { title: pointName(p), rows, notes: [...(change.direction === "unknown" ? [] : [changeText(change, data.unit, data.percentages)]), ...(p.note ? [p.note] : [])] };
}

const chosen = (data: ChartData, s: ChartSeries, p: ChartPoint): Mark["choose"] =>
  p.value === null || p.grouped ? undefined : { series: s, point: p, label: data.series.length > 1 ? `${s.label}, ${pointName(p)}` : pointName(p), drill: p.drill ?? null };

interface Upright {
  area: Area;
  scale: ValueScale;
  bars: Bar[];
  /** Where no series has a value: hatched as one stretch. */
  bands: { from: number; to: number }[];
  labels: { x: number; text: string }[];
  caps: { x: number; y: number; text: string }[];
  marks: Mark[];
  columns: { x: number; w: number }[];
}

function layoutUpright(data: ChartData, size: PlotSize, opts: { max?: number; weekStarts?: WeekStart }): Upright & { note: string | null } {
  const text = AXIS_TEXT * size.scale;
  const { data: shown, note } = gather(data, Math.max(8, Math.floor((size.width - 48) / (data.series.length * 3 + 2))), { weekStarts: opts.weekStarts });
  const { series } = shown;
  const n = series[0]?.points.length ?? 0;
  const colors = seriesColors(data.series);
  const scale = valueScale(series.flatMap((s) => s.points.flatMap((p) => [p.value, p.previous])), data.unit, { count: Math.max(2, Math.min(5, Math.round(size.height / 52))), max: opts.max });
  const left = tickRoom(scale.ticks, text);
  const top = text + 2;
  const area: Area = { left, top, width: Math.max(20, size.width - left - 2), height: Math.max(20, size.height - top - text - 10) };
  const k = Math.max(1, series.length);
  // Bars of one place stand close together, places clearly apart.
  const band = bandScale(n, area.width, { cap: 24 * k + 2 * (k - 1), gap: k > 1 ? Math.max(5, (area.width / Math.max(1, n)) * 0.22) : 2 });
  const barWidth = Math.max(0.75, (band.width - 2 * (k - 1)) / k);
  const y = (v: number) => area.top + area.height * (1 - scale.at(v));
  const zero = y(0);
  const bars: Bar[] = [];
  const marks: Mark[] = [];
  const unknown = Array.from({ length: n }, (_, i) => series.every((s) => s.points[i].value === null));
  const bands = unknownRuns(unknown).map(([a, b]) => ({ from: area.left + band.step * a, to: area.left + band.step * (b + 1) }));
  const compared = series.some((s) => s.points.some((p) => typeof p.previous === "number"));
  for (let i = 0; i < n; i++) {
    const from = area.left + band.center(i) - band.width / 2;
    series.forEach((s, row) => {
      const p = s.points[i];
      const slot = from + row * (barWidth + 2);
      // With an earlier period behind it, the bar itself is slimmer.
      const inset = compared ? Math.min(4, barWidth * 0.2) : 0;
      const w = barWidth - inset * 2;
      const v = p.value;
      const height = v === null ? 0 : Math.max(v === 0 ? 0 : 1.5, Math.abs(y(v) - zero));
      const box = v === null ? { x: slot, y: area.top, w: barWidth, h: area.height } : { x: slot, y: v < 0 ? zero : zero - height, w: barWidth, h: Math.max(height, 2) };
      const prev = typeof p.previous === "number" ? { x: slot, w: barWidth, y: Math.min(zero, y(p.previous)), h: Math.abs(y(p.previous) - zero), edge: `M${slot},${y(p.previous)}h${barWidth}` } : null;
      bars.push({ key: `${s.key}:${p.key}`, path: v === null ? (unknown[i] ? "" : null) : v === 0 ? "" : barPath(slot + inset, v < 0 ? zero : zero - height, w, height, v < 0 ? "bottom" : "top"), box, color: colors[row], slot: slotOf(s, row, k), estimated: Boolean(p.estimated), missing: v === null, zero: v === 0, previous: prev, mark: marks.length });
      marks.push({ row, col: i, box: prev ? { ...box, y: Math.min(box.y, prev.y), h: Math.max(box.y + box.h, prev.y + prev.h) - Math.min(box.y, prev.y) } : box, tip: barTip(shown, series, row, i, colors), choose: chosen(data, s, p) });
    });
  }
  const labels = columnLabels(shown, area, band.step, band.center, text, size.scale, opts.weekStarts);
  // A number on every bar only where there are few of them, each with room for its own.
  const caps: Upright["caps"] = [];
  if (series.length === 1 && n <= 12 && !compared && series[0].points.every((p) => textWidth(shortValue(p.value, data.unit), text) <= band.step - 6)) {
    series[0].points.forEach((p, i) => {
      if (p.value) caps.push({ x: area.left + band.center(i), y: p.value < 0 ? y(p.value) + text + 1 : y(p.value) - 5, text: shortValue(p.value, data.unit) });
    });
  }
  return { area, scale, bars, bands, labels, caps, marks, columns: Array.from({ length: n }, (_, i) => ({ x: area.left + band.step * i, w: band.step })), note };
}

/** The start of every step, or null when the axis isn't time. */
export function stepTimes(data: ChartData): number[] | null {
  if (data.axis !== "time" || !data.bucket) return null;
  const at = (data.series[0]?.points ?? []).map((p) => parseTimeKey(p.key)?.t);
  return at.every((t): t is number => t !== undefined) ? at : null;
}

/** Labels under columns: calendar ticks for many steps, otherwise each column's own name as far as it fits. */
export function columnLabels(data: ChartData, area: Area, step: number, center: (i: number) => number, text: number, scale: number, weekStarts?: WeekStart): { x: number; text: string }[] {
  const points = data.series[0]?.points ?? [];
  const times = stepTimes(data);
  if (!times || points.length <= 12) return points.map((p, i) => ({ x: area.left + center(i), text: data.axis === "category" ? fitText(p.label, Math.max(step - 6, 48 * scale), text) : p.label }));
  const ticks = timeTicks(times[0], times[times.length - 1], data.bucket!, Math.max(2, Math.floor(area.width / (58 * scale))), { weekStarts });
  return ticks.map((t) => ({ x: area.left + center(Math.max(0, times.findLastIndex((at) => at <= t.t))), text: t.label }));
}

interface LyingRow {
  key: string;
  label: string;
  labelY: number;
  bars: (Bar & { text: string; textX: number; textY: number; end: "start" | "end" })[];
}

interface Lying {
  rows: LyingRow[];
  zeroX: number;
  /** The zero line: whole, or in pieces beside the bars where names stand above them. */
  base: { from: number; to: number }[];
  height: number;
  labelWidth: number;
  marks: Mark[];
}

function layoutLying(data: ChartData, size: PlotSize, opts: { max?: number }): Lying {
  const text = 12 * size.scale;
  const small = AXIS_TEXT * size.scale;
  const { series } = prepare(data);
  const colors = seriesColors(series);
  const n = series[0]?.points.length ?? 0;
  const values = series.flatMap((s) => s.points.flatMap((p) => [p.value, p.previous]));
  const longest = Math.max(0, ...(series[0]?.points ?? []).map((p) => textWidth(p.label, text)));
  // Names beside the bars where there's room, above them on a phone.
  const beside = size.width >= 420 * size.scale;
  const labelWidth = beside ? Math.min(longest + 10, size.width * 0.36) : 0;
  const texts = series.map((s) => s.points.map((p) => pointValue(p, data.unit)));
  const known = values.filter((v): v is number => typeof v === "number");
  const high = opts.max ?? Math.max(0, ...known);
  const low = Math.min(0, ...known);
  // The value stands at the bar's tip. With an earlier period behind the bars it has a column of its own on the right:
  // after the longer bar it would read as that bar's value.
  const compared = series.some((s) => s.points.some((p) => typeof p.previous === "number"));
  const roomFor = (negative: boolean) => {
    const widths = series.flatMap((s, row) => s.points.flatMap((p, i) => (compared || (p.value ?? 0) < 0 === negative ? [textWidth(texts[row][i], small)] : [])));
    return widths.length ? Math.max(...widths) + 10 : 0;
  };
  const leftRoom = compared ? 0 : roomFor(true);
  const rightRoom = compared ? roomFor(false) : Math.max(2, roomFor(false));
  const plot = Math.max(24, size.width - labelWidth - leftRoom - rightRoom);
  const span = high - low || 1;
  const x = (v: number) => labelWidth + leftRoom + ((v - low) / span) * plot;
  const k = Math.max(1, series.length);
  const barHeight = k > 1 ? 10 : 14;
  const barsHeight = k * barHeight + (k - 1) * 2;
  const rowHeight = Math.max(28, barsHeight + 12) + (beside ? 0 : text + 4);
  const marks: Mark[] = [];
  const zeroX = x(0);
  const rows = (series[0]?.points ?? []).map((place, i): LyingRow => {
    const top = i * rowHeight;
    const barsTop = beside ? top + (rowHeight - barsHeight) / 2 : top + text + 8;
    const bars = series.map((s, row) => {
      const p = s.points[i];
      const v = p.value;
      const y = barsTop + row * (barHeight + 2);
      const previous = typeof p.previous === "number" ? { x: Math.min(zeroX, x(p.previous)), y, w: Math.abs(x(p.previous) - zeroX), h: barHeight, edge: `M${x(p.previous)},${y}v${barHeight}` } : null;
      const inset = previous ? 2.5 : 0;
      const w = v === null ? 28 : Math.max(v === 0 ? 0 : 1.5, Math.abs(x(v) - zeroX));
      const box = { x: v !== null && v < 0 ? zeroX - w : zeroX, y, w: Math.max(w, 2), h: barHeight };
      const negative = v !== null && v < 0;
      const tip = negative ? box.x : box.x + w;
      const bar = {
        key: `${s.key}:${p.key}`,
        path: v === null ? null : v === 0 ? "" : barPath(box.x, y + inset, w, barHeight - inset * 2, negative ? "left" : "right"),
        box,
        color: colors[row],
        slot: slotOf(s, row, k),
        estimated: Boolean(p.estimated),
        missing: v === null,
        zero: v === 0,
        previous,
        mark: marks.length,
        text: texts[row][i],
        textX: compared ? size.width : negative ? tip - 6 : tip + 6,
        textY: y + barHeight / 2,
        end: compared || negative ? ("end" as const) : ("start" as const),
      };
      marks.push({ row: k > 1 ? row : 0, col: i, box: { x: Math.min(box.x, previous?.x ?? Infinity), y, w: Math.max(box.w, previous?.w ?? 0), h: barHeight }, tip: barTip(data, series, row, i, colors), choose: chosen(data, s, p) });
      return bar;
    });
    return { key: place.key, label: fitText(place.label, beside ? labelWidth - 10 : size.width, text), labelY: beside ? top + rowHeight / 2 : top + text, bars };
  });
  const height = Math.max(1, n) * rowHeight;
  const base = beside ? [{ from: 0, to: height }] : rows.map((_, i) => ({ from: i * rowHeight + text + 5, to: i * rowHeight + text + 11 + barsHeight }));
  return { rows, zeroX, base, height, labelWidth, marks };
}

/** One bar with everything it can say: its earlier self behind, its color or texture, stripes for an estimate. */
function BarMark({ bar, pattern, dim, upright }: { bar: Bar; pattern: string; dim: boolean; upright: boolean }) {
  const texture = textureUrl(pattern, bar.slot);
  return (
    <g opacity={dim ? 0.55 : 1} data-testid="chart-bar" data-missing={bar.missing || undefined} data-estimated={bar.estimated || undefined}>
      {bar.previous && (
        <g data-testid="chart-previous">
          <rect x={bar.previous.x} y={bar.previous.y} width={bar.previous.w} height={bar.previous.h} fill="var(--ins-quiet)" opacity={0.28} />
          <path d={bar.previous.edge} stroke="var(--ins-quiet)" strokeWidth={2} />
        </g>
      )}
      {bar.path === null && <rect x={bar.box.x} y={bar.box.y} width={bar.box.w} height={bar.box.h} fill={`url(#${pattern}-missing)`} />}
      {bar.path && (
        <>
          <path d={bar.path} fill={bar.color} />
          {texture && <path d={bar.path} fill={texture} className="ins-texture" />}
          {bar.estimated && (
            <>
              <path d={bar.path} fill={`url(#${pattern}-estimated)`} />
              <path d={bar.path} fill="none" stroke={bar.color} />
            </>
          )}
        </>
      )}
      {bar.zero && <path d={upright ? `M${bar.box.x},${bar.box.y}h${bar.box.w}` : `M${bar.box.x},${bar.box.y}v${bar.box.h}`} stroke={bar.color} strokeWidth={2} />}
    </g>
  );
}

function UprightBars({ data: given, max, weekStarts, height = 220, onSelect, ...frame }: BarChartProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const pattern = usePatternId();
  const layout = useMemo(() => layoutUpright(data, size, { max, weekStarts }), [data, size, max, weekStarts]);
  const text = AXIS_TEXT * size.scale;
  return (
    <ChartFrame {...frame} type="column" data={data} height={height} summary={describeChart("column", data, [layout.note])} notes={[layout.note]} legend={legendEntries(data, "bar")}>
      {(ids) => (
        <Plot frame={ref} size={size} marks={layout.marks} title={frame.title} describedBy={ids.summary} along="x" start={data.axis === "time" ? "last" : "first"} onSelect={onSelect}>
          {(active) => (
            <>
              <PatternDefs id={pattern} />
              <ValueAxis scale={layout.scale} area={layout.area} size={text} />
              <UnknownBands bands={layout.bands} area={layout.area} pattern={pattern} size={text} label={data.missingLabel} />
              {active !== null && <rect x={layout.columns[layout.marks[active].col].x} y={layout.area.top} width={layout.columns[layout.marks[active].col].w} height={layout.area.height} fill="var(--ins-track)" opacity={0.7} />}
              {layout.bars.map((b) => (
                <BarMark key={b.key} bar={b} pattern={pattern} upright dim={active !== null && layout.marks[active].col !== layout.marks[b.mark].col} />
              ))}
              {layout.caps.map((c, i) => (
                <text key={i} x={c.x} y={c.y} textAnchor="middle" fontSize={text} fill="var(--ins-ink)" className="tabular-nums">
                  {c.text}
                </text>
              ))}
              <PlaceLabels labels={layout.labels} y={size.height - 3} size={text} min={0} max={size.width} />
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}

function LyingBars({ data: given, limit = 15, max, height = 240, onSelect, ...frame }: BarChartProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const pattern = usePatternId();
  const { shown, note } = useMemo(() => {
    const single = data.series.length === 1;
    if (single && data.axis === "category") {
      const top = topPoints(data.series[0].points, limit, canAdd(data));
      const left = top.left > 0 ? (top.points.some((p) => p.grouped) ? `The ${limit} largest; ${top.left.toLocaleString("en-US")} more are together as Other, and one by one in the table` : `The ${limit} largest; the table has ${top.left.toLocaleString("en-US")} more`) : null;
      return { shown: { ...data, series: [{ ...data.series[0], points: top.points }] }, note: left };
    }
    const cut = gather(data, limit);
    return { shown: cut.data, note: cut.note };
  }, [data, limit]);
  const layout = useMemo(() => layoutLying(shown, size, { max }), [shown, size, max]);
  const text = AXIS_TEXT * size.scale;
  return (
    <ChartFrame {...frame} type="bar" data={data} height={height} grows summary={describeChart("bar", data, [note])} notes={[note]} legend={legendEntries(shown, "bar")}>
      {(ids) => (
        <Plot frame={ref} size={{ ...size, height: layout.height }} marks={layout.marks} title={frame.title} describedBy={ids.summary} onSelect={onSelect} fixedHeight={layout.height}>
          {(active) => (
            <>
              <PatternDefs id={pattern} />
              {layout.rows.map((row) => (
                <g key={row.key}>
                  <text x={0} y={row.labelY} dy={layout.labelWidth ? "0.35em" : "-0.1em"} fontSize={12 * size.scale} fill="var(--ins-ink)">
                    {row.label}
                  </text>
                  {row.bars.map((b) => (
                    <g key={b.key}>
                      <BarMark bar={b} pattern={pattern} upright={false} dim={active !== null && layout.marks[active].col !== layout.marks[b.mark].col} />
                      <text x={b.textX} y={b.textY} dy="0.35em" textAnchor={b.end} fontSize={text} fill="var(--ins-ink-quiet)" className="tabular-nums">
                        {b.text}
                      </text>
                    </g>
                  ))}
                </g>
              ))}
              {layout.base.map((b) => (
                <line key={b.from} x1={layout.zeroX} x2={layout.zeroX} y1={b.from} y2={b.to} stroke="var(--ins-base)" />
              ))}
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}

export function BarChart({ orientation, ...props }: BarChartProps) {
  const lying = orientation ? orientation === "horizontal" : (props.data?.axis ?? "category") === "category";
  return lying ? <LyingBars {...props} /> : <UprightBars {...props} />;
}
