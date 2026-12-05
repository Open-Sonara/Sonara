/**
 * Sonara Watch (Phase 37), WD: the client for Release Radar (`/watch/radar…`), the generated playlists
 * (`/watch/playlists/generated…`) and the Discovery Inbox (`/watch/discoveries…`), with the helpers their pages share.
 * Query keys live under `watchKeys.radar`, `watchKeys.discoveries` and `watchKeys.playlists`, so the real-time
 * handler's invalidations reach them. Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { itemKeyPath, watchKeys, watchQuery } from "./api";
import type { DatePrecision, GeneratedPlaylistKey, InboxAction, InboxItem, InboxKind, InboxReason, InboxState, RelevanceFactor, ReleaseSummary } from "./types";

// --- Release Radar ----------------------------------------------------------------------------------------------------

/** A recording in the Radar playlist, with why it's there (the owner's reasons only). */
export interface RadarEntry {
  track_id: UUID;
  title: string;
  artist: string | null;
  artist_id: UUID | null;
  album: string | null;
  album_id: UUID | null;
  /** YYYY-MM-DD, or YYYY when only the year is known. */
  release_date: string | null;
  date_precision: DatePrecision;
  reasons: InboxReason[];
}

/** A release group in the catalog that isn't in the library: shown beside the Radar, never in it. */
export interface RadarReleaseSuggestion extends ReleaseSummary {
  kind: "release";
  item_key: string;
  playable: false;
  why_unavailable: string;
  reasons: InboxReason[];
}

/** One of Discover's new releases that isn't in the library. */
export interface RadarRecordingSuggestion {
  kind: "recording";
  item_key: string;
  external_recording_id: UUID;
  title: string;
  artist_name: string | null;
  album: string | null;
  date: string | null;
  explicit: boolean | null;
  playable: false;
  why_unavailable: string;
  reasons: InboxReason[];
}

export type RadarSuggestion = RadarReleaseSuggestion | RadarRecordingSuggestion;

/** The settings the Radar uses: the person's, else the server's (`server`). */
export interface RadarSettings {
  enabled: boolean;
  size: number;
  age_days: number;
  refresh_hours: number;
  max_per_artist: number;
  explicit: boolean;
  owned_only: boolean;
  include_suggestions: boolean;
  exclude_played: boolean;
  exclude_rejected: boolean;
  snapshots: boolean;
  snapshot_weeks: number;
  personalization: boolean;
  /** Sonara plays only the library; music outside it can't play here (Spotify is metadata only). */
  external_playback: { available: boolean; reason: string };
  server: { size: number; age_days: number; refresh_hours: number; snapshot_weeks: number };
}

export interface RadarView {
  enabled: boolean;
  playlist_id: UUID | null;
  refreshed_at: string | null;
  next_refresh_at: string | null;
  entries: RadarEntry[];
  suggestions: RadarSuggestion[];
  settings: RadarSettings;
  /** What this Radar is built from. */
  reasons: InboxReason[];
}

export interface RadarSnapshot {
  playlist_id: UUID;
  name: string;
  created_at: string;
  entries: number;
  /** The first day of the snapshot's week (YYYY-MM-DD). */
  week: string;
}

// --- generated playlists ----------------------------------------------------------------------------------------------

export interface GeneratedPlaylistView {
  key: GeneratedPlaylistKey;
  label: string;
  description: string;
  enabled: boolean;
  playlist_id: UUID | null;
  refresh_hours: number | null;
  refreshed_at: string | null;
  available: boolean;
  /** Why it can't be generated on this server. */
  reason: string | null;
  distinct_recordings: boolean;
}

export interface GeneratedPlaylistChange {
  enabled: boolean;
  /** Turning off: keep it as an ordinary smart playlist (true), or delete it (false). */
  keep?: boolean;
  /** 1–720; null: the library's smart playlist refresh. */
  refresh_hours?: number | null;
  /** False lists every copy of a recording; null leaves it as it is. */
  distinct_recordings?: boolean | null;
}

// --- the Discovery Inbox ----------------------------------------------------------------------------------------------

export type InboxStateFilter = "open" | "snoozed" | "dismissed" | "ignored" | "done" | "all";
export type InboxSort = "chronological" | "relevance";

export interface InboxParams {
  kind?: InboxKind[];
  state?: InboxStateFilter;
  sort?: InboxSort;
  since?: string;
  artist_id?: UUID;
  /** Items about one release (Collections' review items name their release through the missing recording's edition). */
  release_group_id?: UUID;
  q?: string;
  limit?: number;
  cursor?: string | null;
}

