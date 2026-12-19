"use client";

/**
 * Sonara Insights (Phase 43, 58.35): what a widget shows: its answer as the chart somebody chose, a text, or what a module
 * gave; and why it shows nothing. Dashboards, the widget builder and a report's runs draw their widgets with it.
 */
import { CircleSlash, Info, Puzzle } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { ModuleBlocks } from "@/components/modules/blocks";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import type { ChartSelection, ChartType } from "@/lib/insights/chart";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { fromModules, nothingKnown } from "@/lib/insights/w4/widget-answers";
import type { ModuleBlock, ModuleContent, WidgetAnswer, WidgetOptions, WidgetProblem, WidgetSize, WidgetType } from "@/lib/insights/w4/types";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { type ChartState, ResultChart } from "../charts";
import { SimpleMarkdown } from "./simple-markdown";

export const MODULES_PAGE = "/insights/settings/modules";
const LINK = "rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";
/** How high a drawing is in a widget of one, two and three rows. */
const HEIGHTS = [200, 440, 680] as const;
export const heightOf = (size: WidgetSize) => HEIGHTS[Math.max(1, Math.min(3, size.h)) - 1];

/** What is drawn: a stored widget, or one of a report's run. */
export interface Drawn {
  type: WidgetType;
  title: string;
  size: WidgetSize;
  options: Pick<WidgetOptions, "metric" | "text" | "note">;
}

/** The title row of what isn't a chart. */
export function WidgetHead({ title, level, actions }: { title: string; level: 2 | 3 | 4; actions?: ReactNode }) {
  const Heading = `h${level}` as "h3";
  return (
    <div className="flex min-w-0 items-start gap-2">
      <Heading className="min-w-0 flex-1 text-sm font-semibold break-words" dir="auto">
        {title}
      </Heading>
      {actions && <div className="shrink-0 print:hidden">{actions}</div>}
    </div>
  );
}

const PROBLEMS: Record<string, string> = {
  query_too_heavy: "This takes too long to count while you wait",
  module_not_allowed: "This part of the module isn’t turned on",
  module_gone: "The module is gone",
  module_off: "The module is turned off",
  module_failed: "The module didn’t answer",
  forbidden: "You can’t see this",
  not_found: "This isn’t there any more",
};
/** Asking again changes nothing about these. */
const FINAL = new Set(["module_not_allowed", "module_gone", "module_off", "forbidden", "not_found", "validation_error"]);

function Problem({ problem, onRetry, onCount, counting }: { problem: WidgetProblem; onRetry?: () => void; onCount?: () => void; counting?: boolean }) {
  if (counting)
    return (
      <p role="status" className="rounded-lg border border-dashed px-4 py-3 text-sm text-muted-foreground">
        Counting in the background. This can take a few minutes, and you can leave the page.
      </p>
    );
  return (
    <div className="flex items-start gap-2 rounded-lg border border-dashed px-4 py-3 text-sm" data-testid="widget-problem" data-code={problem.code}>
      <CircleSlash className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <div className="grid min-w-0 gap-2">
        <div className="grid gap-0.5">
          <p className="font-medium">{PROBLEMS[problem.code] ?? "Couldn’t show this"}</p>
          <p className="text-pretty text-muted-foreground">{problem.message}</p>
        </div>
        {problem.code === "module_not_allowed" ? (
          <p>
            <Link href={MODULES_PAGE} className={LINK}>
              What modules add, and what they get
            </Link>
          </p>
        ) : (
          (onCount || (onRetry && !FINAL.has(problem.code))) && (
            <div className="flex flex-wrap gap-2 print:hidden">
              {onCount && (
                <Button variant="outline" size="xs" onClick={onCount}>
                  Count in the background
                </Button>
              )}
              {onRetry && !FINAL.has(problem.code) && (
                <Button variant="outline" size="xs" onClick={onRetry}>
                  Try again
                </Button>
              )}
            </div>
          )
        )}
      </div>
    </div>
  );
}

/** A module's blocks; its charts are drawn like Sonara's own. */
export function ModuleParts({ content, level, className }: { content: ModuleContent; level: 2 | 3 | 4; className?: string }) {
  const runs: (ModuleBlock | ModuleBlock[])[] = [];
  for (const block of content.blocks) {
    const last = runs.at(-1);
    if (block.type === "chart") runs.push(block);
    else if (Array.isArray(last)) last.push(block);
    else runs.push([block]);
  }
  return (
    <div className={cn("@container grid min-w-0 gap-4 text-sm", className)}>
      {runs.map((run, i) =>
        Array.isArray(run) ? (
          <ModuleBlocks key={i} moduleId={content.module_id} moduleName={content.module_name ?? content.module_id} blocks={run} headingLevel={3} />
        ) : run.result ? (
          <ResultChart key={i} bare type={(run.chart ?? "table") as ChartType} result={run.result} title={run.title ?? content.label ?? "Chart"} headingLevel={level === 4 ? null : ((level + 1) as 3 | 4)} />
        ) : null,
      )}
    </div>
  );
}

