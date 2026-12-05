/**
 * Sonara Watch (Phase 37), WE: the engine's client — following and monitoring artists by catalog identity (follow and
 * monitor are independent), monitored releases owned or not, pausing, refreshes, provider status and usage, and
 * automatic enrollment previews (server: `api/v1/watch_engine.py`). Keys live under `watchKeys` so the real-time
 * handler's refreshes reach them. Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type { MonitorInput } from "@/lib/collections/monitoring";
import type { Collection, MonitoringMode } from "@/lib/collections/types";
import { watchKeys, watchQuery } from "./api";
import type { ProviderStatus, WatchAccepted, WatchPage } from "./types";

export type MonitoringState = "off" | "active" | "paused";

/** A person's `followed_artists` row as Watch shows it (`id` is the follow id in routes). */
export interface FollowView {
  id: UUID;
  name: string;
  artist_id: UUID | null;
  musicbrainz_artist_id: UUID | null;
  provider: string | null;
  external_id: string | null;
  artwork_url: string | null;
  in_library: boolean;
  followed: boolean;
  followed_at: string | null;
  notify: boolean;
  /** The Collections mode; `disabled` = not monitored. */
  monitoring: MonitoringMode | "disabled";
  monitoring_state: MonitoringState;
  monitoring_paused_reason: "person" | "cap" | null;
  monitoring_started_at: string | null;
  profile_id: UUID | null;
  collection_id: UUID | null;
  acquisition_mode: string;
  last_checked_at: string | null;
  next_check_at: string | null;
}

/** Who to follow or monitor: a library artist, a MusicBrainz artist or a service's artist (`name` outside the library). */
export interface ArtistIdentity {
  artist_id?: UUID;
  musicbrainz_artist_id?: UUID;
  provider?: string;
  external_id?: string;
  name?: string;
}

export interface FollowInput extends ArtistIdentity {
  /** False with `monitor`: monitor without following. */
  follow?: boolean;
  monitor?: MonitorInput | null;
}

export interface FollowPatch {
  followed?: boolean;
  notify?: boolean;
  monitoring?: MonitorInput;
}

export interface FollowFilters {
  followed?: boolean;
  monitored?: boolean;
  paused?: boolean;
  q?: string;
  artist_id?: UUID;
  musicbrainz_artist_id?: UUID;
  limit?: number;
  cursor?: string | null;
}

/** `GET /watch/releases/{id}/monitoring`. */
export interface ReleaseMonitoring {
  release_group_id: UUID;
  title: string;
  monitored: boolean;
  collection_id: UUID | null;
  mode: MonitoringMode | null;
  state: "active" | "paused" | "archived" | null;
  acquisition_mode: string | null;
  preferred_edition_id: UUID | null;
  /** An artist the person monitors whose monitoring includes this release. */
  covered_by: { followed_artist_id: UUID; name: string; paused: boolean } | null;
  has_catalog_identity: boolean;
  last_checked_at: string | null;
  next_check_at: string | null;
  last_error: string | null;
  server: { monitoring_enabled: boolean; max_monitored_releases_per_user: number; monitored_releases: number };
}

export interface ReleaseMonitorInput {
  preferred_edition_id?: UUID | null;
  mode?: MonitoringMode;
  acquisition_mode?: string;
  profile_id?: UUID | null;
}

export interface ProviderUsageRow {
  provider: string;
  day: string;
  requests: number;
  errors: number;
  throttled: number;
  blocked_until: string | null;
  cap: number | null;
}

export type EnrollmentAction = "enroll" | "propose" | "over_limit";

export interface EnrollmentCandidate {
  artist_id: UUID | null;
  musicbrainz_artist_id: UUID | null;
  name: string;
  rule: string;
  reason: string;
  action: EnrollmentAction;
}

/** Automatic enrollment's rules added by Sonara Watch (the rest are Collections' and keep their page). */
export interface WatchEnrollmentRules {
  top_artists: number | null;
  min_minutes: number | null;
  followed: boolean;
  recommendations: boolean;
}

const enc = encodeURIComponent;

export const engineKeys = {
  artists: (filters: FollowFilters = {}) => [...watchKeys.artists, "list", filters] as const,
  artist: (artistId: UUID) => [...watchKeys.artists, "artist", artistId] as const,
  release: (releaseGroupId: UUID) => [...watchKeys.releases, "monitoring", releaseGroupId] as const,
  providers: watchKeys.providers,
  usage: (days: number) => [...watchKeys.providers, "usage", days] as const,
  candidates: [...watchKeys.artists, "enrollment-candidates"] as const,
};

