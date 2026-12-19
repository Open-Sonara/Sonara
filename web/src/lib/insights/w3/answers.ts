/**
 * Sonara Insights (Phase 43): what the pages do with answers of the query engine before they draw them.
 * Not desktop-synced; no `next/*` imports.
 */
import type { InsightsResult } from "../types";

/** An answer with some of its measures only: a chart takes measures of one unit, and draws all it is given. `labels`: what a page calls them. */
export function withMetrics(result: InsightsResult, metrics: readonly string[], labels: Readonly<Record<string, string>> = {}): InsightsResult {
  const about = new Set(metrics);
  const rest = result.columns.filter((c) => c.kind === "metric" && !about.has(c.key)).map((c) => c.key);
  return {
    ...result,
    columns: [...result.columns.filter((c) => c.kind !== "metric"), ...metrics.flatMap((m) => result.columns.filter((c) => c.kind === "metric" && c.key === m).map((c) => (labels[m] ? { ...c, label: labels[m] } : c)))],
    coverage: result.coverage.filter((c) => !rest.includes(c.key)),
  };
}

/** Whether anything is known of a measure in this answer. */
export const isKnown = (result: InsightsResult | null | undefined, metric: string) =>
  Boolean(result && ((result.totals[metric]?.value ?? null) !== null || result.rows.some((r) => (r.values[metric]?.value ?? null) !== null)));

/** Whether anything but 0 is. */
export const hasAny = (result: InsightsResult | null | undefined, metric: string) => Boolean(result && (Number(result.totals[metric]?.value ?? 0) !== 0 || result.rows.some((r) => Number(r.values[metric]?.value ?? 0) !== 0)));
