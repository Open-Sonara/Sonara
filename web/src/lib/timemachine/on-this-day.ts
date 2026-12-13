/**
 * Sonara Time Machine (Phase 41), W1: On This Day (`GET /timemachine/on-this-day`; docs/API.md "Time Machine →
 * Soundtracks, On This Day and sessions"): what you played on a local date in every earlier year, exact-date plays
 * and, apart from them, plays within a few days. The API leaves out years with nothing to show; this module says why
 * for each of them from the coverage summary (no plays recorded while a source covered the date, history paused, left
 * out by your settings, or no listening history at all), never "you didn't listen".
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { MONTH_NAMES } from "./periods";
import { timeMachineKeys } from "./realtime";
import type { SessionSummary } from "./sessions";
import type { CoverageSummary, LocalDay, TimeMachineItem, TimeMachineWarning } from "./types";

export interface OnThisDayCounts {
  plays: number;
  events: number;
  listened_ms: number;
  unknown_durations: number;
  recordings: number;
  items: TimeMachineItem[];
}

export interface OnThisDayNearby extends OnThisDayCounts {
  from: LocalDay;
  to: LocalDay;
}

export interface OnThisDayYear {
  year: number;
  date: LocalDay;
  years_ago: number;
  /** 29 February shown on 28 February in a year without one. */
  mapped_from_leap_day: boolean;
  exact: OnThisDayCounts;
  nearby: OnThisDayNearby | null;
  albums: { id: UUID; title: string; artist: string | null }[];
  artists: { milestone_id: UUID; artist_id: UUID; name: string; precision: string }[];
  sessions: SessionSummary[];
  playlists: { id: UUID; name: string; created: boolean; changes: number }[];
  favorites: { items: TimeMachineItem[]; albums: { id: UUID; title: string; artist: string | null }[]; artists: { id: UUID; name: string }[] };
}

export interface OnThisDay {
  day: LocalDay;
  window: number;
  tz: string;
  today: LocalDay;
  first_known: LocalDay | null;
  years: OnThisDayYear[];
  hidden: number;
  skipped: number;
  milestones_available: boolean;
  warnings: TimeMachineWarning[];
}

/** The overview block `on_this_day`. */
export interface OnThisDayBlock {
  day: LocalDay;
  window: number;
  years: number[];
  nearby_years: number[];
  plays: number;
  nearby_plays: number;
  recordings: number;
  featured: TimeMachineItem[];
}

export const onThisDayApi = {
  /** `date` (default today in your time zone) and `window` (0–7, default your preference). */
  get: ({ date, window }: { date?: LocalDay | null; window?: number | null } = {}) =>
    api.get<OnThisDay>("/timemachine/on-this-day", { query: { date: date ?? undefined, window: window ?? undefined } }),
};

export const onThisDayKeys = {
  all: [...timeMachineKeys.all, "on-this-day"] as const,
  day: (date: LocalDay | null, window: number | null) => [...timeMachineKeys.all, "on-this-day", date ?? "today", window ?? "preference"] as const,
};

/** A date without its year: "13 December". */
export function dateWords(day: LocalDay): string {
  const m = /^\d{4}-(\d{2})-(\d{2})$/.exec(day);
  return m ? `${Number(m[2])} ${MONTH_NAMES[Number(m[1]) - 1]}` : day;
}

/** "1 year ago", "7 years ago". */
export function yearsAgoText(n: number): string {
  return n === 1 ? "1 year ago" : `${n} years ago`;
}

/** Every exact-date item of the answer, newest year first (for playing or saving all years). */
export function allExactItems(data: Pick<OnThisDay, "years">): TimeMachineItem[] {
  return data.years.flatMap((y) => y.exact.items);
}

function times(n: number): string {
  return n === 1 ? "once" : `${n.toLocaleString("en-US")} times`;
}

