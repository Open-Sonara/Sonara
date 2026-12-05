/**
 * Sonara Collections (Phase 35), monitoring: artist and release monitoring, upcoming releases, personal Collections
 * preferences, the server's `collections` settings group, and collection profiles (docs/API.md "Monitoring and
 * profiles"). Not desktop-synced; never imports `next/*`.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { collectionQuery } from "./api";
import type { AcquisitionMode, Collection, CollectionJob, MonitoringMode } from "./types";
import type { WatchProfileOptions } from "@/lib/watch/automation";

const enc = encodeURIComponent;

// --- shapes ------------------------------------------------------------------------------------------------------

/** Where an effective setting comes from (the first level that sets it). Phase 37 (Sonara Watch) adds your default
 * monitoring profile, and its own levels for follows, targets and collections. */
export type SettingSource =
  | "artist"
  | "release"
  | "profile"
  | "default_profile"
  | "follow"
  | "target"
  | "follow_profile"
  | "target_profile"
  | "collection"
  | "collection_profile"
  | "library"
  | "server"
  | "mode";
/** A rule that lowered a setting below what was asked. */
export type LimitedReason = "acquisition_permission" | "auto_acquire_disabled" | "manual_mode" | (string & {});

export interface EffectiveSetting<T> {
  value: T;
  source: SettingSource;
  limited?: LimitedReason | null;
}

export const RELEASE_TYPES = [
  "album", "single", "ep", "broadcast", "other", "live", "compilation", "soundtrack", "remix", "dj_mix", "mixtape",
  "demo", "spokenword", "interview", "audiobook", "audio_drama", "field_recording",
] as const; // prettier-ignore
export type ReleaseType = (typeof RELEASE_TYPES)[number];

/** Monitoring modes a person can choose (disabled means "not monitored"). */
export const CHOOSABLE_MODES = ["manual", "selected", "studio", "existing", "future", "full", "completionist", "custom"] as const satisfies readonly MonitoringMode[];
/** Modes that fit a release (a monitored album). */
export const RELEASE_MODES = ["manual", "selected", "full", "completionist", "custom"] as const satisfies readonly MonitoringMode[];
/** Modes that fit an artist (`selected` means monitoring releases one by one, from their album pages). */
export const ARTIST_MODES = ["manual", "selected", "studio", "existing", "future", "full", "completionist", "custom"] as const satisfies readonly MonitoringMode[];

export interface MonitorToggles {
  existing: boolean;
  future: boolean;
  alternatives: boolean;
  videos: boolean;
}

export interface ArtistMonitoringSettings {
  mode: EffectiveSetting<MonitoringMode>;
  release_types: EffectiveSetting<string[]>;
  existing: EffectiveSetting<boolean>;
  future: EffectiveSetting<boolean>;
  alternatives: EffectiveSetting<boolean>;
  videos: EffectiveSetting<boolean>;
  acquisition_mode: EffectiveSetting<AcquisitionMode>;
  notify: EffectiveSetting<boolean>;
  refresh_interval_hours: EffectiveSetting<number>;
}

export interface CatalogIdentity {
  provider: string;
  external_id: string;
  state: "pending" | "ok" | "not_found" | "error" | (string & {});
  fetched_at: string | null;
  next_refresh_at: string | null;
  last_error: string | null;
  failures: number;
}

export interface ProfileRef {
  id: UUID;
  name: string;
  official_key?: string | null;
  needs_review?: boolean;
}

export interface ArtistMonitoring {
  artist_id: UUID;
  name: string;
  followed: boolean;
  followed_artist_id: UUID | null;
  monitored: boolean;
  paused: boolean;
  monitoring_started_at: string | null;
  collection_id: UUID | null;
  profile: ProfileRef | null;
  settings: ArtistMonitoringSettings;
  /** The values set for this artist; everything else is inherited. */
  overrides: Partial<MonitorInput>;
  catalog: {
    identities: CatalogIdentity[];
    refreshed_at: string | null;
    release_groups: number;
    upcoming: number;
    can_refresh: boolean;
  };
  server: { monitoring_enabled: boolean; max_monitored_artists_per_user: number; monitored_artists: number };
}

/** `POST /artists/{id}/monitor` and `PATCH /artists/{id}/monitoring` (`null` in a PATCH: inherit again). */
export interface MonitorInput {
  mode?: MonitoringMode | null;
  profile_id?: UUID | null;
  release_types?: string[] | null;
  existing?: boolean | null;
  future?: boolean | null;
  alternatives?: boolean | null;
  videos?: boolean | null;
  acquisition_mode?: AcquisitionMode | null;
  notify?: boolean | null;
}

export interface AlbumMonitoring {
  album_id: UUID;
  title: string;
  monitored: boolean;
  collection_id: UUID | null;
  kind: "release_group" | "release" | null;
  release_group_id: UUID | null;
  preferred_edition_id: UUID | null;
  mode: MonitoringMode | null;
  acquisition_mode: AcquisitionMode | null;
  state: "active" | "paused" | "archived" | null;
  /** The monitoring collection's profile (asked of the server; absent on servers that don't send it). */
  profile_id?: UUID | null;
  settings: {
    mode: EffectiveSetting<MonitoringMode>;
    acquisition_mode: EffectiveSetting<AcquisitionMode>;
    alternatives: EffectiveSetting<boolean>;
    videos: EffectiveSetting<boolean>;
    notify: EffectiveSetting<boolean>;
    refresh_interval_hours: EffectiveSetting<number>;
  };
  server: { monitoring_enabled: boolean; max_monitored_releases_per_user: number; monitored_releases: number };
}

