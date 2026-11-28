import type { DiscoveryCandidate, DiscoverySection, ExternalDiscoveryPreferences, OriginalMode } from "@/lib/api/types";

// --- sections ---------------------------------------------------------------------------------------------------------

const SECTION_FALLBACKS: Record<string, (seed: string | null) => string> = {
  new_for_you: () => "New for you",
  artists_like: (seed) => (seed ? `Artists like ${seed}` : "Artists you might like"),
  because: (seed) => (seed ? `Because you play ${seed}` : "Because of what you play"),
  new_releases: () => "New releases from artists you follow",
  this_week: () => "Out this week",
  hidden_gems: () => "Hidden gems",
  trending_genres: (seed) => (seed ? `Trending in ${seed}` : "Trending in your genres"),
  explore_genre: (seed) => (seed ? `Explore ${seed}` : "Explore a new genre"),
  discovery_mix: () => "Discovery mix",
  alternative_versions: (seed) => (seed ? `Other versions of ${seed}` : "Other versions of songs you play"),
};

/** The server's title (it already names the seed artist or genre); a readable fallback when it has none. */
export function sectionHeading(section: Pick<DiscoverySection, "title" | "section" | "seed">): string {
  return section.title?.trim() || (SECTION_FALLBACKS[section.section]?.(section.seed) ?? section.section.replace(/_/g, " "));
}

/** "Deezer, Last.fm" from the sources a discover answer lists. */
export function sourceNames(sources: { name: string }[]): string {
  return sources.map((s) => s.name).join(", ");
}

// --- candidate actions -------------------------------------------------------------------------------------------------

export type CandidateAction =
  | "preview"
  | "open_service"
  | "open_local"
  | "video"
  | "wishlist"
  | "acquire"
  | "find_source"
  | "follow_artist"
  | "not_interested"
  | "hide_artist"
  | "more"
  | "less"
  | "heard"
  | "own";

/** What can be done with a suggestion, in display order: only what applies (local vs remote, permissions). */
export function candidateActions(c: Pick<DiscoveryCandidate, "recording" | "local_track" | "wishlisted" | "section">, perms: { canAcquire: boolean }): CandidateAction[] {
  const out: CandidateAction[] = [];
  const local = Boolean(c.local_track);
  if (c.recording.preview_url) out.push("preview");
  if (local) out.push("open_local");
  if (c.recording.links.length > 0) out.push("open_service");
  if (local && c.local_track?.has_video) out.push("video");
  if (!local) {
    if (!c.wishlisted) out.push("wishlist");
    if (perms.canAcquire) out.push("acquire");
    out.push("find_source");
  }
  if (c.section === "artists_like" && c.recording.artists.length > 0) out.push("follow_artist");
  if (!local) out.push("heard", "own");
  out.push("more", "less", "not_interested");
  if (c.recording.artists.length > 0) out.push("hide_artist");
  return out;
}

/** Words for a match: how sure Sonara is that a candidate is the recording it's after. */
export function confidenceWords(confidence: number | null | undefined): string {
  if (confidence === null || confidence === undefined) return "";
  if (confidence >= 0.85) return "Likely match";
  if (confidence >= 0.5) return "Possible match";
  return "Unlikely match";
}

// --- originals ---------------------------------------------------------------------------------------------------------

export const ORIGINAL_MODES: { value: OriginalMode; label: string; help: string }[] = [
  { value: "disabled", label: "Off", help: "Don’t look for originals." },
  { value: "suggest", label: "Suggest", help: "Show the original on the version’s page." },
  { value: "ask", label: "Ask", help: "Send one notification when an original is found." },
  { value: "wishlist", label: "Wishlist", help: "Add the original to your wishlist automatically." },
  { value: "auto", label: "Acquire", help: "Wishlist it and request it when the match is confident, within your daily limit." },
];

/** "Originals of nightcore: added to your wishlist automatically." */
export function originalModeText(mode: string, typeName: string | null): string {
  const of = typeName ? `Originals of ${typeName.toLowerCase()}` : "Originals";
  switch (mode) {
    case "disabled":
      return `${of}: not looked for.`;
    case "ask":
      return `${of}: you’re notified once when one is found.`;
    case "wishlist":
      return `${of}: added to your wishlist automatically.`;
    case "auto":
      return `${of}: added to your wishlist and requested automatically when the match is confident.`;
    default:
      return `${of}: suggested here.`;
  }
}

