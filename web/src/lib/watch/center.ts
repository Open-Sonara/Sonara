/**
 * Sonara Watch (Phase 37), WX: the Watch center's client: the overview, the activity feed, the Monitored artists and
 * Monitored releases lists, the release detail page (WR's `GET /watch/releases/{id}`), and the actions those pages
 * take through their owners' routes (WE's follow and monitor routes, WD's Discovery Inbox actions, the wishlist).
 * Server: `services/watch/{overview,activity,monitored}.py` (docs/API.md "Overview, activity and preferences (WX)").
 * Keys live under `watchKeys` roots so real-time invalidations and the resync reach them. Not desktop-synced; no
 * `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { Permission, UUID } from "@/lib/api/types";
import type { AcquisitionMode, MonitoringMode } from "@/lib/collections/types";
import type { EffectiveSetting } from "@/lib/collections/monitoring";
import { itemKeyPath, watchKeys, watchQuery } from "./api";
import type { WatchPageKey } from "./nav";
import { WATCH_METRICS, type ChangeEventView, type ChangeType, type DateChange, type ReleaseSummary, type WatchAccepted, type WatchMetric } from "./types";

const enc = encodeURIComponent;

// --- shapes ---------------------------------------------------------------------------------------------------------

/** Whether this server checks catalogs at all. `local_only`: no monitoring, no request budget or no provider that
 * lists an artist's releases, so Watch works from the library and stored catalog data only. */
export interface CatalogState {
  monitoring_enabled: boolean;
  requests_per_day: number;
  /** Provider names that can list an artist's releases here. */
  providers: string[];
  local_only: boolean;
}

export interface WatchDashboard {
  widgets: WatchMetric[];
  hidden: WatchMetric[];
}

/** `monitoring_request_usage` when the engine reports it; other metrics are counts. */
export type MetricValue = number | { used?: number; limit?: number | null; [key: string]: unknown } | null;

export interface WatchOverview {
  metrics: Partial<Record<WatchMetric, MetricValue>>;
  /** Metrics whose part isn't built on this server (never shown as a zero). */
  unavailable: WatchMetric[];
  pages: WatchPageKey[];
  widgets: WatchDashboard;
  pinned: boolean;
  catalog: CatalogState;
}

export type ActivitySource = "history" | "change";

export interface ActivityEntry {
  id: UUID;
  source: ActivitySource;
  /** The history action or the change type. */
  kind: string;
  at: string;
  title: string;
  subtitle: string | null;
  count: number;
  release_group_id: UUID | null;
  artist_id: UUID | null;
  musicbrainz_artist_id: string | null;
  collection_id: UUID | null;
  details: Record<string, unknown>;
}

export interface ActivityFilters {
  kind?: string[];
  artist_id?: UUID | null;
  musicbrainz_artist_id?: string | null;
  release_group_id?: UUID | null;
  since?: string | null;
  until?: string | null;
}

export type PolicyKey = "mode" | "release_types" | "acquisition_mode" | "notify" | "refresh_interval_hours";

export interface WatchPolicy {
  mode?: EffectiveSetting<MonitoringMode>;
  release_types?: EffectiveSetting<string[]>;
  acquisition_mode?: EffectiveSetting<AcquisitionMode>;
  notify?: EffectiveSetting<boolean>;
  refresh_interval_hours?: EffectiveSetting<number>;
}

export interface ProfileBrief {
  id: UUID;
  name: string;
  official: boolean;
}

export type ArtistFilter = "all" | "followed" | "monitored" | "paused";
export type ReleaseFilter = "all" | "active" | "paused";

