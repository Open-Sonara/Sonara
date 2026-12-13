/**
 * Sonara Migration (Phase 38), MH: imported listening history on the client. The preference for what imported
 * history counts for (`GET`/`PUT /me/history/imported`), the history and play-count options a plan keeps
 * (`plan.categories.history.options`), and the plain sentences that say what a period's statistics or Rewind are made
 * of (the `coverage` the statistics overview, Wrapped and Rewind reports carry). Not desktop-synced; no `next/*`
 * imports.
 */
import { api } from "@/lib/api/client";
import type { HistoryItem, StatsCoverage, UUID } from "@/lib/api/types";
import { migrationKeys } from "./api";

export interface ImportedHistoryPreferences {
  /** Imported plays count in Statistics and Wrapped. */
  statistics: boolean;
  /** Imported plays count in Rewind (stored reports change only when regenerated). */
  rewind: boolean;
  /** Imported plays count for recommendations, discovery, Watch relevance and Sonara Flow's listening facts. */
  recommendations: boolean;
  /** Imported plays show in Time Machine (Phase 41): periods, memories, soundtracks and coverage. */
  timemachine: boolean;
  /** Sources whose imported history counts for none of them. */
  excluded_source_ids: UUID[];
}

export interface ImportedHistorySource {
  id: UUID;
  /** Null when the source was removed. */
  name: string | null;
  adapter: string | null;
  /** Imported plays from this source. */
  events: number;
  /** Tracks with imported play counts (totals without dates) from this source. */
  play_counts: number;
  excluded: boolean;
}

export interface ImportedHistoryOverview {
  preferences: ImportedHistoryPreferences;
  sources: ImportedHistorySource[];
  /** Imported plays whose source was deleted: still imported history. */
  events_without_source: number;
}

export const importedHistoryKeys = {
  overview: [...migrationKeys.all, "history", "imported"] as const,
};

export const importedHistoryApi = {
  get: () => api.get<ImportedHistoryOverview>("/me/history/imported"),
  /** Fields left out keep their value. */
  save: (changes: Partial<ImportedHistoryPreferences>) => api.put<ImportedHistoryOverview>("/me/history/imported", changes),
};

/** The longest duplicate tolerance a plan can choose, in seconds (the server's default is 60). */
export const MAX_DEDUPE_SECONDS = 3600;
export const MAX_ALREADY_CONTAINS = 20;

export type AmbiguousChoice = "separate" | "review";

/** `plan.categories.history.options`, as the server reads them (anything else falls back to its default). */
export interface HistoryPlanOptions {
  /** Unset: the server's setting (`migration.history_dedupe_seconds`). */
  dedupe_seconds?: number;
  ambiguous: AmbiguousChoice;
  already_contains: UUID[];
  review_unmatched: boolean;
}

/** The options of a plan's history category, read the way the server reads them. */
export function readHistoryOptions(raw: Record<string, unknown> | null | undefined): HistoryPlanOptions {
  const value = raw ?? {};
  const seconds = value.dedupe_seconds;
  const contains = Array.isArray(value.already_contains) ? value.already_contains.filter((v): v is string => typeof v === "string") : [];
  return {
    ...(typeof seconds === "number" && Number.isInteger(seconds) && seconds >= 0 && seconds <= MAX_DEDUPE_SECONDS ? { dedupe_seconds: seconds } : {}),
    ambiguous: value.ambiguous === "review" ? "review" : "separate",
    already_contains: [...new Set(contains)].slice(0, MAX_ALREADY_CONTAINS),
    review_unmatched: value.review_unmatched === true,
  };
}

/** The options object to save (keys the person didn't set are left out, so the server's defaults apply). */
export function writeHistoryOptions(options: HistoryPlanOptions, previous: Record<string, unknown> = {}): Record<string, unknown> {
  const out: Record<string, unknown> = { ...previous, ambiguous: options.ambiguous, already_contains: options.already_contains, review_unmatched: options.review_unmatched };
  if (options.dedupe_seconds === undefined) delete out.dedupe_seconds;
  else out.dedupe_seconds = options.dedupe_seconds;
  return out;
}

