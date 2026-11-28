import type { RecognitionCandidate, RecognitionFilter, RecognitionJob, RecognitionService, RecognitionSummary } from "@/lib/api/types";
import { formatDuration, formatRelativeTime } from "@/lib/utils/format";

/** Why a track counts as unidentified, in plain words. */
export const RECOGNITION_REASON_LABELS: Record<string, string> = {
  untagged: "No tags",
  generic_title: "Placeholder title",
  unknown_artist: "No artist",
  requested: "Requested",
};

export function recognitionReasonLabel(reason: string): string {
  return RECOGNITION_REASON_LABELS[reason] ?? reason.replace(/_/g, " ");
}

export const RECOGNITION_STATUS_LABELS: Record<string, string> = {
  queued: "Queued",
  matched: "Confident match",
  review: "Low confidence",
  no_match: "Not found",
  failed: "Failed",
  applied: "Identified",
  rejected: "Rejected",
};

export function recognitionStatusLabel(status: string): string {
  return RECOGNITION_STATUS_LABELS[status] ?? status.replace(/_/g, " ");
}

export interface RecognitionTab {
  value: RecognitionFilter;
  label: string;
  /** Shown when the tab has no jobs. */
  empty: string;
}

/** The job list's tabs, in order; "Needs review" is the default. */
export const RECOGNITION_TABS: RecognitionTab[] = [
  { value: "needs_review", label: "Needs review", empty: "Nothing is waiting for you. Suggestions that weren’t certain enough to apply on their own appear here." },
  { value: "applied", label: "Identified", empty: "No tracks have been identified yet." },
  { value: "no_match", label: "Not found", empty: "Every track that was looked up got at least one suggestion." },
  { value: "failed", label: "Failed", empty: "No lookups have failed." },
  { value: "rejected", label: "Rejected", empty: "You haven’t turned down any suggestions." },
  { value: "queued", label: "Queued", empty: "Nothing is waiting to be recognized." },
];

export function parseRecognitionTab(value: string | null): RecognitionFilter {
  return RECOGNITION_TABS.find((t) => t.value === value)?.value ?? "needs_review";
}

/** How many jobs a tab holds, from the summary. */
export function tabCount(summary: Pick<RecognitionSummary, "jobs" | "needs_review"> | undefined, tab: RecognitionFilter): number | undefined {
  if (!summary) return undefined;
  if (tab === "needs_review") return summary.needs_review;
  return summary.jobs[tab] ?? 0;
}

/** 0.934 → "93%". */
export function scorePercent(score: number | null | undefined): string {
  if (score === null || score === undefined || !Number.isFinite(score)) return "—";
  return `${Math.round(Math.min(1, Math.max(0, score)) * 100)}%`;
}

const SERVICE_NAMES: Record<string, string> = { acoustid: "AcoustID", audd: "AudD", acrcloud: "ACRCloud" };

/** A recognition service's name: "AudD", "ACRCloud", "Module: shazam-bridge". */
export function recognitionServiceName(provider: string): string {
  if (SERVICE_NAMES[provider]) return SERVICE_NAMES[provider];
  if (provider.startsWith("module:")) return `Module: ${provider.slice("module:".length)}`;
  return provider;
}

/** Where a candidate came from: "Your library", "Fingerprint database", "AcoustID", "AudD", "ACRCloud", "Module: …". */
export function candidateSources(candidate: Pick<RecognitionCandidate, "provider" | "providers" | "track_id">): string[] {
  const providers = candidate.providers.length > 0 ? candidate.providers : [candidate.provider];
  const labels = providers.map((p) => {
    if (p === "local") return candidate.track_id ? "Your library" : "Fingerprint database";
    return recognitionServiceName(p);
  });
  return [...new Set(labels)];
}

/** "Open on AudD" for a candidate with an https link to the service's page, or null. */
export function candidateLinkLabel(candidate: Pick<RecognitionCandidate, "provider" | "providers" | "link">): string | null {
  if (!candidate.link || !candidate.link.startsWith("https://")) return null;
  const service = [candidate.provider, ...candidate.providers].find((p) => p === "audd" || p === "acrcloud") ?? "audd";
  return `Open on ${recognitionServiceName(service)}`;
}

/** The environment variables each paid service needs. */
export const SERVICE_KEYS: Record<string, string[]> = {
  audd: ["SONARA_AUDD_API_TOKEN"],
  acrcloud: ["SONARA_ACRCLOUD_HOST", "SONARA_ACRCLOUD_ACCESS_KEY", "SONARA_ACRCLOUD_ACCESS_SECRET"],
};

export interface ServiceState {
  tone: "good" | "neutral" | "warning";
  text: string;
}

/** "Not set up: SONARA_AUDD_API_TOKEN", "On", or "Off in settings". */
export function paidServiceState(service: Pick<RecognitionService, "id" | "configured" | "enabled">): ServiceState {
  if (!service.configured) {
    const keys = SERVICE_KEYS[service.id];
    return { tone: "neutral", text: keys ? `Not set up: ${keys.join(", ")}` : "Not set up" };
  }
  return service.enabled ? { tone: "good", text: "On" } : { tone: "warning", text: "Off in settings" };
}

