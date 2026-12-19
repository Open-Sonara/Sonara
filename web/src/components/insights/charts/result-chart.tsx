"use client";

/** ResultChart: an answer of the query engine drawn as the type somebody picked, or the reason why it can't be. */
import { CircleSlash } from "lucide-react";
import { useMemo } from "react";
import { canAdd, type ChartData, type ChartType, fromResult, type FromResultOptions, type InsightsResult, sumBefore, unitOf, type WeekStart } from "@/lib/insights/chart";
import { BarChart } from "./bar-chart";
import { CalendarHeatmap } from "./calendar-heatmap";
import type { ChartProps, ChartState } from "./chart-frame";
import { Donut } from "./donut";
import { Heatmap } from "./heatmap";
import { Histogram } from "./histogram";
import { AreaChart, LineChart } from "./line-chart";
import { Progress } from "./progress";
import { RadarChart } from "./radar-chart";
import { RankingTable, type RankingTableProps } from "./ranking-table";
import { Sankey } from "./sankey";
import { ScatterPlot } from "./scatter-plot";
import { StackedBars } from "./stacked-bars";
import { Stat } from "./stat";
import { TimelineChart } from "./timeline-chart";
import { Treemap } from "./treemap";

export interface ResultChartProps extends Omit<ChartProps, "data"> {
  type: ChartType;
  /** null while the answer is on its way (with `state={{ kind: "loading" }}`). */
  result: InsightsResult | null;
  options?: Omit<FromResultOptions, "type">;
  weekStarts?: WeekStart;
  /** Histogram: the unit of the ranges. */
  rangeUnit?: string;
  /** RankingTable: where names lead. */
  href?: RankingTableProps["href"];
}

/** The numbers of a "stat" answer: one per measure, or the sum and course of one over time. */
function Stats({ data, title, ...props }: { data: ChartData | null } & Omit<ResultChartProps, "type" | "result">) {
  const { state, onSelect, actions, bare, className, testId } = props;
  const time = data?.axis === "time";
  if (!data || time || data.series.length <= 1) {
    const s = data?.series[0];
    const p = time ? undefined : s?.points[0];
    const points = data && canAdd(data) ? (s?.points ?? []) : [];
    const known = points.filter((q) => q.value !== null);
    const compared = s?.points.some((q) => q.previous !== undefined);
    const value = time ? (data?.total ?? (known.length ? known.reduce((sum, q) => sum + q.value!, 0) : null)) : (p?.value ?? null);
    return (
      <Stat
        label={title}
        value={value}
        unit={s?.unit ?? data?.unit ?? "count"}
        {...(compared ? { previous: time ? (data?.totalBefore !== undefined ? data.totalBefore : sumBefore(points)) : (p?.previous ?? null), previousLabel: data?.previousLabel, percentages: data?.percentages } : {})}
        estimated={p?.estimated ?? (time && s?.points.some((q) => q.estimated))}
        missing={p?.missing}
        note={data?.notes?.join(" · ") || undefined}
        trend={time ? s?.points : undefined}
        state={state}
        onSelect={onSelect && s && p ? () => onSelect({ series: s, point: p, label: title, drill: p.drill ?? null }) : undefined}
        actions={actions}
        bare={bare}
        className={className}
        testId={testId}
      />
    );
  }
  return (
    <div className="ins-chart grid content-start gap-3" data-testid={testId}>
      {actions && (
        <div className="flex min-w-0 items-start gap-2">
          <p className="min-w-0 flex-1 text-sm font-semibold break-words">{title}</p>
          <div className="ins-screen shrink-0">{actions}</div>
        </div>
      )}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,11rem),1fr))] gap-3">
        {data.series.map((s) => (
          <Stats key={s.key} {...props} actions={undefined} testId={undefined} title={s.label} data={{ ...data, series: [s], notes: [] }} />
        ))}
      </div>
      {data.notes && data.notes.length > 0 && <p className="text-xs text-muted-foreground">{data.notes.join(" · ")}</p>}
    </div>
  );
}

/** What the answer itself says about being shown: percentages of hardly any plays aren't. */
function stateOf(result: InsightsResult | null, data: ChartData | null): ChartState | null {
  const little = result?.warnings?.find((w) => w.code === "too_little_data");
  return little && data && ["percent", "score", "share"].includes(unitOf(data.unit)) ? { kind: "not_enough", why: little.message } : null;
}

export function ResultChart({ type, result, options, weekStarts, rangeUnit, href, ...given }: ResultChartProps) {
  const { absent, previousLabel, metric, warnings } = options ?? {};
  const made = useMemo(() => (result ? fromResult(result, { type, absent, previousLabel, metric, warnings, weekStarts }) : null), [result, type, absent, previousLabel, metric, warnings, weekStarts]);
  if (made && !made.ok) {
    const Heading = given.headingLevel === null ? "p" : (`h${given.headingLevel ?? 3}` as "h3");
    return (
      <section className={`ins-chart grid min-w-0 content-start gap-3 ${given.bare ? "" : "rounded-2xl border bg-card p-4 md:p-5"} ${given.className ?? ""}`} data-state="refused" data-testid={given.testId}>
        <div className="flex min-w-0 items-start gap-2">
          <Heading className="min-w-0 flex-1 text-sm font-semibold break-words">{given.title}</Heading>
          {given.actions && <div className="ins-screen shrink-0">{given.actions}</div>}
        </div>
        <div className="flex items-start gap-2 rounded-lg border border-dashed px-4 py-3 text-sm">
          <CircleSlash className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <p>{made.reason}</p>
        </div>
      </section>
    );
  }
  const data = made?.ok ? made.data : null;
  // Why there is nothing, where the answer knows: it was before their first play, or the plays are only kept as sums.
  const nothing = result?.warnings?.find((w) => (w.code === "before_history" && result.rows.length === 0) || w.code === "summarized")?.message;
  const props = { ...given, state: given.state ?? stateOf(result, data), emptyText: given.emptyText ?? nothing };
  switch (type) {
    case "stat":
      return <Stats {...props} data={data} />;
    case "line":
      return <LineChart {...props} data={data} weekStarts={weekStarts} />;
    case "area":
      return <AreaChart {...props} data={data} weekStarts={weekStarts} />;
    case "bar":
      return <BarChart {...props} data={data} weekStarts={weekStarts} />;
    case "column":
      return <BarChart {...props} data={data} weekStarts={weekStarts} orientation="vertical" />;
    case "stacked":
      return <StackedBars {...props} data={data} weekStarts={weekStarts} />;
    case "donut":
      return <Donut {...props} data={data} />;
    case "scatter":
      return <ScatterPlot {...props} data={data} />;
    case "histogram":
      return <Histogram {...props} data={data} rangeUnit={rangeUnit} />;
    case "heatmap":
      return <Heatmap {...props} data={data} weekStarts={weekStarts} />;
    case "calendar":
      return <CalendarHeatmap {...props} data={data} weekStarts={weekStarts} />;
    case "treemap":
      return <Treemap {...props} data={data} />;
    case "radar":
      return <RadarChart {...props} data={data} />;
    case "sankey":
      return <Sankey {...props} data={data} />;
    case "table":
      return <RankingTable {...props} data={data} href={href} numbered={!result || result.rows.some((r) => typeof r.rank === "number")} />;
    case "timeline":
      return <TimelineChart {...props} data={data} />;
    case "progress":
      return <Progress {...props} data={data} />;
  }
}
