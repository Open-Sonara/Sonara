/**
 * Sonara Time Machine (Phase 41), W2: forgotten favorites (docs/API.md "Time Machine → Forgotten favorites"):
 * recordings you played a lot and haven't played for a long time, by your thresholds (Time Machine settings), with the
 * evidence each rests on. A favorite is "uncertain" when your recent listening may not all be in Sonara: then it's
 * said so, never "you forgot". Dismissing keeps one out of the list until restored; leaving one out of Time Machine is
 * an exclusion (undone by deleting the exclusion).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime } from "@/lib/api/types";
import { formatDate } from "@/lib/utils/format";
import { formatDay } from "./format";
import { agoText, monthSpan, playsText, timesText, type StoredPage } from "./lists";
import { timeMachineKeys } from "./realtime";
import type { JobAccepted, TimeMachineItem } from "./types";

const BASE = "/timemachine/forgotten-favorites";
const enc = encodeURIComponent;

/** `active` (default): suggested ones (candidates and those already shown). */
export type ForgottenFilter = "active" | "candidate" | "surfaced" | "rediscovered" | "dismissed";
export type ForgottenStateName = "candidate" | "surfaced" | "rediscovered" | "dismissed";
export type UncertainReason = "history_off" | "history_paused" | "recent_history_incomplete";

export interface ForgottenEvidence {
  kinds: string[];
  /** Plays counted for it (inside your chosen periods when you chose some). */
  plays: number;
  all_plays: number;
  listened_ms: number;
  unknown_duration: number;
  first_played_month: string;
  last_played_on: string;
  days_since: number;
  /** Its best 12 months. */
  peak: { start: string; end: string; plays: number };
  recent_plays: number;
  affinity: number | null;
  artist_id: string | null;
  rating: number | null;
  rating_label: string | null;
  /** How many of your own playlists hold it. */
  playlists: number;
  listened_weight: number;
  sources: string[];
  /** A favorite whose date is known: since when (ISO time). */
  favorite_since?: string;
}

export interface ForgottenState {
  id: string;
  state: ForgottenStateName;
  score: number;
  uncertain: boolean;
  uncertain_reason: UncertainReason | null;
  uncertain_message: string | null;
  surfaced_at: ISODateTime | null;
  rediscovered_at: ISODateTime | null;
  dismissed_at: ISODateTime | null;
  computed_at: ISODateTime | null;
}

export type ForgottenItem = TimeMachineItem & { forgotten: ForgottenState };

export interface ForgottenPage extends StoredPage<ForgottenItem> {
  /** The first uncertainty among the list's favorites (the same for all of them): why recent listening may be missing. */
  uncertain: { reason: UncertainReason; message: string } | null;
}

export interface ForgottenQuery {
  period?: string | null;
  state?: ForgottenFilter;
  uncertain?: boolean | null;
  limit?: number;
  offset?: number;
}

export interface ForgottenActionResult extends ForgottenState {
  recording_key: string;
}

export interface ExcludedResult {
  recording_key: string;
  excluded: true;
  exclusion_id: string;
}

export const forgottenApi = {
  list: ({ period, state, uncertain, limit, offset }: ForgottenQuery = {}) =>
    api.get<ForgottenPage>(BASE, { query: { period: period || undefined, state: state && state !== "active" ? state : undefined, uncertain: uncertain ?? undefined, limit, offset } }),
  dismiss: (key: string) => api.post<ForgottenActionResult>(`${BASE}/${enc(key)}/dismiss`),
  restore: (key: string) => api.post<ForgottenActionResult>(`${BASE}/${enc(key)}/restore`),
  exclude: (key: string) => api.post<ExcludedResult>(`${BASE}/${enc(key)}/exclude`),
  recompute: () => api.post<JobAccepted>(`${BASE}/recompute`),
  /** Undo an exclusion (`DELETE /timemachine/exclusions/{id}`). */
  removeExclusion: (id: string) => api.delete<void>(`/timemachine/exclusions/${enc(id)}`),
};

export const forgottenKeys = {
  all: [...timeMachineKeys.all, "forgotten"] as const,
  list: (q: Omit<ForgottenQuery, "offset">) => [...timeMachineKeys.all, "forgotten", q] as const,
};

