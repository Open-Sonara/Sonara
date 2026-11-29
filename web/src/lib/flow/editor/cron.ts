/**
 * Five-field cron expressions (minute hour day-of-month month day-of-week) for the schedule trigger's preview:
 * parsing, a plain description and the next run times, in a given time zone, without a dependency. The server's
 * scheduler is authoritative; this only previews.
 */

export interface CronSpec {
  minutes: number[];
  hours: number[];
  days: number[];
  months: number[];
  weekdays: number[];
  /** Whether day-of-month / day-of-week were `*` (cron matches either restricted field when both are restricted). */
  anyDay: boolean;
  anyWeekday: boolean;
}

export type CronParse = { ok: true; spec: CronSpec } | { ok: false; error: string };

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
const MACROS: Record<string, string> = {
  "@yearly": "0 0 1 1 *",
  "@annually": "0 0 1 1 *",
  "@monthly": "0 0 1 * *",
  "@weekly": "0 0 * * 0",
  "@daily": "0 0 * * *",
  "@midnight": "0 0 * * *",
  "@hourly": "0 * * * *",
};

interface FieldDef {
  name: string;
  min: number;
  max: number;
  names?: string[];
  namesFrom?: number;
}

const FIELDS: FieldDef[] = [
  { name: "minute", min: 0, max: 59 },
  { name: "hour", min: 0, max: 23 },
  { name: "day of the month", min: 1, max: 31 },
  { name: "month", min: 1, max: 12, names: MONTHS, namesFrom: 1 },
  { name: "day of the week", min: 0, max: 7, names: WEEKDAYS, namesFrom: 0 },
];

function parseValue(text: string, def: FieldDef): number | null {
  const lower = text.toLowerCase();
  if (def.names) {
    const i = def.names.indexOf(lower);
    if (i >= 0) return i + (def.namesFrom ?? 0);
  }
  if (!/^\d+$/.test(text)) return null;
  const n = Number(text);
  return n >= def.min && n <= def.max ? n : null;
}

function parseField(text: string, def: FieldDef): number[] | string {
  const values = new Set<number>();
  for (const part of text.split(",")) {
    if (!part) return `The ${def.name} field has an empty item.`;
    const [range, stepText] = part.split("/");
    if (part.split("/").length > 2) return `The ${def.name} field has more than one “/”.`;
    let step = 1;
    if (stepText !== undefined) {
      if (!/^\d+$/.test(stepText) || Number(stepText) < 1) return `The step in the ${def.name} field must be a whole number above 0.`;
      step = Number(stepText);
    }
    let lo: number;
    let hi: number;
    if (range === "*") {
      lo = def.min;
      hi = def.name === "day of the week" ? 6 : def.max;
    } else if (range.includes("-")) {
      const [a, b] = range.split("-");
      const va = parseValue(a, def);
      const vb = parseValue(b, def);
      if (va === null || vb === null) return `“${range}” isn’t a valid range for the ${def.name} (${def.min}–${def.max}).`;
      if (vb < va) return `The range “${range}” in the ${def.name} field runs backwards.`;
      lo = va;
      hi = vb;
    } else {
      const v = parseValue(range, def);
      if (v === null) return `“${range}” isn’t a valid ${def.name} (${def.min}–${def.max}).`;
      lo = v;
      hi = stepText !== undefined ? (def.name === "day of the week" ? 6 : def.max) : v;
    }
    for (let v = lo; v <= hi; v += step) values.add(def.name === "day of the week" && v === 7 ? 0 : v);
  }
  return [...values].sort((a, b) => a - b);
}

export function parseCron(expression: string): CronParse {
  const raw = expression.trim();
  if (!raw) return { ok: false, error: "Enter a cron expression, for example “0 8 * * 1”." };
  const text = MACROS[raw.toLowerCase()] ?? raw;
  const parts = text.split(/\s+/);
  if (parts.length !== 5) return { ok: false, error: `A cron expression has 5 fields (minute hour day month weekday); this one has ${parts.length}.` };
  const parsed: number[][] = [];
  for (let i = 0; i < 5; i++) {
    const result = parseField(parts[i], FIELDS[i]);
    if (typeof result === "string") return { ok: false, error: result };
    parsed.push(result);
  }
  return {
    ok: true,
    spec: { minutes: parsed[0], hours: parsed[1], days: parsed[2], months: parsed[3], weekdays: parsed[4], anyDay: parts[2] === "*", anyWeekday: parts[4] === "*" },
  };
}

// --- time zones --------------------------------------------------------------------------------------------------

interface Wall {
  y: number;
  mo: number; // 1-12
  d: number;
  h: number;
  mi: number;
}

const formatters = new Map<string, Intl.DateTimeFormat>();

