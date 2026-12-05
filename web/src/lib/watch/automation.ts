/**
 * Sonara Watch (Phase 37), WP: monitoring profiles (their Watch keys, effective settings with where each comes from,
 * copying an official profile), the person's Watch data (export, delete) and Rewind's Watch insights. Owned by WP.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type { Profile, ProfileSettings } from "@/lib/collections/monitoring";

// --- shapes --------------------------------------------------------------------------------------------------------

export type DiscoveryAction = "auto" | "ask" | "wishlist" | "notify" | "ignore";
export type VideoPolicy = "notify" | "external" | "wishlist" | "acquire" | "replicate";

/** What `GET /collection-profiles/options` adds for Watch's profile keys (`watch`). */
export interface WatchProfileOptions {
  action_types: string[];
  actions: DiscoveryAction[];
  video_policies: VideoPolicy[];
  video_kinds: string[];
  collaboration_roles: string[];
  playlist_behaviours: string[];
  notify_events: string[];
  defaults: {
    actions: Record<string, DiscoveryAction>;
    reminders: boolean;
    reminder_offsets: number[];
    video_policy: VideoPolicy;
    video_kinds: string[];
    collaboration_roles: string[];
    regions: string[];
    refresh_priority: number;
    playlist_behaviour: string[];
  };
}

/** Where an effective setting comes from: the first level that sets it. */
export type ProfileLevel =
  | "target"
  | "follow"
  | "target_profile"
  | "follow_profile"
  | "collection"
  | "collection_profile"
  | "default_profile"
  | "library"
  | "server"
  | "mode";

export interface ExplainedSetting {
  value: unknown;
  source: ProfileLevel;
  limited?: string | null;
}

export interface ChainEntry {
  level: ProfileLevel;
  profile_id: UUID | null;
  name: string | null;
  official_key?: string | null;
  applied: boolean;
  skipped?: "needs_review";
}

/** `GET /collection-profiles/effective`: your defaults, or one of your follows, targets or collections. */
export interface EffectiveExplain {
  subject: { kind: "follow" | "target" | "collection"; id: UUID; name?: string | null; artist_id?: UUID | null } | null;
  settings: Record<string, ExplainedSetting>;
  profile_id: UUID | null;
  chain: ChainEntry[];
  limits: Record<string, number>;
}

export interface EffectiveQuery {
  follow_id?: UUID;
  target_id?: UUID;
  collection_id?: UUID;
}

export type WatchDataScope = "history" | "all";

// --- client --------------------------------------------------------------------------------------------------------

const enc = encodeURIComponent;

export const watchProfilesApi = {
  effective: (query: EffectiveQuery = {}) => api.get<EffectiveExplain>("/collection-profiles/effective", { query: { ...query } }),
  /** Your own editable copy of a profile you can see (official ones included). */
  copy: (id: UUID, name?: string | null) => api.post<Profile>(`/collection-profiles/${enc(id)}/copy`, name ? { name } : {}),
};

export const watchDataApi = {
  /** `history`: the monitoring history only; `all`: also what you follow and monitor. Counts per kind. */
  remove: (scope: WatchDataScope) => api.delete<{ deleted: Record<string, number> }>("/me/watch-data", { query: { scope } }),
  exportUrl: "/api/v1/me/export",
};

/** Under `["watch", …]`, so Watch's resync refreshes them too. */
export const watchAutomationKeys = {
  effective: (query: EffectiveQuery = {}) => ["watch", "profiles", "effective", query] as const,
};

// --- words ---------------------------------------------------------------------------------------------------------

export const ACTION_LABELS: Record<DiscoveryAction, string> = {
  auto: "Acquire automatically",
  ask: "Ask for approval",
  wishlist: "Add to wishlist",
  notify: "Notify only",
  ignore: "Ignore",
};

/** The discovery types the editor offers first (every other type the server knows is under "More types"). */
export const MAIN_ACTION_TYPES = ["default", "album", "ep", "single", "older_release", "live", "compilation", "remix", "cover", "nightcore", "collaboration", "search_match"] as const;

