"use client";

/** Stat: one number that matters, what it was before, and where it's heading. Says what it rests on when that isn't everything. */
import { ArrowDown, ArrowRight, ArrowUp, Plus } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useId } from "react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import { changeOf, changeText, type ChartPoint, formatValue } from "@/lib/insights/chart";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import type { ChartState } from "./chart-frame";
import { Sparkline } from "./sparkline";
import "./charts.css";

export interface StatProps {
  label: string;
  value: number | null;
  unit: string;
  /** The value before, for "Up 12% from 10 h". Leave it out when nothing is compared. */
  previous?: number | null;
  previousLabel?: string;
  /** False: too little data for a percentage, so the change is said as an amount. */
  percentages?: boolean;
  estimated?: boolean;
  /** Instead of "Not recorded": why there's no number. */
  missing?: string;
  /** One quiet line: "Known for 812 of 1,204 plays", "Recorded since Dec 2026". */
  note?: ReactNode;
  /** Points of the course behind the number. */
  trend?: readonly ChartPoint[];
  /** Which way is good news (errors: "down"). Default: neither, because listening more isn't better than listening less. */
  good?: "up" | "down";
  state?: ChartState | null;
  /** Makes the number a button that opens what's behind it. */
  onSelect?: () => void;
  /** The same as a link, where what's behind it has an address. */
  href?: string | null;
  /** After the label: the button that explains it. Null keeps its place, so numbers side by side stay in line. */
  labelEnd?: ReactNode;
  /** Buttons at the far end of the label's row; not on paper. */
  actions?: ReactNode;
  bare?: boolean;
  className?: string;
  testId?: string;
}

const ARROWS = { up: ArrowUp, down: ArrowDown, same: ArrowRight, new: Plus, unknown: null };

/** "↑ Up 12% from 10 h, Nov 1 – Nov 18". */
function Change({ value, previous, unit, before, good, percentages }: { percentages?: boolean; value: number; previous: number | null; unit: string; before: string; good?: "up" | "down" }) {
  const change = changeOf(value, previous);
  const Arrow = ARROWS[change.direction];
  const moved = change.direction === "up" || change.direction === "down";
  const tone = good && moved ? (change.direction === good ? "text-success" : "text-destructive") : "text-foreground";
  return (
    <p className="flex flex-wrap items-center gap-x-1 text-xs text-muted-foreground">
      {Arrow && <Arrow className={cn("size-3.5 shrink-0", tone)} aria-hidden />}
      <span className={cn("font-medium", change.direction !== "unknown" && tone)}>{changeText(change, unit, percentages)}</span>
      {moved && (
        <span>
          from {formatValue(previous, unit)}, {before}
        </span>
      )}
      {change.direction === "same" && <span>from {before}</span>}
      {change.direction === "new" && <span>none in {before}</span>}
    </p>
  );
}

export function Stat({ label, value, unit, previous, previousLabel = "the earlier period", percentages, estimated, missing, note, trend, good, state, onSelect, href, labelEnd, actions, bare, className, testId }: StatProps) {
  const id = useId();
  const loading = state?.kind === "loading";
  let body: ReactNode;
  if (state?.kind === "error") {
    body = (
      <div role="alert" className="grid justify-items-start gap-1.5 text-xs text-muted-foreground">
        <p>
          <span className="font-medium text-foreground">Couldn’t load this.</span> {errorMessage(state.error)}
        </p>
        {state.onRetry && (
          <Button variant="outline" size="xs" onClick={state.onRetry}>
            Try again
          </Button>
        )}
      </div>
    );
  } else if (state?.kind === "not_enough") {
    body = (
      <div className="grid gap-0.5">
        <p className="text-base leading-8 font-medium">Not enough data</p>
        <p className="text-xs text-muted-foreground">{state.why}</p>
      </div>
    );
  } else if (loading && value === null) {
    body = (
      <div className="grid gap-1" role="status">
        <span className="sr-only">Loading {label}</span>
        <Skeleton className="h-8 w-28" aria-hidden />
        <Skeleton className="h-4 w-36" aria-hidden />
      </div>
    );
  } else {
    const number = formatValue(value, unit);
    const big = "min-w-0 text-2xl leading-8 font-semibold tracking-tight break-words";
    const opens = "-mx-1 rounded-md px-1 underline decoration-transparent underline-offset-4 outline-none hover:decoration-current focus-visible:ring-2 focus-visible:ring-ring";
    const rests = [estimated ? "Estimated" : null, note].filter(Boolean);
    body = (
      <>
        <div className={cn("flex min-w-0 flex-wrap items-end justify-between gap-x-3 gap-y-1 transition-opacity", loading && "opacity-60")} aria-busy={loading || undefined}>
          {value === null ? (
            <p className="text-base leading-8 font-medium text-muted-foreground">{missing ?? "Not recorded"}</p>
          ) : href ? (
            <Link href={href} aria-describedby={`${id}-label`} className={cn(big, opens)}>
              {number}
            </Link>
          ) : onSelect ? (
            <button type="button" onClick={onSelect} aria-describedby={`${id}-label`} className={cn(big, opens, "cursor-pointer text-left")}>
              {number}
            </button>
          ) : (
            <p className={big}>{number}</p>
          )}
          {trend && trend.length > 1 && <Sparkline points={trend} unit={unit} className="mb-1" />}
        </div>
        {previous !== undefined && value !== null && <Change value={value} previous={previous} unit={unit} before={previousLabel} good={good} percentages={percentages} />}
        {rests.length > 0 && (
          <p className="text-xs text-muted-foreground">
            {rests.map((r, i) => (
              <span key={i}>
                {i > 0 && " · "}
                {r}
              </span>
            ))}
          </p>
        )}
        {state?.kind === "stale" && (
          <p className="flex flex-wrap items-center gap-x-1 text-xs text-muted-foreground" role="status">
            <span className="mr-1">
              Out of date: from <time dateTime={state.since}>{formatDateTime(state.since)}</time>
            </span>
            {state.onRetry && (
              <Button variant="ghost" size="xs" className="-mx-2" onClick={state.onRetry}>
                Try again
              </Button>
            )}
          </p>
        )}
      </>
    );
  }
  return (
    // A card of its own is a landmark; one number among others isn't
    <section role={bare ? "group" : undefined} className={cn("ins-chart grid min-w-0 content-start gap-1", !bare && "rounded-2xl border bg-card p-4", className)} aria-labelledby={`${id}-label`} data-chart="stat" data-state={state?.kind ?? "ready"} data-testid={testId}>
      <div className={cn("flex min-w-0 items-center gap-0.5 self-end", labelEnd !== undefined && "min-h-6")}>
        <p id={`${id}-label`} className="min-w-0 text-xs font-medium break-words text-muted-foreground">
          {label}
        </p>
        {labelEnd}
        {actions && <div className="ins-screen ml-auto shrink-0 pl-2">{actions}</div>}
      </div>
      <div className="grid min-w-0 content-start gap-1">{body}</div>
    </section>
  );
}
