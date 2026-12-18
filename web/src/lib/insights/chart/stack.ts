/** Stacking: each series starts where the one before ended; values below zero stack downwards from the baseline. */
import type { ChartSeries } from "./types";

export interface StackSegment {
  series: number;
  index: number;
  from: number;
  to: number;
  value: number;
  estimated: boolean;
}

export interface StackColumn {
  segments: StackSegment[];
  /** The sum of what's known; null when nothing is. */
  total: number | null;
  /** Labels of series without a value here. */
  missing: string[];
  high: number;
  low: number;
}

/** One column per place in the series (all series list the same places in the same order). */
export function stackSeries(series: readonly ChartSeries[]): StackColumn[] {
  const count = series.reduce((n, s) => Math.max(n, s.points.length), 0);
  return Array.from({ length: count }, (_, index) => {
    const column: StackColumn = { segments: [], total: null, missing: [], high: 0, low: 0 };
    series.forEach((s, i) => {
      const point = s.points[index];
      if (!point || point.value === null) {
        column.missing.push(s.label);
        return;
      }
      const value = point.value;
      column.total = (column.total ?? 0) + value;
      const from = value < 0 ? column.low : column.high;
      const to = from + value;
      if (value < 0) column.low = to;
      else column.high = to;
      if (value !== 0) column.segments.push({ series: i, index, from, to, value, estimated: Boolean(point.estimated) });
    });
    return column;
  });
}
