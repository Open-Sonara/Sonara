/** Less to draw when there's more data than pixels. Each way says what it did (`note`), and the table keeps every row. */
import { sumBefore } from "./prepare";
import type { ChartPoint } from "./types";

/**
 * Largest-triangle-three-buckets: picks `most` of the points so the line keeps its peaks and dips. Returns their
 * places; the first and last always stay. Unknown values split the line, so pass one stretch at a time.
 */
export function thinLine(points: readonly { x: number; y: number }[], most: number): number[] {
  const n = points.length;
  if (n <= most || most < 3) return points.map((_, i) => i);
  const out = [0];
  const size = (n - 2) / (most - 2);
  let a = 0;
  for (let b = 0; b < most - 2; b++) {
    const from = Math.floor(b * size) + 1;
    const to = Math.min(n - 1, Math.floor((b + 1) * size) + 1);
    const nextTo = Math.min(n, Math.floor((b + 2) * size) + 1);
    let ax = 0;
    let ay = 0;
    for (let i = to; i < nextTo; i++) {
      ax += points[i].x;
      ay += points[i].y;
    }
    const count = Math.max(1, nextTo - to);
    ax /= count;
    ay /= count;
    let best = from;
    let area = -1;
    for (let i = from; i < to; i++) {
      const s = Math.abs((points[a].x - ax) * (points[i].y - points[a].y) - (points[a].x - points[i].x) * (ay - points[a].y));
      if (s > area) {
        area = s;
        best = i;
      }
    }
    out.push(best);
    a = best;
  }
  out.push(n - 1);
  return out;
}

/**
 * Neighboring points as one: added up where values may be (`add`), otherwise the highest of them. Unknown only when all
 * of it is; with a gap inside it says so.
 */
export function mergePoints(group: readonly ChartPoint[], add: boolean): ChartPoint {
  const first = group[0];
  const last = group[group.length - 1];
  const merge = (values: (number | null | undefined)[]) => {
    const known = values.filter((v): v is number => typeof v === "number");
    if (known.length === 0) return null;
    return add ? known.reduce((a, b) => a + b, 0) : known.reduce((a, b) => Math.max(a, b));
  };
  const unknown = group.filter((p) => p.value === null).length;
  return {
    key: first.key,
    label: first.label,
    longLabel: group.length > 1 ? `${first.longLabel ?? first.label} – ${last.longLabel ?? last.label}` : first.longLabel,
    value: merge(group.map((p) => p.value)),
    ...(group.some((p) => p.previous !== undefined) ? { previous: add ? sumBefore(group) : merge(group.map((p) => p.previous)) } : {}),
    ...(group.some((p) => p.estimated) ? { estimated: true } : {}),
    ...(unknown > 0 && unknown < group.length ? { note: `${unknown} of ${group.length} not recorded` } : {}),
    grouped: group.length,
  };
}

/** Neighboring points together, `size` at a time (see `mergePoints`). */
export function groupPoints(points: readonly ChartPoint[], size: number, add: boolean): ChartPoint[] {
  if (size <= 1) return [...points];
  const out: ChartPoint[] = [];
  for (let i = 0; i < points.length; i += size) {
    const group = points.slice(i, i + size);
    out.push(group.length === 1 ? group[0] : mergePoints(group, add));
  }
  return out;
}

/**
 * The `most` largest points, and the rest as one "Other" where values may be added up. Keeps the given order of the
 * ones that stay. `left` is how many were folded away or left out.
 */
export function topPoints(points: readonly ChartPoint[], most: number, add: boolean, other = "Other"): { points: ChartPoint[]; left: number } {
  if (points.length <= most) return { points: [...points], left: 0 };
  const own = points.findIndex((p) => p.key === "other");
  const ranked = points.map((p, i) => ({ p, i })).filter(({ i }) => i !== own);
  ranked.sort((a, b) => (b.p.value ?? -Infinity) - (a.p.value ?? -Infinity) || a.i - b.i);
  const keep = new Set(ranked.slice(0, most).map(({ i }) => i));
  const rest = points.filter((_, i) => !keep.has(i));
  const kept = points.filter((_, i) => keep.has(i));
  const known = rest.filter((p) => p.value !== null);
  if (!add || known.length === 0) return { points: kept, left: rest.length };
  const folded = own >= 0 && rest.length === 1 ? rest[0] : null;
  return {
    points: [
      ...kept,
      folded ?? {
        key: "other",
        label: other,
        longLabel: `${other} (${rest.length.toLocaleString("en-US")})`,
        value: known.reduce((s, p) => s + p.value!, 0),
        ...(rest.some((p) => p.previous !== undefined) ? { previous: sumBefore(rest) } : {}),
        ...(rest.some((p) => p.estimated) ? { estimated: true } : {}),
        grouped: rest.length,
      },
    ],
    left: rest.length,
  };
}

export interface PointBin {
  /** The places of the points in it. */
  members: number[];
  x: number;
  y: number;
}

/** Scattered points gathered into a grid of `size` px, each bin at the average place of its members. */
export function binPoints2d(points: readonly { x: number; y: number }[], size: number): PointBin[] {
  const bins = new Map<string, PointBin>();
  points.forEach((p, i) => {
    const key = `${Math.floor(p.x / size)}:${Math.floor(p.y / size)}`;
    const bin = bins.get(key);
    if (!bin) bins.set(key, { members: [i], x: p.x, y: p.y });
    else {
      const n = bin.members.length;
      bin.x = (bin.x * n + p.x) / (n + 1);
      bin.y = (bin.y * n + p.y) / (n + 1);
      bin.members.push(i);
    }
  });
  return [...bins.values()].sort((a, b) => a.x - b.x || a.y - b.y);
}