export interface ReleaseMonitorInput {
  preferred_edition_id?: UUID | null;
  mode?: MonitoringMode;
  acquisition_mode?: AcquisitionMode;
  profile_id?: UUID | null;
}

export type CatalogState = "ok" | "pending" | "error" | "none";

export interface MonitoredArtist {
  followed_artist_id: UUID;
  artist_id: UUID | null;
  name: string;
  artwork_url: string | null;
  mode: MonitoringMode;
  acquisition_mode: AcquisitionMode;
  release_types: string[];
  existing: boolean;
  future: boolean;
  alternatives: boolean;
  videos: boolean;
  notify: boolean;
  profile: { id: UUID; name: string } | null;
  collection_id: UUID | null;
  completion: number | null;
  eligible: number;
  satisfied: number;
  monitoring_started_at: string | null;
  paused: boolean;
  refreshed_at: string | null;
  next_refresh_at: string | null;
  catalog_state: CatalogState;
}

export interface MonitoredRelease {
  collection_id: UUID;
  name: string;
  kind: "release_group" | "release" | (string & {});
  album_id: UUID | null;
  release_group_id: UUID | null;
  edition_id: UUID | null;
  artist_id: UUID | null;
  artist_name: string | null;
  mode: MonitoringMode;
  acquisition_mode: AcquisitionMode;
  state: "active" | "paused" | "archived";
  profile_id: UUID | null;
  completion: number | null;
  eligible: number;
  satisfied: number;
  release_date: string | null;
  refreshed_at: string | null;
}

export type DatePrecision = "year" | "month" | "day";

export interface UpcomingRelease {
  release_group_id: UUID;
  title: string;
  artist_id: UUID | null;
  artist_name: string | null;
  release_type: string | null;
  secondary_types: string[];
  release_date: string;
  date_precision: DatePrecision;
  artwork_url: string | null;
  editions: number;
  provider: string | null;
  announced: true;
}

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export type DigestFrequency = "instant" | "daily" | "weekly";

export interface EventPreference {
  key: string;
  label: string;
  enabled: boolean;
}

export interface MonitoringDefaults {
  mode?: MonitoringMode | null;
  release_types?: string[] | null;
  existing?: boolean | null;
  future?: boolean | null;
  alternatives?: boolean | null;
  videos?: boolean | null;
  acquisition_mode?: AcquisitionMode | null;
  notify?: boolean | null;
}

export interface EnrollmentRules {
  enabled: boolean;
  favorites: boolean;
  min_plays: number | null;
  playlist_ids: UUID[];
  min_albums: number | null;
  genres: string[];
  mode: MonitoringMode | null;
  profile_id: UUID | null;
}

export interface ServerMonitoringDefaults {
  mode: MonitoringMode;
  release_types: string[];
  alternatives: boolean;
  videos: boolean;
  acquisition_mode: AcquisitionMode;
  notify: boolean;
}

export interface CollectionPreferences {
  /** null: the server's default. */
  digest_frequency: DigestFrequency | null;
  effective_digest_frequency: DigestFrequency;
  events: EventPreference[];
  defaults: MonitoringDefaults;
  default_profile_id: UUID | null;
  enrollment: EnrollmentRules;
  server: {
    enabled: boolean;
    monitoring_enabled: boolean;
    enrollment_enabled: boolean;
    auto_acquire_enabled: boolean;
    digest_frequency: "off" | "daily" | "weekly";
    refresh_interval_hours: number;
    max_collections_per_user: number;
    max_monitored_artists_per_user: number;
    max_monitored_releases_per_user: number;
    max_auto_acquisitions_per_user_day: number;
    max_auto_acquisitions_per_user_week: number;
    max_storage_gb: number;
    monitoring_defaults: ServerMonitoringDefaults;
  };
  usage: { collections: number; monitored_artists: number; monitored_releases: number };
}

export interface PreferencesInput {
  digest_frequency?: DigestFrequency | null;
  events?: Record<string, boolean>;
  defaults?: MonitoringDefaults;
  default_profile_id?: UUID | null;
  enrollment?: Partial<EnrollmentRules>;
}

