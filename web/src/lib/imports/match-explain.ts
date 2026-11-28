import type { ImportDecision, ImportEntryStatus, ImportState, MatchFactors } from "@/lib/api/types";

export type Tone = "good" | "warn" | "bad" | "neutral";

export interface FactorExplanation {
  id: string;
  label: string;
  detail: string;
  tone: Tone;
}

const VERSION_WORDING: Record<string, string> = {
  live: "live vs. studio recording",
  remix: "remix vs. original",
  acoustic: "acoustic vs. original",
  instrumental: "instrumental vs. vocal",
  karaoke: "karaoke vs. original",
  demo: "demo vs. final recording",
  sped_up: "sped up vs. original speed",
  "sped up": "sped up vs. original speed",
  slowed: "slowed vs. original speed",
  cover: "cover vs. original artist",
  extended: "extended vs. standard length",
};

const EDITION_WORDING: Record<string, string> = {
  remaster: "remastered vs. original edition",
  remastered: "remastered vs. original edition",
  radio_edit: "radio edit vs. album version",
  "radio edit": "radio edit vs. album version",
  clean: "clean vs. explicit",
  explicit: "explicit vs. clean",
};

const IDENTIFIER_KEYS: Record<string, string> = {
  isrc: "ISRC",
  identifier: "identifier",
  musicbrainz: "MusicBrainz recording ID",
  musicbrainz_id: "MusicBrainz recording ID",
  recording_id: "MusicBrainz recording ID",
  mbid: "MusicBrainz recording ID",
};

function similarityTone(value: number): Tone {
  if (value >= 0.95) return "good";
  if (value >= 0.75) return "warn";
  return "bad";
}

function similarityDetail(value: number): string {
  if (value >= 0.999) return "Exact match";
  return `${Math.round(value * 100)}% similar`;
}

function words(tags: unknown, wording: Record<string, string>): string[] {
  const list = Array.isArray(tags) ? tags : typeof tags === "string" ? [tags] : [];
  return list.map((t) => wording[String(t).toLowerCase()] ?? `${String(t).replace(/_/g, " ")} vs. the other version`);
}

/**
 * Turns the matcher's `factors` into plain-language evidence for the score
 * popover. `context` says whether the imported row had an album/duration, so
 * neutral fill-in values aren't presented as real comparisons.
 */
export function explainFactors(factors: MatchFactors, context: { hasAlbum: boolean; hasDuration: boolean }): FactorExplanation[] {
  const out: FactorExplanation[] = [];

  // Documented form: identifier = "isrc" | "musicbrainz" | "file_path"; older boolean keys are accepted too.
  const identifier = typeof factors.identifier === "string" ? factors.identifier.toLowerCase() : null;
  if (identifier === "file_path") {
    out.push({ id: "identifier", label: "Linked by file path", detail: "The playlist file points directly at this file in your library.", tone: "good" });
  } else if (identifier) {
    const which = identifier === "isrc" ? "ISRC" : identifier === "musicbrainz" ? "MusicBrainz recording ID" : identifier.toUpperCase();
    out.push({ id: "identifier", label: "Identifier match", detail: `Both share the same ${which}.`, tone: "good" });
  } else {
    for (const [key, name] of Object.entries(IDENTIFIER_KEYS)) {
      const value = factors[key];
      if (key !== "identifier" && (value === true || (typeof value === "number" && value >= 1))) {
        out.push({ id: "identifier", label: "Identifier match", detail: `Both share the same ${name}.`, tone: "good" });
        break;
      }
    }
  }

  if (typeof factors.title === "number") {
    out.push({ id: "title", label: "Title", detail: similarityDetail(factors.title), tone: similarityTone(factors.title) });
  }
  if (factors.fuzzy_title) {
    out.push({ id: "fuzzy_title", label: "Spelling differs", detail: "The titles are close but not identical, so it needs your confirmation.", tone: "warn" });
  }
  if (typeof factors.artist === "number") {
    out.push({ id: "artist", label: "Artist", detail: similarityDetail(factors.artist), tone: similarityTone(factors.artist) });
  }
  if (typeof factors.album === "number") {
    out.push(
      context.hasAlbum
        ? { id: "album", label: "Album", detail: similarityDetail(factors.album), tone: similarityTone(factors.album) }
        : { id: "album", label: "Album", detail: "Not compared: the import has no album.", tone: "neutral" },
    );
  }
  const delta = factors.duration_delta_s;
  if (typeof delta === "number") {
    const abs = Math.abs(delta);
    out.push({
      id: "duration",
      label: "Duration",
      detail: abs < 1 ? "Same length" : `${Math.round(abs)} s ${delta > 0 ? "longer" : "shorter"}`,
      tone: abs <= 2 ? "good" : abs <= 10 ? "warn" : "bad",
    });
  } else if (typeof factors.duration === "number") {
    out.push(
      context.hasDuration
        ? { id: "duration", label: "Duration", detail: similarityDetail(factors.duration), tone: similarityTone(factors.duration) }
        : { id: "duration", label: "Duration", detail: "Not compared: the import has no duration.", tone: "neutral" },
    );
  }
  for (const detail of words(factors.version_mismatch, VERSION_WORDING)) {
    out.push({ id: "version_mismatch", label: "Different version", detail: `${capitalise(detail)}. Never linked automatically.`, tone: "bad" });
  }
  if (factors.edition_mismatch) {
    const details = factors.edition_mismatch === true ? ["a different edition"] : words(factors.edition_mismatch, EDITION_WORDING);
    for (const detail of details) out.push({ id: "edition_mismatch", label: "Different edition", detail: `${capitalise(detail)}.`, tone: "warn" });
  }
  if (factors.explicit_mismatch) {
    out.push({ id: "explicit_mismatch", label: "Clean vs. explicit", detail: "One side is the clean version.", tone: "warn" });
  }
  return out;
}