/** An error for a duplicate tolerance being typed, or null when it's valid (empty means the server's setting). */
export function dedupeSecondsError(value: number | null): string | null {
  if (value === null || Number.isNaN(value)) return null;
  if (!Number.isInteger(value) || value < 0 || value > MAX_DEDUPE_SECONDS) return `Enter 0 to ${MAX_DEDUPE_SECONDS.toLocaleString("en-US")} seconds.`;
  return null;
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

function minutes(ms: number): string {
  const total = Math.round(ms / 60_000);
  if (total < 60) return plural(total, "minute");
  const hours = Math.round(total / 6) / 10;
  return `${hours.toLocaleString("en-US")} hours`;
}

/**
 * What a period's numbers are made of, as sentences (empty when they hold native plays only and nothing is
 * missing). Shown under the statistics overview and on Rewind reports.
 */
export function coverageNotes(coverage: StatsCoverage | null | undefined): string[] {
  if (!coverage) return [];
  const notes: string[] = [];
  if (coverage.imported_events > 0) {
    notes.push(`Includes ${plural(coverage.imported_events, "imported play")} from other services.`);
  }
  if (coverage.excluded_events > 0 || (coverage.notes.includes("imported_excluded") && !coverage.imported_included)) {
    notes.push(
      coverage.imported_included
        ? `${plural(coverage.excluded_events, "imported play")} from sources you left out ${coverage.excluded_events === 1 ? "isn’t" : "aren’t"} counted.`
        : "Imported listening history isn’t counted here (your choice in Privacy settings).",
    );
  }
  if (coverage.unknown_duration_plays > 0) {
    const estimate = coverage.estimated_listening_ms !== null ? ` With the tracks’ full lengths it would be about ${minutes(coverage.estimated_listening_ms)}.` : "";
    const one = coverage.unknown_duration_plays === 1;
    notes.push(`${plural(coverage.unknown_duration_plays, "play")} imported without a duration ${one ? "counts as a play but adds" : "count as plays but add"} no listening time.${estimate}`);
  }
  if (coverage.day_precision_events > 0) {
    notes.push(`${plural(coverage.day_precision_events, "play")} ${coverage.day_precision_events === 1 ? "is" : "are"} known only to the day, so ${coverage.day_precision_events === 1 ? "it’s" : "they’re"} left out of the hours of the day.`);
  }
  if (coverage.unmatched_events > 0) {
    notes.push(`${plural(coverage.unmatched_events, "imported play")} of recordings not in your library ${coverage.unmatched_events === 1 ? "counts" : "count"} in the totals but not in the top lists.`);
  }
  const counts = coverage.imported_aggregates;
  if (counts && counts.plays > 0 && counts.counted) {
    notes.push(`${plural(counts.plays, "imported play count")} without dates ${counts.plays === 1 ? "isn’t" : "aren’t"} in any period’s numbers; ${counts.plays === 1 ? "it’s" : "they’re"} in the tracks’ total play counts.`);
  }
  if (coverage.notes.includes("starts_mid_period") && coverage.history_starts_at) {
    notes.push("Your listening history starts partway through this period.");
  }
  return notes;
}

/** Where an imported play came from and what its source couldn't say (the label on Recently played). */
export function importedTitle(item: Pick<HistoryItem, "imported_from" | "time_precision" | "duration_known">): string {
  const parts = [item.imported_from ? `Imported from ${item.imported_from}` : "Imported from another service"];
  if (item.time_precision === "minute") parts.push("time known to the minute");
  if (item.time_precision === "day") parts.push("known only to the day");
  if (item.duration_known === false) parts.push("how long it played isn’t known");
  return parts.join("; ");
}
