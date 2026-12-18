"use client";

/**
 * Heatmap: an amount for every pair of two things (hour and weekday, day and month). The square grows with the amount as
 * well as getting stronger, so it reads without color; where cells are wide enough the number itself is printed. A
 * recorded zero is an empty cell, what wasn't recorded is hatched.
 */
import { useMemo } from "react";
import { type ChartData, describeChart, everyNth, fitText, formatValue, gather, heatColor, heatTop, levelOf, marksUsed, NOT_RECORDED, pointName, pointValue, prepare, shortValue, textWidth, type WeekStart } from "@/lib/insights/chart";
import { AXIS_TEXT } from "./axes";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { PatternDefs, Swatch, usePatternId } from "./patterns";
import { type Mark, Plot, type PlotSize, usePlotSize } from "./plot";

export interface HeatmapProps extends ChartProps {
  /** At most this many rows are drawn. Default 24. */
  limit?: number;
  weekStarts?: WeekStart;
}

export interface HeatCell {
  x: number;
  y: number;
  w: number;
  h: number;
  value: number | null;
  estimated: boolean;
}

/** One cell: its track, the square grown to the value's share of the largest, or hatching for "not recorded". */
export function HeatCellMark({ cell, max, pattern, printed, size, active }: { cell: HeatCell; max: number; pattern: string; printed?: string | null; size?: number; active?: boolean }) {
  const { x, y, w, h, value } = cell;
  const round = Math.min(3, w / 4);
  const level = levelOf(value ?? 0, max);
  const color = heatColor(level);
  if (value === null) {
    return (
      <g data-testid="chart-cell" data-missing>
        <rect x={x} y={y} width={w} height={h} rx={round} fill={`url(#${pattern}-missing)`} />
        {active && <rect x={x} y={y} width={w} height={h} rx={round} fill="none" stroke="var(--ins-ink)" strokeWidth={1.5} />}
      </g>
    );
  }
  // The area says how much: half the plays fill half the cell. With the number printed a tint is enough.
  const share = max > 0 ? Math.sqrt(Math.max(0, value) / max) : 0;
  const iw = printed ? w : Math.max(2.5, w * share);
  const ih = printed ? h : Math.max(2.5, h * share);
  return (
    <g data-testid="chart-cell" data-level={level}>
      <rect x={x} y={y} width={w} height={h} rx={round} fill="var(--ins-track)" className="ins-track" />
      {value > 0 && (
        <>
          <rect x={x + (w - iw) / 2} y={y + (h - ih) / 2} width={iw} height={ih} rx={Math.min(round, iw / 4)} fill={printed ? "var(--ins-one)" : color} opacity={printed ? 0.06 + 0.1 * level : 1} />
          {cell.estimated && <rect x={x + (w - iw) / 2} y={y + (h - ih) / 2} width={iw} height={ih} rx={Math.min(round, iw / 4)} fill={`url(#${pattern}-estimated)`} stroke={color} />}
        </>
      )}
      {printed && (
        <text x={x + w / 2} y={y + h / 2} dy="0.35em" textAnchor="middle" fontSize={size} fill="var(--ins-ink)" className={cell.estimated ? "ins-halo tabular-nums" : "tabular-nums"}>
          {printed}
        </text>
      )}
      {active && <rect x={x} y={y} width={w} height={h} rx={round} fill="none" stroke="var(--ins-ink)" strokeWidth={1.5} />}
    </g>
  );
}

/** What the sizes and steps mean, in numbers (`max` 0: no steps, the numbers are printed in the cells). */
export function HeatLegend({ max, unit, missing, estimated, pattern, label = NOT_RECORDED }: { max: number; unit: string; missing: boolean; estimated: boolean; pattern: string; label?: string }) {
  if (max <= 0 && !missing && !estimated) return null;
  return (
    <ul className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground" aria-label="Legend" data-testid="chart-legend">
      {max > 0 &&
        [1, 2, 3, 4].map((level) => (
          <li key={level} className="flex items-center gap-1.5">
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden focusable="false" className="shrink-0">
              <HeatCellMark cell={{ x: 0.5, y: 0.5, w: 13, h: 13, value: level, estimated: false }} max={4} pattern={pattern} />
            </svg>
            {level === 4 ? `up to ${formatValue(max, unit, { noun: false })}` : formatValue((max / 4) * level, unit, { noun: false })}
          </li>
        ))}
      {missing && (
        <li className="flex items-center gap-1.5">
          <Swatch kind="missing" /> {label}
        </li>
      )}
      {estimated && (
        <li className="flex items-center gap-1.5">
          <Swatch kind="estimated" color="var(--ins-one)" /> Estimated
        </li>
      )}
    </ul>
  );
}