export interface InboxPage {
  items: InboxItem[];
  next_cursor: string | null;
  /** Open items per kind, and `total`. */
  counts: Record<string, number>;
  /** Sources that couldn't answer (not built on this server, or failing): the rest still shows. */
  unavailable: string[];
}

export interface InboxActionResult {
  item_key: string;
  action: InboxAction;
  state: InboxState | null;
  result: Record<string, unknown>;
}

export interface InboxBulkResult {
  done: string[];
  failed: { key: string; error: string; message: string }[];
}

/** Decisions change only the item's state in the person's inbox; other actions call the service behind them. */
export const INBOX_DECISIONS = ["dismiss", "snooze", "ignore", "done", "restore"] as const;
export type InboxDecision = (typeof INBOX_DECISIONS)[number];
/** Actions the app does itself (open the item, play it): never sent to the server. */
export const IN_APP_ACTIONS: readonly InboxAction[] = ["play", "preview", "view_source", "adjust_profile"];

export function isDecision(action: InboxAction): action is InboxDecision {
  return (INBOX_DECISIONS as readonly string[]).includes(action);
}

export const discoveryKeys = {
  radar: [...watchKeys.radar, "view"] as const,
  snapshots: [...watchKeys.radar, "snapshots"] as const,
  generated: [...watchKeys.playlists, "generated"] as const,
  inbox: (params: InboxParams) => [...watchKeys.discoveries, "list", params] as const,
  item: (key: string) => [...watchKeys.discoveries, "item", key] as const,
};

export const radarApi = {
  get: () => api.get<RadarView>("/watch/radar"),
  refresh: () => api.post<RadarView>("/watch/radar/refresh"),
  snapshots: () => api.get<{ items: RadarSnapshot[] }>("/watch/radar/snapshots"),
};

export const generatedApi = {
  list: () => api.get<{ items: GeneratedPlaylistView[] }>("/watch/playlists/generated"),
  set: (key: GeneratedPlaylistKey, change: GeneratedPlaylistChange) => api.put<GeneratedPlaylistView>(`/watch/playlists/generated/${encodeURIComponent(key)}`, change),
  refresh: (key: GeneratedPlaylistKey) => api.post<GeneratedPlaylistView>(`/watch/playlists/generated/${encodeURIComponent(key)}/refresh`),
};

export const inboxApi = {
  list: (params: InboxParams = {}) => api.get<InboxPage>(`/watch/discoveries${watchQuery(params)}`),
  get: (key: string) => api.get<InboxItem>(`/watch/discoveries/${itemKeyPath(key)}`),
  /** A decision on one item (`snoozeUntil` for snooze, as an ISO time). */
  decide: (key: string, decision: InboxDecision, snoozeUntil?: string) =>
    api.post<InboxItem>(`/watch/discoveries/${itemKeyPath(key)}/${decision}`, decision === "snooze" ? { until: snoozeUntil } : undefined),
  approve: (key: string, params: Record<string, unknown> = {}) => api.post<InboxActionResult>(`/watch/discoveries/${itemKeyPath(key)}/approve`, { params }),
  /** One action on up to 100 items: which were done and which failed (and why). */
  bulk: (itemKeys: string[], action: InboxAction, params: Record<string, unknown> = {}, snoozeUntil?: string) =>
    api.post<InboxBulkResult>("/watch/discoveries/actions", { item_keys: itemKeys, action, params, ...(snoozeUntil ? { snooze_until: snoozeUntil } : {}) }),
};

/**
 * One action on one item: decisions and approvals have their own route, the rest go through the bulk route with one
 * key (a failure there comes back as an error with the server's message).
 */
export async function runInboxAction(key: string, action: InboxAction, params: Record<string, unknown> = {}, snoozeUntil?: string): Promise<void> {
  if (IN_APP_ACTIONS.includes(action)) throw new Error("This happens in the app: open the item.");
  if (isDecision(action)) {
    await inboxApi.decide(key, action, snoozeUntil);
    return;
  }
  if (action === "approve") {
    await inboxApi.approve(key, params);
    return;
  }
  const result = await inboxApi.bulk([key], action, params);
  const failure = result.failed[0];
  if (failure) throw new Error(failure.message || "Couldn’t do that.");
}

// --- labels -------------------------------------------------------------------------------------------------------------

