"use client";

/**
 * RadarChart: the shape of a profile over three to twelve spokes on one scale, for at most three profiles. A spoke
 * without a value opens the shape instead of pulling it to the middle. For exact comparisons, bars are better.
 */
import { useMemo } from "react";
import { changeOf, changeText, type ChartData, CROSSING_SLOTS, describeChart, fitText, formatValue, gather, NOT_RECORDED, pointAt, pointName, pointValue, prepare, QUIET_COLOR, radarPath, radarPoints, seriesColors, shortValue, textWidth, unitOf, valueScale } from "@/lib/insights/chart";
import { AXIS_TEXT } from "./axes";
import { ChartFrame, type ChartProps, type LegendEntry, NO_DATA } from "./chart-frame";
import { SHAPES, shapePath } from "./patterns";
import { type Mark, Plot, type PlotSize, type TipRow, usePlotSize } from "./plot";

export interface RadarChartProps extends ChartProps {
  /** The value at the rim. Default: 100% for shares, 100 for scores, otherwise a round number above the largest. */
  max?: number;
}

const valueText = (value: number | null, unit: string) => (value === null ? NOT_RECORDED : shortValue(value, unit));

/** More names than this don't fit around a circle. */
const SPOKES = 12;

function layoutRadar(data: ChartData, size: PlotSize, fixed: number | undefined) {
  const text = AXIS_TEXT * size.scale;
  const { data: shown, note } = gather({ ...data, axis: "category", bucket: undefined }, SPOKES);
  const { places, series: all } = prepare(shown);
  const series = all.slice(0, 3);
  const unit = unitOf(data.unit);
  const rim = fixed ?? (unit === "share" ? 1 : unit === "score" || unit === "percent" ? 100 : undefined);
  const scale = valueScale(series.flatMap((s) => s.points.flatMap((p) => [p.value, p.previous])), data.unit, { max: rim });
  const single = series.length === 1;
  // Names go around the rim, so the circle leaves each the room it needs at its side; above and below they have all of it.
  const lines = single ? 2 : 1;
  const beside = places.map((p, i) => {
    const across = Math.abs(Math.cos((i / places.length) * Math.PI * 2 - Math.PI / 2));
    if (across < 0.2) return Infinity;
    const width = Math.max(textWidth(p.label, text), single ? textWidth(valueText(series[0].points[i].value, data.unit), text) : 0);
    return (size.width / 2 - Math.min(width, size.width * 0.3)) / across - 12;
  });
  const r = Math.max(30, Math.min(...beside, size.height / 2 - text * lines - 12));
  const cx = size.width / 2;
  const cy = size.height / 2;
  const labels = places.map((p, i) => {
    const angle = (i / places.length) * Math.PI * 2 - Math.PI / 2;
    const at = pointAt(cx, cy, r + 10, i / places.length);
    const across = Math.cos(angle);
    const down = Math.sin(angle);
    const anchor: "middle" | "start" | "end" = Math.abs(across) < 0.2 ? "middle" : across > 0 ? "start" : "end";
    const room = anchor === "middle" ? size.width * 0.5 : anchor === "start" ? size.width - at.x : at.x;
    const v = single ? series[0].points[i] : null;
    const y = at.y + (down < -0.8 ? -(lines - 1) * text : down > 0.8 ? text * 0.8 : text * 0.35 - ((lines - 1) * text) / 2);
    return { x: at.x, y, anchor, text: fitText(p.label, room, text), value: v ? valueText(v.value, data.unit) : null };
  });
  const shapes = series.map((s) => {
    const points = radarPoints(s.points.map((p) => p.value), cx, cy, r, scale.at);
    const before = s.points.some((p) => typeof p.previous === "number") ? radarPath(radarPoints(s.points.map((p) => p.previous ?? null), cx, cy, r, scale.at)) : null;
    return { series: s, points, path: radarPath(points), before };
  });
  const marks: Mark[] = shapes.flatMap((shape, row) =>
    shape.points.map((at, i) => {
      const p = shape.series.points[i];
      const spot = at ?? pointAt(cx, cy, r, i / places.length);
      const change = changeOf(p.value, p.previous);
      const rows: TipRow[] = series.map((s, k) => ({ label: single ? data.valueLabel : s.label, value: pointValue(s.points[i], data.unit), strong: k === row }));
      if (p.previous !== undefined) rows.push({ label: data.previousLabel ?? "Earlier period", value: formatValue(p.previous, data.unit) });
      return {
        row,
        col: i,
        box: { x: spot.x - 6, y: spot.y - 6, w: 12, h: 12 },
        tip: { title: places[i].longLabel, rows, notes: [...(change.direction === "unknown" ? [] : [changeText(change, data.unit, data.percentages)]), ...(p.note ? [p.note] : [])] },
        choose: p.value === null ? undefined : { series: shape.series, point: p, label: single ? pointName(p) : `${shape.series.label}, ${pointName(p)}`, drill: p.drill ?? null },
      };
    }),
  );
  const rings = [0.25, 0.5, 0.75, 1].map((f) => ({ r: r * f, label: f === 1 || f === 0.5 ? shortValue(scale.min + (scale.max - scale.min) * f, data.unit) : null }));
  return { places, shapes, marks, labels, rings, cx, cy, r, note };
}

