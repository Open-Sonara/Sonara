"use client";

/**
 * Sonara Insights (Phase 43): what the pages about the library and the server are made of: a page whose one request may
 * fail or be out of date, sections that each have a state of their own, a card of numbers, and rows of facts. The charts
 * are the kit's (`../charts`).
 */
import type { UseQueryResult } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, CircleHelp, Clock, RotateCw } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useId } from "react";
import { Segmented } from "@/components/settings/storage/storage-parts";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState, LoadingRegion } from "@/components/ui/states";
import { countUnit, fromResult } from "@/lib/insights/chart";
import type { InsightsResult, Unit } from "@/lib/insights/types";
import { useDataset, useInsightsStatus } from "@/lib/insights/use-insights";
import type { InsightsSection } from "@/lib/insights/w3/types";
import { coverageText, plural, UNKNOWN } from "@/lib/insights/w3/words";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { type ChartProps, ResultChart, type ResultChartProps, StackedBars, Stat, type StatProps } from "../charts";
import { ExplainButton } from "../methodology";

export const LINK = "rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** A link inside a sentence, or a row of them under a section. */
export function TextLink({ href, children, className }: { href: string; children: ReactNode; className?: string }) {
  return (
    <Link href={href} className={cn(LINK, className)}>
      {children}
    </Link>
  );
}

/** Back to the page a list or a detail belongs to. */
export function BackLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="flex min-h-6 w-fit items-center gap-1 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
      <ArrowLeft className="size-4 shrink-0" aria-hidden /> <span className="sr-only">Back to </span>
      {children}
    </Link>
  );
}

// --- a page ---------------------------------------------------------------------------------------------------------------

function PageSkeleton({ label }: { label: string }) {
  return (
    <LoadingRegion label={label}>
      <div className="grid gap-8" aria-hidden>
        <Skeleton className="h-28 rounded-2xl" />
        <Skeleton className="h-80 rounded-2xl" />
        <div className="grid gap-4 lg:grid-cols-2">
          <Skeleton className="h-56 rounded-2xl" />
          <Skeleton className="h-56 rounded-2xl" />
        </div>
      </div>
    </LoadingRegion>
  );
}

/** "Out of date: from …", when newer numbers couldn't be had. */
export function OutOfDate({ since, onRetry }: { since: string | number | null; onRetry: () => void }) {
  const at = typeof since === "number" ? new Date(since).toISOString() : since;
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground" role="status" data-testid="insights-out-of-date">
      <Clock className="size-4 shrink-0" aria-hidden />
      {at ? (
        <span>
          Out of date: from <time dateTime={at}>{formatDateTime(at)}</time>
        </span>
      ) : (
        <span>Out of date</span>
      )}
      <Button variant="outline" size="xs" onClick={onRetry}>
        <RotateCw aria-hidden /> Try again
      </Button>
    </div>
  );
}

/** Draws a page once its answer is there. While another period loads, the numbers from before stay, dimmed. */
export function PageBody<T>({ query, title, children }: { query: UseQueryResult<T, unknown>; title: string; children: (data: T) => ReactNode }) {
  const retry = () => void query.refetch();
  if (query.data === undefined) return query.isError ? <ErrorState error={query.error} title={`Couldn’t load ${title}`} onRetry={retry} /> : <PageSkeleton label={`Loading ${title}`} />;
  return (
    <div aria-busy={query.isPlaceholderData || undefined} className={cn("grid min-w-0 grid-cols-1 content-start gap-8 transition-opacity motion-reduce:transition-none", query.isPlaceholderData && "opacity-60")}>
      {query.isError && <OutOfDate since={query.dataUpdatedAt} onRetry={retry} />}
      {children(query.data)}
    </div>
  );
}

// --- a part of it ------------------------------------------------------------------------------------------------------------

export interface PartProps {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  testId?: string;
}

