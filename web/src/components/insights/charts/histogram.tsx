"use client";

/** Histogram: how many fall into each range of a number (tempo, energy, length). Bars touch, and the axis shows the edges. */
import { useMemo } from "react";
import { binPoints, type ChartData, type ChartPoint, describeChart, formatValue, histogramBins, marksUsed, NOT_RECORDED, pointName, pointValue, seriesColors, valueScale } from "@/lib/insights/chart";
import { type Area, AXIS_TEXT, barPath, PlaceLabels, tickRoom, ValueAxis } from "./axes";
import { ChartFrame, type ChartProps, type LegendEntry, NO_DATA } from "./chart-frame";
import { PatternDefs, usePatternId } from "./patterns";
import { type Mark, Plot, type PlotSize, usePlotSize } from "./plot";

export interface HistogramProps extends ChartProps {
  /** The unit of the ranges ("bpm"); `data.unit` is what is counted. */
  rangeUnit?: string;
}

/** Histogram data from raw numbers: about twelve ranges with round edges, or ranges of `width`. */
export function histogramData(values: readonly (number | null | undefined)[], opts: { rangeUnit: string; rangeLabel: string; unit: string; valueLabel: string; width?: number; count?: number }): ChartData {
  const unknown = values.filter((v) => v === null || v === undefined || !Number.isFinite(v)).length;
  return {
    axis: "ordinal",
    unit: opts.unit,
    valueLabel: opts.valueLabel,
    pointLabel: opts.rangeLabel,
    series: [{ key: "all", label: opts.valueLabel, points: binPoints(histogramBins(values, opts), opts.rangeUnit) }],
    notes: unknown > 0 ? [`${opts.rangeLabel} is known for ${(values.length - unknown).toLocaleString("en-US")} of ${values.length.toLocaleString("en-US")}`] : [],
  };
}

/** More ranges than fit are joined, two or more at a time. */
function joinBins(points: readonly ChartPoint[], most: number): { points: ChartPoint[]; note: string | null } {
  if (points.length <= most) return { points: [...points], note: null };
  const size = Math.ceil(points.length / most);
  const out: ChartPoint[] = [];
  for (let i = 0; i < points.length; i += size) {
    const group = points.slice(i, i + size);
    const known = group.filter((p) => p.value !== null);
    const last = group[group.length - 1];
    out.push({ ...group[0], longLabel: group.length > 1 ? `${pointName(group[0])} to ${pointName(last)}` : pointName(group[0]), to: last.to, value: known.length ? known.reduce((s, p) => s + p.value!, 0) : null, grouped: group.length > 1 ? group.length : undefined });
  }
  return { points: out, note: `${size} ranges per bar; the table has every one` };
}

function layoutHistogram(data: ChartData, size: PlotSize, rangeUnit: string | undefined) {
  const text = AXIS_TEXT * size.scale;
  const { points, note } = joinBins(data.series[0]?.points ?? [], Math.max(6, Math.floor((size.width - 48) / 7)));
  const scale = valueScale(points.map((p) => p.value), data.unit, { count: Math.max(2, Math.min(5, Math.round(size.height / 52))) });
  const left = tickRoom(scale.ticks, text);
  const area: Area = { left, top: text * 0.6, width: Math.max(20, size.width - left - 8), height: Math.max(20, size.height - text * 1.6 - 10) };
  const step = points.length ? area.width / points.length : area.width;
  const y = (v: number) => area.top + area.height * (1 - scale.at(v));
  const edges = points.every((p) => p.from !== undefined);
  // Numbers belong to the edges between the bars; ranges with names of their own sit under them.
  const labels = edges && rangeUnit ? [...points.map((p, i) => ({ x: area.left + step * i, text: formatValue(p.from, rangeUnit, { noun: false }) })), ...(points.length ? [{ x: area.left + area.width, text: formatValue(points[points.length - 1].to ?? null, rangeUnit, { noun: false }) }] : [])] : points.map((p, i) => ({ x: area.left + step * (i + 0.5), text: p.label }));
  const marks: Mark[] = points.map((p, i) => {
    const h = p.value === null ? area.height : Math.max(p.value > 0 ? 1.5 : 2, y(0) - y(p.value));
    return {
      row: 0,
      col: i,
      box: { x: area.left + step * i + 1, y: p.value === null ? area.top : y(0) - h, w: Math.max(0.5, step - 2), h },
      tip: { title: pointName(p), rows: [{ label: p.value === null ? undefined : data.valueLabel, value: pointValue(p, data.unit) }], notes: p.note ? [p.note] : [] },
      choose: p.value === null || p.grouped ? undefined : { series: data.series[0], point: p, label: pointName(p), drill: p.drill ?? null },
    };
  });
  return { points, scale, area, labels, marks, note };
}

export function Histogram({ data: given, rangeUnit, height = 200, onSelect, ...frame }: HistogramProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const pattern = usePatternId();
  const layout = useMemo(() => layoutHistogram(data, size, rangeUnit), [data, size, rangeUnit]);
  const color = seriesColors(data.series.slice(0, 1))[0];
  const text = AXIS_TEXT * size.scale;
  const used = marksUsed(data);
  const legend: LegendEntry[] = [...(used.estimated ? [{ label: "Estimated", kind: "estimated" as const, color }] : []), ...(used.missing ? [{ label: data.missingLabel ?? NOT_RECORDED, kind: "missing" as const }] : [])];
  return (
    <ChartFrame {...frame} type="histogram" data={data} height={height} summary={describeChart("histogram", data, [layout.note])} notes={[layout.note]} legend={legend}>
      {(ids) => (
        <Plot frame={ref} size={size} marks={layout.marks} title={frame.title} describedBy={ids.summary} along="x" onSelect={onSelect}>
          {(active) => (
            <>
              <PatternDefs id={pattern} />
              <ValueAxis scale={layout.scale} area={layout.area} size={text} />
              {layout.marks.map((m, i) => {
                const p = layout.points[i];
                if (p.value === null) return <rect key={i} x={m.box.x} y={m.box.y} width={m.box.w} height={m.box.h} fill={`url(#${pattern}-missing)`} />;
                if (p.value === 0) return <path key={i} d={`M${m.box.x},${m.box.y + m.box.h}h${m.box.w}`} stroke={color} strokeWidth={2} />;
                const d = barPath(m.box.x, m.box.y, m.box.w, m.box.h, "top", 3);
                return (
                  <g key={i} opacity={active !== null && active !== i ? 0.55 : 1} data-testid="chart-bar">
                    <path d={d} fill={color} />
                    {p.estimated && <path d={d} fill={`url(#${pattern}-estimated)`} stroke={color} />}
                  </g>
                );
              })}
              <PlaceLabels labels={layout.labels} y={size.height - 3} size={text} min={0} max={size.width} />
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}
