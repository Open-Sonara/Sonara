"use client";

/**
 * Sonara Insights (Phase 43), W1: how songs ended, and where and how they were heard: device, what started them, what they
 * were played from, quality and network. Each says for how many plays it's known: older plays and imports don't have all of
 * it, and nothing is guessed.
 */
import { useState } from "react";
import { SelectField } from "@/components/ui/fields";
import type { ChartSelection } from "@/lib/insights/chart";
import { insightsPageBuilt } from "@/lib/insights/nav";
import type { FilterNode, ResultRow } from "@/lib/insights/types";
import { useInsightsQuery } from "@/lib/insights/use-insights";
import type { PageAsk } from "@/lib/insights/w1/api";
import type { ListeningFigure } from "@/lib/insights/w1/types";
import { OUTCOMES } from "@/lib/insights/w1/words";
import { formatDay } from "@/lib/stats/stats";
import type { Behind } from "../behind/behind-sheet";
import { ResultChart } from "../charts";
import { TIME_MEASURES } from "../overview/over-time";
import { historyHref, Section } from "./common";

interface Split {
  dimension: string;
  title: string;
  description: string;
}

const SPLITS: readonly Split[] = [
  { dimension: "client", title: "Device or app", description: "Your devices by name, apps and browsers otherwise." },
  { dimension: "source_kind", title: "Started by", description: "What chose the song: you, a mix, radio or the queue going on." },
  { dimension: "context_type", title: "Played from", description: "The album, playlist or list it was played from." },
  { dimension: "quality", title: "Delivered quality", description: "What was sent to the player, after any transcoding." },
  { dimension: "network", title: "Network", description: "Whether it was played in the server’s own network." },
  { dimension: "origin", title: "Where it was played", description: "Played in Sonara, or in another service and imported." },
];

/** How the songs that were started ended, from the page's own numbers: summarized plays only have these. */
function endedRows(figures: readonly ListeningFigure[]): ResultRow[] {
  return (["completed", "partial", "skipped"] as const)
    .flatMap((id) => {
      const figure = figures.find((f) => f.key === (id === "skipped" ? "skips" : id));
      if (!figure?.value) return [];
      const { value, previous, change, percent } = figure;
      return [{ keys: { outcome: { id, label: OUTCOMES[id], image: null, detail: null } }, values: { starts: { value, previous, change, percent, new: figure.new } }, drill: { field: "outcome", op: "eq" as const, value: id }, rank: null, rank_change: null }];
    })
    .sort((a, b) => Number(b.values.starts.value) - Number(a.values.starts.value));
}

/** One split of the plays, as bars. `metric`: what is counted. `figures`: for how songs ended, the page's numbers. */
export function SplitChart({ ask, split, metric, figures, onOpen }: { ask: PageAsk; split: Split; metric: string; figures?: readonly ListeningFigure[]; onOpen: (behind: Behind) => void }) {
  const { dimension, title, description } = split;
  const question = { dataset: "listening", metrics: [metric], dimensions: [dimension], period: ask.period, compare: ask.compare, filters: ask.filters, limit: 8, other: true };
  const answer = useInsightsQuery(question);
  const result = answer.result;
  // What isn't known is said in words, for how many plays it is. As a bar it would often be many times as long as the others.
  const sums = figures && result?.warnings.some((w) => w.code === "summarized" || w.code === "comparison_summarized") ? endedRows(figures) : null;
  const rows = sums ?? result?.rows.filter((r) => r.keys[dimension]?.id != null) ?? [];
  const unknown = result !== undefined && result.rows.length > 0 && rows.length === 0;
  const since = result?.coverage.find((c) => c.key === dimension)?.since;
  const coverage = sums ? [] : (result?.coverage.filter((c) => c.key === dimension || c.key === metric) ?? []);
  // Nothing to draw: a line after the charts instead of an empty one between them.
  if (unknown && !answer.refreshing)
    return (
      <p className="order-last col-span-full text-xs text-pretty text-muted-foreground" data-testid={`split-${dimension}`}>
        <span className="font-medium text-foreground">{title}</span>: not known for the plays of this period.{since ? ` Recorded since ${formatDay(since)}.` : ""}
      </p>
    );
  return (
    <ResultChart
      type="bar"
      result={result ? { ...result, rows, coverage, ...(sums ? { basis: "measured" as const } : {}) } : null}
      title={title}
      description={description}
      height={180}
      options={{ metric, warnings: false }}
      state={answer.state === "error" || answer.state === "too_heavy" ? { kind: "error", error: answer.error, onRetry: answer.retry } : !result || answer.refreshing ? { kind: "loading" } : undefined}
      onSelect={(s: ChartSelection) => {
        const drill = s.drill as FilterNode | null;
        if (drill) onOpen({ title: s.label, question, drill, from: title, plays: insightsPageBuilt("history") ? historyHref(question, drill) : undefined });
      }}
      testId={`split-${dimension}`}
    />
  );
}

/** How the songs that were started ended. */
export const OUTCOME_SPLIT: Split = { dimension: "outcome", title: "How songs ended", description: "Every song that was started, also the ones too short to count as a play." };

export function HowHeard({ ask, onOpen }: { ask: PageAsk; onOpen: (behind: Behind) => void }) {
  const [metric, setMetric] = useState<(typeof TIME_MEASURES)[number]["value"]>("plays");
  return (
    <Section
      title="Where and how you heard it"
      description="For the plays that say so. Plays from before this was recorded, and imports, often don’t."
      testId="insights-how-heard"
      actions={<SelectField aria-label="Measure of where and how" className="h-9 w-40" value={metric} onValueChange={setMetric} options={TIME_MEASURES.map((m) => ({ ...m }))} />}
    >
      <div className="grid min-w-0 grid-cols-1 gap-4 @2xl:grid-cols-2">
        {SPLITS.map((s) => (
          <SplitChart key={s.dimension} ask={ask} split={s} metric={metric} onOpen={onOpen} />
        ))}
      </div>
    </Section>
  );
}
