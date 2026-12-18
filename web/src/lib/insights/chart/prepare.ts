/** Series brought onto one axis: the same places in the same order, with a place for everything that has no value. */
import { fillTime, hourLabels, parseTimeKey, stepsBetween, timeKey, timeLabel } from "./time";
import type { ChartData, ChartPoint, ChartSeries } from "./types";
import { isAdditive } from "./units";

export interface AxisPlace {
  key: string;
  label: string;
  longLabel: string;
  /** Time axes: where the step starts. */
  t?: number;
}

export interface Prepared {
  places: AxisPlace[];
  /** Every series has one point per place. */
  series: ChartSeries[];
  /** Places where no series has a value. */
  unknown: boolean[];
}

/** The points of a time axis with their names, where a page that makes its data by hand left them empty. */
export function named<T extends Pick<ChartData, "axis" | "bucket" | "series">>(data: T): T {
  if (data.axis !== "time" || !data.series.some((s) => s.points.some((p) => !p.label))) return data;
  return {
    ...data,
    series: data.series.map((s) => {
      const long = data.bucket === "hour" ? hourLabels(s.points.map((p) => p.key)) : null;
      return { ...s, points: s.points.map((p, i) => (p.label || !parseTimeKey(p.key) ? p : { ...p, label: timeLabel(p.key, false, data.bucket), longLabel: p.longLabel ?? long?.[i] ?? timeLabel(p.key, true, data.bucket) })) };
    }),
  };
}

const placeOf = (p: ChartPoint): AxisPlace => ({ key: p.key, label: p.label, longLabel: p.longLabel ?? p.label });

/** Puts every series on the same axis; a time axis gets its missing steps filled in as "not recorded". */
export function prepare(data: Pick<ChartData, "axis" | "bucket" | "series" | "missingLabel">): Prepared {
  let places: AxisPlace[] = [];
  const idOf = data.axis === "time" ? (key: string) => String(parseTimeKey(key)?.t ?? key) : (key: string) => key;
  if (data.axis === "time" && data.bucket) {
    const seen = new Map<string, ChartPoint>();
    for (const s of data.series) for (const p of s.points) if (!seen.has(idOf(p.key))) seen.set(idOf(p.key), p);
    const filled = fillTime([...seen.values()], data.bucket);
    const long = data.bucket === "hour" ? hourLabels(filled.map((f) => f.point.key)) : null;
    places = filled.map(({ point, t }, i) => ({ key: point.key, label: point.label || timeLabel(point.key, false, data.bucket), longLabel: point.longLabel ?? long?.[i] ?? timeLabel(point.key, true, data.bucket), t }));
  } else {
    const seen = new Set<string>();
    for (const s of data.series) {
      for (const p of s.points) {
        if (seen.has(p.key)) continue;
        seen.add(p.key);
        places.push(placeOf(p));
      }
    }
  }
  const series = data.series.map((s) => {
    const byKey = new Map(s.points.map((p) => [idOf(p.key), p]));
    return {
      ...s,
      points: places.map((place) => {
        const own = byKey.get(idOf(place.key));
        if (own) return own.label ? own : { ...own, label: place.label, longLabel: place.longLabel };
        return { key: place.key, label: place.label, longLabel: place.longLabel, value: null, ...(data.missingLabel ? { missing: data.missingLabel } : {}) };
      }),
    };
  });
  return { places, series, unknown: places.map((_, i) => series.every((s) => s.points[i].value === null)) };
}

/** Stretches of neighboring places without any value: [first, last] each. */
export function unknownRuns(unknown: readonly boolean[]): [number, number][] {
  const runs: [number, number][] = [];
  unknown.forEach((u, i) => {
    if (!u) return;
    const last = runs[runs.length - 1];
    if (last && last[1] === i - 1) last[1] = i;
    else runs.push([i, i]);
  });
  return runs;
}

export function canAdd(data: Pick<ChartData, "additive" | "unit">): boolean {
  return data.additive ?? isAdditive(data.unit);
}

/**
 * What these points were together in the earlier period. Null unless it's known for exactly the points that have a value
 * now: the sum of some of them would look like a rise that never was.
 */
export function sumBefore(points: readonly ChartPoint[]): number | null {
  const known = points.filter((p) => p.value !== null || typeof p.previous === "number");
  if (known.length === 0 || known.some((p) => p.value === null || typeof p.previous !== "number")) return null;
  return known.reduce((sum, p) => sum + p.previous!, 0);
}

/** Every point of every series. */
export function allPoints(data: Pick<ChartData, "series">): ChartPoint[] {
  return data.series.flatMap((s) => s.points);
}

/** What a chart has to explain besides its series. */
export function marksUsed(data: Pick<ChartData, "series">): { missing: boolean; estimated: boolean; previous: boolean } {
  const points = allPoints(data);
  return { missing: points.some((p) => p.value === null), estimated: points.some((p) => p.estimated && p.value !== null), previous: points.some((p) => typeof p.previous === "number") };
}

export function hasValues(data: Pick<ChartData, "series" | "flow">): boolean {
  return allPoints(data).some((p) => p.value !== null || p.start !== undefined) || Boolean(data.flow?.links.length);
}

/** Whether parts of a whole have anything to be drawn from: zeros alone have no area. */
export function hasParts(data: Pick<ChartData, "series" | "flow">): boolean {
  return allPoints(data).some((p) => (p.value ?? 0) > 0) || Boolean(data.flow?.links.some((l) => l.value > 0));
}

/** The steps a time axis spans (0 for anything else). */
export function timeSpan(places: readonly AxisPlace[], bucket: ChartData["bucket"]): number {
  const a = places[0]?.t;
  const b = places[places.length - 1]?.t;
  return a === undefined || b === undefined || !bucket ? 0 : stepsBetween(a, b, bucket);
}

export { timeKey };