export interface MonitoredArtistView {
  follow_id: UUID;
  name: string;
  artist_id: UUID | null;
  musicbrainz_artist_id: string | null;
  in_library: boolean;
  artwork_url: string | null;
  followed: boolean;
  followed_at: string | null;
  /** The Collections mode; `disabled` = not monitored. */
  monitoring: MonitoringMode;
  state: "off" | "active" | "paused";
  paused_reason: "person" | "cap" | null;
  monitoring_started_at: string | null;
  profile: ProfileBrief | null;
  acquisition_mode: AcquisitionMode;
  /** Empty for artists only followed, and for people without collections.use. */
  policy: WatchPolicy;
  collection_id: UUID | null;
  completion: number | null;
  latest_release: ReleaseSummary | null;
  upcoming_release: ReleaseSummary | null;
  last_success_at: string | null;
  next_check_at: string | null;
  catalog_state: "none" | "pending" | "ok" | "error";
  last_error: string | null;
}

export interface MonitoredReleaseView {
  collection_id: UUID;
  name: string;
  kind: string;
  state: "active" | "paused";
  monitoring: MonitoringMode;
  acquisition_mode: AcquisitionMode;
  profile: ProfileBrief | null;
  policy: WatchPolicy;
  completion: number | null;
  eligible: number;
  satisfied: number;
  release_group_id: UUID | null;
  album_id: UUID | null;
  artist_id: UUID | null;
  artist_name: string | null;
  /** Null while no release group is known, or when content restrictions hide it. */
  release: ReleaseSummary | null;
  refreshed_at: string | null;
  last_success_at: string | null;
  next_check_at: string | null;
}

export interface MonitoredPage<T> {
  items: T[];
  next_cursor: string | null;
  catalog: CatalogState;
}

/** WR's release page data (`GET /watch/releases/{id}`): sections whose part isn't built are null. */
export interface ReleaseEditionView {
  id: UUID;
  title: string;
  format: string | null;
  country: string | null;
  date: string | null;
  date_precision: string;
  label: string | null;
  catalog_number: string | null;
  status: string | null;
  track_count: number | null;
  album_id: UUID | null;
  providers: string[];
}

export type TrackState = "owned" | "released" | "upcoming" | "requested" | "missing" | (string & {});

export interface TrackAvailabilityView {
  position: number;
  disc: number;
  title: string;
  recording_mbid: string | null;
  available_since: string | null;
  owned_track_id: UUID | null;
  missing_recording_id: UUID | null;
  state: TrackState;
}

export interface RegionAvailabilityView {
  region: string;
  state: string;
  available_from: string | null;
  providers: string[];
  edition_ids: UUID[];
  preferred: boolean;
}

export interface ReleaseDetailView {
  summary: ReleaseSummary;
  editions: ReleaseEditionView[];
  sources: { provider: string; external_id: string; checked_at: string | null }[];
  date_history: DateChange[];
  changes: ChangeEventView[];
  tracks: TrackAvailabilityView[];
  completion: { owned?: number; released?: number; total?: number; partial?: boolean } | null;
  collection_id: UUID | null;
  acquisition: { requested?: number; in_progress?: number; sources_available?: number } | null;
  quality: Record<string, unknown> | null;
  storage: Record<string, unknown> | null;
  regions?: RegionAvailabilityView[] | null;
}

// --- client ---------------------------------------------------------------------------------------------------------

export const centerApi = {
  overview: () => api.get<WatchOverview>("/watch/overview"),
  setWidgets: (body: WatchDashboard) => api.put<unknown>("/me/workspace/panels/watch_dashboard", body),
  activity: (filters: ActivityFilters & { limit?: number; cursor?: string | null }) => api.get<{ items: ActivityEntry[]; next_cursor: string | null }>(`/watch/activity${watchQuery(filters)}`),
  artists: (params: { filter?: ArtistFilter; q?: string; artist_id?: UUID; musicbrainz_artist_id?: string; limit?: number; cursor?: string | null }) =>
    api.get<MonitoredPage<MonitoredArtistView>>(`/watch/monitoring/artists${watchQuery(params)}`),
  releases: (params: { filter?: ReleaseFilter; q?: string; limit?: number; cursor?: string | null }) => api.get<MonitoredPage<MonitoredReleaseView>>(`/watch/monitoring/releases${watchQuery(params)}`),
  /** WR's release page data. */
  release: (id: UUID) => api.get<ReleaseDetailView>(`/watch/releases/${enc(id)}`),
  /** WR: the release group of a local album (the album page's link to the release page). */
  releaseOfAlbum: (albumId: UUID) => api.get<{ items: ReleaseSummary[]; next_cursor: string | null }>(`/watch/releases${watchQuery({ album_id: albumId, limit: 1 })}`),
};

