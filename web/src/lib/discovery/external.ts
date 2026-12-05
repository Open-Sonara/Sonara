import type { DiscoveryCandidate, DiscoveryFeedbackAction, DiscoverySection, DiscoverySourceInfo, DiscoverySources, ExternalDiscoveryPreferences, OriginalMode, WishlistEntry, WishlistSourceCandidate } from "@/lib/api/types";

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
  similar_songs: () => "Similar to your favorite songs",
  unheard_albums: () => "Albums you haven’t heard",
  favorite_era: (seed) => (seed ? `Rediscover your favorite era: the ${seed}` : "Rediscover your favorite era"),
  languages: (seed) => (seed ? `Music in ${seed}` : "Music in your languages"),
};

/** Sections whose genre (the seed) can be hidden from the section itself. */
export const GENRE_SECTIONS = new Set(["trending_genres", "explore_genre"]);

/** Sections that need a source this server may not have, with the reason when it's missing. */
export function missingSections(signals: DiscoverySources["signals"] | undefined): string[] {
  if (!signals) return [];
  const out: string[] = [];
  if (!signals.similar_songs) out.push("“Similar to your favorite songs”");
  if (!signals.eras) out.push("“Rediscover your favorite era”");
  if (!signals.languages) out.push("music in your languages");
  return out;
}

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
  | "add_to_playlist"
  | "acquire"
  | "find_source"
  | "follow_artist"
  | "like"
  | "dislike"
  | "not_interested"
  | "hide_artist"
  | "hide_genre"
  | "more"
  | "less"
  | "heard"
  | "own";

/** The genres a suggestion is known to be in: its recording's tags, and the genre its section is about. */
export function candidateGenres(c: Pick<DiscoveryCandidate, "recording" | "section" | "seed">): string[] {
  const out: string[] = [];
  const add = (g: string | null | undefined) => {
    const v = g?.trim();
    if (v && !out.some((x) => x.toLowerCase() === v.toLowerCase())) out.push(v);
  };
  if (GENRE_SECTIONS.has(c.section)) add(c.seed);
  for (const g of c.recording.genres) add(g);
  return out.slice(0, 3);
}

/** What can be done with a suggestion, in display order: only what applies (local vs remote, permissions). */
export function candidateActions(c: Pick<DiscoveryCandidate, "recording" | "local_track" | "wishlisted" | "section" | "seed">, perms: { canAcquire: boolean }): CandidateAction[] {
  const out: CandidateAction[] = [];
  const local = Boolean(c.local_track);
  if (c.recording.preview_url) out.push("preview");
  if (local) out.push("open_local");
  if (c.recording.links.length > 0) out.push("open_service");
  // A local copy's video, or (for remote recordings) the video MusicBrainz links to it.
  if (local ? c.local_track?.has_video : c.recording.can_find_video) out.push("video");
  if (!local) {
    if (!c.wishlisted) out.push("wishlist");
    if (perms.canAcquire) out.push("acquire");
    out.push("find_source");
  }
  out.push("add_to_playlist");
  if (c.section === "artists_like" && c.recording.artists.length > 0) out.push("follow_artist");
  if (!local) out.push("heard", "own");
  out.push("like", "dislike", "more", "less", "not_interested");
  if (c.recording.artists.length > 0) out.push("hide_artist");
  if (candidateGenres(c).length > 0) out.push("hide_genre");
  return out;
}

/** Actions that take the suggestion off Discover right away. */
export const DISMISSING_FEEDBACK: DiscoveryFeedbackAction[] = ["not_interested", "dislike", "heard", "own", "hide"];

/** The confirmation after feedback, naming what it applies to. */
export function feedbackMessage(action: DiscoveryFeedbackAction, label: string, subject: "recording" | "artist" | "genre" = "recording"): string {
  if (action === "hide") return subject === "genre" ? `Music in ${label} won’t be suggested again.` : `${label} won’t be suggested again.`;
  switch (action) {
    case "like":
      return "Liked. Discover will suggest more like it.";
    case "dislike":
      return "Disliked. It won’t be suggested again.";
    case "not_interested":
      return "Got it, not for you.";
    case "more":
      return "More like this: its artist and similar music rank higher.";
    case "less":
      return "Less like this: its artist ranks lower.";
    case "heard":
      return "Marked as heard.";
    default:
      return "Marked as owned.";
  }
}

// --- sources -------------------------------------------------------------------------------------------------------------

/** Services that can feed Discover (to choose from), those turned off, and those that can't, with the reasons. */
export function discoverySourceGroups(items: DiscoverySourceInfo[]): { usable: DiscoverySourceInfo[]; off: DiscoverySourceInfo[]; unable: DiscoverySourceInfo[] } {
  return {
    usable: items.filter((s) => s.discovery && s.enabled),
    off: items.filter((s) => s.discovery && !s.enabled),
    unable: items.filter((s) => !s.discovery && s.id !== "local"),
  };
}

/** Whether an interest list does something on this server, and what to say when it doesn't. */
export function interestSupport(key: (typeof INTEREST_KEYS)[number], signals: DiscoverySources["signals"] | undefined): { enabled: boolean; note: string | null } {
  if (key === "languages") {
    return signals?.languages
      ? { enabled: true, note: "Found through Last.fm language tags (for example “japanese”, “french”)." }
      : { enabled: false, note: "Not available: no enabled source can find music by language. Last.fm can, once an administrator adds its key." };
  }
  if (key === "periods") {
    const eras = signals?.eras ? " Whole decades (“1980s”) also get a Last.fm era section." : "";
    return { enabled: true, note: `Ranks suggestions by release year where a service gives one (Deezer). Use “1980s”, “1994” or “1985-1995”.${eras}` };
  }
  return { enabled: true, note: null };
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
  { value: "auto", label: "Acquire", help: "Wishlist it and request it when the match is confident, within your daily and weekly limits." },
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

export const WISHLIST_ORIGINS: Record<string, string> = { discovery: "From Discover", original: "Original of a version", manual: "Added by you", rule: "Automatic rule", reverse: "Another version of a song you play", playlist: "From a playlist you watch" };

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

/** Sources found for an entry that may really be acquired, best first. */
export function authorizedSources(entry: Pick<WishlistEntry, "source_candidates">): WishlistSourceCandidate[] {
  return (entry.source_candidates ?? []).filter((c) => c.authorized);
}

/** "92% match" for a source's score. */
export function matchWords(score: number): string {
  return `${Math.max(0, Math.min(100, Math.round(score)))}% match`;
}

/** Still moving: poll while any entry is in one of these. */
export function wishlistBusy(statuses: string[]): boolean {
  return statuses.some((s) => s === "searching" || s === "queued" || s === "processing" || s === "awaiting_approval");
}

/** What a rule run did, in words. */
export function ruleResultText(r: Record<string, number>): string {
  const base = `Ran: ${r.requested ?? 0} requested for ${r.people ?? 0} ${r.people === 1 ? "person" : "people"}, ${r.skipped ?? 0} skipped.`;
  const notes = [r.quota_full ? "The storage quota for automatic acquisitions is full (or 0 GB)." : "", r.not_authorized ? `${r.not_authorized} catalog(s) are no longer authorized.` : ""];
  return [base, ...notes].filter(Boolean).join(" ");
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
  const week = p.auto_per_week ?? 20;
  if (!Number.isInteger(week) || week < 0 || week > 350) e.auto_per_week = "From 0 to 350.";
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
  auto_per_week: 20,
  reverse_acquire: false,
};