export function Part({ title, description, actions, children, testId }: PartProps) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="grid min-w-0 grid-cols-1 content-start gap-3" data-testid={testId}>
      <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-4 gap-y-2">
        <div className="grid min-w-0 gap-0.5">
          <h3 id={id} className="text-base font-semibold tracking-tight">
            {title}
          </h3>
          {description && <div className="max-w-2xl text-sm text-pretty text-muted-foreground">{description}</div>}
        </div>
        {actions && <div className="flex min-w-0 flex-wrap gap-2">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

/** One sentence instead of numbers: there is nothing, and why. */
export function Quiet({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <div className="rounded-xl border border-dashed px-4 py-3 text-sm text-pretty text-muted-foreground" data-testid={testId}>
      {children}
    </div>
  );
}

/** A section of an answer with whatever state it is in. `title`: what couldn't be read, "the cache". */
export function SectionBody<T>({ section, title, onRetry, children }: { section: InsightsSection<T>; title: string; onRetry: () => void; children: (data: T) => ReactNode }) {
  if (section.data !== null && (section.status === "ok" || section.status === "stale"))
    return (
      <>
        {section.status === "stale" && <OutOfDate since={section.as_of} onRetry={onRetry} />}
        {children(section.data)}
      </>
    );
  if (section.status === "unavailable")
    return (
      <div role="alert" className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-destructive/30 bg-destructive/5 px-4 py-3 text-sm">
        <AlertTriangle className="size-4 shrink-0 text-destructive" aria-hidden />
        <p className="min-w-0 flex-1 basis-48">
          <span className="font-medium">Couldn’t load {title}.</span> {section.message}
        </p>
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RotateCw aria-hidden /> Try again
        </Button>
      </div>
    );
  return <Quiet>{section.message ?? (section.status === "not_allowed" ? "Your role doesn’t include this." : "Nothing was recorded in this period.")}</Quiet>;
}

export function SectionPart<T>({ section, name, onRetry, children, ...part }: Omit<PartProps, "children"> & { section: InsightsSection<T>; name: string; onRetry: () => void; children: (data: T) => ReactNode }) {
  return (
    <Part {...part}>
      <SectionBody section={section} title={name} onRetry={onRetry}>
        {children}
      </SectionBody>
    </Part>
  );
}

// --- numbers -------------------------------------------------------------------------------------------------------------------

/** A measure of a dataset, for what its own sentence says. */
export interface Measure {
  dataset: string;
  metric: string;
}

/**
 * What a number means: its term in "How this is calculated", or, for what only these pages count, the sentence that comes
 * with the measure. Nothing when there is neither.
 */
export function Explain({ term, label }: { term?: string | Measure | null; label: string }) {
  if (!term) return null;
  return typeof term === "string" ? <ExplainButton term={term} label={label} /> : <MeasureSentence {...term} label={label} />;
}

function MeasureSentence({ dataset, metric, label }: Measure & { label: string }) {
  const sentence = useDataset(dataset)?.metrics.find((m) => m.key === metric)?.description;
  if (!sentence) return null;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button type="button" variant="ghost" size="icon-xs" className="text-muted-foreground" aria-label={`What “${label}” means`}>
          <CircleHelp aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 max-w-[calc(100vw-2rem)] text-pretty" aria-label={label}>
        {sentence}
      </PopoverContent>
    </Popover>
  );
}

export type KeyNumber = Pick<StatProps, "value" | "previous" | "previousLabel" | "percentages" | "estimated" | "missing" | "note" | "trend" | "good" | "href"> & {
  key: string;
  label: string;
  unit: Unit;
  term?: string | Measure | null;
  /** The earlier period in full; the card says it once. `nothingIn`: it has no numbers, and no warning says why. */
  comparedWith?: string;
  nothingIn?: string;
};

function KeyStat({ item }: { item: KeyNumber }) {
  const { key, term, label, value, unit, previous, previousLabel, percentages, estimated, missing = UNKNOWN, note, trend, good, href } = item;
  return (
    <Stat
      bare
      className="row-span-2 grid-rows-subgrid"
      testId={`number-${key}`}
      labelEnd={<Explain term={term} label={label} />}
      {...{ label, value, unit, previous, previousLabel, percentages, estimated, missing, note, trend, good, href }}
    />
  );
}

/** Where there is room, full rows; otherwise as many beside each other as fit. */
const COLUMNS: Readonly<Record<number, string>> = {
  1: "@md:grid-cols-1",
  2: "@md:grid-cols-2",
  3: "@md:grid-cols-3",
  4: "@xl:grid-cols-4",
  5: "@md:grid-cols-3 @4xl:grid-cols-5",
  6: "@md:grid-cols-3 @5xl:grid-cols-6",
};