/** WE's routes for a follow (any artist, in the library or not) and a monitored release group. */
export const followApi = {
  pause: (followId: UUID) => api.post<unknown>(`/watch/artists/${enc(followId)}/pause`),
  resume: (followId: UUID) => api.post<unknown>(`/watch/artists/${enc(followId)}/resume`),
  refresh: (followId: UUID) => api.post<WatchAccepted>(`/watch/artists/${enc(followId)}/refresh`),
  /** `monitoring.mode` `disabled` stops monitoring (the follow stays); `profile_id` changes the profile. */
  update: (followId: UUID, body: { followed?: boolean; notify?: boolean; monitoring?: { mode?: MonitoringMode; profile_id?: UUID | null } }) =>
    api.patch<unknown>(`/watch/artists/${enc(followId)}`, body),
  /** Stop following and monitoring; nothing acquired is removed. */
  remove: (followId: UUID) => api.delete<void>(`/watch/artists/${enc(followId)}`),
  monitorRelease: (releaseGroupId: UUID) => api.post<unknown>(`/watch/releases/${enc(releaseGroupId)}/monitor`, {}),
  pauseRelease: (releaseGroupId: UUID) => api.post<unknown>(`/watch/releases/${enc(releaseGroupId)}/pause`),
  resumeRelease: (releaseGroupId: UUID) => api.post<unknown>(`/watch/releases/${enc(releaseGroupId)}/resume`),
  refreshRelease: (releaseGroupId: UUID) => api.post<WatchAccepted>(`/watch/releases/${enc(releaseGroupId)}/refresh`),
  stopRelease: (releaseGroupId: UUID) => api.delete<void>(`/watch/releases/${enc(releaseGroupId)}/monitor`),
};

/** WD's Discovery Inbox actions on a release (`rg:<id>`), and the wishlist for a missing track. */
export const releaseActionsApi = {
  approve: (releaseGroupId: UUID) => api.post<unknown>(`/watch/discoveries/${itemKeyPath(`rg:${releaseGroupId}`)}/approve`, { params: {} }),
  dismiss: (releaseGroupId: UUID) => api.post<unknown>(`/watch/discoveries/${itemKeyPath(`rg:${releaseGroupId}`)}/dismiss`),
  wishlist: (body: { title: string; artists: string[]; album?: string | null }) => api.post<unknown>("/me/wishlist", body),
};

export const centerKeys = {
  overview: watchKeys.overview,
  activity: (filters: ActivityFilters) => [...watchKeys.activity, filters] as const,
  artists: (params: object) => [...watchKeys.artists, "monitoring", params] as const,
  artistPolicy: (artistId: UUID) => [...watchKeys.artists, "monitoring", "artist", artistId] as const,
  releases: (params: object) => [...watchKeys.releases, "monitoring", params] as const,
  release: watchKeys.release,
  releaseOfAlbum: (albumId: UUID) => [...watchKeys.releases, "album", albumId] as const,
};

// --- words and helpers ----------------------------------------------------------------------------------------------

/** The overview's widgets in the person's order, unknown keys dropped and new ones appended (as the panel stores). */
export function orderedMetrics(dashboard: Partial<WatchDashboard> | null | undefined): WatchMetric[] {
  const known = new Set<string>(WATCH_METRICS);
  const order = (dashboard?.widgets ?? []).filter((w): w is WatchMetric => known.has(w));
  return [...order, ...WATCH_METRICS.filter((w) => !order.includes(w))];
}

