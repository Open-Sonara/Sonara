import type { Enrichment, EnrichmentMethod, EnrichmentOverview, EnrichmentStatus, MbCandidate } from "@/lib/api/types";
import { formatDuration } from "@/lib/utils/format";

export const ENRICHMENT_STATUS: Record<EnrichmentStatus, { label: string; description: string; tone: "neutral" | "good" | "warn" | "bad" }> = {
  pending: { label: "Not looked up yet", description: "Sonara hasn’t asked MusicBrainz about this track yet. The background run gets to it automatically.", tone: "neutral" },
  matched: { label: "Matched", description: "MusicBrainz details are used for this track wherever they win the precedence order.", tone: "good" },
  review: { label: "Needs review", description: "MusicBrainz has likely matches, but none was certain enough to apply. Pick one below or reject them.", tone: "warn" },
  no_match: { label: "No match", description: "MusicBrainz had nothing close enough. Search with a different title or artist, or leave it.", tone: "neutral" },
  rejected: { label: "Rejected", description: "You rejected the MusicBrainz match, so this track isn’t looked up automatically any more. Look it up again or pick a recording to undo that.", tone: "neutral" },
  error: { label: "Lookup failed", description: "The last lookup didn’t complete. It is retried later.", tone: "bad" },
};

export const ENRICHMENT_METHODS: Record<EnrichmentMethod, string> = {
  recording_id: "MusicBrainz recording ID from your tags",
  isrc: "ISRC from your tags",
  search: "Search by title and artist",
  manual: "Chosen by you",
};

export function enrichmentStatusLabel(status: string): string {
  return ENRICHMENT_STATUS[status as EnrichmentStatus]?.label ?? status.replace(/_/g, " ");
}

/** One line under the status: how it was matched and how confidently. */
export function enrichmentSummary(e: Pick<Enrichment, "status" | "method" | "score">): string | null {
  if (e.status !== "matched" && e.status !== "review") return null;
  const method = e.method ? ENRICHMENT_METHODS[e.method] : null;
  const score = e.score !== null && e.score !== undefined ? `score ${e.score}` : null;
  return [method, score].filter(Boolean).join(" · ") || null;
}

/** "Random Access Memories · 2013-05-17 · GB · track 8 of disc 1 · Album" */
export function candidateDetails(c: Pick<MbCandidate, "album" | "date" | "country" | "track_number" | "disc_number" | "release_type" | "length_ms">): string {
  const position =
    c.track_number !== null && c.track_number !== undefined
      ? `track ${c.track_number}${c.disc_number && c.disc_number > 1 ? ` on disc ${c.disc_number}` : ""}`
      : null;
  return [c.album ?? "No release", c.date, c.country, position, c.release_type, c.length_ms ? formatDuration(c.length_ms / 1000) : null].filter(Boolean).join(" · ");
}

/** Review candidates first: the enrichment's own candidates sorted by score. */
export function sortCandidates<T extends Pick<MbCandidate, "score">>(candidates: T[]): T[] {
  return [...candidates].sort((a, b) => b.score - a.score);
}

/** Why "Look up now" failed: 503 means MusicBrainz is busy or unreachable. */
export function lookupErrorMessage(status: number | undefined, message: string | undefined): string {
  if (status === 503) return "MusicBrainz is busy or can’t be reached right now. Try again in a minute; the background run also retries on its own.";
  return message || "The lookup didn’t complete.";
}

/** "Next lookup in 3 days" style text for scheduled refreshes. */
export function nextLookupText(nextAttemptAt: string | null, now: Date = new Date()): string | null {
  if (!nextAttemptAt) return null;
  const at = Date.parse(nextAttemptAt);
  if (Number.isNaN(at)) return null;
  const diff = at - now.getTime();
  if (diff <= 0) return "Due for another lookup";
  const hours = diff / 3_600_000;
  if (hours < 1) return "Next lookup within the hour";
  if (hours < 48) return `Next lookup in ${Math.round(hours)} hour${Math.round(hours) === 1 ? "" : "s"}`;
  const days = Math.round(hours / 24);
  return `Next lookup in ${days} days`;
}

export type LastfmState = "not_configured" | "not_selected" | "enabled";

/** Last.fm needs an API key (Settings → Integrations → API keys, or the server's environment) and "lastfm" among the providers. */
export function lastfmState(o: Pick<EnrichmentOverview, "lastfm_enabled" | "lastfm_key_configured">): LastfmState {
  if (!o.lastfm_key_configured) return "not_configured";
  return o.lastfm_enabled ? "enabled" : "not_selected";
}

export const LASTFM_STATE_TEXT: Record<LastfmState, string> = {
  not_configured:
    "Needs a Last.fm API key (an administrator adds it in Settings → Integrations → API keys) and Last.fm ticked under Server settings → Library.",
  not_selected: "The API key is set, but Last.fm isn’t ticked among the enrichment sources in Server settings → Library.",
  enabled: "Track tags (or the artist’s) fill in moods and, for tracks without any, genres.",
};

export const LASTFM_KEY_MISSING = "Needs a Last.fm API key first: an administrator adds it in Settings → Integrations → API keys.";