const TYPE_LABELS: Record<string, string> = {
  default: "Anything else",
  album: "Albums",
  ep: "EPs",
  single: "Singles",
  older_release: "Older releases found later",
  announcement: "Announcements",
  live: "Live releases",
  compilation: "Compilations",
  soundtrack: "Soundtracks",
  remix: "Remixes",
  cover: "Covers",
  nightcore: "Nightcore",
  daycore: "Daycore",
  acoustic: "Acoustic versions",
  instrumental: "Instrumentals",
  slowed: "Slowed versions",
  sped_up: "Sped-up versions",
  alternate_mix: "Alternate mixes",
  remaster: "Remasters",
  re_recording: "Re-recordings",
  collaboration: "Collaborations",
  label_release: "Label releases",
  search_match: "Discovery search matches",
  dj_mix: "DJ mixes",
  spokenword: "Spoken word",
  audio_drama: "Audio dramas",
  field_recording: "Field recordings",
};

/** "Older releases found later", or the type made readable. */
export function actionTypeLabel(type: string): string {
  return TYPE_LABELS[type] ?? type.charAt(0).toUpperCase() + type.slice(1).replace(/_/g, " ");
}

export const VIDEO_POLICY_LABELS: Record<VideoPolicy, string> = {
  notify: "Notify only",
  external: "Link to the video only",
  wishlist: "Add to wishlist",
  acquire: "Acquire from authorized sources",
  replicate: "Acquire and copy to the cloud",
};

const LEVEL_LABELS: Record<ProfileLevel, string> = {
  target: "Set on this target",
  follow: "Set for this artist",
  target_profile: "The target’s profile",
  follow_profile: "The artist’s profile",
  collection: "Set on this collection",
  collection_profile: "The collection’s profile",
  default_profile: "Your default monitoring profile",
  library: "Your library defaults",
  server: "Server default",
  mode: "From the monitoring mode",
};

/** Where a setting comes from, in words ("Your default monitoring profile (Release Day Collector)"). */
export function levelText(level: ProfileLevel, name?: string | null): string {
  const text = LEVEL_LABELS[level] ?? "Inherited";
  return name && level.endsWith("profile") ? `${text} (${name})` : text;
}

/** Why a setting is lower than asked, or null. */
export function limitText(reason: string | null | undefined): string | null {
  switch (reason) {
    case null:
    case undefined:
    case "":
      return null;
    case "acquisition_permission":
      return "Lowered: your account can’t request downloads, so it goes to your wishlist.";
    case "auto_acquire_disabled":
      return "Lowered: automatic acquisition is off on this server, so it asks for approval.";
    case "manual_mode":
      return "Lowered: manual monitoring never requests recordings.";
    case "acquisition_mode":
      return "Lowered to what the acquisition mode allows.";
    case "server_limit":
      return "Lowered to the server’s limit.";
    case "server_interval":
      return "Not more often than the server allows.";
    default:
      return "Lowered by a server limit.";
  }
}

const SETTING_LABELS: Record<string, string> = {
  mode: "Monitoring",
  acquisition_mode: "When something is missing",
  actions: "Per discovery type",
  release_types: "Release types",
  versions: "Versions",
  notify: "Notifications",
  reminders: "Release reminders",
  reminder_offsets: "Remind me",
  video_policy: "Music videos",
  collaboration_roles: "Collaborations",
  regions: "Regions",
  refresh_priority: "Refresh priority",
  max_acquisitions_per_week: "Acquisitions a week",
  max_storage_gb: "Storage for acquisitions",
  min_confidence: "Lowest match confidence",
};

/** The settings the effective view shows, in order. */
export const EXPLAINED_KEYS = Object.keys(SETTING_LABELS);

