"use client";

import { useId, useState } from "react";
import { cn } from "@/lib/utils";
import { axisScale, formatCount, formatListening } from "@/lib/stats/stats";

export interface BarDatum {
  key: string;
  /** Axis label. */
  label: string;
  /** Long label for the tooltip and the table ("Monday", "9 PM – 10 PM", "Nov 28"). */
  longLabel: string;
  listening_ms: number;
  plays: number;
}

function unitFor(maxMs: number): { divisor: number; suffix: string } {
  return maxMs >= 3 * 3_600_000 ? { divisor: 3_600_000, suffix: "h" } : { divisor: 60_000, suffix: "min" };
}

function tickLabel(value: number, suffix: string): string {
  const n = Number.isInteger(value) ? value.toLocaleString("en-US") : value.toFixed(1);
  return `${n} ${suffix}`;
}

/**
 * A single-series column chart of listening time: thin columns (≤ 24 px) on one baseline with a 2 px gap,
 * hairline gridlines, a hover/focus tooltip per column and a table view. One series, so no legend: the
 * title names it.
 */
export function BarChart({
  title,
  description,
  data,
  height = 160,
  labelEvery,
  testId,
}: {
  title: string;
  description?: string;
  data: BarDatum[];
  height?: number;
  /** Show every nth axis label (default: about eight labels). */
  labelEvery?: number;
  testId?: string;
}) {
  const id = useId();
  const [active, setActive] = useState<number | null>(null);
  const maxMs = Math.max(0, ...data.map((d) => d.listening_ms));
  const unit = unitFor(maxMs);
  const { top, step } = axisScale(maxMs / unit.divisor);
  const scaleTicks = Array.from({ length: Math.round(top / step) + 1 }, (_, i) => Math.round(i * step * 1000) / 1000);
  const every = labelEvery ?? Math.max(1, Math.ceil(data.length / 8));
  const empty = maxMs === 0;
  const peak = data.reduce((best, d, i) => (d.listening_ms > (data[best]?.listening_ms ?? -1) ? i : best), 0);
  const summary = empty
    ? `${title}: no listening in this period.`
    : `${title}: the most listening was ${data[peak].longLabel}, ${formatListening(data[peak].listening_ms)}.`;

  return (
    <figure className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4 md:p-5" aria-labelledby={`${id}-title`} data-testid={testId}>
      <figcaption className="grid gap-0.5">
        <span id={`${id}-title`} className="text-sm font-semibold">
          {title}
        </span>
        {description && <span className="text-xs text-muted-foreground">{description}</span>}
      </figcaption>
      <div className="flex min-w-0 gap-2">
        {/* y-axis */}
        <div className="relative w-12 shrink-0 text-right font-mono text-[0.65rem] text-muted-foreground" style={{ height }} aria-hidden>
          {scaleTicks.map((t) => (
            <span key={t} className="absolute right-0 whitespace-nowrap" style={{ bottom: `${(t / top) * 100}%`, transform: "translateY(50%)" }}>
              {tickLabel(t, unit.suffix)}
            </span>
          ))}
        </div>
        <div className="relative min-w-0 flex-1">
          <div className="relative" style={{ height }} role="img" aria-label={summary}>
            {scaleTicks.map((t) => (
              <div key={t} className="absolute inset-x-0 border-t border-border/70" style={{ bottom: `${(t / top) * 100}%` }} aria-hidden />
            ))}
            <div className="absolute inset-0 flex items-end gap-[2px]" onMouseLeave={() => setActive(null)}>
              {data.map((d, i) => {
                const fraction = top > 0 ? d.listening_ms / unit.divisor / top : 0;
                return (
                  <div
                    key={d.key}
                    className="group relative flex h-full min-w-0 flex-1 cursor-default items-end justify-center outline-none"
                    onMouseEnter={() => setActive(i)}
                    onFocus={() => setActive(i)}
                    onBlur={() => setActive(null)}
                    tabIndex={-1}
                    aria-hidden
                  >
                    <div
                      className={cn("w-full max-w-6 rounded-t-[4px] bg-chart transition-opacity", active !== null && active !== i && "opacity-55")}
                      style={{ height: d.listening_ms > 0 ? `max(2px, ${fraction * 100}%)` : 0 }}
                    />
                    {active === i && (
                      <div
                        className={cn(
                          "pointer-events-none absolute bottom-full z-10 mb-1 w-max max-w-48 rounded-lg border bg-popover px-2.5 py-1.5 text-xs shadow-md",
                          i < data.length / 3 ? "left-0" : i > (data.length * 2) / 3 ? "right-0" : "left-1/2 -translate-x-1/2",
                        )}
                        style={{ bottom: `${Math.min(fraction, 1) * 100}%` }}
                        role="tooltip"
                      >
                        <p className="font-medium">{d.longLabel}</p>
                        <p className="text-muted-foreground">
                          {formatListening(d.listening_ms)} · {formatCount(d.plays)} play{d.plays === 1 ? "" : "s"}
                        </p>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
          {/* x-axis */}
          <div className="mt-1 flex gap-[2px] font-mono text-[0.65rem] text-muted-foreground" aria-hidden>
            {data.map((d, i) => (
              <span key={d.key} className="min-w-0 flex-1 overflow-visible whitespace-nowrap text-center">
                {i % every === 0 ? d.label : ""}
              </span>
            ))}
          </div>
        </div>
      </div>
      <details className="text-xs">
        <summary className="cursor-pointer select-none text-muted-foreground hover:text-foreground">Show as a table</summary>
        <div className="scrollbar-thin mt-2 max-h-64 overflow-auto">
          <table className="w-full text-left">
            <caption className="sr-only">{title}</caption>
            <thead>
              <tr className="text-muted-foreground">
                <th scope="col" className="py-1 pr-3 font-medium">
                  When
                </th>
                <th scope="col" className="py-1 pr-3 text-right font-medium">
                  Listening
                </th>
                <th scope="col" className="py-1 text-right font-medium">
                  Plays
                </th>
              </tr>
            </thead>
            <tbody>
              {data.map((d) => (
                <tr key={d.key} className="border-t">
                  <th scope="row" className="py-1 pr-3 font-normal">
                    {d.longLabel}
                  </th>
                  <td className="py-1 pr-3 text-right tabular-nums">{formatListening(d.listening_ms)}</td>
                  <td className="py-1 text-right tabular-nums">{formatCount(d.plays)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