function layoutHeat(data: ChartData, size: PlotSize, limit: number, weekStarts?: WeekStart) {
  const text = AXIS_TEXT * size.scale;
  const prepared = prepare(data);
  const rows = prepared.series.slice(0, limit);
  const rowRoom = Math.min(Math.max(0, ...rows.map((s) => textWidth(s.label, text))) + 8, size.width * 0.32);
  const room = size.width - rowRoom;
  const most = Math.max(1, Math.floor(room / 10));
  const gathered = gather({ ...data, series: rows }, most, { mark: "cell", weekStarts });
  const { series } = gathered.data;
  const n = series[0]?.points.length ?? 0;
  const step = n ? Math.min(room / n, 64 * size.scale) : room;
  const gap = step < 14 ? 1.5 : 2;
  const rowHeight = Math.round(Math.max(18, Math.min(30, step)) * Math.max(1, size.scale * 0.9));
  const top = text + 8;
  const max = heatTop(series.flatMap((s) => s.points.map((p) => p.value)), data.unit);
  const texts = series.map((s) => s.points.map((p) => shortValue(p.value, data.unit)));
  const printed = step >= 26 * size.scale && texts.flat().every((t) => textWidth(t, text) <= step - gap - 4);
  const cells: HeatCell[] = [];
  const marks: Mark[] = [];
  series.forEach((s, r) =>
    s.points.forEach((p, c) => {
      const cell = { x: rowRoom + c * step + gap / 2, y: top + r * rowHeight + gap / 2, w: step - gap, h: rowHeight - gap, value: p.value, estimated: Boolean(p.estimated) };
      cells.push(cell);
      marks.push({
        row: r,
        col: c,
        box: cell,
        tip: { title: `${s.label}, ${pointName(p)}`, rows: [{ label: p.value === null ? undefined : data.valueLabel, value: pointValue(p, data.unit) }], notes: p.note ? [p.note] : [] },
        choose: p.value === null || p.grouped ? undefined : { series: s, point: p, label: `${s.label}, ${pointName(p)}`, drill: p.drill ?? null },
      });
    }),
  );
  const spans = (series[0]?.points ?? []).map((p, i) => ({ at: rowRoom + step * (i + 0.5), width: textWidth(p.label, text) }));
  const shown = everyNth(spans, 8, 0, size.width + 2);
  return {
    cells,
    marks,
    max,
    texts: printed ? texts.flat() : null,
    labels: spans.flatMap((s, i) => (shown[i] ? [{ x: s.at, text: series[0].points[i].label }] : [])),
    rows: series.map((s, r) => ({ key: s.key, y: top + rowHeight * (r + 0.5), text: fitText(s.label, rowRoom - 6, text) })),
    height: top + rowHeight * Math.max(1, series.length),
    notes: [
      gathered.note,
      prepared.series.length > limit ? `The first ${limit} of ${prepared.series.length.toLocaleString("en-US")} rows; the table has all of them` : null,
    ],
  };
}

export function Heatmap({ data: given, limit = 24, weekStarts, height = 200, onSelect, ...frame }: HeatmapProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const pattern = usePatternId();
  const layout = useMemo(() => layoutHeat(data, size, limit, weekStarts), [data, size, limit, weekStarts]);
  const text = AXIS_TEXT * size.scale;
  const used = marksUsed({ series: prepare(data).series });
  return (
    <ChartFrame {...frame} type="heatmap" data={data} height={height} grows summary={describeChart("heatmap", data, layout.notes)} notes={layout.notes}>
      {(ids) => (
        <>
          <Plot frame={ref} size={{ ...size, height: layout.height }} marks={layout.marks} title={frame.title} describedBy={ids.summary} onSelect={onSelect} fixedHeight={layout.height}>
            {(active) => (
              <>
                <PatternDefs id={pattern} />
                {layout.labels.map((l) => (
                  <text key={l.x} x={l.x} y={text} textAnchor="middle" fontSize={text} fill="var(--ins-ink-quiet)">
                    {l.text}
                  </text>
                ))}
                {layout.rows.map((r) => (
                  <text key={r.key} x={0} y={r.y} dy="0.35em" fontSize={text} fill="var(--ins-ink-quiet)">
                    {r.text}
                  </text>
                ))}
                {layout.cells.map((c, i) => (
                  <HeatCellMark key={i} cell={c} max={layout.max} pattern={pattern} printed={layout.texts?.[i]} size={text} active={active === i} />
                ))}
              </>
            )}
          </Plot>
          <HeatLegend max={layout.texts ? 0 : layout.max} unit={data.unit} missing={used.missing} estimated={used.estimated} pattern={pattern} label={data.missingLabel} />
        </>
      )}
    </ChartFrame>
  );
}