/** The filters the page offers, with their words. */
export const FORGOTTEN_FILTERS: { value: Extract<ForgottenFilter, "active" | "rediscovered" | "dismissed">; label: string; empty: string }[] = [
  { value: "active", label: "Suggested", empty: "Nothing fits your thresholds right now." },
  { value: "rediscovered", label: "Played again", empty: "None of the favorites Time Machine showed you were played again yet." },
  { value: "dismissed", label: "Dismissed", empty: "You haven’t dismissed any." },
];

/** "Played 80 times from March 2017 to February 2018 (its best 12 months)". */
export function peakText(evidence: Pick<ForgottenEvidence, "peak">): string | null {
  const peak = evidence.peak;
  if (!peak || !peak.plays) return null;
  return `Played ${timesText(peak.plays)} ${peak.start === peak.end ? "in" : "from"} ${monthSpan(peak.start, peak.end)}`;
}

/** "Last played 3 May 2019, about 5 years ago". */
export function lastPlayedText(evidence: Pick<ForgottenEvidence, "last_played_on" | "days_since">): string | null {
  if (!evidence.last_played_on) return null;
  const ago = agoText(evidence.days_since);
  return `Last played ${formatDay(evidence.last_played_on, "long")}${ago ? `, ${ago}` : ""}`;
}

/** "No plays in the last 180 days" / "2 plays in the last 180 days" (`recentDays` from your thresholds). */
export function recentText(evidence: Pick<ForgottenEvidence, "recent_plays">, recentDays?: number | null): string {
  const span = recentDays ? ` in the last ${recentDays.toLocaleString("en-US")} days` : " recently";
  return evidence.recent_plays > 0 ? `${playsText(evidence.recent_plays)}${span}` : `No plays${span}`;
}

/** Why it counts as a favorite beyond its plays: a dated favorite, your rating today, your playlists. */
export function boostTexts(evidence: Partial<Pick<ForgottenEvidence, "favorite_since" | "rating" | "rating_label" | "playlists">>): string[] {
  const out: string[] = [];
  if (evidence.favorite_since) out.push(`A favorite since ${formatDate(evidence.favorite_since)}`);
  if (evidence.rating) out.push(`${evidence.rating_label || "Your rating today"}: ${evidence.rating} of 5`);
  if (evidence.playlists) out.push(evidence.playlists === 1 ? "In 1 of your playlists" : `In ${evidence.playlists} of your playlists`);
  return out;
}

/** The evidence as an object (the API sends it on the item; older rows may have none). */
export function forgottenEvidence(item: TimeMachineItem): Partial<ForgottenEvidence> {
  return (item.evidence ?? {}) as Partial<ForgottenEvidence>;
}

/** One line under the row: then (the peak), when it was last played, and now (recent plays). */
export function forgottenLine(item: TimeMachineItem, recentDays?: number | null): string | null {
  const e = forgottenEvidence(item);
  const parts = [e.peak ? peakText(e as ForgottenEvidence) : null, e.last_played_on ? lastPlayedText(e as ForgottenEvidence) : null];
  if (typeof e.recent_plays === "number") parts.push(recentText(e as ForgottenEvidence, recentDays));
  const line = parts.filter(Boolean).join(" · ");
  return line || null;
}

/** The uncertainty message for a favorite (the API's words), or null when it's certain. */
export function uncertainText(item: ForgottenItem): string | null {
  if (!item.forgotten?.uncertain) return null;
  return item.forgotten.uncertain_message || "Your recent listening may not all be in Sonara.";
}

/** Short words for a favorite's state (rows outside the Suggested list). */
export function stateText(state: ForgottenState): string | null {
  if (state.state === "rediscovered" && state.rediscovered_at) return `Played again on ${formatDate(state.rediscovered_at)}`;
  if (state.state === "dismissed" && state.dismissed_at) return `Dismissed on ${formatDate(state.dismissed_at)}`;
  return null;
}

/** A row's display name (the track's, else the reference's). */
export function itemTitle(item: TimeMachineItem): string {
  return item.track?.title ?? item.reference?.title ?? "this recording";
}
