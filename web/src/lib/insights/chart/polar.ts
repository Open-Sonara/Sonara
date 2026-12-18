/** Circles: donut slices and radar spokes. Angles are in turns (0–1), clockwise from the top. */

export interface Slice {
  index: number;
  start: number;
  end: number;
  share: number;
}

const TAU = Math.PI * 2;

export function pointAt(cx: number, cy: number, r: number, turn: number): { x: number; y: number } {
  const a = turn * TAU - Math.PI / 2;
  return { x: cx + r * Math.cos(a), y: cy + r * Math.sin(a) };
}

/** Slices in the order given. `whole` (when larger than the sum) leaves the rest of the ring open. */
export function donutSlices(values: readonly (number | null)[], whole?: number | null): Slice[] {
  const sum = values.reduce<number>((s, v) => s + Math.max(0, v ?? 0), 0);
  const total = Math.max(sum, whole ?? 0);
  if (total <= 0) return [];
  let at = 0;
  const out: Slice[] = [];
  values.forEach((v, index) => {
    if (v === null || v <= 0) return;
    const share = v / total;
    out.push({ index, start: at, end: at + share, share });
    at += share;
  });
  return out;
}

/** The box around a ring segment. */
export function sliceBox(cx: number, cy: number, inner: number, outer: number, start: number, end: number): { x: number; y: number; w: number; h: number } {
  // The furthest points are at the ends and where the arc passes the top, the right, the bottom or the left.
  const turns = [start, end, ...[0, 0.25, 0.5, 0.75, 1].filter((t) => t > start && t < end)];
  const points = turns.flatMap((t) => [pointAt(cx, cy, inner, t), pointAt(cx, cy, outer, t)]);
  const x = Math.min(...points.map((p) => p.x));
  const y = Math.min(...points.map((p) => p.y));
  return { x, y, w: Math.max(...points.map((p) => p.x)) - x, h: Math.max(...points.map((p) => p.y)) - y };
}

const n = (v: number) => v.toFixed(2);

/** A ring segment between two radii with `gap` px of air on both sides, kept at least a sliver wide. */
export function arcPath(cx: number, cy: number, inner: number, outer: number, start: number, end: number, gap = 2): string {
  if (end - start >= 1 - 1e-9) {
    // A full circle needs two halves: an arc can't end where it starts.
    const ring = (r: number, sweep: 0 | 1) => `M${n(cx)},${n(cy - r)}A${n(r)},${n(r)} 0 1 ${sweep} ${n(cx)},${n(cy + r)}A${n(r)},${n(r)} 0 1 ${sweep} ${n(cx)},${n(cy - r)}Z`;
    return `${ring(outer, 1)}${ring(inner, 0)}`;
  }
  const trim = (r: number) => Math.min(gap / 2 / (TAU * r), (end - start) / 2 - 0.0004);
  const large = end - start > 0.5 ? 1 : 0;
  const o0 = pointAt(cx, cy, outer, start + trim(outer));
  const o1 = pointAt(cx, cy, outer, end - trim(outer));
  const i1 = pointAt(cx, cy, inner, end - trim(inner));
  const i0 = pointAt(cx, cy, inner, start + trim(inner));
  return `M${n(o0.x)},${n(o0.y)}A${n(outer)},${n(outer)} 0 ${large} 1 ${n(o1.x)},${n(o1.y)}L${n(i1.x)},${n(i1.y)}A${n(inner)},${n(inner)} 0 ${large} 0 ${n(i0.x)},${n(i0.y)}Z`;
}

/** The corners of a radar shape: one per axis, null where there's no value. `at` is 0 (center) to 1 (rim). */
export function radarPoints(values: readonly (number | null)[], cx: number, cy: number, r: number, at: (v: number) => number): ({ x: number; y: number } | null)[] {
  return values.map((v, i) => (v === null ? null : pointAt(cx, cy, r * Math.max(0, Math.min(1, at(v))), i / values.length)));
}

/** A closed shape when every corner is known; otherwise only the sides between two known neighbors. */
export function radarPath(points: readonly ({ x: number; y: number } | null)[]): { d: string; closed: boolean } {
  const closed = points.every(Boolean);
  if (closed) return { d: `${points.map((p, i) => `${i ? "L" : "M"}${n(p!.x)},${n(p!.y)}`).join("")}Z`, closed };
  const parts: string[] = [];
  points.forEach((p, i) => {
    const q = points[(i + 1) % points.length];
    if (p && q) parts.push(`M${n(p.x)},${n(p.y)}L${n(q.x)},${n(q.y)}`);
  });
  return { d: parts.join(""), closed: false };
}
