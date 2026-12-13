"use client";

/**
 * Sonara Time Machine (Phase 41), W1: the Timeline's heatmap as a keyboard grid (`role="grid"`, one tab stop, arrow
 * keys between cells, Home/End to a row's ends, Ctrl+Home/End to the grid's, Enter or Space to select, Enter again on
 * the selected cell to zoom in). `data-arrow-nav` keeps the player's arrow-key shortcuts out of it. Each cell's name
 * says when, how much was played and its state in words, so "no data", "no plays recorded", "paused", "left out" and
 * "imported totals only" never depend on color: they also look different (dashed, solid, striped, dotted outlines).
 * Nothing animates when the system or Sonara's theme asks for less movement. `GridTable` is the same data as a table.
 */
import { type KeyboardEvent, useEffect, useRef, useState } from "react";
import { chapterColor } from "@/lib/timemachine/chapters";
import { countLabel, formatListening } from "@/lib/timemachine/format";
import { scrollOptions } from "@/lib/timemachine/motion";
import { BUCKET_STATE_LABELS, findCell, type Grid, type GridCell, gridCells, markerText, moveInGrid, STATE_ORDER, type TimelinePlace } from "@/lib/timemachine/timeline";
import type { BucketState } from "@/lib/timemachine/types";
import { cn } from "@/lib/utils";

const LEVEL_CLASS = ["", "bg-chart/25", "bg-chart/45", "bg-chart/70", "bg-chart text-brand-foreground"];

/** How a cell looks for its state (and activity level): never the same for "no data" and "silent". */
export function cellLook(state: BucketState, level: number): string {
  switch (state) {
    case "activity":
      return cn("border-transparent", LEVEL_CLASS[Math.max(1, Math.min(4, level))]);
    case "silent":
      return "border-border bg-muted";
    case "no_data":
      return "border-dashed border-muted-foreground/50 bg-transparent text-muted-foreground";
    case "paused":
      return "border-border bg-[repeating-linear-gradient(135deg,var(--muted)_0_3px,transparent_3px_6px)] text-muted-foreground";
    case "excluded":
      return "border-dotted border-muted-foreground/70 bg-transparent text-muted-foreground";
    case "aggregate_only":
      return "border-dashed border-chart/60 bg-chart/10 text-muted-foreground";
    default:
      return "border-border";
  }
}

export interface HeatGridProps {
  grid: Grid;
  /** The row headers' column name ("Year", "Month", "Week", "Hours"). */
  corner: string;
  /** The selected cell's key. */
  selected: string | null;
  onSelect: (cell: GridCell) => void;
  /** Zoom into a cell (Enter on the selected cell, or a double click). */
  onOpen: (place: TimelinePlace) => void;
  reducedMotion: boolean;
  /** Asked once the grid renders: true to focus its current cell (after zooming with the keyboard). */
  takeFocus?: () => boolean;
  /** An id that describes the grid (the keyboard help). */
  describedBy?: string;
  compact?: boolean;
}

