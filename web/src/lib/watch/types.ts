/**
 * Sonara Watch (Phase 37): the shapes every Watch page shares, mirroring `server/sonara/services/watch/types.py` and
 * `preferences.py` (docs/API.md "Sonara Watch"). Each area adds its own types in its own file
 * (`lib/watch/<area>.ts`); fields here only grow at the end, optional. Not desktop-synced; no `next/*` imports.
 */
import type { UUID } from "@/lib/api/types";

// --- vocabularies (server: models/watch.py) -------------------------------------------------------------------------

export const LIFECYCLES = ["unconfirmed", "announced", "scheduled", "pre_release", "partially_released", "released", "available", "delayed", "cancelled", "withdrawn", "unavailable", "archived"] as const;
export type Lifecycle = (typeof LIFECYCLES)[number];
/** Lifecycles of releases still to come (the calendar's upcoming set). */
export const LIFECYCLES_UPCOMING: readonly Lifecycle[] = ["unconfirmed", "announced", "scheduled", "pre_release", "partially_released", "delayed"];
export const DATE_PRECISIONS = ["day", "month", "year", "window", "unknown"] as const;
export type DatePrecision = (typeof DATE_PRECISIONS)[number];
export const DATE_CONFIDENCES = ["official", "catalog", "unconfirmed", "conflicting"] as const;
export type DateConfidence = (typeof DATE_CONFIDENCES)[number];
export const CHANGE_TYPES = ["addition", "update", "removal", "correction", "lifecycle", "announcement", "collaboration", "video", "version"] as const;
export type ChangeType = (typeof CHANGE_TYPES)[number];
export const TARGET_KINDS = ["label", "composition", "credit_role", "channel", "feed", "search", "module"] as const;
export type TargetKind = (typeof TARGET_KINDS)[number];
export type TargetState = "active" | "paused" | "archived";

/** Plain labels for the lifecycle (sentence case). */
export const LIFECYCLE_LABELS: Record<Lifecycle, string> = {
  unconfirmed: "Unconfirmed",
  announced: "Announced",
  scheduled: "Scheduled",
  pre_release: "Pre-release",
  partially_released: "Partly released",
  released: "Released",
  available: "Available",
  delayed: "Delayed",
  cancelled: "Cancelled",
  withdrawn: "Withdrawn",
  unavailable: "Unavailable",
  archived: "Archived",
};

export const TARGET_KIND_LABELS: Record<TargetKind, string> = {
  label: "Label",
  composition: "Composition",
  credit_role: "Credit role",
  channel: "Channel",
  feed: "Feed",
  search: "Discovery search",
  module: "From a module",
};

export const CONFIDENCE_LABELS: Record<DateConfidence, string> = {
  official: "Official",
  catalog: "From the catalog",
  unconfirmed: "Unconfirmed",
  conflicting: "Sources disagree",
};

// --- shared shapes (server: services/watch/types.py) ----------------------------------------------------------------

/** One page of a list; `next_cursor` is opaque and null at the end. */
export interface WatchPage<T> {
  items: T[];
  next_cursor: string | null;
}

/** A release group as every Watch view shows it: its date with precision and confidence (never a day that wasn't given). */
export interface ReleaseSummary {
  release_group_id: UUID;
  title: string;
  artist_name: string | null;
  artist_id: UUID | null;
  musicbrainz_artist_id: string | null;
  musicbrainz_release_group_id: string | null;
  primary_type: string | null;
  secondary_types: string[];
  /** YYYY, YYYY-MM or YYYY-MM-DD as the catalog gives it. */
  date: string | null;
  date_precision: DatePrecision;
  date_confidence: DateConfidence | null;
  release_timezone: string | null;
  lifecycle: Lifecycle;
  lifecycle_changed_at: string | null;
  announced_at: string | null;
  released_at: string | null;
  checked_at: string | null;
  genres: string[];
  album_id: UUID | null;
  artwork_url: string | null;
  /** For the person asking; null when the query didn't compute it. */
  followed: boolean | null;
  monitored: boolean | null;
  owned: boolean | null;
  /** WN: the person's acquisition mode for it (the release's monitoring, else the artist's); null when nothing monitors it. */
  acquisition_mode?: string | null;
}

