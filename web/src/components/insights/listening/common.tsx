"use client";

/**
 * Sonara Insights (Phase 43), W1: what the pages about listening share: the states of an answer, what to know about its
 * numbers, names that lead into the library, and what opens behind a number or a mark.
 */
import { ArrowLeft, Info } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useState } from "react";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import type { ChartSelection, ChartType } from "@/lib/insights/chart";
import { both } from "@/lib/insights/filters";
import type { Coverage, FilterNode, InsightsQuery, InsightsResult, ResultKey, ResultWarning } from "@/lib/insights/types";
import { useInsightsQuery, useInsightsStatus } from "@/lib/insights/use-insights";
import { NOT_HERE } from "@/lib/insights/w1/offline";
import type { PageAnswer } from "@/lib/insights/w1/use-page";
import { addressOf } from "@/lib/insights/w1/words";
import { useOpener } from "@/components/ui/use-focus-return";
import { formatCount, formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";
import { type Behind, BehindSheet } from "../behind/behind-sheet";
import { ResultChart } from "../charts";
import { NotHere } from "../offline/answers-from";
import { AnswerNotes } from "../parts";

export const LINK = "rounded-sm outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring";
export const TEXT_LINK = "rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";
/** A number that opens what is behind it. */
export const NUMBER = "-mx-1 cursor-pointer rounded-md px-1 underline decoration-transparent underline-offset-4 outline-none hover:decoration-current focus-visible:ring-2 focus-visible:ring-ring";

const PLACES: Record<string, string> = { artist: "/artists/", album: "/albums/", genre: "/genres/", track: "/tracks/", playlist: "/playlists/", collection: "/collections/", work: "/compositions/", session: "/insights/listening/sessions/" };

/** Where a name leads; null for what isn't in the library (its key says so: `x:`, `s:`). */
export function placeOf(entity: string | null | undefined, id: string | null | undefined): string | null {
  if (!id || !entity || /^[xs]:/.test(id)) return null;
  if (entity === "day") return `/insights/history${addressOf({ from: id, to: id })}`;
  return PLACES[entity] ? `${PLACES[entity]}${id.replace(/^t:/, "")}` : null;
}

/** A name, as a link where there's something to open. */
export function Named({ entity, name, className }: { entity: string | null | undefined; name: Pick<ResultKey, "id" | "label">; className?: string }) {
  const href = placeOf(entity, name.id);
  return href ? (
    <Link href={href} className={cn(LINK, className)} dir="auto" title={name.label}>
      {name.label}
    </Link>
  ) : (
    <span className={className} dir="auto" title={name.label}>
      {name.label}
    </span>
  );
}

/** Draws an answer once it's there. What was there before stays, dimmed, while another question loads. */
export function Answered<T>({ answer, title, rows = 4, placeholder, children }: { answer: PageAnswer<T>; title: string; rows?: number; placeholder?: ReactNode; children: (data: T) => ReactNode }) {
  if (answer.data !== undefined)
    return (
      <div aria-busy={answer.refreshing || undefined} className={cn("grid min-w-0 grid-cols-1 content-start gap-3 transition-opacity motion-reduce:transition-none", answer.refreshing && "opacity-60")}>
        {children(answer.data)}
      </div>
    );
  if (answer.heavy) return <EmptyState icon={Info} title="This takes too long to count while you wait" description="Choose a shorter period or fewer filters." />;
  if (answer.error === NOT_HERE) return <NotHere />;
  if (answer.error) return <ErrorState error={answer.error} title={`Couldn’t load ${title}`} onRetry={answer.retry} />;
  return <LoadingRegion label={`Loading ${title}`}>{placeholder ?? <ListSkeleton rows={rows} />}</LoadingRegion>;
}

/** Small print: what the numbers rest on. */
export function SmallPrint({ notes, label = "About these numbers" }: { notes: readonly string[]; label?: string }) {
  const said = [...new Set(notes)];
  if (said.length === 0) return null;
  return (
    <ul className="grid gap-1 text-xs text-muted-foreground" aria-label={label} data-testid="insights-notes">
      {said.map((note) => (
        <li key={note} className="flex items-start gap-1.5">
          <Info className="mt-px size-3.5 shrink-0" aria-hidden />
          <span className="min-w-0 text-pretty">{note}</span>
        </li>
      ))}
    </ul>
  );
}

/** "Known for 812 of 1,204 plays, recorded since 3 Dec 2026". */
export function coverageText(coverage: Coverage, name?: string): string {
  return `${name ? `${name} is known` : "Known"} for ${formatCount(coverage.known)} of ${formatCount(coverage.total)} ${coverage.of}${coverage.since ? `, recorded since ${formatDay(coverage.since)}` : ""}.`;
}

export const warningTexts = (warnings: readonly ResultWarning[], except: readonly string[] = []) => warnings.filter((w) => !except.includes(w.code)).map((w) => w.message);

// --- behind a number ------------------------------------------------------------------------------------------------------

/** Where a question is best looked at: steps of time as bars, names as a list. */
export function drawnAs(result: InsightsResult | null | undefined, query: InsightsQuery): ChartType {
  const column = result?.columns.find((c) => c.key === query.dimensions?.[0]);
  if (!column) return query.dimensions?.length ? "table" : "stat";
  if (column.type === "time" || column.type === "cyclic" || column.type === "bucket") return "column";
  return "table";
}

export interface Asked {
  title: string;
  question: InsightsQuery;
  /** One line under the title: what the number is. */
  about?: string | null;
}

/** What a number is made of: its question, drawn. A mark of it opens the recordings. */
export function QuestionSheet({ asked, onClose }: { asked: Asked; onClose: () => void }) {
  const back = useOpener();
  const status = useInsightsStatus().data;
  const answer = useInsightsQuery(asked.question);
  const [behind, setBehind] = useState<Behind | null>(null);
  const type = drawnAs(answer.result, asked.question);
  const entity = answer.result?.columns.find((c) => c.key === asked.question.dimensions?.[0])?.entity;
  const open = (s: ChartSelection) => setBehind({ title: s.label, question: asked.question, drill: s.drill as FilterNode | null, from: asked.title });
  return (
    <Sheet open onOpenChange={(next) => !next && onClose()}>
      <SheetContent className="gap-0 data-[side=right]:w-full data-[side=right]:sm:max-w-xl" onCloseAutoFocus={back} data-testid="insights-question">
        <SheetHeader className="pr-12">
          <SheetTitle>{asked.title}</SheetTitle>
          <SheetDescription className="text-pretty">{asked.about || "What this number is made of."}</SheetDescription>
        </SheetHeader>
        <div className="grid min-h-0 flex-1 content-start gap-3 overflow-y-auto overscroll-contain px-4 pb-6">
          <ResultChart
            type={type}
            result={answer.result ?? null}
            title={answer.result?.columns[0]?.label ?? asked.title}
            headingLevel={3}
            bare
            height={260}
            weekStarts={status?.week_starts}
            href={entity && type === "table" ? (p) => placeOf(entity, p.key) : undefined}
            onSelect={open}
            state={answer.state === "error" || answer.state === "too_heavy" ? { kind: "error", error: answer.error, onRetry: answer.retry } : !answer.result || answer.refreshing ? { kind: "loading" } : undefined}
            options={{ warnings: false }}
          />
          {answer.result && <AnswerNotes result={answer.result} />}
          {asked.question.dataset === "listening" && (
            <Button variant="outline" className="justify-self-start" onClick={() => setBehind({ title: asked.title, question: asked.question, drill: null })}>
              Show the recordings
            </Button>
          )}
        </div>
        {behind && <BehindSheet behind={behind} onClose={() => setBehind(null)} />}
      </SheetContent>
    </Sheet>
  );
}

/** Opens what is behind a number or a mark; `sheets` has to be somewhere on the page. */
export function useBehind(): { ask: (asked: Asked) => void; open: (behind: Behind) => void; sheets: ReactNode } {
  const [asked, setAsked] = useState<Asked | null>(null);
  const [behind, setBehind] = useState<Behind | null>(null);
  return {
    ask: setAsked,
    open: setBehind,
    sheets: (
      <>
        {asked && <QuestionSheet asked={asked} onClose={() => setAsked(null)} />}
        {behind && <BehindSheet behind={behind} onClose={() => setBehind(null)} />}
      </>
    ),
  };
}

/** The plays of a mark in the history, with the page's own filter. */
export function historyHref(question: Pick<InsightsQuery, "period" | "filters">, drill: FilterNode | null = null): string {
  return `/insights/history${addressOf(question.period ?? null, both(question.filters, drill))}`;
}

/** A heading with its quiet line and what stands beside it, as the Statistics page has them. */
export function Section({ title, description, actions, children, testId, className }: { title: string; description?: ReactNode; actions?: ReactNode; children: ReactNode; testId?: string; className?: string }) {
  return (
    <section className={cn("grid min-w-0 grid-cols-1 content-start gap-3 print:break-inside-avoid", className)} aria-label={title} data-testid={testId}>
      <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-4 gap-y-2">
        <div className="grid min-w-0 gap-0.5">
          <h2 className="text-base font-semibold tracking-tight text-balance">{title}</h2>
          {description && <div className="max-w-prose text-xs text-pretty text-muted-foreground">{description}</div>}
        </div>
        {actions && <div className="flex max-w-full flex-wrap items-center gap-2 *:max-w-full">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

/** The next page of a list, and where it got to for people who can't see the rows appear. */
export function MoreRows({ more, shown, noun }: { more: { load: () => void; loading: boolean; error: unknown } | null; shown: number; noun: string }) {
  if (!more) return null;
  return (
    <div className="grid justify-items-start gap-2">
      {Boolean(more.error) && (
        <p role="alert" className="text-sm text-destructive">
          {errorMessage(more.error, `Couldn’t load more ${noun}.`)}
        </p>
      )}
      <Button variant="outline" onClick={more.load} disabled={more.loading} data-testid="insights-more">
        {more.loading ? "Loading…" : `Show more ${noun}`}
      </Button>
      <p className="sr-only" role="status">
        {formatCount(shown)} {noun} shown.
      </p>
    </div>
  );
}

/** Back to the page a page belongs to, with the period it was opened with. */
export function BackLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <div>
      <Button asChild variant="ghost" size="sm" className="-ml-2">
        <Link href={href}>
          <ArrowLeft aria-hidden /> {children}
        </Link>
      </Button>
    </div>
  );
}
