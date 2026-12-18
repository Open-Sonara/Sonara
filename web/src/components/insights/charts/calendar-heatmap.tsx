"use client";

/**
 * CalendarHeatmap: one square per day, weeks as columns. A year is one strip on a desk and is cut into shorter ones on a
 * phone, so a day never gets too small to see. Days before and after the recording are left out; days inside it that
 * weren't recorded are hatched.
 */
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { calendarBlocks, type ChartData, describeChart, fillTime, formatValue, heatTop, pointName, pointValue, textWidth, timeLabel, weekdayLabels, type WeekStart } from "@/lib/insights/chart";
import { AXIS_TEXT } from "./axes";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { type HeatCell, HeatCellMark, HeatLegend } from "./heatmap";
import { PatternDefs, usePatternId } from "./patterns";
import { type Mark, Plot, type PlotSize, usePlotSize } from "./plot";

export interface CalendarHeatmapProps extends ChartProps {
  weekStarts?: WeekStart;
  /** The whole span to show, also where the data starts later. Not past today: days to come would look like days that weren't recorded. */
  from?: string;
  to?: string;
  /** How many years are drawn at first, the latest ones. Default 3. */
  years?: number;
}

function layoutCalendar(data: ChartData, size: PlotSize, opts: { weekStarts: WeekStart; from?: string; to?: string; years: number | null }) {
  const text = AXIS_TEXT * size.scale;
  const filled = fillTime(data.series[0]?.points ?? [], "day");
  const days = new Map(filled.map(({ point }) => [point.key, point]));
  const first = opts.from ?? filled[0]?.point.key;
  const last = opts.to ?? filled[filled.length - 1]?.point.key;
  const names = weekdayLabels(opts.weekStarts);
  const left = Math.max(...names.map((n) => textWidth(n, text))) + 8;
  const room = Math.max(40, size.width - left);
  const weeks = Math.max(8, Math.floor(room / 11.5));
  let blocks = first && last ? calendarBlocks(first, last, opts.weekStarts, weeks) : [];
  const all = new Set(blocks.map((b) => b.key.slice(0, 4)));
  const several = first && last ? +last.slice(0, 4) - +first.slice(0, 4) + 1 : 0;
  const hidden = opts.years !== null && blocks.length > 0 && all.size > opts.years && several > 2 ? all.size - opts.years : 0;
  if (hidden > 0) {
    const from = [...all].sort()[hidden];
    blocks = blocks.filter((b) => b.key.slice(0, 4) >= from);
  }
  const longest = Math.max(1, ...blocks.map((b) => b.weeks));
  const pitch = Math.min(18 * Math.max(1, size.scale), room / longest);
  const gap = pitch < 14 ? 1.5 : 2;
  const max = heatTop([...days.values()].map((p) => p.value), data.unit);
  const cells: HeatCell[] = [];
  const marks: Mark[] = [];
  const labels: { x: number; y: number; text: string; strong?: boolean; end?: boolean }[] = [];
  let y = 0;
  let column = 0;
  for (const b of blocks) {
    const titled = Boolean(b.label) && (blocks.length > 1 || several > 1);
    if (titled) {
      labels.push({ x: 0, y: y + text, text: b.label, strong: true });
      y += text + 6;
    }
    let free = -Infinity;
    for (const m of b.months) {
      const x = left + m.week * pitch;
      if (x >= free && x + textWidth(m.label, text) <= size.width + 2) {
        labels.push({ x, y: y + text, text: m.label });
        free = x + textWidth(m.label, text) + 8;
      }
    }
    y += text + 6;
    names.forEach((n, i) => {
      if (pitch >= text + 2 || i % 2 === 0) labels.push({ x: 0, y: y + pitch * (i + 0.5) + text * 0.35, text: n });
    });
    for (const c of b.cells) {
      const p = days.get(c.day) ?? { key: c.day, label: timeLabel(c.day), longLabel: timeLabel(c.day, true), value: null, missing: data.missingLabel };
      const cell = { x: left + c.week * pitch + gap / 2, y: y + c.row * pitch + gap / 2, w: pitch - gap, h: pitch - gap, value: p.value, estimated: Boolean(p.estimated) };
      cells.push(cell);
      // The arrow keys go on from one strip to the next: columns are weeks since the first one.
      marks.push({
        row: c.row,
        col: column + c.week,
        box: cell,
        tip: { title: timeLabel(c.day, true), rows: [{ label: p.value === null ? undefined : data.valueLabel, value: pointValue(p, data.unit) }, ...(p.previous !== undefined ? [{ label: data.previousLabel ?? "Earlier period", value: formatValue(p.previous, data.unit) }] : [])], notes: p.note ? [p.note] : [] },
        choose: p.value === null ? undefined : { series: data.series[0], point: p, label: pointName({ ...p, longLabel: timeLabel(c.day, true) }), drill: p.drill ?? null },
      });
    }
    column += b.weeks;
    y += pitch * 7 + 10;
  }
  const note = hidden > 0 ? `${hidden} earlier ${hidden === 1 ? "year isn’t" : "years aren’t"} drawn` : null;
  return { cells, marks, labels, max, height: Math.max(40, y - 8), hidden, note };
}

export function CalendarHeatmap({ data: given, weekStarts = "monday", from, to, years = 3, height = 160, onSelect, ...frame }: CalendarHeatmapProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const [everything, setEverything] = useState(false);
  const pattern = usePatternId();
  const layout = useMemo(() => layoutCalendar(data, size, { weekStarts, from, to, years: everything ? null : years }), [data, size, weekStarts, from, to, years, everything]);
  const text = AXIS_TEXT * size.scale;
  return (
    <ChartFrame {...frame} type="calendar" data={data} height={height} grows summary={describeChart("calendar", data, [layout.note])} notes={[layout.note]}>
      {(ids) => (
        <>
          <Plot frame={ref} size={{ ...size, height: layout.height }} marks={layout.marks} title={frame.title} describedBy={ids.summary} start={layout.cells.findLastIndex((c) => c.value !== null)} onSelect={onSelect} fixedHeight={layout.height}>
            {(active) => (
              <>
                <PatternDefs id={pattern} />
                {layout.labels.map((l, i) => (
                  <text key={i} x={l.x} y={l.y} fontSize={text} fontWeight={l.strong ? 600 : undefined} fill={l.strong ? "var(--ins-ink)" : "var(--ins-ink-quiet)"}>
                    {l.text}
                  </text>
                ))}
                {layout.cells.map((c, i) => (
                  <HeatCellMark key={i} cell={c} max={layout.max} pattern={pattern} active={active === i} />
                ))}
              </>
            )}
          </Plot>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <HeatLegend max={layout.max} unit={data.unit} missing={layout.cells.some((c) => c.value === null)} estimated={layout.cells.some((c) => c.estimated && c.value !== null)} pattern={pattern} label={data.missingLabel} />
            {(layout.hidden > 0 || everything) && (
              <Button variant="outline" size="xs" className="ins-screen" onClick={() => setEverything(!everything)}>
                {everything ? "Show fewer years" : `Show ${layout.hidden} earlier ${layout.hidden === 1 ? "year" : "years"}`}
              </Button>
            )}
          </div>
        </>
      )}
    </ChartFrame>
  );
}
