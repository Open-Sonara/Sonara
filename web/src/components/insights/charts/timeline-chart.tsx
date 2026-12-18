"use client";

/**
 * TimelineChart: when things happened or how long they lasted: first and last listens, eras, imports. Bars for spans,
 * diamonds for single days, each with its name beside it; rows are shared wherever names and bars don't touch.
 */
import { useMemo } from "react";
import { addSteps, type ChartData, type ChartPoint, describeChart, fitText, parseTimeKey, pointName, pointValue, textWidth, type TimeBucket, timeLabel, timeTicks } from "@/lib/insights/chart";
import { AXIS_TEXT, PlaceLabels } from "./axes";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { PatternDefs, usePatternId } from "./patterns";
import { type Mark, Plot, type PlotSize, usePlotSize } from "./plot";

export interface TimelineChartProps extends ChartProps {
  /** Entries drawn, the longest and latest first; the table has all. Default 40. */
  limit?: number;
}

interface Entry {
  p: ChartPoint;
  from: number;
  to: number;
  span: boolean;
}

const DAY = 86_400_000;

function entriesOf(points: readonly ChartPoint[]): Entry[] {
  return points.flatMap((p) => {
    const a = p.start ? parseTimeKey(p.start) : null;
    if (!a) return [];
    const b = p.end ? parseTimeKey(p.end) : null;
    // "2026-03" as an end means the whole of March.
    const to = b ? addSteps(b.t, b.bucket, 1) - 1 : a.t;
    return [{ p, from: a.t, to: Math.max(a.t, to), span: Boolean(b) && to - a.t > DAY }];
  });
}

function layoutTimeline(data: ChartData, size: PlotSize, limit: number) {
  const text = 12 * size.scale;
  const all = data.series.flatMap((s) => entriesOf(s.points).map((e) => ({ ...e, s })));
  const without = data.series.reduce((n, s) => n + s.points.length, 0) - all.length;
  const kept = all.length > limit ? [...all].sort((a, b) => b.to - b.from - (a.to - a.from) || b.from - a.from).slice(0, limit) : [...all];
  kept.sort((a, b) => a.from - b.from || b.to - a.to);
  let t0 = kept.length ? Math.min(...kept.map((e) => e.from)) : 0;
  let t1 = kept.length ? Math.max(...kept.map((e) => e.to)) : DAY;
  const pad = Math.max(DAY, (t1 - t0) * 0.02);
  t0 -= pad;
  t1 += pad;
  const top = 4;
  const x = (t: number) => ((t - t0) / (t1 - t0)) * size.width;
  const rowHeight = Math.round(text + 14);
  const ends: number[] = [];
  const marks: Mark[] = [];
  const drawn = kept.map((e, i) => {
    const x0 = x(e.from);
    const w = e.span ? Math.max(6, x(e.to) - x0) : 12;
    const start = e.span ? x0 : x0 - 6;
    const label = fitText(e.p.label, Math.min(180 * size.scale, size.width * 0.6), text);
    const wide = textWidth(label, text);
    // Inside a long bar, else behind it, else in front of it.
    const inside = e.span && wide + 14 <= w;
    const behind = start + w + 6 + wide <= size.width;
    const labelX = inside ? start + 7 : behind ? start + w + 6 : Math.max(0, start - 6 - wide);
    const left = Math.min(start, labelX);
    let row = ends.findIndex((end) => end + 10 <= left);
    if (row < 0) row = ends.push(-Infinity) - 1;
    ends[row] = Math.max(start + w, labelX + wide);
    const y = top + row * rowHeight;
    const when = e.span ? `${timeLabel(e.p.start!, true)} – ${timeLabel(e.p.end!, true)}` : timeLabel(e.p.start!, true);
    marks.push({
      row: 0,
      col: i,
      box: { x: start, y: y + 2, w, h: rowHeight - 8 },
      tip: { title: pointName(e.p), rows: [{ value: when }, ...(e.p.value !== null ? [{ label: data.valueLabel, value: pointValue(e.p, data.unit) }] : [])], notes: e.p.note ? [e.p.note] : [] },
      choose: e.p.grouped ? undefined : { series: e.s, point: e.p, label: pointName(e.p), drill: e.p.drill ?? null },
    });
    return { key: `${e.s.key}:${e.p.key}:${i}`, span: e.span, start, w, y, label, labelX, inside, estimated: Boolean(e.p.estimated) };
  });
  const floor = top + Math.max(1, ends.length) * rowHeight;
  const days = (t1 - t0) / DAY;
  const bucket: TimeBucket = days > 3000 ? "year" : days > 120 ? "month" : "day";
  const ticks = timeTicks(t0, t1, bucket, Math.max(2, Math.floor(size.width / (70 * size.scale)))).map((t) => ({ x: x(t.t), text: t.label }));
  return {
    drawn,
    marks,
    ticks,
    floor,
    rowHeight,
    height: floor + AXIS_TEXT * size.scale + 12,
    notes: [all.length > kept.length ? `${kept.length} of ${all.length.toLocaleString("en-US")} are drawn, the longest first; the table has all of them` : null, without > 0 ? `${without.toLocaleString("en-US")} without a date ${without === 1 ? "isn’t" : "aren’t"} drawn` : null],
  };
}

