/**
 * Sonara Insights (Phase 43): how the pages about the library and the server say things: amounts, what a number rests on,
 * what can be done about a failed download, when a disk is full. Labels of codes come from the server's answers.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatCount, formatDay } from "@/lib/stats/stats";
import { formatBytes } from "@/lib/utils/format";
import { formatValue } from "../chart";
import type { Coverage } from "../types";
import type { LibraryFigure, StorageLimit, StorageRoom } from "./types";

/** Said for what isn't known; 0 is a number like the others. */
export const UNKNOWN = "Not known";

export const plural = (n: number, one: string, many = `${one}s`) => `${formatCount(n)} ${n === 1 ? one : many}`;

/** A value in full, "Not known" for null. */
export function writeValue(value: number | null | undefined, unit: string): string {
  return value === null || value === undefined ? UNKNOWN : formatValue(value, unit, { noun: false });
}

/** "35 %" of a whole; null when there is nothing to take a share of. */
export function shareOf(part: number | null | undefined, whole: number | null | undefined): string | null {
  if (part === null || part === undefined || !whole) return null;
  const percent = (100 * part) / whole;
  if (percent > 0 && percent < 0.1) return "under 0.1%";
  if (percent < 100 && percent > 99.9) return "over 99.9%";
  return formatValue(percent, "percent");
}

/** How much is known, in the unit it is about: "Known for 12 GB of 31 GB". */
export function coverageText(coverage: Coverage): string {
  const write = (n: number) => (coverage.of === "bytes" ? formatBytes(n) : formatCount(n));
  const since = coverage.since ? `, recorded since ${formatDay(coverage.since)}` : "";
  return `Known for ${write(coverage.known)} of ${write(coverage.total)}${coverage.of === "bytes" ? "" : ` ${coverage.of}`}${since}`;
}

/** Nothing is known about any of it: then 0 only means that nobody looked. */
export function figureValue(figure: LibraryFigure): number | null {
  const { value, coverage } = figure;
  return value === 0 && coverage && coverage.known === 0 && coverage.total > 0 ? null : value;
}

/** What being known means where "Known for …" would be wrong: the number is there, but it misses something. */
const COVERAGE_WORDS: Readonly<Record<string, (known: string, total: string) => string>> = {
  different_recordings: (known, total) => `${known} of ${total} tracks have a fingerprint; copies of the others aren’t known`,
  works: (known, total) => `${known} of ${total} tracks are linked to their song`,
  incomplete_albums: (known, total) => `Looked at ${known} of ${total} albums`,
};

/**
 * What a figure of the library rests on, in one quiet line ("35% of 4,017 · Known for 12 of 4,017 tracks"). `about`: it was
 * rounded, so it already is a share.
 */
export function figureNote(figure: LibraryFigure, about = false): string | undefined {
  const parts: string[] = [];
  const value = figureValue(figure);
  const { of, coverage } = figure;
  if (value !== null && of) {
    const whole = writeValue(of, figure.unit);
    if (about || value === 0) parts.push(`Of ${whole}`);
    else parts.push(`${shareOf(value, of)} of ${whole}`);
  }
  if (coverage && coverage.known < coverage.total) {
    const words = COVERAGE_WORDS[figure.key];
    parts.push(words ? words(formatCount(coverage.known), formatCount(coverage.total)) : coverageText(coverage));
  }
  if (figure.note) parts.push(figure.note.replace(/\.$/, ""));
  const text = parts.join(" · ");
  return text ? text[0].toUpperCase() + text.slice(1) : undefined;
}

/**
 * A figure that was rounded, so that it tells nothing about one person. What was rounded to steps of 5 % is written as that
 * share: the number made from it would look more exact than it is.
 */
export function aboutText(figure: LibraryFigure): string {
  const value = figureValue(figure);
  if (value === null || figure.basis !== "estimated") return writeValue(value, figure.unit);
  if (figure.of) {
    const percent = Math.round((100 * value) / figure.of);
    return percent === 0 ? "Hardly any" : percent === 100 ? "Nearly all" : `About ${percent}%`;
  }
  return `About ${figure.unit === "bytes" ? formatBytes(value) : writeValue(value, figure.unit)}`;
}

