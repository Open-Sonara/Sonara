/** Moving through a chart with the keyboard, finding the mark under a pointer, and where its tooltip goes. */

export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** A mark's place among the others: rows are series (or weekdays), columns are places along the axis. */
export interface MarkPlace {
  row: number;
  col: number;
  box: Box;
}

export const CHART_KEYS = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"];

/**
 * Where a key leads from the mark at `at` (its place in `marks`): left and right along a row, up and down between rows
 * to the nearest column; with a single row (or column) both pairs go to the next and the one before. Home and End go
 * to the ends of the row (with Ctrl: of everything), Page Up and Page Down a tenth of the row. Null for other keys.
 */
export function moveMark(marks: readonly MarkPlace[], at: number, key: string, ctrl = false): number | null {
  if (!CHART_KEYS.includes(key) || marks.length === 0) return null;
  const order = marks.map((_, i) => i).sort((a, b) => marks[a].row - marks[b].row || marks[a].col - marks[b].col);
  const here = marks[at] ?? marks[order[0]];
  const row = order.filter((i) => marks[i].row === here.row);
  const rows = [...new Set(order.map((i) => marks[i].row))];
  const singleRow = rows.length === 1;
  const singleCol = row.length === 1 && rows.every((r) => order.filter((i) => marks[i].row === r).length === 1);
  const line = singleCol ? order : row;
  const place = line.indexOf(at);
  const step = (by: number) => line[Math.max(0, Math.min(line.length - 1, place + by))];
  if (key === "Home") return ctrl ? order[0] : line[0];
  if (key === "End") return ctrl ? order[order.length - 1] : line[line.length - 1];
  const page = Math.max(1, Math.round(line.length / 10));
  if (key === "PageUp") return step(-page);
  if (key === "PageDown") return step(page);
  if (key === "ArrowRight") return step(1);
  if (key === "ArrowLeft") return step(-1);
  if (singleRow || singleCol) return step(key === "ArrowDown" ? 1 : -1);
  const next = rows[rows.indexOf(here.row) + (key === "ArrowDown" ? 1 : -1)];
  if (next === undefined) return at;
  return order.filter((i) => marks[i].row === next).reduce((best, i) => (Math.abs(marks[i].col - here.col) < Math.abs(marks[best].col - here.col) ? i : best));
}

function away(v: number, from: number, size: number): number {
  return v < from ? from - v : v > from + size ? v - from - size : 0;
}

/**
 * The mark a pointer means: the one it's on, otherwise the nearest within `reach` px, so small marks are easy to hit.
 * `along: "x"` looks for the nearest column first (lines and columns: people aim at a date, not at a 2 px line).
 */
export function markAt(marks: readonly { box: Box }[], x: number, y: number, opts: { along?: "x" | "xy"; reach?: number } = {}): number | null {
  const reach = opts.reach ?? 24;
  let best: number | null = null;
  let score = Infinity;
  marks.forEach(({ box }, i) => {
    const dx = away(x, box.x, box.w);
    const dy = away(y, box.y, box.h);
    const middle = Math.hypot(x - box.x - box.w / 2, y - box.y - box.h / 2);
    let s: number;
    if (opts.along === "x") s = Math.abs(x - box.x - box.w / 2) * 10_000 + Math.abs(y - box.y - box.h / 2);
    else {
      const d = Math.hypot(dx, dy);
      if (d > reach) return;
      s = d * 10_000 + middle;
    }
    if (s < score) {
      score = s;
      best = i;
    }
  });
  return best;
}

export interface Placement {
  left: number;
  top: number;
  side: "above" | "below" | "left" | "right";
}

/**
 * A tooltip of `size` beside `mark`, never on top of it: above, else below, else at the side with more room (`aside`:
 * the side before below, for columns, where below is the rest of the column). Sideways it stays inside `bounds`; `room`
 * is how far it may stick out above and below them.
 */
export function placeTooltip(mark: Box, size: { w: number; h: number }, bounds: { w: number; h: number }, opts: { gap?: number; room?: number; aside?: boolean } = {}): Placement {
  const gap = opts.gap ?? 8;
  const room = opts.room ?? 48;
  const left = Math.max(0, Math.min(bounds.w - size.w, mark.x + mark.w / 2 - size.w / 2));
  const above = mark.y - gap - size.h;
  if (above >= -room) return { left, top: above, side: "above" };
  const below = mark.y + mark.h + gap;
  const right = bounds.w - mark.x - mark.w >= mark.x;
  const x = right ? mark.x + mark.w + gap : mark.x - gap - size.w;
  const beside = x >= 0 && x + size.w <= bounds.w;
  // No room at either side (a mark as wide as the chart): below it, even if that's outside.
  if (!beside || (!opts.aside && below + size.h <= bounds.h + room)) return { left, top: below, side: "below" };
  const top = Math.max(-room, Math.min(bounds.h + room - size.h, mark.y + mark.h / 2 - size.h / 2));
  return { left: x, top, side: right ? "right" : "left" };
}