function valueText(key: string, value: unknown): string {
  if (value === null || value === undefined) return "Not set";
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (key === "acquisition_mode") return ({ disabled: "Do nothing", suggest: "Suggest only", wishlist: "Add to wishlist", ask: "Ask for approval", auto: "Acquire automatically" } as Record<string, string>)[String(value)] ?? String(value);
  if (key === "video_policy") return VIDEO_POLICY_LABELS[value as VideoPolicy] ?? String(value);
  if (key === "reminder_offsets" && Array.isArray(value)) return value.length ? value.map((d) => (d === 0 ? "on the day" : `${d} day${d === 1 ? "" : "s"} before`)).join(", ") : "Never";
  if (key === "max_storage_gb") return `${value} GB`;
  if (key === "actions" && typeof value === "object") {
    const entries = Object.entries(value as Record<string, DiscoveryAction>);
    return entries.length ? entries.map(([type, action]) => `${actionTypeLabel(type)}: ${ACTION_LABELS[action] ?? action}`).join(" · ") : "From the acquisition mode";
  }
  if (Array.isArray(value)) return value.length ? value.map((v) => actionTypeLabel(String(v))).join(", ") : "None";
  return String(value);
}

export interface EffectiveRow {
  key: string;
  label: string;
  value: string;
  source: string;
  limited: string | null;
}

/** The effective settings as rows: what applies, where it comes from, and the limit that lowered it. */
export function effectiveRows(explain: Pick<EffectiveExplain, "settings" | "chain">): EffectiveRow[] {
  const names = new Map<ProfileLevel, string | null>(explain.chain.map((c) => [c.level, c.name]));
  return EXPLAINED_KEYS.filter((key) => key in explain.settings).map((key) => {
    const s = explain.settings[key];
    return { key, label: SETTING_LABELS[key], value: valueText(key, s.value), source: levelText(s.source, names.get(s.source)), limited: limitText(s.limited) };
  });
}

/** The levels a setting may come from, in order, with whether each applies (profiles that need review are skipped). */
export function chainLines(chain: readonly ChainEntry[]): { level: ProfileLevel; text: string; state: "applied" | "empty" | "skipped" }[] {
  return chain.map((c) => ({
    level: c.level,
    text: levelText(c.level, c.name),
    state: c.skipped ? "skipped" : c.applied ? "applied" : "empty",
  }));
}

/** Official profiles, yours, and the ones shared with everyone (each in the server's order). */
export function splitProfiles(items: readonly Profile[]): { official: Profile[]; yours: Profile[]; shared: Profile[] } {
  return {
    official: items.filter((p) => p.official),
    yours: items.filter((p) => !p.official && p.scope === "personal"),
    shared: items.filter((p) => !p.official && p.scope === "system"),
  };
}

/** "7, 1, 0" → [7, 1, 0] (largest first, no repeats), or a message. Empty text: not set. */
export function parseOffsets(text: string): { values: number[] | undefined; error: string | null } {
  const raw = text.trim();
  if (!raw) return { values: undefined, error: null };
  const parts = raw.split(/[\s,;]+/).filter(Boolean);
  const values = parts.map((p) => (/^\d+$/.test(p) ? Number(p) : Number.NaN));
  if (values.some((v) => Number.isNaN(v) || v > 365)) return { values: undefined, error: "Use whole numbers of days from 0 to 365, separated by commas." };
  const unique = [...new Set(values)].sort((a, b) => b - a);
  if (unique.length > 5) return { values: undefined, error: "At most five reminders." };
  return { values: unique, error: null };
}

/** A short summary of a profile's Watch keys ("Albums: Acquire automatically · Reminders 1 and 0 days before"). */
export function watchSummary(settings: ProfileSettings): string | null {
  const parts: string[] = [];
  const actions = (settings.actions ?? {}) as Record<string, DiscoveryAction>;
  for (const [type, action] of Object.entries(actions).slice(0, 3)) parts.push(`${actionTypeLabel(type)}: ${ACTION_LABELS[action] ?? action}`);
  if (settings.video_policy) parts.push(`Videos: ${VIDEO_POLICY_LABELS[settings.video_policy as VideoPolicy] ?? String(settings.video_policy)}`);
  if (settings.reminders === false) parts.push("No reminders");
  else if (Array.isArray(settings.reminder_offsets)) parts.push(`Reminders ${(settings.reminder_offsets as number[]).join(", ")} days before`);
  return parts.length ? parts.join(" · ") : null;
}