/** The widgets shown: in order, without hidden ones and without metrics this server can't compute. */
export function shownMetrics(overview: Pick<WatchOverview, "widgets" | "metrics">): WatchMetric[] {
  const hidden = new Set(overview.widgets?.hidden ?? []);
  return orderedMetrics(overview.widgets).filter((m) => !hidden.has(m) && m in overview.metrics);
}

/** Move a widget one place (the order the panel stores, every widget included). */
export function moveMetric(order: readonly WatchMetric[], id: WatchMetric, by: -1 | 1): WatchMetric[] {
  const list = orderedMetrics({ widgets: [...order] });
  const from = list.indexOf(id);
  const to = from + by;
  if (from < 0 || to < 0 || to >= list.length) return list;
  [list[from], list[to]] = [list[to], list[from]];
  return list;
}

/** A metric's value as text: counts with separators, request usage as "used of limit". */
export function metricText(value: MetricValue | undefined): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") return value.toLocaleString("en-US");
  const used = typeof value.used === "number" ? value.used : null;
  const limit = typeof value.limit === "number" ? value.limit : null;
  if (used !== null && limit !== null) return `${used.toLocaleString("en-US")} of ${limit.toLocaleString("en-US")}`;
  if (used !== null) return used.toLocaleString("en-US");
  return "—";
}

/** Where each metric leads (a built page, or a page outside Watch), or null. */
export const METRIC_LINKS: Partial<Record<WatchMetric, { page?: WatchPageKey; href: string; permission?: Permission }>> = {
  monitored_artists: { page: "artists", href: "/watch/artists" },
  upcoming_releases: { page: "upcoming", href: "/watch/upcoming" },
  releases_this_week: { page: "calendar", href: "/watch/calendar" },
  newly_discovered_recordings: { page: "inbox", href: "/watch/inbox" },
  pending_approvals: { href: "/collections/review", permission: "collections.use" },
  acquisition_opportunities: { href: "/collections/missing", permission: "collections.use" },
  temporary_quality_fallbacks: { href: "/quality", permission: "quality.use" },
  provider_failures: { page: "providers", href: "/watch/providers", permission: "collections.use" },
};

export const ACTIVITY_SOURCE_LABELS: Record<ActivitySource, string> = { history: "Your activity", change: "Catalog change" };

/** Groups of kinds for the activity filter (history actions and change types; the server validates them). */
export const ACTIVITY_KIND_GROUPS: { key: string; label: string; kinds: string[] }[] = [
  { key: "releases", label: "Releases", kinds: ["release_announced", "release_date_changed", "release_delayed", "release_cancelled", "release_available", "older_release_discovered", "release_discovered", "addition", "lifecycle", "announcement", "version"] },
  { key: "following", label: "Following and monitoring", kinds: ["followed", "unfollowed", "monitoring_paused", "monitoring_resumed", "artist_monitored", "artist_unmonitored", "enrolled", "enrollment_proposed", "quota_reached", "paused", "resumed"] },
  { key: "targets", label: "Labels, credits and searches", kinds: ["target_created", "target_updated", "target_paused", "target_resumed", "target_archived", "target_matched", "collaboration_discovered", "collaboration"] },
  { key: "media", label: "Videos and playlists", kinds: ["video_discovered", "playlist_changed", "video"] },
  { key: "reminders", label: "Reminders", kinds: ["reminder_created", "reminder_sent", "reminder_rescheduled", "reminder_cancelled"] },
  { key: "catalog", label: "Catalog corrections", kinds: ["update", "removal", "correction"] },
];

export function activityKinds(group: string | null | undefined): string[] {
  return ACTIVITY_KIND_GROUPS.find((g) => g.key === group)?.kinds ?? [];
}