/**
 * The evidence line of an On This Day item: "Played 3 times that day" (a year's exact date), "Played twice in the
 * days around it" (nearby), "Played 5 times on this date in earlier years" (the overview's summary).
 */
export function onThisDayEvidence(item: TimeMachineItem, where: "day" | "nearby" | "years"): string | null {
  const plays = item.evidence?.plays;
  if (typeof plays !== "number" || plays <= 0) return null;
  if (where === "nearby") return `Played ${times(plays)} in the days around it`;
  if (where === "years") return `Played ${times(plays)} on this date in earlier years`;
  return `Played ${times(plays)} that day`;
}

/** Whether a year has anything to show beyond its plays. */
export function hasExtras(year: OnThisDayYear): boolean {
  return year.albums.length + year.artists.length + year.sessions.length + year.playlists.length + year.favorites.items.length + year.favorites.albums.length + year.favorites.artists.length > 0;
}

/** Why a year isn't in the answer. */
export type MissingReason = "silent" | "paused" | "excluded" | "no_data";

export const MISSING_REASON_TEXT: Record<MissingReason, string> = {
  silent: "Sonara’s history covers the date and no plays were recorded on or near it.",
  paused: "Listening history was paused around the date.",
  excluded: "Only sources your settings leave out cover the date.",
  no_data: "No source of your listening history covers the date.",
};

const isLeap = (y: number) => (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;

/** The date `day`'s month and day falls on in `year` (29 February → 28 February in other years). */
export function sameDateIn(day: LocalDay, year: number): LocalDay {
  const month = day.slice(5, 7);
  let date = day.slice(8, 10);
  if (month === "02" && date === "29" && !isLeap(year)) date = "28";
  return `${String(year).padStart(4, "0")}-${month}-${date}`;
}

function addDays(day: LocalDay, n: number): LocalDay {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

/**
 * The earlier years the answer left out, from the first known listen's year to the year before `data.day`, with why
 * (from the coverage summary's sources and pauses), newest first and grouped into runs of the same reason.
 */
export function missingYears(data: Pick<OnThisDay, "day" | "first_known" | "years" | "window">, coverage: Pick<CoverageSummary, "sources" | "pauses"> | null | undefined): { from: number; to: number; reason: MissingReason }[] {
  if (!data.first_known) return [];
  const shown = new Set(data.years.map((y) => y.year));
  const first = Number(data.first_known.slice(0, 4));
  const last = Number(data.day.slice(0, 4)) - 1;
  const reasons: { year: number; reason: MissingReason }[] = [];
  for (let year = last; year >= first; year--) {
    if (shown.has(year)) continue;
    const date = sameDateIn(data.day, year);
    const lo = addDays(date, -data.window);
    const hi = addDays(date, data.window);
    const sources = coverage?.sources ?? [];
    // Pauses are instants; a day either side keeps a time zone from making a paused day look silent.
    const paused = (coverage?.pauses ?? []).some((p) => p.from.slice(0, 10) <= addDays(hi, 1) && (p.to ? p.to.slice(0, 10) : "9999-12-31") >= addDays(lo, -1));
    const included = sources.some((s) => s.included && s.first_day <= hi && s.last_day >= lo);
    const leftOut = sources.some((s) => !s.included && s.first_day <= hi && s.last_day >= lo);
    const reason: MissingReason = paused ? "paused" : included ? "silent" : leftOut ? "excluded" : "no_data";
    reasons.push({ year, reason });
  }
  const runs: { from: number; to: number; reason: MissingReason }[] = [];
  for (const { year, reason } of reasons) {
    const run = runs[runs.length - 1];
    if (run && run.reason === reason && run.from === year + 1) run.from = year;
    else runs.push({ from: year, to: year, reason });
  }
  return runs;
}

/** "2019" or "2016–2018". */
export function yearRunText(run: { from: number; to: number }): string {
  return run.from === run.to ? String(run.from) : `${run.from}–${run.to}`;
}
