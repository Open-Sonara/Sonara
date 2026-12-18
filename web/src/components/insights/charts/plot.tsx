"use client";

/**
 * The surface every drawn chart sits on: it measures itself, is one tab stop with arrow keys between the marks, finds
 * the mark under a mouse, pen or finger, shows its tooltip beside it (never on top of it), says it to screen readers and
 * hands it to `onSelect`. `role="application"` because arrow keys have to reach the chart rather than a screen reader's
 * own reading keys; the sentence and the table in the frame are there for everyone who'd rather read.
 */
import { type KeyboardEvent, type PointerEvent, type ReactNode, type Ref, useCallback, useEffect, useRef, useState } from "react";
import { type ChartSelection, type MarkPlace, markAt, moveMark, placeTooltip, textWidth } from "@/lib/insights/chart";
import { cn } from "@/lib/utils";
import { Swatch, type SwatchKind } from "./patterns";

export interface TipRow {
  label?: string;
  value: string;
  swatch?: { kind: SwatchKind; color?: string; slot?: number | null };
  /** The row of the mark itself, among the others at the same place. */
  strong?: boolean;
}

export interface Tip {
  title: string;
  rows: TipRow[];
  notes?: string[];
}

export interface Mark extends MarkPlace {
  tip: Tip;
  /** What Enter or a click opens; left out where there's nothing to open (gaps, "Other"). */
  choose?: ChartSelection;
}

export interface PlotSize {
  width: number;
  height: number;
  /** The interface's text size (1 = 16 px): text in a chart grows with it. */
  scale: number;
}