/** The numbers people come for: one card, not one each. `again`: a card above already says which period they're compared with. */
export function KeyNumbers({ items, note, testId, again = false }: { items: readonly KeyNumber[]; note?: ReactNode; testId?: string; again?: boolean }) {
  const compared = again ? undefined : items.find((i) => i.comparedWith)?.comparedWith;
  const nothing = again || compared ? undefined : items.find((i) => i.nothingIn)?.nothingIn;
  return (
    <div className="@container grid min-w-0 gap-4 rounded-2xl border bg-card p-4 md:p-5" data-testid={testId}>
      <div className={cn("grid grid-cols-[repeat(auto-fill,minmax(min(100%,8.5rem),1fr))] gap-5", COLUMNS[items.length])}>
        {items.map((item) => (
          <KeyStat key={item.key} item={item} />
        ))}
      </div>
      {(note || compared || nothing) && (
        <div className="grid gap-1 text-xs text-pretty text-muted-foreground">
          {compared && <p>Compared with {compared}.</p>}
          {nothing && <p>There are no numbers for {nothing} to compare with.</p>}
          {note && <div>{note}</div>}
        </div>
      )}
    </div>
  );
}

const numeric = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** The whole of an answer as numbers, with what they were before. Measures the answer doesn't have are left out. */
export function numbersOf(
  result: InsightsResult,
  metrics: readonly string[],
  options: { labels?: Record<string, string>; good?: Readonly<Record<string, "up" | "down">>; href?: (metric: string) => string | null; notes?: Record<string, ReactNode>; coverage?: boolean } = {},
): KeyNumber[] {
  // Nothing is known of the earlier period: the answer's warning says so once, instead of every number
  const compared = result.comparison && metrics.some((m) => numeric(result.totals[m]?.previous) !== null) ? result.comparison : null;
  const unknown = result.comparison && !compared && !result.warnings.some((w) => w.code.startsWith("comparison_")) ? result.comparison.period.label : undefined;
  return metrics.flatMap((key): KeyNumber[] => {
    const column = result.columns.find((c) => c.kind === "metric" && c.key === key);
    const value = result.totals[key];
    if (!column || !value) return [];
    const known = options.coverage === false ? undefined : result.coverage.find((c) => c.key === key && c.known < c.total);
    return [
      {
        key,
        label: options.labels?.[key] ?? column.label,
        value: numeric(value.value),
        // The label says what is counted.
        unit: column.unit === "count" ? "count" : countUnit(column.unit, key, result.currency),
        ...(compared && value.previous !== undefined
          ? { previous: numeric(value.previous), previousLabel: result.query.compare === "year_before" ? "the year before" : "the period before", comparedWith: compared.period.label, percentages: compared.enough_data !== false }
          : {}),
        nothingIn: unknown,
        estimated: column.basis === "estimated",
        note: options.notes?.[key] ?? (known ? coverageText(known) : undefined),
        good: options.good?.[key],
        href: options.href?.(key),
        // A count says what it is; a rate, an average and an estimate don't.
        term: column.definition ?? (column.additive && column.basis !== "estimated" ? null : { dataset: String(result.query.dataset), metric: key }),
      },
    ];
  });
}

/** What the answer says about itself once for all the charts made from it ("recorded since …"). */
export function Warnings({ result, except = [] }: { result: InsightsResult; except?: readonly string[] }) {
  const said = result.warnings.filter((w) => !except.includes(w.code));
  if (said.length === 0) return null;
  // "The period starts before Sonara recorded this" is a riddle without the day it began
  const days = result.coverage.find((c) => c.of === "days" && c.since);
  const write = (w: (typeof said)[number]) => (w.code === "before_recording" && days?.since ? `Recorded since ${formatDay(days.since)}, so ${formatCount(days.known)} of ${plural(days.total, "day")} count.` : w.message);
  return (
    <ul className="grid gap-1 text-xs text-pretty text-muted-foreground" aria-label="About these numbers" data-testid="insights-warnings">
      {said.map((w) => (
        <li key={w.code}>{write(w)}</li>
      ))}
    </ul>
  );
}

// --- charts -------------------------------------------------------------------------------------------------------------------------

/** An answer without what the page already said about it. */
export const unsaid = <T extends NonNullable<ResultChartProps["result"]>>(result: T): T => ({ ...result, coverage: [], warnings: [], basis: result.basis === "incomplete" ? "measured" : result.basis });

