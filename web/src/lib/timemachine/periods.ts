/**
 * Sonara Time Machine (Phase 41): period specs as the API reads them (docs/API.md "Time Machine → Periods";
 * `services/timemachine/periods.py`): `day:2017-06-12`, `week:2017-W24`, `month:2017-06`, `season:2017-summer`,
 * `year:2017`, `decade:2010`, `range:2017-01-01..2017-03-31`, `ago:5y`, `first-year`, `earliest`, `random[:seed]`,
 * `era:<id>`, `chapter:<id>`. The period picker edits a draft (the fields as typed) and turns it into a spec with the
 * server's own syntax rules, so it only ever sends specs the API accepts; what a spec means (its days and label) is
 * always the server's answer (`GET /timemachine/periods/resolve`).
 * Not desktop-synced; no `next/*` imports.
 */

export type PeriodKind = "year" | "month" | "season" | "week" | "day" | "decade" | "range" | "ago" | "first-year" | "earliest" | "random" | "era" | "chapter";

export const MIN_YEAR = 1970;
export const MAX_YEAR = 2100;
export const MAX_RANGE_YEARS = 40;
export const MAX_AGO_YEARS = 100;
export const SEASONS = ["spring", "summer", "autumn", "winter"] as const;
export type Season = (typeof SEASONS)[number];

/** Every kind the API resolves, in the order the picker offers them. */
export const PERIOD_KINDS: { kind: PeriodKind; label: string; hint: string }[] = [
  { kind: "year", label: "Year", hint: "A calendar year." },
  { kind: "month", label: "Month", hint: "A calendar month." },
  { kind: "season", label: "Season", hint: "Three months. A season starts in the year you choose, so winter runs into the next year." },
  { kind: "week", label: "Week", hint: "The week (Monday to Sunday) that holds the day you choose." },
  { kind: "day", label: "Day", hint: "One day in your time zone." },
  { kind: "decade", label: "Decade", hint: "Ten years, like 2010 to 2019." },
  { kind: "range", label: "Dates", hint: "Any days, up to 40 years." },
  { kind: "ago", label: "Years ago", hint: "30 days around today’s date that many years ago." },
  { kind: "first-year", label: "Your first year", hint: "365 days from your first known listen." },
  { kind: "earliest", label: "Your earliest month", hint: "The month of your first known listen." },
  { kind: "random", label: "A random month", hint: "A month Sonara knows well, picked at random. The same pick gives the same month." },
  { kind: "era", label: "Listening era", hint: "One of your listening eras." },
  { kind: "chapter", label: "Life chapter", hint: "One of your life chapters." },
];

export const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
export const SEASON_LABELS: Record<Season, string> = { spring: "Spring", summer: "Summer", autumn: "Autumn", winter: "Winter" };

/** The picker's fields as typed (strings, so half-typed values survive). */
export interface PeriodDraft {
  kind: PeriodKind;
  year: string;
  /** 1–12 */
  month: string;
  season: Season;
  /** `YYYY-MM-DD`: the day of `day`, a day inside the week of `week`. */
  day: string;
  from: string;
  to: string;
  /** A year ending in 0. */
  decade: string;
  /** Years ago, 1–100. */
  ago: string;
  /** `random`'s seed (empty: today's date is the seed). */
  seed: string;
  /** The era's or chapter's id. */
  id: string;
}

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const pad = (n: number) => String(n).padStart(2, "0");

/** A UTC calendar date (days outside the month roll over, like `Date.UTC`; years here are 1970–2100). */
function utc(year: number, month: number, day: number): Date {
  return new Date(Date.UTC(year, month - 1, day));
}

/** `date` moved by `years`; 29 February becomes 28 February in other years (the server's `_add_years`). */
function addYears(date: Date, years: number): Date {
  const y = date.getUTCFullYear() + years;
  const moved = utc(y, date.getUTCMonth() + 1, date.getUTCDate());
  return moved.getUTCMonth() === date.getUTCMonth() ? moved : utc(y, date.getUTCMonth() + 1, date.getUTCDate() - 1);
}

