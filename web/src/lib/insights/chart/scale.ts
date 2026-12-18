/** Value axes: clean ticks (1, 2 or 5 × 10ⁿ, whole for things that are counted), also below zero. */
import { axisScale } from "@/lib/stats/stats";
import type { ChartUnit } from "./types";
import { axisUnit, tickText } from "./units";

export interface Tick {
  value: number;
  label: string;
}

export interface ValueScale {
  min: number;
  max: number;
  ticks: Tick[];
  /** 0 at `min`, 1 at `max`. */
  at: (value: number) => number;
}

/** A clean step for about `count` intervals over `range` (the same steps as the older charts' `axisScale`). */
export function niceStep(range: number, count = 4): number {
  if (!Number.isFinite(range) || range <= 0) return 1;
  return axisScale((range * 4) / Math.max(1, count)).step;
}

/** Minutes and seconds are counted in quarters and halves, not in 25s and 50s. */
const SIXTIES = [5, 10, 15, 20, 30, 60];

const clean = (n: number) => Number(n.toPrecision(12));

/**
 * The scale for these values. Starts at zero unless `zero` is false (for tempos, loudness, years: levels whose
 * zero means nothing). `max` fixes the top (100%, a score of 100).
 */
export function valueScale(values: readonly (number | null | undefined)[], unit: ChartUnit, opts: { count?: number; zero?: boolean; max?: number } = {}): ValueScale {
  const known = values.filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  let low = known.length ? known.reduce((a, b) => Math.min(a, b)) : 0;
  let high = known.length ? known.reduce((a, b) => Math.max(a, b)) : 0;
  if (opts.zero !== false) {
    low = Math.min(0, low);
    high = Math.max(0, high);
  }
  if (opts.max !== undefined) high = Math.max(high, opts.max);
  const axis = axisUnit(unit, Math.max(Math.abs(low), Math.abs(high)));
  let a = low / axis.divisor;
  let b = high / axis.divisor;
  if (a === b) {
    // One value, or only zeros: some room around it, so it isn't drawn on the edge.
    if (b === 0) b = axis.whole ? 4 : 1;
    else if (opts.zero === false) {
      a -= Math.abs(a) * 0.1 || 1;
      b += Math.abs(b) * 0.1 || 1;
    }
  }
  const most = opts.count ?? 4;
  let step = niceStep(b - a, most);
  if (axis.sixties && step >= 5) step = SIXTIES.find((s) => (b - a) / s <= most) ?? step;
  if (axis.whole) step = Math.max(1, Math.round(step));
  const from = Math.floor(clean(a / step)) * step;
  const to = opts.max !== undefined && high === opts.max ? b : Math.ceil(clean(b / step)) * step;
  const marks: number[] = [];
  for (let i = 0; i <= 200; i++) {
    const v = clean(from + i * step);
    if (v > to + step * 1e-6) break;
    marks.push(v);
  }
  const largest = Math.max(Math.abs(from), Math.abs(to));
  const min = from * axis.divisor;
  const max = Math.max(to, from + step) * axis.divisor;
  const span = max - min;
  return {
    min,
    max,
    ticks: marks.map((v) => ({ value: v * axis.divisor, label: tickText(v, axis, largest) })),
    at: (value) => (value - min) / span,
  };
}

/** Equal bands over `size`, thin marks (at most `cap` wide) centered in them with at least `gap` between neighbors. */
export function bandScale(count: number, size: number, opts: { cap?: number; gap?: number } = {}): { step: number; width: number; center: (i: number) => number } {
  const step = count > 0 ? size / count : size;
  const gap = Math.min(opts.gap ?? 2, step / 3);
  return { step, width: Math.max(0.5, Math.min(opts.cap ?? 24, step - gap)), center: (i) => step * (i + 0.5) };
}

/** Close enough together that the highest value nearly always wears the last step. */
const QUARTERS = [1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 12.5];
const WHOLE_QUARTERS = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 12];
const SIXTIES_QUARTERS = [1, 2, 3, 4, 5, 8, 10, 15, 20, 30, 45, 60];

/**
 * The top of a heat scale: four times a round number, whole for things that are counted, so a legend can name the steps
 * exactly where `levelOf` cuts them. 0 when there's nothing above zero.
 */
export function heatTop(values: readonly (number | null)[], unit: ChartUnit): number {
  const high = values.reduce<number>((a, v) => Math.max(a, v ?? 0), 0);
  if (high <= 0) return 0;
  const axis = axisUnit(unit, high);
  const least = clean(high / axis.divisor / 4);
  const ten = 10 ** Math.floor(Math.log10(least));
  const steps = axis.sixties ? SIXTIES_QUARTERS : (axis.whole ? WHOLE_QUARTERS : QUARTERS).map((q) => clean(q * ten));
  const quarter = steps.find((q) => q >= least && (!axis.whole || Number.isInteger(q))) ?? (axis.whole ? 1 : least);
  return quarter * 4 * axis.divisor;
}

/** Which of five steps a value is on: 0 for nothing, then 1–4 (a quarter of `max` each). */
export function levelOf(value: number, max: number): 0 | 1 | 2 | 3 | 4 {
  if (value <= 0 || max <= 0) return 0;
  return Math.min(4, Math.max(1, Math.ceil((value / max) * 4 - 1e-9))) as 1 | 2 | 3 | 4;
}