/** The settings group `collections` (`GET` / `PUT /settings/collections`, acquisition.manage). */
export interface CollectionServerSettings {
  enabled: boolean;
  monitoring_enabled: boolean;
  auto_acquire_enabled: boolean;
  enrollment_enabled: boolean;
  refresh_interval_hours: number;
  catalog_requests_per_run: number;
  catalog_requests_per_day: number;
  max_collections_per_user: number;
  max_monitored_artists_per_user: number;
  max_monitored_releases_per_user: number;
  max_requirements_per_collection: number;
  max_auto_acquisitions_per_day: number;
  max_auto_acquisitions_per_week: number;
  max_auto_acquisitions_per_user_day: number;
  max_auto_acquisitions_per_user_week: number;
  max_concurrent_acquisitions: number;
  max_storage_gb: number;
  max_video_storage_gb: number;
  max_download_mbps: number;
  max_versions_per_composition: number;
  min_free_space_gb: number;
  min_cloud_free_gb: number;
  min_match_confidence: number;
  priority_weights: Record<string, number>;
  confirm_over_requirements: number;
  confirm_over_gb: number;
  digest_frequency: "off" | "daily" | "weekly";
  history_days: number;
  monitoring_defaults?: ServerMonitoringDefaults;
  [key: string]: unknown;
}

export type Tri = boolean | null | undefined;

export interface ExclusionRules {
  presets?: string[];
  artist_ids?: UUID[];
  release_group_ids?: UUID[];
  edition_ids?: UUID[];
  genres?: string[];
  tags?: string[];
  rules?: Record<string, unknown> | null;
}

export type PreferredEdition = "original" | "standard" | "deluxe" | "remastered" | "any";

/** A profile's settings: every key optional (absent: inherited from the next level). */
export interface ProfileSettings {
  mode?: MonitoringMode | null;
  release_types?: string[] | null;
  excluded_release_types?: string[];
  existing?: Tri;
  future?: Tri;
  alternatives?: Tri;
  videos?: Tri;
  versions?: string[];
  include_missing_originals?: Tri;
  max_versions_per_composition?: number | null;
  include_bonus_tracks?: Tri;
  include_deluxe_editions?: Tri;
  preferred_edition?: PreferredEdition | null;
  preferred_language?: string | null;
  /** `profile_id` / `profile_key` (Phase 36): the Sonara Quality profile Collections judge quality with; the other keys
   * are the rules read while no quality profile applies. `preserve_masterings` is accepted and ignored (masterings are
   * always kept apart). */
  quality?: { profile_id?: UUID | null; profile_key?: string | null; lossless?: Tri; min_bitrate_kbps?: number | null; prefer_verified?: Tri; preserve_masterings?: Tri } | null;
  acquisition_mode?: AcquisitionMode | null;
  storage?: { keep_local_original?: Tri; replicate?: Tri; location_id?: UUID | null; prefer_efficient_formats?: Tri; avoid_duplicates?: Tri; cloud_variants?: Tri } | null;
  max_acquisitions_per_week?: number | null;
  max_storage_gb?: number | null;
  min_confidence?: number | null;
  refresh_interval_hours?: number | null;
  notify?: Tri;
  events?: Record<string, boolean>;
  exclusions?: ExclusionRules | null;
  /** Phase 37 (Sonara Watch): what happens per discovery type (`default`, release and version types). */
  actions?: Record<string, "auto" | "ask" | "wishlist" | "notify" | "ignore">;
  reminders?: Tri;
  reminder_offsets?: number[] | null;
  video_policy?: "notify" | "external" | "wishlist" | "acquire" | "replicate" | null;
  video_kinds?: string[];
  collaboration_roles?: string[];
  regions?: string[];
  refresh_priority?: number | null;
  playlist_behaviour?: string[];
  [key: string]: unknown;
}

export interface Profile {
  id: UUID;
  name: string;
  description: string | null;
  scope: "personal" | "system";
  origin: "user" | "official" | "template" | "import" | "registry";
  official_key: string | null;
  official: boolean;
  needs_review: boolean;
  reviewed_at: string | null;
  editable: boolean;
  settings: ProfileSettings;
  used_by: { artists: number; collections: number };
  created_at: string;
  updated_at: string;
}

export interface ProfileInput {
  name: string;
  description?: string | null;
  scope?: "personal" | "system";
  settings: ProfileSettings;
}

export interface ProfilePatch {
  name?: string;
  description?: string | null;
  settings?: ProfileSettings;
  reviewed?: true;
}

export interface ProfileLimits {
  max_acquisitions_per_week: number;
  /** 0: no extra limit. */
  max_storage_gb: number;
  min_confidence: number;
  refresh_interval_hours: number;
  max_versions_per_composition: number;
}

export interface ProfileOptions {
  modes: { mode: MonitoringMode; label: string; description: string }[];
  release_types: string[];
  presets: { key: string; label: string }[];
  fields: { id: string; label: string; type: string; ops: string[]; options?: { value: string; label: string }[] }[];
  events: { key: string; label: string }[];
  preferred_editions: string[];
  versions: { slug: string; name: string }[];
  limits: ProfileLimits;
  /** Phase 37: what the editor offers for Sonara Watch's keys (absent on older servers). */
  watch?: WatchProfileOptions;
}

export interface PortableProfile {
  format: "sonara-collection-profile";
  format_version: number;
  name: string;
  description: string | null;
  min_sonara: string | null;
  settings: ProfileSettings;
}

export interface ProfileReview {
  needs_review: boolean;
  turned_off: unknown[];
  stripped: unknown[];
  limited: unknown[];
  ignored: unknown[];
}

export interface ProfileImportResult {
  profile: Profile;
  review: ProfileReview;
}

