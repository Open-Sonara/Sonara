"use client";

/**
 * Sonara Insights (Phase 43), W2: what the pages about what is played, taste and discovery are made of: a page whose request
 * may fail or be out of date, one card with the numbers people come for, sections, rows of facts, lists of music that play,
 * and one place that opens what is behind a number (`useBehind`).
 */
import type { UseQueryResult } from "@tanstack/react-query";
import { ArrowLeft, ChevronLeft, ChevronRight, Clock, Info, Loader2, Play, RotateCw } from "lucide-react";
import Link from "next/link";
import { createContext, type ReactNode, useContext, useId, useMemo, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, LoadingRegion } from "@/components/ui/states";
import { countUnit, formatValue } from "@/lib/insights/chart";
import { periodParts } from "@/lib/insights/period";
import type { Coverage, FilterNode, InsightsQuery, InsightsResult, Period, ResultWarning, Span } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import type { Compared, Drill, Figure } from "@/lib/insights/w2/types";
import { coverageText, numberOf, said, UNKNOWN } from "@/lib/insights/w2/words";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import { type Behind, BehindSheet } from "../behind/behind-sheet";
import { ResultChart, type ResultChartProps, Stat, type StatProps } from "../charts";
import { ExplainButton } from "../methodology";
import { useAddress } from "./use-address";

export const LINK = "rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** A link inside a sentence or under a section. */
export function TextLink({ href, children, className, label }: { href: string; children: ReactNode; className?: string; label?: string }) {
  return (
    <Link href={href} className={cn(LINK, className)} aria-label={label}>
      {children}
    </Link>
  );
}

