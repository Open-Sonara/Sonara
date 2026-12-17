"use client";

/**
 * Sonara Blend (Phase 42), W3: musical compatibility over time, one line from 0 to 100. A 2 px line on hairline gridlines
 * in the theme's chart color; a crosshair and a tooltip follow the pointer, and the arrow keys move it point by point
 * (Home and End jump), with the point read out. One series, so no legend: the title names it. The same points are always
 * there as a table. Points with a note ("Ben joined") carry a marker.
 */
import { useId, useState, type KeyboardEvent, type PointerEvent } from "react";
import { dayText } from "@/lib/blend/history";
import { cn } from "@/lib/utils";

export interface ScorePoint {
  day: string;
  score: number;
  note?: string | null;
}

const TICKS = [0, 25, 50, 75, 100];

/** Where each point sits, 0–1 across (by date) and 0–1 up. One point sits in the middle. */
export function pointPositions(points: readonly ScorePoint[]): { x: number; y: number }[] {
  const times = points.map((p) => Date.parse(`${p.day.slice(0, 10)}T00:00:00Z`));
  const first = Math.min(...times);
  const span = Math.max(...times) - first;
  return points.map((p, i) => ({ x: span > 0 ? (times[i] - first) / span : 0.5, y: Math.max(0, Math.min(100, p.score)) / 100 }));
}

export function pointText(point: ScorePoint): string {
  return `${dayText(point.day)}: ${Math.round(point.score)} of 100${point.note ? `. ${point.note}` : ""}`;
}

