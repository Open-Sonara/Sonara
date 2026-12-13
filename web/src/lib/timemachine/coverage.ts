/**
 * Sonara Time Machine (Phase 41): plain words for coverage (how much of a period Sonara's listening history knows,
 * decisions §3) and for the timeline's bucket states. Missing data is said to be missing, never "you didn't listen";
 * imported totals without dates are never placed in a period. Warnings come with the API's own message.
 * Not desktop-synced; no `next/*` imports.
 */
import type { BucketState, CoverageState, TimeMachineWarning } from "./types";

/** Short labels for a period's coverage state (chips). */
export const COVERAGE_STATE_LABELS: Record<CoverageState, string> = {
  sufficient: "Covered",
  partial: "Partly covered",
  aggregate_only: "Imported totals only",
  none: "No listening history",
  excluded: "Left out",
};

/** One sentence per coverage state. */
export const COVERAGE_STATE_TEXT: Record<CoverageState, string> = {
  sufficient: "Sonara’s listening history covers this period.",
  partial: "Sonara’s listening history covers only part of this period, so plays may be missing.",
  aggregate_only: "Only imported play counts without dates reach this period. Sonara never spreads them over days, so none of them are counted here.",
  none: "Sonara has no listening history for this period. That doesn’t mean nothing was played.",
  excluded: "Your Time Machine exclusions or settings leave this period out.",
};

/** Short labels for a timeline bucket's state; "no data" and "silent" never read the same. */
export const BUCKET_STATE_LABELS: Record<BucketState, string> = {
  activity: "Plays recorded",
  silent: "No plays recorded",
  no_data: "No data",
  paused: "History paused",
  excluded: "Left out",
  aggregate_only: "Imported totals only",
};

const BUCKET_STATE_TEXT: Record<BucketState, string> = {
  activity: "Plays were recorded.",
  silent: "Sonara’s history covers this time, and no plays were recorded.",
  no_data: "No source of your listening history covers this time.",
  paused: "Listening history was paused.",
  excluded: "Left out by your Time Machine exclusions or settings.",
  aggregate_only: "Only imported play counts without dates reach this time.",
};

export function isCoverageState(value: unknown): value is CoverageState {
  return typeof value === "string" && value in COVERAGE_STATE_LABELS;
}

/** A bucket's state in a sentence; `silent` names the sources that covered it ("No plays recorded by Last.fm."). */
export function bucketStateText(state: BucketState, silentSources: readonly string[] = []): string {
  if (state === "silent" && silentSources.length > 0) return `No plays recorded by ${listText(silentSources)}.`;
  return BUCKET_STATE_TEXT[state] ?? state;
}

/** "120 of 365 days are covered by your listening history." Null when the numbers aren't known. */
export function coveredDaysText(covered: number | null | undefined, days: number | null | undefined): string | null {
  if (typeof covered !== "number" || typeof days !== "number" || days <= 0) return null;
  if (covered >= days) return days === 1 ? "Your listening history covers the whole day." : `Your listening history covers all ${days.toLocaleString("en-US")} days.`;
  return `${covered.toLocaleString("en-US")} of ${days.toLocaleString("en-US")} days are covered by your listening history.`;
}

/** Warnings from several places (a period's coverage, the answer itself), each code once, in order. */
export function mergeWarnings(...lists: (readonly TimeMachineWarning[] | null | undefined)[]): TimeMachineWarning[] {
  const seen = new Set<string>();
  const out: TimeMachineWarning[] = [];
  for (const list of lists) {
    for (const warning of list ?? []) {
      if (!warning || seen.has(warning.code)) continue;
      seen.add(warning.code);
      out.push(warning);
    }
  }
  return out;
}

/** "A", "A and B", "A, B and C". */
export function listText(names: readonly string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
