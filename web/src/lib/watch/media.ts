/**
 * Sonara Watch (Phase 37), WM: the client for music videos (videos discovered for you, the YouTube channels you watch)
 * and external playlists (your playlist subscriptions as Watch follows them), with the labels and helpers the pages
 * share. Query keys live under `watchKeys.videos`, `watchKeys.targets` and `watchKeys.playlists`, so the real-time
 * handler's resync refreshes them. Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { watchKeys, watchQuery } from "./api";
import type { TargetView, WatchPage } from "./types";

// --- music videos ---------------------------------------------------------------------------------------------------

export const VIDEO_KINDS = ["official", "lyric", "acoustic", "live", "visualizer", "alternate"] as const;
export type VideoKind = (typeof VIDEO_KINDS)[number];
export const VIDEO_EXCLUSIONS = ["short", "interview", "promo", "teaser", "reaction"] as const;
export type VideoExclusion = (typeof VIDEO_EXCLUSIONS)[number];
export const VIDEO_POLICIES = ["notify", "external", "wishlist", "acquire", "replicate"] as const;
export type VideoPolicy = (typeof VIDEO_POLICIES)[number];
export const VIDEO_STATES = ["new", "notified", "external", "wishlisted", "acquiring", "acquired", "deferred", "dismissed"] as const;
export type VideoState = (typeof VIDEO_STATES)[number];
export type VideoAction = "view_source" | "link" | "unlink" | "wishlist" | "acquire" | "dismiss";

export const VIDEO_KIND_LABELS: Record<VideoKind, string> = {
  official: "Official video",
  lyric: "Lyric video",
  acoustic: "Acoustic",
  live: "Live",
  visualizer: "Visualizer",
  alternate: "Alternate version",
};

export const VIDEO_EXCLUSION_LABELS: Record<VideoExclusion, string> = {
  short: "Shorts",
  interview: "Interviews",
  promo: "Promos and behind the scenes",
  teaser: "Teasers and trailers",
  reaction: "Reactions",
};

export const VIDEO_POLICY_INFO: Record<VideoPolicy, { label: string; description: string; acquires: boolean }> = {
  notify: { label: "Tell me", description: "A notification for each new video.", acquires: false },
  external: { label: "List it to watch on YouTube", description: "Listed here and played on YouTube. Nothing is downloaded.", acquires: false },
  wishlist: { label: "Save it for later", description: "Kept on this page as saved for later. Nothing is downloaded.", acquires: false },
  acquire: {
    label: "Download a copy",
    description: "Only the kinds you choose (official videos when you choose none), never every upload, within the video storage limits. YouTube has to be authorized for downloads.",
    acquires: true,
  },
  replicate: {
    label: "Download a copy and replicate it",
    description: "Like downloading a copy; the server’s Storage rules then copy it to another location. Needs a Storage rule that copies new videos.",
    acquires: true,
  },
};

export const VIDEO_STATE_INFO: Record<VideoState, { label: string; tone: "good" | "warning" | "bad" | "neutral" }> = {
  new: { label: "New", tone: "neutral" },
  notified: { label: "Notified", tone: "neutral" },
  external: { label: "To watch on YouTube", tone: "neutral" },
  wishlisted: { label: "Saved for later", tone: "neutral" },
  acquiring: { label: "Downloading", tone: "warning" },
  acquired: { label: "Downloaded", tone: "good" },
  deferred: { label: "Waiting", tone: "warning" },
  dismissed: { label: "Dismissed", tone: "neutral" },
};

/** A music video discovered for you (`GET /watch/videos`). Dated by when Sonara found it, never a release date. */
export interface WatchVideo {
  id: UUID;
  title: string;
  channel: string | null;
  kind: VideoKind | null;
  duration: number | null;
  discovered_at: string;
  dated_by: "discovery";
  artist_id: UUID | null;
  track_ids: UUID[];
  link_statuses: Record<string, "confirmed" | "suggested">;
  policy: VideoPolicy | null;
  state: VideoState | null;
  source: string | null;
  origin: "channel" | "artist" | null;
  target_id: UUID | null;
  message: string | null;
  url: string | null;
  actions: VideoAction[];
}

export interface VideoListParams {
  kind?: VideoKind | "unclassified";
  state?: VideoState | "open" | "all";
  artist_id?: UUID;
  limit?: number;
  cursor?: string | null;
}

/** A watched channel's filters (validated by the server; unknown keys are refused). */
export interface ChannelFilters {
  kinds?: VideoKind[];
  exclude?: VideoExclusion[];
  exclude_words?: string[];
  min_duration?: number;
  max_duration?: number;
  policy?: VideoPolicy;
}

export interface NewChannel {
  channel_url: string;
  filters: ChannelFilters;
}

