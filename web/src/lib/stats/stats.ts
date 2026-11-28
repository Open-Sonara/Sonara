import type { BucketStat, HistoryBucket, StatsPeriodQuery, StatsRange, Streak } from "@/lib/api/types";

// ----- durations and labels ------------------------------------------------------------------------------

/** "12 h 5 min", "45 min", "under a minute", "0 min". */
export function formatListening(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "0 min";
  const minutes = Math.floor(ms / 60_000);
  if (minutes === 0) return "under a minute";
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours === 0) return `${minutes} min`;
  return rest === 0 ? `${hours.toLocaleString("en-US")} h` : `${hours.toLocaleString("en-US")} h ${rest} min`;
}

/** Whole minutes, grouped ("1,234"). */
export function formatMinutes(ms: number): string {
  return Math.floor(Math.max(0, ms) / 60_000).toLocaleString("en-US");
}

export function formatCount(n: number): string {
  return n.toLocaleString("en-US");
}

/** "9 PM" for hour 21 (a clock hour, no date or zone involved). */
export function formatHour(hour: number, locale?: string): string {
  const d = new Date(Date.UTC(2024, 0, 1, hour));
  return new Intl.DateTimeFormat(locale, { hour: "numeric", timeZone: "UTC" }).format(d);
}

/** "9 PM – 10 PM" */
export function formatHourRange(hour: number, locale?: string): string {
  return `${formatHour(hour, locale)} – ${formatHour((hour + 1) % 24, locale)}`;
}

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** ISO weekday 1 (Monday) … 7 (Sunday). */
export function weekdayName(iso: number, short = false): string {
  const name = WEEKDAYS[(iso - 1 + 7) % 7] ?? "";
  return short ? name.slice(0, 3) : name;
}

/** A local date "2026-11-28" as "Nov 28, 2026" (no time zone shift: it already is a calendar date). */
export function formatDay(day: string | null | undefined, opts: { year?: boolean } = { year: true }): string {
  if (!day) return "";
  const [y, m, d] = day.split("-").map(Number);
  if (!y || !m || !d) return day;
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", ...(opts.year ? { year: "numeric" } : {}), timeZone: "UTC" }).format(new Date(Date.UTC(y, m - 1, d)));
}

export function formatMonthKey(key: string, style: "short" | "long" = "short"): string {
  const [y, m] = key.split("-").map(Number);
  if (!y || !m) return key;
  return new Intl.DateTimeFormat("en-US", { month: style, timeZone: "UTC" }).format(new Date(Date.UTC(y, m - 1, 1)));
}

export function monthName(month: number): string {
  return new Intl.DateTimeFormat("en-US", { month: "long", timeZone: "UTC" }).format(new Date(Date.UTC(2024, month - 1, 1)));
}

/** "Nov 2 – Nov 6, 2026" (empty without dates). */
export function formatStreakDates(streak: Streak): string {
  if (!streak.start || !streak.end) return "";
  if (streak.start === streak.end) return formatDay(streak.start);
  const sameYear = streak.start.slice(0, 4) === streak.end.slice(0, 4);
  return `${formatDay(streak.start, { year: !sameYear })} – ${formatDay(streak.end)}`;
}

/** "5 days, Nov 2 – Nov 6" / "No streak yet". */
export function formatStreak(streak: Streak): string {
  if (!streak.days) return "No streak yet";
  const days = `${streak.days} day${streak.days === 1 ? "" : "s"}`;
  if (!streak.start || !streak.end) return days;
  if (streak.start === streak.end) return `${days}, ${formatDay(streak.start)}`;
  const sameYear = streak.start.slice(0, 4) === streak.end.slice(0, 4);
  return `${days}, ${formatDay(streak.start, { year: !sameYear })} – ${formatDay(streak.end)}`;
}

/**
 * Genre diversity (normalized entropy, 0 = one genre, 1 = perfectly even) in plain words.
 * Null means the plays have no genre data.
 */
export function diversityLabel(diversity: number | null | undefined, genreCount: number): string {
  if (diversity === null || diversity === undefined || genreCount === 0) return "No genre data yet";
  if (genreCount === 1) return "One genre";
  if (diversity < 0.25) return "Very focused";
  if (diversity < 0.5) return "Focused";
  if (diversity < 0.7) return "Varied";
  if (diversity < 0.85) return "Very varied";
  return "Eclectic";
}

/** Percent change from `previous` to `current`, rounded; null when there's no base to compare with. */
export function percentChange(current: number, previous: number | null | undefined): number | null {
  if (previous === null || previous === undefined || previous <= 0) return null;
  return Math.round(((current - previous) / previous) * 100);
}

// ----- periods --------------------------------------------------------------------------------------------

export type PeriodChoice = { kind: "range"; range: StatsRange } | { kind: "year"; year: number } | { kind: "month"; year: number; month: number };

export const RANGE_OPTIONS: { range: StatsRange; label: string }[] = [
  { range: "7d", label: "Last 7 days" },
  { range: "30d", label: "Last 30 days" },
  { range: "90d", label: "Last 90 days" },
  { range: "365d", label: "Last 12 months" },
  { range: "all", label: "All time" },
];

