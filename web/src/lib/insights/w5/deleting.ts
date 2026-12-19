/**
 * Sonara Insights (Phase 43), W5: choosing plays to delete, "Delete all my analytics" and how long data is kept
 * (docs/API.md, "Deleting, keeping and checking data"). What a page chose is a {@link PlayChoice}; what is asked of the
 * server a {@link PlaySelection}, which can also be an address, so a history or a session can open the chooser with its own
 * plays in it:
 *
 *     <Link href={deletePlaysHref({ first_day: "2026-03-01", last_day: "2026-03-04" })}>Delete part of your history</Link>
 *     <Link href={deletePlaysHref({ sessions: [session.id] })}>Delete this session</Link>
 *
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import { api, type RequestOptions } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { blendKeys } from "@/lib/blend/keys";
import { importedHistoryKeys } from "@/lib/migration/history";
import { formatCount, formatDay, formatListening } from "@/lib/stats/stats";
import { timeMachineKeys } from "@/lib/timemachine/api";
import { localDayOf, shiftDay } from "@/lib/timemachine/sessions";
import { insightsKeys } from "../keys";
import { isDay } from "../period";
import type { InsightsRetention } from "../settings";
import type { InsightsJob } from "../types";
import { forgetAnswers } from "../w1/offline";

// --- what is chosen -----------------------------------------------------------------------------------------------------

/** What plays can be chosen by besides their time. Kinds narrow each other, values of one kind add up; everything that
 *  names music is one kind. */
export const CHOICE_KINDS = ["artists", "albums", "tracks", "devices", "clients", "sources", "sessions"] as const;
export type ChoiceKind = (typeof CHOICE_KINDS)[number];

export type PlaySelection = Partial<Record<ChoiceKind, string[]>> & {
  /** Whole days in the person's time zone. */
  first_day?: string;
  last_day?: string;
  /** Moments; `until` isn't part of it. */
  since?: ISODateTime;
  until?: ISODateTime;
};

export interface PlayChoice extends Record<ChoiceKind, string[]> {
  /** Moments ("2026-03-02T19:30", in the person's time zone) instead of whole days ("2026-03-02"). */
  exact: boolean;
  from: string;
  to: string;
}

export const NO_CHOICE: PlayChoice = { exact: false, from: "", to: "", artists: [], albums: [], tracks: [], devices: [], clients: [], sources: [], sessions: [] };

/** The server takes this many of one kind. */
export const MOST: Record<ChoiceKind, number> = { artists: 200, albums: 200, tracks: 200, devices: 200, clients: 200, sources: 200, sessions: 50 };

const EARLIEST = "1970-01-01";
const LOCAL = /^(\d{4}-\d{2}-\d{2})T([01]\d|2[0-3]):[0-5]\d$/;