function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export interface MatchThresholds {
  auto: number;
  review: number;
}

export const DEFAULT_THRESHOLDS: MatchThresholds = { auto: 95, review: 80 };

export function scoreTone(score: number | null, thresholds: MatchThresholds = DEFAULT_THRESHOLDS): "high" | "medium" | "low" | "none" {
  if (score === null || score === undefined) return "none";
  if (score >= thresholds.auto) return "high";
  if (score >= thresholds.review) return "medium";
  return "low";
}

export const ENTRY_STATUS_LABELS: Record<ImportEntryStatus, string> = {
  matched: "In your library",
  review: "Needs review",
  unmatched: "Not found",
  rejected: "Rejected",
  skipped: "Skipped",
  pending: "Waiting",
};

export function decisionLabel(decision: ImportDecision | null | undefined): string | null {
  switch (decision) {
    case "auto":
      return "Matched automatically";
    case "review":
      return "Suggested";
    case "manual":
      return "Needs your choice";
    case "user":
      return "Chosen by you";
    case "file":
      return "Linked by file path";
    case "acquired":
      return "Downloaded";
    default:
      return null;
  }
}

export const IMPORT_STATE_LABELS: Record<ImportState, string> = {
  queued: "Queued",
  matching: "Matching",
  ready: "Ready for review",
  applied: "Playlist created",
  failed: "Failed",
  cancelled: "Cancelled",
};

const SOURCE_LABELS: Record<string, string> = {
  spotify: "Spotify export",
  spotify_export: "Spotify export",
  spotify_api: "Spotify",
  csv: "CSV",
  json: "JSON",
  m3u: "M3U playlist",
  m3u8: "M3U playlist",
  text: "Pasted list",
  youtube: "YouTube",
  deezer: "Deezer",
  apple_music: "Apple Music",
  musicbrainz: "MusicBrainz",
  jamendo: "Jamendo",
  internet_archive: "Internet Archive",
  feed: "Feed",
  tidal: "TIDAL",
  soundcloud: "SoundCloud",
};

export function sourceLabel(sourceType: string): string {
  return SOURCE_LABELS[sourceType] ?? sourceType.toUpperCase();
}

/** Poll every 2 s while matching runs; stop once the import settles. */
export function importPollInterval(state: ImportState | undefined): number | false {
  return state === "queued" || state === "matching" ? 2000 : false;
}

export function isImportActive(state: ImportState | undefined): boolean {
  return state === "queued" || state === "matching";
}
