"use client";

/** Sonara Insights (Phase 43), W1: listening time or plays over the period. A bar opens what was played then. */
import { useState } from "react";
import { SelectField } from "@/components/ui/fields";
import type { ChartSelection } from "@/lib/insights/chart";
import type { FilterNode, Grain } from "@/lib/insights/types";
import { useInsightsQuery, useInsightsStatus } from "@/lib/insights/use-insights";
import type { PageAsk } from "@/lib/insights/w1/api";
import type { Behind } from "../behind/behind-sheet";
import { ResultChart } from "../charts";
import { historyHref } from "../listening/common";

const METRICS = [
  { value: "listened_ms", label: "Listening time" },
  { value: "plays", label: "Plays" },
] as const;
type Metric = (typeof METRICS)[number]["value"];

export const PER_STEP: Record<Grain, string> = { day: "per day", week: "per week", month: "per month", quarter: "per quarter", year: "per year" };

export function OverTime({ ask, step, onOpen }: { ask: PageAsk | null; step: Grain | null; onOpen: (behind: Behind) => void }) {
  const status = useInsightsStatus().data;
  const [metric, setMetric] = useState<Metric>("listened_ms");
  const question = ask && step && { dataset: "listening", metrics: ["listened_ms", "plays"] as const, dimensions: [step] as const, period: ask.period, compare: ask.compare, filters: ask.filters };
  const answer = useInsightsQuery(question);
  const name = METRICS.find((m) => m.value === metric)!.label;
  const title = `${name} ${step ? PER_STEP[step] : "over time"}`;
  const open = (s: ChartSelection) => question && onOpen({ title: s.label, question, drill: s.drill as FilterNode | null, from: title, plays: historyHref(question, s.drill as FilterNode | null) });
  return (
    <ResultChart
      type="column"
      result={answer.result ?? null}
      title={title}
      bare
      height={260}
      weekStarts={status?.week_starts}
      options={{ metric, warnings: false }}
      state={answer.state === "error" || answer.state === "too_heavy" ? { kind: "error", error: answer.error, onRetry: answer.retry } : !answer.result || answer.refreshing ? { kind: "loading" } : undefined}
      onSelect={open}
      actions={<SelectField aria-label="What the chart shows" className="h-8 w-40" value={metric} onValueChange={setMetric} options={METRICS.map((m) => ({ ...m }))} />}
      testId="insights-over-time"
    />
  );
}