/** "on Oct 9, 2026", "from Oct 9, 2026 to Nov 2, 2026", of two moments. */
export function daysText(first: string, last: string): string {
  const [a, b] = [formatDay(first.slice(0, 10)), formatDay(last.slice(0, 10))];
  return a === b ? `on ${a}` : `from ${a} to ${b}`;
}

// --- storage ---------------------------------------------------------------------------------------------------------------

/** When it is full, or why nobody can say. */
export function roomText(room: StorageRoom): string {
  if (room.note === "full") return "It’s full.";
  if (room.full_on) return `At this pace it’s full around ${formatDay(room.full_on)}.`;
  if (room.note === "far") return "At this pace it isn’t full within five years.";
  if (room.note === "not_growing") return "What Sonara stores here isn’t growing.";
  return `No date yet: that takes sizes of at least 14 days, and there ${room.measured_days === 1 ? "is" : "are"} ${plural(room.measured_days, "day")}.`;
}

/** What the pace rests on. */
export function roomBasis(room: StorageRoom): string | null {
  if (room.growth_per_day === null || !room.measured_since) return null;
  const pace = room.growth_per_day === 0 ? "No change" : `${room.growth_per_day > 0 ? "" : "−"}${formatBytes(Math.abs(room.growth_per_day))} a day`;
  return `${pace}, from ${plural(room.measured_days, "day")} of sizes since ${formatDay(room.measured_since)}`;
}

export function roomName(room: StorageRoom): string {
  if (room.kind === "location") return room.names[0] ?? "Storage location";
  return "Disk of this server";
}

// --- costs -------------------------------------------------------------------------------------------------------------------

const LIMIT_LABELS: Record<string, string> = {
  budget: "Monthly budget",
  copies: "Space for copies",
  background_requests: "Background requests",
  monthly_cost: "Cost warning",
  daily_downloads: "Downloads a day",
  transfer: "Transfer alert",
  requests: "Request alert",
  cache_hit_rate: "Cache hit rate, at least",
};

export function limitLabel(limit: Pick<StorageLimit, "kind" | "scope" | "name">): string {
  const label = LIMIT_LABELS[limit.kind] ?? limit.kind.replaceAll("_", " ");
  if (limit.scope === "person") return `${label}, for each person`;
  return limit.name ? `${label}: ${limit.name}` : label;
}

/** Where a limit is set. */
export function limitHref(limit: Pick<StorageLimit, "kind" | "scope" | "scope_id">): string {
  // Warnings of one location are part of the location; everything else is in the budget form.
  if (limit.scope === "location" && limit.scope_id && (limit.kind === "monthly_cost" || limit.kind === "daily_downloads")) return `/settings/storage/locations/${encodeURIComponent(limit.scope_id)}`;
  return "/settings/storage/usage";
}

export function writeLimit(value: number, limit: Pick<StorageLimit, "unit" | "currency">): string {
  return formatValue(value, limit.unit === "money" ? `money:${limit.currency ?? ""}` : limit.unit, { noun: false });
}

// --- downloads ----------------------------------------------------------------------------------------------------------------

/** What somebody can do about downloads that failed, by the code of the reason. */
export const FAILURE_ADVICE: Record<string, string> = {
  transient: "The connection or the source had a problem. Trying again later usually works.",
  unavailable: "The source doesn’t offer it, or no longer, or not where this server is. Another source may have it.",
  policy: "The server’s rules for downloads don’t allow it. An administrator can change them.",
  invalid: "What arrived wasn’t a file Sonara can use. Another source may have a better one.",
  disk_full: "There wasn’t enough room on the server. It needs free space, or another folder for downloads.",
  internal: "Something went wrong in Sonara. The server’s log says more.",
  cancelled: "Somebody stopped it.",
};
