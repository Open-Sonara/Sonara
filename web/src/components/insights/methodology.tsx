"use client";

/**
 * Sonara Insights (Phase 43): "How this is calculated": every term in one sentence, with this server's and your own values in
 * it (`GET /insights/methodology`). The center's shell holds the drawer; a page opens it at a term with `ExplainButton`.
 */
import { CircleHelp } from "lucide-react";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import type { Methodology, Thresholds } from "@/lib/insights/types";
import { useMethodology } from "@/lib/insights/use-insights";
import { formatDay } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";

const OpenMethodology = createContext<((term?: string | null) => void) | null>(null);

/** Opens the drawer, at a term when one is given. */
export function useExplain(): (term?: string | null) => void {
  const open = useContext(OpenMethodology);
  if (!open) throw new Error("useExplain needs MethodologyProvider (the Insights shell has one)");
  return open;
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
  if (query.isPending) return <ListSkeleton rows={6} />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load the definitions" onRetry={() => void query.refetch()} />;
  return <DefinitionList data={query.data} term={term} />;
}

export function DefinitionList({ data, term }: { data: Methodology; term: string | null }) {
  const at = useRef<HTMLDivElement>(null);
  useEffect(() => {
    at.current?.scrollIntoView?.({ block: "center" });
    at.current?.focus({ preventScroll: true });
  }, [term]);
  const groups = useMemo(() => data.groups.map((g) => ({ ...g, items: data.definitions.filter((d) => d.group === g.id) })).filter((g) => g.items.length > 0), [data]);
  return (
    <>
      {groups.map((group) => (
        <section key={group.id} aria-label={group.label} className="grid gap-3">
          <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">{group.label}</h3>
          <dl className="grid gap-3">
            {group.items.map((d) => {
              const here = d.key === term;
              return (
                <div
                  key={d.key}
                  ref={here ? at : undefined}
                  tabIndex={here ? -1 : undefined}
                  className={cn("grid gap-0.5 rounded-lg outline-none", here && "bg-accent p-3 ring-1 ring-ring")}
                  data-testid={`definition-${d.key}`}
                >
                  <dt className="text-sm font-medium">{d.label}</dt>
                  <dd className="text-sm text-pretty text-muted-foreground">
                    {d.sentence}
                    {d.needs && <span className="block pt-0.5 text-xs">Needs: {d.needs}</span>}
                  </dd>
                </div>
              );
            })}
          </dl>
        </section>
      ))}
      <Earlier before={data.thresholds_before} />
      <p className="text-xs text-muted-foreground">
        Percentages need at least {data.minimum_plays} plays. Calculation version {data.calculation_version}.
      </p>
    </>
  );
}

/** Plays from before a change of the thresholds were counted the way they were then. */
function Earlier({ before }: { before: (Thresholds & { until: string })[] }) {
  if (before.length === 0) return null;
  return (
    <section aria-label="Earlier rules" className="grid gap-2">
      <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">Earlier rules</h3>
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
