"use client";

/** Sparkline: the course of a number in the space of a word, beside the number itself. No axis, no pointer: the chart it stands for has them. */
import { useMemo } from "react";
import { type ChartPoint, counted, formatValue, named, pointName, thinLine, valueScale } from "@/lib/insights/chart";
import { cn } from "@/lib/utils";
import "./charts.css";

export interface SparklineProps {
  points: readonly ChartPoint[];
  unit: string;
  /** What runs here: "Listening time, last 12 weeks". Left out where the words beside it say it already (then it's decoration). */
  label?: string;
  width?: number;
  height?: number;
  className?: string;
}

export function Sparkline({ points, unit, label, width = 96, height = 28, className }: SparklineProps) {
  const { d, dots, end } = useMemo(() => {
    const scale = valueScale(points.map((p) => p.value), unit);
    const at = points.map((p, i) => (p.value === null ? null : { x: 3 + (points.length < 2 ? 0.5 : i / (points.length - 1)) * (width - 8), y: 4 + (height - 8) * (1 - scale.at(p.value)) }));
    const runs: { x: number; y: number }[][] = [];
    at.forEach((p, i) => {
      if (!p) return;
      if (i > 0 && at[i - 1]) runs[runs.length - 1].push(p);
      else runs.push([p]);
    });
    const path = runs.filter((r) => r.length > 1).map((r) => `M${thinLine(r, width).map((i) => `${r[i].x.toFixed(1)},${r[i].y.toFixed(1)}`).join("L")}`);
    return { d: path.join(""), dots: runs.filter((r) => r.length === 1).map((r) => r[0]), end: at.findLast((p) => p !== null) ?? null };
  }, [points, unit, width, height]);
  const known = points.filter((p) => p.value !== null);
  const last = known.length ? named({ axis: "time", series: [{ key: "", label: "", points: known.slice(-1) }] }).series[0].points[0] : undefined;
  const high = known.reduce((a, b) => Math.max(a, b.value!), -Infinity);
  const text = !label ? undefined : `${label}: ${last ? `${counted(known.length, "value")}, last ${pointName(last)} ${formatValue(last.value, unit)}, highest ${formatValue(high, unit)}` : "nothing recorded"}`;
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} className={cn("ins-chart shrink-0", className)} role={text ? "img" : undefined} aria-label={text} aria-hidden={text ? undefined : true} focusable="false" data-testid="sparkline">
      <path d={d} fill="none" stroke="var(--ins-one)" strokeWidth={1.75} strokeLinejoin="round" strokeLinecap="round" />
      {dots.map((p, i) => (
        <circle key={i} cx={p.x} cy={p.y} r={1.75} fill="var(--ins-one)" />
      ))}
      {end && <circle cx={end.x} cy={end.y} r={3} fill="var(--ins-one)" stroke="var(--ins-paper)" strokeWidth={1.5} />}
    </svg>
  );
}