/** "Official video, lyric video" — what a channel keeps; empty: any kind. */
export function kindsSummary(kinds: readonly string[] | undefined): string {
  const known = (kinds ?? []).filter((k): k is VideoKind => (VIDEO_KINDS as readonly string[]).includes(k));
  if (known.length === 0) return "Any kind";
  return known.map((k, i) => (i === 0 ? VIDEO_KIND_LABELS[k] : VIDEO_KIND_LABELS[k].toLowerCase())).join(", ");
}

/** The policy a channel target applies (its filters'; otherwise your monitoring profile decides). */
export function channelPolicy(target: Pick<TargetView, "filters">): VideoPolicy | null {
  const policy = target.filters?.policy;
  return typeof policy === "string" && (VIDEO_POLICIES as readonly string[]).includes(policy) ? (policy as VideoPolicy) : null;
}

/** The channel's page on YouTube (channel targets reference the channel id). */
export function channelPageUrl(target: Pick<TargetView, "reference">): string {
  return `https://www.youtube.com/channel/${encodeURIComponent(target.reference.external_id)}`;
}

/** Whether something looks like a YouTube channel link or id (the server checks it and reads the feed). */
export function looksLikeChannel(text: string): boolean {
  const value = text.trim();
  if (/^UC[A-Za-z0-9_-]{22}$/.test(value)) return true;
  try {
    const url = new URL(value);
    const host = url.hostname.replace(/^(www|m)\./, "");
    if (host !== "youtube.com") return false;
    return /^\/(channel\/UC[A-Za-z0-9_-]{22}|@[^/]+|c\/[^/]+|user\/[^/]+)\/?/.test(url.pathname);
  } catch {
    return false;
  }
}

export const videosApi = {
  list: (params: VideoListParams = {}) => api.get<WatchPage<WatchVideo>>(`/watch/videos${watchQuery(params)}`),
  act: (id: UUID, action: Exclude<VideoAction, "view_source">, params: Record<string, unknown> = {}) =>
    api.post<WatchVideo>(`/watch/videos/${encodeURIComponent(id)}/action`, { action, params }),
};

/** Channels are monitoring targets of kind `channel` (`/watch/targets`, `collections.use`). */
export const channelsApi = {
  list: () => api.get<WatchPage<TargetView>>(`/watch/targets${watchQuery({ kind: "channel", limit: 200 })}`),
  create: (body: NewChannel) => {
    const subject = /^UC[A-Za-z0-9_-]{22}$/.test(body.channel_url.trim()) ? { channel_id: body.channel_url.trim() } : { channel_url: body.channel_url.trim() };
    return api.post<TargetView>("/watch/targets", { kind: "channel", subject, filters: body.filters });
  },
  /** Stop watching (archived; nothing found or downloaded is removed). */
  remove: (id: UUID) => api.delete<void>(`/watch/targets/${encodeURIComponent(id)}`),
};

// --- external playlists ---------------------------------------------------------------------------------------------

export const PLAYLIST_CHANGE_KINDS = ["added", "removed", "reordered", "newly_available", "metadata_changed", "replaced"] as const;
export type PlaylistChangeKind = (typeof PLAYLIST_CHANGE_KINDS)[number];
export type PlaylistAcquisitionMode = "none" | "manual_approval" | "wishlist" | "automatic";
export type PlaylistBehaviour = "notify" | "import" | "sync" | "wishlist" | "acquire" | "discovery_playlist";

/** A playlist subscription as Watch shows it (`GET /watch/playlists/external`). */
export interface WatchedPlaylist {
  subscription_id: UUID;
  name: string;
  provider: string;
  source_url: string | null;
  entries: number;
  mode: string;
  enabled: boolean;
  notify_changes: boolean;
  acquisition_mode: PlaylistAcquisitionMode;
  acquisition_origin: "subscription" | "watch";
  removal_policy: "unlink" | "keep";
  playlist_id: UUID | null;
  playlist_name: string | null;
  syncs_into_own_playlist: boolean;
  discovery_playlist_id: UUID | null;
  discovery_playlist_name: string | null;
  last_synced_at: string | null;
  last_changes: Partial<Record<PlaylistChangeKind, number>>;
  last_error: string | null;
  available: boolean;
  limits: string | null;
  behaviours: PlaylistBehaviour[];
}

export interface WatchedPlaylistPatch {
  notify_changes?: boolean;
  acquisition_mode?: PlaylistAcquisitionMode;
  discovery_playlist?: boolean;
  playlist_id?: UUID | null;
}

export interface PlaylistChangeItem {
  kind: PlaylistChangeKind;
  entry_id?: string | null;
  title?: string;
  artist?: string | null;
  position?: number | null;
  old_title?: string;
  old_entry_id?: string;
  field?: string;
  count?: number;
}

/** One sync run's changes (`GET /watch/playlists/external/{id}/changes`). */
export interface PlaylistChange {
  run_id: UUID;
  at: string;
  counts: Record<PlaylistChangeKind, number>;
  items: PlaylistChangeItem[];
  state: "completed" | "failed";
  trigger: string | null;
  error: string | null;
  availability: "unavailable" | "available_again" | null;
}