export function TimelineChart({ data: given, limit = 40, height = 200, onSelect, ...frame }: TimelineChartProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const pattern = usePatternId();
  const layout = useMemo(() => layoutTimeline(data, size, limit), [data, size, limit]);
  return (
    <ChartFrame {...frame} type="timeline" data={data} height={height} grows summary={describeChart("timeline", data, layout.notes)} notes={layout.notes}>
      {(ids) => (
        <Plot frame={ref} size={{ ...size, height: layout.height }} marks={layout.marks} title={frame.title} describedBy={ids.summary} onSelect={onSelect} fixedHeight={layout.height}>
          {(active) => (
            <>
              <PatternDefs id={pattern} />
              {layout.ticks.map((t) => (
                <line key={t.x} x1={t.x} x2={t.x} y1={0} y2={layout.floor} stroke="var(--ins-grid)" />
              ))}
              <line x1={0} x2={size.width} y1={layout.floor + 0.5} y2={layout.floor + 0.5} stroke="var(--ins-base)" />
              {layout.drawn.map((d, i) => {
                const h = layout.rowHeight - 8;
                const middle = d.y + h / 2 + 2;
                return (
                  <g key={d.key} opacity={active !== null && active !== i ? 0.55 : 1} data-testid="chart-entry">
                    {d.span ? (
                      <>
                        <rect x={d.start + 0.5} y={d.y + 2.5} width={Math.max(1, d.w - 1)} height={h - 1} rx={4} fill="var(--ins-one)" fillOpacity={0.22} stroke="var(--ins-one)" />
                        {d.estimated && <rect x={d.start} y={d.y + 2} width={d.w} height={h} rx={4} fill={`url(#${pattern}-estimated)`} opacity={0.6} />}
                      </>
                    ) : (
                      <path d={`M${d.start + 6},${middle - 6}l6,6l-6,6l-6,-6Z`} fill={d.estimated ? "var(--ins-paper)" : "var(--ins-one)"} stroke={d.estimated ? "var(--ins-one)" : "var(--ins-paper)"} strokeWidth={1.5} />
                    )}
                    <text x={d.labelX} y={middle} dy="0.35em" fontSize={12 * size.scale} fill="var(--ins-ink)" className={d.inside && !d.estimated ? undefined : "ins-halo"}>
                      {d.label}
                    </text>
                  </g>
                );
              })}
              <PlaceLabels labels={layout.ticks} y={layout.height - 3} size={AXIS_TEXT * size.scale} min={0} max={size.width} />
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}