export interface DateChange {
  observed_at: string;
  provider: string | null;
  edition_id: UUID | null;
  old_value: string | null;
  new_value: string | null;
  old_precision: DatePrecision | null;
  new_precision: DatePrecision | null;
  confidence: DateConfidence | null;
}

export interface ChangeEventView {
  id: UUID;
  change_type: ChangeType;
  subject_kind: string;
  field: string | null;
  old_value: unknown;
  new_value: unknown;
  title: string | null;
  provider: string | null;
  confidence: DateConfidence | null;
  is_new_release: boolean;
  observed_at: string;
  artist_id: UUID | null;
  musicbrainz_artist_id: string | null;
  release_group_id: UUID | null;
  edition_id: UUID | null;
  track_id: UUID | null;
  external_recording_id: UUID | null;
  music_video_id: UUID | null;
}

export interface ReferenceKey {
  provider: string;
  kind: string;
  external_id: string;
}

export interface TargetView {
  id: UUID;
  kind: TargetKind;
  name: string;
  reference: ReferenceKey;
  module_type: string | null;
  state: TargetState;
  paused_reason: "person" | "cap" | null;
  monitoring: string;
  acquisition_mode: string;
  profile_id: UUID | null;
  filters: Record<string, unknown>;
  overrides: Record<string, unknown>;
  priority: number;
  origin: string;
  artist_id: UUID | null;
  composition_id: UUID | null;
  created_at: string;
  paused_at: string | null;
  last_matched_at: string | null;
  last_checked_at: string | null;
  next_check_at: string | null;
  last_error: string | null;
  matches: number | null;
  /** WS: the address a feed or channel target watches (its owner's view only). */
  url?: string | null;
}

// --- Discovery Inbox ------------------------------------------------------------------------------------------------

export const INBOX_KINDS = [
  "announcement",
  "new_release",
  "catalog_addition",
  "older_release",
  "upcoming",
  "collaboration",
  "artist_proposal",
  "alternative_version",
  "search_match",
  "label_release",
  "music_video",
  "playlist_change",
  "acquisition_opportunity",
  "approval",
  "monitoring_issue",
] as const;
export type InboxKind = (typeof INBOX_KINDS)[number];
export const INBOX_ACTIONS = ["play", "preview", "view_source", "acquire", "wishlist", "add_to_playlist", "monitor_artist", "monitor_composition", "monitor_release", "remind", "approve", "dismiss", "snooze", "ignore", "done", "restore", "adjust_profile"] as const;
export type InboxAction = (typeof INBOX_ACTIONS)[number];
export type InboxState = "dismissed" | "snoozed" | "ignored" | "done";

/** Why an item is shown, for its owner only. */
export interface InboxReason {
  code: string;
  text: string;
}

export interface InboxItem {
  /** Stable: the same thing keeps the same key. Send it percent-encoded in paths (`encodeURIComponent`). */
  item_key: string;
  kind: InboxKind;
  title: string;
  subtitle: string | null;
  source: string;
  observed_at: string;
  reasons: InboxReason[];
  actions: InboxAction[];
  playable: boolean;
  release_group_id: UUID | null;
  artist_id: UUID | null;
  musicbrainz_artist_id: string | null;
  track_id: UUID | null;
  external_recording_id: UUID | null;
  music_video_id: UUID | null;
  target_id: UUID | null;
  collection_id: UUID | null;
  missing_recording_id: UUID | null;
  change_event_id: UUID | null;
  score: number | null;
  state: InboxState | null;
  snooze_until: string | null;
  details: Record<string, unknown>;
}

// --- the Watch center -----------------------------------------------------------------------------------------------

/** The overview's metrics (§53.33) = the `watch_dashboard` panel's widget keys, in the order shown. */
export const WATCH_METRICS = [
  "monitored_artists",
  "upcoming_releases",
  "releases_this_week",
  "newly_discovered_recordings",
  "pending_approvals",
  "acquisition_opportunities",
  "recently_completed_releases",
  "temporary_quality_fallbacks",
  "active_monitoring_jobs",
  "provider_failures",
  "deferred_jobs",
  "monitoring_request_usage",
] as const;
export type WatchMetric = (typeof WATCH_METRICS)[number];

