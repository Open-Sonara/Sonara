"use client";

/** Treemap: many parts of one whole, when there are too many for a donut. Areas are amounts; the biggest are named. */
import { useMemo } from "react";
import { canAdd, type ChartData, describeChart, formatValue, markAt, pointName, pointValue, shortValue, textWidth, topPoints, treemapLayout, wrapText } from "@/lib/insights/chart";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { PatternDefs, usePatternId } from "./patterns";
import { type Mark, Plot, type PlotSize, usePlotSize } from "./plot";

export interface TreemapProps extends ChartProps {
  /** Tiles before the rest becomes "Other". Default 24. */
  limit?: number;
}

function layoutTreemap(data: ChartData, size: PlotSize, limit: number) {
  const { points, left } = topPoints(data.series[0]?.points ?? [], limit, canAdd(data));
  const total = Math.max(data.total ?? 0, points.reduce((s, p) => s + Math.max(0, p.value ?? 0), 0));
  const tiles = treemapLayout(points.map((p) => p.value), size.width, size.height);
  const marks: Mark[] = tiles.map((t, i) => {
    const p = points[t.index];
    return {
      row: 0,
      col: i,
      box: { x: t.x + 1, y: t.y + 1, w: Math.max(0.5, t.w - 2), h: Math.max(0.5, t.h - 2) },
      tip: { title: pointName(p), rows: [{ label: data.valueLabel, value: pointValue(p, data.unit) }, { label: "Share", value: formatValue(total > 0 ? p.value! / total : 0, "share") }], notes: p.note ? [p.note] : [] },
      choose: p.grouped ? undefined : { series: data.series[0], point: p, label: pointName(p), drill: p.drill ?? null },
    };
  });
  const without = points.filter((p) => p.value === null || p.value <= 0).length;
  return { points, tiles, marks, notes: [left > 0 ? `Other is ${left.toLocaleString("en-US")} smaller parts; the table has each of them` : null, without > 0 ? `${without.toLocaleString("en-US")} without an amount aren’t drawn` : null] };
}

export function Treemap({ data: given, limit = 24, height = 280, onSelect, ...frame }: TreemapProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(height);
  const pattern = usePatternId();
  const layout = useMemo(() => layoutTreemap(data, size, limit), [data, size, limit]);
  const name = 12 * size.scale;
  const small = 11 * size.scale;
  return (
    <ChartFrame {...frame} type="treemap" data={data} height={height} summary={describeChart("treemap", data, layout.notes)} notes={layout.notes}>
      {(ids) => (
        <Plot frame={ref} size={size} marks={layout.marks} title={frame.title} describedBy={ids.summary} onSelect={onSelect} hit={(x, y) => markAt(layout.marks, x, y, { reach: 4 })}>
          {(active) => (
            <>
              <PatternDefs id={pattern} />
              {layout.marks.map(({ box }, i) => {
                const p = layout.points[layout.tiles[i].index];
                const color = p.key === "other" ? "var(--ins-quiet)" : "var(--ins-one)";
                const room = box.w - 14;
                const value = shortValue(p.value, data.unit);
                // The name on two lines where the tile is high enough for both and the amount.
                const label = box.h >= name + 10 ? wrapText(p.label, room, name, box.h >= name * 2.2 + small + 14 ? 2 : 1) : [];
                const below = box.y + name + 4 + Math.max(0, label.length - 1) * name * 1.2;
                return (
                  <g key={p.key} data-testid="chart-tile">
                    <rect x={box.x + 0.5} y={box.y + 0.5} width={Math.max(0, box.w - 1)} height={Math.max(0, box.h - 1)} rx={Math.min(4, box.w / 4, box.h / 4)} fill={color} fillOpacity={active === i ? 0.42 : 0.2} stroke={active === i ? "var(--ins-ink)" : color} strokeWidth={active === i ? 1.5 : 1} />
                    {p.estimated && <rect x={box.x} y={box.y} width={box.w} height={box.h} fill={`url(#${pattern}-estimated)`} opacity={0.5} />}
                    {label.length > 0 && (
                      <text y={box.y + name + 4} fontSize={name} fontWeight={500} fill="var(--ins-ink)" className={p.estimated ? "ins-halo" : undefined}>
                        {label.map((line, k) => (
                          <tspan key={k} x={box.x + 7} dy={k ? "1.2em" : undefined}>
                            {line}
                          </tspan>
                        ))}
                      </text>
                    )}
                    {label.length > 0 && box.h >= name + small + 14 && textWidth(value, small) <= room && (
                      <text x={box.x + 7} y={below + small + 4} fontSize={small} fill="var(--ins-ink)" fillOpacity={0.82} className="tabular-nums">
                        {value}
                      </text>
                    )}
                  </g>
                );
              })}
            </>
          )}
        </Plot>
      )}
    </ChartFrame>
  );
}