export function HeatGrid({ grid, corner, selected, onSelect, onOpen, reducedMotion, takeFocus, describedBy, compact }: HeatGridProps) {
  const table = useRef<HTMLTableElement>(null);
  const [focusKey, setFocusKey] = useState<string | null>(selected);
  const moved = useRef(false);
  const start = findCell(grid, focusKey) ?? findCell(grid, selected);
  const activeKey = start ? grid.rows[start.r].cells[start.c]?.key ?? null : null;

  useEffect(() => {
    const keyboard = moved.current;
    moved.current = false;
    if (!keyboard && !(takeFocus?.() ?? false)) return;
    const el = Array.from(table.current?.querySelectorAll<HTMLElement>("[data-cell]") ?? []).find((node) => node.dataset.cell === activeKey);
    if (!el) return;
    el.focus({ preventScroll: true });
    el.scrollIntoView?.(scrollOptions(reducedMotion));
    // takeFocus is read once per render of a new cell, not tracked
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeKey, reducedMotion]);

  const onKeyDown = (event: KeyboardEvent<HTMLTableCellElement>, cell: GridCell, r: number, c: number) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (event.key === "Enter" && selected === cell.key && cell.opens) onOpen(cell.opens);
      else onSelect(cell);
      return;
    }
    const next = moveInGrid(grid, r, c, event.key, event.ctrlKey || event.metaKey);
    if (!next) return;
    event.preventDefault();
    const target = grid.rows[next.r].cells[next.c];
    if (!target) return;
    moved.current = true;
    setFocusKey(target.key);
  };

  return (
    <div className="scrollbar-thin -mx-1 overflow-x-auto px-1 pb-1">
      <table ref={table} role="grid" aria-label={grid.label} aria-describedby={describedBy} data-arrow-nav className="border-separate border-spacing-[3px]" data-testid="timeline-grid">
        <thead>
          <tr>
            <th scope="col" className="px-1 text-left text-xs font-medium text-muted-foreground">
              <span className="sr-only">{corner}</span>
            </th>
            {grid.columns.map((col, i) => (
              <th key={i} scope="col" className="px-0.5 text-center text-[0.7rem] font-medium text-muted-foreground">
                <span aria-hidden>{col}</span>
                <span className="sr-only">{grid.columnNames[i]}</span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {grid.rows.map((row, r) => (
            <tr key={row.key}>
              <th scope="row" className="pr-2 text-left text-xs font-medium whitespace-nowrap text-muted-foreground">
                {row.header}
              </th>
              {row.cells.map((cell, c) => {
                if (!cell) return <td key={c} role="gridcell" className={compact ? "size-7" : "size-8"} />;
                const isSelected = selected === cell.key;
                return (
                  <td
                    key={cell.key}
                    role="gridcell"
                    data-cell={cell.key}
                    data-state={cell.state}
                    tabIndex={cell.key === activeKey ? 0 : -1}
                    aria-selected={isSelected}
                    onClick={() => {
                      setFocusKey(cell.key);
                      onSelect(cell);
                    }}
                    onDoubleClick={() => cell.opens && onOpen(cell.opens)}
                    onKeyDown={(e) => onKeyDown(e, cell, r, c)}
                    className={cn(
                      "relative cursor-pointer rounded-md border text-center align-middle text-[0.7rem] tabular-nums outline-none",
                      compact ? "size-7 min-w-7" : "size-8 min-w-8",
                      !reducedMotion && "motion-safe:transition-colors",
                      cellLook(cell.state, cell.level),
                      "focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                      isSelected && "ring-2 ring-foreground ring-offset-1 ring-offset-background",
                    )}
                  >
                    <span className="sr-only">{cell.label}</span>
                    <span aria-hidden>{cell.text}</span>
                    {cell.points.length > 0 && <span aria-hidden className="absolute top-0.5 right-0.5 size-1.5 rounded-full bg-chart-4" />}
                    {cell.overlays.length > 0 && (
                      <span aria-hidden className="absolute inset-x-1 bottom-0.5 flex h-0.5 gap-px overflow-hidden rounded-full">
                        {cell.overlays.slice(0, 3).map((o, i) => (
                          // a life chapter in its own colour (as on its page), an era in the eras' colour
                          <span key={`${o.kind}-${o.id ?? i}`} className={cn("h-full flex-1", !(o.kind === "chapter" && o.id) && "bg-chart-2")} style={o.kind === "chapter" && o.id ? { background: chapterColor(o.id) } : undefined} />
                        ))}
                      </span>
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** What each look means, in words. */
export function GridLegend({ states, showMarkers }: { states: readonly BucketState[]; showMarkers: boolean }) {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-2 text-xs text-muted-foreground" aria-label="Legend" data-testid="timeline-legend">
      <li className="flex items-center gap-1.5">
        <span aria-hidden className="flex gap-0.5">
          {[1, 2, 3, 4].map((l) => (
            <span key={l} className={cn("size-3.5 rounded-sm border", cellLook("activity", l))} />
          ))}
        </span>
        {BUCKET_STATE_LABELS.activity} (fewer to more)
      </li>
      {STATE_ORDER.filter((s) => s !== "activity" && states.includes(s)).map((s) => (
        <li key={s} className="flex items-center gap-1.5">
          <span aria-hidden className={cn("size-3.5 rounded-sm border", cellLook(s, 0))} />
          {BUCKET_STATE_LABELS[s]}
        </li>
      ))}
      {showMarkers && (
        <>
          <li className="flex items-center gap-1.5">
            <span aria-hidden className="relative size-3.5 rounded-sm border border-border">
              <span className="absolute top-0.5 right-0.5 size-1.5 rounded-full bg-chart-4" />
            </span>
            Has markers
          </li>
          <li className="flex items-center gap-1.5">
            <span aria-hidden className="relative size-3.5 rounded-sm border border-border">
              <span className="absolute inset-x-0.5 bottom-0.5 h-0.5 rounded-full bg-chart-2" />
            </span>
            In an era or a life chapter (each chapter in its own colour)
          </li>
        </>
      )}
    </ul>
  );
}

/** The grid as a plain table: every cell with its state, plays, listening time and markers. */
export function GridTable({ grid }: { grid: Grid }) {
  const cells = gridCells(grid);
  // It scrolls (a year has 365 rows), so it takes focus to be scrolled with the keyboard and is named for that stop.
  return (
    <div
      role="region"
      aria-label={`${grid.label}, as a table`}
      tabIndex={0}
      className="scrollbar-thin max-h-[28rem] overflow-auto rounded-xl border outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <table className="w-full text-sm" data-testid="timeline-table">
        <caption className="sr-only">{grid.label}, as a table</caption>
        <thead className="sticky top-0 bg-background">
          <tr className="text-left text-xs text-muted-foreground">
            <th scope="col" className="px-3 py-2 font-medium">
              When
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              State
            </th>
            <th scope="col" className="px-3 py-2 text-right font-medium">
              Plays
            </th>
            <th scope="col" className="px-3 py-2 text-right font-medium">
              Listening time
            </th>
            <th scope="col" className="px-3 py-2 font-medium">
              Markers
            </th>
          </tr>
        </thead>
        <tbody>
          {cells.map((cell) => (
            <tr key={cell.key} className="border-t">
              <th scope="row" className="px-3 py-1.5 text-left font-normal">
                {cell.name}
              </th>
              <td className="px-3 py-1.5">{BUCKET_STATE_LABELS[cell.state]}</td>
              <td className="px-3 py-1.5 text-right tabular-nums">{cell.plays > 0 ? cell.plays.toLocaleString("en-US") : "—"}</td>
              <td className="px-3 py-1.5 text-right tabular-nums">
                {cell.listened_ms > 0 ? formatListening(cell.listened_ms) : "—"}
                {cell.unknown_duration > 0 && <span className="block text-xs text-muted-foreground">{countLabel(cell.unknown_duration, "play")} without a known length</span>}
              </td>
              <td className="px-3 py-1.5 text-xs">{[...cell.overlays, ...cell.points].map(markerText).join("; ") || "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
