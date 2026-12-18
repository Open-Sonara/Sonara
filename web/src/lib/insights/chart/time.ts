/**
 * Time axes. Days, weeks, months and years are calendar dates (the person's local days, as the server writes them) and
 * are laid out on a calendar without time zones, so the 23- and 25-hour days of a clock change are as wide as any other.
 * Hours carry their offset ("2026-10-25T02:00+02:00") and are laid out as moments: the repeated hour of an autumn
 * night is two steps, the skipped one of a spring night is none.
 */
import { formatHour, formatMonthKey, weekdayName } from "@/lib/stats/stats";
import type { ChartPoint, TimeBucket, WeekStart } from "./types";

const DAY_MS = 86_400_000;
const HOUR_MS = 3_600_000;

/**
 * The names of `lib/stats`, each looked up once: asking the browser for the name of every one of 5,000 days takes it
 * longer than drawing them.
 */
function remembered(make: (key: string) => string): (key: string) => string {
  const known = new Map<string, string>();
  return (key) => {
    const have = known.get(key);
    if (have !== undefined) return have;
    const name = make(key);
    known.set(key, name);
    return name;
  };
}
const shortMonth = remembered((m) => formatMonthKey(`2024-${m}`));
const longMonth = remembered((m) => formatMonthKey(`2024-${m}`, "long"));
const clock = remembered((h) => formatHour(Number(h), "en-US"));
const monthName = (key: string, style: "short" | "long" = "short") => (style === "long" ? longMonth : shortMonth)(key.slice(5, 7));
const clockName = (hour: number) => clock(String(hour));
/** "Nov 3, 2026" or "Nov 3", as `formatDay` writes them. */
const dayName = (day: string, opts: { year?: boolean } = { year: true }) => `${monthName(day)} ${Number(day.slice(8, 10))}${opts.year ? `, ${day.slice(0, 4)}` : ""}`;

export interface TimeKey {
  bucket: TimeBucket;
  /** Where it starts on the axis, in ms. Only differences and order mean anything. */
  t: number;
  /** Hours: what the clock showed, and the offset as written. */
  wall?: { day: string; hour: number; minute: number; offset: string | null };
}

const utc = (y: number, m: number, d: number) => Date.UTC(y, m - 1, d);
const pad = (n: number) => String(n).padStart(2, "0");

/** Monday of ISO week `w` of year `y`. */
function isoWeekStart(y: number, w: number): number {
  const fourth = utc(y, 1, 4);
  const weekday = (new Date(fourth).getUTCDay() + 6) % 7;
  return fourth - weekday * DAY_MS + (w - 1) * 7 * DAY_MS;
}

/** Reads the keys the engine writes: "2026", "2026-Q4", "2026-11", "2026-11-03", "2026-11-03T21:00+01:00"; and ISO weeks, "2026-W45". A week as the engine writes it is the day it starts on, so its bucket comes from the axis. Null for anything else. */
export function parseTimeKey(key: string): TimeKey | null {
  let m = /^(\d{4})$/.exec(key);
  if (m) return { bucket: "year", t: utc(+m[1], 1, 1) };
  m = /^(\d{4})-Q([1-4])$/.exec(key);
  if (m) return { bucket: "quarter", t: utc(+m[1], (+m[2] - 1) * 3 + 1, 1) };
  m = /^(\d{4})-W(\d{2})$/.exec(key);
  if (m) return +m[2] >= 1 && +m[2] <= 53 ? { bucket: "week", t: isoWeekStart(+m[1], +m[2]) } : null;
  m = /^(\d{4})-(\d{2})$/.exec(key);
  if (m) return +m[2] >= 1 && +m[2] <= 12 ? { bucket: "month", t: utc(+m[1], +m[2], 1) } : null;
  m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(key);
  if (m) {
    const t = utc(+m[1], +m[2], +m[3]);
    return new Date(t).getUTCDate() === +m[3] ? { bucket: "day", t } : null;
  }
  m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2})(?::(\d{2}))?(?::\d{2}(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/.exec(key);
  if (!m) return null;
  const day = parseTimeKey(m[1]);
  if (!day || +m[2] > 23) return null;
  const offset = m[4] ?? null;
  const minute = +(m[3] ?? 0);
  return { bucket: "hour", t: day.t + +m[2] * HOUR_MS + minute * 60_000 - offsetMs(offset), wall: { day: m[1], hour: +m[2], minute, offset } };
}

const MONTHS: Partial<Record<TimeBucket, number>> = { month: 1, quarter: 3, year: 12 };
const FIXED: Partial<Record<TimeBucket, number>> = { hour: HOUR_MS, day: DAY_MS, week: 7 * DAY_MS };

/** The start of the step `n` steps after the one at `t`. */
export function addSteps(t: number, bucket: TimeBucket, n: number): number {
  const fixed = FIXED[bucket];
  if (fixed) return t + n * fixed;
  const d = new Date(t);
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + n * (MONTHS[bucket] ?? 1), d.getUTCDate());
}

