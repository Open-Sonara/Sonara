/** More places than there's room for: days become weeks, months or years, names are cut to the largest. */
import { canAdd, prepare } from "./prepare";
import { groupPoints, mergePoints } from "./thin";
import { addSteps, parseTimeKey, stepsBetween, timeKey, timeLabel } from "./time";
import type { ChartData, ChartPoint, TimeBucket, WeekStart } from "./types";

export interface Gathered {
  /** The series, all on the same places, at most `most` of them. */
  data: ChartData;
  /** What was done, in words. Null when everything fits. */
  note: string | null;
}

/** Longer steps that hold whole shorter ones; weeks don't fit into months or years. */
const LONGER: Record<TimeBucket, readonly TimeBucket[]> = {
  hour: ["day", "week", "month", "quarter", "year"],
  day: ["week", "month", "quarter", "year"],
  week: [],
  month: ["quarter", "year"],
  quarter: ["year"],
  year: [],
};

/** Where the longer step holding this one starts. An hour belongs to the day its clock showed. */
function holderStart(key: string, to: TimeBucket, weekStarts: WeekStart): number | null {
  const parsed = parseTimeKey(key);
  if (!parsed) return null;
  const t = parsed.wall ? parseTimeKey(parsed.wall.day)!.t : parsed.t;
  const d = new Date(t);
  if (to === "day") return t;
  if (to === "week") return addSteps(t, "day", -((d.getUTCDay() + (weekStarts === "sunday" ? 0 : 6)) % 7));
  return Date.UTC(d.getUTCFullYear(), to === "year" ? 0 : to === "quarter" ? Math.floor(d.getUTCMonth() / 3) * 3 : d.getUTCMonth(), 1);
}

/** The points of one series gathered into `to` steps. The first and last say so when they're only partly covered. */
function intoLonger(points: readonly ChartPoint[], bucket: TimeBucket, to: TimeBucket, add: boolean, weekStarts: WeekStart): ChartPoint[] {
  const groups = new Map<number, ChartPoint[]>();
  for (const p of points) {
    const start = holderStart(p.key, to, weekStarts);
    if (start === null) continue;
    const group = groups.get(start);
    if (group) group.push(p);
    else groups.set(start, [p]);
  }
  return [...groups].map(([start, group], i) => {
    const key = timeKey(start, to);
    const whole = bucket === "hour" ? stepsBetween(start, addSteps(start, to, 1), "day") * 24 : stepsBetween(start, addSteps(start, to, 1), bucket);
    const edge = i === 0 || i === groups.size - 1;
    // A day of a clock change has an hour more or less and is whole all the same.
    const part = edge && group.length < whole - (bucket === "hour" ? 1 : 0) ? `Only ${group.length.toLocaleString("en-US")} of ${whole.toLocaleString("en-US")} ${bucket}s are in this period` : null;
    const merged = mergePoints(group, add);
    const note = [part, merged.note].filter(Boolean).join("; ");
    return { ...merged, key, label: timeLabel(key, false, to), longLabel: timeLabel(key, true, to), grouped: group.length, ...(note ? { note } : {}) };
  });
}

/**
 * The data with at most `most` places on its axis. Time goes into the next longer calendar step that fits (so a bar is a
 * month, not "64 days"), other steps in order into equal groups, and of names the largest stay. `mark` is what one place
 * is called in the note. What may be added up is; of everything else the highest is kept, and the note says which.
 */
export function gather(data: ChartData, most: number, opts: { mark?: string; weekStarts?: WeekStart } = {}): Gathered {
  const { mark = "bar", weekStarts = "monday" } = opts;
  const { places, series } = prepare(data);
  const aligned: ChartData = { ...data, series };
  if (places.length <= most) return { data: aligned, note: null };
  const add = canAdd(data);
  if (data.axis === "category") {
    const size = (i: number) => series.reduce((sum, s) => sum + Math.abs(s.points[i].value ?? 0), 0);
    const keep = new Set(
      places
        .map((_, i) => ({ i, size: size(i) }))
        .sort((a, b) => b.size - a.size || a.i - b.i)
        .slice(0, most)
        .map(({ i }) => i),
    );
    return {
      data: { ...data, series: series.map((s) => ({ ...s, points: s.points.filter((_, i) => keep.has(i)) })) },
      note: `The ${most} largest of ${places.length.toLocaleString("en-US")}; the table has all of them`,
    };
  }
  if (data.axis === "time" && data.bucket) {
    const bucket = data.bucket;
    for (const to of LONGER[bucket]) {
      const gathered = series.map((s) => ({ ...s, points: intoLonger(s.points, bucket, to, add, weekStarts) }));
      if ((gathered[0]?.points.length ?? 0) > most) continue;
      return { data: { ...data, bucket: to, series: gathered }, note: `Each ${mark} ${add ? `adds up a ${to}` : `is the highest ${bucket} of a ${to}`}; the table has every ${bucket}` };
    }
  }
  const size = Math.ceil(places.length / most);
  const word = data.axis === "time" && data.bucket ? data.bucket : "step";
  const rest = places.length % size;
  return {
    data: { ...data, bucket: undefined, axis: data.axis === "time" ? "ordinal" : data.axis, series: series.map((s) => ({ ...s, points: groupPoints(s.points, size, add) })) },
    note: `Each ${mark} ${add ? "adds up" : "is the highest of"} ${size} ${word}s${rest ? `, the last one ${rest}` : ""}; the table has every ${word}`,
  };
}