/** What deleting your Watch data removes, for the confirmation. */
export const WATCH_DATA_TEXT: Record<WatchDataScope, { title: string; description: string; confirm: string }> = {
  history: {
    title: "Delete your monitoring history?",
    description:
      "Your monitoring history, reminders already sent, which notifications you got, your Discovery Inbox decisions, the music videos Watch found for you and Release Radar snapshots are deleted. What you follow and monitor stays; dismissed discoveries may show up again.",
    confirm: "Delete history",
  },
  all: {
    title: "Delete all your Sonara Watch data?",
    description:
      "Also stops monitoring and removes what you follow, your monitoring targets, all reminders, calendar feeds (their links stop working) and your Watch preferences. Music, your playlists, likes and listening history stay; collections are archived, never their music.",
    confirm: "Delete all Watch data",
  },
};

/**
 * "Deleted 3 history entries, 2 reminders, your Watch preferences. 1 generated playlist is now an ordinary smart
 * playlist." from the delete answer: every count it returns.
 */
export function deletedText(deleted: Record<string, number>): string {
  const words: Record<string, [string, string]> = {
    history: ["history entry", "history entries"],
    reminders: ["reminder", "reminders"],
    notifications_sent: ["notification record", "notification records"],
    discovery_inbox: ["inbox decision", "inbox decisions"],
    video_discoveries: ["music video found for you", "music videos found for you"],
    radar_snapshots: ["Radar snapshot", "Radar snapshots"],
    follows: ["followed artist", "followed artists"],
    targets: ["monitoring target", "monitoring targets"],
    calendar_feeds: ["calendar feed", "calendar feeds"],
  };
  const parts = Object.entries(deleted)
    .filter(([key, count]) => count > 0 && key in words)
    .map(([key, count]) => `${count.toLocaleString("en-US")} ${count === 1 ? words[key][0] : words[key][1]}`);
  if ((deleted.preferences ?? 0) > 0) parts.push("your Watch preferences");
  const kept = deleted.generated_playlists ?? 0;
  // generated playlists aren't deleted: they stay as ordinary smart playlists
  const keptText = kept > 0 ? (kept === 1 ? "1 generated playlist is now an ordinary smart playlist." : `${kept.toLocaleString("en-US")} generated playlists are now ordinary smart playlists.`) : null;
  if (parts.length === 0) return keptText ?? "There was nothing to delete.";
  return [`Deleted ${parts.join(", ")}.`, keptText].filter(Boolean).join(" ");
}

// --- Rewind ----------------------------------------------------------------------------------------------------------

export interface WatchInsight {
  type: string;
  [key: string]: unknown;
}

export type WatchInsightSection = "discovery" | "acquisition" | "playback";

/** Watch's Rewind cards a person can turn off one by one (`preferences.rewind.hidden_cards`). */
export const WATCH_INSIGHTS: { type: string; section: WatchInsightSection; label: string; description: string }[] = [
  { type: "watch_artists_followed", section: "discovery", label: "Artists followed", description: "Artists you started following." },
  { type: "watch_releases_discovered", section: "discovery", label: "Releases discovered", description: "Releases Sonara Watch told you about." },
  { type: "watch_most_active_artist", section: "discovery", label: "Most active artist", description: "The artist you follow with the most new releases." },
  { type: "watch_versions_discovered", section: "discovery", label: "Versions discovered", description: "Covers and other versions found for songs you watch." },
  { type: "watch_videos_discovered", section: "discovery", label: "Music videos discovered", description: "Music videos found for what you monitor." },
  { type: "watch_genres", section: "discovery", label: "Genres explored", description: "The genres of the releases you discovered." },
  { type: "watch_release_day_acquisitions", section: "acquisition", label: "On release day", description: "Releases verified in your library on the day they came out." },
  { type: "watch_preferred_quality", section: "acquisition", label: "In your preferred quality", description: "Releases acquired entirely in your preferred quality." },
  { type: "watch_new_favorites", section: "playback", label: "New favorites", description: "Songs from discovered releases you then liked." },
  { type: "watch_release_to_listen", section: "playback", label: "Release to first listen", description: "Days between a release and your first play of it (releases with a known day only)." },
];