export function ScoreChart({ points, title, description, height = 180, testId }: { points: readonly ScorePoint[]; title: string; description?: string; height?: number; testId?: string }) {
  const id = useId();
  const [active, setActive] = useState<number | null>(null);
  const [said, setSaid] = useState("");
  if (points.length === 0) return null;
  const at = pointPositions(points);
  const path = at.map((p, i) => `${i === 0 ? "M" : "L"}${(p.x * 1000).toFixed(1)},${((1 - p.y) * 1000).toFixed(1)}`).join(" ");
  const last = points[points.length - 1];
  const summary = `${title}: ${points.length === 1 ? "one point" : `${points.length} points from ${dayText(points[0].day)} to ${dayText(last.day)}`}, now ${Math.round(last.score)} of 100. Use the arrow keys to go through them.`;

  const move = (index: number) => {
    const next = Math.max(0, Math.min(points.length - 1, index));
    setActive(next);
    setSaid(pointText(points[next]));
  };
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const keys: Record<string, number> = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 };
    if (event.key in keys) move((active ?? (keys[event.key] > 0 ? -1 : points.length)) + keys[event.key]);
    else if (event.key === "Home") move(0);
    else if (event.key === "End") move(points.length - 1);
    else if (event.key === "Escape") setActive(null);
    else return;
    event.preventDefault();
  };
  const onPointer = (event: PointerEvent<HTMLDivElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    if (box.width <= 0) return;
    const x = (event.clientX - box.left) / box.width;
    let nearest = 0;
    at.forEach((p, i) => {
      if (Math.abs(p.x - x) < Math.abs(at[nearest].x - x)) nearest = i;
    });
    setActive(nearest);
  };
  const shown = active !== null ? at[active] : null;

  return (
    <figure className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4 md:p-5" aria-labelledby={`${id}-title`} data-testid={testId}>
      <figcaption className="grid gap-0.5">
        <span id={`${id}-title`} className="text-sm font-semibold">
          {title}
        </span>
        {description && <span className="text-xs text-muted-foreground">{description}</span>}
      </figcaption>
      <div className="flex min-w-0 gap-2">
        <div className="relative w-8 shrink-0 text-right font-mono text-[0.65rem] text-muted-foreground" style={{ height }} aria-hidden>
          {TICKS.map((t) => (
            <span key={t} className="absolute right-0" style={{ bottom: `${t}%`, transform: "translateY(50%)" }}>
              {t}
            </span>
          ))}
        </div>
        <div className="min-w-0 flex-1">
          <div
            className="relative touch-pan-y rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
            style={{ height }}
            tabIndex={0}
            role="img"
            aria-label={summary}
            onKeyDown={onKey}
            onPointerMove={onPointer}
            onPointerLeave={() => setActive(null)}
            onBlur={() => setActive(null)}
            data-testid="score-chart-plot"
          >
            {TICKS.map((t) => (
              <div key={t} className="absolute inset-x-0 border-t border-border/70" style={{ bottom: `${t}%` }} aria-hidden />
            ))}
            <svg viewBox="0 0 1000 1000" preserveAspectRatio="none" className="absolute inset-0 size-full overflow-visible" aria-hidden>
              {points.length > 1 && (
                <path d={path} fill="none" className="stroke-chart" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
              )}
              {shown && <line x1={shown.x * 1000} x2={shown.x * 1000} y1={0} y2={1000} stroke="currentColor" className="text-muted-foreground/60" strokeWidth={1} vectorEffect="non-scaling-stroke" />}
            </svg>
            {at.map((p, i) =>
              points.length === 1 || points[i].note || i === active ? (
                <span
                  key={i}
                  aria-hidden
                  className={cn("absolute size-2.5 -translate-x-1/2 translate-y-1/2 rounded-full border-2 border-card bg-chart", i === active && "size-3.5")}
                  style={{ left: `${p.x * 100}%`, bottom: `${p.y * 100}%` }}
                />
              ) : null,
            )}
            {active !== null && shown && (
              <div
                role="presentation"
                className={cn(
                  "pointer-events-none absolute z-10 w-max max-w-56 rounded-lg border bg-popover px-2.5 py-1.5 text-xs shadow-md",
                  shown.x < 0.33 ? "left-0" : shown.x > 0.66 ? "right-0" : "-translate-x-1/2",
                )}
                style={{ ...(shown.x >= 0.33 && shown.x <= 0.66 ? { left: `${shown.x * 100}%` } : {}), bottom: `calc(${Math.min(shown.y, 0.8) * 100}% + 0.75rem)` }}
                data-testid="score-chart-tooltip"
              >
                <p className="font-medium">{dayText(points[active].day)}</p>
                <p className="tabular-nums">{Math.round(points[active].score)} of 100</p>
                {points[active].note && <p className="text-muted-foreground">{points[active].note}</p>}
              </div>
            )}
          </div>
          <div className="mt-1 flex justify-between font-mono text-[0.65rem] text-muted-foreground" aria-hidden>
            <span>{dayText(points[0].day)}</span>
            {points.length > 1 && <span>{dayText(last.day)}</span>}
          </div>
        </div>
      </div>
      <p className="sr-only" aria-live="polite">
        {said}
      </p>
      <details className="text-xs">
        <summary className="w-fit cursor-pointer rounded-sm py-1 text-muted-foreground outline-none select-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">Show as a table</summary>
        <div className="scrollbar-thin mt-2 max-h-64 overflow-auto">
          <table className="w-full text-left">
            <caption className="sr-only">{title}</caption>
            <thead>
              <tr className="text-muted-foreground">
                <th scope="col" className="py-1 pr-3 font-medium">
                  Day
                </th>
                <th scope="col" className="py-1 pr-3 text-right font-medium">
                  Score
                </th>
                <th scope="col" className="py-1 font-medium">
                  What happened
                </th>
              </tr>
            </thead>
            <tbody>
              {points.map((p, i) => (
                <tr key={`${p.day}:${i}`} className="border-t">
                  <th scope="row" className="py-1 pr-3 font-normal whitespace-nowrap">
                    {dayText(p.day)}
                  </th>
                  <td className="py-1 pr-3 text-right tabular-nums">{Math.round(p.score)} of 100</td>
                  <td className="py-1 text-muted-foreground">{p.note ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