// --- wishlist ----------------------------------------------------------------------------------------------------------

export type Tone = "good" | "warning" | "bad" | "neutral";

export const WISHLIST_STATUS: Record<string, { label: string; tone: Tone }> = {
  interested: { label: "Interested", tone: "neutral" },
  searching: { label: "Searching", tone: "warning" },
  source_available: { label: "Source available", tone: "good" },
  awaiting_approval: { label: "Awaiting approval", tone: "warning" },
  queued: { label: "Queued", tone: "warning" },
  processing: { label: "Processing", tone: "warning" },
  added: { label: "Added", tone: "good" },
  unavailable: { label: "Unavailable", tone: "bad" },
  dismissed: { label: "Dismissed", tone: "neutral" },
};

export const WISHLIST_ORIGINS: Record<string, string> = { discovery: "From Discover", original: "Original of a version", manual: "Added by you", rule: "Automatic rule" };

export type WishlistAction = "find_source" | "acquire" | "acquire_url" | "dismiss" | "restore" | "note" | "delete";

/** What each state allows (acquiring needs acquisition.request). */
export function wishlistActions(status: string, perms: { canAcquire: boolean }): WishlistAction[] {
  const acquire: WishlistAction[] = perms.canAcquire ? ["acquire", "acquire_url"] : [];
  switch (status) {
    case "interested":
      return ["find_source", ...acquire, "note", "dismiss", "delete"];
    case "source_available":
      return [...acquire, "find_source", "note", "dismiss", "delete"];
    case "unavailable":
      return ["find_source", ...(perms.canAcquire ? (["acquire_url"] as WishlistAction[]) : []), "note", "dismiss", "delete"];
    case "dismissed":
      return ["restore", "delete"];
    case "added":
      return ["note", "delete"];
    case "searching":
    case "awaiting_approval":
    case "queued":
    case "processing":
      return ["note"];
    default:
      return ["note", "delete"];
  }
}

/** Still moving: poll while any entry is in one of these. */
export function wishlistBusy(statuses: string[]): boolean {
  return statuses.some((s) => s === "searching" || s === "queued" || s === "processing" || s === "awaiting_approval");
}

// --- preferences -------------------------------------------------------------------------------------------------------

export const INTEREST_KEYS = ["genres", "artists", "languages", "periods"] as const;

/** Checks matching the server's limits; keys are field names (or `original_overrides.<slug>`). */
export function preferenceProblems(p: ExternalDiscoveryPreferences, knownTypes: string[]): Record<string, string> {
  const e: Record<string, string> = {};
  for (const key of INTEREST_KEYS) if ((p.interests[key] ?? []).length > 50) e[`interests.${key}`] = "Up to 50.";
  if (!Number.isInteger(p.reverse_max_per_composition) || p.reverse_max_per_composition < 1 || p.reverse_max_per_composition > 20) e.reverse_max_per_composition = "From 1 to 20.";
  if (!Number.isInteger(p.auto_per_day) || p.auto_per_day < 0 || p.auto_per_day > 50) e.auto_per_day = "From 0 to 50.";
  if (!Number.isFinite(p.min_confidence) || p.min_confidence < 0.5 || p.min_confidence > 1) e.min_confidence = "From 0.5 to 1.";
  if (p.reverse_types.length > 20) e.reverse_types = "Up to 20 types.";
  const known = new Set(knownTypes);
  for (const slug of [...p.reverse_types, ...Object.keys(p.original_overrides)]) if (!known.has(slug)) e.reverse_types = `Unknown version type: ${slug}.`;
  return e;
}

export const DEFAULT_DISCOVERY_PREFERENCES: ExternalDiscoveryPreferences = {
  enabled: true,
  interests: {},
  providers: [],
  exclude_owned: true,
  auto_acquire: false,
  original_mode: "suggest",
  original_overrides: {},
  reverse_enabled: false,
  reverse_types: [],
  reverse_max_per_composition: 3,
  auto_per_day: 5,
  min_confidence: 0.8,
};
