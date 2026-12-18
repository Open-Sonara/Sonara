"use client";

/**
 * Donut: how one whole splits into a few parts, at a glance. At most seven parts and "Other"; the list beside the ring
 * carries every name, amount and share, so nothing has to be read off an angle. To compare parts closely, use bars.
 */
import { useMemo } from "react";
import { arcPath, canAdd, type ChartData, describeChart, donutSlices, fitText, formatValue, pointName, pointValue, seriesColors, shortValue, sliceBox, SLOTS, topPoints } from "@/lib/insights/chart";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { PatternDefs, Swatch, textureUrl, usePatternId } from "./patterns";
import { type Mark, Plot, usePlotSize } from "./plot";

export interface DonutProps extends ChartProps {
  /** Words under the total in the middle. Default: `data.valueLabel`. */
  centerLabel?: string;
}

const RING = 184;

function layoutDonut(data: ChartData) {
  const { points, left } = topPoints(data.series[0]?.points ?? [], SLOTS, canAdd(data));
  const colors = seriesColors(points.map((p, i) => ({ key: p.key, slot: p.key === "other" ? undefined : points.slice(0, i).filter((q) => q.key !== "other").length + 1 })));
  const slices = donutSlices(points.map((p) => p.value), data.total);
  const sum = points.reduce((s, p) => s + Math.max(0, p.value ?? 0), 0);
  const total = Math.max(sum, data.total ?? 0);
  const outer = RING / 2 - 4;
  const inner = outer * 0.64;
  const c = RING / 2;
  const marks: Mark[] = slices.map((s, i) => {
    const p = points[s.index];
    return {
      row: 0,
      col: i,
      box: sliceBox(c, c, inner, outer, s.start, s.end),
      tip: { title: pointName(p), rows: [{ label: data.valueLabel, value: pointValue(p, data.unit) }, { label: "Share", value: formatValue(s.share, "share") }], notes: p.note ? [p.note] : [] },
      choose: p.grouped ? undefined : { series: data.series[0], point: p, label: pointName(p), drill: p.drill ?? null },
    };
  });
  return { points, colors, slices, total, outer, inner, c, marks, left };
}

/** The slice under a pointer, by angle and distance: boxes of slices overlap. */
export function sliceAt(slices: readonly { start: number; end: number }[], x: number, y: number, c: number, inner: number, outer: number): number | null {
  const r = Math.hypot(x - c, y - c);
  if (r < inner - 8 || r > outer + 12) return null;
  const turn = (Math.atan2(y - c, x - c) / (Math.PI * 2) + 1.25) % 1;
  const i = slices.findIndex((s) => turn >= s.start && turn < s.end);
  return i < 0 ? null : i;
}

export function Donut({ data: given, centerLabel, height = RING, onSelect, ...frame }: DonutProps) {
  const data = given ?? NO_DATA;
  const [ref, size] = usePlotSize(RING, RING);
  const pattern = usePatternId();
  const layout = useMemo(() => layoutDonut(data), [data]);
  const { points, slices, colors, c } = layout;
  const folded = layout.left > 0 && points.some((p) => p.grouped) ? `Other is ${layout.left.toLocaleString("en-US")} smaller parts; the table has each of them` : null;
  const center = shortValue(layout.total, data.unit);
  const slot = (i: number) => (points[i].key === "other" ? null : points.slice(0, i).filter((q) => q.key !== "other").length + 1);
  return (
    <ChartFrame {...frame} type="donut" data={data} height={height} grows summary={describeChart("donut", data, [folded])} notes={[folded]}>
      {(ids) => (
        <div className="flex flex-wrap items-center justify-center gap-x-6 gap-y-4">
          <Plot frame={ref} size={{ ...size, width: RING, height: RING }} marks={layout.marks} title={frame.title} describedBy={ids.summary} onSelect={onSelect} hit={(x, y) => sliceAt(slices, x, y, c, layout.inner, layout.outer)} className="rounded-full" fixedHeight={RING} fixedWidth={RING}>
            {(active) => (
              <>
                <PatternDefs id={pattern} />
                <circle cx={c} cy={c} r={(layout.inner + layout.outer) / 2} fill="none" stroke="var(--ins-track)" strokeWidth={layout.outer - layout.inner} />
                {slices.map((s, i) => {
                  const d = arcPath(c, c, layout.inner, layout.outer + (active === i ? 3 : 0), s.start, s.end, slices.length > 1 ? 2.5 : 0);
                  const texture = textureUrl(pattern, slot(s.index));
                  return (
                    <g key={points[s.index].key} opacity={active !== null && active !== i ? 0.6 : 1} data-testid="chart-slice">
                      <path d={d} fill={colors[s.index]} fillRule="evenodd" />
                      {texture && <path d={d} fill={texture} fillRule="evenodd" className="ins-texture" />}
                      {points[s.index].estimated && <path d={d} fill={`url(#${pattern}-estimated)`} stroke={colors[s.index]} fillRule="evenodd" />}
                    </g>
                  );
                })}
                <text x={c} y={c - 2} textAnchor="middle" fontSize={20} fontWeight={600} fill="var(--ins-ink)">
                  {fitText(center, layout.inner * 1.7, 20)}
                </text>
                <text x={c} y={c + 15} textAnchor="middle" fontSize={11} fill="var(--ins-ink-quiet)">
                  {fitText(centerLabel ?? data.valueLabel, layout.inner * 1.6, 11)}
                </text>
              </>
            )}
          </Plot>
          <ul className="grid min-w-0 flex-1 basis-52 gap-0.5 text-sm" data-testid="donut-parts" aria-label="Parts">
            {points.map((p, i) => (
              <li key={p.key} className="flex min-w-0 items-baseline gap-2">
                <span className="self-center">
                  <Swatch kind={p.value === null ? "missing" : p.estimated ? "estimated" : "bar"} color={colors[i]} slot={slot(i)} />
                </span>
                <span className="line-clamp-2 min-w-0 flex-1 break-words" title={pointName(p)}>
                  {p.longLabel ?? p.label}
                </span>
                <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{pointValue(p, data.unit)}</span>
                <span className="w-11 shrink-0 text-right font-medium tabular-nums">{p.value === null || layout.total <= 0 ? "—" : formatValue(p.value / layout.total, "share").replace("under ", "<")}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </ChartFrame>
  );
}
