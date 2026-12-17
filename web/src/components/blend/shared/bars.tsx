"use client";

/**
 * Sonara Blend (Phase 42): values from 0 to 100, one per named row (musical compatibility per category, each person's
 * share of a playlist, statistics), as a meter list and as a table. Every row prints its number as text; the bar only
 * repeats it (one hue, the theme's chart token on a lighter track of the same token) and is hidden from screen readers.
 * A row without a value says "Not enough data yet" and why, and never draws an empty bar that could read as 0.
 * `<Bars>` shows the list with a button to see the same rows as a table.
 */
import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCaption, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";

export const NOT_ENOUGH = "Not enough data yet";

export interface BarRow {
  /** Unique in the list (a category id, a member id…). */
  id: string;
  /** The row's name ("Artists", a `<Person>`). */
  label: ReactNode;
  /** The row's name as plain text, for the table and accessible names when `label` isn't a string. */
  text?: string;
  /** 0–100; null: there is too little to say. */
  value: number | null;
  /** Why there is no value (shown under "Not enough data yet"). */
  reason?: ReactNode;
  /** A line under the row (what it rests on). */
  detail?: ReactNode;
}

export type BarUnit = "score" | "percent";

export interface BarsProps {
  rows: readonly BarRow[];
  /** The list's accessible name, and the table's caption ("Musical compatibility by category"). */
  label: string;
  /** `score`: "72" (read "72 of 100"); `percent`: "72%". Default `score`. */
  unit?: BarUnit;
  /** The value column's header in the table (default "Score", or "Share" for percent). */
  valueHeader?: string;
  /** Words for a row without a value (default "Not enough data yet"). */
  notEnough?: string;
  /** Show the caption above the table (default: only for screen readers). */
  showCaption?: boolean;
  className?: string;
}

function clamp(value: number): number {
  return Math.min(100, Math.max(0, Math.round(value)));
}

/** The number as text, and as it's read. */
export function barValueText(value: number, unit: BarUnit = "score"): { shown: string; read: string } {
  const n = clamp(value);
  return unit === "percent" ? { shown: `${n}%`, read: `${n} percent` } : { shown: String(n), read: `${n} of 100` };
}

function rowText(row: BarRow): string | undefined {
  return row.text ?? (typeof row.label === "string" ? row.label : undefined);
}

export function BarList({ rows, label, unit = "score", notEnough = NOT_ENOUGH, className }: Omit<BarsProps, "valueHeader" | "showCaption">) {
  return (
    <ul aria-label={label} className={cn("grid gap-3", className)} data-testid="blend-bars">
      {rows.map((row) => {
        const value = row.value === null || !Number.isFinite(row.value) ? null : clamp(row.value);
        const text = value === null ? null : barValueText(value, unit);
        return (
          <li
            key={row.id}
            data-testid="blend-bar-row"
            data-value={value ?? undefined}
            className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 sm:grid-cols-[minmax(6rem,14rem)_minmax(0,1fr)_3.5rem]"
          >
            <span className="min-w-0 text-sm font-medium break-words">{row.label}</span>
            {text ? (
              <>
                <span aria-hidden className="col-span-2 row-start-2 h-2 overflow-hidden rounded-[4px] bg-chart/15 sm:col-span-1 sm:col-start-2 sm:row-start-1">
                  <span className="block h-full rounded-e-[4px] bg-chart" style={{ width: `${value}%` }} />
                </span>
                <span className="col-start-2 row-start-1 text-right font-mono text-sm tabular-nums sm:col-start-3">
                  <span aria-hidden>{text.shown}</span>
                  <span className="sr-only">{text.read}</span>
                </span>
              </>
            ) : (
              <span className="col-span-2 text-sm text-muted-foreground sm:col-span-2 sm:col-start-2" data-testid="blend-bar-missing">
                {notEnough}
              </span>
            )}
            {(row.reason && value === null) || row.detail ? (
              <span className="col-span-full text-xs text-muted-foreground text-pretty">
                {value === null && row.reason}
                {value === null && row.reason && row.detail ? " " : null}
                {row.detail}
              </span>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

export function BarTable({ rows, label, unit = "score", valueHeader, notEnough = NOT_ENOUGH, showCaption = false, className }: BarsProps) {
  const hasNotes = rows.some((r) => (r.value === null && r.reason) || r.detail);
  return (
    <Table className={className} data-testid="blend-bars-table">
      <TableCaption className={cn(showCaption ? "mt-0 mb-2 caption-top text-left" : "sr-only")}>{label}</TableCaption>
      <TableHeader>
        <TableRow>
          <TableHead scope="col">Name</TableHead>
          <TableHead scope="col" className="text-right">
            {valueHeader ?? (unit === "percent" ? "Share" : "Score")}
          </TableHead>
          {hasNotes && <TableHead scope="col">Notes</TableHead>}
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((row) => {
          const value = row.value === null || !Number.isFinite(row.value) ? null : barValueText(row.value, unit);
          return (
            <TableRow key={row.id}>
              <TableHead scope="row" className="font-medium whitespace-normal">
                {rowText(row) ?? row.label}
              </TableHead>
              <TableCell className="text-right font-mono tabular-nums">{value ? value.shown : <span className="font-sans text-muted-foreground">{notEnough}</span>}</TableCell>
              {hasNotes && (
                <TableCell className="whitespace-normal text-muted-foreground">
                  {row.value === null && row.reason}
                  {row.value === null && row.reason && row.detail ? " " : null}
                  {row.detail}
                </TableCell>
              )}
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

/** The meter list, with "Show as a table" (and back). */
export function Bars({ defaultView = "bars", ...props }: BarsProps & { defaultView?: "bars" | "table" }) {
  const [view, setView] = useState(defaultView);
  return (
    <div className={cn("grid min-w-0 gap-3", props.className)} data-testid="blend-bars-view" data-view={view}>
      {view === "bars" ? <BarList {...props} className={undefined} /> : <BarTable {...props} className={undefined} />}
      <Button variant="ghost" size="sm" className="justify-self-start" onClick={() => setView(view === "bars" ? "table" : "bars")}>
        {view === "bars" ? "Show as a table" : "Show as bars"}
      </Button>
    </div>
  );
}