export const INBOX_KIND_LABELS: Record<InboxKind, string> = {
  announcement: "Announcement",
  new_release: "New release",
  catalog_addition: "Added to the catalog",
  older_release: "Older release found",
  upcoming: "Upcoming",
  collaboration: "Collaboration",
  artist_proposal: "Artist to monitor",
  alternative_version: "Another version",
  search_match: "Search match",
  label_release: "Label release",
  music_video: "Music video",
  playlist_change: "Playlist change",
  acquisition_opportunity: "Can be acquired",
  approval: "Waiting for approval",
  monitoring_issue: "Monitoring problem",
};

export const INBOX_STATE_LABELS: Record<InboxStateFilter, string> = {
  open: "Open",
  snoozed: "Snoozed",
  dismissed: "Dismissed",
  ignored: "Ignored",
  done: "Done",
  all: "Everything",
};

/** Button text for each action the server can carry out (in-app ones are links the page draws itself). */
export const INBOX_ACTION_LABELS: Record<InboxAction, string> = {
  play: "Play",
  preview: "Preview",
  view_source: "View source",
  acquire: "Acquire",
  wishlist: "Add to Wishlist",
  add_to_playlist: "Add to playlist",
  monitor_artist: "Monitor artist",
  monitor_composition: "Monitor song",
  monitor_release: "Monitor release",
  remind: "Remind me",
  approve: "Approve",
  dismiss: "Dismiss",
  snooze: "Snooze",
  ignore: "Ignore",
  done: "Done",
  restore: "Restore",
  adjust_profile: "Adjust profile",
};

/** The inbox sources' names (the server's `unavailable` list) as people read them. */
export const INBOX_SOURCE_LABELS: Record<string, string> = {
  changes: "release changes",
  targets: "labels, searches and feeds",
  collaborations: "collaborations",
  videos: "music videos",
  playlists: "external playlists",
  schedule: "the release schedule",
  review: "acquisition opportunities and approvals",
};

export function sourceLabel(source: string): string {
  return INBOX_SOURCE_LABELS[source] ?? source.replace(/_/g, " ");
}

/** "release changes and music videos" */
export function joinLabels(labels: readonly string[]): string {
  if (labels.length <= 1) return labels[0] ?? "";
  return `${labels.slice(0, -1).join(", ")} and ${labels[labels.length - 1]}`;
}

export const GENERATED_GROUPS: { heading: string; keys: GeneratedPlaylistKey[] }[] = [
  { heading: "New music", keys: ["new_releases", "followed_artists", "monitored_artists", "this_week", "this_month", "unplayed_new_music"] },
  { heading: "Your library", keys: ["recently_added_releases", "newly_available_originals", "newly_completed_albums", "older_discoveries"] },
  { heading: "Versions", keys: ["new_covers", "new_remixes", "new_nightcore"] },
];

export const RELEVANCE_FACTOR_LABELS: Record<RelevanceFactor, { label: string; listening: boolean }> = {
  monitoring_priority: { label: "What you monitor", listening: false },
  artist_affinity: { label: "Artists you play", listening: true },
  listening_frequency: { label: "What you play lately", listening: true },
  favourites: { label: "Artists and songs you liked", listening: true },
  genres: { label: "Your most played genres", listening: true },
  version_preferences: { label: "Versions you prefer", listening: true },
  recency: { label: "How new it is", listening: false },
  match_confidence: { label: "How sure the match is", listening: false },
  collection_requirements: { label: "What your collections need", listening: false },
  source_reliability: { label: "How reliable the source is", listening: false },
  audio_quality: { label: "Audio quality", listening: false },
  storage_availability: { label: "Free storage space", listening: false },
};

/** The order the relevance weights are shown in (monitoring first: it decides the tier). */
export const RELEVANCE_ORDER: RelevanceFactor[] = [
  "monitoring_priority",
  "recency",
  "artist_affinity",
  "listening_frequency",
  "favourites",
  "genres",
  "version_preferences",
  "match_confidence",
  "collection_requirements",
  "source_reliability",
  "audio_quality",
  "storage_availability",
];

/** The server's default weights (`services/watch/relevance.DEFAULT_WEIGHTS`), used when the person set none. */
export const DEFAULT_RELEVANCE_WEIGHTS: Record<RelevanceFactor, number> = {
  artist_affinity: 1,
  listening_frequency: 1,
  favourites: 1,
  genres: 0.5,
  version_preferences: 0.5,
  recency: 1,
  monitoring_priority: 2,
  match_confidence: 1,
  collection_requirements: 1,
  source_reliability: 0.5,
  audio_quality: 0.5,
  storage_availability: 0.25,
};

