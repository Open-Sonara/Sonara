/**
 * Sonara Time Machine (Phase 41), W1: reconstructed listening sessions (`GET /timemachine/sessions`,
 * `GET /timemachine/sessions/{id}`; docs/API.md "Time Machine → Sessions"). No source keeps session ids, so every
 * session is reconstructed from plays close together on one source and device; start and end are approximate when
 * plays don't say how long they lasted. Replaying a session plays it again through the ordinary player: new plays,
 * nothing backdated, the originals untouched.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { timeMachineKeys } from "./realtime";
import type { LocalDay, TimeMachineItem, TimeMachineWarning } from "./types";

export const MIN_GAP = 5;
export const MAX_GAP = 240;
export const MAX_RANGE_DAYS = 92;

export interface SessionSummary {
  /** The first play's id. */
  id: UUID;
  day: LocalDay;
  start: ISODateTime;
  end: ISODateTime;
  approximate: boolean;
  approximate_reasons: string[];
  events: number;
  plays: number;
  listened_ms: number;
  unknown_durations: number;
  recordings: number;
  sources: { key: string; name: string }[];
  device_label: string | null;
  gap_min: number;
  /** More than 48 hours of plays: only the first 48 are shown. */
  truncated: boolean;
  reconstructed: true;
  reason: string;
}

export interface SessionDetail extends SessionSummary {
  items: TimeMachineItem[];
  hidden: number;
  skipped: number;
  warnings: TimeMachineWarning[];
}

export interface SessionPage {
  items: SessionSummary[];
  next_cursor: string | null;
  from: LocalDay;
  to: LocalDay;
  gap_min: number;
}

export interface SessionQuery {
  from?: LocalDay | null;
  to?: LocalDay | null;
  gap?: number | null;
  limit?: number;
  cursor?: string | null;
}

export const sessionsApi = {
  list: ({ from, to, gap, limit, cursor }: SessionQuery = {}) =>
    api.get<SessionPage>("/timemachine/sessions", { query: { from: from ?? undefined, to: to ?? undefined, gap: gap ?? undefined, limit, cursor: cursor ?? undefined } }),
  get: (id: UUID, gap?: number | null) => api.get<SessionDetail>(`/timemachine/sessions/${id}`, { query: { gap: gap ?? undefined } }),
};

export const sessionKeys = {
  all: [...timeMachineKeys.all, "sessions"] as const,
  list: (query: Omit<SessionQuery, "cursor" | "limit">) => [...timeMachineKeys.all, "sessions", "list", query.from ?? null, query.to ?? null, query.gap ?? null] as const,
  detail: (id: UUID, gap: number | null) => [...timeMachineKeys.all, "sessions", "detail", id, gap] as const,
};

export const APPROXIMATE_REASON_LABELS: Record<string, string> = {
  unknown_durations: "some plays don’t say how long they lasted",
  minute_precision: "some plays are known only to the minute",
  end_times: "the source recorded when tracks ended, not when they started",
};

/** "Approximate: some plays don’t say how long they lasted." (empty when the session isn't approximate). */
export function approximateText(session: Pick<SessionSummary, "approximate" | "approximate_reasons">): string {
  if (!session.approximate) return "";
  const reasons = session.approximate_reasons.map((r) => APPROXIMATE_REASON_LABELS[r] ?? r.replace(/_/g, " "));
  if (reasons.length === 0) return "Approximate start and end.";
  return `Approximate start and end: ${reasons.join("; ")}.`;
}

/** A time of day ("14:05") in the person's time zone. */
export function clockTime(iso: ISODateTime, timeZone: string): string {
  try {
    return new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit" }).format(new Date(iso));
  } catch {
    return new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", hour: "2-digit", minute: "2-digit" }).format(new Date(iso));
  }
}

/** The local day an instant falls on in `timeZone` (`YYYY-MM-DD`). */
export function localDayOf(iso: ISODateTime, timeZone: string): LocalDay {
  const parts = (zone: string) => new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(iso));
  try {
    return parts(timeZone);
  } catch {
    return parts("UTC");
  }
}

/** "14:05 – 16:40", with "about" when approximate and the end's day when it ends on another day. */
export function sessionTimes(session: Pick<SessionSummary, "start" | "end" | "approximate" | "day">, timeZone: string): string {
  const start = clockTime(session.start, timeZone);
  const end = clockTime(session.end, timeZone);
  const endDay = localDayOf(session.end, timeZone);
  const span = endDay !== session.day ? `${start} – ${end} the next day` : start === end ? start : `${start} – ${end}`;
  return session.approximate ? `About ${span}` : span;
}

/** "Last.fm on Kitchen speaker", "Played in Sonara". */
export function sourcesText(session: Pick<SessionSummary, "sources" | "device_label">): string {
  const names = session.sources.map((s) => s.name || "An import that was removed");
  const text = names.join(" and ");
  return session.device_label ? `${text} on ${session.device_label}` : text;
}

function minutesSeconds(ms: number): string {
  const total = Math.round(ms / 1000);
  const m = Math.floor(total / 60);
  const s = total % 60;
  if (m === 0) return `${s} s`;
  return s ? `${m} min ${s} s` : `${m} min`;
}

/** The line under a replayed play: how long it played (when known), skipped, the precision and the file note. */
export function sessionItemNote(item: TimeMachineItem): string | null {
  const e = item.evidence ?? {};
  const parts: string[] = [];
  const played = typeof e.played_ms === "number" ? e.played_ms : null;
  parts.push(played === null ? "How long it played isn’t known" : `Played for ${minutesSeconds(played)}`);
  if (e.skipped === true) parts.push("Skipped");
  if (e.counted === false) parts.push("Not counted as a play");
  if (e.time_precision === "minute") parts.push("Time known to the minute");
  const file = e.file && typeof e.file === "object" ? (e.file as { note?: unknown; available?: unknown }) : null;
  if (file && typeof file.note === "string" && file.note) parts.push(file.note);
  return parts.length ? parts.join(" · ") : null;
}

/** Days between two local days, both counted. */
export function daysInRange(from: LocalDay, to: LocalDay): number {
  return Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000) + 1;
}

/** A local day moved by `n` days. */
export function shiftDay(day: LocalDay, n: number): LocalDay {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

/** Why a range can't be read, or null: both days, in order, at most 92 days. */
export function rangeError(from: string, to: string): string | null {
  const day = /^\d{4}-\d{2}-\d{2}$/;
  if (!day.test(from) || !day.test(to)) return "Choose both days.";
  if (to < from) return "The last day is before the first.";
  if (daysInRange(from, to) > MAX_RANGE_DAYS) return `Choose at most ${MAX_RANGE_DAYS} days.`;
  return null;
}