export const WATCH_METRIC_LABELS: Record<WatchMetric, string> = {
  monitored_artists: "Monitored artists",
  upcoming_releases: "Upcoming releases",
  releases_this_week: "Releases expected this week",
  newly_discovered_recordings: "Newly discovered recordings",
  pending_approvals: "Pending approvals",
  acquisition_opportunities: "Acquisition opportunities",
  recently_completed_releases: "Recently completed releases",
  temporary_quality_fallbacks: "Temporary quality fallbacks",
  active_monitoring_jobs: "Active monitoring jobs",
  provider_failures: "Provider failures",
  deferred_jobs: "Deferred jobs",
  monitoring_request_usage: "Monitoring request usage",
};

export interface ProviderStatus {
  provider: string;
  name: string;
  configured: boolean;
  capabilities: string[];
  unavailable: { capability: string; reason: string }[];
  health: "ok" | "degraded" | "blocked" | "failing" | "unused";
  requests_today: number;
  cap_today: number | null;
  errors_today: number;
  throttled_today: number;
  blocked_until: string | null;
  last_success_at: string | null;
}

// --- preferences (server: services/watch/preferences.py) ------------------------------------------------------------

export const GENERATED_PLAYLISTS = [
  "release_radar",
  "new_releases",
  "followed_artists",
  "monitored_artists",
  "this_week",
  "this_month",
  "recently_added_releases",
  "new_covers",
  "new_remixes",
  "new_nightcore",
  "newly_available_originals",
  "newly_completed_albums",
  "older_discoveries",
  "unplayed_new_music",
] as const;
export type GeneratedPlaylistKey = (typeof GENERATED_PLAYLISTS)[number];
export const RELEVANCE_FACTORS = ["artist_affinity", "listening_frequency", "favourites", "genres", "version_preferences", "recency", "monitoring_priority", "match_confidence", "collection_requirements", "source_reliability", "audio_quality", "storage_availability"] as const;
export type RelevanceFactor = (typeof RELEVANCE_FACTORS)[number];
export const NOTIFY_EVENTS = ["release_announced", "release_date_changed", "release_delayed", "release_cancelled", "release_day", "release_available", "reminder", "discovery", "collaboration", "music_video", "playlist_changed", "monitoring_problem"] as const;
export type WatchNotifyEvent = (typeof NOTIFY_EVENTS)[number];

export interface WatchQuietHours {
  enabled: boolean;
  /** HH:MM in the person's time zone; a start after the end spans midnight. */
  start: string;
  end: string;
}

export interface WatchRadarPreferences {
  enabled: boolean;
  size: number | null;
  age_days: number | null;
  refresh_hours: number | null;
  max_per_artist: number;
  explicit: boolean;
  owned_only: boolean;
  include_suggestions: boolean;
  exclude_played: boolean;
  snapshots: boolean;
  snapshot_weeks: number | null;
}

export interface WatchCalendarPreferences {
  view: "month" | "week" | "agenda" | "timeline";
  week_starts: "monday" | "sunday";
  show_provisional: boolean;
  include_videos: boolean;
  followed_only: boolean;
}

export interface WatchPreferences {
  regions: string[];
  /** Stored and returned so older saves stay readable; nothing uses it and no screen offers it. */
  languages: string[];
  reminders: boolean;
  /** Days before; null: the server's defaults. */
  reminder_offsets: number[] | null;
  quiet_hours: WatchQuietHours;
  personalization: boolean;
  default_sort: "chronological" | "relevance";
  default_profile_id: UUID | null;
  radar: WatchRadarPreferences;
  generated_playlists: Partial<Record<GeneratedPlaylistKey, boolean>>;
  calendar: WatchCalendarPreferences;
  relevance_weights: Partial<Record<RelevanceFactor, number>>;
  events: Partial<Record<WatchNotifyEvent, boolean>>;
}

// --- real time (channel "watch") ------------------------------------------------------------------------------------

export const WATCH_REALTIME_EVENTS = ["watch.progress", "watch.release_changed", "watch.discoveries_changed", "watch.reminder_due", "watch.monitoring_changed", "watch.radar_updated"] as const;
export type WatchRealtimeEvent = (typeof WATCH_REALTIME_EVENTS)[number];

/** A refresh that queued a job (HTTP 202), or the time of the refresh that just happened. */
export type WatchAccepted = { job: { id: UUID; kind: string; state: string } } | { refreshed_at: string } | { checked_at: string };
