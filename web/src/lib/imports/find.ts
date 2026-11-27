import type { ImportEntry, ImportFindProgress, PlaylistImport } from "@/lib/api/types";
import { formatDuration } from "@/lib/utils/format";
import { DEFAULT_THRESHOLDS, type MatchThresholds } from "./match-explain";

/** A find run is in progress (the import is busy and the run hasn't finished). */
export function isFindRunning(item: Pick<PlaylistImport, "state" | "find">): boolean {
  return Boolean(item.find && !item.find.finished && (item.state === "queued" || item.state === "matching"));
}

export function findProgressLabel(find: ImportFindProgress): string {
  const found = find.found > 0 ? ` · ${find.found.toLocaleString()} found` : "";
  const queued = find.download && find.queued > 0 ? ` · ${find.queued.toLocaleString()} queued for download` : "";
  return `Searching YouTube… ${find.done.toLocaleString()} of ${find.total.toLocaleString()} checked${found}${queued}`;
}

/** Summary after a run: "Found likely matches for 4 of 10. 3 downloads queued." */
export function findSummary(find: ImportFindProgress): string {
  const parts = [`Found likely matches for ${find.found.toLocaleString()} of ${find.total.toLocaleString()} track${find.total === 1 ? "" : "s"}.`];
  if (find.download) {
    parts.push(find.queued > 0 ? `${find.queued.toLocaleString()} download${find.queued === 1 ? "" : "s"} queued.` : "Nothing was confident enough to download automatically.");
  }
  return parts.join(" ");
}

export type CandidateVerdict = "confident" | "possible" | "none";

/** Confident ≥ auto threshold (downloaded automatically when asked); possible ≥ review threshold. */
export function candidateVerdict(score: number | null | undefined, thresholds: MatchThresholds = DEFAULT_THRESHOLDS): CandidateVerdict {
  if (score === null || score === undefined) return "none";
  if (score >= thresholds.auto) return "confident";
  if (score >= thresholds.review) return "possible";
  return "none";
}

export const VERDICT_LABELS: Record<CandidateVerdict, string> = {
  confident: "Confident match",
  possible: "Possible match: check before downloading",
  none: "No confident match — review candidates",
};

/** "3:41 (imported 3:40)", "3:41", or null when nothing is known. */
export function durationComparison(candidateSeconds: number | null | undefined, importedMs: number | null | undefined): string | null {
  const candidate = candidateSeconds ? formatDuration(candidateSeconds) : null;
  const imported = importedMs ? formatDuration(importedMs / 1000) : null;
  if (candidate && imported) return `${candidate} (imported ${imported})`;
  return candidate ?? (imported ? `imported ${imported}` : null);
}

/** Entries a find run can target: not linked to a library track yet. */
export function isFindable(entry: Pick<ImportEntry, "status">): boolean {
  return entry.status === "unmatched" || entry.status === "review";
}

/** What to show in an entry's YouTube section once a search has run. */
export function youtubeState(entry: Pick<ImportEntry, "status" | "found_candidates">, searched: boolean): "results" | "none" | "hidden" {
  if (!isFindable(entry)) return "hidden";
  if (entry.found_candidates && entry.found_candidates.length > 0) return "results";
  return searched ? "none" : "hidden";
}
