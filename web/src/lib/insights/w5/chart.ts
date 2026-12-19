/**
 * Sonara Insights (Phase 43), W5: a chart as the server sends it to others (`ChartOut`: texts and numbers) as data for the
 * chart kit, so a shared chart has the keyboard, the table and the words of every other one. Nothing in it can be opened:
 * there is no filter behind a number.
 * Not desktop-synced; no `next/*` imports.
 */
import type { ChartData, ChartPoint, ChartType } from "../chart";
import type { ChartOut } from "./types";

export interface DrawnChart {
  type: ChartType;
  data: ChartData;
  weekStarts: "monday" | "sunday";
  /** A ranking says its places; a plain table has none. */
  numbered: boolean;
}

const CURRENCY = /^[A-Z]{3}$/;

/** The server's unit in the kit's words: "" is a plain number, "EUR" an amount of money. */
export function kitUnit(unit: string | null | undefined): string {
  if (!unit) return "count";
  return CURRENCY.test(unit) ? `money:${unit}` : unit;
}

function sentence(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const TYPES: Record<ChartOut["kind"], ChartType> = {
  stat: "stat",
  list: "table",
  line: "line",
  area: "area",
  bars: "bar",
  stacked: "stacked",
  donut: "donut",
  heatmap: "heatmap",
  calendar: "calendar",
  histogram: "column",
  progress: "progress",
  table: "table",
};

export function chartFrom(chart: ChartOut): DrawnChart {
  const missing = sentence(chart.unknown || "not recorded");
  const estimated = (at: number) => (Array.isArray(chart.estimated) ? chart.estimated.includes(at) : chart.estimated);
  const single = chart.series.length === 1;
  const goals = chart.kind === "progress" ? chart.series[1]?.values : undefined;
  const shown = chart.kind === "progress" ? chart.series.slice(0, 1) : chart.series;
  const labels = chart.kind === "stat" ? [chart.title] : chart.labels;
  const calendar = chart.kind === "calendar";
  const series = shown.map((s, n) => ({
    key: String(n),
    label: s.label || chart.title,
    unit: kitUnit(s.unit ?? chart.unit),
    points: labels.map((label, at): ChartPoint => {
      const value = s.values[at] ?? null;
      const point: ChartPoint = { key: calendar ? label : String(at), label: calendar ? "" : label, value };
      if (value === null) point.missing = s.unknown ? sentence(s.unknown) : missing;
      if (estimated(at)) point.estimated = true;
      if (n === 0) {
        if (chart.previous.length > 0) point.previous = chart.previous[at] ?? null;
        if (chart.details[at]) point.detail = chart.details[at];
        const rank = chart.ranks[at];
        if (typeof rank === "number") point.rank = rank;
        const move = chart.moves[at];
        if (move !== undefined) point.rankChange = move === "new" ? null : (move ?? undefined);
        if (chart.kind === "progress") point.max = goals ? (goals[at] ?? null) : chart.target;
      }
      return point;
    }),
  }));
  const data: ChartData = {
    axis: calendar ? "time" : chart.ordered || ["line", "area", "histogram", "heatmap"].includes(chart.kind) ? "ordinal" : "category",
    ...(calendar ? { bucket: "day" as const } : {}),
    unit: kitUnit(chart.series[0]?.unit ?? chart.unit),
    valueLabel: (single && chart.series[0]?.label) || chart.title,
    pointLabel: chart.header || (calendar ? "Day" : "Name"),
    series,
    missingLabel: missing,
    percentages: chart.percentages,
    notes: chart.notes,
  };
  if (chart.compared) data.previousLabel = chart.compared;
  if (chart.whole !== null) data.total = chart.whole;
  return { type: TYPES[chart.kind], data, weekStarts: chart.week_start === 6 ? "sunday" : "monday", numbered: chart.kind === "list" };
}
