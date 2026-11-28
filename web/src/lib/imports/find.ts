import type { ImportEntry, ImportFindProgress, MatchFactors, PlaylistImport } from "@/lib/api/types";
import { formatDuration } from "@/lib/utils/format";
import { DEFAULT_THRESHOLDS, explainFactors, type MatchThresholds } from "./match-explain";

/** A find run is in progress (the import is busy and the run hasn't finished). */
export function isFindRunning(item: Pick<PlaylistImport, "state" | "find">): boolean {
  return Boolean(item.find && !item.find.finished && (item.state === "queued" || item.state === "matching"));
}

export function findProgressLabel(find: ImportFindProgress, ownSource = false): string {
  const found = find.found > 0 ? ` · ${find.found.toLocaleString()} found` : "";
  const queued = find.download && find.queued > 0 ? ` · ${find.queued.toLocaleString()} queued for download` : "";
  return `${ownSource ? "Finding sources…" : "Searching YouTube…"} ${find.done.toLocaleString()} of ${find.total.toLocaleString()} checked${found}${queued}`;
}

/** Imports whose entries carry their own file (Jamendo, the Internet Archive, SoundCloud, feeds): finding lists it instead of searching YouTube. */
export const OWN_SOURCE_TYPES: ReadonlySet<string> = new Set(["jamendo", "internet_archive", "soundcloud", "feed"]);

export function hasOwnSources(sourceType: string): boolean {
  return OWN_SOURCE_TYPES.has(sourceType);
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

/** "3:41 (imported 3:40)", "3:41", or null when nothing is known. `sourceLabel` names where the reference length came from. */
export function durationComparison(
  candidateSeconds: number | null | undefined,
  importedMs: number | null | undefined,
  sourceLabel = "imported",
): string | null {
  const candidate = candidateSeconds ? formatDuration(candidateSeconds) : null;
  const imported = importedMs ? formatDuration(importedMs / 1000) : null;
  if (candidate && imported) return `${candidate} (${sourceLabel} ${imported})`;
  return candidate ?? (imported ? `${sourceLabel} ${imported}` : null);
}

/** "Channel · 3:41 (imported 3:40)" for a YouTube candidate. */
export function candidateMeta(
  candidate: { channel: string | null; artist: string | null; duration_s: number | null },
  importedMs: number | null | undefined,
  sourceLabel = "imported",
): string {
  return [candidate.channel ?? candidate.artist, durationComparison(candidate.duration_s, importedMs, sourceLabel)].filter(Boolean).join(" · ") || "No details";
}

/** Short per-candidate verdicts (the list-level wording is VERDICT_LABELS). */
export const CANDIDATE_VERDICT_LABELS: Record<CandidateVerdict, string> = {
  confident: "Strong match",
  possible: "Possible match",
  none: "Weak match",
};

const COMPARED = new Set(["title", "artist", "album", "duration"]);

/** One plain-language line, e.g. "Title exact match · Artist 82% similar · Duration 4 s longer". */
export function candidateExplanation(factors: MatchFactors | null | undefined, context: { hasAlbum: boolean; hasDuration: boolean }): string {
  return explainFactors(factors ?? {}, context)
    .filter((e) => e.tone !== "neutral")
    .slice(0, 4)
    .map((e) => (COMPARED.has(e.id) ? `${e.label} ${e.detail.toLowerCase()}` : e.label))
    .join(" · ");
}

/**
 * Entries imported from Jamendo, the Internet Archive or a feed aren't searched for: their own source is the
 * candidate (`factors.own_source`, `channel` = the service).
 */
export function isOwnSource(candidate: { factors?: MatchFactors | null } | null | undefined): boolean {
  return candidate?.factors?.own_source === true;
}

/** "From Jamendo", "From the Internet Archive", "From the feed". */
export function ownSourceLabel(candidate: { channel: string | null }): string {
  const channel = candidate.channel?.trim();
  if (!channel) return "From its own source";
  if (/^(rss and podcast )?feeds?$/i.test(channel)) return "From the feed";
  if (/^internet archive$/i.test(channel)) return "From the Internet Archive";
  return `From ${channel}`;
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