/** How many steps lie between two starts (0 = the same, 1 = neighbors). */
export function stepsBetween(a: number, b: number, bucket: TimeBucket): number {
  const fixed = FIXED[bucket];
  if (fixed) return Math.round((b - a) / fixed);
  const x = new Date(a);
  const y = new Date(b);
  return Math.round(((y.getUTCFullYear() - x.getUTCFullYear()) * 12 + y.getUTCMonth() - x.getUTCMonth()) / (MONTHS[bucket] ?? 1));
}

function offsetMs(offset: string | null | undefined): number {
  if (!offset || offset === "Z") return 0;
  return (offset[0] === "-" ? -1 : 1) * (+offset.slice(1, 3) * 60 + +offset.slice(-2)) * 60_000;
}

/** The key of the step starting at `t`, in the form `parseTimeKey` reads: a week is the day it starts on, hours are as the clock showed them at `offset`. */
export function timeKey(t: number, bucket: TimeBucket, offset: string | null = null): string {
  const d = new Date(bucket === "hour" ? t + offsetMs(offset) : t);
  const y = d.getUTCFullYear();
  const month = d.getUTCMonth() + 1;
  if (bucket === "year") return String(y);
  if (bucket === "quarter") return `${y}-Q${Math.floor((month - 1) / 3) + 1}`;
  if (bucket === "month") return `${y}-${pad(month)}`;
  const day = `${y}-${pad(month)}-${pad(d.getUTCDate())}`;
  return bucket === "hour" ? `${day}T${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}${offset ?? ""}` : day;
}

/** "Nov 3", "Week of Nov 2", "Nov", "Q4", "9 PM"; `long` adds the year and, for days, the weekday. `bucket` tells a week from the day it starts on. */
export function timeLabel(key: string, long = false, bucket?: TimeBucket): string {
  const parsed = parseTimeKey(key);
  if (!parsed) return key;
  const day = timeKey(parsed.t, "day");
  switch (bucket === "week" ? "week" : parsed.bucket) {
    case "year":
      return key;
    case "quarter":
      return long ? `${key.slice(5)} ${key.slice(0, 4)}` : key.slice(5);
    case "month":
      return long ? `${monthName(key, "long")} ${key.slice(0, 4)}` : monthName(key);
    case "week":
      return long ? `Week of ${dayName(day)}` : dayName(day, { year: false });
    case "day":
      return long ? `${weekdayName(((new Date(parsed.t).getUTCDay() + 6) % 7) + 1, true)}, ${dayName(day)}` : dayName(day, { year: false });
    default: {
      const wall = parsed.wall!;
      const clock = wall.minute ? clockName(wall.hour).replace(" ", `:${pad(wall.minute)} `) : clockName(wall.hour);
      return long ? `${dayName(wall.day)}, ${clock}` : clock;
    }
  }
}

/** Both hours of a repeated clock hour say their offset ("Oct 25, 2026, 2 AM (UTC+02:00)"). */
export function hourLabels(keys: readonly string[]): string[] {
  const seen = new Map<string, number>();
  const wall = keys.map((k) => {
    const w = parseTimeKey(k)?.wall;
    const id = w ? `${w.day}T${w.hour}:${w.minute}` : k;
    seen.set(id, (seen.get(id) ?? 0) + 1);
    return { w, id };
  });
  return keys.map((k, i) => {
    const { w, id } = wall[i];
    const label = timeLabel(k, true);
    return w?.offset && (seen.get(id) ?? 0) > 1 ? `${label} (UTC${w.offset === "Z" ? "" : w.offset})` : label;
  });
}

export interface TimedPoint {
  point: ChartPoint;
  t: number;
}