/** A sentence whose name leads to its page. Without one, or when the sentence doesn't have the name, the sentence alone. */
export function Named({ text: sentence, name, href }: { text: string; name: string | null; href: string | null }) {
  const text = said(sentence);
  const at = name && href ? text.indexOf(name) : -1;
  if (at < 0) return <span dir="auto">{text}</span>;
  return (
    <>
      {text.slice(0, at)}
      <TextLink href={href!}>
        <bdi>{name}</bdi>
      </TextLink>
      {text.slice(at + name!.length)}
    </>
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

/** Pages that belong together, above what they show. */
export function PageTabs({ label, tabs, current }: { label: string; tabs: readonly { key: string; label: string; href: string }[]; current: string }) {
  return (
    <nav aria-label={label} className="min-w-0">
      <ul className="flex flex-wrap gap-1">
        {tabs.map((t) => (
          <li key={t.key}>
            <Link
              href={t.href}
              aria-current={t.key === current ? "page" : undefined}
              className={cn(
                "flex h-8 items-center rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
                t.key === current ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
              )}
            >
              {t.label}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}

// --- a page -------------------------------------------------------------------------------------------------------------------

function PageSkeleton({ label }: { label: string }) {
  return (
    <LoadingRegion label={label}>
      <div className="grid gap-8" aria-hidden>
        <Skeleton className="h-28 rounded-2xl" />
        <Skeleton className="h-72 rounded-2xl" />
        <Skeleton className="h-72 rounded-2xl" />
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

/** A label and the button that explains it. The button never stands alone on a line: it stays with the last word. */
export function Explained({ label, term }: { label: string; term?: string | null }) {
  if (!term) return label;
  const at = label.lastIndexOf(" ") + 1;
  return (
    <>
      {label.slice(0, at)}
      <span className="whitespace-nowrap">
        {label.slice(at)}
        <ExplainButton term={term} label={label} className="ml-0.5 align-middle" />
      </span>
    </>
  );
}

/** `term`: what the section counts, explained beside its title. */
export function Part({ title, term, description, actions, children, testId }: { title: string; term?: string; description?: ReactNode; actions?: ReactNode; children: ReactNode; testId?: string }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="grid min-w-0 grid-cols-1 content-start gap-3" data-testid={testId}>
      <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-4 gap-y-2">
        <div className="grid min-w-0 gap-0.5">
          <div className="flex min-w-0 items-center gap-0.5">
            <h3 id={id} className="min-w-0 text-base font-semibold tracking-tight">
              {title}
            </h3>
            {term && <ExplainButton term={term} label={title} />}
          </div>
          {description && <div className="max-w-2xl text-sm text-pretty text-muted-foreground">{description}</div>}
        </div>
        {actions && <div className="flex min-w-0 flex-wrap gap-2">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

/** Nothing was played in the days of a page: what to do about it, not only a statement. */
export function NoPlays({ period, children = "Choose other days to see what you played then." }: { period: Pick<Span, "kind">; children?: string }) {
  const address = useAddress();
  return (
    <EmptyState
      title="Nothing played in these days"
      description={children}
      action={
        period.kind === "lifetime" ? null : (
          <Button variant="outline" onClick={() => address.set(periodParts({ preset: "lifetime" }))}>
            Show all time
          </Button>
        )
      }
    />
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

/** The answer to the page's question in one sentence, before any number. */
export function Lead({ children, testId }: { children: ReactNode; testId?: string }) {
  return (
    <p className="max-w-3xl text-lg leading-snug font-medium text-pretty break-words" data-testid={testId}>
      {children}
    </p>
  );
}

/** Two things beside each other where there is room for both. */
export function Pair({ children }: { children: ReactNode }) {
  return (
    <div className="@container min-w-0">
      <div className="grid min-w-0 grid-cols-1 gap-x-6 gap-y-8 @2xl:grid-cols-2">{children}</div>
    </div>
  );
}

/** What the numbers of a page rest on: warnings, and how much is known. Said once, at the end of what it is about. */
export function Notes({ warnings = [], coverage = [], except = [], children }: { warnings?: readonly ResultWarning[]; coverage?: readonly (Coverage & { label?: string })[]; except?: readonly string[]; children?: ReactNode }) {
  const notes = [
    ...warnings.filter((w) => !except.includes(w.code)).map((w) => ({ key: w.code, text: w.message })),
    ...coverage.filter((c) => c.known < c.total).map((c) => ({ key: `coverage-${c.key}`, text: `${c.label ? `${c.label}: ` : ""}${c.label ? coverageText(c).replace(/^K/, "k") : coverageText(c)}.` })),
  ];
  if (notes.length === 0 && !children) return null;
  return (
    <ul className="grid gap-1 text-xs text-muted-foreground" aria-label="About these numbers" data-testid="insights-notes">
      {notes.map((n) => (
        <li key={n.key} className="flex items-start gap-1.5">
          <Info className="mt-px size-3.5 shrink-0" aria-hidden />
          <span className="text-pretty">{n.text}</span>
        </li>
      ))}
      {children && (
        <li className="flex items-start gap-1.5">
          <Info className="mt-px size-3.5 shrink-0" aria-hidden />
          <span className="text-pretty">{children}</span>
        </li>
      )}
    </ul>
  );
}

// --- what is behind a number -----------------------------------------------------------------------------------------------------

interface BehindPage {
  open: (title: string, question: InsightsQuery, drill: FilterNode | null, from?: string) => void;
  period: Period;
  filter: FilterNode | null;
}

const BehindContext = createContext<BehindPage | null>(null);

/** Around a page: one sheet for everything on it that opens. `filter`: what the whole page is narrowed to. */
export function BehindNumbers({ period, filter = null, children }: { period: Period; filter?: FilterNode | null; children: ReactNode }) {
  const [behind, setBehind] = useState<Behind | null>(null);
  const page = useMemo<BehindPage>(() => ({ open: (title, question, drill, from) => setBehind({ title, question, drill, from }), period, filter }), [period, filter]);
  return (
    <BehindContext.Provider value={page}>
      {children}
      {behind && <BehindSheet behind={behind} onClose={() => setBehind(null)} />}
    </BehindContext.Provider>
  );
}

export function useBehind() {
  const page = useContext(BehindContext);
  if (!page) throw new Error("useBehind needs BehindNumbers around the page");
  const { open, period, filter } = page;
  return {
    /** What the pages about taste and discovery send beside a number. */
    drill: (title: string, drill: Drill, from?: string) => open(title, { dataset: drill.dataset, metrics: ["plays"], period }, drill.filters, from),
    /** A mark of an answer of the engine. */
    row: (title: string, result: InsightsResult, drill: FilterNode | null, from?: string) => open(title, { ...(result.query as unknown as InsightsQuery), dataset: String(result.query.dataset ?? "listening") }, drill, from),
    /** Plays of the page's days that fit a filter. */
    plays: (title: string, drill: FilterNode | null, from?: string) => open(title, { dataset: "listening", metrics: ["plays"], period, filters: filter }, drill, from),
    /** The recordings a question of a number is about. */
    question: (title: string, question: Record<string, unknown>, from?: string) => open(title, question as unknown as InsightsQuery, null, from),
    period,
    filter,
  };
}

/** A number in a sentence or a row that opens what is behind it; plain text without a drill. */
export function Opens({ children, label, onOpen, className }: { children: ReactNode; label: string; onOpen: (() => void) | null; className?: string }) {
  if (!onOpen) return <span className={className}>{children}</span>;
  return (
    <button type="button" onClick={onOpen} aria-label={label} className={cn("min-h-6 cursor-pointer rounded-sm text-left underline decoration-muted-foreground/50 underline-offset-4 outline-none hover:decoration-current focus-visible:ring-2 focus-visible:ring-ring", className)}>
      {children}
    </button>
  );
}

// --- numbers ---------------------------------------------------------------------------------------------------------------------

export type KeyNumber = Pick<StatProps, "value" | "previous" | "percentages" | "estimated" | "missing" | "note" | "trend" | "onSelect" | "href"> & {
  key: string;
  label: string;
  unit: string;
  term?: string | null;
};

/** Where there is room, full rows; otherwise as many beside each other as fit. */
const COLUMNS: Readonly<Record<number, string>> = {
  1: "@md:grid-cols-1",
  2: "@md:grid-cols-2",
  3: "@md:grid-cols-3",
  4: "@xl:grid-cols-4",
  5: "@md:grid-cols-3 @4xl:grid-cols-5",
  6: "@md:grid-cols-3 @5xl:grid-cols-6",
};

/** The numbers people come for: one card, not one each. `comparison`: what `previous` is, said once. */
export function KeyNumbers({ items, comparison, note, testId }: { items: readonly KeyNumber[]; comparison?: InsightsResult["comparison"]; note?: ReactNode; testId?: string }) {
  const compared = comparison && items.some((i) => typeof i.previous === "number") ? comparison : null;
  return (
    <div className="@container grid min-w-0 gap-4 rounded-2xl border bg-card p-4 md:p-5" data-testid={testId}>
      <div className={cn("grid grid-cols-[repeat(auto-fill,minmax(min(100%,8.5rem),1fr))] gap-5", COLUMNS[items.length])}>
        {items.map(({ key, term, previous, missing = UNKNOWN, ...item }) => (
          <Stat
            key={key}
            bare
            className="row-span-2 grid-rows-subgrid"
            testId={`number-${key}`}
            labelEnd={term ? <ExplainButton term={term} label={item.label} /> : null}
            {...item}
            missing={missing}
            {...(compared && typeof previous === "number" ? { previous, previousLabel: "the period before" } : {})}
          />
        ))}
      </div>
      {(compared || note) && (
        <div className="grid gap-1 text-xs text-pretty text-muted-foreground">
          {compared && (
            <p>
              Compared with {compared.period.label}
              {compared.same_part ? ", up to the same day, because this period isn’t over." : "."}
            </p>
          )}
          {note && <div>{note}</div>}
        </div>
      )}
    </div>
  );
}

/** Figures of a page about listening as numbers of the card; those the server left out are left out. */
export function figureNumbers(figures: readonly Figure[], keys: readonly string[], options: { open?: (figure: Figure) => (() => void) | undefined; enough?: boolean; notes?: Record<string, ReactNode>; labels?: Record<string, string> } = {}): KeyNumber[] {
  return keys.flatMap((key): KeyNumber[] => {
    const f = figures.find((g) => g.key === key);
    if (!f) return [];
    const value = numberOf(f.value);
    return [
      {
        key,
        label: options.labels?.[key] ?? f.label,
        value,
        unit: f.unit === "count" ? countUnit("count", key) : f.unit,
        previous: f.previous === undefined ? undefined : numberOf(f.previous),
        percentages: options.enough,
        estimated: f.basis === "estimated",
        missing: value === null ? (f.note ?? undefined) : undefined,
        note: options.notes?.[key] ?? (value !== null ? (f.note ?? (f.coverage && f.coverage.known < f.coverage.total ? coverageText(f.coverage) : undefined)) : undefined),
        term: f.definition,
        onSelect: value ? options.open?.(f) : undefined,
      },
    ];
  });
}

/** A value with the one before, from the pages about taste and discovery. */
export function comparedNumber(key: string, label: string, unit: string, value: Compared, more: Partial<KeyNumber> = {}): KeyNumber {
  return { key, label, unit, value: value.value, previous: value.previous, percentages: value.percent !== null || value.change === null, ...more };
}

export interface Fact {
  key: string;
  label: string;
  value: ReactNode;
  note?: ReactNode;
  term?: string | null;
}

/** A number of the card as a row of facts. */
export function numberFact(n: KeyNumber): Fact {
  return { key: n.key, label: n.label, value: n.value === null ? (n.missing ?? UNKNOWN) : formatValue(n.value, n.unit, { noun: false }), note: n.note, term: n.term };
}

/** Numbers that matter less, as rows in one card. */
export function Facts({ items, label, testId }: { items: readonly Fact[]; label?: string; testId?: string }) {
  return (
    <div className="@container min-w-0 rounded-2xl border bg-card px-4 py-1.5 md:px-5" data-testid={testId}>
      <dl className="grid grid-cols-1 gap-x-10 @2xl:grid-cols-2" aria-label={label}>
        {items.map((f) => (
          <div key={f.key} className="grid min-w-0 grid-cols-[minmax(0,1fr)_fit-content(60%)] content-start gap-x-4 gap-y-0.5 border-b py-2.5 text-sm last:border-b-0 @2xl:nth-last-2:odd:border-b-0" data-testid={`fact-${f.key}`}>
            <dt className="min-w-0 self-center leading-6 break-words text-muted-foreground">
              <Explained label={f.label} term={f.term} />
            </dt>
            <dd className="flex min-h-6 min-w-0 items-center justify-end text-right font-medium break-words tabular-nums">
              <span className="min-w-0">{f.value}</span>
            </dd>
            {f.note && <dd className="col-span-2 text-xs text-pretty text-muted-foreground">{f.note}</dd>}
          </div>
        ))}
      </dl>
    </div>
  );
}

// --- charts --------------------------------------------------------------------------------------------------------------------------

/** An answer drawn without what the page says about it once. */
export function Chart({ result, options, ...props }: ResultChartProps) {
  const week = useInsightsStatus().data?.week_starts;
  const said = result && { ...result, coverage: [], warnings: [], basis: result.basis === "incomplete" ? ("measured" as const) : result.basis };
  return <ResultChart headingLevel={4} weekStarts={week} {...props} result={said} options={{ warnings: false, ...options }} />;
}

/** Opens the plays of a mark of a chart of an engine's answer. */
export function useOpenMark(result: InsightsResult, from: string) {
  const behind = useBehind();
  return (selection: { label: string; drill: unknown }) => {
    if (selection.drill) behind.row(selection.label, result, selection.drill as FilterNode, from);
  };
}

// --- lists of music ------------------------------------------------------------------------------------------------------------------------

export interface MusicRow {
  key: string;
  title: string;
  detail?: ReactNode;
  image?: string | null;
  /** null: it has no page (it isn't in the library). */
  href: string | null;
  /** At the end: "12 plays". */
  value?: ReactNode;
  /** Under the name: why it is here. */
  note?: ReactNode;
  onPlay?: (() => void) | null;
  /** What its button says it plays, when that isn't the row itself. */
  playLabel?: string;
  busy?: boolean;
  action?: ReactNode;
}

/** Two facts at the end of a row: one above the other, or in one line where the row is narrow and they stand under its name. */
export function Ends({ children }: { children: ReactNode }) {
  return <span className="flex flex-wrap gap-x-2.5 @md:grid">{children}</span>;
}

/** Rows of music with a picture, a name that leads to its page and a button that plays it. `rank`: numbered from there. */
export function MusicList({ rows, label, round = false, rank, busy, pictures = true, testId }: { rows: readonly MusicRow[]; label: string; round?: boolean; rank?: number; busy?: string | null; pictures?: boolean; testId?: string }) {
  const List = rank === undefined ? "ul" : "ol";
  return (
    <List className="@container grid min-w-0 gap-0.5 rounded-2xl border bg-card p-2" aria-label={label} data-testid={testId}>
      {rows.map((r, i) => (
        <li key={r.key} className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/50">
          {rank !== undefined && <span className="w-5 shrink-0 text-right text-xs text-muted-foreground tabular-nums">{rank + i}</span>}
          {pictures && <Artwork src={r.image} size={64} className="size-10" rounded={round ? "rounded-full" : "rounded-md"} sizes="40px" />}
          <div className="flex min-w-0 flex-1 flex-col gap-px @md:flex-row @md:items-center @md:gap-3">
            <div className="grid min-w-0 grid-cols-1 gap-px @md:flex-1">
              {r.href ? (
                <Link href={r.href} dir="auto" title={r.title} className="line-clamp-2 min-w-0 justify-self-start rounded-sm text-sm font-medium break-words outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                  {r.title}
                </Link>
              ) : (
                <span dir="auto" title={r.title} className="line-clamp-2 min-w-0 text-sm font-medium break-words">
                  {r.title}
                </span>
              )}
              {r.detail && <span className="line-clamp-3 min-w-0 text-xs break-words text-muted-foreground">{r.detail}</span>}
              {r.note && <span className="text-xs text-pretty text-muted-foreground">{r.note}</span>}
            </div>
            {r.value && <span className="text-xs text-muted-foreground tabular-nums @md:max-w-[45%] @md:shrink-0 @md:text-right">{r.value}</span>}
          </div>
          {r.action}
          {r.onPlay && <PlayButton label={r.playLabel ?? `Play ${r.title}`} onPlay={r.onPlay} busy={r.busy ?? busy === r.key} />}
        </li>
      ))}
    </List>
  );
}

export function PlayButton({ label, onPlay, busy = false }: { label: string; onPlay: () => void; busy?: boolean }) {
  return (
    <Button variant="ghost" size="icon" className="shrink-0 rounded-full text-muted-foreground" aria-label={label} disabled={busy} onClick={onPlay}>
      {busy ? <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden /> : <Play fill="currentColor" aria-hidden />}
    </Button>
  );
}

/** Links to the next and the previous rows of a list whose page is in the address. `focus`: where reading goes on. */
export function Pager({ page, size, next, href, focus }: { page: number; size: number; next: boolean; href: (page: number) => string; focus: () => void }) {
  if (page === 1 && !next) return null;
  const go = () => requestAnimationFrame(focus);
  return (
    <nav aria-label="Pages of this list" className="flex items-center gap-2">
      {page > 1 && (
        <Button asChild variant="outline" size="sm">
          <Link href={href(page - 1)} scroll={false} onClick={go}>
            <ChevronLeft aria-hidden /> Previous {size}
          </Link>
        </Button>
      )}
      {next && (
        <Button asChild variant="outline" size="sm">
          <Link href={href(page + 1)} scroll={false} onClick={go}>
            Next {size} <ChevronRight aria-hidden />
          </Link>
        </Button>
      )}
    </nav>
  );
}