export interface ProfileApplyInput {
  artist_ids?: UUID[];
  album_ids?: UUID[];
  collection_ids?: UUID[];
  library?: boolean;
}

export interface ProfileApplyResult {
  items: { kind: "artist" | "album" | "collection"; id: UUID; ok: boolean; message: string | null }[];
  library: boolean;
}

// --- client --------------------------------------------------------------------------------------------------------

export const monitoringApi = {
  artist: (id: UUID) => api.get<ArtistMonitoring>(`/artists/${enc(id)}/monitoring`),
  monitorArtist: (id: UUID, body: MonitorInput) => api.post<ArtistMonitoring>(`/artists/${enc(id)}/monitor`, body),
  updateArtist: (id: UUID, body: MonitorInput) => api.patch<ArtistMonitoring>(`/artists/${enc(id)}/monitoring`, body),
  unmonitorArtist: (id: UUID) => api.delete<void>(`/artists/${enc(id)}/monitor`),
  refreshArtist: (id: UUID) => api.post<{ job: CollectionJob }>(`/artists/${enc(id)}/refresh-discography`),
  album: (id: UUID) => api.get<AlbumMonitoring>(`/albums/${enc(id)}/monitoring`),
  monitorAlbum: (id: UUID, body: ReleaseMonitorInput) => api.post<Collection>(`/albums/${enc(id)}/monitor`, body),
  unmonitorAlbum: (id: UUID) => api.delete<void>(`/albums/${enc(id)}/monitor`),
  monitoredArtists: (params: { limit?: number; cursor?: string | null } = {}) => api.get<Page<MonitoredArtist>>(`/me/monitored-artists${collectionQuery(params)}`),
  monitoredReleases: (params: { limit?: number; cursor?: string | null } = {}) => api.get<Page<MonitoredRelease>>(`/me/monitored-releases${collectionQuery(params)}`),
  upcoming: (params: { limit?: number; cursor?: string | null } = {}) => api.get<Page<UpcomingRelease>>(`/releases/upcoming${collectionQuery(params)}`),
  preferences: () => api.get<CollectionPreferences>("/me/collection-preferences"),
  savePreferences: (body: PreferencesInput) => api.put<CollectionPreferences>("/me/collection-preferences", body),
  serverSettings: () => api.get<CollectionServerSettings>("/settings/collections"),
  saveServerSettings: (body: CollectionServerSettings) => api.put<CollectionServerSettings>("/settings/collections", body),
};

export const profilesApi = {
  list: () => api.get<{ items: Profile[] }>("/collection-profiles"),
  options: () => api.get<ProfileOptions>("/collection-profiles/options"),
  get: (id: UUID) => api.get<Profile>(`/collection-profiles/${enc(id)}`),
  create: (body: ProfileInput) => api.post<Profile>("/collection-profiles", body),
  update: (id: UUID, body: ProfilePatch) => api.patch<Profile>(`/collection-profiles/${enc(id)}`, body),
  remove: (id: UUID) => api.delete<void>(`/collection-profiles/${enc(id)}`),
  export: (id: UUID) => api.get<PortableProfile>(`/collection-profiles/${enc(id)}/export`),
  import: (content: unknown, name?: string | null) => api.post<ProfileImportResult>("/collection-profiles/import", name ? { content, name } : { content }),
  apply: (id: UUID, body: ProfileApplyInput) => api.post<ProfileApplyResult>(`/collection-profiles/${enc(id)}/apply`, { artist_ids: [], album_ids: [], collection_ids: [], library: false, ...body }),
};

/** Under `["collections", …]`: invalidating `collectionKeys.all` refreshes all of them too. */
export const monitoringKeys = {
  all: ["collections", "monitoring"] as const,
  artist: (id: UUID) => ["collections", "monitoring", "artist", id] as const,
  album: (id: UUID) => ["collections", "monitoring", "album", id] as const,
  artists: ["collections", "monitoring", "artists"] as const,
  releases: ["collections", "monitoring", "releases"] as const,
  upcoming: ["collections", "monitoring", "upcoming"] as const,
  preferences: ["collections", "preferences"] as const,
  serverSettings: ["collections", "server-settings"] as const,
  profiles: ["collections", "profiles"] as const,
  profileOptions: ["collections", "profiles", "options"] as const,
};

// --- words ---------------------------------------------------------------------------------------------------------

export const MODE_LABELS: Record<MonitoringMode, string> = {
  disabled: "Not monitored",
  manual: "Manual",
  selected: "Selected releases",
  studio: "Studio albums",
  existing: "Existing discography",
  future: "Future releases",
  full: "Full discography",
  completionist: "Completionist",
  custom: "Custom",
};

export const MODE_DESCRIPTIONS: Record<MonitoringMode, string> = {
  disabled: "Nothing is checked.",
  manual: "Gaps are listed; the catalog is checked only when you ask, and nothing is requested by itself.",
  selected: "Only releases you monitor one by one, from their album pages.",
  studio: "Studio albums: album releases without live, compilation or other secondary types.",
  existing: "Releases out on or before the day monitoring began.",
  future: "Releases that come out after monitoring began.",
  full: "Existing and future releases.",
  completionist: "Everything in Full discography, plus bonus tracks of every edition and alternative recordings.",
  custom: "Your own choices below.",
};