export const WATCH_SECTION_LABELS: Record<WatchInsightSection, string> = { discovery: "Discovered", acquisition: "Acquired", playback: "Listened" };

/** A report's `watch_insights` as three lists (empty for older reports and people who don't use Watch). */
export function watchInsightSections(raw: unknown): Record<WatchInsightSection, WatchInsight[]> {
  const out: Record<WatchInsightSection, WatchInsight[]> = { discovery: [], acquisition: [], playback: [] };
  if (!raw || typeof raw !== "object") return out;
  for (const section of Object.keys(out) as WatchInsightSection[]) {
    const cards = (raw as Record<string, unknown>)[section];
    if (Array.isArray(cards)) out[section] = cards.filter((c): c is WatchInsight => !!c && typeof c === "object" && typeof (c as WatchInsight).type === "string");
  }
  return out;
}

const num = (value: unknown): number => (typeof value === "number" ? value : 0);
const plural = (count: number, word: string, many = `${word}s`) => `${count.toLocaleString("en-US")} ${count === 1 ? word : many}`;
const titles = (value: unknown, key = "title"): string =>
  Array.isArray(value)
    ? (value as Record<string, unknown>[])
        .map((v) => v?.[key])
        .filter(Boolean)
        .join(", ")
    : "";

/** One card in words, or null for a type this build doesn't know. */
export function watchInsightText(card: WatchInsight): { title: string; value: string; detail: string } | null {
  switch (card.type) {
    case "watch_artists_followed":
      return { title: "Artists you started following", value: plural(num(card.count), "artist"), detail: "" };
    case "watch_releases_discovered":
      return { title: "Releases Watch found for you", value: plural(num(card.count), "release"), detail: titles(card.examples) };
    case "watch_most_active_artist":
      return { title: "Most active artist you follow", value: String((card.artist as { name?: string } | undefined)?.name ?? "An artist"), detail: plural(num(card.releases), "release") };
    case "watch_versions_discovered":
      return { title: "Versions found for songs you watch", value: plural(num(card.count), "version"), detail: "" };
    case "watch_videos_discovered":
      return { title: "Music videos found", value: plural(num(card.count), "video"), detail: "" };
    case "watch_genres": {
      const genres = Array.isArray(card.genres) ? (card.genres as { genre: string }[]).map((g) => g.genre) : [];
      return { title: "Genres you explored", value: genres[0] ?? "", detail: genres.slice(1).join(", ") };
    }
    case "watch_release_day_acquisitions":
      return { title: "In your library on release day", value: plural(num(card.count), "release"), detail: titles(card.examples) };
    case "watch_preferred_quality":
      return { title: "Acquired in your preferred quality", value: plural(num(card.count), "release"), detail: "" };
    case "watch_new_favorites":
      return { title: "Discovered, then loved", value: plural(num(card.count), "song"), detail: titles(card.tracks) };
    case "watch_release_to_listen": {
      const fastest = card.fastest as { title?: string; days?: number } | undefined;
      const days = num(card.median_days);
      return {
        title: "From release to your first listen",
        value: days === 0 ? "The same day" : `${days.toLocaleString("en-US")} day${days === 1 ? "" : "s"}`,
        detail: fastest?.title ? `Fastest: ${fastest.title} (${fastest.days === 0 ? "the same day" : plural(num(fastest.days), "day")})` : "",
      };
    }
    default:
      return null;
  }
}
