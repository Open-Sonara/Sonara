"use client";

/** Sonara Insights (Phase 43), W1: a measure over the period, the earlier period behind it. A bar opens what was played then. */
import { type ReactNode, useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { type ChartSelection, type ChartType, unitOf } from "@/lib/insights/chart";
import { insightsPageBuilt } from "@/lib/insights/nav";
import type { CompareTo, FilterNode, Grain, Period } from "@/lib/insights/types";
import { useInsightsQuery, useInsightsStatus } from "@/lib/insights/use-insights";
import type { PageAsk } from "@/lib/insights/w1/api";
import type { Behind } from "../behind/behind-sheet";
import { ResultChart } from "../charts";
import { historyHref } from "../listening/common";

export const TIME_MEASURES = [
  { value: "listened_ms", label: "Listening time" },
  { value: "plays", label: "Plays" },
] as const;

export const PER_STEP: Record<Grain, string> = { day: "per day", week: "per week", month: "per month", quarter: "per quarter", year: "per year" };

interface MeasureOverTimeProps {
  /** Compared with the period before, or with any other. */
  ask: (Omit<PageAsk, "compare"> & { compare?: CompareTo | Period | null }) | null;
  step: Grain | null;
  metric: string;
  label: string;
  /** Asked together with `metric`, so going from one to the other doesn't wait. */
  together?: readonly string[];
  actions?: ReactNode;
  bare?: boolean;
  height?: number;
  onOpen: (behind: Behind) => void;
  testId?: string;
}

export function MeasureOverTime({ ask, step, metric, label, together, actions, bare, height = 260, onOpen, testId }: MeasureOverTimeProps) {
  const status = useInsightsStatus().data;
  const question = ask && step && { dataset: "listening", metrics: together ?? [metric], dimensions: [step], period: ask.period, compare: ask.compare, filters: ask.filters };
  const answer = useInsightsQuery(question);
  const title = `${label} ${step ? PER_STEP[step] : "over time"}`;
  const open = (s: ChartSelection) => {
    if (!question) return;
    const drill = s.drill as FilterNode | null;
    onOpen({ title: s.label, question, drill, from: title, plays: insightsPageBuilt("history") ? historyHref(question, drill) : undefined });
  };
  // Shares of a step aren't amounts: they are drawn as a line.
  const unit = answer.result?.columns.find((c) => c.key === metric)?.unit;
  const type: ChartType = unit && ["percent", "share"].includes(unitOf(unit)) ? "line" : "column";
  return (
    <ResultChart
      type={type}
      result={answer.result ?? null}
      title={title}
      bare={bare}
      height={height}
      weekStarts={status?.week_starts === "sunday" ? "sunday" : "monday"}
      options={{ metric, warnings: false }}
      state={answer.state === "error" || answer.state === "too_heavy" ? { kind: "error", error: answer.error, onRetry: answer.retry } : !answer.result || answer.refreshing ? { kind: "loading" } : undefined}
      onSelect={open}
      actions={actions}
      testId={testId}
    />
  );
}

const BOTH = TIME_MEASURES.map((m) => m.value);

/** The overview's: listening time or plays, in the steps the server suggests. */
export function OverTime({ ask, step, onOpen }: { ask: PageAsk | null; step: Grain | null; onOpen: (behind: Behind) => void }) {
  const [metric, setMetric] = useState<(typeof TIME_MEASURES)[number]["value"]>("listened_ms");
  return (
    <MeasureOverTime
      ask={ask}
      step={step}
      metric={metric}
      label={TIME_MEASURES.find((m) => m.value === metric)!.label}
      together={BOTH}
      bare
      onOpen={onOpen}
      actions={<SelectField aria-label="What the chart shows" className="h-8 w-40 max-w-full" value={metric} onValueChange={setMetric} options={TIME_MEASURES.map((m) => ({ ...m }))} />}
      testId="insights-over-time"
    />
  );
}