/** What each mode turns on (the server's presets); a toggle that differs makes the mode Custom. */
export const MODE_PRESETS: Partial<Record<MonitoringMode, MonitorToggles & { release_types?: string[] }>> = {
  manual: { existing: true, future: true, alternatives: false, videos: false },
  selected: { existing: false, future: false, alternatives: false, videos: false },
  studio: { existing: true, future: true, alternatives: false, videos: false, release_types: ["album"] },
  existing: { existing: true, future: false, alternatives: false, videos: false },
  future: { existing: false, future: true, alternatives: false, videos: false },
  full: { existing: true, future: true, alternatives: false, videos: false },
  completionist: { existing: true, future: true, alternatives: true, videos: false },
};

/** Whether these toggles (and release types) match the mode's preset; Custom and modes without one always match. */
export function matchesPreset(mode: MonitoringMode, toggles: MonitorToggles, releaseTypes?: string[]): boolean {
  const preset = MODE_PRESETS[mode];
  if (!preset) return true;
  const same = (["existing", "future", "alternatives", "videos"] as const).every((k) => preset[k] === toggles[k]);
  if (!same) return false;
  if (preset.release_types && releaseTypes) return sameSet(preset.release_types, releaseTypes);
  return true;
}

function sameSet(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((x) => b.includes(x));
}

export const RELEASE_TYPE_LABELS: Record<string, string> = {
  album: "Albums",
  single: "Singles",
  ep: "EPs",
  broadcast: "Broadcasts",
  other: "Other releases",
  live: "Live",
  compilation: "Compilations",
  soundtrack: "Soundtracks",
  remix: "Remixes",
  dj_mix: "DJ mixes",
  mixtape: "Mixtapes",
  demo: "Demos",
  spokenword: "Spoken word",
  interview: "Interviews",
  audiobook: "Audiobooks",
  audio_drama: "Audio dramas",
  field_recording: "Field recordings",
};