// --- helpers ------------------------------------------------------------------------------------------------------------

/** "Because you follow Desert Lights and you play them often." from an item's reasons (their texts, in order). */
export function reasonSummary(reasons: readonly InboxReason[]): string | null {
  const texts = reasons.map((r) => r.text.trim()).filter(Boolean);
  return texts.length ? texts.join(" ") : null;
}

/** "3 December 2026", "2026" or null, from a date as the catalog gives it (YYYY, YYYY-MM or YYYY-MM-DD). */
export function formatReleaseDate(value: string | null | undefined): string | null {
  if (!value) return null;
  const [y, m, d] = value.split("-").map(Number);
  if (!y) return value;
  if (!m) return String(y);
  const date = new Date(Date.UTC(y, m - 1, d || 1));
  return date.toLocaleDateString("en-GB", { timeZone: "UTC", year: "numeric", month: "long", ...(d ? { day: "numeric" } : {}) });
}

export interface SnoozeChoice {
  key: "tomorrow" | "next_week" | "next_month" | "custom";
  label: string;
}

export const SNOOZE_CHOICES: SnoozeChoice[] = [
  { key: "tomorrow", label: "Until tomorrow" },
  { key: "next_week", label: "For a week" },
  { key: "next_month", label: "For a month" },
  { key: "custom", label: "Until a date…" },
];

/** When a snooze ends, as an ISO time: tomorrow and a custom day start at 08:00 local time. */
export function snoozeUntil(choice: SnoozeChoice["key"], now: Date = new Date(), customDay?: string): string | null {
  const at = new Date(now);
  if (choice === "custom") {
    if (!customDay || !/^\d{4}-\d{2}-\d{2}$/.test(customDay)) return null;
    const [y, m, d] = customDay.split("-").map(Number);
    const day = new Date(y, m - 1, d, 8, 0, 0, 0);
    return day.getTime() > now.getTime() ? day.toISOString() : null;
  }
  if (choice === "tomorrow") {
    at.setDate(at.getDate() + 1);
    at.setHours(8, 0, 0, 0);
  } else if (choice === "next_week") {
    at.setDate(at.getDate() + 7);
  } else {
    at.setMonth(at.getMonth() + 1);
  }
  return at.toISOString();
}

/** The latest day a snooze may end (the server allows up to 365 days ahead), as YYYY-MM-DD in local time. */
export function latestSnoozeDay(now: Date = new Date()): string {
  const at = new Date(now);
  at.setDate(at.getDate() + 364);
  return localDay(at);
}

export function localDay(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/**
 * Actions every selected item offers (bulk actions apply one action to all of them). "Add to playlist" is left out:
 * it needs a playlist, chosen on each item's card.
 */
export function commonActions(items: readonly Pick<InboxItem, "actions">[]): InboxAction[] {
  if (items.length === 0) return [];
  const [first, ...rest] = items;
  return first.actions.filter((a) => !IN_APP_ACTIONS.includes(a) && a !== "add_to_playlist" && rest.every((i) => i.actions.includes(a)));
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Where an item leads in the app, or null: the page its source names (Collections' review), its release, its
 * collection, the music videos, the watched playlist it's new in, or its artist.
 */
export function itemHref(item: Pick<InboxItem, "release_group_id" | "artist_id" | "music_video_id" | "collection_id" | "details" | "track_id">): string | null {
  const link = typeof item.details.link === "string" && item.details.link.startsWith("/") && !item.details.link.startsWith("//") ? item.details.link : null;
  if (link) return link;
  if (item.release_group_id) return `/watch/releases/${item.release_group_id}`;
  if (item.collection_id) return `/collections/${item.collection_id}`;
  if (item.music_video_id) return "/watch/videos";
  const subscription = item.details.subscription_id;
  if (typeof subscription === "string" && UUID.test(subscription)) return `/subscriptions/${subscription}`;
  if (item.artist_id) return `/artists/${item.artist_id}`;
  return null;
}

/** "Every 24 hours", "Every 7 days" */
export function refreshLabel(hours: number | null | undefined): string {
  if (!hours) return "When the library changes";
  if (hours % 24 === 0) {
    const days = hours / 24;
    return days === 1 ? "Every day" : `Every ${days} days`;
  }
  return hours === 1 ? "Every hour" : `Every ${hours} hours`;
}