/** "From Insight": whose work a widget, a measure or a report is. `labels`: only what it divides by is the module's. */
export function FromModule({ name, labels = false, className }: { name: string | null | undefined; labels?: boolean; className?: string }) {
  if (!name) return null;
  return (
    <span className={cn("inline-flex min-w-0 items-center gap-1 text-xs text-muted-foreground", className)} data-testid="from-module">
      <Puzzle className="size-3.5 shrink-0" aria-hidden />
      <span className="min-w-0 truncate" dir="auto">
        {labels ? "Labels from" : "From"} {name}
      </span>
    </span>
  );
}

export function WidgetBody({
  widget,
  answer,
  loading = false,
  refreshing = false,
  error,
  onRetry,
  onCount,
  counting,
  level = 3,
  actions,
  onSelect,
  extra = [],
}: {
  widget: Drawn;
  answer: WidgetAnswer | undefined;
  loading?: boolean;
  refreshing?: boolean;
  /** The request failed. */
  error?: unknown;
  onRetry?: () => void;
  onCount?: () => void;
  counting?: boolean;
  level?: 2 | 3 | 4;
  actions?: ReactNode;
  onSelect?: (selection: ChartSelection) => void;
  /** Sentences of the page around it ("Last 90 days, not the page's period"). */
  extra?: readonly string[];
}) {
  const weekStarts = useInsightsStatus().data?.week_starts;
  const { title, options } = widget;
  const head = <WidgetHead title={title} level={level} actions={actions} />;

  const body = () => {
    if (widget.type === "text")
      return (
        <>
          {(widget.title || actions) && head}
          <SimpleMarkdown text={options.text ?? ""} level={level === 2 ? 3 : 4} />
        </>
      );
    if (error && !answer)
      return (
        <>
          {head}
          <ErrorState error={error} title="Couldn’t load this" onRetry={onRetry} className="p-3" />
        </>
      );
    if (answer?.state === "failed" && answer.error)
      return (
        <>
          {head}
          <Problem problem={answer.error} onRetry={onRetry} onCount={onCount} counting={counting} />
        </>
      );
    if (widget.type === "module") {
      const content = answer?.module;
      return (
        <>
          {head}
          {!content || (loading && content.blocks.length === 0) ? (
            <div role="status" className="grid gap-2">
              <span className="text-xs text-muted-foreground">Asking the module…</span>
              <Skeleton className="h-24 rounded-lg" aria-hidden />
            </div>
          ) : (
            <div aria-busy={refreshing || undefined}>
              {content.blocks.length === 0 ? <p className="text-sm text-muted-foreground">The module has nothing to show for these days.</p> : <ModuleParts content={content} level={level} />}
            </div>
          )}
          {content && <FromModule name={content.module_name} />}
        </>
      );
    }
    const result = answer?.result ?? null;
    const state: ChartState | undefined = error && result ? { kind: "stale", since: result.computed_at, onRetry } : loading || refreshing || !result ? { kind: "loading" } : undefined;
    const unknown = result && !state && nothingKnown(result);
    if (unknown)
      return (
        <>
          {head}
          <p className="rounded-lg border border-dashed px-4 py-3 text-sm text-pretty text-muted-foreground" data-testid="widget-unknown">
            {unknown}
          </p>
        </>
      );
    const gone = (answer?.reasons.length ?? 0) > 0;
    const chart = (
      <ResultChart
        bare
        type={gone ? "table" : widget.type}
        result={result}
        title={title}
        state={state}
        height={result && !state && result.rows.length === 0 ? 160 : heightOf(widget.size)}
        headingLevel={level}
        actions={actions}
        options={{ metric: options.metric ?? undefined }}
        weekStarts={weekStarts}
        onSelect={result && onSelect ? onSelect : undefined}
      />
    );
    const theirs = result ? fromModules(result) : [];
    if (theirs.length === 0) return chart;
    return (
      <>
        {chart}
        <div className="flex min-w-0 flex-wrap gap-x-4 gap-y-1">
          {theirs.map((m) => (
            <FromModule key={`${m.name}:${m.labels}`} {...m} />
          ))}
        </div>
      </>
    );
  };

  const content = answer?.module;
  const said = [
    ...extra,
    ...(answer?.reasons.length ? [`Shown as a table: ${answer.reasons[0]}`] : []),
    ...(answer?.notes ?? []),
    ...(answer?.missing.length ? [answer.missing.length === 1 ? "Something its filter names is no longer in your library." : `${answer.missing.length} things its filter names are no longer in your library.`] : []),
    ...(content?.stale && content.computed_at ? [`From ${formatDateTime(content.computed_at)}: ${content.warning?.message ?? "the module hasn’t answered since."}`] : []),
  ];
  return (
    <div className="grid min-w-0 content-start gap-3">
      {body()}
      {options.note && (
        <p className="text-sm text-pretty text-muted-foreground" dir="auto">
          {options.note}
        </p>
      )}
      {said.length > 0 && (
        <ul className="grid gap-1 text-xs text-muted-foreground" data-testid="widget-notes">
          {said.map((text) => (
            <li key={text} className="flex items-start gap-1.5">
              <Info className="mt-px size-3.5 shrink-0" aria-hidden />
              <span className="min-w-0 text-pretty">{text}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
