/**
 * Sonara Insights (Phase 43), W2: the charts of the pages about taste and discovery, whose answers come as lines and lists
 * rather than as a table of the engine. A step without enough plays is a gap that says so, never 0.
 * Not desktop-synced; no `next/*` imports.
 */
import type { ChartData, ChartPoint, TimeBucket } from "../chart";
import type { Grain } from "../types";
import type { Line, Step } from "./types";

export const TOO_FEW = "Fewer than 20 plays";

/** Lines over the steps of a page. `unit`: of the values. */
export function linesData({ grain, steps, lines, unit, valueLabel, seriesLabel, drill }: { grain: Grain; steps: readonly Step[]; lines: readonly Line[]; unit: string; valueLabel: string; seriesLabel?: string; drill?: (line: Line, step: Step) => unknown }): ChartData {
  return {
    axis: "time",
    bucket: grain as TimeBucket,
    unit,
    valueLabel,
    pointLabel: "Time",
    seriesLabel,
    missingLabel: TOO_FEW,
    additive: false,
    series: lines.map((line) => ({
      key: line.id,
      label: line.name,
      points: steps.map((step, i): ChartPoint => {
        const value = line.values[i] ?? null;
        return { key: step.id, label: "", value, missing: value === null ? TOO_FEW : undefined, drill: value === null ? null : drill?.(line, step) };
      }),
    })),
  };
}

/** Whether a line has at least two steps to draw; one dot says nothing about time. */
export function drawable(lines: readonly Pick<Line, "values">[]): boolean {
  return lines.some((l) => l.values.filter((v) => v !== null).length > 1);
}

/** Names with a value each, as lying bars. */
export function barsData(items: readonly { id: string; name: string | null; value: number | null; previous?: number | null; detail?: string; drill?: unknown }[], { unit, valueLabel, pointLabel, previousLabel }: { unit: string; valueLabel: string; pointLabel: string; previousLabel?: string }): ChartData {
  return {
    axis: "category",
    unit,
    valueLabel,
    pointLabel,
    previousLabel,
    additive: false,
    series: [{ key: "all", label: valueLabel, points: items.map((i) => ({ key: i.id, label: i.name ?? "No longer in the library", value: i.value, previous: i.previous, detail: i.detail, drill: i.drill })) }],
  };
}