/** The moment a clock in `timeZone` shows `local` ("2026-03-02T19:30"). */
export function momentIn(local: string, timeZone: string): Date {
  const wanted = Date.parse(`${local}:00Z`);
  const ahead = (at: number): number => {
    const parts = new Intl.DateTimeFormat("en-US", { timeZone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric" }).formatToParts(new Date(at));
    const part = (type: string) => Number(parts.find((p) => p.type === type)?.value);
    return Date.UTC(part("year"), part("month") - 1, part("day"), part("hour"), part("minute"), part("second")) - at;
  };
  return new Date(wanted - ahead(wanted - ahead(wanted)));
}

/** What a clock in `timeZone` shows then: "2026-03-02T19:30". */
export function localTime(iso: ISODateTime, timeZone: string): string {
  const time = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(iso));
  return `${localDayOf(iso, timeZone)}T${time}`;
}

/** From whole days to times and back, keeping what was chosen: the last day ends when the next begins. */
export function withTimes(choice: PlayChoice, exact: boolean): PlayChoice {
  if (exact === choice.exact) return choice;
  if (exact) return { ...choice, exact, from: isDay(choice.from) ? `${choice.from}T00:00` : "", to: isDay(choice.to) ? `${shiftDay(choice.to, 1)}T00:00` : "" };
  const [from, to] = [choice.from.slice(0, 10), choice.to.slice(0, 10)];
  return { ...choice, exact, from, to: isDay(to) && choice.to.endsWith("T00:00") ? shiftDay(to, -1) : to };
}

export interface AskedPlays {
  /** null: nothing is chosen (which the server would read as everything), or it can't be asked like this. */
  selection: PlaySelection | null;
  problems: { from?: string; to?: string };
}

export function askedPlays(choice: PlayChoice, timeZone: string): AskedPlays {
  const { exact, from, to } = choice;
  const problems: AskedPlays["problems"] = {};
  const valid = (text: string) => (exact ? LOCAL.test(text) && isDay(text.slice(0, 10)) : isDay(text)) && text >= EARLIEST;
  if (from && !valid(from)) problems.from = "This isn’t a day Sonara can have plays of.";
  if (to && !valid(to)) problems.to = "This isn’t a day Sonara can have plays of.";
  if (from && to && !problems.from && !problems.to && (exact ? to <= from : to < from)) problems.to = exact ? "This is before the beginning." : "The last day is before the first.";
  if (Object.keys(problems).length > 0) return { selection: null, problems };
  const selection: PlaySelection = {};
  if (from) Object.assign(selection, exact ? { since: momentIn(from, timeZone).toISOString() } : { first_day: from });
  if (to) Object.assign(selection, exact ? { until: momentIn(to, timeZone).toISOString() } : { last_day: to });
  for (const kind of CHOICE_KINDS) if (choice[kind].length > 0) selection[kind] = choice[kind];
  return { selection: Object.keys(selection).length > 0 ? selection : null, problems };
}

// --- as an address --------------------------------------------------------------------------------------------------------

export const CHOOSE_PLAYS = "choose-plays";
const NAMES: Record<ChoiceKind, string> = { artists: "artist", albums: "album", tracks: "track", devices: "device", clients: "app", sources: "source", sessions: "session" };
const ID = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
const KNOWN: Record<ChoiceKind, (value: string) => boolean> = {
  artists: (v) => ID.test(v),
  albums: (v) => ID.test(v),
  tracks: (v) => ID.test(v),
  devices: (v) => /^[dlc]:./.test(v) && v.length <= 200,
  clients: (v) => v.length > 0 && v.length <= 200,
  sources: (v) => v === "native" || v === "imported" || ID.test(v),
  sessions: (v) => ID.test(v),
};

/** The privacy page with these plays already chosen; without any, its chooser. */
export function deletePlaysHref(selection: PlaySelection = {}): string {
  const out = new URLSearchParams();
  if (selection.first_day) out.set("from", selection.first_day);
  if (selection.last_day) out.set("to", selection.last_day);
  if (selection.since) out.set("since", selection.since);
  if (selection.until) out.set("until", selection.until);
  for (const kind of CHOICE_KINDS) for (const value of selection[kind] ?? []) out.append(NAMES[kind], value);
  const text = out.toString();
  return `/settings/privacy${text ? `?${text}` : ""}#${CHOOSE_PLAYS}`;
}

/** The choice in an address; null without one, and when a part of it can't be read: without that part it would be more. */
export function choiceInAddress(address: Pick<URLSearchParams, "get" | "getAll">, timeZone: string): PlayChoice | null {
  const days = [address.get("from"), address.get("to")];
  const moments = [address.get("since"), address.get("until")];
  const exact = moments.some(Boolean);
  if (exact && days.some(Boolean)) return null;
  if (days.some((d) => d && !isDay(d)) || moments.some((m) => m && Number.isNaN(Date.parse(m)))) return null;
  const [from, to] = exact ? moments.map((m) => (m ? localTime(m, timeZone) : "")) : days.map((d) => d ?? "");
  const choice: PlayChoice = { ...NO_CHOICE, exact, from, to };
  for (const kind of CHOICE_KINDS) {
    const values = [...new Set(address.getAll(NAMES[kind]))];
    if (values.length > MOST[kind] || !values.every(KNOWN[kind])) return null;
    choice[kind] = values;
  }
  return from || to || CHOICE_KINDS.some((kind) => choice[kind].length > 0) ? choice : null;
}

// --- what would go -------------------------------------------------------------------------------------------------------

export interface Gone {
  code: string;
  count: number;
  text: string;
}
export interface Stays {
  code: string;
  count: number | null;
  text: string;
}

interface Told {
  preview: boolean;
  /** What was made from it and goes too, or is made again without it. */
  also: Gone[];
  /** What doesn't go, and why. */
  stays: Stays[];
  /** What recovery points still hold. */
  backups: string;
  downloaded_files: string;
}

/** `GET /me/history/preview` and `DELETE /me/history?…&confirm=`. */
export interface HistoryDeletion extends Told {
  /** Every started play: the number to confirm. */
  events: number;
  /** Those that count in statistics. */
  plays: number;
  listened_ms: number;
  /** Different ones; null: not known, some of the plays are only kept as sums. */
  recordings: number | null;
  first_day: string | null;
  last_day: string | null;
  /** Of `events`, the ones that are only kept as sums. */
  summarized: number;
  /** Counts of an import ("played 50 times") that go as well. */
  imported_totals: number;
}

/** `GET /insights/data/deletion` and `DELETE /insights/data`. */
export interface AnalyticsDeletion extends Told {
  dashboards: boolean;
}

/** One of one's sessions, as far as choosing it needs (`GET /insights/sessions`). */
export interface SessionChoice {
  id: UUID;
  day: string;
  started_at: ISODateTime;
  ended_at: ISODateTime;
  plays: number;
  starts: number;
  approximate: boolean;
  client: { label: string } | null;
  artists: { label: string }[];
  /** Its single plays aren't kept: it can't be opened, and not be chosen. */
  summarized: boolean;
}

// --- how long it is kept ---------------------------------------------------------------------------------------------------

export type RetentionKey = keyof InsightsRetention;

export interface RetentionRule {
  key: RetentionKey;
  label: string;
  /** null: for good. */
  days: number | null;
  /** What no longer works for what is older. */
  after: string[];
  /** What isn't touched. */
  stays: string;
}

/** `GET /insights/retention`. */
export interface Retention {
  rules: RetentionRule[];
  mine: {
    /** Plays of earlier days are only there as sums. */
    summarized_before: string | null;
    /** Of plays before this day devices, pauses and jumps aren't kept. */
    details_before: string | null;
  };
  may_change: boolean;
}

/** What a limit would take from the whole server at the next run. */
export interface RetentionFound extends RetentionRule {
  before: string | null;
  /** null: not counted. */
  count: number | null;
  people: number | null;
  text: string;
}

export interface RetentionPreview {
  items: RetentionFound[];
  last_run: InsightsJob | null;
}

export const deletingKeys = {
  preview: (selection: PlaySelection | null) => [...insightsKeys.all, "deleting", "plays", selection] as const,
  analytics: (dashboards: boolean) => [...insightsKeys.all, "deleting", "analytics", dashboards] as const,
  sessions: (from: string, to: string) => [...insightsKeys.numbers, "deleting", "sessions", from, to] as const,
  players: [...insightsKeys.numbers, "deleting", "players"] as const,
  name: (kind: ChoiceKind, id: string) => [...insightsKeys.all, "deleting", "name", kind, id] as const,
  retention: [...insightsKeys.all, "retention"] as const,
  limits: (limits: Limits) => [...insightsKeys.all, "retention", "preview", limits] as const,
};

type Protected = Pick<RequestOptions, "waitForProtection">;
/** Limits in days. One that is kept for good can't be said: the server takes the saved one for it ({@link takenBy}). */
export type Limits = Partial<Record<RetentionKey, number>>;

export const deletingApi = {
  preview: (selection: PlaySelection, signal?: AbortSignal) => api.get<HistoryDeletion>("/me/history/preview", { query: { ...selection }, signal }),
  /** 409 with `details.reason` `changed` when more would go by now than `confirm`. */
  remove: (selection: PlaySelection, confirm: number, options?: Protected) => api.delete<HistoryDeletion>("/me/history", { query: { ...selection, confirm }, ...options }),
  previewAnalytics: (dashboards: boolean, signal?: AbortSignal) => api.get<AnalyticsDeletion>("/insights/data/deletion", { query: { dashboards }, signal }),
  removeAnalytics: (dashboards: boolean, options?: Protected) => api.delete<AnalyticsDeletion>("/insights/data", { query: { dashboards }, ...options }),
  sessions: (from: string, to: string, signal?: AbortSignal) =>
    api.get<{ items: SessionChoice[]; next_cursor: string | null }>("/insights/sessions", { query: from && to ? { from, to, limit: 100 } : { period: "lifetime", limit: 100 }, signal }),
  session: (id: UUID) => api.get<{ session: SessionChoice }>(`/insights/sessions/${encodeURIComponent(id)}`).then((found) => found.session),
  retention: () => api.get<Retention>("/insights/retention"),
  previewRetention: (limits: Limits, signal?: AbortSignal) => api.get<RetentionPreview>("/insights/retention/preview", { query: { ...limits }, signal }),
  applyRetention: () => api.post<{ job: InsightsJob }>("/insights/retention/run"),
};

/** Everything shown that was made from plays, after some of them were deleted, and what this browser kept for reading offline. */
export function playsDeleted(queryClient: QueryClient): void {
  void forgetAnswers();
  for (const queryKey of [queryKeys.history, queryKeys.statsAll, queryKeys.rewindAll, insightsKeys.all, timeMachineKeys.all, blendKeys.all, importedHistoryKeys.overview])
    void queryClient.invalidateQueries({ queryKey });
}

// --- in words --------------------------------------------------------------------------------------------------------------

export const playsText = (n: number): string => `${formatCount(n)} ${n === 1 ? "play" : "plays"}`;
const countsText = (n: number): string => `${formatCount(n)} imported play ${n === 1 ? "count" : "counts"}`;

/** Whether there is anything to delete. */
export const anythingGoes = (found: Pick<HistoryDeletion, "events" | "imported_totals">): boolean => found.events > 0 || found.imported_totals > 0;

/** "1,234 plays", "1,234 plays and 2 imported play counts". */
export function goneText({ events, imported_totals: totals }: Pick<HistoryDeletion, "events" | "imported_totals">): string {
  return [events > 0 || totals === 0 ? playsText(events) : null, totals > 0 ? countsText(totals) : null].filter(Boolean).join(" and ");
}

/** "Mar 1, 2026", "Mar 1, 2026 to Mar 4, 2026". */
export function daysText(first: string | null, last: string | null): string | null {
  if (!first || !last) return null;
  return first === last ? formatDay(first) : `${formatDay(first)} to ${formatDay(last)}`;
}

/** What the plays are, in short sentences. */
export function goneFacts(found: HistoryDeletion): string[] {
  const { events, plays, listened_ms: ms, recordings, summarized } = found;
  if (events === 0) return [];
  const days = daysText(found.first_day, found.last_day);
  const heard = [ms > 0 ? `${formatListening(ms)} of listening` : null, recordings ? `${formatCount(recordings)} ${recordings === 1 ? "song" : "songs"}` : null].filter(Boolean).join(", ");
  const short = events - plays;
  const they = (n: number) => (n === events ? (n === 1 ? "It" : "All of them") : formatCount(n));
  return [
    [heard, days].filter(Boolean).join(" · "),
    short > 0 ? `${they(short)} ${short === 1 ? "was" : "were"} too short to count in your statistics.` : "",
    summarized > 0 ? `${they(summarized)} ${summarized === 1 ? "is" : "are"} older and only kept as ${summarized === 1 ? "a part of the sums" : "sums"} per day.` : "",
  ].filter(Boolean);
}

/** "For good", "1 day", "500 days". */
export const keptText = (days: number | null): string => (days === null ? "For good" : `${formatCount(days)} ${days === 1 ? "day" : "days"}`);

// --- limits before they are saved --------------------------------------------------------------------------------------------

/** Those that keep something for a shorter time than the saved ones. */
export function shortened(saved: InsightsRetention, next: InsightsRetention): RetentionKey[] {
  return (Object.keys(next) as RetentionKey[]).filter((key) => {
    const [before, after] = [saved[key], next[key]];
    return after !== null && (before === null || after < before);
  });
}

/** What can be asked of the preview: limits with a number. */
export function limitsOf(next: InsightsRetention): Limits {
  return Object.fromEntries(Object.entries(next).filter(([, days]) => days !== null)) as Limits;
}

/** What the limits of a draft take: the preview without those that are kept for good now, which it took the saved limit for. */
export function takenBy(preview: RetentionPreview, next: InsightsRetention): RetentionFound[] {
  return preview.items.filter((item) => next[item.key] !== null && item.count !== 0);
}

/** The server says it in one go ("… would be summarized. These things no longer work for that time: …"). The list is
 *  easier to read as one; what isn't written like this stays as it is. */
export function partsOf({ text, after, stays }: RetentionFound): { goes: string; after: string[]; stays: string } {
  const rest = `${after.length ? ` These things no longer work for that time: ${after.join(", ")}.` : ""}${stays ? ` ${stays}` : ""}`;
  return rest && text.endsWith(rest) ? { goes: text.slice(0, -rest.length), after, stays } : { goes: text, after: [], stays: "" };
}
