"use client";

/**
 * Sonara Insights (Phase 43), W1: one row for each number or name, one column for each period. With two periods the change
 * has a column of its own where there is room; on a phone, and with more, it stands under the number it's against. The amount and the percentage are two things:
 * they never share a line.
 */
import type { ReactNode } from "react";
import { ExplainButton } from "@/components/insights/methodology";
import type { Span } from "@/lib/insights/types";
import type { Difference } from "@/lib/insights/w1/compare";
import { UNKNOWN, within } from "@/lib/insights/w1/words";
import { daysText } from "@/lib/insights/w4/periods";
import { cn } from "@/lib/utils";
import { NUMBER } from "../listening/common";

export interface TableRow {
  key: string;
  label: ReactNode;
  /** The label as text, for what opens behind a number. */
  name: string;
  explain?: string | null;
  estimated?: boolean;
  value: string | null;
  others: Difference[];
  /** Opens what is behind the number in one column (0: the first period). */
  onOpen?: (column: number) => void;
  /** Only shown after "Show all", and on paper. */
  folded?: boolean;
}

function Change({ of, className }: { of: Difference; className?: string }) {
  if (of.amount === null) return null;
  return (
    <span className={cn("grid", className)}>
      <span>{of.amount}</span>
      {of.percent && <span className="text-xs text-muted-foreground">{of.percent}</span>}
    </span>
  );
}

function Cell({ text, row, column, span }: { text: string | null; row: TableRow; column: number; span: Span }) {
  if (text === null) return <span className="text-muted-foreground">{UNKNOWN}</span>;
  if (!row.onOpen) return <span className={cn(column === 0 && "font-medium")}>{text}</span>;
  return (
    <button type="button" className={cn(NUMBER, "min-h-6 text-right print:min-h-0", column === 0 && "font-medium")} onClick={() => row.onOpen!(column)} aria-label={`${row.name}, ${span.label}: ${text}. Show what is behind it`}>
      {text}
    </button>
  );
}

export function CompareTable({ caption, first, spans, rows, testId }: { caption: string; first: string; spans: readonly Span[]; rows: readonly TableRow[]; testId: string }) {
  const two = spans.length === 2;
  return (
    <div className="scrollbar-thin min-w-0 overflow-x-auto rounded-2xl border bg-card outline-none focus-visible:ring-2 focus-visible:ring-ring print:break-inside-avoid print:overflow-visible" role="region" aria-label={caption} tabIndex={0}>
      <table className="w-full text-sm" data-testid={testId}>
        <caption className="sr-only">{`${caption}. Beside or under a number: how much more or less ${within(spans[0].label)} has than that period.`}</caption>
        <thead>
          <tr className="border-b align-bottom">
            <th scope="col" className="sticky left-0 bg-card px-3 py-3 print:static print:bg-transparent text-left text-xs font-normal text-muted-foreground @md:px-4">
              {first}
            </th>
            {spans.map((s, i) => (
              <th key={i} scope="col" className="min-w-24 px-3 py-3 text-right font-semibold">
                <span className="block">{s.label}</span>
                <span className="block text-xs font-normal text-pretty text-muted-foreground">{daysText(s.from, s.to)}</span>
              </th>
            ))}
            {two && (
              <th scope="col" className="hidden min-w-24 py-3 pr-4 pl-3 text-right font-semibold @lg:table-cell">
                Change
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key} className={cn("border-b align-baseline last:border-0", row.folded && "hidden print:table-row")}>
              <th scope="row" className="sticky left-0 max-w-40 min-w-28 bg-card px-3 py-2.5 print:py-1.5 print:static print:bg-transparent text-left font-normal @md:max-w-72 @md:px-4">
                <span className="flex min-w-0 items-center gap-1">
                  <span className="min-w-0 break-words">{row.label}</span>
                  {row.explain && (
                    <span className="print:hidden">
                      <ExplainButton term={row.explain} label={row.name} />
                    </span>
                  )}
                </span>
                {row.estimated && <span className="block text-xs text-muted-foreground">Estimated</span>}
              </th>
              <td className="px-3 py-2.5 print:py-1.5 text-right tabular-nums">
                <Cell text={row.value} row={row} column={0} span={spans[0]} />
              </td>
              {spans.slice(1).map((s, i) => {
                const other = row.others[i] ?? { before: null, amount: null, percent: null };
                return (
                  <td key={i} className="px-3 py-2.5 print:py-1.5 text-right tabular-nums">
                    <Cell text={other.before} row={row} column={i + 1} span={s} />
                    <Change of={other} className={cn("mt-0.5 text-xs text-muted-foreground", two && "@lg:hidden")} />
                  </td>
                );
              })}
              {two && <td className="hidden py-2.5 print:py-1.5 pr-4 pl-3 text-right tabular-nums @lg:table-cell">{row.others[0]?.amount ? <Change of={row.others[0]} /> : null}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