function formatterFor(timeZone: string): Intl.DateTimeFormat {
  let f = formatters.get(timeZone);
  if (!f) {
    f = new Intl.DateTimeFormat("en-US", { timeZone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric" });
    formatters.set(timeZone, f);
  }
  return f;
}

export function isValidTimeZone(timeZone: string | null | undefined): timeZone is string {
  if (!timeZone) return false;
  try {
    formatterFor(timeZone);
    return true;
  } catch {
    return false;
  }
}

function wallAt(instant: number, timeZone: string): Wall {
  const parts = formatterFor(timeZone).formatToParts(new Date(instant));
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
  return { y: get("year"), mo: get("month"), d: get("day"), h: get("hour") % 24, mi: get("minute") };
}

const wallMs = (w: Wall) => Date.UTC(w.y, w.mo - 1, w.d, w.h, w.mi);

/** The instant a wall-clock time happens in the zone, or null when it doesn't exist (skipped by a DST change). */
function instantOf(w: Wall, timeZone: string): number | null {
  const guess = wallMs(w);
  let t = guess - (wallMs(wallAt(guess, timeZone)) - guess);
  const offset2 = wallMs(wallAt(t, timeZone)) - t;
  t = guess - offset2;
  return wallMs(wallAt(t, timeZone)) === guess ? t : null;
}

function normalize(w: Wall): Wall {
  const d = new Date(wallMs(w));
  return { y: d.getUTCFullYear(), mo: d.getUTCMonth() + 1, d: d.getUTCDate(), h: d.getUTCHours(), mi: d.getUTCMinutes() };
}

function dayMatches(spec: CronSpec, w: Wall): boolean {
  const weekday = new Date(Date.UTC(w.y, w.mo - 1, w.d)).getUTCDay();
  const dom = spec.days.includes(w.d);
  const dow = spec.weekdays.includes(weekday);
  if (spec.anyDay && spec.anyWeekday) return true;
  if (spec.anyDay) return dow;
  if (spec.anyWeekday) return dom;
  return dom || dow;
}

/** The next `count` run times strictly after `from`, in `timeZone` (default UTC). Searches up to five years ahead. */
export function nextRuns(spec: CronSpec, from: Date, count: number, timeZone = "UTC"): Date[] {
  const zone = isValidTimeZone(timeZone) ? timeZone : "UTC";
  const out: Date[] = [];
  let w = normalize({ ...wallAt(from.getTime(), zone), mi: wallAt(from.getTime(), zone).mi + 1 });
  const limitYear = w.y + 5;
  let guard = 0;
  while (out.length < count && w.y <= limitYear && guard++ < 200_000) {
    if (!spec.months.includes(w.mo)) {
      w = normalize({ y: w.y, mo: w.mo + 1, d: 1, h: 0, mi: 0 });
      continue;
    }
    if (!dayMatches(spec, w)) {
      w = normalize({ ...w, d: w.d + 1, h: 0, mi: 0 });
      continue;
    }
    if (!spec.hours.includes(w.h)) {
      w = normalize({ ...w, h: w.h + 1, mi: 0 });
      continue;
    }
    if (!spec.minutes.includes(w.mi)) {
      w = normalize({ ...w, mi: w.mi + 1 });
      continue;
    }
    const t = instantOf(w, zone);
    if (t !== null && t > from.getTime() && (out.length === 0 || t > out[out.length - 1].getTime())) out.push(new Date(t));
    w = normalize({ ...w, mi: w.mi + 1 });
  }
  return out;
}

// --- description -------------------------------------------------------------------------------------------------

const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const WEEKDAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

function list(items: string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

const pad = (n: number) => String(n).padStart(2, "0");

/** A plain-language reading: "At 08:30 on Monday and Friday", "Every 15 minutes". */
export function describeCron(spec: CronSpec): string {
  const allMinutes = spec.minutes.length === 60;
  const allHours = spec.hours.length === 24;
  let time: string;
  if (allMinutes && allHours) time = "Every minute";
  else if (allHours && spec.minutes.length > 1 && isStep(spec.minutes, 60)) time = `Every ${spec.minutes[1] - spec.minutes[0]} minutes`;
  else if (allHours) time = spec.minutes.length === 1 && spec.minutes[0] === 0 ? "Every hour" : `Every hour at minute ${list(spec.minutes.map(String))}`;
  else if (allMinutes) time = `Every minute during hour ${list(spec.hours.map(pad))}`;
  else if (spec.hours.length * spec.minutes.length <= 6) time = `At ${list(spec.hours.flatMap((h) => spec.minutes.map((m) => `${pad(h)}:${pad(m)}`)))}`;
  else time = `At minute ${list(spec.minutes.map(String))} of hour ${list(spec.hours.map(pad))}`;

  const parts = [time];
  const dayText = !spec.anyDay ? `on day ${list(spec.days.map(String))} of the month` : null;
  const weekdayText = !spec.anyWeekday ? `on ${list(spec.weekdays.map((d) => WEEKDAY_NAMES[d]))}` : null;
  if (dayText && weekdayText) parts.push(`${dayText} or ${weekdayText}`);
  else if (dayText) parts.push(dayText);
  else if (weekdayText) parts.push(weekdayText);
  if (spec.months.length < 12) parts.push(`in ${list(spec.months.map((m) => MONTH_NAMES[m - 1]))}`);
  return parts.join(" ");
}

function isStep(values: number[], size: number): boolean {
  if (values[0] !== 0 || values.length < 2) return false;
  const step = values[1] - values[0];
  return size % step === 0 && values.length === size / step && values.every((v, i) => v === i * step);
}