/** A chart inside a section. The page says how much is known once, so its charts don't. */
export function Chart({ result, options, said = true, ...props }: ResultChartProps & { said?: boolean }) {
  const week = useInsightsStatus().data?.week_starts;
  return <ResultChart headingLevel={4} weekStarts={week} {...props} result={result && said ? unsaid(result) : result} options={{ warnings: !said, ...options }} />;
}

/** Measures that add up to one whole (counted and estimated), step by step: the parts are measures, not a second grouping. */
export function StackedMeasures({ result, title, height, ...props }: Omit<ChartProps, "data" | "state"> & { result: InsightsResult }) {
  const week = useInsightsStatus().data?.week_starts;
  const made = fromResult(unsaid(result), { type: "column", warnings: false });
  if (!made.ok) return <Quiet>{made.reason}</Quiet>;
  return <StackedBars headingLevel={4} title={title} height={height} weekStarts={week} data={made.data} {...props} />;
}

/** Charts side by side where there's room for both. */
export function Pair({ children }: { children: ReactNode }) {
  return <div className="grid min-w-0 grid-cols-1 gap-4 xl:grid-cols-2">{children}</div>;
}

/** Which way to look at the same numbers. They are one whole each, so there is always one at a time. */
export function ViewChoice<T extends string>({ label = "Shown by", value, options, onChange, testId }: { label?: string; value: T; options: { value: T; label: string }[]; onChange: (value: T) => void; testId?: string }) {
  return <Segmented label={label} value={value} options={options} onChange={onChange} testId={testId} />;
}

/** What went wrong, how often, and what can be done about it. */
export interface Reason {
  key: string;
  label: string;
  advice?: ReactNode;
  /** "2 downloads". */
  count: string;
  href?: string | null;
}

export function Reasons({ items, label }: { items: readonly Reason[]; label?: string }) {
  return (
    <ul className="min-w-0 divide-y rounded-2xl border bg-card px-4 md:px-5" aria-label={label}>
      {items.map((r) => (
        <li key={r.key} className="flex min-w-0 items-start justify-between gap-4 py-3 text-sm" data-testid={`reason-${r.key}`}>
          <div className="grid min-w-0 gap-0.5">
            <span className="font-medium break-words">{r.label}</span>
            {r.advice && <div className="max-w-xl text-pretty break-words text-muted-foreground">{r.advice}</div>}
          </div>
          <span className="flex min-h-6 shrink-0 items-center tabular-nums">
            {r.href ? (
              <TextLink href={r.href}>
                <span className="sr-only">{r.label}: </span>
                {r.count}
              </TextLink>
            ) : (
              r.count
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

// --- facts ------------------------------------------------------------------------------------------------------------------------------

export interface Fact {
  key: string;
  label: string;
  value: ReactNode;
  note?: ReactNode;
  term?: string | Measure | null;
  /** The value opens this. */
  href?: string | null;
}

/** Numbers that matter less, as rows in one card. */
export function Facts({ items, label, testId }: { items: readonly Fact[]; label?: string; testId?: string }) {
  return (
    <div className="@container min-w-0 rounded-2xl border bg-card px-4 py-1.5 md:px-5" data-testid={testId}>
      <dl className="grid grid-cols-1 gap-x-10 @2xl:grid-cols-2" aria-label={label}>
        {items.map((f) => (
          <div key={f.key} className="grid min-w-0 content-start gap-0.5 border-b py-2.5 last:border-b-0 @2xl:nth-last-2:odd:border-b-0" data-testid={`fact-${f.key}`}>
            <div className="flex min-w-0 items-start justify-between gap-4 text-sm">
              <dt className="flex min-h-6 min-w-0 items-center gap-0.5">
                <span className="min-w-0 break-words">{f.label}</span>
                <Explain term={f.term} label={f.label} />
              </dt>
              <dd className="flex min-h-6 max-w-[60%] shrink-0 items-center text-right font-medium break-words tabular-nums">
                {f.href ? (
                  <Link href={f.href} className={cn(LINK, "underline-offset-4")} aria-label={typeof f.value === "string" ? `${f.value}: ${f.label}` : undefined}>
                    {f.value}
                  </Link>
                ) : (
                  <span className="min-w-0">{f.value}</span>
                )}
              </dd>
            </div>
            {f.note && <dd className="text-xs text-pretty text-muted-foreground">{f.note}</dd>}
          </div>
        ))}
      </dl>
    </div>
  );
}