const CHANGE_FIELD_LABELS: Record<string, string> = { lifecycle: "Status", date: "Date", first_release_date: "Date", title: "Title", primary_type: "Type", label: "Label" };

/** "Date: March 2027 → 12 March 2027" for a change with old and new values, or null. */
export function changeDetailText(entry: Pick<ActivityEntry, "details">): string | null {
  const field = typeof entry.details.field === "string" ? entry.details.field : null;
  const show = (v: unknown) => (v === null || v === undefined || v === "" ? "none" : typeof v === "object" ? null : String(v));
  const before = show(entry.details.old_value);
  const after = show(entry.details.new_value);
  if (!field || before === null || after === null || !("new_value" in entry.details)) return null;
  return `${CHANGE_FIELD_LABELS[field] ?? field.replace(/_/g, " ")}: ${before} → ${after}`;
}

export const CHANGE_TYPE_LABELS: Record<ChangeType, string> = {
  addition: "Added to the catalog",
  update: "Catalog details changed",
  removal: "Removed from the catalog",
  correction: "Catalog corrected",
  lifecycle: "Release status changed",
  announcement: "Announcement (unconfirmed)",
  collaboration: "Collaboration found",
  video: "Music video found",
  version: "New version found",
};

export const TRACK_STATE_LABELS: Record<string, string> = {
  owned: "In your library",
  released: "Released, not in your library",
  upcoming: "Not released yet",
  requested: "Requested",
  missing: "Missing",
};

/** Policy rows in the order the pages show them. */
export const POLICY_ROWS: { key: PolicyKey; label: string }[] = [
  { key: "mode", label: "Mode" },
  { key: "release_types", label: "Release types" },
  { key: "acquisition_mode", label: "Acquisition" },
  { key: "notify", label: "Notifications" },
  { key: "refresh_interval_hours", label: "Catalog checks" },
];

/** "Every 7 days", "Every 12 hours". */
export function intervalText(hours: number): string {
  if (hours % 24 === 0) {
    const days = hours / 24;
    return days === 1 ? "Every day" : `Every ${days} days`;
  }
  return hours === 1 ? "Every hour" : `Every ${hours} hours`;
}

/** Turns an ISO date (YYYY-MM-DD from a date input) into the start or end of that day in UTC, for since/until. */
export function dayBound(day: string | null | undefined, end: boolean): string | null {
  if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return null;
  return end ? `${day}T23:59:59.999Z` : `${day}T00:00:00Z`;
}

// --- settings -------------------------------------------------------------------------------------------------------

/** The `watch` settings group's keys the Server section edits (the rest belong to other sections). */
export interface WatchServerSettings {
  release_retry_hours: number[];
  change_events_days: number;
  ledger_days: number;
  inbox_state_days: number;
  usage_days: number;
  [key: string]: unknown;
}

/** `PUT /settings/watch` replaces the whole group: always read, merge your keys and write the whole object. */
export const watchSettingsApi = {
  get: () => api.get<WatchServerSettings>("/settings/watch"),
  save: async (changes: Partial<WatchServerSettings>) => {
    const current = await api.get<WatchServerSettings>("/settings/watch");
    return api.put<WatchServerSettings>("/settings/watch", { ...current, ...changes });
  },
};

export const watchSettingsKey = ["settings", "watch"] as const;

/** "1, 6, 24, 72" → [1, 6, 24, 72]; null when a value isn't a whole number. */
export function parseHours(text: string): number[] | null {
  const parts = text.split(/[\s,;]+/).filter(Boolean);
  if (parts.length === 0) return null;
  const values = parts.map((p) => (/^\d+$/.test(p) ? Number(p) : Number.NaN));
  return values.some((v) => Number.isNaN(v)) ? null : values;
}

/** "de, US fr" → ["de", "US", "fr"] (the server normalises the case and checks each code). */
export function parseCodes(text: string): string[] {
  return text
    .split(/[\s,;]+/)
    .map((p) => p.trim())
    .filter(Boolean);
}
