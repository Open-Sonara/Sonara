"use client";

/**
 * Sonara Time Machine (Phase 41), W3: shares of plays per item (an artist, a genre…) side by side for two to four
 * periods: thin horizontal bars from one baseline, one colour per period (theme chart tokens in a colour-blind-safe
 * order, a step darker in the dark theme), a legend, the largest value of each item labelled, every value on hover or
 * focus, and the same numbers as a table.
 */
import { useId, useState } from "react";
import { periodColor } from "@/lib/timemachine/compare";
import { cn } from "@/lib/utils";

export interface GroupedBarItem {
  key: string;
  label: string;
  /** Shares (0–1) per period, null when unknown. */
  values: (number | null)[];
}

function pct(share: number | null): string {
  if (share === null || !Number.isFinite(share)) return "—";
  const p = share * 100;
  if (p > 0 && p < 1) return "<1%";
  return `${p < 10 ? p.toFixed(1).replace(/\.0$/, "") : Math.round(p)}%`;
}

export function PeriodLegend({ periods }: { periods: readonly string[] }) {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm" aria-label="Periods">
      {periods.map((p, i) => (
        <li key={i} className="flex items-center gap-1.5">
          <span className="size-3 shrink-0 rounded-[3px]" style={{ background: periodColor(i) }} aria-hidden />
          <span>{p}</span>
        </li>
      ))}
    </ul>
  );
}

export function GroupedBars({ title, items, periods, testId }: { title: string; items: GroupedBarItem[]; periods: readonly string[]; testId?: string }) {
  const captionId = useId();
  const [active, setActive] = useState<string | null>(null);
  if (items.length === 0) return <p className="text-sm text-muted-foreground">Nothing to compare here.</p>;
  const max = Math.max(0.0001, ...items.flatMap((i) => i.values.map((v) => v ?? 0)));
  return (
    <figure className="grid min-w-0 gap-3" aria-labelledby={captionId} data-testid={testId}>
      <figcaption id={captionId} className="sr-only">
        {title}: share of plays in each period
      </figcaption>
      <ol className="grid gap-3">
        {items.map((item) => {
          const top = Math.max(...item.values.map((v) => v ?? -1));
          const summary = `${item.label}: ${item.values.map((v, i) => `${periods[i]} ${pct(v)}`).join(", ")}`;
          return (
            <li
              key={item.key}
              tabIndex={0}
              aria-label={summary}
              className="relative grid min-w-0 gap-1 rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
              onMouseEnter={() => setActive(item.key)}
              onMouseLeave={() => setActive((a) => (a === item.key ? null : a))}
              onFocus={() => setActive(item.key)}
              onBlur={() => setActive((a) => (a === item.key ? null : a))}
              data-testid="timemachine-compare-bar"
            >
              <span className="truncate text-sm" aria-hidden>
                {item.label}
              </span>
              <div className="grid gap-0.5" aria-hidden>
                {item.values.map((v, i) => (
                  <div key={i} className="flex min-w-0 items-center gap-2">
                    <div className="h-2.5 rounded-r-[4px]" style={{ width: `${Math.max(v ? 1 : 0, ((v ?? 0) / max) * 85)}%`, background: periodColor(i) }} />
                    {v !== null && v === top && <span className="text-xs tabular-nums text-muted-foreground">{pct(v)}</span>}
                  </div>
                ))}
              </div>
              {active === item.key && (
                <div className="pointer-events-none absolute top-0 right-0 z-10 grid gap-0.5 rounded-lg border bg-popover px-2.5 py-1.5 text-xs text-popover-foreground shadow-md" aria-hidden>
                  {item.values.map((v, i) => (
                    <span key={i} className="flex items-center gap-1.5">
                      <span className="size-2 rounded-[2px]" style={{ background: periodColor(i) }} />
                      {periods[i]}: <span className="tabular-nums">{pct(v)}</span>
                    </span>
                  ))}
                </div>
              )}
            </li>
          );
        })}
      </ol>
      <details className="text-sm">
        <summary className="inline-flex min-h-6 cursor-pointer items-center rounded text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">Show as a table</summary>
        <div className="mt-2 overflow-x-auto rounded-lg border" role="region" aria-label={`${title}: share of plays in each period`} tabIndex={0}>
          <table className="w-full text-left text-sm">
            <caption className="sr-only">{title}: share of plays in each period</caption>
            <thead className="bg-muted text-xs text-muted-foreground">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium">
                  {title}
                </th>
                {periods.map((p, i) => (
                  <th key={i} scope="col" className="px-3 py-2 text-right font-medium">
                    {p}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.key} className="border-t">
                  <th scope="row" className={cn("px-3 py-1.5 font-normal")}>
                    {item.label}
                  </th>
                  {item.values.map((v, i) => (
                    <td key={i} className="px-3 py-1.5 text-right tabular-nums">
                      {pct(v)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
