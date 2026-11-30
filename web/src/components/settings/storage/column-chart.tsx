"use client";

import { useId, useState } from "react";
import { axisScale } from "@/lib/stats/stats";
import { cn } from "@/lib/utils";

export interface ColumnDatum {
  key: string;
  /** Axis label. */
  label: string;
  /** Label for the tooltip and the table ("Nov 28", "Nov 28, 6 AM – noon"). */
  longLabel: string;
  /** null: nothing measured in this period (no column, "—" in the table). */
  value: number | null;
  /** Extra line in the tooltip and a table column ("2 failed checks"). */
  note?: string | null;
  /** Marks the period below the axis (failures): shown with the note, never by colour alone. */
  flagged?: boolean;
}

/**
 * A single-series column chart in the style of the listening charts: thin columns on one baseline with a 2 px gap,
 * hairline gridlines, a tooltip per column on hover and focus, and a table view. One series, so no legend: the title
 * names it. Flagged periods get a marker under the baseline and say why in the tooltip and the table.
 */
export function ColumnChart({
  title,
  description,
  data,
  format,
  valueHeading,
  noteHeading,
  height = 140,
  emptyText,
  testId,
}: {
  title: string;
  description?: string;
  data: ColumnDatum[];
  /** Formats a value for the axis, the tooltip and the table. */
  format: (value: number) => string;
  valueHeading: string;
  noteHeading?: string;
  height?: number;
  emptyText: string;
  testId?: string;
}) {
  const id = useId();
  const [active, setActive] = useState<number | null>(null);
  const max = Math.max(0, ...data.map((d) => d.value ?? 0));
  const { top, step } = axisScale(max);
  const scaleTicks = Array.from({ length: Math.round(top / step) + 1 }, (_, i) => Math.round(i * step * 1e6) / 1e6);
  const every = Math.max(1, Math.ceil(data.length / 7));
  const measured = data.filter((d) => d.value != null);
  const empty = measured.length === 0;
  const peak = measured.reduce<ColumnDatum | null>((best, d) => (best === null || (d.value ?? 0) > (best.value ?? 0) ? d : best), null);
  const flagged = data.filter((d) => d.flagged).length;
  const summary = empty
    ? `${title}: ${emptyText}`
    : `${title}: highest ${peak ? `${format(peak.value ?? 0)} on ${peak.longLabel}` : ""}.${flagged ? ` ${flagged} period${flagged === 1 ? "" : "s"} marked.` : ""}`;
  const anyFlag = flagged > 0;

  return (
    <figure className="grid min-w-0 gap-3 rounded-xl border bg-background/40 p-4" aria-labelledby={`${id}-title`} data-testid={testId}>
      <figcaption className="grid gap-0.5">
        <span id={`${id}-title`} className="text-sm font-semibold">
          {title}
        </span>
        {description && <span className="text-xs text-muted-foreground">{description}</span>}
      </figcaption>
      {empty ? (
        <p className="text-sm text-muted-foreground">{emptyText}</p>
      ) : (
        <div className="flex min-w-0 gap-2">
          <div className="relative w-14 shrink-0 text-right font-mono text-[0.65rem] text-muted-foreground" style={{ height }} aria-hidden>
            {scaleTicks.map((t) => (
              <span key={t} className="absolute right-0 whitespace-nowrap" style={{ bottom: `${(t / top) * 100}%`, transform: "translateY(50%)" }}>
                {format(t)}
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
                  const fraction = top > 0 && d.value != null ? d.value / top : 0;
                  return (
                    <div
                      key={d.key}
                      className="relative flex h-full min-w-0 flex-1 cursor-default items-end justify-center"
                      onMouseEnter={() => setActive(i)}
                      aria-hidden
                    >
                      <div
                        className={cn("w-full max-w-6 rounded-t-[4px] bg-chart transition-opacity", active !== null && active !== i && "opacity-55")}
                        style={{ height: d.value ? `max(2px, ${fraction * 100}%)` : 0 }}
                      />
                      {active === i && (
                        <div
                          className={cn(
                            "pointer-events-none absolute bottom-full z-10 mb-1 w-max max-w-52 rounded-lg border bg-popover px-2.5 py-1.5 text-xs shadow-md",
                            i < data.length / 3 ? "left-0" : i > (data.length * 2) / 3 ? "right-0" : "left-1/2 -translate-x-1/2",
                          )}
                          style={{ bottom: `${Math.min(fraction, 1) * 100}%` }}
                        >
                          <p className="font-medium">{d.longLabel}</p>
                          <p className="text-muted-foreground">{d.value == null ? "Nothing measured" : format(d.value)}</p>
                          {d.note && <p className="text-muted-foreground">{d.note}</p>}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
            {anyFlag && (
              <div className="mt-1 flex gap-[2px]" aria-hidden>
                {data.map((d) => (
                  <span key={d.key} className="flex min-w-0 flex-1 justify-center">
                    {d.flagged && <span className="size-1.5 rounded-full bg-destructive" />}
                  </span>
                ))}
              </div>
            )}
            <div className="mt-1 flex gap-[2px] font-mono text-[0.65rem] text-muted-foreground" aria-hidden>
              {data.map((d, i) => (
                <span key={d.key} className="min-w-0 flex-1 overflow-visible whitespace-nowrap text-center">
                  {i % every === 0 ? d.label : ""}
                </span>
              ))}
            </div>
          </div>
        </div>
      )}
      {!empty && (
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
                    {valueHeading}
                  </th>
                  {noteHeading && (
                    <th scope="col" className="py-1 font-medium">
                      {noteHeading}
                    </th>
                  )}
                </tr>
              </thead>
              <tbody>
                {data.map((d) => (
                  <tr key={d.key} className="border-t">
                    <th scope="row" className="py-1 pr-3 font-normal">
                      {d.longLabel}
                    </th>
                    <td className="py-1 pr-3 text-right tabular-nums">{d.value == null ? "—" : format(d.value)}</td>
                    {noteHeading && <td className="py-1">{d.note ?? ""}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </figure>
  );
}
