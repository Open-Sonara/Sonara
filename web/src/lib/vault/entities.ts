/**
 * Sonara Vault (Phase 40), W2: names of the things the recovery pages show (recycle bin entries, revisions, a recovery
 * point's contents and restore selections), and where each lives in Sonara today. Vocabularies follow the server's
 * `models/vault.py` (`BIN_ENTITIES`, `REVISION_ENTITIES`), `restore_index.KINDS` and `restore_apply.SPECS`.
 * Not desktop-synced; no `next/*` imports.
 */

/** `vault_recycle_bin.entity_type`. */
export const BIN_ENTITY_TYPES = [
  "track",
  "album",
  "artist",
  "audio_file",
  "playlist",
  "playlist_folder",
  "collection",
  "collection_profile",
  "quality_profile",
  "flow_workflow",
  "tag",
  "genre",
  "followed_artist",
  "source_subscription",
  "blend",
  "insights_dashboard",
  "insights_report",
  "visualizer_preset",
  "visualizer_collection",
] as const;
export type BinEntityType = (typeof BIN_ENTITY_TYPES)[number];

/** `vault_revisions.entity_type`. */
export const REVISION_ENTITY_TYPES = [
  "playlist",
  "smart_playlist",
  "playlist_folder",
  "flow_workflow",
  "settings",
  "collection_profile",
  "quality_profile",
  "storage_rule",
  "module_config",
  "theme",
  "visualizer_preset",
  "visualizer_collection",
] as const;
export type RevisionEntityType = (typeof REVISION_ENTITY_TYPES)[number];

/** Singular, lower case, for sentences ("Restore this playlist"). Unknown types read "item". */
const NOUNS: Record<string, string> = {
  track: "recording",
  recording: "recording",
  album: "album",
  artist: "artist",
  audio_file: "audio file",
  playlist: "playlist",
  smart_playlist: "smart playlist",
  playlist_folder: "playlist folder",
  collection: "collection",
  collection_profile: "collection profile",
  monitoring_profile: "monitoring profile",
  quality_profile: "quality profile",
  flow_workflow: "workflow",
  workflow: "workflow",
  tag: "tag",
  genre: "genre",
  followed_artist: "followed artist",
  source_subscription: "subscription",
  blend: "Blend",
  insights_dashboard: "dashboard",
  insights_report: "report",
  visualizer_preset: "Visualizer preset",
  visualizer_collection: "Visualizer collection",
  settings: "settings group",
  storage_rule: "storage rule",
  module_config: "module settings",
  theme: "theme",
  user: "account",
  music_video: "music video",
  user_preferences: "personal preferences",
  metadata: "metadata value",
};

export function entityNoun(type: string): string {
  return NOUNS[type] ?? "item";
}

/** Sentence-case label ("Playlist folder"). */
export function entityLabel(type: string): string {
  const noun = entityNoun(type);
  return noun.charAt(0).toUpperCase() + noun.slice(1);
}

/** Plural label for filters and counts ("Playlist folders"). */
export function entityPlural(type: string): string {
  const label = entityLabel(type);
  if (label.endsWith("settings") || label.endsWith("preferences") || label === "Module settings") return label;
  if (label.endsWith("y") && !label.endsWith("ey")) return `${label.slice(0, -1)}ies`;
  return `${label}s`;
}

/** "1 playlist", "3 playlists". */
export function countOf(count: number, type: string): string {
  const noun = entityNoun(type);
  if (count === 1) return `1 ${noun}`;
  const plural = noun.endsWith("settings") || noun.endsWith("preferences") ? noun : noun.endsWith("y") && !noun.endsWith("ey") ? `${noun.slice(0, -1)}ies` : `${noun}s`;
  return `${count.toLocaleString("en-US")} ${plural}`;
}

/** "1 thing", "3 things" with a plain noun given by the caller. */
export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;
}

/** Where a restored or live thing can be opened, when it has a page (null otherwise). */
export function entityHref(type: string, id: string | null | undefined): string | null {
  if (!id) return null;
  switch (type) {
    case "track":
    case "recording":
      return `/tracks/${id}`;
    case "album":
      return `/albums/${id}`;
    case "artist":
      return `/artists/${id}`;
    case "playlist":
    case "smart_playlist":
      return `/playlists/${id}`;
    case "collection":
      return `/collections/${id}`;
    case "blend":
      return `/blends/${id}`;
    case "flow_workflow":
    case "workflow":
      return `/flow/${id}`;
    case "tag":
      return `/tags/${id}`;
    case "genre":
      return `/genres/${id}`;
    default:
      return null;
  }
}