export const DEFAULT_PERIOD: PeriodChoice = { kind: "range", range: "30d" };

export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

/** The query parameters for a period (always with the listener's time zone). */
export function periodParams(choice: PeriodChoice, tz: string): StatsPeriodQuery {
  if (choice.kind === "range") return { range: choice.range, tz };
  if (choice.kind === "year") return { year: choice.year, tz };
  return { year: choice.year, month: choice.month, tz };
}

/** A stable string for selects, URLs and cache keys: "30d", "2026", "2026-03". */
export function periodKey(choice: PeriodChoice): string {
  if (choice.kind === "range") return choice.range;
  if (choice.kind === "year") return String(choice.year);
  return `${choice.year}-${String(choice.month).padStart(2, "0")}`;
}

export function parsePeriodKey(key: string | null | undefined): PeriodChoice | null {
  if (!key) return null;
  if (RANGE_OPTIONS.some((o) => o.range === key)) return { kind: "range", range: key as StatsRange };
  const year = /^(\d{4})$/.exec(key);
  if (year) return { kind: "year", year: Number(year[1]) };
  const month = /^(\d{4})-(\d{2})$/.exec(key);
  if (month && Number(month[2]) >= 1 && Number(month[2]) <= 12) return { kind: "month", year: Number(month[1]), month: Number(month[2]) };
  return null;
}

export function periodLabel(choice: PeriodChoice): string {
  if (choice.kind === "range") return RANGE_OPTIONS.find((o) => o.range === choice.range)?.label ?? choice.range;
  if (choice.kind === "year") return String(choice.year);
  return `${monthName(choice.month)} ${choice.year}`;
}

/** Which trend charts suit a period: daily totals up to 90 days, monthly for a year or all time, yearly for all time. */
export function trendBuckets(choice: PeriodChoice): HistoryBucket[] {
  if (choice.kind === "month") return ["day"];
  if (choice.kind === "year") return ["month"];
  if (choice.range === "all") return ["month", "year"];
  if (choice.range === "365d") return ["month"];
  return ["day"];
}

// ----- chart helpers -------------------------------------------------------------------------------------

/** The smallest "nice" number (1, 2, 2.5, 5 × 10ⁿ) at or above `value`; 1 for zero data. */
export function niceMax(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 1;
  const exp = Math.floor(Math.log10(value));
  const base = 10 ** exp;
  for (const step of [1, 2, 2.5, 5, 10]) {
    if (value <= step * base + 1e-9) return step * base;
  }
  return 10 * base;
}

/**
 * An axis for values up to `max`: a clean step (1, 2 or 5 × 10ⁿ) giving three to five intervals, and the
 * top tick at the first step at or above `max`. Zero data gets 0–4.
 */
export function axisScale(max: number): { top: number; step: number } {
  if (!Number.isFinite(max) || max <= 0) return { top: 4, step: 1 };
  const rough = max / 4;
  const exp = Math.floor(Math.log10(rough));
  const base = 10 ** exp;
  const step = [1, 2, 5, 10].map((m) => m * base).find((s) => s >= rough - 1e-12) ?? 10 * base;
  return { top: Math.max(step, Math.ceil(max / step - 1e-9) * step), step };
}

/** Evenly spaced ticks from 0 to `max` (inclusive). */
export function ticks(max: number, count = 4): number[] {
  const step = max / count;
  return Array.from({ length: count + 1 }, (_, i) => Math.round(step * i * 1000) / 1000);
}

/** Bars as fractions of the scale (0…1). */
export function scaleValues(values: number[], max = niceMax(Math.max(0, ...values))): number[] {
  return values.map((v) => (max > 0 ? Math.max(0, Math.min(1, v / max)) : 0));
}

/** Expected bucket keys for hours and weekdays (the server zero-fills; this guards a sparse reply). */
export function expectedKeys(bucket: HistoryBucket): string[] | null {
  if (bucket === "hour") return Array.from({ length: 24 }, (_, i) => String(i));
  if (bucket === "weekday") return ["1", "2", "3", "4", "5", "6", "7"];
  return null;
}

/** Fills missing keys with zeros, in the given key order (or the items' own order when keys are null). */
export function zeroFill(items: BucketStat[], keys: string[] | null): BucketStat[] {
  if (!keys) return items;
  const byKey = new Map(items.map((i) => [i.key, i]));
  return keys.map((key) => byKey.get(key) ?? { key, plays: 0, listening_ms: 0 });
}

/** Axis label for a bucket key (months get a year suffix when the chart spans several years). */
export function bucketLabel(bucket: HistoryBucket, key: string, opts: { monthYear?: boolean } = {}): string {
  switch (bucket) {
    case "hour":
      return formatHour(Number(key), "en-US");
    case "weekday":
      return weekdayName(Number(key), true);
    case "day":
      return formatDay(key, { year: false });
    case "month":
      return opts.monthYear ? `${formatMonthKey(key)} ’${key.slice(2, 4)}` : formatMonthKey(key);
    default:
      return key;
  }
}

export const BUCKET_TITLES: Record<HistoryBucket, string> = {
  hour: "Most active hours",
  weekday: "By day of the week",
  day: "Daily listening",
  month: "Monthly trend",
  year: "Yearly trend",
};
