/**
 * Sonara Insights (Phase 43), W1: a heatmap's answer as a chart (58.7). What the chart kit can't know is added here: cells
 * that had no such day in the period (nothing, not zero), the question behind an hour nothing was played in, and the plays
 * without a time of day, which have no cell.
 * Not desktop-synced; no `next/*` imports.
 */
import { type ChartData, type ChartPoint, type ChartType, fromResult, type WeekStart } from "../chart";
import type { FilterNode } from "../types";
import type { HeatmapAnswer } from "./types";

export type HeatKind = "hour_weekday" | "hour" | "weekday" | "day_of_month" | "month" | "calendar" | "years";
export const HEAT_KINDS: readonly HeatKind[] = ["hour_weekday", "calendar", "years", "hour", "weekday", "day_of_month", "month"];

/** What a cell is a square of, or a bar. */
export function heatType(kind: string): Extract<ChartType, "heatmap" | "calendar" | "column"> {
  return kind === "calendar" ? "calendar" : kind === "hour_weekday" || kind === "years" ? "heatmap" : "column";
}

export interface HeatChart {
  type: ReturnType<typeof heatType>;
  data: ChartData;
  /** Plays that aren't drawn, because only their day is known. */
  without: number;
  /** "Every weekday is 4 or 5 times in this period": a square of five Mondays isn't one of four Tuesdays. */
  uneven: string | null;
}

const NOT_THERE = "Not in this period";

/** What the parts of a cell are called, for the line about how often each of them was. */
const TIMES: Record<string, string> = { weekday: "weekday", month_of_year: "month", day_of_month: "day of the month" };

function uneven(answer: HeatmapAnswer): string | null {
  if (answer.kind === "years" || answer.days.length < 2) return null;
  const key = Object.keys(answer.days[0].keys)[0];
  const counts = answer.days.map((d) => d.days);
  const [least, most] = [Math.min(...counts), Math.max(...counts)];
  if (least === most || !TIMES[key]) return null;
  if (key === "month_of_year") return least * 2 < most ? "The months are in this period with different numbers of days." : null;
  return `The period has ${least} to ${most} of each ${TIMES[key]}.`;
}

/** null where the kit can't draw the answer (it never happens with the server's own heatmaps). */
export function heatChart(answer: HeatmapAnswer, weekStarts?: WeekStart): HeatChart | null {
  const result = answer.answer;
  const dimensions = result.columns.filter((c) => c.kind === "dimension").map((c) => c.key);
  const known = result.rows.filter((r) => dimensions.every((d) => r.keys[d]?.id != null));
  const without = result.rows.filter((r) => !known.includes(r)).reduce((n, r) => n + (Number(r.values.plays?.value) || 0), 0);
  const type = heatType(answer.kind);
  // The years are rows here, as in a calendar: they aren't steps on an axis of time.
  const columns = answer.kind === "years" ? result.columns.map((c) => (c.key === "year" ? { ...c, type: "choice" as const, grain: null } : c)) : result.columns;
  const made = fromResult({ ...result, columns, rows: known }, { type, metric: answer.metric, weekStarts, warnings: false });
  if (!made.ok) return null;
  const { data } = made;
  if (type === "calendar" || known.length === 0) return { type, data, without, uneven: null };

  const [first, second] = dimensions;
  // Which of the two things a row of the drawing is: the kit decides what goes across.
  const rowIs = data.seriesLabel === result.columns.find((c) => c.key === first)?.label ? first : second;
  const across = rowIs === first ? second : first;
  const there = answer.days.map((d) => d.keys);
  const about = there.length ? Object.keys(there[0]) : [];
  const fix = (row: string | null, p: ChartPoint): ChartPoint => {
    const keys: Record<string, string> = { [across ?? first]: p.key, ...(row !== null && rowIs ? { [rowIs]: row } : {}) };
    const possible = about.length === 0 || there.some((d) => about.every((k) => keys[k] === undefined || d[k] === keys[k]));
    if (!possible) return { ...p, value: null, missing: NOT_THERE, drill: null };
    if (p.drill) return p;
    const parts = Object.entries(keys).map(([field, value]): FilterNode => ({ field, op: "eq", value }));
    return { ...p, drill: parts.length > 1 ? { all: parts } : parts[0] };
  };
  const series = data.series.map((s) => ({ ...s, points: s.points.map((p) => fix(second ? s.key : null, p)) }));
  return { type, data: { ...data, series, missingLabel: data.additive === false ? "No value" : NOT_THERE }, without, uneven: uneven(answer) };
}
