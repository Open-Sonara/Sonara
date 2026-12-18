/** Histogram bins: equal ranges with round edges, also from raw values. */
import { niceStep } from "./scale";
import type { ChartPoint, ChartUnit } from "./types";
import { formatValue, unitOf } from "./units";

export interface Bin {
  from: number;
  to: number;
  count: number;
}

/** About `count` bins (or bins of `width`) over the values; the last one includes its end. Unknown values are left out. */
export function histogramBins(values: readonly (number | null | undefined)[], opts: { count?: number; width?: number } = {}): Bin[] {
  const known = values.filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  if (known.length === 0) return [];
  const low = known.reduce((a, b) => Math.min(a, b));
  const high = known.reduce((a, b) => Math.max(a, b));
  const width = opts.width && opts.width > 0 ? opts.width : high > low ? niceStep(high - low, opts.count ?? 12) : 1;
  const round = (n: number) => Number(n.toPrecision(12));
  const first = Math.floor(round(low / width));
  const size = Math.max(1, Math.floor(round(high / width)) - first + 1);
  // A value exactly on the last edge belongs to the bin below it rather than to one of its own.
  const onEdge = size > 1 && round(high / width) === first + size - 1;
  const count = Math.min(500, onEdge ? size - 1 : size);
  const bins: Bin[] = Array.from({ length: count }, (_, i) => ({ from: round((first + i) * width), to: round((first + i + 1) * width), count: 0 }));
  for (const v of known) bins[Math.min(count - 1, Math.max(0, Math.floor(round(v / width)) - first))].count += 1;
  return bins;
}

/** "120–130 BPM", "0–10%": the range once, with its unit at the end. */
export function rangeText(from: number, to: number, unit: ChartUnit): string {
  const u = unitOf(unit);
  if (u === "ms" || u === "seconds" || u === "bytes") return `${formatValue(from, unit)} – ${formatValue(to, unit)}`;
  const a = formatValue(from, unit);
  const b = formatValue(to, unit);
  const tail = /(%| BPM| kbps| kHz| LUFS| LU| dB| of 100| [a-z]+)$/.exec(b)?.[0] ?? "";
  const dash = from < 0 || to < 0 ? " to " : "–";
  return tail && a.endsWith(tail) ? `${a.slice(0, -tail.length)}${dash}${b}` : `${a}${dash}${b}`;
}

/** Bins as the points of a histogram. */
export function binPoints(bins: readonly Bin[], unit: ChartUnit): ChartPoint[] {
  return bins.map((b) => ({ key: String(b.from), label: formatValue(b.from, unit), longLabel: rangeText(b.from, b.to, unit), value: b.count, from: b.from, to: b.to }));
}
