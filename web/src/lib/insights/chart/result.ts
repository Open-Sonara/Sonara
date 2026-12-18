/**
 * The parts of a query engine answer (`services/insights/query/result.py`, decisions §8) that charts read. Loose on
 * purpose: fields the charts don't need aren't listed and everything optional may be absent, so the page's own type of
 * an answer fits here and the engine can grow without touching this file.
 */

export interface ResultColumn {
  key: string;
  label: string;
  /** "dimension" (by what it's counted) or "metric" (what is counted). */
  kind?: string;
  /** Dimensions: "time", "cyclic" (hours, weekdays), "bucket" (ranges), "entity" or "choice". */
  type?: string | null;
  /** Time: "day", "week", "month", "quarter" or "year". A week's id is its first day. */
  grain?: string | null;
  unit?: string | null;
  /** Money: which currency, when the column says it itself. */
  currency?: string | null;
  /** "measured", "estimated" or "incomplete". */
  basis?: string | null;
  /** Metrics: rows add up (plays do, a rate doesn't). Dimensions: false when one play counts in several rows. */
  additive?: boolean | null;
}

export interface ResultKey {
  /** null: not known. */
  id: string | number | null;
  label?: string | null;
  image?: string | null;
  /** The artist of a track or an album. */
  detail?: string | null;
}

export interface ResultValue {
  value: number | string | null;
  previous?: number | string | null;
}

export interface ResultRow {
  keys: Record<string, ResultKey>;
  values: Record<string, ResultValue>;
  rank?: number | null;
  /** Places moved up since the earlier period; null also when it had no place there. */
  rank_change?: number | null;
  /** The filter that leads to what's behind the row. */
  drill?: unknown;
}

export interface ResultCoverage {
  /** The metric or dimension it's about. */
  key: string;
  known: number;
  total: number;
  /** What is counted: "plays", "tracks". */
  of: string;
  since?: string | null;
}

export interface InsightsResult {
  query?: ({ metrics?: string[]; dimensions?: string[] } & Record<string, unknown>) | null;
  /** `from` and `to`: the first and the last day that is counted. */
  period?: { running?: boolean; label?: string | null; from?: string | null; to?: string | null } | null;
  comparison?: { period?: { label?: string | null } | null; enough_data?: boolean } | null;
  columns: ResultColumn[];
  rows: ResultRow[];
  /** What the rows below the last one add up to, when the query asked for it. */
  other?: ResultRow[] | null;
  totals?: Record<string, ResultValue> | null;
  coverage?: ResultCoverage[] | null;
  basis?: string | null;
  currency?: string | null;
  warnings?: { code: string; message: string }[] | null;
}

/** The dimensions and metrics of an answer, in the order they were asked for. */
export function columnsOf(result: InsightsResult): { dimensions: ResultColumn[]; metrics: ResultColumn[] } {
  return { dimensions: result.columns.filter((c) => c.kind === "dimension"), metrics: result.columns.filter((c) => c.kind !== "dimension") };
}

/** What an axis of this dimension is: time, steps in order, or names. */
export function axisOf(column: ResultColumn): "time" | "ordinal" | "category" {
  if (column.type === "time") return "time";
  return column.type === "cyclic" || column.type === "bucket" ? "ordinal" : "category";
}

/** One thing counts in several rows (the artists of a song), so the rows aren't parts of one whole. */
export function overlaps(dimension: ResultColumn): boolean {
  return dimension.additive === false;
}

export function isDateMetric(column: ResultColumn): boolean {
  return column.unit === "date";
}
