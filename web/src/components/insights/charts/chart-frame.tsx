"use client";

/**
 * Around every chart: its title, what it shows in one sentence (for screen readers), the legend, the drawing, what the
 * numbers rest on, and the same numbers as a table. Also its states: loading, nothing there, too little to say
 * anything, failed, out of date. The drawing's place keeps its height through all of them, so a page doesn't jump.
 */
import { AlertTriangle, CircleDashed, Clock, Hourglass, RotateCw } from "lucide-react";
import { type ReactNode, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api/errors";
import { type ChartData, type ChartSelection, chartTable, type ChartType, hasParts, hasValues } from "@/lib/insights/chart";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import "./charts.css";
import { Swatch, type SwatchKind } from "./patterns";

export type ChartState =
  /** With data from before, that stays visible, dimmed. */
  | { kind: "loading" }
  | { kind: "error"; error: unknown; onRetry?: () => void }
  /** There's something, but too little to show: `why` says what's missing ("Needs 20 plays; this period has 6"). */
  | { kind: "not_enough"; why: string }
  /** The numbers are from `since` (ISO time) and newer ones couldn't be had. */
  | { kind: "stale"; since: string; onRetry?: () => void };

/** What every chart takes. */
export interface ChartProps {
  /** null while there's nothing yet. */
  data: ChartData | null;
  title: string;
  description?: ReactNode;
  state?: ChartState | null;
  /** Opens what a mark stands for: a page, a list, a filter. Without it, marks only tell their numbers. */
  onSelect?: (selection: ChartSelection) => void;
  /** Height of the drawing with its legend, in px. Charts with rows (horizontal bars, rankings, donuts…) grow instead. */
  height?: number;
  /** 2–4: the title's heading level on this page. null: no heading (inside something that has one). */
  headingLevel?: 2 | 3 | 4 | null;
  /** Buttons at the end of the title row. */
  actions?: ReactNode;
  /** Without the card around it, for use inside one. */
  bare?: boolean;
  /** What to say when there's nothing. Default: "Nothing in this period." */
  emptyText?: string;
  className?: string;
  testId?: string;
}

export interface LegendEntry {
  label: string;
  kind: SwatchKind;
  color?: string;
  slot?: number | null;
}

export function Legend({ entries, className }: { entries: readonly LegendEntry[]; className?: string }) {
  if (entries.length === 0) return null;
  return (
    <ul className={cn("flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground", className)} aria-label="Legend" data-testid="chart-legend">
      {entries.map((e, i) => (
        <li key={`${e.kind}:${e.label}:${i}`} className="flex max-w-full min-w-0 items-center gap-1.5">
          <Swatch kind={e.kind} color={e.color} slot={e.slot} />
          <span className="truncate" title={e.label}>
            {e.label}
          </span>
        </li>
      ))}
    </ul>
  );
}

const PAGE = 100;

/** The chart's numbers as a table, made only once it's opened; long ones a hundred rows at a time. */
export function ChartTable({ type, data, title }: { type: ChartType; data: ChartData; title: string }) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState(PAGE);
  const model = open ? chartTable(type, data) : null;
  return (
    <details className="ins-table group text-xs" open={open}>
      <summary
        className="flex min-h-6 w-fit cursor-pointer items-center rounded-sm text-muted-foreground outline-none select-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
        onClick={(event) => {
          event.preventDefault();
          setOpen(!open);
        }}
      >
        Show as a table
      </summary>
      {model && (
        <div className="scrollbar-thin mt-2 max-h-72 overflow-auto rounded-lg border outline-none focus-visible:ring-2 focus-visible:ring-ring print:max-h-none" role="region" aria-label={`${title}, as a table`} tabIndex={0}>
          <table className="w-full text-left">
            <caption className="sr-only">{title}</caption>
            <thead className="sticky top-0 bg-muted text-muted-foreground">
              <tr>
                {model.columns.map((c, i) => (
                  <th key={i} scope="col" className={cn("px-3 py-2 font-medium", c.numeric && "text-right")}>
                    {c.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {model.rows.slice(0, rows).map((r, k) => (
                <tr key={`${r.key}:${k}`} className="border-t">
                  {r.cells.map((cell, i) =>
                    i === 0 ? (
                      <th key={i} scope="row" className="px-3 py-1.5 font-normal">
                        {cell}
                      </th>
                    ) : (
                      <td key={i} className={cn("px-3 py-1.5", model.columns[i].numeric && "text-right whitespace-nowrap tabular-nums")}>
                        {cell}
                      </td>
                    ),
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          {model.rows.length > rows && (
            <div className="sticky left-0 flex items-center gap-3 border-t p-2">
              <Button variant="outline" size="xs" onClick={() => setRows(rows + PAGE)}>
                Show {Math.min(PAGE, model.rows.length - rows)} more
              </Button>
              <span className="text-muted-foreground">
                {rows.toLocaleString("en-US")} of {model.rows.length.toLocaleString("en-US")}
              </span>
            </div>
          )}
        </div>
      )}
    </details>
  );
}

/** What stands in the drawing's place when there's no drawing. */
function Instead({ icon: Icon, title, text, action, role }: { icon: typeof Clock; title: string; text?: string; action?: ReactNode; role?: "alert" }) {
  return (
    <div role={role} className="flex size-full flex-col items-center justify-center gap-2 rounded-lg border border-dashed px-4 py-3 text-center">
      <Icon className="size-5 shrink-0 text-muted-foreground" aria-hidden />
      <div className="grid max-w-sm gap-0.5">
        <p className="text-sm font-medium">{title}</p>
        {text && <p className="text-xs text-muted-foreground">{text}</p>}
      </div>
      {action}
    </div>
  );
}

function Retry({ onRetry }: { onRetry?: () => void }) {
  return onRetry ? (
    <Button variant="outline" size="xs" onClick={onRetry}>
      <RotateCw aria-hidden /> Try again
    </Button>
  ) : null;
}

/** Why a chart has no drawing right now; null when it should be drawn. */
export function stateInstead(state: ChartState | null | undefined, empty: boolean, emptyText: string): ReactNode | null {
  if (state?.kind === "error") return <Instead role="alert" icon={AlertTriangle} title="Couldn’t load this" text={errorMessage(state.error)} action={<Retry onRetry={state.onRetry} />} />;
  if (state?.kind === "not_enough") return <Instead icon={Hourglass} title="Not enough data" text={state.why} />;
  if (empty && state?.kind === "loading") return <Skeleton className="size-full rounded-lg" aria-hidden />;
  if (empty) return <Instead icon={CircleDashed} title={emptyText} />;
  return null;
}

export interface FrameProps extends Omit<ChartProps, "data" | "height" | "onSelect"> {
  type: ChartType;
  data: ChartData;
  /** The sentence for screen readers; `describeChart` makes it. */
  summary: string;
  legend?: readonly LegendEntry[];
  /** What the chart did to the data ("Drawn from 400 of 5,000 points"), beside the data's own notes. */
  notes?: readonly (string | null | undefined)[];
  /** The place of the drawing: fixed, or at least this high for charts that grow with their rows. */
  height: number;
  grows?: boolean;
  /** False where the drawing is a table already. */
  table?: boolean;
  children: (ids: { title: string; summary: string }) => ReactNode;
}

export function ChartFrame({ type, data, title, description, state, summary, legend = [], notes = [], height, grows, table = true, headingLevel = 3, actions, bare, emptyText = "Nothing in this period.", className, testId, children }: FrameProps) {
  const id = useId();
  const ids = { title: `${id}-title`, summary: `${id}-summary` };
  const empty = type === "donut" || type === "treemap" || type === "sankey" ? !hasParts(data) : !hasValues(data);
  const instead = stateInstead(state, empty, emptyText);
  const loading = state?.kind === "loading";
  const Heading = headingLevel ? (`h${headingLevel}` as "h2" | "h3" | "h4") : "span";
  const said = [...(data.notes ?? []), ...notes].filter((n): n is string => Boolean(n));
  const nothing = state?.kind === "error" || state?.kind === "not_enough" || empty;
  return (
    <figure
      className={cn("ins-chart grid min-w-0 content-start gap-3", !bare && "rounded-2xl border bg-card p-4 md:p-5", className)}
      aria-labelledby={ids.title}
      aria-busy={loading || undefined}
      data-state={state?.kind ?? (empty ? "empty" : "ready")}
      data-chart={type}
      data-testid={testId}
    >
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <div className="grid min-w-0 flex-[1_1_9rem] gap-0.5">
          <Heading id={ids.title} className="text-sm font-semibold break-words">
            {title}
          </Heading>
          {description && <div className="text-xs text-muted-foreground">{description}</div>}
          {state?.kind === "stale" && (
            <p className="flex flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground" role="status">
              <Clock className="size-3.5 shrink-0" aria-hidden />
              <span>
                Out of date: from <time dateTime={state.since}>{formatDateTime(state.since)}</time>
              </span>
              {state.onRetry && (
                <Button variant="ghost" size="xs" className="-mx-2" onClick={state.onRetry}>
                  Try again
                </Button>
              )}
            </p>
          )}
        </div>
        {actions && <div className="ins-screen max-w-full shrink-0">{actions}</div>}
      </div>
      {loading && (
        <span className="sr-only" role="status">
          {empty ? `Loading ${title}` : `Updating ${title}`}
        </span>
      )}
      {!nothing && (
        <p id={ids.summary} className="sr-only">
          {summary}
        </p>
      )}
      <div className={cn("flex min-w-0 flex-col gap-2 transition-opacity", loading && !empty && "opacity-60")} style={instead ? { minHeight: height } : grows ? undefined : { height }} data-chart-body>
        {instead ? (
          <div className="grid flex-1">{instead}</div>
        ) : (
          <>
            <Legend entries={legend} />
            {children(ids)}
          </>
        )}
      </div>
      {!nothing && said.length > 0 && (
        <p className="text-xs text-muted-foreground" data-testid="chart-notes">
          {said.join(" · ")}
        </p>
      )}
      {table &&
        (nothing ? (
          // The line the table's button takes, so the page doesn't move once there are numbers.
          loading && <div className="h-6" aria-hidden />
        ) : (
          <ChartTable type={type} data={data} title={title} />
        ))}
    </figure>
  );
}

/** Nothing yet: what a chart draws with while `data` is null. */
export const NO_DATA: ChartData = { axis: "category", unit: "count", valueLabel: "", pointLabel: "", series: [] };
