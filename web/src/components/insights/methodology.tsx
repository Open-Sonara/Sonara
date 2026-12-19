"use client";

/**
 * Sonara Insights (Phase 43): "How this is calculated": every term in one sentence, with this server's and your own values in
 * it (`GET /insights/methodology`), and under them the numbers that are about one thing only and explain themselves there
 * (`description` of a dataset's measures). The center's shell holds the drawer; a page opens it at a term with
 * `ExplainButton`.
 */
import { CircleHelp, Search } from "lucide-react";
import { createContext, type ReactNode, type RefObject, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import type { DatasetInfo, Methodology, Thresholds } from "@/lib/insights/types";
import { useInsightsVocabulary, useMethodology } from "@/lib/insights/use-insights";
import { formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";

const OpenMethodology = createContext<((term?: string | null) => void) | null>(null);

/** Opens the drawer, at a term when one is given. */
export function useExplain(): (term?: string | null) => void {
  const open = useContext(OpenMethodology);
  if (!open) throw new Error("useExplain needs MethodologyProvider (the Insights shell has one)");
  return open;
}

/** The term of a measure without a definition of its own: `explainedBy("storage", column)` is what `ExplainButton` takes. */
export function explainedBy(dataset: string, measure: { key: string; definition?: string | null }): string {
  return measure.definition ?? `${dataset}.${measure.key}`;
}

/** A small button next to a number: what it means. Nothing when the number has no definition. */
export function ExplainButton({ term, label, className }: { term: string | null | undefined; label: string; className?: string }) {
  const explain = useExplain();
  if (!term) return null;
  return (
    <Button type="button" variant="ghost" size="icon-xs" className={cn("text-muted-foreground", className)} aria-label={`How “${label}” is calculated`} onClick={() => explain(term)}>
      <CircleHelp aria-hidden />
    </Button>
  );
}

export function MethodologyProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<{ open: boolean; term: string | null }>({ open: false, term: null });
  const opener = useRef<HTMLElement | null>(null);
  const open = useCallback((term?: string | null) => {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setState({ open: true, term: term ?? null });
  }, []);
  return (
    <OpenMethodology.Provider value={open}>
      {children}
      <Sheet open={state.open} onOpenChange={(next) => setState((s) => ({ ...s, open: next }))}>
        <SheetContent
          className="gap-0 overflow-y-auto overscroll-contain data-[side=right]:w-full data-[side=right]:sm:max-w-md"
          onOpenAutoFocus={(event) => {
            // Not the search field: on a phone its keyboard would cover what somebody came to read.
            event.preventDefault();
            (event.currentTarget as HTMLElement | null)?.focus();
          }}
          onCloseAutoFocus={(event) => {
            // Opened by buttons all over the pages, so Radix doesn't know which one gets the focus back.
            if (!opener.current?.isConnected) return;
            event.preventDefault();
            opener.current.focus();
          }}
          data-testid="insights-methodology"
        >
          <SheetHeader className="pr-12">
            <SheetTitle>How this is calculated</SheetTitle>
            <SheetDescription>The same words mean the same numbers on every page.</SheetDescription>
          </SheetHeader>
          <div className="grid gap-6 px-4 pb-6">
            <Definitions term={state.term} />
          </div>
        </SheetContent>
      </Sheet>
    </OpenMethodology.Provider>
  );
}

function Definitions({ term }: { term: string | null }) {
  const query = useMethodology();
  const vocabulary = useInsightsVocabulary();
  if (query.isPending || vocabulary.isPending) return <ListSkeleton rows={6} />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load the definitions" onRetry={() => void query.refetch()} />;
  return (
    <>
      <DefinitionList data={query.data} datasets={vocabulary.data?.datasets} term={term} />
      {vocabulary.isError && (
        <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <p>Couldn’t load what the other numbers mean.</p>
          <Button size="sm" variant="outline" onClick={() => void vocabulary.refetch()}>
            Try again
          </Button>
        </div>
      )}
    </>
  );
}

interface Term {
  key: string;
  label: string;
  sentence: string;
  needs?: string;
}

interface TermGroup {
  id: string;
  label: string;
  items: Term[];
}

/** The measures no definition explains: each has a sentence of its own, and belongs to one kind of data. */
function ownMeasures(datasets: DatasetInfo[]): TermGroup[] {
  return datasets
    .map((d) => ({ id: d.key, label: d.label, items: d.metrics.filter((m) => !m.definition && m.description).map((m) => ({ key: explainedBy(d.key, m), label: m.label, sentence: m.description })) }))
    .filter((g) => g.items.length > 0);
}

/** Every word of `text` is in a term or in the name of its group. */
function matching(groups: TermGroup[], text: string): TermGroup[] {
  const words = text.toLocaleLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return groups;
  const has = (...parts: (string | undefined)[]) => {
    const all = parts.join(" ").toLocaleLowerCase();
    return words.every((w) => all.includes(w));
  };
  return groups.map((g) => ({ ...g, items: g.items.filter((t) => has(g.label, t.label, t.sentence, t.needs)) })).filter((g) => g.items.length > 0);
}

const HEADING = "text-xs font-semibold tracking-wide text-muted-foreground uppercase";

function Terms({ group, term, at }: { group: TermGroup; term: string | null; at: RefObject<HTMLDivElement | null> }) {
  return (
    <dl className="grid gap-3">
      {group.items.map((t) => {
        const here = t.key === term;
        return (
          <div
            key={t.key}
            ref={here ? at : undefined}
            tabIndex={here ? -1 : undefined}
            className={cn("grid gap-0.5 rounded-lg outline-none", here && "bg-accent p-3 ring-1 ring-ring")}
            data-testid={`definition-${t.key}`}
          >
            <dt className="text-sm font-medium">{t.label}</dt>
            <dd className="text-sm text-pretty text-muted-foreground">
              {t.sentence}
              {t.needs && <span className="block pt-0.5 text-xs">Needs: {t.needs}</span>}
            </dd>
          </div>
        );
      })}
    </dl>
  );
}

export function DefinitionList({ data, datasets, term }: { data: Methodology; datasets?: DatasetInfo[]; term: string | null }) {
  const at = useRef<HTMLDivElement>(null);
  const [text, setText] = useState("");
  useEffect(() => {
    at.current?.scrollIntoView?.({ block: "center" });
    at.current?.focus({ preventScroll: true });
  }, [term]);
  const defined = useMemo<TermGroup[]>(() => data.groups.map((g) => ({ ...g, items: data.definitions.filter((d) => d.group === g.id) })).filter((g) => g.items.length > 0), [data]);
  const own = useMemo(() => ownMeasures(datasets ?? []), [datasets]);
  const searching = text.trim() !== "";
  const found = matching(defined, text);
  const foundOwn = matching(own, text);
  const count = [...found, ...foundOwn].reduce((n, g) => n + g.items.length, 0);
  return (
    <>
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input type="search" aria-label="Find a word or a number" placeholder="Find a word or a number" className="pl-8" value={text} onChange={(e) => setText(e.target.value)} maxLength={80} />
      </div>
      <p role="status" className={cn("text-sm text-muted-foreground", !(searching && count === 0) && "sr-only")}>
        {!searching ? "" : count === 0 ? "Nothing here has these words." : `${count.toLocaleString()} found`}
      </p>
      {found.map((group) => (
        <section key={group.id} aria-label={group.label} className="grid gap-3">
          <h3 className={HEADING}>{group.label}</h3>
          <Terms group={group} term={term} at={at} />
        </section>
      ))}
      {foundOwn.length > 0 && (
        <section aria-label="More numbers" className="grid gap-2" data-testid="own-measures">
          <h3 className={HEADING}>More numbers</h3>
          <div className="grid divide-y rounded-lg border">
            {foundOwn.map((group) => (
              // Opened by a search and by the term somebody came for; otherwise the list would be long.
              <details key={`${group.id}-${searching}`} open={searching || group.items.some((t) => t.key === term)} className="group px-3">
                <summary className="-mx-3 cursor-pointer rounded-lg px-3 py-2 text-sm font-medium outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring">{group.label}</summary>
                <div className="pt-1 pb-3">
                  <Terms group={group} term={term} at={at} />
                </div>
              </details>
            ))}
          </div>
        </section>
      )}
      {!searching && (
        <>
          {data.bases.length > 0 && (
            <section aria-label="How sure a number is" className="grid gap-2">
              <h3 className={HEADING}>How sure a number is</h3>
              <dl className="grid gap-2">
                {data.bases.map((b) => (
                  <div key={b.id} className="grid gap-0.5">
                    <dt className="text-sm font-medium">{b.label}</dt>
                    <dd className="text-sm text-pretty text-muted-foreground">{b.description}</dd>
                  </div>
                ))}
                <div className="grid gap-0.5">
                  <dt className="text-sm font-medium">Not known</dt>
                  <dd className="text-sm text-pretty text-muted-foreground">Nothing was recorded to count it from. It isn’t 0.</dd>
                </div>
              </dl>
            </section>
          )}
          <Earlier before={data.thresholds_before} />
          <p className="text-xs text-muted-foreground">
            Percentages need at least {data.minimum_plays} plays. Calculation version {data.calculation_version}.
          </p>
        </>
      )}
    </>
  );
}

/** Plays from before a change of the thresholds were counted the way they were then. */
function Earlier({ before }: { before: (Thresholds & { until: string })[] }) {
  if (before.length === 0) return null;
  return (
    <section aria-label="Earlier rules" className="grid gap-2">
      <h3 className={HEADING}>Earlier rules</h3>
      <p className="text-sm text-pretty text-muted-foreground">An administrator changed what counts as a play. Plays keep what they counted as when they were recorded.</p>
      <ul className="grid gap-1 text-sm">
        {[...before].reverse().map((b) => (
          <li key={b.until}>
            Until {formatDay(b.until)}: a play from {b.play_min_seconds} seconds or {b.play_min_percent} %, completed from {b.complete_percent} %.
          </li>
        ))}
      </ul>
    </section>
  );
}
