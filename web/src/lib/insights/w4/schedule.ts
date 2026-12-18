/**
 * Sonara Insights (Phase 43, 58.38): when a report is made by itself: the schedule in plain words, what is wrong with one
 * somebody is choosing, and the next times it runs. The server's scheduler decides
 * (`services/insights/report_schedule.py`); this says beforehand what it will do.
 * Not desktop-synced; no `next/*` imports.
 */
import { describeCron, isValidTimeZone, nextRuns, parseCron } from "@/lib/flow/editor/cron";
import type { ReportSchedule, ScheduleMode, Weekday } from "./types";

export const WEEKDAYS: readonly Weekday[] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
export const DAY_NAMES: Record<Weekday, string> = { mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday" };
export const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"] as const;
export const MODE_NAMES: Record<ScheduleMode, string> = { daily: "Every day", weekly: "Every week", monthly: "Every month", quarterly: "Every quarter", yearly: "Every year", cron: "A cron expression" };
const ORDINALS = ["first", "second", "third"] as const;

const USED: Record<ScheduleMode, readonly (keyof ReportSchedule)[]> = {
  daily: ["time"],
  weekly: ["time", "days"],
  monthly: ["time", "day_of_month"],
  quarterly: ["time", "day_of_month", "month_of_quarter"],
  yearly: ["time", "day_of_month", "month"],
  cron: ["cron"],
};
const USUAL: Required<Omit<ReportSchedule, "mode" | "timezone">> = { time: "07:00", days: ["mon"], day_of_month: 1, month_of_quarter: 1, month: 1, cron: "0 7 * * 1" };

/** What a schedule says, without what its mode doesn't use, and with the usual value for what isn't said. */
export function scheduleOf(given: ReportSchedule): ReportSchedule {
  const out: Record<string, unknown> = { mode: given.mode };
  for (const key of USED[given.mode]) out[key] = given[key] ?? USUAL[key as keyof typeof USUAL];
  if (given.timezone) out.timezone = given.timezone;
  return out as unknown as ReportSchedule;
}

const listed = (items: readonly string[]) => (items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`);

function daysText(chosen: readonly Weekday[]): string {
  const days = WEEKDAYS.filter((d) => chosen.includes(d));
  if (days.length === 7) return "Every day";
  if (days.length === 5 && !days.includes("sat") && !days.includes("sun")) return "Every day from Monday to Friday";
  if (days.length === 2 && days[0] === "sat") return "Every Saturday and Sunday";
  return `Every ${listed(days.map((d) => DAY_NAMES[d]))}`;
}

/** "Every Monday at 07:00", "On the last day of every month at 06:00 (Europe/Berlin)". */
export function scheduleText(given: ReportSchedule): string {
  const s = scheduleOf(given);
  const day = s.day_of_month ?? 1;
  const at = `at ${s.time}`;
  const text = () => {
    switch (s.mode) {
      case "daily":
        return `Every day ${at}`;
      case "weekly":
        return `${daysText(s.days ?? [])} ${at}`;
      case "monthly":
        return day === 31 ? `On the last day of every month ${at}` : `On day ${day} of every month ${at}`;
      case "quarterly":
        return `Every quarter, on ${day === 31 ? "the last day" : `day ${day}`} of its ${ORDINALS[(s.month_of_quarter ?? 1) - 1] ?? "first"} month, ${at}`;
      case "yearly":
        return `Every year on ${day} ${MONTH_NAMES[(s.month ?? 1) - 1] ?? ""} ${at}`;
      case "cron": {
        const found = parseCron(s.cron ?? "");
        return found.ok ? describeCron(found.spec) : `Cron ${s.cron}`;
      }
    }
  };
  return `${text()}${s.timezone ? ` (${s.timezone})` : ""}`;
}

/** What has to be chosen again, by field; empty: nothing. */
export function scheduleProblems(given: ReportSchedule): Partial<Record<keyof ReportSchedule, string>> {
  const s = scheduleOf(given);
  const out: Partial<Record<keyof ReportSchedule, string>> = {};
  if (s.mode !== "cron" && !/^([01]\d|2[0-3]):[0-5]\d$/.test(s.time ?? "")) out.time = "Enter a time, such as 07:00.";
  if (s.mode === "weekly" && !s.days?.length) out.days = "Choose at least one day.";
  const whole = (n: number | null | undefined) => typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= 31;
  if (USED[s.mode].includes("day_of_month") && !whole(s.day_of_month)) out.day_of_month = "Enter a day from 1 to 31.";
  else if (s.mode === "yearly" && (s.day_of_month ?? 1) > new Date(Date.UTC(2024, s.month ?? 1, 0)).getUTCDate()) out.day_of_month = `${MONTH_NAMES[(s.month ?? 1) - 1]} has no day ${s.day_of_month}.`;
  if (s.mode === "cron") {
    const found = parseCron(s.cron ?? "");
    if (!found.ok) out.cron = found.error;
    else if (found.spec.minutes.length > 1) out.cron = "A report runs once an hour at most: choose one minute.";
  }
  if (s.timezone && !isValidTimeZone(s.timezone)) out.timezone = "Choose a zone from the list, such as Europe/Berlin.";
  return out;
}

interface Day {
  y: number;
  m: number;
  d: number;
}

/** The calendar day and the time of an instant in a zone, as milliseconds of a clock that shows it. */
function clock(instant: number, zone: string): number {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: zone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric" }).formatToParts(new Date(instant));
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
  return Date.UTC(get("year"), get("month") - 1, get("day"), get("hour") % 24, get("minute"), get("second"));
}

/** When a clock in the zone shows this. A time the clock jumps over happens as much later; one that comes twice, the first time. */
function instant({ y, m, d }: Day, minutes: number, zone: string): number {
  const wall = Date.UTC(y, m - 1, d, 0, minutes);
  const before = clock(wall - 86_400_000, zone) - (wall - 86_400_000); // the offset of the day before
  const first = wall - before;
  if (clock(first, zone) === wall) return first;
  const after = clock(wall + 86_400_000, zone) - (wall + 86_400_000);
  return clock(wall - after, zone) === wall ? wall - after : first;
}

const lastDay = (y: number, m: number) => new Date(Date.UTC(y, m, 0)).getUTCDate();

/** The next `count` times strictly after `from`. */
export function nextTimes(given: ReportSchedule, zone: string, from: Date, count = 3): Date[] {
  const s = scheduleOf(given);
  const at = s.timezone && isValidTimeZone(s.timezone) ? s.timezone : isValidTimeZone(zone) ? zone : "UTC";
  if (Object.keys(scheduleProblems(s)).length) return [];
  if (s.mode === "cron") {
    const found = parseCron(s.cron ?? "");
    return found.ok ? nextRuns(found.spec, from, count, at) : [];
  }
  const [hour, minute] = (s.time ?? "07:00").split(":").map(Number);
  const months = s.mode === "quarterly" ? [0, 3, 6, 9].map((n) => n + (s.month_of_quarter ?? 1)) : s.mode === "yearly" ? [s.month ?? 1] : null;
  const out: Date[] = [];
  const today = new Date(clock(from.getTime(), at));
  for (let n = 0; out.length < count && n < 366 * (count + 1); n += 1) {
    const at0 = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() + n));
    const day = { y: at0.getUTCFullYear(), m: at0.getUTCMonth() + 1, d: at0.getUTCDate() };
    if (s.mode === "weekly" && !s.days?.includes(WEEKDAYS[(at0.getUTCDay() + 6) % 7])) continue;
    if (months && !months.includes(day.m)) continue;
    if ((s.mode === "monthly" || months) && day.d !== Math.min(s.day_of_month ?? 1, lastDay(day.y, day.m))) continue;
    const found = instant(day, hour * 60 + minute, at);
    if (found > from.getTime()) out.push(new Date(found));
  }
  return out;
}

/** "Monday, December 21, 2026 at 7:00 AM", written as the browser's language does, as a clock in the zone shows it. */
export function timeText(instant: Date | string, zone: string, locale?: string): string {
  const at = typeof instant === "string" ? new Date(instant) : instant;
  return new Intl.DateTimeFormat(locale, { dateStyle: "full", timeStyle: "short", timeZone: isValidTimeZone(zone) ? zone : "UTC" }).format(at);
}