export const engineApi = {
  artists: (filters: FollowFilters = {}) => api.get<WatchPage<FollowView>>(`/watch/artists${watchQuery(filters)}`),
  /** The person's row for one library artist (none when they neither follow nor monitor it). */
  artistRow: async (artistId: UUID): Promise<FollowView | null> => (await api.get<WatchPage<FollowView>>(`/watch/artists${watchQuery({ artist_id: artistId, limit: 1 })}`)).items[0] ?? null,
  follow: (body: FollowInput) => api.post<FollowView>("/watch/artists", body),
  update: (id: UUID, body: FollowPatch) => api.patch<FollowView>(`/watch/artists/${enc(id)}`, body),
  remove: (id: UUID) => api.delete<void>(`/watch/artists/${enc(id)}`),
  pause: (id: UUID) => api.post<FollowView>(`/watch/artists/${enc(id)}/pause`),
  resume: (id: UUID) => api.post<FollowView>(`/watch/artists/${enc(id)}/resume`),
  refresh: (id: UUID) => api.post<WatchAccepted>(`/watch/artists/${enc(id)}/refresh`),
  release: (id: UUID) => api.get<ReleaseMonitoring>(`/watch/releases/${enc(id)}/monitoring`),
  monitorRelease: (id: UUID, body: ReleaseMonitorInput = {}) => api.post<Collection>(`/watch/releases/${enc(id)}/monitor`, body),
  unmonitorRelease: (id: UUID) => api.delete<void>(`/watch/releases/${enc(id)}/monitor`),
  pauseRelease: (id: UUID) => api.post<Collection>(`/watch/releases/${enc(id)}/pause`),
  resumeRelease: (id: UUID) => api.post<Collection>(`/watch/releases/${enc(id)}/resume`),
  refreshRelease: (id: UUID) => api.post<WatchAccepted>(`/watch/releases/${enc(id)}/refresh`),
  providers: () => api.get<{ items: ProviderStatus[] }>("/watch/providers"),
  usage: (days = 7) => api.get<{ items: ProviderUsageRow[] }>(`/watch/provider-usage${watchQuery({ days })}`),
  candidates: (limit = 50) => api.get<{ items: EnrollmentCandidate[] }>(`/watch/enrollment/candidates${watchQuery({ limit })}`),
};

// --- words -------------------------------------------------------------------------------------------------------

export const HEALTH_LABELS: Record<ProviderStatus["health"], string> = {
  ok: "Working",
  degraded: "Some errors today",
  failing: "Failing",
  blocked: "Paused after rate limiting",
  unused: "Not used yet",
};

export const HEALTH_TONES: Record<ProviderStatus["health"], "good" | "warning" | "bad" | "neutral"> = {
  ok: "good",
  degraded: "warning",
  failing: "bad",
  blocked: "warning",
  unused: "neutral",
};

export const CAPABILITY_LABELS: Record<string, string> = {
  "*": "Everything",
  artist_discography: "Artist discographies",
  release_groups: "Releases and their editions",
  release_tracklists: "Tracklists",
  upcoming_releases: "Announced releases",
  catalog_changes: "Changes since the last check",
  release_availability: "Availability",
  regional_availability: "Availability by country",
  event_notifications: "Notifications from the service",
  label_releases: "Label releases",
  catalog_search: "Catalog search",
  music_videos: "Music videos",
  playlist_import: "Playlist import",
  playlist_sync: "Playlist sync",
  watch_targets: "Monitoring targets",
};

export function capabilityLabel(capability: string): string {
  return CAPABILITY_LABELS[capability] ?? capability.replace(/_/g, " ");
}

export const ENROLLMENT_ACTION_LABELS: Record<EnrollmentAction, string> = {
  enroll: "Would be monitored",
  propose: "Proposed for you to confirm",
  over_limit: "Over your monitoring limit",
};

/** "12 of 2,000 today", "12 today (no daily cap)". */
export function usageLine(requests: number, cap: number | null): string {
  const used = requests.toLocaleString("en-US");
  if (cap === null) return `${used} today (no daily cap of its own)`;
  if (cap === 0) return "Turned off for monitoring (daily cap 0)";
  return `${used} of ${cap.toLocaleString("en-US")} today`;
}

/** How full a provider's daily cap is (0–1; null without a cap). */
export function usageShare(requests: number, cap: number | null): number | null {
  if (!cap) return null;
  return Math.min(1, Math.max(0, requests / cap));
}

/** What a follow's state says in words. */
export function followSummary(view: Pick<FollowView, "followed" | "monitoring_state" | "monitoring_paused_reason">): string {
  const follows = view.followed ? "Following" : "Not following";
  if (view.monitoring_state === "off") return `${follows} · not monitored`;
  if (view.monitoring_state === "paused") return `${follows} · monitoring paused${view.monitoring_paused_reason === "cap" ? " (over this server’s limit)" : ""}`;
  return `${follows} · monitored`;
}

/** Problems with Watch's enrollment rules before they're sent (the server checks the same ranges). */
export function watchEnrollmentProblems(rules: Partial<WatchEnrollmentRules>): Record<string, string> {
  const problems: Record<string, string> = {};
  const top = rules.top_artists;
  if (typeof top === "number" && (!Number.isInteger(top) || top < 1 || top > 500)) problems.top_artists = "Enter a whole number from 1 to 500.";
  const minutes = rules.min_minutes;
  if (typeof minutes === "number" && (!Number.isInteger(minutes) || minutes < 1 || minutes > 1_000_000)) problems.min_minutes = "Enter a whole number from 1 to 1,000,000.";
  return problems;
}