export function RadarChart({ data: given, max, height = 280, onSelect, ...frame }: RadarChartProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const layout = useMemo(() => layoutRadar(data, size, max), [data, size, max]);
  const colors = seriesColors(data.series.slice(0, 3), CROSSING_SLOTS);
  const text = AXIS_TEXT * size.scale;
  const { cx, cy, r, places } = layout;
  const several = layout.shapes.length > 1;
  const before = layout.shapes.some((s) => s.before);
  const legend: LegendEntry[] = [
    ...(several || before ? layout.shapes.map((s, i) => ({ label: several ? s.series.label : data.valueLabel, kind: SHAPES[i], color: colors[i] })) : []),
    ...(before ? [{ label: data.previousLabel ?? "Earlier period", kind: "previous-line" as const }] : []),
  ];
  return (
    <ChartFrame {...frame} type="radar" data={data} height={height} summary={describeChart("radar", data, [layout.note])} notes={[layout.note]} legend={legend}>
      {(ids) => (
        <Plot frame={ref} size={size} marks={layout.marks} title={frame.title} describedBy={ids.summary} onSelect={onSelect}>
          {(active) => (
            <>
              {layout.rings.map((ring) => (
                <circle key={ring.r} cx={cx} cy={cy} r={ring.r} fill="none" stroke="var(--ins-grid)" />
              ))}
              {places.map((p, i) => {
                const end = pointAt(cx, cy, r, i / places.length);
                return <line key={p.key} x1={cx} y1={cy} x2={end.x} y2={end.y} stroke="var(--ins-grid)" />;
              })}
              {layout.shapes.map((s, i) => s.before && <path key={`${s.series.key}-before`} d={s.before.d} fill="none" stroke={several ? colors[i] : QUIET_COLOR} strokeWidth={several ? 1.25 : 1.75} strokeDasharray="6 4" data-testid="chart-previous" />)}
              {layout.shapes.map((s, i) => (
                <g key={s.series.key} data-testid="chart-shape">
                  <path d={s.path.d} fill={s.path.closed ? colors[i] : "none"} fillOpacity={several ? 0.08 : 0.16} stroke={colors[i]} strokeWidth={2} strokeLinejoin="round" data-slot-line={several ? CROSSING_SLOTS[i] : undefined} />
                  {s.points.map((at, k) => {
                    if (!at) return null;
                    const on = active !== null && layout.marks[active].row === i && layout.marks[active].col === k;
                    const hollow = s.series.points[k].estimated;
                    return <path key={k} d={shapePath(SHAPES[i], at.x, at.y, on ? 5.5 : 3.5)} fill={hollow ? "var(--ins-paper)" : colors[i]} stroke={hollow ? colors[i] : "var(--ins-paper)"} strokeWidth={1.5} />;
                  })}
                </g>
              ))}
              {layout.rings.map((ring) =>
                ring.label ? (
                  <text key={`t${ring.r}`} x={cx + 4} y={cy - ring.r} dy={ring.r === r ? "1.1em" : "0.35em"} fontSize={text * 0.92} fill="var(--ins-ink-quiet)" className="ins-halo tabular-nums">
                    {ring.label}
                  </text>
                ) : null,
              )}
              {layout.labels.map((l, i) => (
                <text key={places[i].key} x={l.x} y={l.y} textAnchor={l.anchor} fontSize={text} fill="var(--ins-ink)">
                  {l.text}
                  {l.value && (
                    <tspan x={l.x} dy="1.2em" fill="var(--ins-ink-quiet)" className="tabular-nums">
                      {l.value}
                    </tspan>
                  )}
                </text>
              ))}
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}