function dayText(date: Date): string {
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}`;
}

/** A real calendar day `YYYY-MM-DD` (null otherwise). */
export function parseDay(value: string): Date | null {
  const m = DAY.exec(value.trim());
  if (!m) return null;
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const date = utc(y, mo, d);
  return date.getUTCFullYear() === y && date.getUTCMonth() === mo - 1 && date.getUTCDate() === d ? date : null;
}

/** The ISO week (`{ year, week }`) a day belongs to. */
export function isoWeekOf(date: Date): { year: number; week: number } {
  const d = utc(date.getUTCFullYear(), date.getUTCMonth() + 1, date.getUTCDate());
  const weekday = d.getUTCDay() || 7;
  d.setUTCDate(d.getUTCDate() + 4 - weekday);
  const yearStart = utc(d.getUTCFullYear(), 1, 1);
  return { year: d.getUTCFullYear(), week: Math.ceil(((d.getTime() - yearStart.getTime()) / 86_400_000 + 1) / 7) };
}

/** The Monday of ISO week `week` of `year`. */
export function mondayOfIsoWeek(year: number, week: number): Date {
  const jan4 = utc(year, 1, 4);
  return utc(year, 1, 4 - ((jan4.getUTCDay() || 7) - 1) + (week - 1) * 7);
}

/** How many ISO weeks `year` has (52 or 53). */
export function isoWeeksIn(year: number): number {
  return isoWeekOf(utc(year, 12, 28)).week;
}

/** The meteorological season (northern names) a day falls in, and the year that season starts in. */
function seasonOf(date: Date): { season: Season; year: number } {
  const month = date.getUTCMonth() + 1;
  if (month === 12) return { season: "winter", year: date.getUTCFullYear() };
  if (month <= 2) return { season: "winter", year: date.getUTCFullYear() - 1 };
  return { season: month <= 5 ? "spring" : month <= 8 ? "summer" : "autumn", year: date.getUTCFullYear() };
}

/** A draft for `kind` with sensible values around `today` (`YYYY-MM-DD`, the person's local day). */
export function defaultDraft(kind: PeriodKind = "year", today?: string): PeriodDraft {
  const local = new Date();
  const now = (today && parseDay(today)) || utc(local.getFullYear(), local.getMonth() + 1, local.getDate());
  const year = now.getUTCFullYear();
  const { season, year: seasonYear } = seasonOf(now);
  return {
    kind,
    year: String(kind === "season" ? seasonYear : year),
    month: String(now.getUTCMonth() + 1),
    season,
    day: dayText(now),
    from: `${year}-01-01`,
    to: dayText(now),
    decade: String(year - (year % 10)),
    ago: "1",
    seed: "",
    id: "",
  };
}

/** The draft a spec describes (a default draft for anything the picker can't read, e.g. a comma list). */
export function parsePeriodSpec(spec: string | null | undefined, today?: string): PeriodDraft {
  const base = defaultDraft("year", today);
  const text = (spec ?? "").trim();
  if (!text) return base;
  const [rawKind, ...rest] = text.split(":");
  const kind = rawKind.toLowerCase() as PeriodKind;
  const value = rest.join(":").trim();
  switch (kind) {
    case "year":
      return /^\d{4}$/.test(value) ? { ...base, kind, year: value } : base;
    case "month": {
      const m = /^(\d{4})-(\d{2})$/.exec(value);
      return m ? { ...base, kind, year: m[1], month: String(Number(m[2])) } : base;
    }
    case "season": {
      const m = /^(\d{4})-([a-z]+)$/i.exec(value);
      const name = m ? (m[2].toLowerCase() === "fall" ? "autumn" : m[2].toLowerCase()) : "";
      return m && (SEASONS as readonly string[]).includes(name) ? { ...base, kind, year: m[1], season: name as Season } : base;
    }
    case "week": {
      const m = /^(\d{4})-W(\d{2})$/i.exec(value);
      return m ? { ...base, kind, day: dayText(mondayOfIsoWeek(Number(m[1]), Number(m[2]))) } : base;
    }
    case "day":
      return parseDay(value) ? { ...base, kind, day: value } : base;
    case "decade":
      return /^\d{4}s?$/.test(value) ? { ...base, kind, decade: value.replace(/s$/, "") } : base;
    case "range": {
      const [from, to] = value.split("..").map((s) => s.trim());
      return from && to && parseDay(from) && parseDay(to) ? { ...base, kind, from, to } : base;
    }
    case "ago": {
      const m = /^(\d{1,3})y$/i.exec(value);
      return m ? { ...base, kind, ago: String(Number(m[1])) } : base;
    }
    case "first-year":
    case "earliest":
      return value ? base : { ...base, kind };
    case "random":
      return { ...base, kind, seed: /^\d{1,9}$/.test(value) ? value : "" };
    case "era":
    case "chapter":
      return UUID.test(value) ? { ...base, kind, id: value.toLowerCase() } : base;
    default:
      return base;
  }
}

function year(value: string): number | string {
  if (!/^\d{4}$/.test(value.trim())) return `Enter a year from ${MIN_YEAR} to ${MAX_YEAR}.`;
  const n = Number(value);
  return n >= MIN_YEAR && n <= MAX_YEAR ? n : `Enter a year from ${MIN_YEAR} to ${MAX_YEAR}.`;
}

function day(value: string, what = "a day"): Date | string {
  const date = parseDay(value);
  if (!date) return `Choose ${what}.`;
  const y = date.getUTCFullYear();
  return y >= MIN_YEAR && y <= MAX_YEAR ? date : `Choose ${what} from ${MIN_YEAR} to ${MAX_YEAR}.`;
}

/** The spec a draft describes, or why it can't be one yet (checked like the server's `check_syntax`). */
export function buildPeriodSpec(draft: PeriodDraft): { spec: string; error?: undefined } | { spec?: undefined; error: string } {
  switch (draft.kind) {
    case "year": {
      const y = year(draft.year);
      return typeof y === "string" ? { error: y } : { spec: `year:${y}` };
    }
    case "month": {
      const y = year(draft.year);
      if (typeof y === "string") return { error: y };
      const m = Number(draft.month);
      if (!Number.isInteger(m) || m < 1 || m > 12) return { error: "Choose a month." };
      return { spec: `month:${y}-${pad(m)}` };
    }
    case "season": {
      const y = year(draft.year);
      if (typeof y === "string") return { error: y };
      return SEASONS.includes(draft.season) ? { spec: `season:${y}-${draft.season}` } : { error: "Choose a season." };
    }
    case "week": {
      const d = day(draft.day, "a day in the week");
      if (typeof d === "string") return { error: d };
      const { year: y, week } = isoWeekOf(d);
      if (y < MIN_YEAR || y > MAX_YEAR) return { error: `Choose a day from ${MIN_YEAR} to ${MAX_YEAR}.` };
      return { spec: `week:${y}-W${pad(week)}` };
    }
    case "day": {
      const d = day(draft.day);
      return typeof d === "string" ? { error: d } : { spec: `day:${dayText(d)}` };
    }
    case "decade": {
      const y = year(draft.decade);
      if (typeof y === "string") return { error: "Choose a decade." };
      return y % 10 === 0 ? { spec: `decade:${y}` } : { error: "Choose a decade." };
    }
    case "range": {
      const from = day(draft.from, "the first day");
      if (typeof from === "string") return { error: from };
      const to = day(draft.to, "the last day");
      if (typeof to === "string") return { error: to };
      if (to < from) return { error: "The last day comes before the first one." };
      if (to >= addYears(from, MAX_RANGE_YEARS)) return { error: `Choose at most ${MAX_RANGE_YEARS} years.` };
      return { spec: `range:${dayText(from)}..${dayText(to)}` };
    }
    case "ago": {
      const n = Number(draft.ago);
      if (!/^\d{1,3}$/.test(draft.ago.trim()) || n < 1 || n > MAX_AGO_YEARS) return { error: `Enter a number of years from 1 to ${MAX_AGO_YEARS}.` };
      return { spec: `ago:${n}y` };
    }
    case "first-year":
    case "earliest":
      return { spec: draft.kind };
    case "random":
      return /^\d{1,9}$/.test(draft.seed) ? { spec: `random:${draft.seed}` } : { spec: "random" };
    case "era":
    case "chapter":
      return UUID.test(draft.id.trim()) ? { spec: `${draft.kind}:${draft.id.trim().toLowerCase()}` } : { error: draft.kind === "era" ? "Choose a listening era." : "Choose a life chapter." };
    default:
      return { error: "Choose a kind of period." };
  }
}

/** A new seed for `random:` (1–999,999,999). */
export function newSeed(random: () => number = Math.random): string {
  return String(1 + Math.floor(random() * 999_999_999));
}