/** Measures the element the returned ref is on. Until then, and where nothing is laid out (tests), the fallback. */
export function usePlotSize(height: number, width = 640): [Ref<HTMLDivElement>, PlotSize] {
  const [size, setSize] = useState<PlotSize | null>(null);
  const ref = useCallback((el: HTMLDivElement | null) => {
    if (!el) return;
    const read = () => {
      const w = Math.round(el.clientWidth);
      const h = Math.round(el.clientHeight);
      if (w <= 0) return;
      const rem = Number.parseFloat(getComputedStyle(document.documentElement).fontSize) / 16;
      const scale = Number.isFinite(rem) && rem > 0 ? Math.min(2, Math.max(0.75, rem)) : 1;
      setSize((was) => (was && was.width === w && was.height === h && was.scale === scale ? was : { width: w, height: h, scale }));
    };
    read();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(read);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, size ? { ...size, height: size.height || height } : { width, height, scale: 1 }];
}

export function tipText(tip: Tip): string {
  const rows = tip.rows.map((r) => [r.label, r.value].filter(Boolean).join(": "));
  return [tip.title, rows.join(", "), ...(tip.notes ?? [])].filter(Boolean).join(". ");
}

function TipBox({ tip, box, bounds, hint, aside }: { tip: Tip; box: MarkPlace["box"]; bounds: { w: number; h: number }; hint: string | null; aside: boolean }) {
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  // Measured as it's attached and after every change, before the browser paints.
  const measure = (el: HTMLDivElement | null) => {
    if (!el || el.offsetWidth === 0) return;
    const next = { w: el.offsetWidth, h: el.offsetHeight };
    if (!size || size.w !== next.w || size.h !== next.h) setSize(next);
  };
  const lines = 1 + tip.rows.length + (tip.notes?.length ?? 0) + (hint ? 1 : 0);
  const guess = { w: Math.min(240, Math.max(...[tip.title, ...tip.rows.map((r) => `${r.label ?? ""}  ${r.value}`), ...(tip.notes ?? [])].map((t) => textWidth(t, 12))) + 24), h: lines * 17 + 14 };
  const place = placeTooltip(box, size ?? guess, bounds, { aside });
  return (
    <div
      ref={measure}
      data-testid="chart-tooltip"
      data-side={place.side}
      className="ins-screen pointer-events-none absolute z-20 grid w-max max-w-60 gap-0.5 rounded-lg border bg-popover px-2.5 py-1.5 text-xs text-popover-foreground shadow-md"
      style={{ left: place.left, top: place.top }}
      aria-hidden
    >
      <p className="font-medium break-words">{tip.title}</p>
      {tip.rows.map((r, i) => (
        <p key={i} className="flex items-baseline gap-1.5">
          {r.swatch && (
            <span className="self-center">
              <Swatch {...r.swatch} small />
            </span>
          )}
          <span className={cn("font-semibold tabular-nums", tip.rows.length > 1 && !r.strong && "font-normal")}>{r.value}</span>
          {r.label && <span className="min-w-0 truncate text-muted-foreground">{r.label}</span>}
        </p>
      ))}
      {tip.notes?.map((note, i) => (
        <p key={i} className="text-muted-foreground">
          {note}
        </p>
      ))}
      {hint && <p className="text-muted-foreground">{hint}</p>}
    </div>
  );
}

export interface PlotProps {
  frame: Ref<HTMLDivElement>;
  size: PlotSize;
  marks: readonly Mark[];
  /** The chart's title: what the tab stop is called. */
  title: string;
  /** Id of the sentence that describes the chart. */
  describedBy?: string;
  /** "x": the pointer picks the nearest place along the axis. Default: the mark it's on or close to. */
  along?: "x" | "xy";
  /** Where the arrow keys start: the end of the first row where time runs along it, the place of a mark, otherwise the first mark (the default). */
  start?: "first" | "last" | number;
  onSelect?: (selection: ChartSelection) => void;
  /** Draws the marks; `active` is the one under the pointer or the keyboard. */
  children: (active: number | null) => ReactNode;
  className?: string;
  /** A height in px for charts that grow with their rows; otherwise the plot fills the frame. */
  fixedHeight?: number;
  fixedWidth?: number;
  /** Finds the mark at a point where boxes don't describe the marks (slices, tiles, bands). */
  hit?: (x: number, y: number) => number | null;
  testId?: string;
}

export function Plot({ frame, size, marks, title, describedBy, along = "xy", start = "first", onSelect, children, className, fixedHeight, fixedWidth, hit, testId = "chart-plot" }: PlotProps) {
  const [at, setAt] = useState<{ index: number; by: "key" | "mouse" | "touch" } | null>(null);
  const [said, setSaid] = useState("");
  const last = useRef<number | null>(null);
  /** The mark the last tap showed. */
  const tapped = useRef<number | null>(null);
  const active = at && at.index < marks.length ? at.index : null;
  const mark = active !== null ? marks[active] : null;

  useEffect(() => {
    if (!at || at.by === "key") return;
    // A tooltip opened by a pointer goes away with Escape too, wherever the focus is.
    const close = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setAt(null);
    };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [at]);

  const go = (index: number) => {
    last.current = index;
    setAt({ index, by: "key" });
    setSaid(tipText(marks[index].tip));
  };
  const choose = (index: number | null) => {
    const selection = index !== null ? marks[index]?.choose : undefined;
    if (selection) onSelect?.(selection);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || marks.length === 0) return;
    if (event.key === "Enter" || event.key === " ") {
      // Space on the page would play or pause, and scroll.
      event.preventDefault();
      event.stopPropagation();
      choose(active);
      return;
    }
    if (event.key === "Escape") {
      if (active !== null) {
        event.stopPropagation();
        setAt(null);
      }
      return;
    }
    const from = active ?? last.current;
    const next = from === null || from >= marks.length ? (event.key.startsWith("Arrow") ? first() : moveMark(marks, 0, event.key, event.ctrlKey || event.metaKey)) : moveMark(marks, from, event.key, event.ctrlKey || event.metaKey);
    if (next === null) return;
    event.preventDefault();
    go(next);
  };
  const first = () => (typeof start === "number" ? Math.max(0, Math.min(marks.length - 1, start)) : start === "last" ? (moveMark(marks, 0, "End") ?? 0) : 0);
  const under = (event: PointerEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return null;
    if (hit) return hit(event.clientX - rect.left, event.clientY - rect.top);
    return markAt(marks, event.clientX - rect.left, event.clientY - rect.top, { along, reach: event.pointerType === "touch" ? 32 : 16 });
  };
  const selectable = Boolean(onSelect && mark?.choose);

  return (
    <div
      ref={frame}
      role="application"
      aria-roledescription="chart"
      aria-label={title}
      aria-describedby={describedBy}
      tabIndex={0}
      data-arrow-nav
      data-testid={testId}
      className={cn("relative min-h-0 min-w-0 flex-1 touch-pan-y rounded-md outline-none select-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-card", selectable && "cursor-pointer", className)}
      style={fixedHeight ? { height: fixedHeight, width: fixedWidth, flex: "none" } : undefined}
      onKeyDown={onKeyDown}
      onFocus={(event) => {
        // Arriving with the keyboard shows where you are; a click has its own mark already.
        if (at === null && marks.length > 0 && event.currentTarget.matches(":focus-visible")) go(last.current !== null && last.current < marks.length ? last.current : first());
      }}
      onBlur={() => {
        tapped.current = null;
        setAt(null);
        setSaid("");
      }}
      onPointerMove={(event) => {
        const index = under(event);
        if (index === null) {
          if (at?.by === "mouse") setAt(null);
        } else if (index !== at?.index || at.by !== "mouse") setAt({ index, by: event.pointerType === "touch" ? "touch" : "mouse" });
      }}
      onPointerLeave={(event) => {
        // Lifting a finger keeps the tooltip; a mouse takes it along.
        if (event.pointerType !== "touch" && at?.by === "mouse") setAt(null);
      }}
      onPointerUp={(event) => {
        const index = under(event);
        if (index === null) return;
        last.current = index;
        if (event.pointerType !== "touch") {
          if (event.button === 0) choose(index);
          return;
        }
        // The first tap shows what's there, the second one opens it.
        if (at?.by === "touch" && tapped.current === index) choose(index);
        tapped.current = index;
        setAt({ index, by: "touch" });
      }}
    >
      <svg width="100%" height={size.height} viewBox={`0 0 ${size.width} ${size.height}`} className="block overflow-visible" aria-hidden focusable="false">
        {children(active)}
        {mark && at?.by === "key" && (
          <rect x={mark.box.x - 3} y={mark.box.y - 3} width={mark.box.w + 6} height={mark.box.h + 6} rx={4} fill="none" stroke="var(--ins-ink)" strokeWidth={1.5} data-testid="chart-focus" />
        )}
      </svg>
      {mark && <TipBox aside={along === "x"} tip={mark.tip} box={mark.box} bounds={{ w: size.width, h: size.height }} hint={selectable ? (at?.by === "touch" ? "Tap again to open" : at?.by === "key" ? "Enter to open" : "Click to open") : null} />}
      <p className="sr-only" aria-live="polite">
        {said}
      </p>
    </div>
  );
}
