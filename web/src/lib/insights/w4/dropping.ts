/**
 * Sonara Insights (Phase 43, 58.35): where a dragged widget lands: before or after the widget under the pointer, or at the
 * end of a section. Pure geometry, so it can be tested without a browser.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Place } from "./dashboard";
import type { WidgetSize } from "./types";

export interface Rect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

export interface DropWidget extends Rect {
  id: string;
}

export interface DropSection extends Rect {
  widgets: DropWidget[];
}

export interface Drop {
  /** Counted without the dragged widget. */
  place: Place;
  /** Beside which widget the mark goes; null: into an empty section. */
  mark: { id: string; side: "before" | "after" } | null;
}

const away = (r: Rect, x: number, y: number) => Math.hypot(Math.max(r.left - x, 0, x - r.right), Math.max(r.top - y, 0, y - r.bottom));

/** `across`: whether widgets stand side by side (then left and right decide, otherwise above and below). */
export function dropAt(sections: readonly DropSection[], dragged: string, x: number, y: number, across: boolean): Drop | null {
  let best: { section: number; far: number } | null = null;
  sections.forEach((s, section) => {
    const far = away(s, x, y);
    if (!best || far < best.far) best = { section, far };
  });
  if (!best) return null;
  const { section } = best as { section: number };
  const rest = sections[section].widgets.filter((w) => w.id !== dragged);
  if (rest.length === 0) return { place: { section, index: 0 }, mark: null };
  let near = 0;
  rest.forEach((w, i) => {
    if (away(w, x, y) < away(rest[near], x, y)) near = i;
  });
  const w = rest[near];
  // Beside it when the pointer is at its height; otherwise it's above or below.
  const level = y >= w.top && y <= w.bottom;
  const after = across && level ? x > (w.left + w.right) / 2 : y > (w.top + w.bottom) / 2;
  return { place: { section, index: near + (after ? 1 : 0) }, mark: { id: w.id, side: after ? "after" : "before" } };
}

/** The size a widget gets when its corner is pulled by (dx, dy) pixels. */
export function pulledSize(from: WidgetSize, dx: number, dy: number, step: { column: number; row: number }, columns: number): WidgetSize {
  const clamp = (n: number, most: number) => Math.max(1, Math.min(most, n));
  return { w: step.column > 0 ? clamp(Math.round(from.w + dx / step.column), columns) : from.w, h: step.row > 0 ? clamp(Math.round(from.h + dy / step.row), 3) : from.h };
}

/** How far to scroll in one step while a widget is dragged near the edge of what scrolls. */
export function scrollBy(y: number, top: number, bottom: number, reach = 72, most = 16): number {
  if (y < top + reach) return -Math.ceil((Math.min(reach, top + reach - y) / reach) * most);
  if (y > bottom - reach) return Math.ceil((Math.min(reach, y - (bottom - reach)) / reach) * most);
  return 0;
}