export const PLAYLIST_ACQUISITION_INFO: Record<PlaylistAcquisitionMode, { label: string; description: string; downloads: boolean }> = {
  none: { label: "Don’t download", description: "Songs you don’t have stay as unavailable slots.", downloads: false },
  wishlist: { label: "Add them to my wishlist", description: "Songs you don’t have go to your wishlist (at most 50 per sync). Nothing is downloaded.", downloads: false },
  manual_approval: { label: "Ask me first", description: "Missing songs wait in Downloads until someone with approval rights accepts them.", downloads: true },
  automatic: {
    label: "Download automatically",
    description: "From authorized sources, within the automatic acquisition limit; what has to wait is tried again at the next sync.",
    downloads: true,
  },
};

const CHANGE_PHRASES: Record<PlaylistChangeKind, string> = {
  added: "{n} added",
  removed: "{n} removed",
  reordered: "{n} moved",
  newly_available: "{n} available again",
  metadata_changed: "{n} edited",
  replaced: "{n} replaced",
};

/** "2 added, 1 removed" (the server's wording); empty when nothing changed. */
export function changeSummary(counts: Partial<Record<PlaylistChangeKind, number>> | null | undefined): string {
  if (!counts) return "";
  return PLAYLIST_CHANGE_KINDS.filter((k) => (counts[k] ?? 0) > 0)
    .map((k) => CHANGE_PHRASES[k].replace("{n}", String(counts[k])))
    .join(", ");
}

function quoted(text: string | undefined | null): string {
  return `“${text ?? ""}”`;
}

/** One line for a change: "Added “Afterglow” by Nova Lines", "“Low Tide” replaced by “Paper Boats”" … */
export function describeChange(item: PlaylistChangeItem): string {
  const by = item.artist ? ` by ${item.artist}` : "";
  switch (item.kind) {
    case "added":
      return `Added ${quoted(item.title)}${by}`;
    case "removed":
      return `Removed ${quoted(item.title)}${by}`;
    case "replaced":
      return `${quoted(item.old_title)} replaced by ${quoted(item.title)}${by}`;
    case "newly_available":
      return `${quoted(item.title)}${by} is available again`;
    case "reordered":
      return `${item.count ?? 0} moved`;
    case "metadata_changed":
      if (item.field === "playlist_title") return `Playlist renamed from ${quoted(item.old_title)} to ${quoted(item.title)}`;
      return `${quoted(item.old_title)} is now ${quoted(item.title)}${by}`;
  }
}

/** How a provider is named on these pages. */
export function providerLabel(provider: string): string {
  const names: Record<string, string> = {
    youtube: "YouTube",
    spotify: "Spotify",
    deezer: "Deezer",
    tidal: "TIDAL",
    soundcloud: "SoundCloud",
    jamendo: "Jamendo",
    internet_archive: "Internet Archive",
    feeds: "Feed",
  };
  return names[provider] ?? provider;
}

export const externalPlaylistsApi = {
  list: (cursor?: string | null) => api.get<WatchPage<WatchedPlaylist> & { watched?: WatchedPlaylistUsage }>(`/watch/playlists/external${watchQuery({ limit: 100, cursor })}`),
  update: (id: UUID, changes: WatchedPlaylistPatch) => api.patch<WatchedPlaylist>(`/watch/playlists/external/${encodeURIComponent(id)}`, changes),
  changes: (id: UUID, cursor?: string | null) =>
    api.get<WatchPage<PlaylistChange>>(`/watch/playlists/external/${encodeURIComponent(id)}/changes${watchQuery({ limit: 20, cursor })}`),
};

/** The `watch` settings group keys WM edits (read-modify-write: `PUT /settings/watch` replaces the whole group). */
export interface MediaServerSettings {
  channel_feeds_enabled: boolean;
  max_channels_per_user: number;
  /** External playlists each person may have Watch act on (notifications, a playlist of new finds, the wishlist or downloads chosen in Watch). */
  max_monitored_playlists_per_user: number;
}

/** The person's external playlists Watch acts on, and the server's cap (`watched` on the list's answer). */
export interface WatchedPlaylistUsage {
  count: number;
  maximum: number;
}

export const watchSettingsApi = {
  get: () => api.get<Record<string, unknown>>("/settings/watch"),
  /** Merge WM's keys into the current group and save the whole group. */
  saveMedia: async (changes: Partial<MediaServerSettings>) => {
    const current = await api.get<Record<string, unknown>>("/settings/watch");
    return api.put<Record<string, unknown>>("/settings/watch", { ...current, ...changes });
  },
};

export const mediaKeys = {
  videos: (params: VideoListParams) => [...watchKeys.videos, "list", params] as const,
  channels: [...watchKeys.targets, "channel"] as const,
  playlists: [...watchKeys.playlists, "external"] as const,
  changes: (id: UUID) => [...watchKeys.playlists, "external", id, "changes"] as const,
  settings: ["settings", "watch"] as const,
};