export function releaseTypeLabel(type: string | null | undefined): string {
  if (!type) return "Release";
  return RELEASE_TYPE_LABELS[type] ?? type.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

/** One release type in the singular ("Album", "EP"), for a single release. */
export function releaseTypeSingular(type: string | null | undefined): string {
  const words: Record<string, string> = { album: "Album", single: "Single", ep: "EP", broadcast: "Broadcast", other: "Release" };
  if (!type) return "Release";
  return words[type] ?? releaseTypeLabel(type);
}

export const ACQUISITION_LABELS: Record<AcquisitionMode, string> = {
  disabled: "Off",
  suggest: "Suggest only",
  ask: "Ask for approval",
  wishlist: "Add to wishlist",
  auto: "Automatic",
};

export const ACQUISITION_DESCRIPTIONS: Record<AcquisitionMode, string> = {
  disabled: "Missing recordings are listed, nothing more.",
  suggest: "Sources for missing recordings are suggested; you decide.",
  ask: "Missing recordings are requested and wait for an approval.",
  wishlist: "Missing recordings go to your wishlist.",
  auto: "Missing recordings are downloaded from authorized sources within the server’s limits.",
};

export const DIGEST_LABELS: Record<DigestFrequency, string> = {
  instant: "As they happen",
  daily: "Daily digest",
  weekly: "Weekly digest",
};

export const PREFERRED_EDITION_LABELS: Record<PreferredEdition, string> = {
  original: "The original edition",
  standard: "The standard edition",
  deluxe: "The deluxe edition",
  remastered: "A remastered edition",
  any: "Any edition",
};

export const CATALOG_STATE_LABELS: Record<CatalogState, string> = {
  ok: "Catalog checked",
  pending: "Waiting for the first check",
  error: "The last catalog check failed",
  none: "No catalog id",
};

/** Where an effective setting comes from, in words ("From profile Album Collector"). */
export function sourceText(source: SettingSource, profileName?: string | null): string {
  switch (source) {
    case "artist":
      return "Set for this artist";
    case "release":
      return "Set for this release";
    case "profile":
      return profileName ? `From profile ${profileName}` : "From its profile";
    case "default_profile":
      return "Your default monitoring profile";
    case "follow":
      return "Set for this artist";
    case "target":
      return "Set on this target";
    case "collection":
      return "Set on this collection";
    case "follow_profile":
    case "target_profile":
    case "collection_profile":
      return profileName ? `From profile ${profileName}` : "From its profile";
    case "library":
      return "Your library default";
    case "server":
      return "Server default";
    case "mode":
      return "From the mode";
    default:
      return "Inherited";
  }
}

/** Why a setting is lower than asked, or null. */
export function limitedText(reason: LimitedReason | null | undefined): string | null {
  if (!reason) return null;
  switch (reason) {
    case "acquisition_permission":
      return "Lowered to Add to wishlist: your account can’t request downloads.";
    case "auto_acquire_disabled":
      return "Lowered to Ask for approval: automatic acquisition is off on this server.";
    case "manual_mode":
      return "Lowered to Suggest only: manual monitoring never requests recordings.";
    case "acquisition_mode":
      return "Lowered to what the acquisition mode allows.";
    default:
      return "Lowered by a server limit.";
  }
}

/** Source text plus the limit, for one effective setting. */
export function settingNote(setting: Pick<EffectiveSetting<unknown>, "source" | "limited"> | undefined, profileName?: string | null): string {
  if (!setting) return "";
  const limited = limitedText(setting.limited);
  return limited ? `${sourceText(setting.source, profileName)}. ${limited}` : sourceText(setting.source, profileName);
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

/** An announced date at its precision: "12 March 2027", "March 2027", "2027". */
export function releaseDateText(date: string | null | undefined, precision?: DatePrecision | null): string {
  if (!date) return "Date not announced";
  const [y, m, d] = date.split("-");
  const kind = precision ?? (d ? "day" : m ? "month" : "year");
  const month = m ? MONTHS[Number(m) - 1] : undefined;
  if (kind === "day" && month && d) return `${Number(d)} ${month} ${y}`;
  if ((kind === "day" || kind === "month") && month) return `${month} ${y}`;
  return y ?? date;
}

/** "3 of 50 monitored artists" (0 means monitoring isn't allowed for anyone). */
export function usageText(used: number, limit: number, noun: string): string {
  return `${used.toLocaleString("en-US")} of ${limit.toLocaleString("en-US")} ${noun}`;
}

/** "Used by 2 artists and 1 collection", or "Not used yet". */
export function usedByText(usedBy: { artists: number; collections: number }): string {
  const parts: string[] = [];
  if (usedBy.artists) parts.push(`${usedBy.artists} artist${usedBy.artists === 1 ? "" : "s"}`);
  if (usedBy.collections) parts.push(`${usedBy.collections} collection${usedBy.collections === 1 ? "" : "s"}`);
  return parts.length ? `Used by ${parts.join(" and ")}` : "Not used yet";
}

/** The fields of a monitor request that differ from what's shown now (everything else stays inherited). */
export function changedFields<T extends object>(initial: T, current: T): Partial<T> {
  const out: Partial<T> = {};
  for (const key of Object.keys(current) as (keyof T)[]) {
    if (JSON.stringify(initial[key]) !== JSON.stringify(current[key])) out[key] = current[key];
  }
  return out;
}

/** Problems with a profile before it's sent (the server checks the same limits). Keys are settings keys. */
/**
 * A profile's `events` after one group of notification checkboxes changed (Collections' kinds, or Sonara Watch's): the
 * group's kinds that are off become `false`, the ones on are left out (the next level decides), and the other group's
 * kinds stay as they were. Undefined when nothing is off.
 */
export function eventsWithOff(current: Record<string, boolean> | undefined, group: readonly string[], on: readonly string[]): Record<string, boolean> | undefined {
  const next: Record<string, boolean> = Object.fromEntries(Object.entries(current ?? {}).filter(([k]) => !group.includes(k)));
  for (const k of group) if (!on.includes(k)) next[k] = false;
  return Object.keys(next).length ? next : undefined;
}

export function profileProblems(name: string, settings: ProfileSettings, limits: ProfileLimits | null | undefined): Record<string, string> {
  const problems: Record<string, string> = {};
  if (!name.trim()) problems.name = "Enter a name.";
  else if (name.trim().length > 100) problems.name = "Use at most 100 characters.";
  const bad = (v: unknown) => typeof v === "number" && Number.isNaN(v);
  const perWeek = settings.max_acquisitions_per_week;
  if (bad(perWeek) || (typeof perWeek === "number" && perWeek < 0)) problems.max_acquisitions_per_week = "Enter a number of 0 or more.";
  else if (limits && typeof perWeek === "number" && perWeek > limits.max_acquisitions_per_week) problems.max_acquisitions_per_week = `The server allows at most ${limits.max_acquisitions_per_week} a week.`;
  const storage = settings.max_storage_gb;
  if (bad(storage) || (typeof storage === "number" && storage < 0)) problems.max_storage_gb = "Enter a number of 0 or more.";
  else if (limits && limits.max_storage_gb > 0 && typeof storage === "number" && storage > limits.max_storage_gb) problems.max_storage_gb = `The server allows at most ${limits.max_storage_gb} GB.`;
  const confidence = settings.min_confidence;
  const floor = Math.max(0.5, limits?.min_confidence ?? 0.5);
  if (bad(confidence) || (typeof confidence === "number" && (confidence < floor || confidence > 1))) problems.min_confidence = `Enter a value from ${floor} to 1.`;
  const hours = settings.refresh_interval_hours;
  const minHours = Math.max(6, limits?.refresh_interval_hours ?? 6);
  if (bad(hours) || (typeof hours === "number" && (hours < minHours || hours > 2160))) problems.refresh_interval_hours = `Enter ${minHours} to 2160 hours.`;
  const versions = settings.max_versions_per_composition;
  const maxVersions = limits?.max_versions_per_composition ?? 50;
  if (bad(versions) || (typeof versions === "number" && (versions < 1 || versions > maxVersions))) problems.max_versions_per_composition = `Enter 1 to ${maxVersions}.`;
  const bitrate = settings.quality?.min_bitrate_kbps;
  if (bad(bitrate) || (typeof bitrate === "number" && (bitrate < 32 || bitrate > 9999))) problems.min_bitrate_kbps = "Enter 32 to 9999 kbps.";
  const language = settings.preferred_language;
  if (language && !/^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,4})?$/.test(language)) problems.preferred_language = "Use a language code such as en or pt-BR.";
  // Phase 37 (Sonara Watch)
  const offsets = settings.reminder_offsets;
  if (Array.isArray(offsets) && (offsets.length === 0 || offsets.length > 5 || offsets.some((d) => !Number.isInteger(d) || d < 0 || d > 365))) problems.reminder_offsets = "Up to five whole numbers of days from 0 to 365.";
  const regions = settings.regions;
  if (Array.isArray(regions) && regions.some((r) => !/^[A-Z]{2}$/.test(r))) problems.regions = "Use two-letter country codes such as GB or US.";
  const priority = settings.refresh_priority;
  if (bad(priority) || (typeof priority === "number" && (!Number.isInteger(priority) || priority < -100 || priority > 100))) problems.refresh_priority = "Enter a whole number from −100 to 100.";
  return problems;
}

