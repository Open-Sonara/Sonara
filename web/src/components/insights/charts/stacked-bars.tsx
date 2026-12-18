"use client";

/** StackedBars: how a total is made up, step by step: at most seven parts and "Other", each as its own block. */
import { useMemo } from "react";
import { bandScale, type ChartData, describeChart, formatValue, gather, NOT_RECORDED, pointName, pointValue, seriesColors, stackSeries, valueScale, type ValueScale, type WeekStart } from "@/lib/insights/chart";
import { type Area, AXIS_TEXT, barPath, PlaceLabels, tickRoom, UnknownBands, ValueAxis } from "./axes";
import { columnLabels } from "./bar-chart";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { legendEntries, slotOf } from "./line-chart";
import { PatternDefs, textureUrl, usePatternId } from "./patterns";
import { type Mark, Plot, type PlotSize, type TipRow, usePlotSize } from "./plot";

export interface StackedBarsProps extends ChartProps {
  /** Every column as 100%, to compare the mix rather than the amount. */
  share?: boolean;
  weekStarts?: WeekStart;
}

interface Block {
  path: string;
  color: string;
  slot: number | null;
  estimated: boolean;
  col: number;
  mark: number;
}

interface StackLayout {
  area: Area;
  scale: ValueScale;
  blocks: Block[];
  bands: { from: number; to: number }[];
  labels: { x: number; text: string }[];
  marks: Mark[];
  columns: { x: number; w: number }[];
  notes: (string | null)[];
}

function layoutStack(data: ChartData, size: PlotSize, share: boolean, weekStarts?: WeekStart): StackLayout {
  const text = AXIS_TEXT * size.scale;
  const { data: shown, note } = gather(data, Math.max(8, Math.floor((size.width - 48) / 5)), { weekStarts });
  const { series } = shown;
  const colors = seriesColors(data.series);
  const columns = stackSeries(series);
  const n = columns.length;
  const partOf = (v: number, i: number) => (share ? v / (columns[i].high - columns[i].low || 1) : v);
  const scale = share ? valueScale([0, 1], "share", { max: 1 }) : valueScale(columns.flatMap((c) => [c.high, c.low]), data.unit, { count: Math.max(2, Math.min(5, Math.round(size.height / 52))) });
  const left = tickRoom(scale.ticks, text);
  const top = text * 0.6;
  const area: Area = { left, top, width: Math.max(20, size.width - left - 2), height: Math.max(20, size.height - top - text - 10) };
  const band = bandScale(n, area.width);
  const y = (v: number) => area.top + area.height * (1 - scale.at(v));
  const blocks: Block[] = [];
  const marks: Mark[] = [];
  const bands: { from: number; to: number }[] = [];
  columns.forEach((column, i) => {
    const x = area.left + band.center(i) - band.width / 2;
    const name = pointName(series[0].points[i]);
    if (column.total === null) {
      const from = area.left + band.step * i;
      const last = bands[bands.length - 1];
      if (last && Math.abs(last.to - from) < 0.5) last.to = from + band.step;
      else bands.push({ from, to: from + band.step });
      marks.push({ row: 0, col: i, box: { x, y: area.top, w: band.width, h: area.height }, tip: { title: name, rows: [{ value: series[0].points[i].missing ?? data.missingLabel ?? NOT_RECORDED }] } });
      return;
    }
    const tips = (row: number): TipRow[] => [
      ...series.map((s, k) => ({
        label: s.label,
        value: `${pointValue(s.points[i], data.unit)}${share && s.points[i].value !== null && column.total ? ` (${formatValue(s.points[i].value! / column.total, "share")})` : ""}`,
        swatch: { kind: "bar" as const, color: colors[k], slot: slotOf(s, k, series.length) },
        strong: k === row,
      })),
      { label: "Together", value: formatValue(column.total, data.unit) },
    ];
    const topmost = column.segments.findLast((s) => s.value > 0);
    const lowest = column.segments.findLast((s) => s.value < 0);
    for (const s of column.segments) {
      const a = y(partOf(s.from, i));
      const b = y(partOf(s.to, i));
      // Two pixels of the card between blocks; a sliver stays visible.
      const gap = s === topmost || s === lowest ? 0 : 2;
      const height = Math.max(1, Math.abs(a - b) - gap);
      const boxY = s.value > 0 ? a - height : a;
      const box = { x, y: boxY, w: band.width, h: height };
      const p = series[s.series].points[i];
      const end = s === topmost ? barPath(x, boxY, band.width, height, "top") : s === lowest ? barPath(x, boxY, band.width, height, "bottom") : `M${x},${boxY}h${band.width}v${height}h${-band.width}Z`;
      blocks.push({ path: end, color: colors[s.series], slot: slotOf(series[s.series], s.series, series.length), estimated: s.estimated, col: i, mark: marks.length });
      marks.push({
        row: s.series,
        col: i,
        box,
        tip: { title: name, rows: tips(s.series), notes: p.note ? [p.note] : [] },
        choose: p.grouped ? undefined : { series: data.series[s.series], point: p, label: `${series[s.series].label}, ${name}`, drill: p.drill ?? null },
      });
    }
    if (column.segments.length === 0) marks.push({ row: 0, col: i, box: { x, y: y(0) - 2, w: band.width, h: 2 }, tip: { title: name, rows: [{ label: data.valueLabel, value: formatValue(0, data.unit) }] } });
  });
  return { area, scale, blocks, bands, labels: columnLabels(shown, area, band.step, band.center, text, size.scale, weekStarts), marks, columns: columns.map((_, i) => ({ x: area.left + band.step * i, w: band.step })), notes: [note] };
}

export function StackedBars({ data: given, share = false, weekStarts, height = 240, onSelect, ...frame }: StackedBarsProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const pattern = usePatternId();
  const layout = useMemo(() => layoutStack(data, size, share, weekStarts), [data, size, share, weekStarts]);
  const text = AXIS_TEXT * size.scale;
  return (
    <ChartFrame {...frame} type="stacked" data={data} height={height} summary={describeChart("stacked", data, layout.notes)} notes={layout.notes} legend={legendEntries(data, "bar", { previous: false })}>
      {(ids) => (
        <Plot frame={ref} size={size} marks={layout.marks} title={frame.title} describedBy={ids.summary} along="x" start={data.axis === "time" ? "last" : "first"} onSelect={onSelect}>
          {(active) => (
            <>
              <PatternDefs id={pattern} />
              <ValueAxis scale={layout.scale} area={layout.area} size={text} />
              <UnknownBands bands={layout.bands} area={layout.area} pattern={pattern} size={text} label={data.missingLabel} />
              {active !== null && <rect x={layout.columns[layout.marks[active].col].x} y={layout.area.top} width={layout.columns[layout.marks[active].col].w} height={layout.area.height} fill="var(--ins-track)" opacity={0.7} />}
              {layout.blocks.map((b) => (
                <g key={b.mark} opacity={active !== null && layout.marks[active].col !== b.col ? 0.55 : 1} data-testid="chart-block">
                  <path d={b.path} fill={b.color} />
                  {textureUrl(pattern, b.slot) && <path d={b.path} fill={textureUrl(pattern, b.slot)!} className="ins-texture" />}
                  {b.estimated && <path d={b.path} fill={`url(#${pattern}-estimated)`} stroke={b.color} />}
                </g>
              ))}
              <PlaceLabels labels={layout.labels} y={size.height - 3} size={text} min={0} max={size.width} />
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}
