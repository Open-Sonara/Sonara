/**
 * Sonara Insights (Phase 43), W2: words for numbers about what somebody plays. They say what was counted and nothing about the
 * person: played less is "less often", never "disliked". Sentences the server sends are shown as they are.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatCount, formatDay, formatListening } from "@/lib/stats/stats";
import { formatValue } from "../chart";
import type { Span } from "../types";
import type { AlbumHeard, Figure, HeardState, Moment, TrackEventKind } from "./types";

/** For what isn't known; 0 is a number like the others. */
export const UNKNOWN = "Not known";

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${formatCount(n)} ${n === 1 ? one : many}`;
}

/** "Nena", "Nena and Falco", "Nena, Falco and Ideal". */
export function listed(names: readonly string[]): string {
  return names.length < 2 ? (names[0] ?? "") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** A name for the middle of a sentence. One written from right to left is kept apart, so it doesn't turn the words around it. */
export function inText(name: string): string {
  return /[\u0590-\u08FF\uFB1D-\uFEFC]/.test(name) ? `\u2068${name}\u2069` : name;
}

/** The days of an answer inside a sentence: "in the last 30 days", "this month", "in 2015", "from 1 May 2024 to 3 May 2024";
 *  "" for all time. */
export function inDays(span: Pick<Span, "kind" | "label">): string {
  const { kind, label } = span;
  if (kind === "lifetime") return "";
  if (/^(Today|Yesterday|This |Last (week|month|quarter|year)$)/.test(label)) return label[0].toLowerCase() + label.slice(1);
  if (label.startsWith("Last ")) return `in the l${label.slice(1)}`;
  if (kind === "day") return `on ${label}`;
  return label.includes(" to ") ? `from ${label}` : `in ${label}`;
}

/** How long ago, in the largest unit that says enough: "today", "8 days ago", "5 months ago", "2 years ago". */
export function agoText(days: number): string {
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 60) return `${days} days ago`;
  if (days < 730) return `${Math.floor(days / 30.44)} months ago`;
  return `${Math.floor(days / 365.25)} years ago`;
}

/** "Dec 10, 2026 (8 days ago)". */
export function momentText(moment: Pick<Moment, "day" | "days_ago">): string {
  return `${formatDay(moment.day)} (${agoText(moment.days_ago)})`;
}

/** Days from one to another, "Oct 1, 2025 to Dec 31, 2025"; one day alone. */
export function daysText(from: string, to: string | null): string {
  return !to || to === from ? formatDay(from) : `${formatDay(from)} to ${formatDay(to)}`;
}

export function playsAndTime(plays: number, ms: number): string {
  return `${plural(plays, "play")}, ${formatListening(ms)}`;
}

/** A value of a page as text; what isn't known says so. */
export function valueText(value: number | string | null | undefined, unit: string): string {
  if (value === null || value === undefined) return UNKNOWN;
  if (typeof value === "string") return unit === "date" ? formatDay(value.slice(0, 10)) : value;
  return formatValue(value, unit);
}

/** A part of something, as the pages write it: "37%". */
export const shareText = (percent: number | null | undefined): string => valueText(percent, "percent");

// --- albums -------------------------------------------------------------------------------------------------------------

export const HEARD: Record<HeardState, string> = {
  full: "Heard in full",
  partly: "Heard in part",
  unknown: "Perhaps heard in full",
  untouched: "Not played yet",
};

/** "8 of 12 tracks heard to the end", and what can't be told. */
export function heardText(album: Pick<AlbumHeard, "tracks" | "tracks_heard" | "tracks_not_known">): string {
  const heard = `${formatCount(album.tracks_heard)} of ${plural(album.tracks, "track")} heard to the end`;
  return album.tracks_not_known > 0 ? `${heard}; of ${formatCount(album.tracks_not_known)} more it isn’t known how the plays ended` : heard;
}

// --- a track's timeline ------------------------------------------------------------------------------------------------------

/** Which of a track's events are about playing it, and which are things the person did with it. */
export const DID: ReadonlySet<TrackEventKind> = new Set(["added", "liked", "unliked", "rated", "unrated", "playlist_added", "playlist_removed", "hidden", "unhidden"]);

// --- numbers -----------------------------------------------------------------------------------------------------------------

export function figureOf(figures: readonly Figure[], key: string): Figure | undefined {
  return figures.find((f) => f.key === key);
}

export function numberOf(value: number | string | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** "Known for 812 of 1,204 plays, recorded since Dec 18, 2026". */
export function coverageText({ known, total, of, since }: { known: number; total: number; of: string; since: string | null }): string {
  return `Known for ${formatCount(known)} of ${formatCount(total)} ${of}${since ? `, recorded since ${formatDay(since)}` : ""}`;
}