/** Drop keys whose value is `undefined` (and empty nested objects) so a profile only carries what it sets. */
export function cleanSettings(settings: ProfileSettings): ProfileSettings {
  const out: ProfileSettings = {};
  for (const [key, value] of Object.entries(settings)) {
    if (value === undefined) continue;
    if (value && typeof value === "object" && !Array.isArray(value)) {
      const inner = Object.fromEntries(Object.entries(value as Record<string, unknown>).filter(([, v]) => v !== undefined && v !== null));
      if (Object.keys(inner).length === 0) continue;
      out[key] = inner;
      continue;
    }
    if (typeof value === "number" && Number.isNaN(value)) continue;
    out[key] = value;
  }
  return out;
}

/** A short summary of a profile ("Studio albums · Suggest only · Excludes 3 kinds of release"). */
export function profileSummary(settings: ProfileSettings): string {
  const parts: string[] = [];
  if (settings.mode) parts.push(MODE_LABELS[settings.mode] ?? settings.mode);
  if (settings.acquisition_mode) parts.push(`Acquisition: ${ACQUISITION_LABELS[settings.acquisition_mode] ?? settings.acquisition_mode}`);
  const presets = settings.exclusions?.presets?.length ?? 0;
  if (presets) parts.push(`${presets} exclusion${presets === 1 ? "" : "s"}`);
  if (settings.versions?.length) parts.push(`Versions: ${settings.versions.join(", ")}`);
  return parts.length ? parts.join(" · ") : "Inherits everything";
}

/** A file name for an exported profile ("album-collector.sonara-profile.json"). */
export function exportFileName(name: string): string {
  const slug = name
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[^\w\s-]/g, "")
    .trim()
    .replace(/[\s_]+/g, "-")
    .slice(0, 60);
  return `${slug || "profile"}.sonara-profile.json`;
}

/** Read pasted or uploaded profile JSON; throws a readable message when it isn't JSON. */
export function parseProfileJson(text: string): unknown {
  const trimmed = text.trim();
  if (!trimmed) throw new Error("Paste a profile or choose a file.");
  try {
    return JSON.parse(trimmed);
  } catch {
    throw new Error("This isn’t valid JSON. Export a profile from Sonara and paste the whole file.");
  }
}

/** Readable lines for an import review list entry (strings, or `{ field, message }` objects). */
export function reviewLine(entry: unknown): string {
  if (typeof entry === "string") return entry;
  if (entry && typeof entry === "object") {
    const e = entry as Record<string, unknown>;
    const what = [e.field, e.key, e.setting].find((v) => typeof v === "string") as string | undefined;
    const message = [e.message, e.reason].find((v) => typeof v === "string") as string | undefined;
    if (what && message) return `${what}: ${message}`;
    if (message) return message;
    if (what) return what;
  }
  return JSON.stringify(entry);
}