/** "3 of 100 paid requests used today"; a limit of 0 means paid lookups are off. */
export function paidUsageText(used: number, limit: number): string {
  if (limit <= 0) return `Paid requests are off (daily limit 0)${used > 0 ? `; ${used.toLocaleString("en-US")} used today` : ""}.`;
  return `${used.toLocaleString("en-US")} of ${limit.toLocaleString("en-US")} paid requests used today`;
}

/** "identical file" for checksum matches; fingerprint matches need no note. */
export function candidateMethodLabel(candidate: Pick<RecognitionCandidate, "method">): string | null {
  return candidate.method === "checksum" ? "identical file" : null;
}

/** "Artist · Album · 3:41" from whatever the candidate knows. */
export function candidateDetails(candidate: Pick<RecognitionCandidate, "artist" | "album" | "duration_s">): string {
  return [candidate.artist, candidate.album, candidate.duration_s ? formatDuration(candidate.duration_s) : null].filter(Boolean).join(" · ");
}

/** Candidates best first (the server already sorts them; this keeps the order stable whatever arrives). */
export function sortedCandidates(candidates: RecognitionCandidate[]): RecognitionCandidate[] {
  return [...candidates].sort((a, b) => b.score - a.score);
}

/** A job can be applied while it has a suggestion and hasn't been decided. */
export function canDecide(job: Pick<RecognitionJob, "status" | "candidates">): boolean {
  return (job.status === "matched" || job.status === "review") && job.candidates.length > 0;
}

/** "2 attempts · next try in 3 days", or null when there's nothing to say. */
export function attemptText(job: Pick<RecognitionJob, "attempts" | "next_attempt_at" | "status">, now: Date = new Date()): string | null {
  const parts: string[] = [];
  if (job.attempts > 0) parts.push(`${job.attempts} attempt${job.attempts === 1 ? "" : "s"}`);
  if (job.next_attempt_at && job.status !== "applied" && job.status !== "rejected") {
    const when = new Date(job.next_attempt_at);
    parts.push(when.getTime() <= now.getTime() ? "next try at the next run" : `next try ${formatRelativeTime(job.next_attempt_at, now)}`);
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

export function queueResultText(queued: number): string {
  if (queued === 0) return "Nothing to recognize: there are no unidentified tracks, and nothing failed or went unfound earlier.";
  return `Queued ${queued.toLocaleString()} track${queued === 1 ? "" : "s"}. Recognition runs in the background; results appear here.`;
}

/** Titles of skipped jobs that are on screen, for the approval message (“Track A, Track B and 3 more”). */
export function skippedTitles(skippedIds: string[], jobs: Pick<RecognitionJob, "id" | "track">[], max = 3): string | null {
  const titles = skippedIds.map((id) => jobs.find((j) => j.id === id)?.track?.title).filter((t): t is string => Boolean(t));
  if (titles.length === 0) return null;
  const shown = titles.slice(0, max).map((t) => `“${t}”`);
  const more = titles.length - shown.length;
  return more > 0 ? `${shown.join(", ")} and ${more} more` : shown.length > 1 ? `${shown.slice(0, -1).join(", ")} and ${shown[shown.length - 1]}` : shown[0];
}

export function approveResultText(result: { applied: number; skipped: number }): string {
  const applied = `Applied the best match to ${result.applied.toLocaleString()} track${result.applied === 1 ? "" : "s"}`;
  if (result.skipped === 0) return `${applied}.`;
  return `${applied}; ${result.skipped.toLocaleString()} skipped (already decided or nothing to apply).`;
}

export interface RecognitionNotice {
  id: "problem" | "fpcalc" | "acoustid" | "disabled";
  tone: "error" | "warning" | "info";
  title: string;
  body: string;
}

/** Honest notices about what recognition can and can't do on this server right now. */
export function recognitionNotices(summary: RecognitionSummary): RecognitionNotice[] {
  const notices: RecognitionNotice[] = [];
  if (summary.enabled === false) {
    notices.push({
      id: "disabled",
      tone: "warning",
      title: "Recognition is turned off",
      body: "Nothing is recognized in the background, and queued tracks wait until it’s turned back on in Settings → Recognition.",
    });
  }
  if (!summary.fpcalc_available) {
    notices.push({
      id: "fpcalc",
      tone: "error",
      title: "Recognition can’t run on this server",
      body: "Chromaprint’s fpcalc isn’t installed, so audio can’t be fingerprinted. Tracks fingerprinted earlier can still be matched; others fail until fpcalc is on the worker’s PATH (the Docker image includes it).",
    });
  }
  if (summary.problem) {
    notices.push({ id: "problem", tone: "error", title: "The last lookup ran into a problem", body: summary.problem });
  }
  if (!summary.acoustid_configured) {
    const paid = (summary.services ?? []).filter((s) => s.enabled).map((s) => s.name);
    notices.push({
      id: "acoustid",
      tone: "info",
      title: paid.length > 0 ? "AcoustID isn’t set up" : "Only your own fingerprint database is used",
      body: `Sonara compares unidentified tracks with the music it already knows${paid.length > 0 ? `, then asks ${paid.join(" and ")}` : ""}. To also look them up on AcoustID, set SONARA_ACOUSTID_API_KEY to your own application key: it’s free for non-commercial use and never required. Only fingerprints are sent, never audio.`,
    });
  }
  return notices;
}