/**
 * The points in time order with every missing step filled in: `absent` says what a step without a row means.
 * "missing" (the default) = not recorded, drawn as a gap; "zero" = nothing happened, for sources that leave out
 * empty days. Points whose key isn't a date are dropped.
 */
export function fillTime(points: readonly ChartPoint[], bucket: TimeBucket, absent: "missing" | "zero" = "missing", most = 20_000): TimedPoint[] {
  const timed: TimedPoint[] = [];
  for (const point of points) {
    const parsed = parseTimeKey(point.key);
    if (parsed) timed.push({ point, t: parsed.t });
  }
  timed.sort((a, b) => a.t - b.t);
  if (timed.length < 2 || stepsBetween(timed[0].t, timed[timed.length - 1].t, bucket) > most) return timed;
  const out: TimedPoint[] = [timed[0]];
  for (let i = 1; i < timed.length; i++) {
    const before = timed[i - 1].t;
    const steps = stepsBetween(before, timed[i].t, bucket);
    const offset = parseTimeKey(timed[i - 1].point.key)?.wall?.offset;
    for (let s = 1; s < steps; s++) {
      const t = addSteps(before, bucket, s);
      const key = timeKey(t, bucket, offset);
      out.push({ t, point: { key, label: timeLabel(key, false, bucket), longLabel: timeLabel(key, true, bucket), value: absent === "zero" ? 0 : null } });
    }
    out.push(timed[i]);
  }
  return out;
}

// --- ticks -----------------------------------------------------------------------------------------------------------

export interface TimeTick {
  t: number;
  label: string;
}

const STEPS: { unit: "hour" | "day" | "month"; n: number; days: number }[] = [
  ...[1, 2, 3, 6, 12].map((n) => ({ unit: "hour" as const, n, days: n / 24 })),
  ...[1, 2, 7, 14].map((n) => ({ unit: "day" as const, n, days: n })),
  ...[1, 2, 3, 6, 12, 24, 60, 120, 240].map((n) => ({ unit: "month" as const, n, days: n * 30.44 })),
];
const SMALLEST: Record<TimeBucket, number> = { hour: 0, day: 1, week: 7, month: 30, quarter: 91, year: 365 };

/**
 * Calendar ticks for an axis from the start of one step to the start of another: at most `most` of them, on round
 * places (Mondays, the first of a month, January), never finer than the data.
 */
export function timeTicks(start: number, end: number, bucket: TimeBucket, most: number, opts: { weekStarts?: WeekStart; offset?: number } = {}): TimeTick[] {
  const limit = Math.max(1, Math.floor(most));
  const days = Math.max(0, (end - start) / DAY_MS);
  const steps = STEPS.filter((s) => s.days >= SMALLEST[bucket] * 0.95);
  const every = (i: number) => ticksEvery(steps[i], start, end, bucket, opts);
  const fits = steps.findIndex((s, i) => days / s.days < limit && every(i).length <= limit);
  const at = fits < 0 ? steps.length - 1 : fits;
  const ticks = every(at);
  if (limit < 2) return ticks;
  // A single label says nothing about the span: the next finer step that has two, spread out to fit.
  for (let i = at; i >= 0; i--) {
    const finer = i === at ? ticks : every(i);
    const nth = Math.ceil(finer.length / limit);
    if (finer.length >= 2) return nth > 1 ? finer.filter((_, k) => k % nth === 0) : finer;
  }
  return ticks;
}

function ticksEvery(step: (typeof STEPS)[number], start: number, end: number, bucket: TimeBucket, opts: { weekStarts?: WeekStart; offset?: number }): TimeTick[] {
  const years = new Date(start).getUTCFullYear() !== new Date(end).getUTCFullYear();
  const ticks: TimeTick[] = [];
  const offset = opts.offset ?? 0;
  if (step.unit === "hour") {
    const size = step.n * HOUR_MS;
    for (let t = Math.ceil((start + offset) / size) * size; t <= end + offset; t += size) {
      const d = new Date(t);
      const hour = d.getUTCHours();
      ticks.push({ t: t - offset, label: hour === 0 ? dayName(timeKey(t, "day"), { year: false }) : clockName(hour) });
    }
    return ticks;
  }
  if (step.unit === "day") {
    let first = start;
    if (bucket === "day" && step.n >= 7) {
      const wanted = opts.weekStarts === "sunday" ? 0 : 1;
      first += ((wanted - new Date(start).getUTCDay() + 7) % 7) * DAY_MS;
    }
    for (let t = first; t <= end; t += step.n * DAY_MS) ticks.push({ t, label: dayName(timeKey(t, "day"), { year: false }) });
    return ticks;
  }
  const s = new Date(start);
  const startMonth = s.getUTCFullYear() * 12 + s.getUTCMonth() + (s.getUTCDate() > 1 ? 1 : 0);
  let previousYear: number | null = null;
  for (let month = Math.ceil(startMonth / step.n) * step.n; ; month += step.n) {
    const y = Math.floor(month / 12);
    const t = Date.UTC(y, month - y * 12, 1);
    if (t > end) break;
    const name = monthName(`${y}-${pad(month - y * 12 + 1)}`);
    const label = step.n >= 12 ? String(y) : years && previousYear !== y ? `${name} ’${pad(y % 100)}` : name;
    previousYear = y;
    ticks.push({ t, label });
  }
  return ticks;
}

