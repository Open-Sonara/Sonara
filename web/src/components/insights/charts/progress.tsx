"use client";

/**
 * Progress: how far along something is, or what part of a whole is covered: one bar per point, its amount and whole in
 * words above it. The track is a pale step of the same color; hatching means the amount isn't known.
 */
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { type ChartPoint, type ChartSeries, describeChart, formatValue, pointName, pointValue, unitOf } from "@/lib/insights/chart";
import { ChartFrame, type ChartProps, NO_DATA } from "./chart-frame";
import { PatternDefs, usePatternId } from "./patterns";

function Row({ point, series, unit, onSelect }: { point: ChartPoint; series: ChartSeries; unit: string; onSelect: ChartProps["onSelect"] }) {
  const pattern = usePatternId();
  const max = typeof point.max === "number" && point.max > 0 ? point.max : null;
  const share = point.value !== null && max !== null ? Math.max(0, point.value / max) : null;
  // "64%" says its whole itself; "812" needs "of 1,204 plays".
  const ownWhole = ["share", "percent", "score"].includes(unitOf(unit));
  const words = point.value === null || max === null || ownWhole ? pointValue(point, unit) : `${formatValue(point.value, unit, { noun: false })} of ${formatValue(max, unit)}${point.estimated ? " (estimated)" : ""}`;
  const part = share !== null && !ownWhole ? formatValue(share, "share") : null;
  const name = pointName(point);
  const filled = `${Math.min(1, share ?? 0) * 100}%`;
  return (
    <li className="grid min-w-0 gap-1">
      <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-3 text-sm">
        {onSelect && point.value !== null ? (
          <button type="button" className="min-h-6 min-w-0 cursor-pointer rounded-sm text-left break-words underline decoration-transparent underline-offset-4 outline-none hover:decoration-current focus-visible:ring-2 focus-visible:ring-ring" onClick={() => onSelect({ series, point, label: name, drill: point.drill ?? null })}>
            {name}
          </button>
        ) : (
          <span className="min-w-0 break-words">{name}</span>
        )}
        <span className="text-xs text-muted-foreground tabular-nums">
          {words}
          {part && <span className="ml-1.5 font-medium text-foreground">{part}</span>}
        </span>
      </div>
      <svg width="100%" height="10" className="block overflow-visible" aria-hidden focusable="false" data-testid="progress-bar">
        <PatternDefs id={pattern} />
        {point.value === null ? (
          <rect width="100%" height="10" rx="5" fill={`url(#${pattern}-missing)`} />
        ) : (
          <>
            <rect width="100%" height="10" rx="5" fill="var(--ins-one)" fillOpacity="0.16" stroke="var(--ins-one)" strokeOpacity="0.6" strokeWidth="0.75" />
            {share !== null && share > 0 && <rect width={filled} height="10" rx="5" fill="var(--ins-one)" style={{ minWidth: 6 }} />}
            {point.estimated && share !== null && share > 0 && <rect width={filled} height="10" rx="5" fill={`url(#${pattern}-estimated)`} stroke="var(--ins-one)" />}
          </>
        )}
      </svg>
      {point.note && <p className="text-xs text-muted-foreground">{point.note}</p>}
    </li>
  );
}

export interface ProgressProps extends ChartProps {
  /** Rows shown at first and added by "Show more". Default 12. */
  rows?: number;
}

export function Progress({ data: given, rows: first = 12, height = 48, onSelect, ...frame }: ProgressProps) {
  const data = given ?? NO_DATA;
  const [shown, setShown] = useState(first);
  const all = data.series.flatMap((s) => s.points.map((p) => ({ s, p })));
  const more = Math.min(Math.max(12, first), all.length - shown);
  return (
    <ChartFrame {...frame} type="progress" data={data} height={height} grows table={false} summary={describeChart("progress", data)}>
      {() => (
        <>
          <ul className="grid gap-3">
            {all.slice(0, shown).map(({ s, p }) => (
              <Row key={`${s.key}:${p.key}`} point={p} series={s} unit={data.unit} onSelect={onSelect} />
            ))}
          </ul>
          {more > 0 && (
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="outline" size="sm" className="ins-screen" onClick={() => setShown(shown + more)}>
                Show {more.toLocaleString("en-US")} more
              </Button>
              <span className="text-xs text-muted-foreground" role="status">
                {shown.toLocaleString("en-US")} of {all.length.toLocaleString("en-US")}
              </span>
            </div>
          )}
        </>
      )}
    </ChartFrame>
  );
}
