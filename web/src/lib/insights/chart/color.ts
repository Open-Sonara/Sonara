/**
 * The kit's colors, all from Sonara's tokens. A single series wears the accent (`--color-chart`). Several series wear
 * seven fixed slots in an order whose neighbors stay apart for color-blind readers: the first four are the hues of
 * `periodColor`, then steps of `--chart-5` and `--chart-4`. charts.css sets each slot's lightness so that marks have at
 * least 3:1 against the card in both themes, also with a pale accent; `periodColor` is the fallback where a browser
 * doesn't know relative colors.
 *
 * Checked with the dataviz validator (2026-12): lightness band, chroma, neighbors at least 14 (light) and 12 (dark) apart for
 * protan and deutan vision, contrast from 3.2 (light) and 3.5 (dark). Where any two marks can meet (scatter, radar)
 * only slots 1, 2 and 5 pass, so those charts take at most three series (`CROSSING_SLOTS`).
 */
import { periodColor } from "@/lib/timemachine/compare";

export const SLOTS = 7;

/** The slots that stay apart from each other in every pairing. */
export const CROSSING_SLOTS = [1, 2, 5] as const;

/** The color of slot 1–7. Past seven it's the neutral tone of "Other": a color is never used twice in one chart. */
export function slotColor(slot: number): string {
  if (slot < 1 || slot > SLOTS) return OTHER_COLOR;
  const fallback = slot <= 4 ? periodColor(slot - 1) : slot === 6 ? "var(--chart-4)" : "var(--chart-5)";
  return `var(--ins-${slot}, ${fallback})`;
}

/** One series: the theme's accent, at 3:1 against the card. */
export const SINGLE_COLOR = "var(--ins-one, var(--color-chart))";
/** The earlier period, "Other", hatching for what wasn't recorded: a quiet gray that still has 3:1. */
export const QUIET_COLOR = "var(--ins-quiet, var(--muted-foreground))";
export const OTHER_COLOR = QUIET_COLOR;

/** The heat step 1–4: one hue, from pale to strong in light mode and the other way round in dark. */
export function heatColor(level: 0 | 1 | 2 | 3 | 4): string {
  return level === 0 ? "transparent" : `var(--ins-heat-${level}, ${SINGLE_COLOR})`;
}

/** The colors of a chart's series: the accent for one, slots for several (a series' own `slot` first). */
export function seriesColors(series: readonly { key: string; slot?: number }[], slots: readonly number[] = [1, 2, 3, 4, 5, 6, 7]): string[] {
  if (series.length === 1 && series[0].slot === undefined) return [SINGLE_COLOR];
  const used = new Set(series.map((s) => s.slot).filter((s): s is number => s !== undefined));
  const free = slots.filter((s) => !used.has(s));
  let next = 0;
  return series.map((s) => (s.key === "other" && s.slot === undefined ? OTHER_COLOR : slotColor(s.slot ?? free[next++] ?? SLOTS + 1)));
}
