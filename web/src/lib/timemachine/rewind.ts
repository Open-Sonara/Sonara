/**
 * Sonara Time Machine (Phase 41), W2: Historical Rewind (docs/API.md "Time Machine → Historical Rewind"): Rewind's own
 * report and cards for any period Time Machine can name (a year, a season, a custom range, an era, a chapter, "3 years
 * ago"…, at most 3,660 days), read the way Time Machine reads history, with how much of the period Sonara covers and
 * where the plays came from. Reports can be saved (each save is a new report, never overwriting one unless you confirm
 * replacing it); long periods are built by a job.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, RewindReport } from "@/lib/api/types";
import { timeMachineKeys } from "./realtime";
import type { JobAccepted, Period, TimeMachineWarning } from "./types";

const BASE = "/timemachine/rewind";
const enc = encodeURIComponent;

export const MAX_DAYS = 3660;
export const LABEL_MAX = 120;

export interface HistoricalBlock {
  period: Period;
  /** "Rewind 2014", "Summer 2020 Rewind", an era or chapter's own name. */
  title: string;
  tz: string;
  coverage: { state: string; warnings: TimeMachineWarning[]; counts: Record<string, number>; covered_days: number; days: number };
  sources: { key: string; kind: "native" | "imported"; name: string | null; plays: number }[];
}

export type HistoricalReport = Omit<RewindReport, "stored"> & {
  stored?: boolean;
  historical?: HistoricalBlock;
  saved: boolean;
  id?: string | null;
  label?: string | null;
  created_at?: ISODateTime;
  /** Being counted again in the background, because listening it was counted from was deleted. */
  recounting?: boolean;
};

export interface SavedHeadline {
  id: string;
  label: string;
  title: string | null;
  period: Period | null;
  first_day: string;
  last_day: string;
  tz: string;
  available: boolean;
  /** Null while `recounting` (listening it was counted from was deleted): opening it counts it again. */
  plays: number | null;
  minutes: number | null;
  artists: number | null;
  recounting?: boolean;
  /** Counted by an older Sonara, which counted some things differently. */
  counted_before?: string | null;
  generated_at: ISODateTime;
  created_at: ISODateTime;
  stale: boolean;
  stale_at: ISODateTime | null;
}

export interface SaveBody {
  period: string;
  label?: string;
  replace_id?: string;
  confirm_replace?: boolean;
  job_id?: string;
}

export const historicalRewindApi = {
  generate: (period: string) => api.post<HistoricalReport | JobAccepted>(`${BASE}/generate`, { period }),
  save: (body: SaveBody) => api.post<HistoricalReport | JobAccepted>(`${BASE}/save`, body),
  list: (offset = 0) => api.get<{ items: SavedHeadline[]; total: number }>(BASE, { query: { limit: 50, offset } }),
  get: (id: string) => api.get<HistoricalReport>(`${BASE}/${enc(id)}`),
  remove: (id: string) => api.delete<void>(`${BASE}/${enc(id)}`),
};

export const historicalRewindKeys = {
  all: [...timeMachineKeys.all, "rewind"] as const,
  list: () => [...timeMachineKeys.all, "rewind", "saved"] as const,
  report: (id: string) => [...timeMachineKeys.all, "rewind", "report", id] as const,
};

export function isJobAnswer(value: unknown): value is JobAccepted {
  return Boolean(value && typeof value === "object" && "job" in value && (value as JobAccepted).job && typeof (value as JobAccepted).job.id === "string");
}

/** A finished `rewind` job's report (`result.report`), or its saved report's id (`result.report_id`). */
export function jobReport(result: Record<string, unknown> | null | undefined): HistoricalReport | null {
  const report = result?.report;
  return report && typeof report === "object" ? (report as HistoricalReport) : null;
}

export function jobReportId(result: Record<string, unknown> | null | undefined): string | null {
  return typeof result?.report_id === "string" ? result.report_id : null;
}

/**
 * Rewind's own report for the same period, when Rewind has one (a year, a month or an ISO week): its `/rewind/<key>`
 * page. Null for periods only Time Machine names (ranges, seasons, eras…).
 */
export function rewindOwnKey(spec: string | null | undefined): string | null {
  if (!spec) return null;
  let m: RegExpExecArray | null;
  if ((m = /^year:(\d{4})$/.exec(spec))) return m[1];
  if ((m = /^month:(\d{4}-(?:0[1-9]|1[0-2]))$/.exec(spec))) return m[1];
  if ((m = /^week:(\d{4})-W(\d{2})$/i.exec(spec))) return `${m[1]}-W${m[2]}`;
  return null;
}

/** The headline numbers two reports are compared on. */
export interface Headline {
  plays: number;
  minutes: number;
  artists: number;
  tracks: number;
  albums: number;
  active_days: number;
}

export function headline(report: Pick<RewindReport, "totals">): Headline {
  const t = report.totals ?? ({} as RewindReport["totals"]);
  return {
    plays: t.plays ?? 0,
    minutes: Math.floor((t.listening_ms ?? 0) / 60_000),
    artists: t.artists ?? 0,
    tracks: t.tracks ?? 0,
    albums: t.albums ?? 0,
    active_days: t.active_days ?? 0,
  };
}

export const HEADLINE_LABELS: Record<keyof Headline, string> = {
  plays: "Plays",
  minutes: "Minutes listened",
  artists: "Artists",
  tracks: "Tracks",
  albums: "Albums",
  active_days: "Days with listening",
};

/** Rows comparing a saved report with a new generation (or Rewind's own): each number then and now and the change. */
export function compareHeadlines(before: Headline, after: Headline): { key: keyof Headline; label: string; before: number; after: number; change: number }[] {
  return (Object.keys(HEADLINE_LABELS) as (keyof Headline)[]).map((key) => ({ key, label: HEADLINE_LABELS[key], before: before[key], after: after[key], change: after[key] - before[key] }));
}

/** "+12", "−3", "No change". */
export function changeWords(change: number): string {
  if (change === 0) return "No change";
  return `${change > 0 ? "+" : "−"}${Math.abs(change).toLocaleString("en-US")}`;
}

/** The report's name: its saved label, its historical title, or Rewind's. */
export function reportTitle(report: Pick<HistoricalReport, "label" | "historical">): string {
  return report.label || report.historical?.title || "Historical Rewind";
}

/** Where the plays came from: "Sonara: 1,234 plays · Spotify (2019 export): 567 plays". */
export function sourcesText(sources: HistoricalBlock["sources"] | undefined): string | null {
  if (!sources?.length) return null;
  return sources
    .map((s) => `${s.kind === "native" ? "Sonara" : s.name || "Imported history"}: ${s.plays.toLocaleString("en-US")} ${s.plays === 1 ? "play" : "plays"}`)
    .join(" · ");
}

const FIXED_KINDS = new Set(["day", "week", "month", "season", "year", "decade", "range"]);

/**
 * The period to build a saved report again with: its own spec when it names fixed days (a year, a season, dates…), else
 * the days it covered (`range:first..last`), since "3 years ago", "your first year", a random month or an edited era
 * may name other days now.
 */
export function regenerateSpec(report: Pick<HistoricalReport, "historical" | "period">): string | null {
  const period = report.historical?.period;
  if (period && FIXED_KINDS.has(period.kind)) return period.spec;
  const first = period?.start_day ?? report.period?.first_day;
  const last = period?.end_day ?? report.period?.last_day;
  return first && last ? `range:${first}..${last}` : null;
}