/** Saves an exported profile in the browser. */
export function downloadProfileFile(file: PortableProfile): void {
  const url = URL.createObjectURL(new Blob([`${JSON.stringify(file, null, 2)}\n`], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = exportFileName(file.name);
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Field errors from a 422 (`settings.quality.min_bitrate_kbps` → `min_bitrate_kbps`), keyed like `profileProblems`. */
export function profileFieldErrors(fields: Record<string, string[]>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, messages] of Object.entries(fields)) {
    const last = key.split(".").filter((p) => p !== "settings" && p !== "body").pop() ?? key;
    if (messages[0] && !out[last]) out[last] = messages[0];
  }
  return out;
}

/** Problems with automatic enrollment rules before they're sent (the server checks the same ranges). */
export function enrollmentProblems(rules: Partial<EnrollmentRules>): Record<string, string> {
  const problems: Record<string, string> = {};
  const plays = rules.min_plays;
  if (typeof plays === "number" && (Number.isNaN(plays) || !Number.isInteger(plays) || plays < 1 || plays > 100_000)) problems.min_plays = "Enter a whole number from 1 to 100,000.";
  const albums = rules.min_albums;
  if (typeof albums === "number" && (Number.isNaN(albums) || !Number.isInteger(albums) || albums < 2 || albums > 100)) problems.min_albums = "Enter a whole number from 2 to 100.";
  if ((rules.playlist_ids?.length ?? 0) > 20) problems.playlist_ids = "Choose at most 20 playlists.";
  if ((rules.genres?.length ?? 0) > 20) problems.genres = "Enter at most 20 genres.";
  else if (rules.genres?.some((g) => g.length > 100)) problems.genres = "Keep each genre under 100 characters.";
  return problems;
}

/** The server's numeric limits in the settings group `collections` and their ranges (the server's own checks). */
export const SERVER_NUMBER_FIELDS: { key: keyof CollectionServerSettings & string; label: string; min: number; max: number; step?: number; suffix?: string; hint?: string }[] = [
  { key: "refresh_interval_hours", label: "Check a catalog every", min: 6, max: 2160, suffix: "hours" },
  { key: "catalog_requests_per_run", label: "Catalog requests per run", min: 1, max: 3600, hint: "MusicBrainz allows one request a second for the whole server." },
  { key: "catalog_requests_per_day", label: "Catalog requests per day", min: 0, max: 86_400 },
  { key: "max_collections_per_user", label: "Collections per person", min: 1, max: 10_000 },
  { key: "max_monitored_artists_per_user", label: "Monitored artists per person", min: 0, max: 10_000 },
  { key: "max_monitored_releases_per_user", label: "Monitored releases per person", min: 0, max: 100_000 },
  { key: "max_requirements_per_collection", label: "Requirements per collection", min: 10, max: 100_000 },
  { key: "max_auto_acquisitions_per_day", label: "Automatic acquisitions a day (server)", min: 0, max: 10_000 },
  { key: "max_auto_acquisitions_per_week", label: "Automatic acquisitions a week (server)", min: 0, max: 50_000 },
  { key: "max_auto_acquisitions_per_user_day", label: "Automatic acquisitions a day (per person)", min: 0, max: 10_000 },
  { key: "max_auto_acquisitions_per_user_week", label: "Automatic acquisitions a week (per person)", min: 0, max: 50_000 },
  { key: "max_concurrent_acquisitions", label: "Acquisitions at the same time", min: 1, max: 32 },
  { key: "max_storage_gb", label: "Storage for collection acquisitions", min: 0, max: 1_000_000, suffix: "GB", hint: "0: no extra limit." },
  { key: "max_video_storage_gb", label: "Storage for music videos", min: 0, max: 1_000_000, suffix: "GB", hint: "0: no extra limit." },
  { key: "max_download_mbps", label: "Download speed", min: 0, max: 10_000, suffix: "Mbit/s", hint: "0: no limit." },
  { key: "min_free_space_gb", label: "Keep free on disk", min: 0, max: 100_000, suffix: "GB" },
  { key: "min_cloud_free_gb", label: "Keep free in the cloud", min: 0, max: 1_000_000, suffix: "GB" },
  { key: "max_versions_per_composition", label: "Versions per composition", min: 1, max: 50 },
  { key: "min_match_confidence", label: "Lowest match confidence", min: 0.5, max: 1, step: 0.01 },
  { key: "confirm_over_requirements", label: "Ask to confirm above (recordings)", min: 1, max: 100_000 },
  { key: "confirm_over_gb", label: "Ask to confirm above (size)", min: 0, max: 100_000, suffix: "GB" },
  { key: "history_days", label: "Keep collection history", min: 30, max: 3650, suffix: "days" },
];

/** Problems with the server settings before they're saved (ranges and person ≤ server, day ≤ week). */
export function serverSettingsProblems(settings: CollectionServerSettings): Record<string, string> {
  const problems: Record<string, string> = {};
  for (const field of SERVER_NUMBER_FIELDS) {
    const value = settings[field.key];
    const whole = field.step === undefined;
    if (typeof value !== "number" || Number.isNaN(value) || value < field.min || value > field.max || (whole && !Number.isInteger(value))) {
      problems[field.key] = `Enter ${whole ? "a whole number" : "a number"} from ${field.min.toLocaleString("en-US")} to ${field.max.toLocaleString("en-US")}.`;
    }
  }
  const n = (k: string) => settings[k] as number;
  if (!problems.max_auto_acquisitions_per_user_day && n("max_auto_acquisitions_per_user_day") > n("max_auto_acquisitions_per_day")) problems.max_auto_acquisitions_per_user_day = "Can’t be more than the server’s daily limit.";
  if (!problems.max_auto_acquisitions_per_user_week && n("max_auto_acquisitions_per_user_week") > n("max_auto_acquisitions_per_week")) problems.max_auto_acquisitions_per_user_week = "Can’t be more than the server’s weekly limit.";
  if (!problems.max_auto_acquisitions_per_day && n("max_auto_acquisitions_per_day") > n("max_auto_acquisitions_per_week")) problems.max_auto_acquisitions_per_day = "Can’t be more than the weekly limit.";
  return problems;
}