// --- calendars ---------------------------------------------------------------------------------------------------------

export interface CalendarCell {
  /** "2026-11-03" */
  day: string;
  /** Column: weeks since the block's first. */
  week: number;
  /** Row: 0 is the first day of the week. */
  row: number;
}

export interface CalendarBlock {
  key: string;
  label: string;
  weeks: number;
  cells: CalendarCell[];
  /** Where each month starts: the column of its first day. */
  months: { week: number; label: string }[];
}

/** The weeks from `from` to `to` (inclusive) as columns of seven days, with either first day of the week. */
export function calendarBlock(from: string, to: string, weekStarts: WeekStart = "monday", label = ""): CalendarBlock {
  const a = parseTimeKey(from)!.t;
  const b = parseTimeKey(to)!.t;
  const shift = weekStarts === "sunday" ? 0 : 6;
  const lead = (new Date(a).getUTCDay() + shift) % 7;
  const cells: CalendarCell[] = [];
  const months: { week: number; label: string }[] = [];
  for (let t = a, i = lead; t <= b; t += DAY_MS, i++) {
    const day = timeKey(t, "day");
    const week = Math.floor(i / 7);
    cells.push({ day, week, row: i % 7 });
    if (day.endsWith("-01") || t === a) months.push({ week, label: monthName(day.slice(0, 7)) });
  }
  return { key: from, label, weeks: Math.floor((lead + cells.length - 1) / 7) + 1, cells, months };
}

/**
 * The calendar for days `from` to `to`: one block when it's at most a year, otherwise one per calendar year; each is
 * cut into pieces of at most `weeks` columns so that its cells stay big enough to see on a phone.
 */
export function calendarBlocks(from: string, to: string, weekStarts: WeekStart = "monday", weeks = 54): CalendarBlock[] {
  const a = parseTimeKey(from);
  const b = parseTimeKey(to);
  if (!a || !b || b.t < a.t) return [];
  const whole: { from: string; to: string; label: string }[] = [];
  if (stepsBetween(a.t, b.t, "day") <= 371) {
    const [y1, y2] = [from.slice(0, 4), to.slice(0, 4)];
    whole.push({ from, to, label: y1 === y2 ? y1 : `${y1}–${y2}` });
  } else {
    for (let y = +from.slice(0, 4); y <= +to.slice(0, 4); y++) whole.push({ from: from > `${y}-01-01` ? from : `${y}-01-01`, to: to < `${y}-12-31` ? to : `${y}-12-31`, label: String(y) });
  }
  return whole.flatMap((w) => {
    const full = calendarBlock(w.from, w.to, weekStarts, w.label);
    if (full.weeks <= weeks) return [full];
    const parts = Math.ceil(full.weeks / weeks);
    const size = Math.ceil(full.weeks / parts);
    return Array.from({ length: parts }, (_, i) => {
      const cells = full.cells.filter((c) => Math.floor(c.week / size) === i);
      return calendarBlock(cells[0].day, cells[cells.length - 1].day, weekStarts, i === 0 ? w.label : "");
    });
  });
}

/** The names of a week's days in order ("Mon" … "Sun"). */
export function weekdayLabels(weekStarts: WeekStart = "monday", short = true): string[] {
  return Array.from({ length: 7 }, (_, i) => weekdayName(weekStarts === "sunday" ? ((i + 6) % 7) + 1 : i + 1, short));
}
